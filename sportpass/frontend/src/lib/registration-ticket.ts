import { ApiError } from "@/lib/api";

const TICKET_NOT_READY_STATUSES = new Set([404, 409, 422]);
const CONFIRMATION_READ_RETRY_STATUSES = new Set([408, 409, 422, 429, 500, 502, 503, 504]);

/** Ticket generation is asynchronous after a registration becomes confirmed. */
export function isTicketNotReadyError(error: unknown): boolean {
  return error instanceof ApiError && TICKET_NOT_READY_STATUSES.has(error.status);
}

/**
 * A confirmation read can briefly fail while the registration and ticket
 * workers finish their writes. Keep the creation response visible while the
 * page retries these transient API responses.
 */
export function isConfirmationReadRetryableError(error: unknown): boolean {
  return error instanceof ApiError && CONFIRMATION_READ_RETRY_STATUSES.has(error.status);
}
