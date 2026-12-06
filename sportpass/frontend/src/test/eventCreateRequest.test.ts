import { describe, expect, it } from "vitest";

import { buildEventCreateRequest, getEventCreateIdempotencyKey } from "@/lib/eventCreateRequest";

describe("event create request idempotency", () => {
  it("adds a valid idempotency header to the create request", () => {
    const key = getEventCreateIdempotencyKey(null);
    const request = buildEventCreateRequest({ name: "Asha 5K" }, key);

    expect(key).toMatch(/^event-create-[0-9a-f-]{36}$/);
    expect(new Headers(request.headers).get("Idempotency-Key")).toBe(key);
    expect(request.method).toBe("POST");
    expect(request.body).toBe(JSON.stringify({ name: "Asha 5K" }));
  });

  it("reuses the same key when a create request is retried", () => {
    const firstKey = getEventCreateIdempotencyKey(null);
    const retryKey = getEventCreateIdempotencyKey(firstKey);

    expect(retryKey).toBe(firstKey);
  });
});
