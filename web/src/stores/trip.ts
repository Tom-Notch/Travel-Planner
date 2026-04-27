import { create } from "zustand";

import { api } from "@/lib/api";
import type { TripBundle } from "@/lib/types";

interface TripState {
  bundle: TripBundle | null;
  loading: boolean;
  error: string | null;
  load: () => Promise<void>;
}

export const useTripStore = create<TripState>((set) => ({
  bundle: null,
  loading: false,
  error: null,
  load: async () => {
    set({ loading: true, error: null });
    try {
      const bundle = await api.trip();
      set({ bundle, loading: false });
    } catch (e) {
      set({ error: (e as Error).message, loading: false });
    }
  },
}));
