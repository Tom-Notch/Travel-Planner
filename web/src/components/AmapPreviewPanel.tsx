import { ExternalLink, ImageOff, MapPin, X } from "lucide-react";
import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import type { LocationPreview, Place } from "@/lib/types";

interface AmapPreviewPanelProps {
  place: Place;
  title?: string;
  onClose: () => void;
}

/**
 * China-trip preview panel — the domestic counterpart of `StreetViewPanel`.
 *
 * Same shape as the Google panel (auto-zoom happens in the map; this shows a
 * preview image + an interactive link). Backend resolution order is Baidu
 * Panorama first (kind === "panorama"), then an Amap POI photo. The panel
 * labels whichever it got and always offers a link out to the interactive map.
 */
export function AmapPreviewPanel({
  place,
  title,
  onClose,
}: AmapPreviewPanelProps) {
  const { t, loc } = useI18n();
  const [preview, setPreview] = useState<LocationPreview | null | undefined>(
    undefined,
  );
  const [failedPhoto, setFailedPhoto] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setPreview(undefined);
    setFailedPhoto(false);
    void api
      .placePreview(place.id, "amap")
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

  const point =
    place.lat != null && place.lng != null
      ? { lat: place.lat, lng: place.lng }
      : null;
  const photoUrl = !failedPhoto ? preview?.image_url || null : null;
  const isPanorama = preview?.kind === "panorama";
  const fallbackMapsUrl = point
    ? `https://uri.amap.com/marker?position=${encodeURIComponent(
        `${point.lng},${point.lat}`,
      )}&name=${encodeURIComponent(place.name || "POI")}`
    : null;
  const mapsUrl = preview?.click_url ?? fallbackMapsUrl;

  if (!point) return null;

  const placeName = loc(place.name, place.name_en);
  const panelTitle = title ?? placeName;
  const showPlaceName = title != null && title !== placeName;
  const badge = isPanorama ? t("amap.badgeBaidu") : t("amap.badgeAmap");
  const linkLabel = isPanorama ? t("amap.openBaiduPano") : t("amap.viewOnAmap");

  return (
    <aside
      data-testid="place-preview"
      className="absolute inset-x-3 top-31 z-20 max-h-[calc(100dvh-15rem)] overflow-y-auto rounded-md border border-zinc-200 bg-white shadow-xl md:inset-x-auto md:right-4 md:top-16 md:max-h-[calc(100dvh-5rem)] md:w-[min(24rem,calc(100%-2rem))] dark:border-zinc-800 dark:bg-zinc-950"
    >
      {/* Header */}
      <div className="sticky top-0 z-10 bg-white dark:bg-zinc-950 flex items-center justify-between border-b border-zinc-200 px-3 py-2 dark:border-zinc-800">
        <span className="text-xs font-medium leading-none text-zinc-500">
          {isPanorama ? t("amap.panorama") : t("amap.domesticPreview")}
        </span>
        <button
          type="button"
          aria-label={t("sv.close")}
          onClick={onClose}
          className="inline-flex size-11 shrink-0 items-center justify-center rounded-full text-zinc-500 transition-colors hover:bg-zinc-100 dark:hover:bg-zinc-800"
        >
          <X className="size-3.5" aria-hidden="true" />
        </button>
      </div>

      {/* Preview image (Baidu panorama or Amap POI photo) */}
      <a
        href={mapsUrl ?? undefined}
        target="_blank"
        rel="noopener noreferrer"
        className="relative block aspect-video bg-zinc-100 dark:bg-zinc-900"
      >
        {photoUrl ? (
          <>
            <img
              key={photoUrl}
              src={photoUrl}
              alt={t("amap.previewAlt", { name: placeName })}
              className="h-full w-full object-cover"
              onError={() => setFailedPhoto(true)}
            />
            <div className="absolute left-3 top-3 rounded-full bg-white/90 px-2 py-0.5 text-xs font-medium text-zinc-900 shadow-sm">
              {badge}
            </div>
            {mapsUrl && (
              <div className="absolute bottom-3 right-3 flex items-center gap-1 rounded-full bg-black/70 px-3 py-1 text-xs font-medium text-white">
                {isPanorama ? t("amap.openPano") : t("amap.viewAmapShort")}
                <ExternalLink className="size-3" aria-hidden="true" />
              </div>
            )}
          </>
        ) : (
          <div className="flex h-full items-center justify-center px-6 text-center text-sm text-zinc-500 dark:text-zinc-400">
            <div>
              <ImageOff className="mx-auto mb-2 size-5" aria-hidden="true" />
              {preview === undefined ? t("state.loading") : t("amap.noPreview")}
            </div>
          </div>
        )}
      </a>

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
        </div>

        {mapsUrl && (
          <div className="mt-3">
            <a
              href={mapsUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex h-9 w-full items-center justify-center gap-1.5 rounded-md bg-red-500 px-3 text-xs font-medium text-white transition-colors hover:bg-red-600"
            >
              {linkLabel}
              <ExternalLink className="size-3.5" aria-hidden="true" />
            </a>
          </div>
        )}
        {preview?.message && (
          <div className="mt-2 text-xs leading-5 text-zinc-500 dark:text-zinc-400">
            {preview.message}
          </div>
        )}
      </div>
    </aside>
  );
}
