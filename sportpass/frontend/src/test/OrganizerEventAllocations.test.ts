import { buildAllocationPrintDocument } from "@/pages/OrganizerEventAllocations";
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
});
