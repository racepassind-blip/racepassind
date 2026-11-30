import type { TicketTier } from "@/data/mockEvents";

export const REGISTRATION_CATEGORY_COLLAPSE_THRESHOLD = 6;

export interface RegistrationCategoryGroup {
  key: string;
  label: string;
  tiers: TicketTier[];
}

/** Group ticket tiers without changing the event's persisted ordering. */
export function groupRegistrationTiers(tiers: TicketTier[]): RegistrationCategoryGroup[] {
  const groups = new Map<string, RegistrationCategoryGroup>();
  tiers.forEach((tier) => {
    const key = tier.categoryId ?? tier.categoryName ?? "__general__";
    const existing = groups.get(key);
    if (existing) {
      existing.tiers.push(tier);
      return;
    }
    groups.set(key, {
      key,
      label: tier.categoryName ?? "All entries",
      tiers: [tier],
    });
  });
  return [...groups.values()];
}
