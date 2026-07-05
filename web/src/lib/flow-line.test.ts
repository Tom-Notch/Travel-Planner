import { describe, expect, it } from "vitest";

import {
  cumulativeLengths,
  pixelCumulative,
  pointAtDistance,
  resamplePath,
  sampleChevron,
  type LngLat,
  type XY,
} from "./flow-line";

// A simple L-shaped path near the equator so the cos(lat) correction is ~1 and
// distances read in plain degrees.
const PATH: LngLat[] = [
  [0, 0],
  [0, 1], // 1 deg north
  [1, 1], // 1 deg east
];

describe("cumulativeLengths", () => {
  it("accumulates segment lengths from zero", () => {
    const { cum, total } = cumulativeLengths(PATH);
    expect(cum[0]).toBe(0);
    expect(cum[1]).toBeCloseTo(1, 5);
    expect(total).toBeCloseTo(2, 3);
  });

  it("returns zero total for a degenerate single point", () => {
    expect(cumulativeLengths([[5, 5]]).total).toBe(0);
  });
});

describe("pointAtDistance", () => {
  it("clamps to the endpoints outside the range", () => {
    const { cum } = cumulativeLengths(PATH);
    expect(pointAtDistance(PATH, cum, -3)).toEqual([0, 0]);
    expect(pointAtDistance(PATH, cum, 999)).toEqual([1, 1]);
  });

  it("interpolates the midpoint of the first segment", () => {
    const { cum } = cumulativeLengths(PATH);
    expect(pointAtDistance(PATH, cum, 0.5)).toEqual([0, 0.5]);
  });
});

describe("resamplePath", () => {
  it("returns the path unchanged when already under the cap", () => {
    expect(resamplePath(PATH, 10)).toBe(PATH);
  });

  it("downsamples to exactly maxPoints, keeping the endpoints", () => {
    const dense: LngLat[] = Array.from({ length: 50 }, (_, i) => [0, i / 49]);
    const out = resamplePath(dense, 6);
    expect(out).toHaveLength(6);
    expect(out[0]).toEqual([0, 0]);
    expect(out[5][1]).toBeCloseTo(1, 5);
    // Evenly spaced by arc length.
    expect(out[1][1]).toBeCloseTo(0.2, 5);
  });
});

describe("pixelCumulative", () => {
  it("sums Euclidean pixel distances", () => {
    const pts: XY[] = [
      [0, 0],
      [3, 4], // 5px
      [3, 9], // +5px
    ];
    const { cum, total } = pixelCumulative(pts);
    expect(cum).toEqual([0, 5, 10]);
    expect(total).toBe(10);
  });
});

describe("sampleChevron", () => {
  const PX: XY[] = [
    [0, 0],
    [10, 0], // heading due +x (angle 0)
    [10, 10], // heading due +y (angle pi/2)
  ];

  it("returns position and heading along the first leg", () => {
    const { cum } = pixelCumulative(PX);
    const s = sampleChevron(PX, cum, 4);
    expect(s).not.toBeNull();
    expect(s?.x).toBeCloseTo(4, 5);
    expect(s?.y).toBeCloseTo(0, 5);
    expect(s?.angle).toBeCloseTo(0, 5);
  });

  it("turns the heading on the second leg", () => {
    const { cum } = pixelCumulative(PX);
    const s = sampleChevron(PX, cum, 15);
    expect(s?.angle).toBeCloseTo(Math.PI / 2, 5);
  });

  it("returns null out of range or for a degenerate path", () => {
    const { cum } = pixelCumulative(PX);
    expect(sampleChevron(PX, cum, -1)).toBeNull();
    expect(sampleChevron(PX, cum, 999)).toBeNull();
    expect(sampleChevron([[0, 0]], [0], 0)).toBeNull();
  });
});
