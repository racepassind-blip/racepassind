import { getApiBaseUrl, getValidSession } from "../auth/cognito";

export type UserProfile = {
  userId: string;
  email: string | null;
  emailVerified: boolean;
  displayName: string;
  locale: string;
  roles: string[];
};

export type OrganizationMembership = {
  organizationId: string;
  role: string;
  status: string;
};

export type OrganizationEvent = {
  eventId: string;
  name: string;
  sport: string;
  status: string;
  startsAtEpoch: number;
  endsAtEpoch: number;
  version: number;
};

export type CreateEventInput = {
  name: string;
  sport: string;
  startsAtEpoch: number;
  endsAtEpoch: number;
  registrationStartEpoch: number;
  registrationEndEpoch: number;
  capacity: number;
  ticketName: string;
  ticketPricePaise: number;
};

export type PublicEvent = {
  eventId: string;
  organizationId: string;
  name: string;
  sport: string;
  startsAtEpoch: number;
  endsAtEpoch: number;
  registrationStartEpoch: number;
  registrationEndEpoch: number;
  registrationOpen: boolean;
  capacity: number;
  ticket: { ticketId: string; name: string; pricePaise: number };
  pricing: { sportpassFeePaise: number; feeBearer: string; participantPayablePaise: number; currency: string };
  status: string;
  version: number;
};

export type PublicEventPage = {
  events: PublicEvent[];
  nextCursor: string | null;
};

export type RegistrationStatus = {
  registrationId: string;
  orderId: string;
  eventId: string;
  ticketId: string;
  status: string;
  paymentStatus: string;
  participantPayablePaise: number;
  capturedPaise: number;
  currency: string;
  checkoutToken: string | null;
  checkoutUrl: string | null;
  paymentProviderEnvironment: string | null;
  paymentId: string | null;
  refundStatus: string | null;
  refundedPaise: number;
};

export type TicketAccess = {
  registrationId: string;
  ticketId: string;
  orderId: string;
  status: string;
  issuedAtEpoch: number;
  downloadUrl: string;
  downloadUrlExpiresInSeconds: number;
};

export type CheckInResult = {
  registrationId: string;
  ticketId: string;
  checkpointId: string;
  status: string;
  checkedInAtEpoch: number;
  duplicate: boolean;
};

export type EventRegistration = {
  registrationId: string;
  orderId: string;
  ticketId: string;
  participantId: string;
  status: string;
  paymentStatus: string;
  checkInStatus: string | null;
  createdAtEpoch: number;
  participant: { fullName: string | null; email: string | null; phone: string | null };
};

export async function loadProfile(): Promise<UserProfile> {
  return privateRequest<UserProfile>("/me");
}

export async function loadOrganizations(): Promise<OrganizationMembership[]> {
  const body = await privateRequest<{ organizations?: OrganizationMembership[] }>("/organizations");
  return Array.isArray(body.organizations) ? body.organizations : [];
}

export async function loadOrganizationEvents(organizationId: string): Promise<OrganizationEvent[]> {
  const body = await privateRequest<{ events?: OrganizationEvent[] }>(`/organizations/${encodeURIComponent(organizationId)}/events`);
  return Array.isArray(body.events) ? body.events : [];
}

export async function createOrganizationEvent(organizationId: string, input: CreateEventInput): Promise<OrganizationEvent & { ticketId: string }> {
  return privateRequest<OrganizationEvent & { ticketId: string }>(`/organizations/${encodeURIComponent(organizationId)}/events`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "idempotency-key": crypto.randomUUID(),
    },
    body: JSON.stringify(input),
  });
}

export async function publishOrganizationEvent(organizationId: string, eventId: string): Promise<OrganizationEvent> {
  return privateRequest<OrganizationEvent>(`/organizations/${encodeURIComponent(organizationId)}/events/${encodeURIComponent(eventId)}/publish`, {
    method: "POST",
  });
}

export async function loadPublicEvent(eventId: string): Promise<PublicEvent> {
  const response = await fetch(`${getApiBaseUrl()}/events/${encodeURIComponent(eventId)}`, {
    cache: "no-store",
    headers: { "cache-control": "no-store" },
  });
  const body = (await response.json()) as PublicEvent & { message?: string };
  if (!response.ok) throw new Error(body.message ?? "Unable to load this event");
  return body;
}

export async function listPublicEvents(cursor?: string): Promise<PublicEventPage> {
  const query = new URLSearchParams({ limit: "24" });
  if (cursor) query.set("cursor", cursor);
  const response = await fetch(`${getApiBaseUrl()}/events?${query.toString()}`, {
    cache: "no-store",
    headers: { "cache-control": "no-store" },
  });
  const body = (await response.json()) as PublicEventPage & { message?: string };
  if (!response.ok) throw new Error(body.message ?? "Unable to load events");
  return {
    events: Array.isArray(body.events) ? body.events : [],
    nextCursor: typeof body.nextCursor === "string" ? body.nextCursor : null,
  };
}

export async function createRegistration(
  eventId: string,
  ticketId: string,
  participant: { fullName: string; email: string; phone: string; dateOfBirth?: string; consentVersion: string },
): Promise<{ registrationId: string; orderId: string; status: string; paymentStatus: string; participantPayablePaise: number; currency: string }> {
  return privateRequest(`/events/${encodeURIComponent(eventId)}/registrations`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "idempotency-key": crypto.randomUUID(),
    },
    body: JSON.stringify({ ticketId, participant }),
  });
}

export async function loadRegistrationStatus(registrationId: string): Promise<RegistrationStatus> {
  return privateRequest<RegistrationStatus>(`/registrations/${encodeURIComponent(registrationId)}`);
}

export async function loadTicketAccess(registrationId: string): Promise<TicketAccess> {
  return privateRequest<TicketAccess>(`/registrations/${encodeURIComponent(registrationId)}/ticket`);
}

export async function checkInRegistration(
  organizationId: string,
  eventId: string,
  input: { qrToken?: string; registrationId?: string; checkpointId?: string; deviceId?: string },
): Promise<CheckInResult> {
  return privateRequest<CheckInResult>(
    `/organizations/${encodeURIComponent(organizationId)}/events/${encodeURIComponent(eventId)}/check-ins`,
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(input),
    },
  );
}

export async function loadEventRegistrations(
  organizationId: string,
  eventId: string,
): Promise<{ registrations: EventRegistration[]; nextCursor: string | null }> {
  return privateRequest<{ registrations: EventRegistration[]; nextCursor: string | null }>(
    `/organizations/${encodeURIComponent(organizationId)}/events/${encodeURIComponent(eventId)}/registrations`,
  );
}

async function privateRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const session = await getValidSession();
  if (!session) throw new Error("Sign in is required");
  const response = await fetch(`${getApiBaseUrl()}${path}`, {
    ...init,
    cache: "no-store",
    headers: {
      "cache-control": "no-store",
      authorization: `Bearer ${session.idToken}`,
      ...(init.headers ?? {}),
    },
  });
  const body = (await response.json()) as T & { message?: string };
  if (!response.ok) throw new Error(body.message ?? "Unable to complete the request");
  return body;
}
