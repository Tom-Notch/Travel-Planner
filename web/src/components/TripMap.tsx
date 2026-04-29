import {
  GoogleMap,
  InfoWindowF,
  OverlayView,
  PolylineF,
  useJsApiLoader,
} from "@react-google-maps/api";
import { useEffect, useMemo, useRef, useState } from "react";

import { decodePolyline, tuplesToPoints } from "@/lib/polyline";
import type { Day, Item, Place, Trip } from "@/lib/types";
import { colorForDay } from "@/lib/utils";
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

function formatDuration(minutes: number | null | undefined): string | null {
  if (minutes == null || minutes <= 0) return null;
  const m = Math.round(minutes);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  const r = m % 60;
  return r > 0 ? `${h}h ${r}m` : `${h}h`;
}

function itemDurationMinutes(item: Item): number | null {
  if (item.duration_seconds && item.duration_seconds > 0) {
    return item.duration_seconds / 60;
  }
  return item.time_window?.duration_minutes ?? null;
}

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

interface LatLng {
  lat: number;
  lng: number;
}

/**
 * Find a label position on the visible portion of a polyline path.
 *
 * Walks consecutive points, tracks runs of "inside-viewport" points, and
 * returns the midpoint of the longest visible run. If no point is inside the
 * current viewport, returns null (caller should hide the label).
 */
function visibleLabelPosition(
  path: LatLng[],
  bounds: google.maps.LatLngBounds | null,
): LatLng | null {
  if (path.length === 0) return null;
  if (!bounds) {
    return path[Math.floor(path.length / 2)];
  }

  const runs: { start: number; end: number }[] = [];
  let runStart = -1;
  for (let i = 0; i < path.length; i++) {
    const inside = bounds.contains(path[i]);
    if (inside && runStart < 0) {
      runStart = i;
    }
    if (runStart >= 0 && (!inside || i === path.length - 1)) {
      const end = inside ? i : i - 1;
      if (end >= runStart) runs.push({ start: runStart, end });
      runStart = -1;
    }
  }
  if (runs.length === 0) return null;

  let best = runs[0];
  for (const r of runs) {
    if (r.end - r.start > best.end - best.start) best = r;
  }
  const mid = Math.floor((best.start + best.end) / 2);
  return path[mid];
}

interface RenderedSegment {
  itemId: string;
  color: string;
  path: LatLng[];
  isFlight: boolean;
  durationMinutes: number | null;
}

interface MarkerMember {
  itemId: string;
  seq: number;
  title: string;
}

interface RenderedMarker {
  itemId: string;
  place: Place;
  color: string;
  selected: boolean;
  durationMinutes: number | null;
  smallestSeq: number;
  members: MarkerMember[];
}

interface SegmentLabel {
  itemId: string;
  position: LatLng;
  text: string;
  isFlight: boolean;
  color: string;
}

interface MarkerLabel {
  itemId: string;
  position: LatLng;
  text: string;
  color: string;
}

export function TripMap({ trip, apiKey }: Props) {
  const { isLoaded } = useJsApiLoader({
    googleMapsApiKey: apiKey,
    id: "travel-planner-google-map",
  });
  const { expandedDayDate, hoveredItemId, selectedItemId, setSelectedItem } =
    useUIStore();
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

  const placesById = trip.places;
  const focusDay: Day | null = useMemo(() => {
    if (!expandedDayDate) return null;
    return trip.days.find((d) => d.date === expandedDayDate) ?? null;
  }, [expandedDayDate, trip.days]);

  const selectedFocus = useMemo<
    { kind: "point"; point: LatLng } | { kind: "path"; path: LatLng[] } | null
  >(() => {
    if (!selectedItemId) return null;
    for (const day of trip.days) {
      for (const item of day.items) {
        if (item.id !== selectedItemId) continue;
        if (item.type === "transit" || item.type === "flight") {
          let path: LatLng[] = [];
          if (item.polyline) {
            path = decodePolyline(item.polyline);
          } else if (item.waypoints && item.waypoints.length >= 2) {
            path = tuplesToPoints(item.waypoints);
          } else if (item.from_place_id && item.to_place_id) {
            const f = placesById[item.from_place_id];
            const t = placesById[item.to_place_id];
            if (
              f?.lat != null &&
              f?.lng != null &&
              t?.lat != null &&
              t?.lng != null
            ) {
              path = [
                { lat: f.lat, lng: f.lng },
                { lat: t.lat, lng: t.lng },
              ];
            }
          }
          return path.length >= 2 ? { kind: "path", path } : null;
        }
        const place = item.place_id ? placesById[item.place_id] : null;
        if (place?.lat != null && place?.lng != null) {
          return {
            kind: "point",
            point: { lat: place.lat, lng: place.lng },
          };
        }
        return null;
      }
    }
    return null;
  }, [selectedItemId, trip.days, placesById]);

  const { segments, markers, hasFlight } = useMemo(() => {
    const segs: RenderedSegment[] = [];
    const ms: RenderedMarker[] = [];
    let anyFlight = false;

    trip.days.forEach((day, dayIndex) => {
      if (focusDay && day.date !== focusDay.date) return;
      const color = colorForDay(dayIndex);
      let dayStopSeq = 0;
      // Group markers at the same lat/lng (e.g., multiple items at the BnB,
      // or pre/main/post at Pearl Harbor). Round to ~10m precision.
      const groups = new Map<string, RenderedMarker>();

      for (const item of day.items) {
        if (item.type === "transit" || item.type === "flight") {
          let path: LatLng[] = [];
          if (item.polyline) {
            path = decodePolyline(item.polyline);
          } else if (item.waypoints && item.waypoints.length >= 2) {
            path = tuplesToPoints(item.waypoints);
          } else if (item.from_place_id && item.to_place_id) {
            const f = placesById[item.from_place_id];
            const t = placesById[item.to_place_id];
            if (
              f?.lat != null &&
              f?.lng != null &&
              t?.lat != null &&
              t?.lng != null
            ) {
              path = [
                { lat: f.lat, lng: f.lng },
                { lat: t.lat, lng: t.lng },
              ];
            }
          }
          if (path.length >= 2) {
            segs.push({
              itemId: item.id,
              color,
              path,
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
              members: [
                { itemId: item.id, seq: dayStopSeq, title: item.title },
              ],
            });
          }
        }
      }

      for (const g of groups.values()) ms.push(g);
    });

    return { segments: segs, markers: ms, hasFlight: anyFlight };
  }, [trip.days, focusDay, placesById, hoveredItemId, selectedItemId]);

  // Candidate pins: every place in places/*.json that ISN'T currently
  // referenced by any scheduled item. Rendered as faint gray dots so the
  // user can see the full POI bank on the map and visually plan ('drop pins
  // and string them' workflow).
  const candidatePins: Place[] = useMemo(() => {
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
  }, [trip.places, trip.days]);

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

  // Duration labels — only show on the expanded day (option B per user spec).
  const segmentLabels: SegmentLabel[] = useMemo(() => {
    if (!focusDay) return [];
    const out: SegmentLabel[] = [];
    for (const s of segments) {
      const text = formatDuration(s.durationMinutes);
      if (!text) continue;
      const pos = visibleLabelPosition(s.path, mapBounds);
      if (!pos) continue;
      out.push({
        itemId: s.itemId,
        position: pos,
        text,
        isFlight: s.isFlight,
        color: s.color,
      });
    }
    return out;
  }, [focusDay, segments, mapBounds]);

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
      const text = formatDuration(m.durationMinutes);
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

  useEffect(() => {
    if (!map || !isLoaded) return;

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
  }, [map, isLoaded, selectedFocus, markers, segments, hasFlight]);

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
      }}
    >
      {candidatePins.map((p) => (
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
            onClick={() =>
              setOpenCandidateId((cur) => (cur === p.id ? null : p.id))
            }
            style={{
              width: 14,
              height: 14,
              borderRadius: "50%",
              background: "#ffffff",
              border: "2.5px solid rgba(100, 116, 139, 0.9)",
              boxShadow: "0 1px 2px rgba(0,0,0,0.25)",
              cursor: "pointer",
              pointerEvents: "auto",
              transition: "transform 120ms ease, border-color 120ms ease",
            }}
            onMouseEnter={(e) => {
              const el = e.currentTarget;
              el.style.transform = "scale(1.25)";
              el.style.borderColor = "rgba(15, 23, 42, 0.95)";
            }}
            onMouseLeave={(e) => {
              const el = e.currentTarget;
              el.style.transform = "scale(1)";
              el.style.borderColor = "rgba(100, 116, 139, 0.9)";
            }}
          />
        </OverlayView>
      ))}
      {openCandidateId &&
        (() => {
          const p = trip.places[openCandidateId];
          if (!p || p.lat == null || p.lng == null) return null;
          const mapsHref = p.google_place_id
            ? `https://www.google.com/maps/place/?q=place_id:${p.google_place_id}`
            : `https://www.google.com/maps/search/?api=1&query=${p.lat},${p.lng}`;
          return (
            <InfoWindowF
              position={{ lat: p.lat, lng: p.lng }}
              onCloseClick={() => setOpenCandidateId(null)}
              options={{ pixelOffset: new google.maps.Size(0, -8) }}
            >
              <div
                style={{
                  maxWidth: 280,
                  fontFamily:
                    "ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, sans-serif",
                  color: "#0f172a",
                  fontSize: 13,
                  lineHeight: 1.4,
                }}
              >
                <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 4 }}>
                  {p.name}
                </div>
                {p.address && (
                  <div style={{ color: "#475569", marginBottom: 6 }}>
                    {p.address}
                  </div>
                )}
                {p.rating != null && (
                  <div
                    style={{
                      color: "#92400e",
                      fontWeight: 600,
                      marginBottom: 6,
                    }}
                  >
                    ★ {p.rating.toFixed(1)}
                    {p.user_ratings_total != null && (
                      <span
                        style={{
                          color: "#64748b",
                          fontWeight: 400,
                          marginLeft: 6,
                        }}
                      >
                        ({p.user_ratings_total.toLocaleString()})
                      </span>
                    )}
                  </div>
                )}
                {p.opening_hours && p.opening_hours.length > 0 && (
                  <div
                    style={{ color: "#475569", fontSize: 12, marginBottom: 6 }}
                  >
                    {p.opening_hours.slice(0, 2).join(" · ")}
                    {p.opening_hours.length > 2 && " …"}
                  </div>
                )}
                {p.notes && (
                  <div
                    style={{
                      color: "#334155",
                      fontSize: 12,
                      marginBottom: 6,
                      maxHeight: 88,
                      overflow: "auto",
                    }}
                  >
                    {p.notes}
                  </div>
                )}
                <a
                  href={mapsHref}
                  target="_blank"
                  rel="noopener noreferrer"
                  style={{
                    color: "#2563eb",
                    fontSize: 12,
                    textDecoration: "underline",
                  }}
                >
                  Open in Google Maps →
                </a>
              </div>
            </InfoWindowF>
          );
        })()}
      {clusteredMarkers.map((m, i) => {
        const focusedMember =
          m.members.find((x) => x.itemId === selectedItemId) ??
          m.members.find((x) => x.itemId === hoveredItemId);
        const displaySeq = focusedMember?.seq ?? m.smallestSeq;
        const tooltip = m.members.map((x) => `${x.seq}. ${x.title}`).join("\n");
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
            strokeOpacity: s.isFlight ? 0.7 : 0.95,
            strokeWeight: s.isFlight ? 7 : 9,
            geodesic: s.isFlight,
          }}
          onLoad={(line) => {
            line.setOptions({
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
                  repeat: s.isFlight ? "30px" : "16px",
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
            className="px-1.5 py-0.5 rounded-full text-[10px] font-medium tabular-nums shadow-sm cursor-pointer pointer-events-auto whitespace-nowrap select-none"
            style={{
              background: "rgba(255,255,255,0.94)",
              color: label.color,
              border: `1px solid ${label.color}`,
              transition: "transform 120ms ease",
            }}
          >
            {label.isFlight ? "✈ " : "🚗 "}
            {label.text}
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
            className="px-1.5 py-0.5 rounded text-[10px] font-medium tabular-nums shadow-sm cursor-pointer pointer-events-auto whitespace-nowrap select-none"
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
  );
}
