"""Airport reference data — coords, IATA codes, IANA timezones.

Used by the great-circle flight path renderer (drawing arcs through layover
airports) and by flight-Item TZ resolution. Hand-curated; no API call.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Airport:
    iata: str
    name: str
    city: str
    country: str
    lat: float
    lng: float
    timezone: str  # IANA


AIRPORTS: dict[str, Airport] = {
    a.iata: a
    for a in [
        # ── Mainland US (origins / connections) ─────────────────────────
        Airport(
            "PIT", "Pittsburgh Intl", "Pittsburgh", "USA", 40.4915, -80.2329, "America/New_York"
        ),
        Airport("ORD", "Chicago O'Hare", "Chicago", "USA", 41.9742, -87.9073, "America/Chicago"),
        Airport(
            "LAX",
            "Los Angeles Intl",
            "Los Angeles",
            "USA",
            33.9416,
            -118.4085,
            "America/Los_Angeles",
        ),
        Airport(
            "SFO",
            "San Francisco Intl",
            "San Francisco",
            "USA",
            37.6213,
            -122.3790,
            "America/Los_Angeles",
        ),
        Airport(
            "DFW", "Dallas-Fort Worth Intl", "Dallas", "USA", 32.8998, -97.0403, "America/Chicago"
        ),
        Airport("IAH", "George Bush Intl", "Houston", "USA", 29.9902, -95.3368, "America/Chicago"),
        Airport("DEN", "Denver Intl", "Denver", "USA", 39.8561, -104.6737, "America/Denver"),
        Airport(
            "PHX", "Phoenix Sky Harbor", "Phoenix", "USA", 33.4373, -112.0078, "America/Phoenix"
        ),
        Airport(
            "SEA",
            "Seattle-Tacoma Intl",
            "Seattle",
            "USA",
            47.4502,
            -122.3088,
            "America/Los_Angeles",
        ),
        # ── Hawaii ──────────────────────────────────────────────────────
        Airport(
            "HNL",
            "Daniel K. Inouye Intl (Honolulu)",
            "Honolulu",
            "USA",
            21.3245,
            -157.9251,
            "Pacific/Honolulu",
        ),
        Airport(
            "KOA",
            "Ellison Onizuka Kona Intl",
            "Kona",
            "USA",
            19.7388,
            -156.0456,
            "Pacific/Honolulu",
        ),
        Airport("OGG", "Kahului (Maui)", "Kahului", "USA", 20.8987, -156.4305, "Pacific/Honolulu"),
        Airport("LIH", "Lihue (Kauai)", "Lihue", "USA", 21.9760, -159.3389, "Pacific/Honolulu"),
        Airport("ITO", "Hilo", "Hilo", "USA", 19.7203, -155.0485, "Pacific/Honolulu"),
        # ── Asia (return destinations) ──────────────────────────────────
        Airport(
            "HKG", "Hong Kong Intl", "Hong Kong", "Hong Kong", 22.3080, 113.9185, "Asia/Hong_Kong"
        ),
        Airport("PVG", "Shanghai Pudong", "Shanghai", "China", 31.1443, 121.8083, "Asia/Shanghai"),
        Airport("ICN", "Incheon Intl", "Seoul", "South Korea", 37.4602, 126.4407, "Asia/Seoul"),
        Airport("NRT", "Narita Intl", "Tokyo", "Japan", 35.7720, 140.3929, "Asia/Tokyo"),
        Airport("HND", "Tokyo Haneda", "Tokyo", "Japan", 35.5494, 139.7798, "Asia/Tokyo"),
        Airport("HFE", "Hefei Xinqiao Intl", "Hefei", "China", 31.9800, 116.9764, "Asia/Shanghai"),
        Airport("PEK", "Beijing Capital", "Beijing", "China", 40.0801, 116.5846, "Asia/Shanghai"),
        Airport("PKX", "Beijing Daxing", "Beijing", "China", 39.5098, 116.4106, "Asia/Shanghai"),
    ]
}


def airport(iata: str) -> Airport | None:
    return AIRPORTS.get(iata.upper())


def great_circle_waypoints(
    a: tuple[float, float], b: tuple[float, float], n: int = 32
) -> list[tuple[float, float]]:
    """Sample n points along the great-circle path from a to b.

    Returns [(lat, lng)] inclusive of endpoints. n=32 gives a smooth-looking
    arc on a Web Mercator world map without too many vertices.
    """
    import math

    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    d = 2 * math.asin(
        math.sqrt(
            math.sin((lat2 - lat1) / 2) ** 2
            + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
        )
    )
    if d == 0:
        return [a, b]
    out: list[tuple[float, float]] = []
    for i in range(n + 1):
        f = i / n
        ca = math.sin((1 - f) * d) / math.sin(d)
        cb = math.sin(f * d) / math.sin(d)
        x = ca * math.cos(lat1) * math.cos(lon1) + cb * math.cos(lat2) * math.cos(lon2)
        y = ca * math.cos(lat1) * math.sin(lon1) + cb * math.cos(lat2) * math.sin(lon2)
        z = ca * math.sin(lat1) + cb * math.sin(lat2)
        lat = math.degrees(math.atan2(z, math.sqrt(x * x + y * y)))
        lon = math.degrees(math.atan2(y, x))
        out.append((lat, lon))
    return out


def flight_path_through(*iata_codes: str, samples_per_leg: int = 32) -> list[tuple[float, float]]:
    """Build a great-circle polyline through a sequence of airports."""
    coords: list[tuple[float, float]] = []
    for c in iata_codes:
        ap = airport(c)
        if ap is not None:
            coords.append((ap.lat, ap.lng))
    if len(coords) < 2:
        return []
    out: list[tuple[float, float]] = []
    for a, b in zip(coords, coords[1:], strict=False):
        seg = great_circle_waypoints(a, b, samples_per_leg)
        out.extend(seg if not out else seg[1:])
    return out
