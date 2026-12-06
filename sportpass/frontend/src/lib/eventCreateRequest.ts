import type { ApiRequestOptions } from "@/lib/api";

const EVENT_CREATE_IDEMPOTENCY_PREFIX = "event-create-";

export function getEventCreateIdempotencyKey(currentKey: string | null): string {
  return currentKey ?? `${EVENT_CREATE_IDEMPOTENCY_PREFIX}${crypto.randomUUID()}`;
}

export function buildEventCreateRequest(payload: unknown, idempotencyKey: string): ApiRequestOptions {
  return {
    method: "POST",
    headers: { "Idempotency-Key": idempotencyKey },
    body: JSON.stringify(payload),
  };
}
