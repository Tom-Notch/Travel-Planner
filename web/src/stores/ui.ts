import { create } from "zustand";

import {
  detectLocale,
  persistLocale,
  setCurrentLocale,
  syncUrlLocale,
  type Locale,
} from "@/lib/i18n/locale";
import {
  applyThemeClass,
  detectTheme,
  persistTheme,
  resolveDark,
  type Theme,
} from "@/lib/theme";

interface UIState {
  /** date of the day currently expanded in the left panel ("YYYY-MM-DD"). */
  expandedDayDate: string | null;
  /** id of the item the user is hovering — drives map marker pulse. */
  hoveredItemId: string | null;
  /** id of the item currently selected (click) — sticky highlight. */
  selectedItemId: string | null;
  /** active UI language; source of truth for i18n. */
  locale: Locale;
  /** light / dark / system theme preference. */
  theme: Theme;
  /** whether the effective theme is dark right now (resolves "system"). */
  isDark: boolean;

  setExpandedDay: (d: string | null) => void;
  setHoveredItem: (id: string | null) => void;
  setSelectedItem: (id: string | null) => void;
  setLocale: (l: Locale) => void;
  setTheme: (t: Theme) => void;
  /** Called by the OS-scheme watcher to refresh isDark while on "system". */
  refreshIsDark: () => void;
}

const initialLocale = detectLocale();
// Seed the module-level locale so pure formatters match the store from the start,
// and normalize the URL to reflect the resolved locale (clean URL for English).
setCurrentLocale(initialLocale);
syncUrlLocale(initialLocale);

const initialTheme = detectTheme();
applyThemeClass(initialTheme);

export const useUIStore = create<UIState>((set) => ({
  expandedDayDate: null,
  hoveredItemId: null,
  selectedItemId: null,
  locale: initialLocale,
  theme: initialTheme,
  isDark: resolveDark(initialTheme),
  setExpandedDay: (d) => set({ expandedDayDate: d }),
  setHoveredItem: (id) => set({ hoveredItemId: id }),
  setSelectedItem: (id) => set({ selectedItemId: id }),
  setLocale: (l) => {
    setCurrentLocale(l);
    persistLocale(l);
    syncUrlLocale(l);
    set({ locale: l });
  },
  setTheme: (t) => {
    persistTheme(t);
    applyThemeClass(t);
    set({ theme: t, isDark: resolveDark(t) });
  },
  refreshIsDark: () =>
    set((s) => {
      applyThemeClass(s.theme);
      return { isDark: resolveDark(s.theme) };
    }),
}));
