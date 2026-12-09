import http from "k6/http";
import { check, sleep } from "k6";

const targetEnvironment = __ENV.SP_TARGET_ENV || "";
const confirmation = __ENV.SP_CONFIRM_NONPROD || "";
const baseUrl = (__ENV.SP_BASE_URL || "").replace(/\/$/, "");
const profile = __ENV.SP_PROFILE || "";
const eventId = __ENV.SP_EVENT_ID || "";
const bearerToken = __ENV.SP_BEARER_TOKEN || "";
const mutationsEnabled = __ENV.SP_ENABLE_MUTATIONS === "YES_NONPROD_ONLY";

if (!(new Set(["dev", "staging"]).has(targetEnvironment))) {
  throw new Error("SportPass load tests only run with SP_TARGET_ENV=dev or staging");
}
if (confirmation !== "I_UNDERSTAND_NONPROD_ONLY") {
  throw new Error("Set SP_CONFIRM_NONPROD=I_UNDERSTAND_NONPROD_ONLY");
}
if (!baseUrl) {
  throw new Error("SP_BASE_URL is required");
}

const burstStages = [
  { duration: "30s", target: 300 },
  { duration: "60s", target: 1500 },
  { duration: "30s", target: 0 },
];

export const options = {
  stages: profile === "registration-burst-1500" ? burstStages : [
    { duration: "30s", target: 50 },
    { duration: "60s", target: 50 },
    { duration: "30s", target: 0 },
  ],
  thresholds: {
    http_req_failed: ["rate<0.02"],
    http_req_duration: ["p(95)<2000"],
  },
  tags: { service: "sportpass", environment: targetEnvironment, profile },
};

function requestHeaders() {
  const headers = { "content-type": "application/json", "x-load-test": targetEnvironment };
  if (bearerToken) headers.authorization = `Bearer ${bearerToken}`;
  return headers;
}

function requireMutationProfile() {
  if (!mutationsEnabled) {
    throw new Error("Mutation profiles require SP_ENABLE_MUTATIONS=YES_NONPROD_ONLY");
  }
  if (!eventId) throw new Error("Mutation profiles require a synthetic SP_EVENT_ID");
}

function checkResponse(response, name) {
  check(response, {
    [`${name} returned an allowed status`]: (value) => value.status >= 200 && value.status < 500,
  });
}

export default function () {
  const headers = requestHeaders();

  if (profile === "registration-burst-1500" || profile === "last-seat-contention") {
    requireMutationProfile();
    const body = __ENV.SP_REGISTRATION_JSON;
    if (!body) throw new Error("SP_REGISTRATION_JSON is required");
    const response = http.post(`${baseUrl}/events/${eventId}/registrations`, body, {
      headers: { ...headers, "idempotency-key": `load-${profile}-${__VU}-${__ITER}` },
    });
    checkResponse(response, "registration");
  } else if (profile === "payment-polling-1500") {
    if (!eventId) throw new Error("Payment profile requires a synthetic SP_EVENT_ID");
    const response = http.get(`${baseUrl}/events/${eventId}`, { headers });
    checkResponse(response, "payment fixture read");
    sleep(5);
  } else if (profile === "checkin-burst-500") {
    requireMutationProfile();
    const body = __ENV.SP_CHECKIN_JSON;
    if (!body) throw new Error("SP_CHECKIN_JSON is required");
    const response = http.post(`${baseUrl}/organizations/${__ENV.SP_ORGANIZATION_ID}/events/${eventId}/check-ins`, body, {
      headers: { ...headers, "idempotency-key": `checkin-${__VU}-${__ITER}` },
    });
    checkResponse(response, "check-in");
  } else if (profile === "notification-fanout-1500") {
    requireMutationProfile();
    const response = http.get(`${baseUrl}/events/${eventId}`, { headers });
    checkResponse(response, "notification fixture read");
  } else if (profile === "two-organizer-concurrency") {
    if (!eventId) throw new Error("Organizer profile requires a synthetic SP_EVENT_ID");
    const response = http.get(`${baseUrl}/organizer/events/${eventId}/dashboard`, { headers });
    checkResponse(response, "organizer dashboard");
  } else {
    const response = http.get(`${baseUrl}/events`, { headers });
    checkResponse(response, "public event list");
  }
}
