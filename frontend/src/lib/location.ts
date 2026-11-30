import type { EventLocationDetails } from "@/data/mockEvents";

/** Build a Google Maps directions URL without exposing provider credentials. */
export function getDirectionsUrl(location?: EventLocationDetails | null, fallbackLabel = ""): string | null {
  const latitude = location?.latitude;
  const longitude = location?.longitude;
  if (typeof latitude === "number" && Number.isFinite(latitude) && typeof longitude === "number" && Number.isFinite(longitude)) {
    return `https://www.google.com/maps/dir/?api=1&destination=${latitude},${longitude}`;
  }

  const address = [location?.name, location?.address, location?.city, location?.state, location?.country]
    .filter((part, index, parts): part is string => Boolean(part?.trim()) && parts.indexOf(part) === index)
    .join(", ");
  const destination = address || fallbackLabel.trim();
  return destination ? `https://www.google.com/maps/dir/?api=1&destination=${encodeURIComponent(destination)}` : null;
}
