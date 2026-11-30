import { groupRegistrationTiers, REGISTRATION_CATEGORY_COLLAPSE_THRESHOLD } from "@/lib/registrationCategories";

describe("registration category picker", () => {
  it("groups ticket tiers by category while preserving their order", () => {
    const groups = groupRegistrationTiers([
      { id: "u8-regular", name: "Race Entry", price: 300, description: "", available: 20, categoryId: "u8", categoryName: "Under 8" },
      { id: "u8-vip", name: "VIP Entry", price: 500, description: "", available: 10, categoryId: "u8", categoryName: "Under 8" },
      { id: "u10-regular", name: "Race Entry", price: 300, description: "", available: 20, categoryId: "u10", categoryName: "Under 10" },
    ]);

    expect(groups.map((group) => group.label)).toEqual(["Under 8", "Under 10"]);
    expect(groups[0].tiers.map((tier) => tier.id)).toEqual(["u8-regular", "u8-vip"]);
  });

  it("uses one general group when tiers have no category metadata", () => {
    const groups = groupRegistrationTiers([
      { id: "standard", name: "Standard", price: 300, description: "", available: 20 },
      { id: "vip", name: "VIP", price: 500, description: "", available: 10 },
    ]);

    expect(groups).toHaveLength(1);
    expect(groups[0].label).toBe("All entries");
    expect(groups[0].tiers).toHaveLength(2);
  });

  it("collapses only genuinely long category lists", () => {
    expect(REGISTRATION_CATEGORY_COLLAPSE_THRESHOLD).toBe(6);
  });
});
