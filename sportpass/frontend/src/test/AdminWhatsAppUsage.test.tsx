import "@testing-library/jest-dom/vitest";
import type { ReactNode } from "react";
import { cleanup, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import AdminWhatsAppUsage from "@/pages/AdminWhatsAppUsage";

const request = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ apiRequest: request }));
vi.mock("@/components/AdminDashboardLayout", () => ({
  AdminDashboardLayout: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
afterEach(() => { cleanup(); request.mockReset(); });

it("renders typed metrics, masks recipients and refetches on filters", async () => {
  request.mockImplementation(async (url: string) => {
    if (url.includes("/events")) return { items: [] };
    if (url.includes("/summary")) return { total: 3, accepted: 2, delivered: 1, read: 1, failed: 1, pending: 1, deliveryRate: 33.3, failureRate: 33.3 };
    return { items: [{ id: "message", eventName: "City Run", recipient: "919999999999", status: "failed", errorCode: "131037", errorMessage: "Provider rejected request", triggeredBy: "Admin", createdAt: "2026-11-03T12:00:00Z" }] };
  });
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><AdminWhatsAppUsage /></QueryClientProvider>);
  expect(await screen.findByText("City Run")).toBeInTheDocument();
  expect(screen.getByText("919••••9999")).toBeInTheDocument();
  expect(screen.queryByText("919999999999")).not.toBeInTheDocument();
  expect(screen.getByText("Meta 131037")).toBeInTheDocument();
  expect(screen.getByText("Accepted", { selector: "p" }).parentElement).toHaveTextContent("2");
  fireEvent.change(screen.getByLabelText("Status"), { target: { value: "failed" } });
  await waitFor(() => expect(request.mock.calls.some(([url]) => url.includes("status=failed"))).toBe(true));
});
