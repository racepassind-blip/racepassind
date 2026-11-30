import { describe, expect, it } from "vitest";

import { moveItem } from "@/lib/reorder";

describe("moveItem", () => {
  it("moves an item while preserving the other items", () => {
    expect(moveItem(["A", "B", "C"], 1, -1)).toEqual(["B", "A", "C"]);
    expect(moveItem(["A", "B", "C"], 1, 1)).toEqual(["A", "C", "B"]);
  });

  it("keeps the list unchanged at either boundary", () => {
    const items = ["A", "B"];
    expect(moveItem(items, 0, -1)).toBe(items);
    expect(moveItem(items, 1, 1)).toBe(items);
  });
});
