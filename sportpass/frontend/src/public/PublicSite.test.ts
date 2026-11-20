import { describe, expect, it } from "vitest";

import { matchesPublicEventSearch } from "./PublicSite";

describe("matchesPublicEventSearch", () => {
  const event = { name: "Asha 5K", sport: "running", ticket: { ticketId: "ticket-1", name: "5K Entry", pricePaise: 50000 } };

  it("matches event names, sports, and tickets case-insensitively", () => {
    expect(matchesPublicEventSearch(event, "  ASHA  ")).toBe(true);
    expect(matchesPublicEventSearch(event, "RUN")).toBe(true);
    expect(matchesPublicEventSearch(event, "entry")).toBe(true);
  });

  it("returns all events for an empty search and excludes unrelated text", () => {
    expect(matchesPublicEventSearch(event, "   ")).toBe(true);
    expect(matchesPublicEventSearch(event, "cycling")).toBe(false);
  });
});
