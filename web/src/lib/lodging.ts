/**
 * Where each night of a trip is spent. Lodging comes from the trip's bases:
 * a base lists its nights and, through `place_ref`, the lodging place.
 */

import type { Base, Trip } from "./types";

/**
 * Find the base whose nights include `date` (the night starting that day).
 *
 * @param trip Trip with bases.
 * @param date ISO day (YYYY-MM-DD).
 * @returns The base for that night, or null when no base claims it (for
 *   example the trip's last day, which ends at home).
 */
export function lodgingForNight(trip: Trip, date: string): Base | null {
  return trip.bases.find((base) => base.nights.includes(date)) ?? null;
}
