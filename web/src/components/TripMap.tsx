import {
  GoogleMap,
  MarkerF,
  PolylineF,
  useJsApiLoader,
} from "@react-google-maps/api";
import { useEffect, useMemo, useState } from "react";

import { decodePolyline, tuplesToPoints } from "@/lib/polyline";
import type { Day, Place, Trip } from "@/lib/types";
import { colorForDay } from "@/lib/utils";
import { useUIStore } from "@/stores/ui";

interface Props {
  trip: Trip;
  apiKey: string;
}

const DEFAULT_CENTER = { lat: 21.3099, lng: -157.8581 };
const MAP_CONTAINER_STYLE = { width: "100%", height: "100%" };

interface RenderedSegment {
  itemId: string;
  color: string;
  path: { lat: number; lng: number }[];
  isFlight: boolean;
}

interface RenderedMarker {
  itemId: string;
  place: Place;
  color: string;
  selected: boolean;
}

export function TripMap({ trip, apiKey }: Props) {
  const { isLoaded } = useJsApiLoader({
    googleMapsApiKey: apiKey,
    id: "travel-planner-google-map",
  });
  const { expandedDayDate, hoveredItemId, selectedItemId, setSelectedItem } =
    useUIStore();
  const [map, setMap] = useState<google.maps.Map | null>(null);

  const placesById = trip.places;
  const focusDay: Day | null = useMemo(() => {
    if (!expandedDayDate) return null;
    return trip.days.find((d) => d.date === expandedDayDate) ?? null;
  }, [expandedDayDate, trip.days]);

  const { segments, markers, hasFlight } = useMemo(() => {
    const segs: RenderedSegment[] = [];
    const ms: RenderedMarker[] = [];
    let anyFlight = false;

    trip.days.forEach((day, dayIndex) => {
      if (focusDay && day.date !== focusDay.date) return;
      const color = colorForDay(dayIndex);

      for (const item of day.items) {
        if (item.type === "transit" || item.type === "flight") {
          let path: { lat: number; lng: number }[] = [];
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
            });
            if (item.type === "flight") anyFlight = true;
          }
          continue;
        }

        const place = item.place_id ? placesById[item.place_id] : null;
        if (place?.lat != null && place?.lng != null) {
          ms.push({
            itemId: item.id,
            place,
            color,
            selected: hoveredItemId === item.id || selectedItemId === item.id,
          });
        }
      }
    });

    return { segments: segs, markers: ms, hasFlight: anyFlight };
  }, [trip.days, focusDay, placesById, hoveredItemId, selectedItemId]);

  useEffect(() => {
    if (!map || !isLoaded) return;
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
      map.setCenter(DEFAULT_CENTER);
      map.setZoom(11);
    } else if (pinCount === 1) {
      map.setCenter(bounds.getCenter());
      map.setZoom(14);
    } else {
      map.fitBounds(bounds, hasFlight ? 96 : 64);
    }
  }, [map, isLoaded, markers, segments, hasFlight]);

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
      onLoad={(m) => setMap(m)}
      options={{
        mapTypeControl: false,
        streetViewControl: true,
        fullscreenControl: false,
        gestureHandling: "greedy",
      }}
    >
      {markers.map((m, i) => (
        <MarkerF
          key={`${m.itemId}-${i}`}
          position={{ lat: m.place.lat!, lng: m.place.lng! }}
          title={m.place.name}
          icon={{
            path: google.maps.SymbolPath.CIRCLE,
            scale: m.selected ? 11 : 8,
            fillColor: m.color,
            fillOpacity: 0.9,
            strokeColor: "#ffffff",
            strokeWeight: 2,
          }}
          onClick={() => setSelectedItem(m.itemId)}
        />
      ))}
      {segments.map((s, i) => (
        <PolylineF
          key={`${s.itemId}-${i}`}
          path={s.path}
          options={{
            strokeColor: s.color,
            strokeOpacity: s.isFlight ? 0.55 : 0.85,
            strokeWeight: s.isFlight ? 3 : 5,
            geodesic: s.isFlight,
            icons: s.isFlight
              ? [
                  {
                    icon: { path: "M 0,-1 0,1", strokeOpacity: 1, scale: 4 },
                    offset: "0",
                    repeat: "20px",
                  },
                ]
              : undefined,
          }}
        />
      ))}
    </GoogleMap>
  );
}
