import {
  GoogleMap,
  OverlayView,
  PolylineF,
  useJsApiLoader,
} from "@react-google-maps/api";
import { useEffect, useMemo, useRef, useState } from "react";

import { StreetViewPanel } from "./StreetViewPanel";
import {
  buildTripGeometry,
  computeCandidatePins,
  computeFloatingTeleportLabels,
  computeSelectedFocus,
  computeSelectedPlaceContext,
  formatDurationMinutes,
  type LatLng,
  type RenderedMarker,
  segmentGlyph,
  visibleMidpoint,
} from "@/lib/trip-geometry";
import {
  bcp47,
  googleRegion,
  pickLocalized,
  type Locale,
} from "@/lib/i18n/locale";
import type { Day, Place, Trip } from "@/lib/types";
import { viewportKey } from "@/lib/viewport-key";
import { useUIStore } from "@/stores/ui";

interface Props {
  trip: Trip;
  apiKey: string;
}

const DEFAULT_CENTER = { lat: 21.3099, lng: -157.8581 };
const MAP_CONTAINER_STYLE = { width: "100%", height: "100%" };
const FLY_DURATION_MS = 600;
const ZOOM_MAX = 18;
const STAY_LABEL_MIN_MINUTES = 20;

const easeInOutCubic = (t: number): number =>
  t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;

function getZoomForBounds(
  bounds: google.maps.LatLngBounds,
  mapWidth: number,
  mapHeight: number,
): number {
  const WORLD_DIM = 256;
  const latRad = (lat: number): number => {
    const sin = Math.sin((lat * Math.PI) / 180);
    const radX2 = Math.log((1 + sin) / (1 - sin)) / 2;
    return Math.max(Math.min(radX2, Math.PI), -Math.PI) / 2;
  };
  const ne = bounds.getNorthEast();
  const sw = bounds.getSouthWest();
  const latFraction = (latRad(ne.lat()) - latRad(sw.lat())) / Math.PI;
  let lngDiff = ne.lng() - sw.lng();
  if (lngDiff < 0) lngDiff += 360;
  const lngFraction = lngDiff / 360;
  const latZoom =
    latFraction > 0 ? Math.log2(mapHeight / WORLD_DIM / latFraction) : ZOOM_MAX;
  const lngZoom =
    lngFraction > 0 ? Math.log2(mapWidth / WORLD_DIM / lngFraction) : ZOOM_MAX;
  return Math.min(latZoom, lngZoom, ZOOM_MAX);
}

interface FlyTarget {
  lat: number;
  lng: number;
  zoom: number;
}

function flyTo(
  map: google.maps.Map,
  target: FlyTarget,
  cancelRef: { current: number | null },
): void {
  const startCenter = map.getCenter();
  const startZoom = map.getZoom();
  if (!startCenter || startZoom == null) {
    map.setCenter({ lat: target.lat, lng: target.lng });
    map.setZoom(target.zoom);
    return;
  }
  const startLat = startCenter.lat();
  const startLng = startCenter.lng();
  if (
    Math.abs(startLat - target.lat) < 1e-6 &&
    Math.abs(startLng - target.lng) < 1e-6 &&
    Math.abs(startZoom - target.zoom) < 0.05
  ) {
    return;
  }
  if (cancelRef.current != null) cancelAnimationFrame(cancelRef.current);
  const t0 = performance.now();
  const step = (now: number): void => {
    const t = Math.min((now - t0) / FLY_DURATION_MS, 1);
    const e = easeInOutCubic(t);
    map.setCenter({
      lat: startLat + (target.lat - startLat) * e,
      lng: startLng + (target.lng - startLng) * e,
    });
    map.setZoom(startZoom + (target.zoom - startZoom) * e);
    if (t < 1) cancelRef.current = requestAnimationFrame(step);
    else cancelRef.current = null;
  };
  cancelRef.current = requestAnimationFrame(step);
}

interface SegmentLabel {
  itemId: string;
  position: LatLng;
  text: string;
  glyph: string;
  color: string;
}

interface MarkerLabel {
  itemId: string;
  position: LatLng;
  text: string;
  color: string;
}

// Locale the Google loader was first invoked with this page session. The loader
// is a global singleton, so this must stay constant for the page's lifetime.
let googleLoaderLocale: Locale | null = null;
function freezeGoogleLoaderLocale(current: Locale): Locale {
  if (googleLoaderLocale === null) googleLoaderLocale = current;
  return googleLoaderLocale;
}

export function TripMap({ trip, apiKey }: Props) {
  const {
    expandedDayDate,
    hoveredItemId,
    selectedItemId,
    setSelectedItem,
    locale,
  } = useUIStore();
  // Google's JS loader is a page-global singleton and throws "Loader must not be
  // called again with different options" if language/region ever differ between
  // mounts. It also locks label language at script-load time. So freeze the
  // loader language once per page session (first value wins) — toggling the UI
  // language never re-invokes the loader and never crashes the map. The basemap
  // keeps its load-time language; only a full page reload picks up a new one.
  const loaderLocale = freezeGoogleLoaderLocale(locale);
  // Google's color scheme is a load-time option — freeze it to the theme at
  // first mount (see comment on the map options below).
  const [googleColorScheme] = useState<google.maps.MapOptions["colorScheme"]>(
    () =>
      (useUIStore.getState().isDark
        ? "DARK"
        : "LIGHT") as google.maps.MapOptions["colorScheme"],
  );
  const { isLoaded } = useJsApiLoader({
    googleMapsApiKey: apiKey,
    id: "travel-planner-google-map",
    language: bcp47(loaderLocale),
    region: googleRegion(loaderLocale),
  });

  const [map, setMap] = useState<google.maps.Map | null>(null);
  const [mapBounds, setMapBounds] = useState<google.maps.LatLngBounds | null>(
    null,
  );
  const [openCandidateId, setOpenCandidateId] = useState<string | null>(null);
  const flyHandleRef = useRef<number | null>(null);
  const polylineRefs = useRef<Map<string, google.maps.Polyline>>(new Map());

  useEffect(() => {
    if (!isLoaded) return;
    let pxOffset = 0;
    const id = window.setInterval(() => {
      pxOffset = (pxOffset + 0.3) % 32;
      const offsetStr = `${pxOffset}px`;
      polylineRefs.current.forEach((line) => {
        const icons = line.get("icons");
        if (icons && icons.length > 0) {
          icons[0].offset = offsetStr;
          line.set("icons", icons);
        }
      });
    }, 30);
    return () => window.clearInterval(id);
  }, [isLoaded]);

  const focusDay: Day | null = useMemo(() => {
    if (!expandedDayDate) return null;
    return trip.days.find((d) => d.date === expandedDayDate) ?? null;
  }, [expandedDayDate, trip.days]);

  const selectedFocus = useMemo(
    () => computeSelectedFocus(trip, selectedItemId),
    [selectedItemId, trip],
  );

  const selectedPlaceContext = useMemo(
    () => computeSelectedPlaceContext(trip, selectedItemId, openCandidateId),
    [openCandidateId, selectedItemId, trip],
  );

  const { segments, markers, hasFlight } = useMemo(
    () => buildTripGeometry(trip, { focusDay, hoveredItemId, selectedItemId }),
    [trip, focusDay, hoveredItemId, selectedItemId],
  );

  // Candidate pins: every place in places/*.json that ISN'T currently
  // referenced by any scheduled item. Rendered as faint gray dots so the
  // user can see the full POI bank on the map and visually plan ('drop pins
  // and string them' workflow).
  const candidatePins: Place[] = useMemo(
    () => computeCandidatePins(trip),
    [trip],
  );

  // Cluster markers that are close in screen pixels (e.g., Giovanni's +
  // Matsumoto in Hale'iwa town). Re-runs on zoom change.
  const clusteredMarkers: RenderedMarker[] = useMemo(() => {
    if (!map || !isLoaded || markers.length === 0) return markers;
    const proj = map.getProjection();
    const zoom = map.getZoom();
    if (!proj || zoom == null) return markers;
    const scale = Math.pow(2, zoom);
    const THRESHOLD_PX = 28;
    const THRESHOLD_SQ = THRESHOLD_PX * THRESHOLD_PX;

    const pixelPos = markers.map((m) => {
      if (m.place.lat == null || m.place.lng == null) return { x: 0, y: 0 };
      const pt = proj.fromLatLngToPoint(
        new google.maps.LatLng(m.place.lat, m.place.lng),
      );
      return pt ? { x: pt.x * scale, y: pt.y * scale } : { x: 0, y: 0 };
    });

    const used = new Set<number>();
    const result: RenderedMarker[] = [];
    for (let i = 0; i < markers.length; i++) {
      if (used.has(i)) continue;
      used.add(i);
      const acc: RenderedMarker = {
        ...markers[i],
        members: [...markers[i].members],
        place: { ...markers[i].place },
      };
      let count = 1;
      let sumLat = markers[i].place.lat ?? 0;
      let sumLng = markers[i].place.lng ?? 0;
      for (let j = i + 1; j < markers.length; j++) {
        if (used.has(j)) continue;
        const dx = pixelPos[i].x - pixelPos[j].x;
        const dy = pixelPos[i].y - pixelPos[j].y;
        if (dx * dx + dy * dy < THRESHOLD_SQ) {
          used.add(j);
          acc.members.push(...markers[j].members);
          acc.smallestSeq = Math.min(acc.smallestSeq, markers[j].smallestSeq);
          acc.durationMinutes =
            (acc.durationMinutes ?? 0) + (markers[j].durationMinutes ?? 0);
          if (markers[j].selected) acc.selected = true;
          sumLat += markers[j].place.lat ?? 0;
          sumLng += markers[j].place.lng ?? 0;
          count += 1;
        }
      }
      if (count > 1) {
        acc.place = { ...acc.place, lat: sumLat / count, lng: sumLng / count };
      }
      result.push(acc);
    }
    return result;
  }, [markers, map, isLoaded, mapBounds]);

  // Per-leg travel-time labels — always visible (not just on a focused day), at
  // the geometric MIDDLE of the on-screen stretch of each route, repositioning
  // as the viewport changes. Identical behavior to the Amap renderer.
  const segmentLabels: SegmentLabel[] = useMemo(() => {
    const out: SegmentLabel[] = [];
    const inside = mapBounds ? (p: LatLng) => mapBounds.contains(p) : null;
    for (const s of segments) {
      const text = formatDurationMinutes(s.durationMinutes);
      if (!text) continue;
      const pos = visibleMidpoint(s.path, inside);
      if (!pos) continue;
      out.push({
        itemId: s.itemId,
        position: pos,
        text,
        glyph: segmentGlyph(s),
        color: s.color,
      });
    }
    // Floating labels for undrawn teleport legs (arrival flight / train out).
    for (const fl of computeFloatingTeleportLabels(trip)) {
      out.push({
        itemId: fl.itemId,
        position: fl.position,
        text: fl.text,
        glyph: fl.glyph,
        color: fl.color,
      });
    }
    return out;
  }, [segments, mapBounds, trip]);

  const markerLabels: MarkerLabel[] = useMemo(() => {
    if (!focusDay) return [];
    const out: MarkerLabel[] = [];
    for (const m of clusteredMarkers) {
      if (
        m.durationMinutes == null ||
        m.durationMinutes < STAY_LABEL_MIN_MINUTES
      ) {
        continue;
      }
      const text = formatDurationMinutes(m.durationMinutes);
      if (!text) continue;
      if (m.place.lat == null || m.place.lng == null) continue;
      out.push({
        itemId: m.itemId,
        position: { lat: m.place.lat, lng: m.place.lng },
        text,
        color: m.color,
      });
    }
    return out;
  }, [focusDay, clusteredMarkers]);

  // Re-fit only when the framed geometry or selection changes. Live plan
  // refreshes (and hover restyles) hand in fresh arrays with the same geometry;
  // those must not yank the camera away from where the user panned it.
  const cameraKey: string = useMemo(
    () => viewportKey(selectedFocus, markers, segments, hasFlight),
    [selectedFocus, markers, segments, hasFlight],
  );
  const cameraInputs = useRef({ selectedFocus, markers, segments, hasFlight });
  cameraInputs.current = { selectedFocus, markers, segments, hasFlight };

  useEffect(() => {
    if (!map || !isLoaded) return;
    const { selectedFocus, markers, segments, hasFlight } =
      cameraInputs.current;

    const div = map.getDiv();
    const w = div.clientWidth || 800;
    const h = div.clientHeight || 600;

    if (selectedFocus) {
      if (selectedFocus.kind === "point") {
        flyTo(
          map,
          {
            lat: selectedFocus.point.lat,
            lng: selectedFocus.point.lng,
            zoom: 16,
          },
          flyHandleRef,
        );
        return;
      }
      const sb = new google.maps.LatLngBounds();
      for (const p of selectedFocus.path) sb.extend(p);
      const c = sb.getCenter();
      flyTo(
        map,
        {
          lat: c.lat(),
          lng: c.lng(),
          zoom: Math.max(2, getZoomForBounds(sb, w, h) - 0.3),
        },
        flyHandleRef,
      );
      return;
    }

    const bounds = new google.maps.LatLngBounds();
    let pinCount = 0;
    for (const m of markers) {
      bounds.extend({ lat: m.place.lat!, lng: m.place.lng! });
      pinCount += 1;
    }
    for (const s of segments) {
      for (const p of s.path) {
        bounds.extend(p);
        pinCount += 1;
      }
    }

    if (pinCount === 0) {
      flyTo(
        map,
        { lat: DEFAULT_CENTER.lat, lng: DEFAULT_CENTER.lng, zoom: 11 },
        flyHandleRef,
      );
    } else if (pinCount === 1) {
      const c = bounds.getCenter();
      flyTo(map, { lat: c.lat(), lng: c.lng(), zoom: 14 }, flyHandleRef);
    } else {
      const c = bounds.getCenter();
      flyTo(
        map,
        {
          lat: c.lat(),
          lng: c.lng(),
          zoom: Math.max(
            2,
            getZoomForBounds(bounds, w, h) - (hasFlight ? 0.6 : 0.3),
          ),
        },
        flyHandleRef,
      );
    }
  }, [map, isLoaded, cameraKey]);

  useEffect(() => {
    return () => {
      if (flyHandleRef.current != null) {
        cancelAnimationFrame(flyHandleRef.current);
      }
    };
  }, []);

  if (!isLoaded) {
    return (
      <div className="w-full h-full flex items-center justify-center bg-zinc-100 dark:bg-zinc-900">
        <div className="text-zinc-500 text-sm">Loading Google Maps…</div>
      </div>
    );
  }

  return (
    <div className="relative h-full w-full">
      <GoogleMap
        mapContainerStyle={MAP_CONTAINER_STYLE}
        center={DEFAULT_CENTER}
        zoom={11}
        onLoad={(m) => {
          setMap(m);
          const b = m.getBounds();
          if (b) setMapBounds(b);
        }}
        onBoundsChanged={() => {
          if (!map) return;
          const b = map.getBounds();
          if (b) setMapBounds(b);
        }}
        options={{
          mapId: "DEMO_MAP_ID",
          mapTypeControl: false,
          streetViewControl: true,
          fullscreenControl: false,
          gestureHandling: "greedy",
          isFractionalZoomEnabled: true,
          // Google locks the map color scheme at load; frozen to the theme at
          // first mount (no live hot-switch, unlike Amap).
          colorScheme: googleColorScheme,
        }}
      >
        {candidatePins.map((p) => {
          const isOpen = openCandidateId === p.id;
          return (
            <OverlayView
              key={`candidate-${p.id}`}
              position={{ lat: p.lat!, lng: p.lng! }}
              mapPaneName={OverlayView.OVERLAY_MOUSE_TARGET}
              getPixelPositionOffset={(width, height) => ({
                x: -(width / 2),
                y: -(height / 2),
              })}
            >
              <div
                title={p.name}
                onClick={() => {
                  setSelectedItem(null);
                  setOpenCandidateId((cur) => (cur === p.id ? null : p.id));
                }}
                style={{
                  width: isOpen ? 18 : 14,
                  height: isOpen ? 18 : 14,
                  borderRadius: "50%",
                  background: "#ffffff",
                  border: `2.5px solid ${
                    isOpen
                      ? "rgba(37, 99, 235, 0.95)"
                      : "rgba(100, 116, 139, 0.9)"
                  }`,
                  boxShadow: "0 1px 2px rgba(0,0,0,0.25)",
                  cursor: "pointer",
                  pointerEvents: "auto",
                  transition:
                    "transform 120ms ease, border-color 120ms ease, width 120ms ease, height 120ms ease",
                }}
                onMouseEnter={(e) => {
                  const el = e.currentTarget;
                  el.style.transform = "scale(1.25)";
                  el.style.borderColor = "rgba(15, 23, 42, 0.95)";
                }}
                onMouseLeave={(e) => {
                  const el = e.currentTarget;
                  el.style.transform = "scale(1)";
                  el.style.borderColor = isOpen
                    ? "rgba(37, 99, 235, 0.95)"
                    : "rgba(100, 116, 139, 0.9)";
                }}
              />
            </OverlayView>
          );
        })}
        {clusteredMarkers.map((m, i) => {
          const focusedMember =
            m.members.find((x) => x.itemId === selectedItemId) ??
            m.members.find((x) => x.itemId === hoveredItemId);
          const displaySeq = focusedMember?.seq ?? m.smallestSeq;
          const tooltip = m.members
            .map((x) => `${x.seq}. ${x.title}`)
            .join("\n");
          const size = m.selected ? 28 : 22;
          return (
            <OverlayView
              key={`marker-${m.itemId}-${i}`}
              position={{ lat: m.place.lat!, lng: m.place.lng! }}
              mapPaneName={OverlayView.OVERLAY_MOUSE_TARGET}
              getPixelPositionOffset={(width, height) => ({
                x: -(width / 2),
                y: -(height / 2),
              })}
            >
              <div
                title={`${m.place.name}\n${tooltip}`}
                onClick={() => {
                  const target = focusedMember ?? m.members[0];
                  setOpenCandidateId(null);
                  setSelectedItem(target.itemId);
                }}
                style={{
                  width: size,
                  height: size,
                  borderRadius: "50%",
                  background: m.color,
                  border: "2px solid #ffffff",
                  boxShadow: "0 1px 3px rgba(0,0,0,0.35)",
                  color: "#ffffff",
                  fontWeight: 700,
                  fontSize: m.selected ? 13 : 11,
                  lineHeight: 1,
                  fontFamily:
                    "ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, sans-serif",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  cursor: "pointer",
                  pointerEvents: "auto",
                  userSelect: "none",
                  fontVariantNumeric: "tabular-nums",
                }}
              >
                {displaySeq}
              </div>
            </OverlayView>
          );
        })}
        {segments.map((s, i) => (
          <PolylineF
            key={`${s.itemId}-${i}`}
            path={s.path}
            options={{
              strokeColor: s.color,
              // Both road and teleport legs are a solid colored base line with
              // flowing white chevrons on top (matches the Amap renderer);
              // teleport legs are just lighter/thinner. Flights bow along a
              // great circle.
              strokeOpacity: s.isTeleport ? 0.6 : 0.95,
              strokeWeight: s.isTeleport ? 6 : 9,
              geodesic: s.isFlight,
            }}
            onLoad={(line) => {
              line.setOptions({
                // Flowing white chevrons, like Google Directions — identical
                // shape/spacing to the Amap canvas chevrons.
                icons: [
                  {
                    icon: {
                      path: "M -2,1.5 L 0,-2 L 2,1.5",
                      strokeColor: "#ffffff",
                      strokeOpacity: 1,
                      strokeWeight: 1.6,
                      scale: 1,
                    },
                    offset: "0px",
                    repeat: "16px",
                  },
                ],
              });
              polylineRefs.current.set(s.itemId, line);
            }}
            onUnmount={() => {
              polylineRefs.current.delete(s.itemId);
            }}
          />
        ))}
        {segmentLabels.map((label) => (
          <OverlayView
            key={`seglabel-${label.itemId}`}
            position={label.position}
            mapPaneName={OverlayView.OVERLAY_MOUSE_TARGET}
            getPixelPositionOffset={(width, height) => ({
              x: -(width / 2),
              y: -(height / 2),
            })}
          >
            <div
              onClick={() => setSelectedItem(label.itemId)}
              className="inline-flex items-center gap-1 rounded-full px-2 py-1 text-[10px] font-medium leading-none tabular-nums shadow-sm cursor-pointer pointer-events-auto whitespace-nowrap select-none"
              style={{
                background: "rgba(255,255,255,0.94)",
                color: label.color,
                border: `1px solid ${label.color}`,
                transition: "transform 120ms ease",
              }}
            >
              {label.glyph} {label.text}
            </div>
          </OverlayView>
        ))}
        {markerLabels.map((label) => (
          <OverlayView
            key={`marklabel-${label.itemId}`}
            position={label.position}
            mapPaneName={OverlayView.OVERLAY_MOUSE_TARGET}
            getPixelPositionOffset={(width) => ({
              x: -(width / 2),
              y: 14,
            })}
          >
            <div
              onClick={() => setSelectedItem(label.itemId)}
              className="inline-flex items-center rounded px-2 py-1 text-[10px] font-medium leading-none tabular-nums shadow-sm cursor-pointer pointer-events-auto whitespace-nowrap select-none"
              style={{
                background: "rgba(255,255,255,0.94)",
                color: "#1f2937",
                border: `1px solid ${label.color}`,
              }}
            >
              {label.text}
            </div>
          </OverlayView>
        ))}
      </GoogleMap>
      {selectedPlaceContext && (
        <StreetViewPanel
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
          apiKey={apiKey}
          onClose={() => {
            if (selectedPlaceContext.source === "candidate") {
              setOpenCandidateId(null);
            } else {
              setSelectedItem(null);
            }
          }}
        />
      )}
    </div>
  );
}
