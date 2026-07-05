import { useEffect, useMemo, useRef, useState } from "react";

import { wgs84ToGcj02 } from "@/lib/coords";
import {
  buildTripGeometry,
  computeCandidatePins,
  computeSelectedFocus,
  type CoordSystem,
  type LatLng,
} from "@/lib/trip-geometry";
import type { Day, Place, Trip } from "@/lib/types";
import { useUIStore } from "@/stores/ui";
import { AmapPreviewPanel } from "./AmapPreviewPanel";

interface Props {
  trip: Trip;
  apiKey: string;
}

// The Amap JS SDK attaches a global `AMap`; it ships no typings, so the SDK
// surface is treated as `any`. Coordinates everywhere in Amap are [lng, lat]
// in GCJ-02 — the opposite order from Google and from our `{ lat, lng }` model.
declare global {
  interface Window {
    AMap?: any;
    _AMapSecurityConfig?: { securityJsCode?: string };
  }
}

const DEFAULT_CENTER: [number, number] = [116.397, 39.908]; // [lng, lat] — Beijing

let amapLoader: Promise<any> | null = null;

function loadAmap(key: string): Promise<any> {
  if (typeof window === "undefined") {
    return Promise.reject(new Error("Amap can only load in the browser"));
  }
  if (window.AMap) return Promise.resolve(window.AMap);
  if (amapLoader) return amapLoader;
  amapLoader = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = `https://webapi.amap.com/maps?v=2.0&key=${encodeURIComponent(key)}`;
    script.async = true;
    script.onload = () => {
      if (window.AMap) resolve(window.AMap);
      else reject(new Error("Amap script loaded but window.AMap is missing"));
    };
    script.onerror = () => {
      amapLoader = null;
      reject(new Error("Failed to load the Amap script"));
    };
    document.head.appendChild(script);
  });
  return amapLoader;
}

function useAmap(key: string): { AMap: any | null; error: string | null } {
  const [AMap, setAMap] = useState<any | null>(
    typeof window !== "undefined" ? (window.AMap ?? null) : null,
  );
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!key) return;
    if (window.AMap) {
      setAMap(window.AMap);
      return;
    }
    let cancelled = false;
    loadAmap(key)
      .then((a) => !cancelled && setAMap(a))
      .catch((e) => !cancelled && setError(String(e?.message ?? e)));
    return () => {
      cancelled = true;
    };
  }, [key]);

  return { AMap, error };
}

/** Shift a point to GCJ-02 for Amap unless it was explicitly tagged that way. */
function toGcj(pt: LatLng, system: CoordSystem): LatLng {
  return system === "gcj02" ? pt : wgs84ToGcj02(pt.lat, pt.lng);
}

/** GCJ-02 LatLng → Amap [lng, lat] tuple. */
function toLngLat(pt: LatLng): [number, number] {
  return [pt.lng, pt.lat];
}

function makeMarkerEl(
  label: number,
  color: string,
  selected: boolean,
  tooltip: string,
): HTMLDivElement {
  const size = selected ? 28 : 22;
  const el = document.createElement("div");
  el.textContent = String(label);
  el.title = tooltip;
  Object.assign(el.style, {
    width: `${size}px`,
    height: `${size}px`,
    borderRadius: "50%",
    background: color,
    border: "2px solid #ffffff",
    boxShadow: "0 1px 3px rgba(0,0,0,0.35)",
    color: "#ffffff",
    fontWeight: "700",
    fontSize: `${selected ? 13 : 11}px`,
    lineHeight: "1",
    fontFamily:
      "ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, sans-serif",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    cursor: "pointer",
    userSelect: "none",
    fontVariantNumeric: "tabular-nums",
  } as Partial<CSSStyleDeclaration>);
  return el;
}

function makeCandidateEl(name: string): HTMLDivElement {
  const el = document.createElement("div");
  el.title = name;
  Object.assign(el.style, {
    width: "14px",
    height: "14px",
    borderRadius: "50%",
    background: "#ffffff",
    border: "2.5px solid rgba(100, 116, 139, 0.9)",
    boxShadow: "0 1px 2px rgba(0,0,0,0.25)",
    cursor: "pointer",
  } as Partial<CSSStyleDeclaration>);
  return el;
}

function makeArrowEl(): HTMLDivElement {
  const el = document.createElement("div");
  // Small white chevron pointing up (north); rotated per heading via setAngle.
  el.innerHTML =
    '<svg width="12" height="12" viewBox="-6 -6 12 12" aria-hidden="true">' +
    '<path d="M -3.2,2.4 L 0,-3.2 L 3.2,2.4" fill="none" stroke="#ffffff" ' +
    'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  Object.assign(el.style, {
    width: "12px",
    height: "12px",
    pointerEvents: "none",
    filter: "drop-shadow(0 0 1px rgba(0,0,0,0.6))",
  } as Partial<CSSStyleDeclaration>);
  return el;
}

export function AmapTripMap({ trip, apiKey }: Props) {
  const { AMap, error } = useAmap(apiKey);
  const { expandedDayDate, hoveredItemId, selectedItemId, setSelectedItem } =
    useUIStore();

  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<any>(null);
  const [mapReady, setMapReady] = useState(false);
  // Overlays we currently own, so we can clear them on every rebuild.
  const overlaysRef = useRef<any[]>([]);
  // Markers + route lines only (candidates excluded) — the default fit target.
  const fitTargetsRef = useRef<any[]>([]);
  // itemId → route polyline, for fitting the view to a selected leg.
  const segByItemRef = useRef<Map<string, any>>(new Map());
  // requestAnimationFrame id for the moving direction arrows.
  const animRef = useRef<number | null>(null);

  const focusDay: Day | null = useMemo(() => {
    if (!expandedDayDate) return null;
    return trip.days.find((d) => d.date === expandedDayDate) ?? null;
  }, [expandedDayDate, trip.days]);

  const { segments, markers } = useMemo(
    () => buildTripGeometry(trip, { focusDay, hoveredItemId, selectedItemId }),
    [trip, focusDay, hoveredItemId, selectedItemId],
  );
  const candidatePins = useMemo(() => computeCandidatePins(trip), [trip]);

  // Selected-place context for the preview panel.
  const selectedPlaceContext: {
    place: Place;
    title: string;
    source: "itinerary" | "candidate";
  } | null = useMemo(() => {
    if (!selectedItemId) return null;

    // Scan itinerary items first
    for (const day of trip.days) {
      for (const item of day.items) {
        if (item.id !== selectedItemId) continue;
        if (item.place_id && trip.places[item.place_id]) {
          return {
            place: trip.places[item.place_id],
            title: item.title,
            source: "itinerary" as const,
          };
        }
        if (item.from_place_id && trip.places[item.from_place_id]) {
          return {
            place: trip.places[item.from_place_id],
            title: item.title,
            source: "itinerary" as const,
          };
        }
        if (item.to_place_id && trip.places[item.to_place_id]) {
          return {
            place: trip.places[item.to_place_id],
            title: item.title,
            source: "itinerary" as const,
          };
        }
        return null;
      }
    }

    // Fallback: candidate pins (Place[] — keyed by .id)
    for (const p of candidatePins) {
      if (p.id === selectedItemId) {
        return {
          place: p,
          title: p.name,
          source: "candidate" as const,
        };
      }
    }

    return null;
  }, [selectedItemId, trip, candidatePins]);
  const selectedFocus = useMemo(
    () => computeSelectedFocus(trip, selectedItemId),
    [trip, selectedItemId],
  );

  // --- Map init (once the SDK + container are ready) ---------------------
  useEffect(() => {
    if (!AMap || !containerRef.current || mapRef.current) return;
    const map = new AMap.Map(containerRef.current, {
      zoom: 11,
      center: DEFAULT_CENTER,
      viewMode: "2D",
      mapStyle: "amap://styles/normal",
    });
    mapRef.current = map;
    setMapReady(true);
    return () => {
      map.destroy?.();
      mapRef.current = null;
      setMapReady(false);
    };
  }, [AMap]);

  // --- Rebuild overlays whenever the itinerary or selection changes ------
  useEffect(() => {
    const map = mapRef.current;
    if (!AMap || !map || !mapReady) return;

    if (animRef.current != null) {
      cancelAnimationFrame(animRef.current);
      animRef.current = null;
    }
    if (overlaysRef.current.length) map.remove(overlaysRef.current);
    overlaysRef.current = [];
    fitTargetsRef.current = [];
    segByItemRef.current = new Map();

    // Route polylines are stored as WGS-84 and shifted to GCJ-02 for Amap.
    for (const seg of segments) {
      const path = seg.path.map((p) => toLngLat(toGcj(p, seg.coordSystem)));
      const line = new AMap.Polyline({
        path,
        strokeColor: seg.color,
        strokeOpacity: seg.isFlight ? 0.7 : 0.95,
        strokeWeight: seg.isFlight ? 7 : 9,
        lineJoin: "round",
        lineCap: "round",
        zIndex: 40,
      });
      map.add(line);
      overlaysRef.current.push(line);
      fitTargetsRef.current.push(line);
      segByItemRef.current.set(seg.itemId, line);
    }

    // Flowing white chevrons along each driving route — pixel-based animation
    // that mirrors Google's repeating-arrow icon style.  All spacing and
    // speed are in SCREEN pixels so the visual is identical at every zoom,
    // just like Google's polyline `icons[0].offset` + `repeat: "16px"`.
    try {
      const SPACING_PX = 16; // Google: repeat "16px"
      const SPEED_PX_PER_S = 10; // Google: 0.3px/30ms ≈ 10px/s
      const WRAP_PX = 32; // 2× spacing for seamless loop
      const TICK_MS = 30;

      type Seg = {
        pts: [number, number][]; // [lng, lat] path in GCJ-02
        arrows: { marker: any }[];
      };
      const segs: Seg[] = [];
      for (const seg of segments) {
        if (seg.isFlight) continue;
        const pts = seg.path.map((p) => toLngLat(toGcj(p, seg.coordSystem)));
        if (pts.length < 2) continue;
        segs.push({ pts, arrows: [] });
      }

      if (segs.length) {
        // Interpolate at pixel-distance d along the projected pixel path.
        const interpPx = (
          pxPath: { x: number; y: number }[],
          cum: number[],
          d: number,
        ): { x: number; y: number; angle: number } => {
          let i = 1;
          while (i < cum.length && cum[i] < d) i++;
          if (i >= pxPath.length) i = pxPath.length - 1;
          const segLen = cum[i] - cum[i - 1] || 1;
          const local = Math.max(0, Math.min(1, (d - cum[i - 1]) / segLen));
          const p0 = pxPath[i - 1];
          const p1 = pxPath[i];
          const x = p0.x + (p1.x - p0.x) * local;
          const y = p0.y + (p1.y - p0.y) * local;
          // Screen y is inverted (down = +y), so north = −y.
          // atan2(Δx, −Δy) → degrees clockwise from north, matching setAngle.
          const angle =
            (Math.atan2(p1.x - p0.x, -(p1.y - p0.y)) * 180) / Math.PI;
          return { x, y, angle };
        };

        let pxOffset = 0;
        let lastUpdate = performance.now();

        const tick = (now: number) => {
          if (now - lastUpdate >= TICK_MS) {
            const dt = (now - lastUpdate) / 1000;
            lastUpdate = now;
            pxOffset = (pxOffset + SPEED_PX_PER_S * dt) % WRAP_PX;

            for (const sg of segs) {
              // Project geographic path → pixel coordinates at current zoom.
              const pxPath = sg.pts.map((p) => {
                const px = map.lngLatToContainer(p);
                return { x: (px as any).x, y: (px as any).y };
              });

              // Cumulative pixel distances.
              const cum = [0];
              let total = 0;
              for (let i = 1; i < pxPath.length; i++) {
                total += Math.hypot(
                  pxPath[i].x - pxPath[i - 1].x,
                  pxPath[i].y - pxPath[i - 1].y,
                );
                cum.push(total);
              }

              const need =
                total > 0 ? Math.max(1, Math.ceil(total / SPACING_PX)) : 0;

              // Grow arrow pool on demand (lazy, no pre-allocation).
              while (sg.arrows.length < need) {
                const marker = new AMap.Marker({
                  position: sg.pts[0],
                  content: makeArrowEl(),
                  anchor: "center",
                  zIndex: 130,
                  angle: 0,
                  clickable: false,
                  bubble: true,
                });
                map.add(marker);
                overlaysRef.current.push(marker);
                sg.arrows.push({ marker });
              }

              for (let k = 0; k < sg.arrows.length; k++) {
                if (k < need) {
                  const d = (k * SPACING_PX + pxOffset) % total;
                  const { x, y, angle } = interpPx(pxPath, cum, d);
                  const ll = map.containerToLngLat(new AMap.Pixel(x, y));
                  if (ll) {
                    sg.arrows[k].marker.setPosition(ll);
                    sg.arrows[k].marker.setAngle(angle);
                    sg.arrows[k].marker.show();
                  }
                } else {
                  sg.arrows[k].marker.hide();
                }
              }
            }
          }
          animRef.current = requestAnimationFrame(tick);
        };
        animRef.current = requestAnimationFrame(tick);
      }
    } catch {
      // Best-effort: the static route line is already drawn if this fails.
    }

    // Numbered itinerary markers.
    for (const m of markers) {
      if (m.place.lat == null || m.place.lng == null) continue;
      const focusedMember =
        m.members.find((x) => x.itemId === selectedItemId) ??
        m.members.find((x) => x.itemId === hoveredItemId);
      const displaySeq = focusedMember?.seq ?? m.smallestSeq;
      const tooltip = `${m.place.name}\n${m.members
        .map((x) => `${x.seq}. ${x.title}`)
        .join("\n")}`;
      const gcj = wgs84ToGcj02(m.place.lat, m.place.lng);
      const el = makeMarkerEl(displaySeq, m.color, m.selected, tooltip);
      const marker = new AMap.Marker({
        position: toLngLat(gcj),
        content: el,
        anchor: "center",
        zIndex: m.selected ? 120 : 100,
      });
      const target = focusedMember ?? m.members[0];
      marker.on("click", () => setSelectedItem(target.itemId));
      map.add(marker);
      overlaysRef.current.push(marker);
      fitTargetsRef.current.push(marker);
    }

    // Candidate pins (the unused POI bank) — faint, not part of the fit view.
    for (const p of candidatePins) {
      if (p.lat == null || p.lng == null) continue;
      const gcj = wgs84ToGcj02(p.lat, p.lng);
      const el = makeCandidateEl(p.name);
      const marker = new AMap.Marker({
        position: toLngLat(gcj),
        content: el,
        anchor: "center",
        zIndex: 60,
      });
      marker.on("click", () => setSelectedItem(p.id));
      map.add(marker);
      overlaysRef.current.push(marker);
    }
    return () => {
      if (animRef.current != null) {
        cancelAnimationFrame(animRef.current);
        animRef.current = null;
      }
    };
  }, [
    AMap,
    mapReady,
    segments,
    markers,
    candidatePins,
    selectedItemId,
    hoveredItemId,
    setSelectedItem,
  ]);

  // --- Camera: focus the selection, else fit the whole itinerary ---------
  useEffect(() => {
    const map = mapRef.current;
    if (!AMap || !map || !mapReady) return;

    if (selectedFocus?.kind === "point") {
      const g = wgs84ToGcj02(selectedFocus.point.lat, selectedFocus.point.lng);
      map.setZoomAndCenter(16, toLngLat(g));
      return;
    }
    if (selectedFocus?.kind === "path") {
      const line = segByItemRef.current.get(selectedItemId ?? "");
      if (line) {
        map.setFitView([line], false, [60, 60, 60, 60]);
        return;
      }
      const pts = selectedFocus.path.map((p) =>
        toLngLat(toGcj(p, selectedFocus.coordSystem)),
      );
      if (pts.length >= 2) {
        const bounds = new AMap.Bounds(pts[0], pts[0]);
        for (const pt of pts) bounds.extend(pt);
        map.setBounds(bounds, false, [60, 60, 60, 60]);
        return;
      }
    }

    if (fitTargetsRef.current.length) {
      map.setFitView(fitTargetsRef.current, false, [48, 48, 48, 48]);
    }
  }, [AMap, mapReady, selectedFocus, selectedItemId, segments, markers]);

  if (error) {
    return (
      <div className="h-full w-full flex items-center justify-center bg-zinc-100 dark:bg-zinc-900 p-8 text-center">
        <div>
          <div className="font-medium mb-1 text-zinc-700 dark:text-zinc-200">
            高德地图加载失败 / Amap failed to load
          </div>
          <div className="text-xs text-zinc-500">{error}</div>
          <div className="text-xs text-zinc-500 mt-2">
            Check <code>AMAP_JS_KEY</code> in <code>.env</code> and make sure
            the key's domain whitelist allows this host.
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="relative h-full w-full">
      <div ref={containerRef} className="h-full w-full" />
      {!mapReady && (
        <div className="absolute inset-0 flex items-center justify-center bg-zinc-100/80 dark:bg-zinc-900/80">
          <div className="text-zinc-500 text-sm">加载高德地图…</div>
        </div>
      )}
      {selectedPlaceContext && (
        <AmapPreviewPanel
          place={selectedPlaceContext.place}
          title={selectedPlaceContext.title}
          onClose={() => setSelectedItem(null)}
        />
      )}
    </div>
  );
}
