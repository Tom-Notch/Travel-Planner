import { useEffect, useState } from "react";

import { DayList } from "./DayList";
import { TripMap } from "./TripMap";
import { api } from "@/lib/api";
import { useTripStore } from "@/stores/trip";

export function MapApp() {
  const { bundle, loading, error, load } = useTripStore();
  const [mapsKey, setMapsKey] = useState<string | null>(null);

  useEffect(() => {
    void load();
    api
      .mapsKey()
      .then((r) => setMapsKey(r.key))
      .catch(() => setMapsKey(""));
  }, [load]);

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
        {mapsKey ? (
          <TripMap trip={bundle.trip} apiKey={mapsKey} />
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
