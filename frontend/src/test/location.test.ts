import { getDirectionsUrl } from "@/lib/location";

describe("getDirectionsUrl", () => {
  it("uses exact coordinates when the organizer pinned the venue", () => {
    expect(getDirectionsUrl({ name: "Venue", address: "Address", latitude: 12.9716, longitude: 77.5946 }))
      .toBe("https://www.google.com/maps/dir/?api=1&destination=12.9716,77.5946");
  });

  it("falls back to the saved address when coordinates are unavailable", () => {
    expect(getDirectionsUrl({ name: "Clock Tower", address: "Manasagangothri", city: "Mysuru", country: "India" }))
      .toBe("https://www.google.com/maps/dir/?api=1&destination=Clock%20Tower%2C%20Manasagangothri%2C%20Mysuru%2C%20India");
  });

  it("returns null when no location is available", () => {
    expect(getDirectionsUrl()).toBeNull();
  });
});
