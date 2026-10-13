import { describe, expect, it } from "vitest";

import { bookingState, bookingTotals, sortReservations } from "./bookings";
import type { Reservation } from "./types";

function reservation(
  id: string,
  cost: number | null,
  extra: Partial<Reservation> = {},
): Reservation {
  return {
    id,
    type: "lodging",
    title: id,
    cost_total: cost,
    related_day_dates: [],
    metadata: {},
    notes: "",
    ...extra,
  } as Reservation;
}

describe("bookings", () => {
  it("treats a confirmation code or booked metadata as booked", () => {
    expect(bookingState(reservation("a", 1))).toBe("unbooked");
    expect(
      bookingState(reservation("b", 1, { confirmation_code: "XYZ" })),
    ).toBe("booked");
    expect(
      bookingState(
        reservation("c", 1, { metadata: { booking_state: "booked" } }),
      ),
    ).toBe("booked");
  });

  it("sums known costs by state and skips missing ones", () => {
    const totals = bookingTotals([
      reservation("flight", 250.5, { confirmation_code: "ABC" }),
      reservation("hotel", 1024),
      reservation("museum", null),
    ]);
    expect(totals).toEqual({ booked: 250.5, unbooked: 1024, total: 1274.5 });
  });

  it("lists still-to-book reservations first, then by date", () => {
    const sorted = sortReservations([
      reservation("booked", 1, {
        confirmation_code: "X",
        related_day_dates: ["2026-10-10"],
      }),
      reservation("later", 1, { related_day_dates: ["2026-10-15"] }),
      reservation("sooner", 1, { related_day_dates: ["2026-10-11"] }),
    ]);
    expect(sorted.map((r) => r.id)).toEqual(["sooner", "later", "booked"]);
  });
});
