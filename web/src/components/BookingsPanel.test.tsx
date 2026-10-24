import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import type { Reservation } from "@/lib/types";
import { useUIStore } from "@/stores/ui";

import { BookingsPanel } from "./BookingsPanel";

function reservation(id: string, cost: number | null): Reservation {
  return {
    id,
    title: id,
    type: "lodging",
    cost_total: cost,
    related_day_dates: [],
    metadata: {},
    notes: "",
  } as Reservation;
}

describe("BookingsPanel unknown prices", () => {
  beforeEach(() => useUIStore.setState({ locale: "en" }));

  it("does not present unknown booking costs as a free trip", () => {
    render(<BookingsPanel reservations={[reservation("Research", null)]} />);
    expect(screen.getByText(/Total unverified/)).toBeInTheDocument();
    expect(screen.queryByText(/\$0/)).toBeNull();
  });

  it("distinguishes a known subtotal from a fully priced trip", () => {
    render(
      <BookingsPanel
        reservations={[reservation("Known", 100), reservation("Unknown", null)]}
      />,
    );
    expect(
      screen.getByText(/Known subtotal \$100; 1 unverified/),
    ).toBeInTheDocument();
  });
});
