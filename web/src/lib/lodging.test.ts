import { describe, expect, it } from "vitest";

import { lodgingForNight } from "./lodging";
import type { Trip } from "./types";

const trip = {
  bases: [
    { name: "民宿", nights: ["2026-10-10"], place_ref: "guesthouse" },
    {
      name: "Hotel B",
      nights: ["2026-10-11", "2026-10-12"],
      place_ref: "hotel-b",
    },
  ],
} as unknown as Trip;

describe("lodgingForNight", () => {
  it("returns the base that claims the night", () => {
    expect(lodgingForNight(trip, "2026-10-12")?.place_ref).toBe("hotel-b");
    expect(lodgingForNight(trip, "2026-10-10")?.name).toBe("民宿");
  });

  it("returns null for nights without lodging, such as the last day", () => {
    expect(lodgingForNight(trip, "2026-10-13")).toBeNull();
  });
});
