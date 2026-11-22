import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import { ProtectedRoute } from "@/components/ProtectedRoute";
import { useAuth } from "@/contexts/AuthContext";

vi.mock("@/contexts/AuthContext", () => ({ useAuth: vi.fn() }));
vi.mock("@/components/Layout", () => ({ Layout: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("ProtectedRoute", () => {
  it("sends an authenticated admin to the admin workspace", () => {
    vi.mocked(useAuth).mockReturnValue({
      user: {
        id: "admin-1",
        name: "SportPass India",
        email: "sportpassind@gmail.com",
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
      <MemoryRouter initialEntries={["/dashboard"]}>
        <Routes>
          <Route path="/dashboard" element={<ProtectedRoute allowedRoles={["participant", "user"]}><p>Participant</p></ProtectedRoute>} />
          <Route path="/admin" element={<p>Admin workspace</p>} />
        </Routes>
      </MemoryRouter>,
    );

    expect(screen.getByText("Admin workspace")).toBeInTheDocument();
    expect(screen.queryByText("Participant")).not.toBeInTheDocument();
  });
});
