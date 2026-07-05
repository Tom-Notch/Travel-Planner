/**
 * Provider-agnostic trip → map geometry.
 *
 * These pure helpers turn a Trip into the marker/segment/candidate-pin model
 * that both the Google (`TripMap`) and Amap (`AmapTripMap`) renderers draw, so
 * the itinerary logic lives in exactly one place. Nothing here touches a map
 * SDK — coordinates are plain `{ lat, lng }`.
 */

import { decodePolyline, tuplesToPoints } from "@/lib/polyline";
import type { Day, Item, Place, Trip } from "@/lib/types";
import { colorForDay } from "@/lib/utils";

export interface LatLng {
  lat: number;
  lng: number;
}

/**
 * Coordinate system of a segment's points.
 *
 * Stored trip data stays provider-neutral in WGS-84. Provider-specific renderers
 * can transform at draw time; Amap shifts WGS-84 to GCJ-02 before rendering.
 */
export type CoordSystem = "gcj02" | "wgs84";

export interface RenderedSegment {
  itemId: string;
  color: string;
  path: LatLng[];
  coordSystem: CoordSystem;
  isFlight: boolean;
  durationMinutes: number | null;
}

export interface MarkerMember {
  itemId: string;
  seq: number;
  title: string;
}

export interface RenderedMarker {
  itemId: string;
  place: Place;
  color: string;
  selected: boolean;
  durationMinutes: number | null;
  smallestSeq: number;
  members: MarkerMember[];
}

export interface SelectedPlaceContext {
  place: Place;
  title?: string;
  source: "item" | "candidate";
}

export type SelectedFocus =
  | { kind: "point"; point: LatLng }
  | { kind: "path"; path: LatLng[]; coordSystem: CoordSystem }
  | null;

export function formatDurationMinutes(
  minutes: number | null | undefined,
): string | null {
  if (minutes == null || minutes <= 0) return null;
  const m = Math.round(minutes);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  const r = m % 60;
  return r > 0 ? `${h}h ${r}m` : `${h}h`;
}

export function itemDurationMinutes(item: Item): number | null {
  if (item.duration_seconds && item.duration_seconds > 0) {
    return item.duration_seconds / 60;
  }
  return item.time_window?.duration_minutes ?? null;
}

/** Build the path for a transit/flight item, tagged with its coordinate system. */
function transitPath(
  item: Item,
  placesById: Record<string, Place>,
): { path: LatLng[]; coordSystem: CoordSystem } {
  if (item.polyline) {
    return { path: decodePolyline(item.polyline), coordSystem: "wgs84" };
  }
  if (item.waypoints && item.waypoints.length >= 2) {
    return { path: tuplesToPoints(item.waypoints), coordSystem: "wgs84" };
  }
  if (item.from_place_id && item.to_place_id) {
    const f = placesById[item.from_place_id];
    const t = placesById[item.to_place_id];
    if (f?.lat != null && f?.lng != null && t?.lat != null && t?.lng != null) {
      return {
        path: [
          { lat: f.lat, lng: f.lng },
          { lat: t.lat, lng: t.lng },
        ],
        coordSystem: "wgs84",
      };
    }
  }
  return { path: [], coordSystem: "wgs84" };
}

export interface TripGeometry {
  segments: RenderedSegment[];
  markers: RenderedMarker[];
  hasFlight: boolean;
}

export function buildTripGeometry(
  trip: Trip,
  opts: {
    focusDay: Day | null;
    hoveredItemId: string | null;
    selectedItemId: string | null;
  },
): TripGeometry {
  const { focusDay, hoveredItemId, selectedItemId } = opts;
  const placesById = trip.places;
  const segs: RenderedSegment[] = [];
  const ms: RenderedMarker[] = [];
  let anyFlight = false;

  trip.days.forEach((day, dayIndex) => {
    if (focusDay && day.date !== focusDay.date) return;
    const color = colorForDay(dayIndex);
    let dayStopSeq = 0;
    // Group markers at the same lat/lng (e.g., multiple items at the BnB,
    // or pre/main/post at one stop). Round to ~10m precision.
    const groups = new Map<string, RenderedMarker>();

    for (const item of day.items) {
      if (item.type === "transit" || item.type === "flight") {
        const { path, coordSystem } = transitPath(item, placesById);
        if (path.length >= 2) {
          segs.push({
            itemId: item.id,
            color,
            path,
            coordSystem,
            isFlight: item.type === "flight",
            durationMinutes: itemDurationMinutes(item),
          });
          if (item.type === "flight") anyFlight = true;
        }
        continue;
      }

      const place = item.place_id ? placesById[item.place_id] : null;
      if (place?.lat != null && place?.lng != null) {
        dayStopSeq += 1;
        const key = `${place.lat.toFixed(4)},${place.lng.toFixed(4)}`;
        const itemMins = itemDurationMinutes(item);
        const isHotOrSelected =
          hoveredItemId === item.id || selectedItemId === item.id;
        const existing = groups.get(key);
        if (existing) {
          existing.members.push({
            itemId: item.id,
            seq: dayStopSeq,
            title: item.title,
          });
          if (isHotOrSelected) existing.selected = true;
          if (itemMins != null && itemMins > 0) {
            existing.durationMinutes =
              (existing.durationMinutes ?? 0) + itemMins;
          }
        } else {
          groups.set(key, {
            itemId: item.id,
            place,
            color,
            selected: isHotOrSelected,
            durationMinutes: itemMins,
            smallestSeq: dayStopSeq,
            members: [{ itemId: item.id, seq: dayStopSeq, title: item.title }],
          });
        }
      }
    }

    for (const g of groups.values()) ms.push(g);
  });

  return { segments: segs, markers: ms, hasFlight: anyFlight };
}

/**
 * Candidate pins: every place in places/*.json that ISN'T currently referenced
 * by any scheduled item — the full POI bank, so the user can drop-and-string.
 */
export function computeCandidatePins(trip: Trip): Place[] {
  const usedIds = new Set<string>();
  for (const day of trip.days) {
    for (const item of day.items) {
      if (item.place_id) usedIds.add(item.place_id);
      if (item.from_place_id) usedIds.add(item.from_place_id);
      if (item.to_place_id) usedIds.add(item.to_place_id);
    }
  }
  return Object.values(trip.places).filter(
    (p) => p.lat != null && p.lng != null && !usedIds.has(p.id),
  );
}

export function computeSelectedFocus(
  trip: Trip,
  selectedItemId: string | null,
): SelectedFocus {
  if (!selectedItemId) return null;
  const placesById = trip.places;
  for (const day of trip.days) {
    for (const item of day.items) {
      if (item.id !== selectedItemId) continue;
      if (item.type === "transit" || item.type === "flight") {
        const { path, coordSystem } = transitPath(item, placesById);
        return path.length >= 2 ? { kind: "path", path, coordSystem } : null;
      }
      const place = item.place_id ? placesById[item.place_id] : null;
      if (place?.lat != null && place?.lng != null) {
        return { kind: "point", point: { lat: place.lat, lng: place.lng } };
      }
      return null;
    }
  }
  return null;
}

export function computeSelectedPlaceContext(
  trip: Trip,
  selectedItemId: string | null,
  openCandidateId: string | null,
): SelectedPlaceContext | null {
  const placesById = trip.places;
  if (selectedItemId) {
    for (const day of trip.days) {
      for (const item of day.items) {
        if (item.id !== selectedItemId) continue;
        if (item.type === "transit" || item.type === "flight") return null;
        const place = item.place_id ? placesById[item.place_id] : null;
        if (place?.lat != null && place.lng != null) {
          return { place, title: item.title, source: "item" };
        }
        return null;
      }
    }
  }
  if (openCandidateId) {
    const place = placesById[openCandidateId];
    if (place?.lat != null && place.lng != null) {
      return { place, source: "candidate" };
    }
  }
  return null;
}
