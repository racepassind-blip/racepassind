import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import TicketAccess from "@/pages/TicketAccess";
import { useAuth } from "@/contexts/AuthContext";
import { apiRequest } from "@/lib/api";

vi.mock("@/contexts/AuthContext", () => ({ useAuth: vi.fn() }));
vi.mock("@/components/Layout", () => ({ Layout: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));
vi.mock("@/lib/api", () => ({ ApiError: class extends Error {}, apiRequest: vi.fn() }));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("TicketAccess", () => {
  it("displays the saved short reference while exchanging the canonical ticket ID", async () => {
    vi.mocked(useAuth).mockReturnValue({ isInitialized: true, isParticipant: false } as ReturnType<typeof useAuth>);
    window.history.replaceState(null, "", "/ticket/canonical-registration#access_token=test-token");
    vi.mocked(apiRequest).mockResolvedValue({ registrationId: "canonical-registration", registrationReference: "SP-ABCD-2345", status: "ready", downloadUrl: "https://example.test/ticket.pdf" });
    render(<MemoryRouter initialEntries={["/ticket/canonical-registration"]}><Routes><Route path="/ticket/:registrationId" element={<TicketAccess />} /></Routes></MemoryRouter>);
    expect(await screen.findByText("SP-ABCD-2345")).toBeInTheDocument();
    expect(apiRequest).toHaveBeenCalledWith("/public/tickets/canonical-registration/access", expect.objectContaining({ body: JSON.stringify({ accessToken: "test-token" }) }));
    expect(screen.getByRole("link", { name: "Download ticket PDF" })).toHaveAttribute("href", "https://example.test/ticket.pdf");
  });

  it("sends an authenticated participant to the account ticket list", async () => {
    vi.mocked(useAuth).mockReturnValue({
      user: { id: "user-1", name: "Asha", email: "asha@example.com", phone: null, role: "participant", mfaEnabled: false, mfaRequired: false },
      isInitialized: true,
      isLoading: false,
      authError: null,
      retryBootstrap: vi.fn(),
      login: vi.fn(),
      logout: vi.fn(),
      isAdmin: false,
      isStaff: false,
      isParticipant: true,
    });

    render(
      <MemoryRouter initialEntries={["/ticket/registration-1#access_token=test-token"]}>
        <Routes>
          <Route path="/ticket/:registrationId" element={<TicketAccess />} />
          <Route path="/dashboard/registrations" element={<p>Account tickets</p>} />
        </Routes>
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText("Account tickets")).toBeInTheDocument());
    expect(screen.queryByText("Your event ticket")).not.toBeInTheDocument();
  });
});
