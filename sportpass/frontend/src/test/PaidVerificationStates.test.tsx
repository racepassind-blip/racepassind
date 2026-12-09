import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import PaidVerification from "@/components/PaidVerification";
import OrganizerSetup from "@/pages/OrganizerSetup";
import { apiRequest } from "@/lib/api";

vi.mock("@/lib/api", () => ({ apiRequest: vi.fn() }));
vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
afterEach(() => { cleanup(); vi.resetAllMocks(); });

function renderVerification() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}><MemoryRouter><PaidVerification organizationId="org-1" /></MemoryRouter></QueryClientProvider>);
}

function renderOrganizerSetup() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}><MemoryRouter><OrganizerSetup embedded /></MemoryRouter></QueryClientProvider>);
}

it("does not offer a new submission when status cannot be loaded", async () => {
  vi.mocked(apiRequest).mockRejectedValue(new Error("Unavailable"));
  renderVerification();
  expect(await screen.findByRole("button", { name: "Retry loading verification" })).toBeInTheDocument();
  expect(screen.queryByLabelText(/^PAN \(required for paid events\)$/)).not.toBeInTheDocument();
});

it("allows suspended organizers to correct details for another admin review", async () => {
  vi.mocked(apiRequest).mockResolvedValue({ paidVerificationStatus: "SUSPENDED", suspensionReason: "Update details" });
  renderVerification();
  expect(await screen.findByText("Action needed: paid registration access is suspended.")).toBeInTheDocument();
  expect(screen.getByText("Reason: Update details")).toBeInTheDocument();
  expect(screen.getByLabelText(/^PAN \(required for paid events\)$/)).toBeEnabled();
});

it("makes rejected verification actionable and keeps the reason beside the form", async () => {
  vi.mocked(apiRequest).mockResolvedValue({ paidVerificationStatus: "REJECTED", rejectionReason: "Billing name not matching" });
  renderVerification();
  expect(await screen.findByText("Action needed: your verification was rejected.")).toBeInTheDocument();
  expect(screen.getByText("Reason: Billing name not matching")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Resubmit Verification" })).toBeInTheDocument();
});

it("surfaces a rejected verification before the organizer opens Payment access", async () => {
  const organization = {
    id: "org-1",
    name: "SportPass Events",
    organizationType: "school_college",
    city: "Mysuru",
    state: "Karnataka",
    description: null,
    website: null,
    logoUrl: null,
    status: "approved",
    allowDirectUpi: false,
    allowCashfree: false,
  };
  vi.mocked(apiRequest)
    .mockResolvedValueOnce([organization])
    .mockResolvedValueOnce(organization)
    .mockResolvedValueOnce({ paidVerificationStatus: "REJECTED", rejectionReason: "Billing name not matching" })
    .mockResolvedValueOnce([]);
  renderOrganizerSetup();
  expect(await screen.findByText("Action needed before you can collect paid registrations")).toBeInTheDocument();
  expect(screen.getByText("Reason: Billing name not matching Update the details and resubmit for review.")).toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "Review and resubmit" })).toHaveLength(3);
});
