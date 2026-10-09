import { useEffect, useMemo, useRef, useState } from "react";

import { wgs84ToGcj02 } from "@/lib/coords";
import {
  type LngLat,
  pixelCumulative,
  resamplePath,
  sampleChevron,
  type XY,
} from "@/lib/flow-line";
import {
  buildTripGeometry,
  computeCandidatePins,
  computeFloatingTeleportLabels,
  computeSelectedFocus,
  type CoordSystem,
  formatDurationMinutes,
  type LatLng,
  segmentGlyph,
  visibleMidpoint,
} from "@/lib/trip-geometry";
import type { Day, Place, Trip } from "@/lib/types";
import { viewportKey } from "@/lib/viewport-key";
import { amapLang, pickLocalized } from "@/lib/i18n/locale";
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

function makeSegLabelEl(
  text: string,
  color: string,
  glyph: string,
): HTMLDivElement {
  const el = document.createElement("div");
  el.textContent = `${glyph} ${text}`;
  Object.assign(el.style, {
    display: "inline-flex",
    alignItems: "center",
    padding: "1px 6px",
    borderRadius: "9999px",
    background: "rgba(255,255,255,0.94)",
    color,
    border: `1px solid ${color}`,
    fontSize: "10px",
    fontWeight: "600",
    lineHeight: "1.4",
    whiteSpace: "nowrap",
    boxShadow: "0 1px 2px rgba(0,0,0,0.18)",
    fontVariantNumeric: "tabular-nums",
    pointerEvents: "none",
    userSelect: "none",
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

// --- Flowing-chevron animation ---------------------------------------------
// A canvas overlay draws white chevrons in SCREEN-PIXEL space, exactly like
// Google Directions: chevrons repeat every FLOW_SPACING_PX pixels and slide at
// FLOW_SPEED_PX_PER_MS pixels/ms. Because both spacing and speed are in pixels,
// the flow keeps a constant on-screen cadence at every zoom level — the
// zoom-adaptive behavior Amap's geo-space lines could never match.
// Match Google Directions' chevron symbol exactly: the SVG path
// "M -2,1.5 L 0,-2 L 2,1.5" repeated every 16px, animated in pixels. Its shape
// is tip forward 2, arms back 1.5 and ±2 to the side, scaled up slightly for
// legibility on the Amap raster; stroke ~1.8px white, no heavy shadow.
const FLOW_SPACING_PX = 16; // Google's repeat distance
const FLOW_SPEED_PX_PER_MS = 0.011; // ~11 px/s, Google's flow pace
const FLOW_CHEVRON_SCALE = 1.6; // multiplier on the unit chevron
const FLOW_CHEVRON_WIDTH = 1.9; // stroke width, px
const FLOW_MAX_VERTICES = 256; // resample cap per route (base line + chevrons share it)
const FLOW_CULL_MARGIN = 60; // px slack before a route is skipped off-screen

function pixelOf(map: any, ll: any): XY {
  const p = map.lngLatToContainer(ll);
  const x = typeof p.getX === "function" ? p.getX() : p.x;
  const y = typeof p.getY === "function" ? p.getY() : p.y;
  return [x, y];
}

function drawChevron(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  angle: number,
  scale: number,
): void {
  const fx = Math.cos(angle); // forward (direction of travel)
  const fy = Math.sin(angle);
  const px = -fy; // perpendicular
  const py = fx;
  // Google symbol points relative to the on-line anchor: tip +2 forward, arms
  // -1.5 back and ±2 sideways.
  const tipX = x + fx * 2 * scale;
  const tipY = y + fy * 2 * scale;
  const backFX = x - fx * 1.5 * scale;
  const backFY = y - fy * 1.5 * scale;
  ctx.beginPath();
  ctx.moveTo(backFX + px * 2 * scale, backFY + py * 2 * scale);
  ctx.lineTo(tipX, tipY);
  ctx.lineTo(backFX - px * 2 * scale, backFY - py * 2 * scale);
  ctx.stroke();
}

/**
 * Draw every route — its colored base line AND the flowing white chevrons — on
 * a single `AMap.CustomLayer` canvas that lives INSIDE the map's layer stack.
 * Because the chevrons are painted on the same layer as their line (and that
 * layer sits above the tiles but below the marker/bubble DOM), a chevron can
 * never float above the route it belongs to, above a duration bubble, or above
 * the provider toggle — it is bound to its route, exactly like Google's icons.
 *
 * The layer is added to the map (so AMap positions/redraws it on pan-zoom) and
 * an rAF loop drives the flow animation by re-rendering each frame.
 */
function startChevronFlow(
  AMap: any,
  map: any,
  flowSegsRef: { current: { lls: any[]; color: string; teleport: boolean }[] },
  rafRef: { current: number | null },
  layerRef: { current: any },
): void {
  if (rafRef.current != null) {
    cancelAnimationFrame(rafRef.current);
    rafRef.current = null;
  }
  if (layerRef.current) {
    map.remove(layerRef.current);
    layerRef.current = null;
  }

  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  const draw = (): void => {
    const size = map.getSize();
    const w =
      typeof size.getWidth === "function" ? size.getWidth() : size.width;
    const h =
      typeof size.getHeight === "function" ? size.getHeight() : size.height;
    const dpr = window.devicePixelRatio || 1;
    if (
      canvas.width !== Math.round(w * dpr) ||
      canvas.height !== Math.round(h * dpr)
    ) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      canvas.style.width = `${w}px`;
      canvas.style.height = `${h}px`;
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.lineCap = "round";
    ctx.lineJoin = "round";

    const offset = (performance.now() * FLOW_SPEED_PX_PER_MS) % FLOW_SPACING_PX;
    for (const seg of flowSegsRef.current) {
      const pts: XY[] = new Array(seg.lls.length);
      let minX = Infinity;
      let minY = Infinity;
      let maxX = -Infinity;
      let maxY = -Infinity;
      for (let i = 0; i < seg.lls.length; i += 1) {
        const xy = pixelOf(map, seg.lls[i]);
        pts[i] = xy;
        if (xy[0] < minX) minX = xy[0];
        if (xy[0] > maxX) maxX = xy[0];
        if (xy[1] < minY) minY = xy[1];
        if (xy[1] > maxY) maxY = xy[1];
      }
      if (
        maxX < -FLOW_CULL_MARGIN ||
        minX > w + FLOW_CULL_MARGIN ||
        maxY < -FLOW_CULL_MARGIN ||
        minY > h + FLOW_CULL_MARGIN
      ) {
        continue;
      }
      // Colored route body, then chevrons on top — same layer, so the chevrons
      // ride inside their own line.
      ctx.globalAlpha = seg.teleport ? 0.6 : 0.92;
      ctx.strokeStyle = seg.color;
      ctx.lineWidth = seg.teleport ? 6 : 9;
      ctx.beginPath();
      ctx.moveTo(pts[0][0], pts[0][1]);
      for (let i = 1; i < pts.length; i += 1) ctx.lineTo(pts[i][0], pts[i][1]);
      ctx.stroke();

      ctx.globalAlpha = 1;
      ctx.strokeStyle = "rgba(255,255,255,0.95)";
      ctx.lineWidth = FLOW_CHEVRON_WIDTH;
      const { cum, total } = pixelCumulative(pts);
      for (let d = offset; d < total; d += FLOW_SPACING_PX) {
        const s = sampleChevron(pts, cum, d);
        if (s) drawChevron(ctx, s.x, s.y, s.angle, FLOW_CHEVRON_SCALE);
      }
    }
    ctx.globalAlpha = 1;
  };

  // zIndex above the base tiles/roads but BELOW Amap's marker DOM pane, which
  // sits at z-index 120 and holds every numbered stop + duration bubble. 50
  // keeps the route/chevrons over the map but under all markers and bubbles.
  const layer = new AMap.CustomLayer(canvas, {
    zIndex: 50,
    alwaysRender: true,
  });
  layer.render = draw;
  map.add(layer);
  layerRef.current = layer;

  const tick = (): void => {
    draw();
    rafRef.current = requestAnimationFrame(tick);
  };
  rafRef.current = requestAnimationFrame(tick);
}

const amapStyle = (dark: boolean): string =>
  dark ? "amap://styles/dark" : "amap://styles/normal";

export function AmapTripMap({ trip, apiKey }: Props) {
  const { AMap, error } = useAmap(apiKey);
  const {
    expandedDayDate,
    hoveredItemId,
    selectedItemId,
    setSelectedItem,
    locale,
    isDark,
  } = useUIStore();

  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<any>(null);
  const [mapReady, setMapReady] = useState(false);
  // Overlays we currently own, so we can clear them on every rebuild.
  const overlaysRef = useRef<any[]>([]);
  // Markers + route lines only (candidates excluded) — the default fit target.
  const fitTargetsRef = useRef<any[]>([]);
  // itemId → route polyline, for fitting the view to a selected leg.
  const segByItemRef = useRef<Map<string, any>>(new Map());
  // Flowing-chevron animation: a canvas overlay + rAF that draws white
  // Google-style chevrons in screen-pixel space (zoom-adaptive) over each road
  // route. flowSegsRef holds the resampled Amap LngLat objects to project.
  const flowRafRef = useRef<number | null>(null);
  // The route + chevrons live on an AMap.CustomLayer inside the map's own layer
  // stack (above tiles, below markers/bubbles/UI), so chevrons are bound to
  // their route and can never float over the toggle, cards, or bubbles.
  const chevronLayerRef = useRef<any>(null);
  const flowSegsRef = useRef<
    { lls: any[]; color: string; teleport: boolean }[]
  >([]);
  // Travel-time labels that reposition to the visible middle of their route as
  // the map pans/zooms (like Google): each holds its marker + the route's GCJ
  // path to recompute the visible midpoint against the current viewport.
  const segLabelsRef = useRef<{ marker: any; gcjPath: LatLng[] }[]>([]);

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
    title_en?: string | null;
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
            title_en: item.title_en,
            source: "itinerary" as const,
          };
        }
        if (item.from_place_id && trip.places[item.from_place_id]) {
          return {
            place: trip.places[item.from_place_id],
            title: item.title,
            title_en: item.title_en,
            source: "itinerary" as const,
          };
        }
        if (item.to_place_id && trip.places[item.to_place_id]) {
          return {
            place: trip.places[item.to_place_id],
            title: item.title,
            title_en: item.title_en,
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
          title_en: p.name_en,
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
      mapStyle: amapStyle(useUIStore.getState().isDark),
      lang: amapLang(useUIStore.getState().locale),
    });
    mapRef.current = map;
    // ONE persistent chevron layer + animation for the map's whole lifetime.
    // Rebuilds only swap the data in flowSegsRef; we never recreate the layer,
    // so there's never an orphaned canvas left frozen on screen (that stale
    // canvas was the "ghost" of the full route that lingered when zooming).
    if (AMap.CustomLayer) {
      startChevronFlow(AMap, map, flowSegsRef, flowRafRef, chevronLayerRef);
    }
    setMapReady(true);
    return () => {
      if (flowRafRef.current != null) {
        cancelAnimationFrame(flowRafRef.current);
        flowRafRef.current = null;
      }
      if (chevronLayerRef.current) {
        map.remove(chevronLayerRef.current);
        chevronLayerRef.current = null;
      }
      map.destroy?.();
      mapRef.current = null;
      setMapReady(false);
    };
  }, [AMap]);

  // --- Live label-language switch (Amap supports zh_cn / en / zh_en) -----
  useEffect(() => {
    if (!mapReady) return;
    mapRef.current?.setLang?.(amapLang(locale));
  }, [locale, mapReady]);

  // --- Live dark/light basemap switch (Amap setMapStyle is hot-swappable) -
  useEffect(() => {
    if (!mapReady) return;
    mapRef.current?.setMapStyle?.(amapStyle(isDark));
  }, [isDark, mapReady]);

  // --- Rebuild overlays whenever the itinerary or selection changes ------
  useEffect(() => {
    const map = mapRef.current;
    if (!AMap || !map || !mapReady) return;

    if (overlaysRef.current.length) map.remove(overlaysRef.current);
    overlaysRef.current = [];
    fitTargetsRef.current = [];
    segByItemRef.current = new Map();

    // Route polylines are stored as WGS-84 and shifted to GCJ-02 for Amap.
    // Both road routes and teleport legs (plane/train) get flowing chevrons; the
    // difference is only the base line under them — a road is a heavier solid
    // body, a teleport leg a lighter thinner solid line (no ugly dashes).
    //
    // The base line and the chevrons are drawn from the SAME resampled points,
    // so the chevrons ride exactly inside the line at every zoom level (drawing
    // the base from the full-detail path while sampling chevrons from a
    // reduced one made them drift off the curve when zoomed in). The line is
    // also wide enough that the chevrons sit inside it, like Google.
    const flowSegs: { lls: any[]; color: string; teleport: boolean }[] = [];
    const segLabels: { marker: any; gcjPath: LatLng[] }[] = [];
    for (const seg of segments) {
      const path = seg.path.map((p) => toLngLat(toGcj(p, seg.coordSystem)));
      if (path.length < 2) continue;
      const resampled = resamplePath(path as LngLat[], FLOW_MAX_VERTICES);
      // The visible line is drawn on the chevron CustomLayer; this polyline is
      // invisible and kept only as a fit/selection handle (setFitView + the
      // selected-leg camera use its bounds).
      const base = new AMap.Polyline({
        path: resampled,
        strokeOpacity: 0,
        strokeWeight: 10,
        zIndex: 40,
      });
      map.add(base);
      overlaysRef.current.push(base);
      fitTargetsRef.current.push(base);
      segByItemRef.current.set(seg.itemId, base);
      flowSegs.push({
        lls: resampled.map(([lng, lat]) => new AMap.LngLat(lng, lat)),
        color: seg.color,
        teleport: seg.isTeleport,
      });

      // Per-leg travel-time label — always visible, at the geometric MIDDLE of
      // the route (never an endpoint), repositioned to the visible middle as
      // the map moves (see repositionSegLabels). glyph is mode-aware.
      const durText = formatDurationMinutes(seg.durationMinutes);
      if (durText) {
        const gcjPath: LatLng[] = resampled.map(([lng, lat]) => ({ lat, lng }));
        const mid = visibleMidpoint(gcjPath, null) ?? gcjPath[0];
        const label = new AMap.Marker({
          position: [mid.lng, mid.lat],
          content: makeSegLabelEl(durText, seg.color, segmentGlyph(seg)),
          anchor: "center",
          zIndex: 90,
          bubble: true,
        });
        map.add(label);
        overlaysRef.current.push(label);
        segLabels.push({ marker: label, gcjPath });
      }
    }

    // Floating time labels for undrawn teleport legs (arrival flight / train
    // out): one in-trip endpoint only, so anchor at the city they touch. Shared
    // with the Google renderer so both maps show identical bubbles.
    for (const fl of computeFloatingTeleportLabels(trip)) {
      const gcj = wgs84ToGcj02(fl.position.lat, fl.position.lng);
      const label = new AMap.Marker({
        position: toLngLat(gcj),
        content: makeSegLabelEl(fl.text, fl.color, fl.glyph),
        anchor: "center",
        offset: new AMap.Pixel(0, -26),
        zIndex: 91,
        bubble: true,
      });
      map.add(label);
      overlaysRef.current.push(label);
    }

    // Swap the data the persistent chevron layer reads each frame; the layer
    // and its rAF are owned by the map-init effect, so nothing is recreated.
    flowSegsRef.current = flowSegs;
    segLabelsRef.current = segLabels;

    // Reposition each travel-time label to the middle of the route stretch
    // that's currently on-screen, and hide labels whose route is fully off
    // screen — the same "smart" behavior Google gets from its viewport bounds.
    const repositionSegLabels = (): void => {
      const b = map.getBounds?.();
      const inside = b
        ? (p: LatLng) => b.contains(new AMap.LngLat(p.lng, p.lat))
        : null;
      for (const { marker, gcjPath } of segLabelsRef.current) {
        const mid = visibleMidpoint(gcjPath, inside);
        if (!mid) {
          marker.hide();
          continue;
        }
        marker.show();
        marker.setPosition([mid.lng, mid.lat]);
      }
    };
    repositionSegLabels();
    map.on("mapmove", repositionSegLabels);
    map.on("zoomchange", repositionSegLabels);
    map.on("moveend", repositionSegLabels);
    map.on("zoomend", repositionSegLabels);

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
      map.off("mapmove", repositionSegLabels);
      map.off("zoomchange", repositionSegLabels);
      map.off("moveend", repositionSegLabels);
      map.off("zoomend", repositionSegLabels);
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
    focusDay,
    locale,
  ]);

  // --- Camera: focus the selection, else fit the whole itinerary ---------
  // Keyed on the framed geometry (see viewport-key.ts) so a live plan refresh
  // or a hover restyle with unchanged geometry keeps the user's camera.
  const cameraKey: string = useMemo(
    () => viewportKey(selectedFocus, markers, segments, false),
    [selectedFocus, markers, segments],
  );
  const focusRef = useRef(selectedFocus);
  focusRef.current = selectedFocus;
  useEffect(() => {
    const map = mapRef.current;
    if (!AMap || !map || !mapReady) return;
    const selectedFocus = focusRef.current;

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
  }, [AMap, mapReady, selectedItemId, cameraKey]);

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
          title={
            selectedPlaceContext.title != null
              ? pickLocalized(
                  selectedPlaceContext.title,
                  selectedPlaceContext.title_en,
                  locale,
                )
              : undefined
          }
          onClose={() => setSelectedItem(null)}
        />
      )}
    </div>
  );
}
