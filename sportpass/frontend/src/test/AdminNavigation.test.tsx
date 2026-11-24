import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";

import { AdminDashboardLayout } from "@/components/AdminDashboardLayout";
import { useAuth } from "@/contexts/AuthContext";

vi.mock("@/contexts/AuthContext", () => ({ useAuth: vi.fn() }));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("admin navigation", () => {
  it("exposes organizer requests in the admin navigation", () => {
    vi.mocked(useAuth).mockReturnValue({
      user: {
        id: "admin-1",
        name: "SportPass India",
        email: "admin@example.test",
        phone: null,
        role: "admin",
        mfaEnabled: true,
        mfaRequired: false,
      },
      isInitialized: true,
      authError: null,
      retryBootstrap: vi.fn(),
      isLoading: false,
      login: vi.fn(),
      logout: vi.fn(),
      isAdmin: true,
      isStaff: true,
      isParticipant: false,
    });

    render(
      <MemoryRouter initialEntries={["/admin"]}>
        <AdminDashboardLayout><p>Admin content</p></AdminDashboardLayout>
      </MemoryRouter>,
    );

    const links = screen.getAllByRole("link", { name: "Organizer requests" });
    expect(links).toHaveLength(1);
    links.forEach((link) => expect(link).toHaveAttribute("href", "/admin/organizer-applications"));
  });

  it("keeps the requests item active after the compatibility redirect", () => {
    vi.mocked(useAuth).mockReturnValue({
      user: {
        id: "admin-1",
        name: "SportPass India",
        email: "admin@example.test",
        phone: null,
        role: "admin",
        mfaEnabled: true,
        mfaRequired: false,
      },
      isInitialized: true,
      authError: null,
      retryBootstrap: vi.fn(),
      isLoading: false,
      login: vi.fn(),
      logout: vi.fn(),
      isAdmin: true,
      isStaff: true,
      isParticipant: false,
    });

    render(
      <MemoryRouter initialEntries={["/admin/organizers?stage=applications"]}>
        <AdminDashboardLayout><p>Admin content</p></AdminDashboardLayout>
      </MemoryRouter>,
    );

    const requestsLink = screen.getAllByRole("link", { name: "Organizer requests" })[0];
    expect(requestsLink).toHaveClass("bg-primary");
  });
});
