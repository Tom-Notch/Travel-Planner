import { describe, expect, it } from "vitest";

import type { Item, Place } from "./types";
import {
  transitPath,
  segmentGlyph,
  visibleMidpoint,
  type LatLng,
} from "./trip-geometry";

describe("visibleMidpoint", () => {
  it("returns the true geometric middle of a 2-point leg (not an endpoint)", () => {
    // Regression: a straight teleport leg is only [from, to]; the old
    // floor(len/2) index landed on the destination endpoint.
    const path: LatLng[] = [
      { lat: 0, lng: 0 },
      { lat: 0, lng: 10 },
    ];
    const mid = visibleMidpoint(path, null);
    expect(mid).toEqual({ lat: 0, lng: 5 });
  });

  it("splits by arc length, not by vertex count", () => {
    // Three points, second segment much longer — midpoint sits in the long leg.
    const path: LatLng[] = [
      { lat: 0, lng: 0 },
      { lat: 0, lng: 1 },
      { lat: 0, lng: 11 },
    ];
    const mid = visibleMidpoint(path, null);
    // total length 11, half = 5.5 → 4.5 into the second segment from lng=1.
    expect(mid?.lng).toBeCloseTo(5.5, 5);
  });

  it("uses the middle of the longest on-screen run and hides when off-screen", () => {
    const path: LatLng[] = [
      { lat: 0, lng: 0 },
      { lat: 0, lng: 1 },
      { lat: 0, lng: 2 },
      { lat: 0, lng: 3 },
    ];
    // Viewport covers lng 0..2 only → run [0,2], midpoint at lng 1.
    const inside = (p: LatLng) => p.lng <= 2;
    expect(visibleMidpoint(path, inside)?.lng).toBeCloseTo(1, 5);
    // Nothing visible → null (caller hides the label).
    expect(visibleMidpoint(path, () => false)).toBeNull();
  });
});

describe("segmentGlyph", () => {
  it("picks a mode-appropriate glyph", () => {
    expect(segmentGlyph({ isFlight: true, mode: "flight" })).toBe("✈");
    expect(segmentGlyph({ isFlight: false, mode: "train" })).toBe("🚄");
    expect(segmentGlyph({ isFlight: false, mode: "subway" })).toBe("🚇");
    expect(segmentGlyph({ isFlight: false, mode: "ferry" })).toBe("⛴");
    expect(segmentGlyph({ isFlight: false, mode: "driving" })).toBe("🚗");
    expect(segmentGlyph({ isFlight: false, mode: null })).toBe("🚗");
  });
});

describe("rail route fallback", () => {
  it.each(["train", "subway"] as const)(
    "never draws a %s endpoint shortcut",
    (mode) => {
      const item = {
        type: "transit",
        mode,
        from_place_id: "a",
        to_place_id: "b",
        waypoints: [
          [1, 2],
          [3, 4],
        ],
      } as Item;
      const places = {
        a: { id: "a", name: "Station A", lat: 1, lng: 2 },
        b: { id: "b", name: "Station B", lat: 3, lng: 4 },
      } satisfies Record<string, Place>;
      expect(transitPath(item, places).path).toEqual([]);
      expect(
        transitPath(
          { ...item, polyline: "_p~iF~ps|U_ulLnnqC_mqNvxq" + "`@" },
          places,
        ).path,
      ).toHaveLength(3);
    },
  );
});
