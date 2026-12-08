import { describe, expect, it } from "vitest";

import { ApiError } from "@/lib/api";
import { isConfirmationReadRetryableError, isTicketNotReadyError } from "@/lib/registration-ticket";

describe("registration ticket readiness", () => {
  it("treats the asynchronous ticket responses as retryable", () => {
    expect(isTicketNotReadyError(new ApiError(404, "not ready"))).toBe(true);
    expect(isTicketNotReadyError(new ApiError(409, "not ready"))).toBe(true);
    expect(isTicketNotReadyError(new ApiError(422, "ticket is still being prepared"))).toBe(true);
  });

  it("does not hide unrelated API failures", () => {
    expect(isTicketNotReadyError(new ApiError(500, "server error"))).toBe(false);
    expect(isTicketNotReadyError(new Error("network error"))).toBe(false);
  });

  it("retries transient confirmation reads without treating them as failed registrations", () => {
    expect(isConfirmationReadRetryableError(new ApiError(409, "registration is not available yet"))).toBe(true);
    expect(isConfirmationReadRetryableError(new ApiError(503, "temporarily unavailable"))).toBe(true);
    expect(isConfirmationReadRetryableError(new ApiError(401, "authentication required"))).toBe(false);
    expect(isConfirmationReadRetryableError(new Error("network error"))).toBe(false);
  });
});
