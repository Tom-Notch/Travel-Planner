/**
 * Thin fetch wrappers to the FastAPI backend. The Astro dev server proxies
 * /api/* to http://127.0.0.1:8787 (see astro.config.mjs).
 */

import type {
  LocationPreview,
  MapProvider,
  MapsKeyResponse,
  PlanRevision,
  SnapshotsResponse,
  TripBundle,
} from "./types";

async function getJSON<T>(url: string): Promise<T> {
  const res = await fetch(url);
  if (!res.ok) {
    throw new Error(`${url} returned ${res.status}`);
  }
  return res.json() as Promise<T>;
}

async function postJSON<T>(url: string, body: unknown = {}): Promise<T> {
  const res = await fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    throw new Error(`${url} returned ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  trip: () => getJSON<TripBundle>("/api/trip"),
  /** Cheap content revision of the active plan; changes whenever its data does. */
  tripRevision: () => getJSON<PlanRevision>("/api/trip/revision"),
  snapshots: () => getJSON<SnapshotsResponse>("/api/snapshots"),
  loadSnapshot: (name: string) =>
    postJSON<{ active: string }>(
      `/api/snapshots/load/${encodeURIComponent(name)}`,
    ),
  mapsKey: () => getJSON<MapsKeyResponse>("/api/maps-key"),
  health: () => getJSON<{ status: string }>("/api/health"),
  placePreview: (placeId: string, provider: MapProvider = "google") =>
    getJSON<LocationPreview | null>(
      `/api/places/${encodeURIComponent(placeId)}/preview?provider=${provider}`,
    ),
};
