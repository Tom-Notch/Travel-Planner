/**
 * Map-renderer registry — the frontend mirror of the backend provider registry
 * and the i18n locale registry. Each map provider declares its id, label, how to
 * pull its key from the maps config, and which component renders it. Adding a
 * provider = one entry here; MapApp iterates the registry instead of hard-coding
 * google-vs-amap branches.
 */

import type { ComponentType } from "react";

import { AmapTripMap } from "./AmapTripMap";
import { TripMap } from "./TripMap";
import type { MapProvider, MapsKeyResponse, Trip } from "@/lib/types";

export interface MapRenderer {
  id: MapProvider;
  label: string;
  /** The provider's browser SDK key from the maps config, if configured. */
  apiKey: (cfg: MapsKeyResponse) => string | undefined;
  Component: ComponentType<{ trip: Trip; apiKey: string }>;
}

export const MAP_RENDERERS: MapRenderer[] = [
  {
    id: "google",
    label: "Google",
    apiKey: (cfg) => cfg.key || undefined,
    Component: TripMap,
  },
  {
    id: "amap",
    label: "高德",
    apiKey: (cfg) => cfg.amap_js_key || undefined,
    Component: AmapTripMap,
  },
];

export function getRenderer(id: MapProvider): MapRenderer | undefined {
  return MAP_RENDERERS.find((r) => r.id === id);
}

/** Renderers whose key is configured (credential-gated, like the backend). */
export function availableRenderers(cfg: MapsKeyResponse): MapRenderer[] {
  return MAP_RENDERERS.filter((r) => !!r.apiKey(cfg));
}

/** Recommended provider if available, else the first available, else null. */
export function defaultProvider(cfg: MapsKeyResponse): MapProvider | null {
  const available = availableRenderers(cfg);
  if (available.length === 0) return null;
  const recommended = cfg.recommended_provider;
  if (recommended && available.some((r) => r.id === recommended)) {
    return recommended;
  }
  return available[0].id;
}
