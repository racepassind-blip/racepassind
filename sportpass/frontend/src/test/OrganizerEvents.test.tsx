import { cleanup, renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";

import { useOrganizerEvents } from "@/hooks/useEvents";
import { apiRequest } from "@/lib/api";

vi.mock("@/lib/api", () => ({ apiRequest: vi.fn() }));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

it("loads admin organizer events through the admin scope and full event scope", async () => {
  vi.mocked(apiRequest).mockImplementation(async (path) => {
    if (path === "/admin/events?archived=false&page=1&page_size=100") {
      return { items: [{ organization: { id: "org-1" } }], total: 1 } as never;
    }
    if (path === "/organizations/org-1/events") {
      return {
        events: [{
          eventId: "event-1",
          organizationId: "org-1",
          name: "Admin-visible race",
          sport: "running",
          startsAtEpoch: 1_800_000_000,
          endsAtEpoch: 1_800_003_600,
          registrationStartEpoch: 1_799_000_000,
          registrationEndEpoch: 1_799_900_000,
          registrationOpen: true,
          capacity: 100,
          confirmedParticipants: 4,
          ticket: { ticketId: "ticket-1", name: "General admission", pricePaise: 0, currency: "INR" },
          pricing: { participantPayablePaise: 0, currency: "INR" },
          status: "published",
          version: 1,
          inventory: { capacity: 100, held: 0, confirmed: 4 },
        }],
      } as never;
    }
    throw new Error(`Unexpected request: ${path}`);
  });

  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: React.ReactNode }) => <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  const { result } = renderHook(() => useOrganizerEvents("admin"), { wrapper });

  await waitFor(() => expect(result.current.isSuccess).toBe(true));
  expect(result.current.data).toHaveLength(1);
  expect(result.current.data?.[0]).toMatchObject({ id: "event-1", name: "Admin-visible race", participants: 4 });
  expect(apiRequest).toHaveBeenCalledWith("/admin/events?archived=false&page=1&page_size=100");
  expect(apiRequest).toHaveBeenCalledWith("/organizations/org-1/events");
});
