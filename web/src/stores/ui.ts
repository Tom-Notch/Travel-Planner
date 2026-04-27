import { create } from 'zustand';

interface UIState {
  /** date of the day currently expanded in the left panel ("YYYY-MM-DD"). */
  expandedDayDate: string | null;
  /** id of the item the user is hovering — drives map marker pulse. */
  hoveredItemId: string | null;
  /** id of the item currently selected (click) — sticky highlight. */
  selectedItemId: string | null;

  setExpandedDay: (d: string | null) => void;
  setHoveredItem: (id: string | null) => void;
  setSelectedItem: (id: string | null) => void;
}

export const useUIStore = create<UIState>((set) => ({
  expandedDayDate: null,
  hoveredItemId: null,
  selectedItemId: null,
  setExpandedDay: (d) => set({ expandedDayDate: d }),
  setHoveredItem: (id) => set({ hoveredItemId: id }),
  setSelectedItem: (id) => set({ selectedItemId: id }),
}));
