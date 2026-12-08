export function emailStatusLabel(status: string | null): string {
  if (status === "QUEUED") return "Queued";
  if (status === "SENT") return "Sent";
  if (status === "FAILED") return "Failed";
  if (status === "NEEDS_REVIEW") return "Needs review";
  if (status === "SUPPRESSED") return "Suppressed";
  if (status === "PENDING_LIMIT") return "Pending · limit";
  return "Not sent";
}

export function refreshedRegistrationForDrawer<T extends { id: string }>(
  current: T | null,
  refreshedItems: T[],
): T | null {
  if (!current) return current;
  return refreshedItems.find((item) => item.id === current.id) ?? current;
}
