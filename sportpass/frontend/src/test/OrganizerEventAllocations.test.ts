import { buildAllocationPrintDocument, getAvailableAllocationNumbers, isAllocationSelectable, sortAllocations } from "@/pages/OrganizerEventAllocations";
import type { AllocationRegistration } from "@/hooks/useAllocations";

const row = (id: string, number: number | null, status: AllocationRegistration["allocation_status"] = "published"): AllocationRegistration => ({
  id,
  registration_reference: `SP-${id}`,
  status: "confirmed",
  check_in_status: "not_checked_in",
  participant_name: id,
  participant_email: `${id}@example.test`,
  participant_phone: null,
  category_name: "General",
  ticket_name: "Entry",
  team_name: null,
  gender: null,
  age: null,
  allocation_number: number,
  allocation_status: status,
  allocation_assigned_at: null,
  allocation_updated_at: null,
  allocation_version: 0,
  created_at: "2026-01-01T00:00:00+00:00",
});

describe("bib start-list printing", () => {
  it("prints assigned rows in number order and excludes withdrawn participants", () => {
    const html = buildAllocationPrintDocument([
      row("Bala", 12),
      row("Asha", 2),
      row("NoShow", 5, "withdrawn"),
      row("Unassigned", null, "unassigned"),
    ], "Asha 5K", "Bib number");

    expect(html.indexOf(">2<")).toBeLessThan(html.indexOf(">12<"));
    expect(html).toContain("Asha 5K");
    expect(html).not.toContain("NoShow");
    expect(html).not.toContain("Unassigned");
  });

  it("escapes participant and event content before writing printable HTML", () => {
    const html = buildAllocationPrintDocument([row("<img src=x onerror=alert(1)>", 1)], "<script>alert(1)</script>", "Bib", { eventDate: "12 Dec 2026", location: "Mysore, Karnataka" });

    expect(html).toContain("&lt;script&gt;alert(1)&lt;/script&gt;");
    expect(html).toContain("&lt;img src=x onerror=alert(1)&gt;");
    expect(html).toContain("12 Dec 2026");
    expect(html).toContain("Mysore, Karnataka");
    expect(html).toContain("SportPass India · Bib allocation list");
    expect(html).not.toContain("<script>alert(1)</script>");
  });

  it("does not print a stale number from an unassigned row", () => {
    const html = buildAllocationPrintDocument([
      row("Cleared", 7, "unassigned"),
      row("Assigned", 8, "published"),
    ], "Asha 5K", "Bib number");

    expect(html).not.toContain(">7<");
    expect(html).toContain(">8<");
  });
});

describe("bib allocation sorting", () => {
  const rows = [row("Tom", 3), row("Asha", 1), row("Bala", 2), row("Waiting", null, "unassigned")];

  it("sorts assigned participants by bib number and keeps unassigned rows last", () => {
    expect(sortAllocations(rows, "bib").map((item) => item.participant_name)).toEqual(["Asha", "Bala", "Tom", "Waiting"]);
  });

  it("supports participant, category, registration, and status sorting", () => {
    expect(sortAllocations(rows, "participant").map((item) => item.participant_name)).toEqual(["Asha", "Bala", "Tom", "Waiting"]);
    expect(sortAllocations([
      { ...rows[0], category_name: "Z adults", created_at: "2026-01-03T00:00:00+00:00" },
      { ...rows[1], category_name: "A juniors", created_at: "2026-01-02T00:00:00+00:00" },
      { ...rows[2], category_name: "M open", created_at: "2026-01-01T00:00:00+00:00" },
    ], "category").map((item) => item.participant_name)).toEqual(["Asha", "Bala", "Tom"]);
    expect(sortAllocations(rows, "registered").map((item) => item.participant_name)).toEqual(["Asha", "Bala", "Tom", "Waiting"]);
    expect(sortAllocations(rows, "status").map((item) => item.participant_name)).toEqual(["Asha", "Bala", "Tom", "Waiting"]);
  });

  it("only selects assigned participants who have not checked in", () => {
    expect(isAllocationSelectable(row("Assigned", 1))).toBe(true);
    expect(isAllocationSelectable(row("Cleared", 1, "unassigned"))).toBe(false);
    expect(isAllocationSelectable({ ...row("Checked in", 2), check_in_status: "checked_in" })).toBe(false);
  });

  it("skips numbers already assigned when building a manual batch", () => {
    const rows = [
      row("Cyclofreak", 1, "draft"),
      row("Tom", null, "unassigned"),
      row("Asha", 3, "published"),
      { ...row("No-show", null, "withdrawn"), allocation_retired_number: 4 },
    ];

    expect(getAvailableAllocationNumbers(rows, 1, 5, 3)).toEqual([2, 5]);
    expect(getAvailableAllocationNumbers(rows, 1, 1, 1)).toEqual([]);
  });
});
