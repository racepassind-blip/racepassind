import { buildStartListPrintDocument, reorderGroupEntries, sortEntries } from "@/pages/OrganizerEventStartList";
import type { StartListEntry } from "@/hooks/useAllocations";

const entry = (name: string, position: number): StartListEntry => ({
  registrationId: `r-${position}`,
  groupId: "category-open",
  groupLabel: "Open",
  position,
  participantName: name,
  categoryId: "open",
  categoryName: "Open",
  bibNumber: position,
});

describe("start-list printing", () => {
  it("includes event metadata and escapes participant content", () => {
    const html = buildStartListPrintDocument("Asha 5K", "12 Dec 2026", "Mysore", "Bib number", [entry("<img src=x>", 1)]);

    expect(html).toContain("Asha 5K");
    expect(html).toContain("12 Dec 2026");
    expect(html).toContain("Mysore");
    expect(html).toContain("&lt;img src=x&gt;");
    expect(html).toContain("SportPass India · Published start list");
    expect(html).not.toContain("<img src=x>");
  });
});

describe("start-list ordering", () => {
  it("uses secondary factors before the deterministic tie-breaker", () => {
    const rows: StartListEntry[] = [
      { ...entry("Maya", 1), gender: "F", age: 30 },
      { ...entry("Asha", 2), gender: "F", age: 18 },
      { ...entry("Ravi", 3), gender: "M", age: 20 },
    ];

    expect(sortEntries(rows, [
      { field: "gender", direction: "asc" },
      { field: "age", direction: "asc" },
    ]).map((row) => row.participantName)).toEqual(["Asha", "Maya", "Ravi"]);
  });

  it("keeps missing values last even for descending rules", () => {
    const rows: StartListEntry[] = [
      { ...entry("Unknown age", 1), age: null },
      { ...entry("Older", 2), age: 30 },
      { ...entry("Younger", 3), age: 18 },
    ];

    expect(sortEntries(rows, [{ field: "age", direction: "desc" }]).map((row) => row.participantName)).toEqual(["Older", "Younger", "Unknown age"]);
  });

  it("reorders from displayed positions rather than stale array order", () => {
    const rows = [entry("Third", 3), entry("First", 1), entry("Second", 2)];
    const reordered = reorderGroupEntries(rows, "category-open", "r-1", "r-3");

    expect(reordered.sort((left, right) => left.position - right.position).map((row) => row.participantName)).toEqual(["Second", "Third", "First"]);
  });
});
