import "@testing-library/jest-dom/vitest";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { downloadGuestTicket } from "@/lib/api";

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(
    JSON.stringify({ downloadUrl: "https://signed.example/guest-ticket" }),
    { status: 200, headers: { "content-type": "application/json" } },
  )));
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("posts the guest confirmation credential to the public ticket route", async () => {
  await downloadGuestTicket("registration/1", "guest-confirmation-token", "ticket.pdf");

  expect(fetch).toHaveBeenCalledWith(
    expect.stringContaining("/guest/registrations/registration%2F1/ticket"),
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ confirmationToken: "guest-confirmation-token" }),
    }),
  );
});
