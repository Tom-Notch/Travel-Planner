import { missingRailGeometry } from "@/lib/trip-geometry";
import { useEffect, useMemo, useRef, useState } from "react";

import { DayList } from "./DayList";
import { LanguageToggle } from "./LanguageToggle";
import { LiveStatusBadge } from "./LiveStatusBadge";
import { MapProviderToggle } from "./MapProviderToggle";
import {
  availableRenderers,
  defaultProvider,
  getRenderer,
} from "./mapRenderers";
import { MobileDayDock } from "./MobileDayDock";
import { PdfExportButton } from "./PdfExportButton";
import { ThemeToggle } from "./ThemeToggle";
import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { browserEnvironment, startLiveUpdates } from "@/lib/live-updates";
import { cn } from "@/lib/utils";
import type { MapProvider, MapsKeyResponse } from "@/lib/types";
import { useTripStore } from "@/stores/trip";
import { useUIStore } from "@/stores/ui";

// A translated sync message, a second map provider or a route warning can
// change the stack height without resizing the window. Both preview renderers
// use its measured bottom edge, relative to the map (not the viewport).
function trackMapControls(stack: HTMLDivElement | null) {
  if (!stack?.parentElement) return;
  const map = stack.parentElement;
  const measure = () => {
    map.style.setProperty("--map-controls-bottom", `${stack.offsetHeight}px`);
  };
  const observer = new ResizeObserver(measure);
  measure();
  observer.observe(stack, { box: "border-box" });
  return () => {
    observer.disconnect();
    map.style.removeProperty("--map-controls-bottom");
  };
}

export function MapApp() {
  const { bundle, loading, error, load } = useTripStore();
  const snapshot = useTripStore((s) => s.snapshot);
  const { t, locale, loc } = useI18n();
  const [mapsCfg, setMapsCfg] = useState<MapsKeyResponse | null>(null);
  const [activeProvider, setActiveProvider] = useState<MapProvider | null>(
    null,
  );

  useEffect(() => {
    // Live updates start once the initial load settled (success or failure),
    // so the first stream event never races the initial fetch. They also
    // recover the page by themselves once an unreachable backend comes back.
    let cancelled = false;
    let stopLive: (() => void) | null = null;
    void load().then(() => {
      if (cancelled) return;
      stopLive = startLiveUpdates(
        browserEnvironment({
          fetchRevision: api.tripRevision,
          appliedRevision: () => useTripStore.getState().revision,
          apply: (target) => useTripStore.getState().refresh(target),
          onStatus: (status) => useTripStore.getState().setLiveStatus(status),
        }),
      );
    });
    api
      .mapsKey()
      .then(setMapsCfg)
      .catch(() => setMapsCfg({ provider: "google", key: "" }));
    return () => {
      cancelled = true;
      stopLive?.();
    };
  }, [load]);

  // A different active snapshot can change the recommended map provider.
  const shownSnapshot = useRef<string | null>(null);
  useEffect(() => {
    if (snapshot === null) return;
    const previous = shownSnapshot.current;
    shownSnapshot.current = snapshot;
    if (previous === null || previous === snapshot) return;
    api
      .mapsKey()
      .then(setMapsCfg)
      .catch(() => undefined);
  }, [snapshot]);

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

  const availableProviders = useMemo<MapProvider[]>(
    () => (mapsCfg ? availableRenderers(mapsCfg).map((r) => r.id) : []),
    [mapsCfg],
  );

  useEffect(() => {
    if (!mapsCfg) return;
    const cfg = mapsCfg;
    setActiveProvider((current) => {
      // Keep the current choice if it's still available; else pick the default.
      if (current && availableRenderers(cfg).some((r) => r.id === current)) {
        return current;
      }
      return defaultProvider(cfg);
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

  // Registry-driven map: the active provider's component + its key.
  const activeRenderer = mapsCfg ? getRenderer(currentProvider) : undefined;
  const activeApiKey =
    mapsCfg && activeRenderer ? activeRenderer.apiKey(mapsCfg) : undefined;
  const ActiveMap = activeRenderer?.Component;
  const missingRail = missingRailGeometry(bundle.trip);

  return (
    <div className="relative h-dvh w-screen bg-zinc-50 dark:bg-zinc-950 md:grid md:grid-cols-[420px_1fr]">
      {/* Mobile top bar — full-width title */}
      <div className="pointer-events-none absolute inset-x-0 top-0 z-20 flex md:hidden">
        <div className="pointer-events-auto m-2 flex min-w-0 flex-1 items-center overflow-hidden rounded-xl border border-zinc-200/80 bg-white/90 px-3 py-1.5 shadow-sm backdrop-blur-md dark:border-zinc-800/80 dark:bg-zinc-950/90">
          <span className="min-w-0 flex-1 truncate text-xs font-semibold text-zinc-900 dark:text-zinc-100">
            {loc(bundle.trip.metadata.title, bundle.trip.metadata.title_en)}
          </span>
          <PdfExportButton className="ml-2 border-0 bg-transparent shadow-none" />
        </div>
      </div>

      <aside className="hidden overflow-y-auto border-r border-zinc-200 md:block dark:border-zinc-800">
        <DayList trip={bundle.trip} />
      </aside>
      <main className="@container/map relative h-full w-full min-w-0">
        <div
          ref={trackMapControls}
          className="pointer-events-none absolute inset-x-0 top-0 z-30 flex flex-col gap-2 px-2 pt-18 md:pt-2"
        >
          <div
            data-testid="map-controls"
            className="flex flex-wrap items-center justify-between gap-2 [&_[role=group]]:pointer-events-auto [&_[role=status]]:pointer-events-auto"
          >
            <LanguageToggle />
            {availableProviders.length > 1 && (
              <MapProviderToggle
                providers={availableProviders}
                current={currentProvider}
                onSelect={setActiveProvider}
              />
            )}
            <div
              className={cn(
                "flex flex-wrap items-center justify-between gap-2",
                availableProviders.length > 1 && "@max-lg/map:w-full",
              )}
            >
              <LiveStatusBadge />
              <ThemeToggle />
            </div>
          </div>
          {bundle.execution_check?.status === "invalid" && (
            <span
              className="pointer-events-auto hidden self-end rounded-md bg-white/95 px-2 py-1 text-xs text-red-600 shadow md:inline dark:bg-zinc-900/95 dark:text-red-400"
              role="status"
              title={bundle.execution_check.issues.join("; ")}
            >
              {locale === "zh" ? "行程存在执行冲突" : "Execution conflicts"}
            </span>
          )}
          {missingRail.length > 0 && ActiveMap && activeApiKey && (
            <div
              className="pointer-events-auto max-w-60 self-start rounded-md bg-white/95 px-2 py-1 text-xs shadow dark:bg-zinc-900/95"
              title={missingRail
                .map((item) => loc(item.title, item.title_en))
                .join("\n")}
            >
              {locale === "zh"
                ? `有 ${missingRail.length} 段火車／地鐵缺少軌道路線，地圖未畫線`
                : `${missingRail.length} rail / metro legs hidden: track geometry unavailable`}
            </div>
          )}
        </div>
        {mapsCfg === null ? (
          <div className="h-full flex items-center justify-center text-zinc-500 text-sm">
            {t("state.loadingMap")}
          </div>
        ) : ActiveMap && activeApiKey ? (
          <ActiveMap trip={bundle.trip} apiKey={activeApiKey} />
        ) : (
          <div className="h-full flex items-center justify-center text-zinc-500 text-sm p-8 text-center">
            <div>
              <div className="font-medium mb-1">
                {currentProvider === "amap"
                  ? t("state.amapKeyMissing")
                  : t("state.googleKeyMissing")}
              </div>
              <div className="text-xs">
                <code>
                  {currentProvider === "amap"
                    ? "AMAP_JS_KEY=…"
                    : "GOOGLE_MAPS_API_KEY=…"}
                </code>{" "}
                — {t("state.mapKeyHint")}
              </div>
            </div>
          </div>
        )}
      </main>
      <MobileDayDock trip={bundle.trip} className="md:hidden" />
    </div>
  );
}
