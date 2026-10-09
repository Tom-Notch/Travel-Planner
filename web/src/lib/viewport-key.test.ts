import { describe, expect, it } from "vitest";

import type { RenderedMarker, RenderedSegment } from "./trip-geometry";
import type { Place } from "./types";
import { viewportKey } from "./viewport-key";

function marker(
  id: string,
  lat: number,
  lng: number,
  color = "#111",
): RenderedMarker {
  return {
    itemId: id,
    place: { id, name: id, lat, lng } as Place,
    color,
    selected: false,
    durationMinutes: null,
    smallestSeq: 1,
    members: [],
  };
}

function segment(
  id: string,
  path: [number, number][],
  color = "#222",
): RenderedSegment {
  return {
    itemId: id,
    color,
    path: path.map(([lat, lng]) => ({ lat, lng })),
    coordSystem: "wgs84",
    isFlight: false,
    isTeleport: false,
    mode: null,
    durationMinutes: null,
  };
}

describe("viewportKey", () => {
  const base = (): [RenderedMarker[], RenderedSegment[]] => [
    [marker("a", 34.04663, -118.44727), marker("b", 34.0782, -118.474)],
    [
      segment("ab", [
        [34.04663, -118.44727],
        [34.06, -118.46],
        [34.0782, -118.474],
      ]),
    ],
  ];

  it("is stable for re-built arrays with the same geometry", () => {
    const [m1, s1] = base();
    const [m2, s2] = base();
    expect(viewportKey(null, m1, s1, false)).toBe(
      viewportKey(null, m2, s2, false),
    );
  });

  it("ignores style-only changes such as hover colors", () => {
    const [m, s] = base();
    const restyled = s.map((seg) => ({ ...seg, color: "#f00" }));
    const highlighted = m.map((mk) => ({
      ...mk,
      selected: true,
      color: "#0f0",
    }));
    expect(viewportKey(null, highlighted, restyled, false)).toBe(
      viewportKey(null, m, s, false),
    );
  });

  it("changes when a place moves or a route changes", () => {
    const [m, s] = base();
    const moved = [marker("a", 34.05, -118.44727), m[1]];
    const rerouted = [
      segment("ab", [
        [34.04663, -118.44727],
        [34.07, -118.45],
        [34.0782, -118.474],
      ]),
    ];
    const key = viewportKey(null, m, s, false);
    expect(viewportKey(null, moved, s, false)).not.toBe(key);
    expect(viewportKey(null, m, rerouted, false)).not.toBe(key);
  });

  it("changes with the selection and flight padding", () => {
    const [m, s] = base();
    const key = viewportKey(null, m, s, false);
    expect(
      viewportKey(
        { kind: "point", point: { lat: 34.0782, lng: -118.474 } },
        m,
        s,
        false,
      ),
    ).not.toBe(key);
    expect(viewportKey(null, m, s, true)).not.toBe(key);
  });
});
