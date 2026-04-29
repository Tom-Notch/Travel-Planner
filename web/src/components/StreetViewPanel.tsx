import { ExternalLink, ImageOff, MapPin, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { api } from "@/lib/api";
import {
  googleMapsPlaceUrl,
  streetViewClickUrl,
  streetViewStaticUrl,
} from "@/lib/street-view";
import type { LocationPreview, Place } from "@/lib/types";

interface StreetViewPanelProps {
  place: Place;
  title?: string;
  apiKey: string;
  onClose: () => void;
}

export function StreetViewPanel({
  place,
  title,
  apiKey,
  onClose,
}: StreetViewPanelProps) {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const [preview, setPreview] = useState<LocationPreview | null>(null);
  const point =
    place.lat != null && place.lng != null
      ? { lat: place.lat, lng: place.lng }
      : null;

  useEffect(() => {
    let cancelled = false;
    setPreview(null);
    setFailedSrc(null);
    void api
      .placePreview(place.id)
      .then((data) => {
        if (!cancelled) setPreview(data);
      })
      .catch(() => {
        if (!cancelled) setPreview(null);
      });
    return () => {
      cancelled = true;
    };
  }, [place.id]);

  const staticUrl = useMemo(() => {
    const previewImage = preview?.image_url ?? null;
    const previewResolved =
      preview?.resolved_lat != null && preview?.resolved_lng != null
        ? { lat: preview.resolved_lat, lng: preview.resolved_lng }
        : null;
    const exactPoint = point;

    if (previewImage && failedSrc !== previewImage) {
      return previewImage;
    }
    if (previewResolved && apiKey) {
      const fallback = streetViewStaticUrl(previewResolved, apiKey);
      if (failedSrc !== fallback) return fallback;
    }
    if (exactPoint && apiKey) {
      const fallback = streetViewStaticUrl(exactPoint, apiKey);
      if (failedSrc !== fallback) return fallback;
    }
    return null;
  }, [
    apiKey,
    failedSrc,
    point,
    preview?.image_url,
    preview?.resolved_lat,
    preview?.resolved_lng,
  ]);

  const streetUrl =
    preview?.click_url ??
    (point ? (place.street_view_url ?? streetViewClickUrl(point)) : null);
  const mapsUrl = googleMapsPlaceUrl(place);
  const previewLabel =
    preview?.kind === "place_photo"
      ? "Place photo"
      : preview?.kind === "street_view_nearest"
        ? "Nearest Street View"
        : "Street View";

  if (!point || !streetUrl) return null;

  const panelTitle = title ?? place.name;
  const showPlaceName = title != null && title !== place.name;

  return (
    <aside className="absolute bottom-3 left-3 right-3 z-10 overflow-hidden rounded-md border border-zinc-200 bg-white shadow-xl dark:border-zinc-800 dark:bg-zinc-950 sm:bottom-auto sm:left-auto sm:right-4 sm:top-4 sm:w-96">
      <div className="relative aspect-video bg-zinc-100 dark:bg-zinc-900">
        {staticUrl ? (
          <img
            src={staticUrl}
            alt={`Street View for ${place.name}`}
            className="h-full w-full object-cover"
            onError={() => setFailedSrc(staticUrl)}
          />
        ) : (
          <div className="flex h-full items-center justify-center px-6 text-center text-sm text-zinc-500 dark:text-zinc-400">
            <div>
              <ImageOff className="mx-auto mb-2 size-5" aria-hidden="true" />
              Preview unavailable
            </div>
          </div>
        )}
        <div className="absolute left-3 top-3 rounded-full bg-white/90 px-2 py-0.5 text-xs font-medium text-zinc-900 shadow-sm">
          {previewLabel}
        </div>
        <button
          type="button"
          aria-label="Close Street View panel"
          onClick={onClose}
          className="absolute right-2 top-2 inline-flex size-8 items-center justify-center rounded-full bg-black/65 text-white shadow-sm transition-colors hover:bg-black/80"
        >
          <X className="size-4" aria-hidden="true" />
        </button>
      </div>

      <div className="p-3">
        <div className="min-w-0">
          <h2 className="truncate text-sm font-semibold text-zinc-950 dark:text-zinc-50">
            {panelTitle}
          </h2>
          {showPlaceName && (
            <div className="mt-0.5 truncate text-xs font-medium text-zinc-600 dark:text-zinc-300">
              {place.name}
            </div>
          )}
          {place.address && (
            <div className="mt-1 flex min-w-0 items-start gap-1.5 text-xs text-zinc-500 dark:text-zinc-400">
              <MapPin className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
              <span className="line-clamp-2">{place.address}</span>
            </div>
          )}
        </div>

        <div className="mt-3 grid grid-cols-2 gap-2">
          <a
            href={streetUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex h-9 items-center justify-center gap-1.5 rounded-md bg-zinc-950 px-3 text-xs font-medium text-white transition-colors hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
          >
            Street View
            <ExternalLink className="size-3.5" aria-hidden="true" />
          </a>
          {mapsUrl && (
            <a
              href={mapsUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex h-9 items-center justify-center gap-1.5 rounded-md border border-zinc-200 px-3 text-xs font-medium text-zinc-800 transition-colors hover:bg-zinc-50 dark:border-zinc-700 dark:text-zinc-100 dark:hover:bg-zinc-900"
            >
              Google Maps
              <ExternalLink className="size-3.5" aria-hidden="true" />
            </a>
          )}
        </div>
        {preview?.message && (
          <div className="mt-2 text-xs leading-5 text-zinc-500 dark:text-zinc-400">
            {preview.message}
          </div>
        )}
      </div>
    </aside>
  );
}
