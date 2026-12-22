"""Bounded point forecasts, trip coverage and transparent outdoor date comparisons."""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
from pydantic import Field

from travel_planner.models import Day, Item, Place, StopForecast, Trip
from travel_planner.planning_models import PlanningModel

Goal = Literal["sunrise", "cloud_sea", "stars"]
HOURLY: str = (
    "cloud_cover,cloud_cover_low,cloud_cover_mid,cloud_cover_high,"
    "precipitation_probability,wind_speed_10m"
)
DAILY: str = (
    "temperature_2m_min,temperature_2m_max,precipitation_probability_max,"
    "wind_speed_10m_max,sunrise,sunset"
)


class OutlookTarget(PlanningModel):
    """A possible visit, including alternatives not on the timeline yet."""

    place_id: str
    dates: list[date] = Field(min_length=1)
    goal: Goal | None = None


class WeatherRequest(PlanningModel):
    """Request an explicit refresh before scheduling, never on read."""

    operation: Literal["weather"]
    targets: list[OutlookTarget] = Field(default_factory=list)


def stops(day: Day, trip: Trip) -> dict[tuple[str, date], str]:
    """Return each place and local date visited, including overnight arrivals.

    Args:
        day: Timeline day.
        trip: Place/timezone index.

    Returns:
        Keys in first-visit order and their IANA zones.
    """
    result: dict[tuple[str, date], str] = {}
    item: Item
    for item in day.items:
        for pid, stamp, tz in (
            (item.from_place_id, item.scheduled_start, item.dep_timezone),
            (
                item.to_place_id or item.place_id,
                item.scheduled_end if item.to_place_id else item.scheduled_start,
                item.arr_timezone,
            ),
        ):
            if not pid or pid not in trip.places:
                continue
            zone: str = tz or trip.places[pid].timezone or day.primary_timezone
            local: date = (
                stamp.astimezone(ZoneInfo(zone)).date() if stamp and stamp.tzinfo else day.date
            )
            result[pid, local] = zone
    return result


def clothing(low: float, high: float, rain: int, wind: float) -> tuple[str, str]:
    """Suggest layers for cold starts, daytime heat, precipitation and wind.

    Args:
        low: Daily low in Celsius.
        high: Daily high in Celsius.
        rain: Peak precipitation probability in percent.
        wind: Maximum wind speed in km/h.

    Returns:
        Chinese and English advice.
    """
    parts: list[tuple[str, str]] = [
        next(
            (zh, en)
            for threshold, zh, en in (
                (5, "保暖内衣、羽绒服和手套", "Thermals, down jacket and gloves"),
                (13, "抓绒和外套", "Fleece and jacket"),
                (20, "长袖和薄外套", "Long sleeves and light jacket"),
                (math.inf, "透气短袖", "Breathable short sleeves"),
            )
            if low < threshold
        )
    ]
    if high - low >= 9:
        parts.append(("分层穿，午后可脱", "Layer for a warmer afternoon"))
    if high >= 28:
        parts.append(("遮阳帽", "Sun hat"))
    if rain >= 40:
        parts.append(("带防雨外套", "Pack a waterproof shell"))
    if wind >= 30:
        parts.append(("防风层", "Windproof layer"))
    return "；".join(p[0] for p in parts), "; ".join(p[1] for p in parts)


def _outdoors(data: dict[str, Any], index: int) -> dict[str, float]:
    """Rank comparable windows, not probabilities of seeing a phenomenon.

    Args:
        data: Open-Meteo point response.
        index: Matched daily row.

    Returns:
        Lower-is-better penalties; suppress incomplete or polar-day windows.
    """
    result: dict[str, float] = {}
    try:
        dawn: datetime = datetime.fromisoformat(data["daily"]["sunrise"][index])
        dusk: datetime = datetime.fromisoformat(data["daily"]["sunset"][index])
        hourly: dict[str, list[Any]] = data["hourly"]
        for goal in ("sunrise", "cloud_sea", "stars"):
            rows: list[float] = []
            for j, raw in enumerate(hourly["time"]):
                t: datetime = datetime.fromisoformat(raw)
                if goal == "stars":
                    if t.date() != dusk.date() or t < dusk + timedelta(minutes=90):
                        continue
                elif abs((t - dawn).total_seconds()) > 3600:
                    continue
                if any(hourly[k][j] is None for k in HOURLY.split(",")):
                    continue
                sky: float = float(hourly["cloud_cover"][j])
                if goal == "cloud_sea":
                    # A proxy only: low clouds below clear upper layers.
                    sky = (
                        100
                        - hourly["cloud_cover_low"][j]
                        + max(hourly["cloud_cover_high"][j], hourly["cloud_cover_mid"][j])
                    ) / 2
                value: float = (
                    sky + hourly["precipitation_probability"][j] + 0.5 * hourly["wind_speed_10m"][j]
                )
                if math.isfinite(value):
                    rows.append(value)
            if rows:
                result[goal] = round(sum(rows) / len(rows), 1)
    except (TypeError, ValueError, IndexError, KeyError):
        pass
    return result


def _point(
    data: dict[str, Any], place: Place, local: date, zone: str, now: datetime
) -> StopForecast:
    """Parse a matched provider row; never coerce missing values to zero.

    Args:
        data: Forecast response.
        place: Resolved point.
        local: Requested local calendar date.
        zone: Requested timezone.
        now: Retrieval instant.

    Returns:
        Validated forecast for one place and date.
    """
    daily: dict[str, list[Any]] = data["daily"]
    i: int = daily["time"].index(local.isoformat())
    low: float = float(daily["temperature_2m_min"][i])
    high: float = float(daily["temperature_2m_max"][i])
    rain: int = int(daily["precipitation_probability_max"][i])
    wind: float = float(daily["wind_speed_10m_max"][i])
    if low > high or not all(map(math.isfinite, (low, high, wind))):
        raise ValueError("invalid forecast")
    zh: str
    en: str
    zh, en = clothing(low, high, rain, wind)
    assert place.lat is not None
    assert place.lng is not None
    return StopForecast(
        place_id=place.id,
        latitude=place.lat,
        longitude=place.lng,
        local_date=local,
        timezone=zone,
        checked_at=now,
        low_c=low,
        high_c=high,
        rain_pct=rain,
        wind_kmh=wind,
        wear=zh,
        wear_en=en,
        penalties=_outdoors(data, i),
    )


def available(day: Day, trip: Trip, now: datetime | None = None) -> list[StopForecast]:
    """Match stored forecasts to actual pins, optionally enforcing freshness.

    Args:
        day: Day holding snapshots.
        trip: Current place coordinates.
        now: Optional evaluation instant.

    Returns:
        Geographically valid rows, including candidate alternatives.
    """
    return [
        f
        for f in day.forecasts
        if f.place_id in trip.places
        and (f.latitude, f.longitude) == (trip.places[f.place_id].lat, trip.places[f.place_id].lng)
        and (not now or 0 <= (now - f.checked_at).total_seconds() <= 86400)
    ]


def day_weather(day: Day, trip: Trip) -> list[StopForecast]:
    """Select only actual stops for the app and print view.

    Args:
        day: Scheduled day.
        trip: Parent plan.

    Returns:
        Matching forecasts in travel order.
    """
    index: dict[tuple[str, date, str], StopForecast] = {
        (f.place_id, f.local_date, f.timezone): f for f in available(day, trip)
    }
    return [
        index[pid, local, z]
        for (pid, local), z in stops(day, trip).items()
        if (pid, local, z) in index
    ]


def refresh_weather(
    trip: Trip, request: WeatherRequest, *, max_calls: int, now: datetime | None = None
) -> tuple[int, list[str], list[str]]:
    """Fetch point forecasts for draft stops and optional pre-planning alternatives.

    Args:
        trip: Private working copy, with day shells and confirmed places.
        request: Additional targets and optional outdoor comparison goals.
        max_calls: Server-owned request budget, zero offline.
        now: Override retrieval instant for deterministic tests.

    Returns:
        Call count, gaps and best-first date recommendations. Never moves bookings.
    """
    now = now or datetime.now(UTC)
    issues: list[str] = []
    advice: list[str] = []
    calls: int = 0
    by_date: dict[date, Day] = {d.date: d for d in trip.days}
    if not by_date:
        return 0, ["create dated days and resolve locations before forecast preflight"], []
    needed: dict[date, dict[tuple[str, date], str]] = {d.date: stops(d, trip) for d in trip.days}
    for target in request.targets:
        for local in target.dates:
            if local not in by_date or target.place_id not in trip.places:
                raise ValueError("unknown forecast day or place")
            needed[local][target.place_id, local] = (
                trip.places[target.place_id].timezone or by_date[local].primary_timezone
            )
    groups: dict[str, dict[str, set[date]]] = defaultdict(lambda: defaultdict(set))
    for entries in needed.values():
        for (pid, local), zone in entries.items():
            p: Place = trip.places[pid]
            today: date = now.astimezone(ZoneInfo(zone)).date()
            if p.lat is None or p.lng is None:
                issues.append(f"{pid} {local}: coordinates missing")
            elif not today <= local < today + timedelta(days=16):
                issues.append(f"{pid} {local}: outside forecast range; recheck closer to travel")
            else:
                groups[zone][pid].add(local)
    found: dict[tuple[str, date, str], StopForecast] = {}
    for zone, points in groups.items():
        ids: list[str] = list(points)
        for offset in range(0, len(ids), 20):
            batch: list[str] = ids[offset : offset + 20]
            if calls >= max_calls:
                issues.append("network disabled or forecast request limit reached")
                break
            calls += 1
            try:
                response: httpx.Response = httpx.get(
                    "https://api.open-meteo.com/v1/forecast",
                    params={
                        "latitude": ",".join(str(trip.places[k].lat) for k in batch),
                        "longitude": ",".join(str(trip.places[k].lng) for k in batch),
                        "daily": DAILY,
                        "hourly": HOURLY,
                        "forecast_days": 16,
                        "timezone": zone,
                    },
                    timeout=12,
                )
                response.raise_for_status()
                payload: Any = response.json()
                rows: list[Any] = payload if isinstance(payload, list) else [payload]
                if len(rows) != len(batch):
                    raise ValueError("provider point count mismatch")
                for pid, raw in zip(batch, rows, strict=True):
                    for local in points[pid]:
                        try:
                            found[pid, local, zone] = _point(
                                raw, trip.places[pid], local, zone, now
                            )
                        except (TypeError, ValueError, KeyError, IndexError, OverflowError):
                            issues.append(f"{pid} {local}: incomplete forecast")
            except (httpx.HTTPError, ValueError):
                issues.append("forecast unavailable for " + ", ".join(batch))
    for day in trip.days:
        if not needed[day.date]:
            issues.append(f"{day.date}: no stops supplied")
        previous: dict[tuple[str, date, str], StopForecast] = {
            (f.place_id, f.local_date, f.timezone): f for f in available(day, trip)
        }
        for (pid, local), zone in needed[day.date].items():
            key: tuple[str, date, str] = (pid, local, zone)
            if key in found:
                previous[key] = found[key]
            else:
                issues.append(f"{pid} {local}: no new forecast; check before departure")
        day.forecasts = list(previous.values())
    for target in request.targets:
        goal: Goal | None = target.goal
        if not goal:
            continue
        ranking: list[tuple[float, date]] = sorted(
            (f.penalties[goal], f.local_date)
            for f in found.values()
            if f.place_id == target.place_id
            and f.local_date in target.dates
            and goal in f.penalties
        )
        if ranking:
            advice.append(
                f"{target.place_id} {goal} (forecast proxy, best first): "
                + " > ".join(str(d) for _, d in ranking)
            )
        if len(ranking) != len(set(target.dates)):
            issues.append(f"{target.place_id} {goal}: incomplete hourly evidence")
    return calls, list(dict.fromkeys(issues)), advice


def show_weather(trip: Trip) -> dict[str, Any]:
    """Project only actual stops to the browser, without leaking candidate forecasts.

    Args:
        trip: Source snapshot, kept unchanged.

    Returns:
        Serialized trip with missing coverage marked explicitly.
    """
    payload: dict[str, Any] = trip.model_dump(mode="json")
    for day, row in zip(trip.days, payload["days"], strict=True):
        shown: list[StopForecast] = day_weather(day, trip)
        row["forecasts"] = [f.model_dump(mode="json") for f in shown]
        covered: set[tuple[str, date]] = {(f.place_id, f.local_date) for f in shown}
        row["weather_missing"] = [pid for pid, d in stops(day, trip) if (pid, d) not in covered]
    return payload
