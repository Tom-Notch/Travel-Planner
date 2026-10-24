"""Anonymous Shenzhou model discovery via the official mobile site's read-only query."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field


class ShenzhouLocation(BaseModel):
    """Official city IDs and a pickup search point in Amap GCJ-02 coordinates."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    pickup_city_id: str = Field(pattern=r"^[0-9]+$")
    return_city_id: str = Field(pattern=r"^[0-9]+$")
    latitude_gcj02: float = Field(ge=-90, le=90)
    longitude_gcj02: float = Field(ge=-180, le=180)


def fetch_models(
    location: ShenzhouLocation, pickup: datetime, dropoff: datetime
) -> list[dict[str, Any]]:
    """Query nearby vehicle listings; prices returned here are per-day, not all-in.

    Args:
        location: Source-resolved city IDs and pickup point, not a WGS-84 guess.
        pickup: China-local pickup date and clock value.
        dropoff: China-local return date and clock value.

    Returns:
        Actual source department/model groups. This endpoint does not book a car.

    Raises:
        ValueError: The source did not return the documented successful listing shape.
        httpx.HTTPError: The public source request failed.
    """
    payload: dict[str, Any] = {
        "pickupCityId": location.pickup_city_id,
        "returnCityId": location.return_city_id,
        "pickupTime": pickup.strftime("%Y-%m-%d %H:%M"),
        "returnTime": dropoff.strftime("%Y-%m-%d %H:%M"),
        "entrance": 1,
        "userChooseLat": str(location.latitude_gcj02),
        "userChooseLon": str(location.longitude_gcj02),
        "holidaysWaitingFlag": 0,
    }
    # Never reuse the Apify-authenticated HTTP client for this public host.
    response = httpx.post(
        "https://m.zuche.com/api/gw.do",
        params={"uri": "/resource/carrctapi/order/chooseCar/v3"},
        data={"data": json.dumps(payload)},
        headers={"Referer": "https://m.zuche.com/", "User-Agent": "Mozilla/5.0"},
        timeout=25,
    )
    response.raise_for_status()
    data = response.json()
    if data.get("status") != "SUCCESS":
        raise ValueError("shenzhou_listing_unavailable")
    groups = data.get("content", {}).get("deptHangModels")
    if not isinstance(groups, list) or any(not isinstance(group, dict) for group in groups):
        raise ValueError("shenzhou_listing_shape_invalid")
    return groups
