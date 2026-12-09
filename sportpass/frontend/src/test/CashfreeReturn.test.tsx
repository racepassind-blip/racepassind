import "@testing-library/jest-dom/vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useParams } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";

import CashfreeReturn, { clearCashfreeCheckout, findCashfreeReturnEventId } from "@/pages/CashfreeReturn";

vi.mock("@/components/Layout", () => ({ Layout: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));

beforeEach(() => sessionStorage.clear());

function Destination() {
  const { eventId } = useParams();
  return <p data-testid="destination">{eventId}</p>;
}

it("returns to the saved event checkout and marks the provider return", async () => {
  sessionStorage.setItem("sportpass_cashfree_return_event_id", "event-1");
  sessionStorage.setItem("sportpass_cashfree_checkout_event-1", JSON.stringify({ v2RegistrationId: "registration-1" }));

  render(
    <MemoryRouter initialEntries={["/checkout"]}>
      <Routes>
        <Route path="/checkout" element={<CashfreeReturn />} />
        <Route path="/checkout/:eventId" element={<Destination />} />
      </Routes>
    </MemoryRouter>,
  );

  await waitFor(() => expect(screen.getByTestId("destination")).toHaveTextContent("event-1"));
  expect(findCashfreeReturnEventId()).toBe("event-1");
});

it("shows recovery guidance when the browser no longer has the saved checkout", async () => {
  render(
    <MemoryRouter initialEntries={["/checkout"]}>
      <Routes><Route path="/checkout" element={<CashfreeReturn />} /></Routes>
    </MemoryRouter>,
  );

  expect(await screen.findByRole("alert")).toHaveTextContent("could not reopen this payment");
});

it("clears the completed checkout and only its matching return marker", () => {
  sessionStorage.setItem("sportpass_cashfree_checkout_event-1", JSON.stringify({ v2RegistrationId: "registration-1" }));
  sessionStorage.setItem("sportpass_cashfree_checkout_event-2", JSON.stringify({ v2RegistrationId: "registration-2" }));
  sessionStorage.setItem("sportpass_cashfree_return_event_id", "event-1");

  clearCashfreeCheckout("event-1");

  expect(sessionStorage.getItem("sportpass_cashfree_checkout_event-1")).toBeNull();
  expect(sessionStorage.getItem("sportpass_cashfree_checkout_event-2")).not.toBeNull();
  expect(sessionStorage.getItem("sportpass_cashfree_return_event_id")).toBeNull();
});
