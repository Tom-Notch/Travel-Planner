import { create } from "zustand";

import {
  detectLocale,
  persistLocale,
  setCurrentLocale,
  syncUrlLocale,
  type Locale,
} from "@/lib/i18n/locale";

interface UIState {
  /** date of the day currently expanded in the left panel ("YYYY-MM-DD"). */
  expandedDayDate: string | null;
  /** id of the item the user is hovering — drives map marker pulse. */
  hoveredItemId: string | null;
  /** id of the item currently selected (click) — sticky highlight. */
  selectedItemId: string | null;
  /** active UI language; source of truth for i18n. */
  locale: Locale;

  setExpandedDay: (d: string | null) => void;
  setHoveredItem: (id: string | null) => void;
  setSelectedItem: (id: string | null) => void;
  setLocale: (l: Locale) => void;
}

const initialLocale = detectLocale();
// Seed the module-level locale so pure formatters match the store from the start,
// and normalize the URL to reflect the resolved locale (clean URL for English).
setCurrentLocale(initialLocale);
syncUrlLocale(initialLocale);

export const useUIStore = create<UIState>((set) => ({
  expandedDayDate: null,
  hoveredItemId: null,
  selectedItemId: null,
  locale: initialLocale,
  setExpandedDay: (d) => set({ expandedDayDate: d }),
  setHoveredItem: (id) => set({ hoveredItemId: id }),
  setSelectedItem: (id) => set({ selectedItemId: id }),
  setLocale: (l) => {
    setCurrentLocale(l);
    persistLocale(l);
    syncUrlLocale(l);
    set({ locale: l });
  },
}));
