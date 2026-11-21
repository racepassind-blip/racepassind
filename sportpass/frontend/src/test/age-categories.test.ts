import { describe, expect, it } from "vitest";

import { ageOnDate, birthDateRangeForAgeRule, matchingAgeCategories } from "@/lib/age-categories";

describe("age category guidance", () => {
  it("rejects impossible and future birth dates", () => {
    expect(ageOnDate("2010-02-30", "2026-12-31")).toBeNull();
    expect(matchingAgeCategories("2999-01-01", "3000-01-01", [{ name: "Junior", ageMax: 17 }])).toEqual([]);
  });

  it("returns overlapping rules and respects strict under-18 boundaries", () => {
    const rules = [{ name: "Under 18", ageMax: 17 }, { name: "16+", ageMin: 16 }];
    expect(matchingAgeCategories("2008-09-26", "2026-09-25", rules)).toHaveLength(2);
    expect(matchingAgeCategories("2008-09-25", "2026-09-25", rules).map((rule) => rule.name)).toEqual(["16+"]);
  });
  it("calculates an inclusive DOB window from age-at-event bounds", () => {
    expect(birthDateRangeForAgeRule("2026-12-31", { name: "Under 16", ageMin: 14, ageMax: 16 })).toEqual({
      from: "01/01/2010",
      to: "31/12/2012",
    });
  });

  it("handles exact birthday boundaries", () => {
    expect(ageOnDate("2010-12-31", "2026-12-31")).toBe(16);
    expect(ageOnDate("2009-12-31", "2026-12-31")).toBe(17);
  });

  it("returns the matching configured categories", () => {
    const categories = [
      { name: "Under 14", ageMax: 13 },
      { name: "14–16", ageMin: 14, ageMax: 16 },
      { name: "Open", ageMin: null, ageMax: null },
    ];
    expect(matchingAgeCategories("2011-06-15", "2026-12-31", categories).map((category) => category.name)).toEqual(["14–16"]);
  });
});
