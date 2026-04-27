import { GoogleMap, useJsApiLoader, MarkerF, PolylineF } from '@react-google-maps/api';
import { useEffect, useMemo, useState } from 'react';

import type { Day, Place, Trip } from '@/lib/types';
import { colorForDay } from '@/lib/utils';
import { useUIStore } from '@/stores/ui';

interface Props {
  trip: Trip;
  apiKey: string;
}

const DEFAULT_CENTER = { lat: 21.3099, lng: -157.8581 }; // Honolulu
const MAP_CONTAINER_STYLE = { width: '100%', height: '100%' };

export function TripMap({ trip, apiKey }: Props): JSX.Element {
  const { isLoaded } = useJsApiLoader({
    googleMapsApiKey: apiKey,
    id: 'travel-planner-google-map',
  });
  const { expandedDayDate, hoveredItemId, selectedItemId, setSelectedItem } = useUIStore();
  const [map, setMap] = useState<google.maps.Map | null>(null);

  const placesById = trip.places;

  // The day to render. If no day is expanded, render all days' pins (collapsed view).
  const focusDay: Day | null = useMemo(() => {
    if (!expandedDayDate) return null;
    return trip.days.find((d) => d.date === expandedDayDate) ?? null;
  }, [expandedDayDate, trip.days]);

  // Auto-fit when focused day changes.
  useEffect(() => {
    if (!map || !isLoaded) return;
    const bounds = new google.maps.LatLngBounds();
    let pinCount = 0;

    const considerItems = (items: { place_id?: string | null }[]): void => {
      for (const item of items) {
        const place = item.place_id ? placesById[item.place_id] : null;
        if (place?.lat != null && place?.lng != null) {
          bounds.extend({ lat: place.lat, lng: place.lng });
          pinCount += 1;
        }
      }
    };

    if (focusDay) {
      considerItems(focusDay.items);
    } else {
      for (const d of trip.days) considerItems(d.items);
    }

    if (pinCount === 0) {
      map.setCenter(DEFAULT_CENTER);
      map.setZoom(11);
    } else if (pinCount === 1) {
      map.setCenter(bounds.getCenter());
      map.setZoom(14);
    } else {
      map.fitBounds(bounds, 64);
    }
  }, [map, isLoaded, focusDay, trip.days, placesById]);

  if (!isLoaded) {
    return (
      <div className="w-full h-full flex items-center justify-center bg-zinc-100 dark:bg-zinc-900">
        <div className="text-zinc-500 text-sm">Loading Google Maps…</div>
      </div>
    );
  }

  // Markers + polylines per day.
  const markers: { item_id: string; place: Place; color: string; selected: boolean }[] = [];
  const polylines: { path: google.maps.LatLngLiteral[]; color: string }[] = [];

  trip.days.forEach((day, dayIndex) => {
    if (focusDay && day.date !== focusDay.date) return;
    const color = colorForDay(dayIndex);
    const points: google.maps.LatLngLiteral[] = [];
    for (const item of day.items) {
      const place = item.place_id ? placesById[item.place_id] : null;
      if (place?.lat == null || place?.lng == null) continue;
      markers.push({
        item_id: item.id,
        place,
        color,
        selected: hoveredItemId === item.id || selectedItemId === item.id,
      });
      points.push({ lat: place.lat, lng: place.lng });
    }
    if (focusDay && points.length >= 2) {
      polylines.push({ path: points, color });
    }
  });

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
      }}
    >
      {markers.map((m, i) => (
        <MarkerF
          key={`${m.item_id}-${i}`}
          position={{ lat: m.place.lat!, lng: m.place.lng! }}
          title={m.place.name}
          icon={{
            path: google.maps.SymbolPath.CIRCLE,
            scale: m.selected ? 11 : 8,
            fillColor: m.color,
            fillOpacity: 0.9,
            strokeColor: '#ffffff',
            strokeWeight: 2,
          }}
          onClick={() => setSelectedItem(m.item_id)}
        />
      ))}
      {polylines.map((pl, i) => (
        <PolylineF
          key={i}
          path={pl.path}
          options={{
            strokeColor: pl.color,
            strokeOpacity: 0.7,
            strokeWeight: 4,
            geodesic: true,
          }}
        />
      ))}
    </GoogleMap>
  );
}
