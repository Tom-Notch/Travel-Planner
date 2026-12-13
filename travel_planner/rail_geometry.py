"""Rail alignment from public track edges and ordered, independently checked stops."""

from __future__ import annotations

import heapq
import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Any

Point = tuple[float, float]
Edge = tuple[Point, Point, str]


def distance_km(a: Point, b: Point) -> float:
    """Approximate distance for local rail edges and station snapping."""
    return 111.2 * math.hypot(
        a[0] - b[0], (a[1] - b[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    )


def track_edges(data: dict[str, Any], *, ferry: bool = False) -> Iterable[Edge]:
    """Read OSM API/Overpass JSON or a WGS-84 railway GeoJSON extract."""
    if data.get("type") == "FeatureCollection":
        for feature in data["features"]:
            props = feature.get("properties") or {}
            kind = props.get("route") or props.get("fclass") or props.get("railway")
            allowed = {"ferry"} if ferry else {"rail", "narrow_gauge", "subway", "light_rail"}
            if kind not in allowed:
                continue
            geom = feature.get("geometry") or {}
            lines = (
                geom["coordinates"]
                if geom.get("type") == "MultiLineString"
                else [geom["coordinates"]]
                if geom.get("type") == "LineString"
                else []
            )
            for line in lines:
                points = [(round(p[1], 6), round(p[0], 6)) for p in line]
                for a, b in zip(points, points[1:], strict=False):
                    yield a, b, props.get("name") or ""
        return
    if "elements" not in data:
        raise ValueError("Expected OSM JSON or railway GeoJSON")
    nodes = {e["id"]: (e["lat"], e["lon"]) for e in data["elements"] if e["type"] == "node"}
    for way in data["elements"]:
        tags = way.get("tags", {})
        if way["type"] != "way":
            continue
        if ferry:
            if tags.get("route") != "ferry":
                continue
        elif tags.get("railway") not in {"rail", "narrow_gauge", "subway", "light_rail"}:
            continue
        points = (
            [(p["lat"], p["lon"]) for p in way["geometry"]]
            if "geometry" in way
            else [nodes.get(n) for n in way["nodes"]]
        )
        for a, b in zip(points, points[1:], strict=False):
            if a is not None and b is not None:
                yield a, b, tags.get("name") or ""


def reconstruct(
    edges: Iterable[Edge],
    stops: Sequence[Point],
    corridors: Sequence[Sequence[str]] = (),
    *,
    snap_km: float = 0.8,
) -> list[Point]:
    """Route over track edges only; fail if any ordered stop cannot be connected."""
    if len(stops) < 2 or (corridors and len(corridors) != len(stops) - 1):
        raise ValueError("Provide at least two stops and one corridor list per leg, if supplied")
    graph: dict[Point, dict[Point, str]] = defaultdict(dict)
    for a, b, name in edges:
        if a != b:
            graph[a][b] = graph[b][a] = name
    if not graph:
        raise ValueError("No railway track edges found")
    anchors = [min(graph, key=lambda p: distance_km(p, stop)) for stop in stops]
    if any(distance_km(a, b) > snap_km for a, b in zip(stops, anchors, strict=True)):
        raise ValueError("A stop is too far from the source railway tracks")
    result: list[Point] = []
    for j, (origin, dest) in enumerate(zip(anchors, anchors[1:], strict=False)):
        if origin == dest:
            raise ValueError("Consecutive stops matched the same track node")
        preferred = corridors[j] if corridors else ()
        queue = [(0.0, origin)]
        costs = {origin: 0.0}
        previous: dict[Point, Point] = {}
        while queue:
            cost, current = heapq.heappop(queue)
            if cost != costs[current]:
                continue
            if current == dest:
                break
            for neighbor, name in graph[current].items():
                multiplier = (
                    1.0
                    if not preferred or any(s in name for s in preferred)
                    else 1.5
                    if not name
                    else 2.2
                )
                score = cost + distance_km(current, neighbor) * multiplier
                if score < costs.get(neighbor, math.inf):
                    costs[neighbor] = score
                    previous[neighbor] = current
                    heapq.heappush(queue, (score, neighbor))
        if dest not in previous:
            raise ValueError(f"No continuous mapped rail path between stops {j + 1} and {j + 2}")
        path = [dest]
        while path[-1] != origin:
            path.append(previous[path[-1]])
        result.extend(reversed(path[:-1] if result else path))
    return result


def main() -> None:
    """Import an explicitly sourced alignment into a revision-checked draft."""
    import argparse
    import json
    from pathlib import Path

    import polyline

    from travel_planner.pipeline import PlanPipeline

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("plan")
    parser.add_argument("item")
    parser.add_argument("spec", type=Path, help="JSON with stops, source and optional corridors")
    parser.add_argument("tracks", type=Path, nargs="+")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--snap-km", type=float, default=0.8)
    args = parser.parse_args()
    spec = json.loads(args.spec.read_text())
    source = spec.get("source")
    if not isinstance(source, str) or not source.strip():
        parser.error("Provide the route data source and attribution in spec.source")
    pipeline = PlanPipeline(args.workspace, allow_network=False)
    view = pipeline.store.get(args.plan)
    draft = view.draft.model_copy(deep=True)
    item = next((i for day in draft.days for i in day.items if i.id == args.item), None)
    if item is None or item.mode not in {"train", "subway", "ferry"}:
        parser.error("Item must be a train, subway or ferry leg")
    points = reconstruct(
        (
            edge
            for file in args.tracks
            for edge in track_edges(json.loads(file.read_text()), ferry=item.mode == "ferry")
        ),
        [tuple(stop) for stop in spec["stops"]],
        spec.get("corridors", ()),
        snap_km=args.snap_km,
    )
    if len(set(points)) < 3:
        parser.error("Source does not supply a multi-vertex alignment")
    for endpoint, pid in zip(
        (points[0], points[-1]), (item.from_place_id, item.to_place_id), strict=True
    ):
        place = draft.places.get(pid) if pid else None
        if (
            place is None
            or place.lat is None
            or place.lng is None
            or distance_km(endpoint, (place.lat, place.lng)) > args.snap_km
        ):
            parser.error("Track endpoint does not match the itinerary location")
    item.polyline = polyline.encode(points)
    item.notes = f"{item.notes}\n路線資料：{source}".strip()
    item.notes_en = f"{item.notes_en or ''}\nRoute source: {source}".strip()
    result = pipeline.store.replace(args.plan, view.revision, draft, trusted_routes=True)
    print(result.revision)


if __name__ == "__main__":
    main()
