import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useEventSearch, useEvents } from "@/hooks/useEvents";
import { apiRequest, setAuthRefreshProvider, setAuthTokenProvider, setUnauthorizedHandler } from "@/lib/api";

const publicEvent = {
  eventId: "event-1",
  organizationId: "org-1",
  name: "Asha 5K",
  sport: "running",
  startsAtEpoch: 2_000,
  endsAtEpoch: 4_000,
  registrationStartEpoch: 1_000,
  registrationEndEpoch: 1_900,
  registrationOpen: true,
  capacity: 500,
  confirmedParticipants: 12,
  ticket: { ticketId: "ticket-1", name: "5K Entry", pricePaise: 50_000 },
  pricing: { participantPayablePaise: 50_000, currency: "INR" },
  status: "published",
  compatibility: { location: { city: "Pune", state: "Maharashtra" } },
};

afterEach(() => {
  setAuthTokenProvider(null);
  setAuthRefreshProvider(null);
  setUnauthorizedHandler(null);
  vi.unstubAllGlobals();
});

describe("serverless cache toolkit", () => {
  it("does not attach bearer tokens to public requests and shares event data", async () => {
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => new Response(JSON.stringify({ events: [publicEvent], nextCursor: null }), { headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    setAuthTokenProvider(async () => "private-token");

    function PublicQueries() {
      const events = useEvents();
      const search = useEventSearch({ q: "", sport: "ALL", city: "ALL", timing: "ALL", page: 1, pageSize: 10 });
      return <span>{`${events.data?.length ?? 0}:${search.data?.total ?? 0}`}</span>;
    }

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={client}><PublicQueries /></QueryClientProvider>);

    await waitFor(() => expect(screen.getByText("1:1")).toBeInTheDocument());
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const init = fetchMock.mock.calls[0]?.[1];
    expect(init?.cache).toBe("default");
    expect(new Headers(init?.headers).has("Authorization")).toBe(false);
  });

  it("keeps private requests no-store and authenticated", async () => {
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      expect(init?.cache).toBe("no-store");
      expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer private-token");
      return new Response(JSON.stringify({ userId: "user-1" }), { headers: { "Content-Type": "application/json" } });
    });
    vi.stubGlobal("fetch", fetchMock);
    setAuthTokenProvider(async () => "private-token");

    await expect(apiRequest<{ userId: string }>("/me")).resolves.toEqual({ userId: "user-1" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("refreshes a Cognito session once before clearing it on a 401", async () => {
    let token = "stale-token";
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      const authorization = new Headers(init?.headers).get("Authorization");
      if (authorization === "Bearer stale-token") {
        return new Response(JSON.stringify({ code: "authentication_required", message: "Authentication required" }), {
          status: 401,
          headers: { "Content-Type": "application/json" },
        });
      }
      expect(authorization).toBe("Bearer fresh-token");
      return new Response(JSON.stringify({ ok: true }), { headers: { "Content-Type": "application/json" } });
    });
    const refresh = vi.fn(async () => {
      token = "fresh-token";
      return token;
    });
    const unauthorized = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    setAuthTokenProvider(async () => token);
    setAuthRefreshProvider(refresh);
    setUnauthorizedHandler(unauthorized);

    await expect(apiRequest<{ ok: boolean }>("/organizer/events", { method: "POST", body: "{}" })).resolves.toEqual({ ok: true });
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(unauthorized).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
