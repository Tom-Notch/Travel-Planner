/**
 * Stable key for what a map camera frames.
 *
 * Map components re-fit the camera in an effect. Their geometry inputs are
 * re-memoized from `trip`, so every live plan refresh (and every hover, which
 * restyles segments) hands in fresh arrays even when nothing moved. Keying the
 * camera effect on this string instead re-fits only when the framed geometry or
 * the selection actually changes, so a refresh never yanks the map away from
 * where the user panned it.
 */

import type {
  LatLng,
  RenderedMarker,
  RenderedSegment,
  SelectedFocus,
} from "./trip-geometry";

/** Coordinates are compared at ~1 m precision. */
function coord(value: number | null | undefined): string {
  return value == null ? "-" : value.toFixed(5);
}

/** Summarize a path by length, endpoints and a coordinate checksum. */
function pathSignature(path: LatLng[]): string {
  if (path.length === 0) return "0";
  let checksum = 0;
  for (const point of path) checksum += point.lat * 3 + point.lng * 7;
  const first = path[0];
  const last = path[path.length - 1];
  return [
    path.length,
    coord(first.lat),
    coord(first.lng),
    coord(last.lat),
    coord(last.lng),
    checksum.toFixed(4),
  ].join(",");
}

/**
 * Build the camera key for a map view.
 *
 * @param focus Current selection focus, if any.
 * @param markers Rendered place markers.
 * @param segments Rendered route segments.
 * @param hasFlight Whether the view includes a flight (changes padding/zoom).
 * @returns A string that changes only when the framed geometry changes.
 */
export function viewportKey(
  focus: SelectedFocus,
  markers: RenderedMarker[],
  segments: RenderedSegment[],
  hasFlight: boolean,
): string {
  const focusPart: string =
    focus === null
      ? "none"
      : focus.kind === "point"
        ? `point:${coord(focus.point.lat)},${coord(focus.point.lng)}`
        : `path:${focus.coordSystem}:${pathSignature(focus.path)}`;
  const markerPart: string = markers
    .map((m) => `${coord(m.place.lat)},${coord(m.place.lng)}`)
    .join("|");
  const segmentPart: string = segments
    .map((s) => `${s.coordSystem}:${pathSignature(s.path)}`)
    .join("|");
  return [
    focusPart,
    markerPart,
    segmentPart,
    hasFlight ? "flight" : "ground",
  ].join("#");
}
