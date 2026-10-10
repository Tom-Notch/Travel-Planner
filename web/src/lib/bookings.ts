/**
 * Booking state of a trip, derived from its reservations.
 *
 * A reservation is "booked" once it has a confirmation code or its metadata says
 * so; otherwise it is a recommendation still waiting for a decision. Estimated
 * totals add every reservation's `cost_total` (taxes or fees the source did not
 * show are not included).
 */

import type { Reservation } from "./types";

/** Whether a reservation still needs booking. */
export type BookingState = "booked" | "unbooked";

/**
 * Classify a reservation as booked or still to book.
 *
 * @param reservation Reservation to classify.
 * @returns "booked" when confirmed, otherwise "unbooked".
 */
export function bookingState(reservation: Reservation): BookingState {
  const state = reservation.metadata?.booking_state;
  if (reservation.confirmation_code || state === "booked") return "booked";
  return "unbooked";
}

/**
 * Sum the known costs of a trip's reservations.
 *
 * @param reservations Trip reservations.
 * @returns Booked and still-to-book totals plus their sum; reservations
 *   without a cost are skipped.
 */
export function bookingTotals(reservations: Reservation[]): {
  booked: number;
  unbooked: number;
  total: number;
} {
  let booked = 0;
  let unbooked = 0;
  for (const reservation of reservations) {
    const cost = reservation.cost_total;
    if (cost == null || !Number.isFinite(cost)) continue;
    if (bookingState(reservation) === "booked") booked += cost;
    else unbooked += cost;
  }
  return { booked, unbooked, total: booked + unbooked };
}

/**
 * Order reservations for display: still-to-book first, then by first related day.
 *
 * @param reservations Trip reservations.
 * @returns A new, sorted array.
 */
export function sortReservations(reservations: Reservation[]): Reservation[] {
  const firstDay = (r: Reservation): string =>
    [...r.related_day_dates].sort()[0] ?? "9999-12-31";
  return [...reservations].sort((a, b) => {
    const stateOrder =
      Number(bookingState(a) === "booked") -
      Number(bookingState(b) === "booked");
    return stateOrder !== 0
      ? stateOrder
      : firstDay(a).localeCompare(firstDay(b));
  });
}
