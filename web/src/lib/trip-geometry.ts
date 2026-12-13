/**
 * Provider-agnostic trip → map geometry.
 *
 * These pure helpers turn a Trip into the marker/segment/candidate-pin model
 * that both the Google (`TripMap`) and Amap (`AmapTripMap`) renderers draw, so
 * the itinerary logic lives in exactly one place. Nothing here touches a map
 * SDK — coordinates are plain `{ lat, lng }`.
 */

import { getCurrentLocale, type Locale } from "@/lib/i18n/locale";
import { decodePolyline, tuplesToPoints } from "@/lib/polyline";
import type { Day, Item, Place, TransitMode, Trip } from "@/lib/types";
import { colorForDay } from "@/lib/utils";

export interface LatLng {
  lat: number;
  lng: number;
}

/**
 * "Teleport" transit modes that legitimately render as a straight line between
 * endpoints — planes, trains, and subways don't follow a drawable surface road.
 * Every OTHER transit mode (drive/walk/bus/taxi/ferry/shuttle) MUST carry a real
 * routed polyline; we NEVER synthesize a straight line for those, because a
 * straight line reads as a real road and lies about the route. This mirrors
 * `Item._validate_route` in travel_planner/models.py — the two must agree.
 */
export const TELEPORT_MODES: ReadonlySet<TransitMode> = new Set<TransitMode>([
  "train",
  "subway",
  "flight",
]);

/** A flight item, or a transit item whose mode is teleport-like. */
export function isTeleportItem(item: Item): boolean {
  if (item.type === "flight") return true;
  return item.mode != null && TELEPORT_MODES.has(item.mode);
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
  /** Plane/train/subway leg — a straight "teleport" line, since it doesn't
   * follow a drawable road. */
  isTeleport: boolean;
  /** Transit mode, used to pick the label glyph (🚗 / 🚄 / ✈ / ⛴ …). */
  mode: TransitMode | null;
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
  title_en?: string | null;
  source: "item" | "candidate";
}

export type SelectedFocus =
  | { kind: "point"; point: LatLng }
  | { kind: "path"; path: LatLng[]; coordSystem: CoordSystem }
  | null;

export function formatDurationMinutes(
  minutes: number | null | undefined,
  locale: Locale = getCurrentLocale(),
): string | null {
  if (minutes == null || minutes <= 0) return null;
  const m = Math.round(minutes);
  if (locale === "zh") {
    if (m < 60) return `${m}分`;
    const h = Math.floor(m / 60);
    const r = m % 60;
    return r > 0 ? `${h}小时${r}分` : `${h}小时`;
  }
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  const r = m % 60;
  return r > 0 ? `${h}h ${r}m` : `${h}h`;
}

/** Parse "HH:MM[:SS]" into minutes since midnight, or null. */
function clockToMinutes(value: string | null | undefined): number | null {
  if (!value) return null;
  const [h, m] = value.split(":");
  const hours = Number(h);
  const mins = Number(m);
  if (Number.isNaN(hours) || Number.isNaN(mins)) return null;
  return hours * 60 + mins;
}

export function itemDurationMinutes(item: Item): number | null {
  if (item.duration_seconds && item.duration_seconds > 0) {
    return item.duration_seconds / 60;
  }
  const tw = item.time_window;
  if (tw?.duration_minutes != null) return tw.duration_minutes;
  // Fall back to the pinned window: a train/flight leg records start+end but no
  // explicit duration, yet the leg's time is exactly end − start.
  const start = clockToMinutes(tw?.start);
  const end = clockToMinutes(tw?.end);
  if (start != null && end != null) {
    const span = end - start;
    if (span > 0) return span;
  }
  return null;
}

function isRailItem(item: Item): boolean {
  return item.mode === "train" || item.mode === "subway";
}

export function missingRailGeometry(trip: Trip): Item[] {
  return trip.days.flatMap((day) =>
    day.items.filter(
      (item) => item.type === "transit" && isRailItem(item) && !item.polyline,
    ),
  );
}

/**
 * Build the path for a transit/flight item, tagged with its coordinate system.
 *
 * A real routed polyline (or a flight's great-circle waypoints) always wins.
 * Only flights may fall back to a straight endpoint-to-endpoint line.
 */
export function transitPath(
  item: Item,
  placesById: Record<string, Place>,
): { path: LatLng[]; coordSystem: CoordSystem } {
  if (item.polyline) {
    return { path: decodePolyline(item.polyline), coordSystem: "wgs84" };
  }
  if (!isRailItem(item) && item.waypoints && item.waypoints.length >= 2) {
    return { path: tuplesToPoints(item.waypoints), coordSystem: "wgs84" };
  }
  // Missing rail or road geometry must not look like an actual route.
  if (
    (item.type === "flight" || item.mode === "flight") &&
    item.from_place_id &&
    item.to_place_id
  ) {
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
            isTeleport: isTeleportItem(item),
            mode: item.mode ?? (item.type === "flight" ? "flight" : null),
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

    // Auto-stitched driving connections between consecutive stops that no
    // explicit transit item bridges. They always carry a real routed polyline
    // (the backend guarantees it), so they render as flowing road routes — the
    // guarantee that every adjacent pair of stops is joined by a real line.
    for (const conn of day.connections ?? []) {
      const { path, coordSystem } = transitPath(conn, placesById);
      if (path.length < 2) continue;
      segs.push({
        itemId: conn.id,
        color,
        path,
        coordSystem,
        isFlight: false,
        isTeleport: false,
        mode: conn.mode ?? "driving",
        durationMinutes: itemDurationMinutes(conn),
      });
    }
  });

  return { segments: segs, markers: ms, hasFlight: anyFlight };
}

/** Geometric midpoint (half the arc length) of path[start..end], planar. */
function midpointOfRange(path: LatLng[], start: number, end: number): LatLng {
  if (end <= start) return path[start];
  const seg: number[] = [];
  let total = 0;
  for (let i = start; i < end; i += 1) {
    const d = Math.hypot(
      path[i + 1].lat - path[i].lat,
      path[i + 1].lng - path[i].lng,
    );
    seg.push(d);
    total += d;
  }
  if (total <= 0) return path[start];
  let half = total / 2;
  for (let i = 0; i < seg.length; i += 1) {
    if (half <= seg[i]) {
      const t = seg[i] > 0 ? half / seg[i] : 0;
      const a = path[start + i];
      const b = path[start + i + 1];
      return {
        lat: a.lat + (b.lat - a.lat) * t,
        lng: a.lng + (b.lng - a.lng) * t,
      };
    }
    half -= seg[i];
  }
  return path[end];
}

/**
 * Position for a route's travel-time label: the geometric midpoint of the
 * longest run of the path that passes `isInside`, so the label sits in the
 * MIDDLE of the visible stretch (not an endpoint) and repositions as the
 * viewport changes — the "smart" behavior Google's map has. With no predicate,
 * the midpoint of the whole path. Null when no point is visible.
 */
export function visibleMidpoint(
  path: LatLng[],
  isInside: ((p: LatLng) => boolean) | null,
): LatLng | null {
  if (path.length === 0) return null;
  if (path.length === 1) return isInside && !isInside(path[0]) ? null : path[0];
  if (!isInside) return midpointOfRange(path, 0, path.length - 1);
  let best: [number, number] | null = null;
  let runStart = -1;
  for (let i = 0; i < path.length; i += 1) {
    const inside = isInside(path[i]);
    if (inside && runStart < 0) runStart = i;
    if (runStart >= 0 && (!inside || i === path.length - 1)) {
      const end = inside ? i : i - 1;
      if (end >= runStart && (!best || end - runStart > best[1] - best[0])) {
        best = [runStart, end];
      }
      runStart = -1;
    }
  }
  if (!best) return null;
  return best[0] === best[1]
    ? path[best[0]]
    : midpointOfRange(path, best[0], best[1]);
}

/** Emoji glyph for a segment's mode, for its travel-time label. */
export function segmentGlyph(seg: {
  isFlight: boolean;
  mode: TransitMode | null;
}): string {
  if (seg.isFlight || seg.mode === "flight") return "✈";
  switch (seg.mode) {
    case "train":
      return "🚄";
    case "subway":
      return "🚇";
    case "ferry":
      return "⛴";
    case "walking":
      return "🚶";
    case "bus":
      return "🚌";
    default:
      return "🚗";
  }
}

export interface FloatingTeleportLabel {
  itemId: string;
  position: LatLng;
  text: string;
  glyph: string;
  color: string;
}

/**
 * Travel-time labels for teleport legs that can't be drawn as a line — an
 * arrival flight or a departure train that touches only one in-trip place (its
 * other end is outside the trip). Anchored at the city it touches so both maps
 * still surface the leg's duration. Shared by the Google and Amap renderers.
 */
export function computeFloatingTeleportLabels(
  trip: Trip,
): FloatingTeleportLabel[] {
  const out: FloatingTeleportLabel[] = [];
  trip.days.forEach((day, dayIndex) => {
    const color = colorForDay(dayIndex);
    for (const item of day.items) {
      if (!isTeleportItem(item)) continue;
      const { path } = transitPath(item, trip.places);
      if (path.length >= 2) continue; // already drawn as a segment
      const text = formatDurationMinutes(itemDurationMinutes(item));
      if (!text) continue;
      const anchorId =
        item.to_place_id ?? item.from_place_id ?? item.place_id ?? null;
      const place = anchorId ? trip.places[anchorId] : null;
      if (place?.lat == null || place?.lng == null) continue;
      out.push({
        itemId: item.id,
        position: { lat: place.lat, lng: place.lng },
        text,
        glyph: item.type === "flight" || item.mode === "flight" ? "✈" : "🚄",
        color,
      });
    }
  });
  return out;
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
          return {
            place,
            title: item.title,
            title_en: item.title_en,
            source: "item",
          };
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
