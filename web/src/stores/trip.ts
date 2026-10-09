import { create } from "zustand";

import { api } from "@/lib/api";
import type { LiveStatus } from "@/lib/live-updates";
import type { PlanRevision, TripBundle } from "@/lib/types";

interface TripState {
  bundle: TripBundle | null;
  loading: boolean;
  error: string | null;
  /**
   * Revision the current `bundle` is at least as new as: the server hashes it
   * before reading the payload, so a change landing in between is caught by the
   * next live event instead of being mistaken for already applied.
   */
  revision: string | null;
  /** Active snapshot name of the loaded plan (null for legacy `plans/active/`). */
  snapshot: string | null;
  /** Wall-clock ms of the last live refresh that brought in a new revision. */
  lastUpdatedAt: number | null;
  liveStatus: LiveStatus;
  /** Initial load: drives the full-screen loading/error states. */
  load: () => Promise<void>;
  /**
   * Live refresh to `target`: refetch the trip without touching `loading` or
   * clearing the current bundle, so selection, map camera and scroll stay put.
   * Rejects on failure and keeps the previous bundle.
   */
  refresh: (target: PlanRevision) => Promise<void>;
  setLiveStatus: (status: LiveStatus) => void;
}

export const useTripStore = create<TripState>((set) => ({
  bundle: null,
  loading: false,
  error: null,
  revision: null,
  snapshot: null,
  lastUpdatedAt: null,
  liveStatus: "connecting",
  load: async () => {
    set({ loading: true, error: null });
    try {
      const bundle = await api.trip();
      set({
        bundle,
        loading: false,
        revision: bundle.revision ?? null,
        snapshot: bundle.snapshot ?? null,
      });
    } catch (e) {
      set({ error: (e as Error).message, loading: false });
    }
  },
  refresh: async (target) => {
    const bundle = await api.trip();
    set({
      bundle,
      error: null,
      // The payload's own revision also covers backfill writes made while
      // serving it, so those never come back as another change.
      revision: bundle.revision ?? target.revision,
      snapshot:
        bundle.snapshot !== undefined ? bundle.snapshot : target.snapshot,
      lastUpdatedAt: Date.now(),
    });
  },
  setLiveStatus: (liveStatus) => set({ liveStatus }),
}));
