/**
 * TypeScript mirrors of the Python Pydantic models in travel_planner/models.py.
 * Kept hand-rolled (no codegen) — small surface area, easy to audit.
 */

export type ItemType =
  | "activity"
  | "transit"
  | "meal"
  | "lodging_check"
  | "flight"
  | "free_time"
  | "note";

export type TransitMode =
  | "driving"
  | "walking"
  | "uber"
  | "taxi"
  | "bus"
  | "subway"
  | "train"
  | "ferry"
  | "flight"
  | "shuttle";

export type DayPacing = "chill" | "balanced" | "packed";

export type BookingStatus =
  | "unbooked"
  | "reserved"
  | "confirmed"
  | "completed"
  | "cancelled";

export type ReservationType =
  | "flight"
  | "lodging"
  | "activity"
  | "transit"
  | "rental_car"
  | "restaurant"
  | "other";

export interface Person {
  id: string;
  name: string;
  age?: number | null;
  interests?: string[];
  avoid?: string[];
  role: "leader" | "traveler";
  preferences: Record<string, unknown>;
}

export interface Place {
  id: string;
  name: string;
  name_en?: string | null;
  address?: string | null;
  address_en?: string | null;
  lat?: number | null;
  lng?: number | null;
  google_place_id?: string | null;
  rating?: number | null;
  user_ratings_total?: number | null;
  price_level?: number | null;
  photos?: string[];
  place_url?: string | null;
  street_view_url?: string | null;
  location_preview?: LocationPreview | null;
  opening_hours?: string[];
  timezone?: string | null;
  cached_at?: string | null;
  notes?: string;
  notes_en?: string | null;
}

export interface LocationPreview {
  kind:
    | "street_view_exact"
    | "panorama"
    | "place_photo"
    | "street_view_nearest"
    | "unavailable";
  image_url?: string | null;
  click_url?: string | null;
  message?: string | null;
  resolved_lat?: number | null;
  resolved_lng?: number | null;
  distance_meters?: number | null;
  attribution?: string[];
  is_fallback?: boolean;
  place_photo_url?: string | null;
}

export interface TimeWindow {
  start?: string | null; // "HH:MM:SS"
  end?: string | null;
  duration_minutes?: number | null;
}

export interface Item {
  id: string;
  type: ItemType;
  title: string;
  title_en?: string | null;
  notes: string;
  notes_en?: string | null;
  place_id?: string | null;
  from_place_id?: string | null;
  to_place_id?: string | null;
  mode?: TransitMode | null;
  polyline?: string | null;
  waypoints?: [number, number][];
  scheduled_start?: string | null;
  scheduled_end?: string | null;
  done?: boolean;
  luggage?: {
    pieces: number;
    stored_at?: string | null;
    max_walk_m?: number | null;
  } | null;
  time_window?: TimeWindow | null;
  dep_timezone?: string | null;
  arr_timezone?: string | null;
  distance_meters?: number | null;
  duration_seconds?: number | null;
  carrier?: string | null;
  vehicle_id?: string | null;
  cost_estimate_per_person?: number | null;
  cost_total?: number | null;
  booking_url?: string | null;
  reservation_id?: string | null;
  booking_status: BookingStatus;
  confirmation_code?: string | null;
  tags: string[];
  icon?: string | null; // optional emoji override; falls back to TYPE_EMOJI by item.type
}

export interface Day {
  forecasts?: {
    place_id: string;
    local_date: string;
    checked_at: string;
    low_c: number;
    high_c: number;
    rain_pct: number;
    wind_kmh: number;
    wear: string;
    wear_en: string;
    source: string;
  }[];
  weather_missing?: string[];
  observed_at?: string | null;
  completed_through?: string | null;
  changes?: string[];
  changes_en?: string[];
  date: string; // "YYYY-MM-DD"
  title?: string | null;
  title_en?: string | null;
  base?: string | null;
  base_en?: string | null;
  primary_timezone: string;
  pacing?: DayPacing | null;
  items: Item[];
  // Synthetic driving legs auto-generated between consecutive stops that no
  // explicit transit item bridges (see travel_planner/connections.py). Drawn on
  // the map like any routed leg but never listed in the itinerary.
  connections?: Item[];
  notes: string;
  notes_en?: string | null;
}

export interface Reservation {
  id: string;
  type: ReservationType;
  title: string;
  title_en?: string | null;
  confirmation_code?: string | null;
  booking_url?: string | null;
  cost_total?: number | null;
  cost_per_person?: number | null;
  related_day_dates: string[];
  place_id?: string | null;
  metadata: Record<string, unknown>;
  notes: string;
  notes_en?: string | null;
}

export interface Base {
  name: string;
  name_en?: string | null;
  nights: string[];
  place_ref?: string | null;
}

export interface Budget {
  total_ceiling_usd?: number | null;
  buffer_pct: number;
  by_category_caps: Record<string, number>;
  currency: string;
}

export interface TripMetadata {
  id: string;
  title: string;
  title_en?: string | null;
  start_date: string;
  end_date: string;
  primary_destination: string;
  primary_destination_en?: string | null;
  timezone_default: string;
  currency: string;
}

export interface Trip {
  metadata: TripMetadata;
  people: Person[];
  bases: Base[];
  days: Day[];
  reservations: Reservation[];
  places: Record<string, Place>;
  budget: Budget;
  preferences: Record<string, unknown>;
  notes: string;
  notes_en?: string | null;
}

export interface Leg {
  from_item_id: string;
  to_item_id: string;
  from_place_id?: string | null;
  to_place_id?: string | null;
  distance_meters?: number | null;
  duration_seconds?: number | null;
  mode: "driving" | "walking" | "transit" | "bicycling";
  polyline?: string | null;
}

export interface GapWarning {
  day_date: string;
  after_item_id?: string | null;
  before_item_id?: string | null;
  gap_seconds: number;
  severity: "info" | "warn" | "error";
  message: string;
}

export interface TripBundle {
  trip: Trip;
  legs: Record<string, Leg[]>; // keyed by day date
  gaps: GapWarning[];
  execution_check?: {
    status: "not_configured" | "feasible" | "invalid";
    issues: string[];
    scope: string;
  };
  /**
   * Content revision hashed before the server read this payload, so the data is
   * never older than it. Absent from older backends.
   */
  revision?: string;
  /** Active snapshot name; null for the legacy `plans/active/` directory. */
  snapshot?: string | null;
}

export interface SnapshotsResponse {
  snapshots: string[];
  active: string | null;
}

/**
 * Content revision of the active plan (`GET /api/trip/revision` and the
 * `revision` events of `GET /api/events`). Equal revisions mean equal plan data.
 */
export interface PlanRevision {
  revision: string;
  /** Active snapshot name; null for the legacy `plans/active/` directory. */
  snapshot: string | null;
}

export interface MapsKeyResponse {
  /** Legacy default provider. Kept as Google so Amap is an alternative, not a replacement. */
  provider?: MapProvider;
  /** Optional recommendation from the backend, e.g. Amap for China trips. */
  recommended_provider?: MapProvider;
  /** Providers with configured browser SDK keys. */
  available_providers?: MapProvider[];
  /** Google Maps JS SDK key. */
  key: string;
  /** Amap (高德) JS SDK key. */
  amap_js_key?: string;
}

export type MapProvider = "google" | "amap";
