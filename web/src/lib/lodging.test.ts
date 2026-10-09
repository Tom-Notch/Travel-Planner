import { describe, expect, it } from "vitest";

import { lodgingForNight } from "./lodging";
import type { Trip } from "./types";

const trip = {
  bases: [
    { name: "妹妹家", nights: ["2026-10-10"], place_ref: "sister-home" },
    {
      name: "HIE West LA",
      nights: ["2026-10-11", "2026-10-12"],
      place_ref: "hie-westla",
    },
  ],
} as unknown as Trip;

describe("lodgingForNight", () => {
  it("returns the base that claims the night", () => {
    expect(lodgingForNight(trip, "2026-10-12")?.place_ref).toBe("hie-westla");
    expect(lodgingForNight(trip, "2026-10-10")?.name).toBe("妹妹家");
  });

  it("returns null for nights without lodging, such as the last day", () => {
    expect(lodgingForNight(trip, "2026-10-13")).toBeNull();
  });
});
