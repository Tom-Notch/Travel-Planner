/**
 * Flowing-route geometry — the math behind Amap's animated white chevrons that
 * match Google Directions exactly.
 *
 * Google draws a chevron symbol repeated every N **screen pixels** along the
 * route and animates its offset in pixels, so the flow runs at a constant
 * on-screen speed and spacing at every zoom level (zoom-adaptive). Amap has no
 * equivalent, so `AmapTripMap` projects each route to container pixels every
 * frame and we place chevrons here in that same pixel space.
 *
 * Two coordinate spaces appear:
 *  - geographic `[lng, lat]` (`LngLat`), used only to resample a route down to a
 *    manageable vertex count before projection;
 *  - screen `[x, y]` pixels (`XY`), where chevrons are actually placed.
 *
 * All functions are pure and unit-tested.
 */

export type LngLat = [number, number];
export type XY = [number, number];

const DEG2RAD = Math.PI / 180;

/**
 * Cumulative great-circle-ish length along a geographic path, with a
 * cos(latitude) correction on longitude so resampling is even on the ground.
 * Units are approximate degrees; only ratios matter.
 */
export function cumulativeLengths(pts: LngLat[]): {
  cum: number[];
  total: number;
} {
  const cum: number[] = new Array(pts.length).fill(0);
  for (let i = 1; i < pts.length; i += 1) {
    const [lng1, lat1] = pts[i - 1];
    const [lng2, lat2] = pts[i];
    const midLat = ((lat1 + lat2) / 2) * DEG2RAD;
    const dx = (lng2 - lng1) * Math.cos(midLat);
    const dy = lat2 - lat1;
    cum[i] = cum[i - 1] + Math.hypot(dx, dy);
  }
  return { cum, total: cum[cum.length - 1] ?? 0 };
}

function lerp(a: LngLat, b: LngLat, t: number): LngLat {
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
}

/** Interpolate the geographic point that sits `dist` along the path. */
export function pointAtDistance(
  pts: LngLat[],
  cum: number[],
  dist: number,
): LngLat {
  const total = cum[cum.length - 1] ?? 0;
  if (pts.length === 0) return [0, 0];
  if (dist <= 0) return pts[0];
  if (dist >= total) return pts[pts.length - 1];
  let hi = 1;
  while (hi < cum.length && cum[hi] < dist) hi += 1;
  const lo = hi - 1;
  const span = cum[hi] - cum[lo];
  const t = span > 0 ? (dist - cum[lo]) / span : 0;
  return lerp(pts[lo], pts[hi], t);
}

/**
 * Resample a route to at most `maxPoints` vertices, evenly by arc length, so a
 * dense road polyline (hundreds of points) stays cheap to project every frame
 * while still tracing the road's curve. Fewer than `maxPoints` is returned
 * unchanged.
 */
export function resamplePath(pts: LngLat[], maxPoints: number): LngLat[] {
  if (pts.length <= maxPoints || maxPoints < 2) return pts;
  const { cum, total } = cumulativeLengths(pts);
  if (total <= 0) return [pts[0], pts[pts.length - 1]];
  const out: LngLat[] = [];
  for (let i = 0; i < maxPoints; i += 1) {
    out.push(pointAtDistance(pts, cum, (total * i) / (maxPoints - 1)));
  }
  return out;
}

/** Cumulative Euclidean length along a pixel-space path. */
export function pixelCumulative(pts: XY[]): { cum: number[]; total: number } {
  const cum: number[] = new Array(pts.length).fill(0);
  for (let i = 1; i < pts.length; i += 1) {
    cum[i] =
      cum[i - 1] +
      Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
  }
  return { cum, total: cum[cum.length - 1] ?? 0 };
}

export interface ChevronSample {
  x: number;
  y: number;
  angle: number; // radians, direction of travel (origin → destination)
}

/**
 * The pixel position and heading of the route at pixel-distance `d`, for
 * placing a chevron that points the way the trip is going. Returns null for an
 * out-of-range distance or a degenerate path.
 */
export function sampleChevron(
  pts: XY[],
  cum: number[],
  d: number,
): ChevronSample | null {
  const total = cum[cum.length - 1] ?? 0;
  if (pts.length < 2 || d < 0 || d > total) return null;
  let hi = 1;
  while (hi < cum.length && cum[hi] < d) hi += 1;
  const lo = hi - 1;
  const span = cum[hi] - cum[lo];
  const t = span > 0 ? (d - cum[lo]) / span : 0;
  const [x0, y0] = pts[lo];
  const [x1, y1] = pts[hi];
  return {
    x: x0 + (x1 - x0) * t,
    y: y0 + (y1 - y0) * t,
    angle: Math.atan2(y1 - y0, x1 - x0),
  };
}
