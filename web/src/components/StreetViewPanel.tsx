import { ExternalLink, ImageOff, MapPin, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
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

type Tab = "photo" | "street";

export function StreetViewPanel({
  place,
  title,
  apiKey,
  onClose,
}: StreetViewPanelProps) {
  const { t, loc } = useI18n();
  const [activeTab, setActiveTab] = useState<Tab>("photo");
  const [failedPhoto, setFailedPhoto] = useState(false);
  const [failedStreet, setFailedStreet] = useState(false);
  // undefined = loading, null = loaded (no preview), LocationPreview = loaded with data
  const [preview, setPreview] = useState<LocationPreview | null | undefined>(
    undefined,
  );

  const point =
    place.lat != null && place.lng != null
      ? { lat: place.lat, lng: place.lng }
      : null;

  useEffect(() => {
    let cancelled = false;
    setActiveTab("photo");
    setPreview(undefined);
    setFailedPhoto(false);
    setFailedStreet(false);
    void api
      .placePreview(place.id, "google")
      .then((data) => {
        if (!cancelled) setPreview(data ?? null);
      })
      .catch(() => {
        if (!cancelled) setPreview(null);
      });
    return () => {
      cancelled = true;
    };
  }, [place.id]);

  // Place photo preferred; falls back to street view image if no google photo available
  const photoUrl = !failedPhoto
    ? (preview?.place_photo_url ?? (preview?.image_url || null))
    : null;

  const isActualPlacePhoto = !!(preview?.place_photo_url && !failedPhoto);

  // Street view static image, computed from resolved or exact coordinates
  const streetImageUrl = useMemo(() => {
    if (!apiKey || failedStreet) return null;
    const previewResolved =
      preview?.resolved_lat != null && preview?.resolved_lng != null
        ? { lat: preview.resolved_lat, lng: preview.resolved_lng }
        : null;
    const svPoint = previewResolved ?? point;
    return svPoint ? streetViewStaticUrl(svPoint, apiKey) : null;
  }, [
    apiKey,
    failedStreet,
    point,
    preview?.resolved_lat,
    preview?.resolved_lng,
  ]);

  const streetUrl =
    preview?.click_url ??
    (point ? (place.street_view_url ?? streetViewClickUrl(point)) : null);
  const mapsUrl = googleMapsPlaceUrl(place);

  if (!point || !streetUrl) return null;

  const placeName = loc(place.name, place.name_en);
  const panelTitle = title ?? placeName;
  const showPlaceName = title != null && title !== placeName;

  return (
    <aside
      data-testid="place-preview"
      className="absolute inset-x-3 top-31 z-20 max-h-[calc(100dvh-15rem)] overflow-y-auto rounded-md border border-zinc-200 bg-white shadow-xl md:inset-x-auto md:right-4 md:top-16 md:max-h-[calc(100dvh-5rem)] md:w-[min(24rem,calc(100%-2rem))] dark:border-zinc-800 dark:bg-zinc-950"
    >
      {/* Tab bar */}
      <div className="sticky top-0 z-10 bg-white dark:bg-zinc-950 flex items-center border-b border-zinc-200 dark:border-zinc-800 pl-1 pr-2">
        {(["photo", "street"] as Tab[]).map((tab) => (
          <button
            key={tab}
            type="button"
            onClick={() => setActiveTab(tab)}
            className={`px-3 py-2.5 text-xs font-medium leading-none transition-colors ${
              activeTab === tab
                ? "border-b-2 border-zinc-900 text-zinc-900 dark:border-zinc-100 dark:text-zinc-100"
                : "text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200"
            }`}
          >
            {tab === "photo" ? t("sv.photo") : t("sv.streetViewTab")}
          </button>
        ))}
        <button
          type="button"
          aria-label={t("sv.close")}
          onClick={onClose}
          className="ml-auto inline-flex size-11 shrink-0 items-center justify-center rounded-full text-zinc-500 transition-colors hover:bg-zinc-100 dark:hover:bg-zinc-800"
        >
          <X className="size-3.5" aria-hidden="true" />
        </button>
      </div>

      {/* Photo tab */}
      {activeTab === "photo" && (
        <div className="relative aspect-video bg-zinc-100 dark:bg-zinc-900">
          {photoUrl ? (
            <>
              <img
                key={photoUrl}
                src={photoUrl}
                alt={t("sv.photoAlt", { name: placeName })}
                className="h-full w-full object-cover"
                onError={() => setFailedPhoto(true)}
              />
              <div className="absolute left-3 top-3 rounded-full bg-white/90 px-2 py-0.5 text-xs font-medium text-zinc-900 shadow-sm">
                {isActualPlacePhoto
                  ? t("sv.placePhoto")
                  : t("sv.streetPreview")}
              </div>
            </>
          ) : (
            <div className="flex h-full items-center justify-center px-6 text-center text-sm text-zinc-500 dark:text-zinc-400">
              <div>
                <ImageOff className="mx-auto mb-2 size-5" aria-hidden="true" />
                {preview === undefined ? t("state.loading") : t("sv.noPreview")}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Street View tab */}
      {activeTab === "street" && (
        <a
          href={streetUrl}
          target="_blank"
          rel="noopener noreferrer"
          className="relative block aspect-video bg-zinc-100 dark:bg-zinc-900"
        >
          {streetImageUrl ? (
            <img
              key={streetImageUrl}
              src={streetImageUrl}
              alt={t("sv.streetAlt", { name: placeName })}
              className="h-full w-full object-cover"
              onError={() => setFailedStreet(true)}
            />
          ) : (
            <div className="flex h-full items-center justify-center px-6 text-center text-sm text-zinc-500 dark:text-zinc-400">
              <div>
                <ImageOff className="mx-auto mb-2 size-5" aria-hidden="true" />
                {t("sv.streetUnavailable")}
              </div>
            </div>
          )}
          <div className="absolute bottom-3 right-3 flex items-center gap-1 rounded-full bg-black/70 px-3 py-1 text-xs font-medium text-white">
            {t("sv.openInteractive")} <ExternalLink className="size-3" />
          </div>
        </a>
      )}

      {/* Info and actions */}
      <div className="p-3">
        <div className="min-w-0">
          <h2 className="truncate text-sm font-semibold text-zinc-950 dark:text-zinc-50">
            {panelTitle}
          </h2>
          {showPlaceName && (
            <div className="mt-0.5 truncate text-xs font-medium text-zinc-600 dark:text-zinc-300">
              {placeName}
            </div>
          )}
          {place.address && (
            <div className="mt-1 flex min-w-0 items-start gap-1.5 text-xs text-zinc-500 dark:text-zinc-400">
              <MapPin className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
              <span className="line-clamp-2">
                {loc(place.address, place.address_en)}
              </span>
            </div>
          )}
          {place.notes && (
            <p className="mt-2 text-xs leading-5 whitespace-pre-line text-zinc-600 dark:text-zinc-300">
              {place.notes}
            </p>
          )}
        </div>

        <div className="mt-3 grid grid-cols-2 gap-2">
          <a
            href={streetUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex h-9 items-center justify-center gap-1.5 rounded-md bg-zinc-950 px-3 text-xs font-medium text-white transition-colors hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
          >
            {t("sv.googleStreetView")}
            <ExternalLink className="size-3.5" aria-hidden="true" />
          </a>
          {mapsUrl && (
            <a
              href={mapsUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex h-9 items-center justify-center gap-1.5 rounded-md border border-zinc-200 px-3 text-xs font-medium text-zinc-800 transition-colors hover:bg-zinc-50 dark:border-zinc-700 dark:text-zinc-100 dark:hover:bg-zinc-900"
            >
              {t("sv.googleMaps")}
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
