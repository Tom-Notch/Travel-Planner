import { describe, expect, it } from "vitest";

import {
  googleMapsPlaceUrl,
  streetViewClickUrl,
  streetViewStaticUrl,
} from "./street-view";
import type { Place } from "./types";

describe("streetViewClickUrl", () => {
  it("builds the keyless Google Maps Street View deep link", () => {
    const url = new URL(streetViewClickUrl({ lat: 21.281, lng: -157.837 }));

    expect(url.origin).toBe("https://www.google.com");
    expect(url.pathname).toBe("/maps");
    expect(url.searchParams.get("layer")).toBe("c");
    expect(url.searchParams.get("cbll")).toBe("21.281,-157.837");
  });
});

describe("streetViewStaticUrl", () => {
  it("builds a Google Street View Static API image URL", () => {
    const url = new URL(
      streetViewStaticUrl({ lat: 21.281, lng: -157.837 }, "fake-key"),
    );

    expect(url.origin).toBe("https://maps.googleapis.com");
    expect(url.pathname).toBe("/maps/api/streetview");
    expect(url.searchParams.get("size")).toBe("640x360");
    expect(url.searchParams.get("location")).toBe("21.281,-157.837");
    expect(url.searchParams.get("fov")).toBe("90");
    expect(url.searchParams.get("source")).toBe("outdoor");
    expect(url.searchParams.get("key")).toBe("fake-key");
  });
});

describe("googleMapsPlaceUrl", () => {
  it("prefers an existing place URL", () => {
    const place = {
      id: "bnb",
      name: "BnB",
      photos: [],
      opening_hours: [],
      place_url: "https://example.com/place",
      notes: "",
    } satisfies Place;

    expect(googleMapsPlaceUrl(place)).toBe("https://example.com/place");
  });

  it("falls back to coordinates", () => {
    const place = {
      id: "beach",
      name: "Beach",
      lat: 21.281,
      lng: -157.837,
      photos: [],
      opening_hours: [],
      notes: "",
    } satisfies Place;

    const url = new URL(googleMapsPlaceUrl(place)!);
    expect(url.searchParams.get("api")).toBe("1");
    expect(url.searchParams.get("query")).toBe("21.281,-157.837");
  });
});
