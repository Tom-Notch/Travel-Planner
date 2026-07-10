import { useEffect, useMemo, useState } from "react";

import { AmapTripMap } from "./AmapTripMap";
import { DayList } from "./DayList";
import { LanguageToggle } from "./LanguageToggle";
import { MapProviderToggle } from "./MapProviderToggle";
import { MobileDayDock } from "./MobileDayDock";
import { ThemeToggle } from "./ThemeToggle";
import { TripMap } from "./TripMap";
import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import type { MapProvider, MapsKeyResponse } from "@/lib/types";
import { useTripStore } from "@/stores/trip";
import { useUIStore } from "@/stores/ui";

export function MapApp() {
  const { bundle, loading, error, load } = useTripStore();
  const { t, locale, loc } = useI18n();
  const [mapsCfg, setMapsCfg] = useState<MapsKeyResponse | null>(null);
  const [activeProvider, setActiveProvider] = useState<MapProvider | null>(
    null,
  );

  useEffect(() => {
    void load();
    api
      .mapsKey()
      .then(setMapsCfg)
      .catch(() => setMapsCfg({ provider: "google", key: "" }));
  }, [load]);

  // Keep the document language in sync for a11y / SEO.
  useEffect(() => {
    if (typeof document !== "undefined") {
      document.documentElement.lang = locale === "zh" ? "zh-CN" : "en";
    }
  }, [locale]);

  // Re-apply the theme + refresh isDark when the OS scheme changes (matters
  // while the preference is "system").
  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    const mql = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => useUIStore.getState().refreshIsDark();
    mql.addEventListener("change", onChange);
    return () => mql.removeEventListener("change", onChange);
  }, []);

  const availableProviders = useMemo<MapProvider[]>(() => {
    if (!mapsCfg) return [];
    const providers: MapProvider[] = [];
    if (mapsCfg.key) providers.push("google");
    if (mapsCfg.amap_js_key) providers.push("amap");
    return providers;
  }, [mapsCfg]);

  useEffect(() => {
    if (!mapsCfg) return;
    setActiveProvider((current) => {
      if (current === "google" && mapsCfg.key) return current;
      if (current === "amap" && mapsCfg.amap_js_key) return current;
      if (mapsCfg.recommended_provider === "amap" && mapsCfg.amap_js_key) {
        return "amap";
      }
      if (mapsCfg.recommended_provider === "google" && mapsCfg.key) {
        return "google";
      }
      if (mapsCfg.key) return "google";
      if (mapsCfg.amap_js_key) return "amap";
      return "google";
    });
  }, [mapsCfg]);

  const currentProvider = activeProvider ?? "google";

  if (loading) {
    return (
      <div className="h-dvh flex items-center justify-center text-zinc-500">
        {t("state.loading")}
      </div>
    );
  }
  if (error) {
    return (
      <div className="h-dvh flex items-center justify-center text-red-600 p-8 text-center">
        <div>
          <div className="font-semibold mb-2">
            {t("state.backendUnreachable")}
          </div>
          <div className="text-sm">{error}</div>
          <div className="text-xs text-zinc-500 mt-4">
            {t("state.startItWith")}{" "}
            <code className="bg-zinc-100 dark:bg-zinc-800 px-1 py-0.5 rounded">
              travel-planner serve
            </code>
            .
          </div>
        </div>
      </div>
    );
  }
  if (!bundle) {
    return (
      <div className="h-dvh flex items-center justify-center text-zinc-500">
        {t("state.noActiveTrip")}{" "}
        <code className="ml-1 bg-zinc-100 dark:bg-zinc-800 px-1 py-0.5 rounded">
          travel-planner snapshot load &lt;name&gt;
        </code>
        .
      </div>
    );
  }

  return (
    <div className="relative h-dvh w-screen bg-zinc-50 dark:bg-zinc-950 md:grid md:grid-cols-[420px_1fr]">
      {/* Mobile top bar — full-width title */}
      <div className="pointer-events-none absolute inset-x-0 top-0 z-20 flex md:hidden">
        <div className="pointer-events-auto m-2 flex min-w-0 flex-1 items-center overflow-hidden rounded-xl border border-zinc-200/80 bg-white/90 px-3 py-1.5 shadow-sm backdrop-blur-md dark:border-zinc-800/80 dark:bg-zinc-950/90">
          <span className="min-w-0 flex-1 truncate text-xs font-semibold text-zinc-900 dark:text-zinc-100">
            {loc(bundle.trip.metadata.title, bundle.trip.metadata.title_en)}
          </span>
        </div>
      </div>

      <aside className="hidden overflow-y-auto border-r border-zinc-200 md:block dark:border-zinc-800">
        <DayList trip={bundle.trip} />
      </aside>
      <main className="relative h-full w-full">
        {/* Unified control bar — language (left) · map (center) · theme (right).
            On mobile it sits just below the full-width title bar. */}
        <div className="absolute inset-x-0 top-14 z-30 grid grid-cols-3 items-start px-2 md:top-2">
          <div className="justify-self-start">
            <LanguageToggle />
          </div>
          <div className="justify-self-center">
            {availableProviders.length > 1 && (
              <MapProviderToggle
                providers={availableProviders}
                current={currentProvider}
                onSelect={setActiveProvider}
              />
            )}
          </div>
          <div className="justify-self-end">
            <ThemeToggle />
          </div>
        </div>
        {mapsCfg === null ? (
          <div className="h-full flex items-center justify-center text-zinc-500 text-sm">
            {t("state.loadingMap")}
          </div>
        ) : currentProvider === "amap" ? (
          mapsCfg.amap_js_key ? (
            <AmapTripMap trip={bundle.trip} apiKey={mapsCfg.amap_js_key} />
          ) : (
            <div className="h-full flex items-center justify-center text-zinc-500 text-sm p-8 text-center">
              <div>
                <div className="font-medium mb-1">
                  {t("state.amapKeyMissing")}
                </div>
                <div className="text-xs">
                  <code>AMAP_JS_KEY=…</code> — {t("state.mapKeyHint")}
                </div>
              </div>
            </div>
          )
        ) : mapsCfg.key ? (
          <TripMap trip={bundle.trip} apiKey={mapsCfg.key} />
        ) : (
          <div className="h-full flex items-center justify-center text-zinc-500 text-sm p-8 text-center">
            <div>
              <div className="font-medium mb-1">
                {t("state.googleKeyMissing")}
              </div>
              <div className="text-xs">
                <code>GOOGLE_MAPS_API_KEY=…</code> — {t("state.mapKeyHint")}
              </div>
            </div>
          </div>
        )}
      </main>
      <MobileDayDock trip={bundle.trip} className="md:hidden" />
    </div>
  );
}
