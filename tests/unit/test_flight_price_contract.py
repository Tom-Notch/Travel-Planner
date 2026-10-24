"""Legacy Google alternative: preserve party totals and incomplete-trip boundaries."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import pytest
import respx

from travel_planner.config import Settings
from travel_planner.sources.flights import FlightSearchClient, SearchParams


def google_response(**echo_changes: Any) -> dict[str, Any]:
    """Build a synthetic two-adult one-way result in the actual inspected shape.

    Args:
        **echo_changes: Deliberately changed source-echo fields for mismatch tests.

    Returns:
        Supplier response fixture; not an actual fare.
    """
    return {
        "search_parameters": {
            "engine": "google_flights",
            "departure_id": "PIT",
            "arrival_id": "LAX",
            "outbound_date": "2099-11-13",
            "type": "2",
            "adults": 2,
            "currency": "USD",
            "travel_class": 1,
            **echo_changes,
        },
        "best_flights": [
            {
                "price": 519,
                "type": "One way",
                "total_duration": 300,
                "flights": [
                    {
                        "departure_airport": {"id": "PIT", "time": "2099-11-13 12:00"},
                        "arrival_airport": {"id": "LAX", "time": "2099-11-13 14:00"},
                        "duration": 300,
                        "flight_number": "FX 1",
                        "airline": "Fixture Air",
                    }
                ],
            }
        ],
    }


def google_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FlightSearchClient:
    """Bind a fake credential and a private test cache, never a real user's data.

    Args:
        tmp_path: Pytest-owned scratch directory.
        monkeypatch: Scoped module-cache override.

    Returns:
        Real search client with network responses supplied by the test.
    """
    monkeypatch.setattr("travel_planner.sources.flights.FLIGHTS_CACHE_DIR", tmp_path)
    return FlightSearchClient(Settings(_env_file=None, SERPAPI_API_KEY="fixture"))


def test_google_two_adult_total_is_not_multiplied_or_reloaded_from_old_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise the public search path and prevent replay of previously doubled prices."""
    client = google_client(tmp_path, monkeypatch)
    params = SearchParams("PIT", "LAX", "2099-11-13", passengers=2, platform="google_flights")
    old_identity = {
        "origin": "PIT",
        "destination": "LAX",
        "date": "2099-11-13",
        "passengers": 2,
        "cabin": "economy",
        "return_date": None,
        "platform": "google_flights",
        "exclude_carriers": [],
    }
    old_key = hashlib.sha256(json.dumps(old_identity, sort_keys=True).encode()).hexdigest()[:12]
    old_path = tmp_path / f"PIT_LAX_2099-11-13_{old_key}.json"
    old_path.write_text(json.dumps({"cached_at": time.time(), "offers": []}))
    assert client._cache_path(params) != old_path
    with respx.mock as mock:
        source = mock.get("https://serpapi.com/search").respond(200, json=google_response())
        offers = client.search(params)
        assert len(offers) == 1
        assert offers[0].price_usd == 519
        assert offers[0].price_per_person == 259.5
        assert offers[0].passengers == 2
        assert source.calls[0].request.url.params["adults"] == "2"
        assert client.search(params) == offers
        assert source.call_count == 1
    assert old_path.exists()  # Historic records are not rewritten or deleted.


@pytest.mark.parametrize("changed", [{"adults": 1}, {"currency": "CNY"}, {"arrival_id": "SFO"}])
def test_google_missing_matching_context_cannot_become_a_party_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: dict[str, Any]
) -> None:
    """A source that did not echo the requested party/route/currency is not a total."""
    client = google_client(tmp_path, monkeypatch)
    with respx.mock as mock:
        mock.get("https://serpapi.com/search").respond(200, json=google_response(**changed))
        with pytest.raises(RuntimeError, match="search_conditions_not_echoed"):
            client.search(
                SearchParams("PIT", "LAX", "2099-11-13", passengers=2, platform="google_flights")
            )
    assert not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize("price", [None, False, 0, -1, "NaN", float("inf"), "USD 519"])
def test_google_invalid_price_is_not_a_numeric_offer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, price: object
) -> None:
    """Missing, invalid and nonfinite prices never reach sorting, budgets or display."""
    client = google_client(tmp_path, monkeypatch)
    row = google_response()["best_flights"][0]
    row["price"] = price
    assert client._parse_serpapi_item(row, SearchParams("PIT", "LAX", "2099-11-13")) is None


def test_google_outbound_only_roundtrip_cannot_be_a_complete_itinerary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report the legacy contract's missing return selection without consuming a search."""
    client = google_client(tmp_path, monkeypatch)
    with respx.mock as mock:
        with pytest.raises(RuntimeError, match="round_trip_requires_return_selection"):
            client.search(
                SearchParams(
                    "PIT", "LAX", "2099-11-13", return_date="2099-11-15", platform="google_flights"
                )
            )
        assert len(mock.calls) == 0
