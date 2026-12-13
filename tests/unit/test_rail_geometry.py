import pytest

from travel_planner.rail_geometry import reconstruct, track_edges


def test_ordered_stops_disallow_shortcut() -> None:
    a, b, c = (30.0, 110.0), (30.1, 110.1), (30.0, 110.2)
    assert reconstruct([(a, c, ""), (a, b, ""), (b, c, "")], [a, b, c]) == [a, b, c]
    with pytest.raises(ValueError, match="No continuous"):
        reconstruct([(a, b, ""), (c, (30.1, 110.2), "")], [a, b, c])


def test_ferry_filter_excludes_tracks_and_roads() -> None:
    document = {
        "type": "FeatureCollection",
        "features": [
            {
                "properties": {"route": name},
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[120, 24], [121, 25]],
                },
            }
            for name in ("rail", "ferry", "road")
        ],
    }
    assert len(list(track_edges(document, ferry=True))) == 1
    assert len(list(track_edges(document))) == 1
