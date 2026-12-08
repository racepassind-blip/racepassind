import { ApiError } from "@/lib/api";

const TICKET_NOT_READY_STATUSES = new Set([404, 409, 422]);

/** Ticket generation is asynchronous after a registration becomes confirmed. */
export function isTicketNotReadyError(error: unknown): boolean {
  return error instanceof ApiError && TICKET_NOT_READY_STATUSES.has(error.status);
}
