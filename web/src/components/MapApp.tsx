import { useEffect, useMemo, useState } from "react";

import { AmapTripMap } from "./AmapTripMap";
import { DayList } from "./DayList";
import { TripMap } from "./TripMap";
import { api } from "@/lib/api";
import type { MapProvider, MapsKeyResponse } from "@/lib/types";
import { useTripStore } from "@/stores/trip";

export function MapApp() {
  const { bundle, loading, error, load } = useTripStore();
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
      <div className="h-screen flex items-center justify-center text-zinc-500">
        Loading…
      </div>
    );
  }
  if (error) {
    return (
      <div className="h-screen flex items-center justify-center text-red-600 p-8 text-center">
        <div>
          <div className="font-semibold mb-2">Backend not reachable</div>
          <div className="text-sm">{error}</div>
          <div className="text-xs text-zinc-500 mt-4">
            Start it with{" "}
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
      <div className="h-screen flex items-center justify-center text-zinc-500">
        No active trip. Run{" "}
        <code className="ml-1 bg-zinc-100 dark:bg-zinc-800 px-1 py-0.5 rounded">
          travel-planner snapshot load &lt;name&gt;
        </code>
        .
      </div>
    );
  }

  return (
    <div className="h-screen w-screen grid grid-cols-[420px_1fr] bg-zinc-50 dark:bg-zinc-950">
      <aside className="overflow-y-auto border-r border-zinc-200 dark:border-zinc-800">
        <DayList trip={bundle.trip} />
      </aside>
      <main className="relative">
        {availableProviders.length > 1 && (
          <div className="absolute left-3 top-3 z-20 inline-flex rounded-md border border-zinc-200 bg-white p-0.5 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
            {(["google", "amap"] as MapProvider[]).map((provider) => (
              <button
                key={provider}
                type="button"
                onClick={() => setActiveProvider(provider)}
                className={`h-8 px-3 text-xs font-medium transition-colors ${
                  currentProvider === provider
                    ? "rounded bg-zinc-950 text-white dark:bg-zinc-100 dark:text-zinc-950"
                    : "text-zinc-600 hover:text-zinc-950 dark:text-zinc-400 dark:hover:text-zinc-50"
                }`}
              >
                {provider === "google" ? "Google" : "高德"}
              </button>
            ))}
          </div>
        )}
        {mapsCfg === null ? (
          <div className="h-full flex items-center justify-center text-zinc-500 text-sm">
            Loading map…
          </div>
        ) : currentProvider === "amap" ? (
          mapsCfg.amap_js_key ? (
            <AmapTripMap trip={bundle.trip} apiKey={mapsCfg.amap_js_key} />
          ) : (
            <div className="h-full flex items-center justify-center text-zinc-500 text-sm p-8 text-center">
              <div>
                <div className="font-medium mb-1">高德地图 key 未设置。</div>
                <div className="text-xs">
                  Add <code>AMAP_JS_KEY=…</code> to <code>.env</code> and
                  restart the server to enable the 高德 alternative.
                  <br />
                  The day-list view still works without a map.
                </div>
              </div>
            </div>
          )
        ) : mapsCfg.key ? (
          <TripMap trip={bundle.trip} apiKey={mapsCfg.key} />
        ) : (
          <div className="h-full flex items-center justify-center text-zinc-500 text-sm p-8 text-center">
            <div>
              <div className="font-medium mb-1">Google Maps key not set.</div>
              <div className="text-xs">
                Drop your key into <code>.env</code> as{" "}
                <code>GOOGLE_MAPS_API_KEY=…</code> and restart the server.
                <br />
                The day-list view still works without a map.
              </div>
            </div>
          </div>
        )}
      </main>
    </div>
  );
}
