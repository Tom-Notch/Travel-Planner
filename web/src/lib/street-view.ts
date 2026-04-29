import type { Place } from "./types";

export interface LatLngPoint {
  lat: number;
  lng: number;
}

function coordinatePair({ lat, lng }: LatLngPoint): string {
  return `${lat},${lng}`;
}

export function streetViewClickUrl(point: LatLngPoint): string {
  const url = new URL("https://www.google.com/maps");
  url.searchParams.set("layer", "c");
  url.searchParams.set("cbll", coordinatePair(point));
  return url.toString();
}

export function streetViewStaticUrl(
  point: LatLngPoint,
  apiKey: string,
  size = "640x360",
): string {
  const url = new URL("https://maps.googleapis.com/maps/api/streetview");
  url.searchParams.set("size", size);
  url.searchParams.set("location", coordinatePair(point));
  url.searchParams.set("fov", "90");
  url.searchParams.set("source", "outdoor");
  url.searchParams.set("key", apiKey);
  return url.toString();
}

export function googleMapsPlaceUrl(place: Place): string | null {
  if (place.place_url) return place.place_url;
  if (place.google_place_id) {
    const url = new URL("https://www.google.com/maps/place/");
    url.searchParams.set("q", `place_id:${place.google_place_id}`);
    return url.toString();
  }
  if (place.lat == null || place.lng == null) return null;
  const url = new URL("https://www.google.com/maps/search/");
  url.searchParams.set("api", "1");
  url.searchParams.set(
    "query",
    coordinatePair({ lat: place.lat, lng: place.lng }),
  );
  return url.toString();
}
