import { describe, expect, it } from "vitest";

import { emailStatusLabel, refreshedRegistrationForDrawer } from "@/lib/registration-email-status";

const registration = (emailStatus: string | null) => ({
  id: "registration-1",
  registrationReference: "registration-1",
  event: { id: "event-1", name: "Asha 5K" },
  participant: { name: "Asha Rao", email: "asha@example.com", phone: null },
  ticket: { id: "ticket-1", name: "5K", category: null },
  amountPaise: 0,
  receivedAmountPaise: null,
  source: "online",
  isManualEntry: false,
  status: "confirmed",
  paymentStatus: "captured",
  emailStatus,
  checkInStatus: "not_checked_in",
  checkedInAt: null,
  utrReference: null,
  createdAt: "2026-01-01T00:00:00.000Z",
  submittedAt: null,
  decisionReason: null,
  reviewedAt: null,
  responses: {},
  selections: {},
  computedTotal: { totalPaise: 0 },
});

describe("organizer confirmation email status", () => {
  it("labels the complete delivery lifecycle", () => {
    expect(emailStatusLabel("QUEUED")).toBe("Queued");
    expect(emailStatusLabel("SENT")).toBe("Sent");
    expect(emailStatusLabel("FAILED")).toBe("Failed");
    expect(emailStatusLabel("NEEDS_REVIEW")).toBe("Needs review");
    expect(emailStatusLabel("SUPPRESSED")).toBe("Suppressed");
    expect(emailStatusLabel(null)).toBe("Not sent");
  });

  it("replaces the already-open drawer record after a refreshed roster page", () => {
    const current = registration("QUEUED");
    const refreshed = registration("SENT");

    expect(refreshedRegistrationForDrawer(current, [refreshed])).toEqual(refreshed);
  });
});
