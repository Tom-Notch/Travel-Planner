"""Named-source research regression tests; supplier fixtures are never live evidence."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from mcp import Client
from pydantic import ValidationError

from travel_planner.booking_search import (
    API_ROOT,
    BookingQuery,
    BookingSearchClient,
    BookingSearchResult,
    comparison_metadata,
    normalize_quotes,
)
from travel_planner.config import Settings
from travel_planner.mcp_server import build_server
from travel_planner.mcp_workflow import priced_option_count
from travel_planner.models import Reservation
from travel_planner.sources.flights import FlightSearchClient, SearchParams

OBSERVED = datetime(2026, 10, 24, 12, tzinfo=UTC)


def flight_query(**changes: Any) -> BookingQuery:
    """Build a synthetic future route independent of the active user itinerary."""
    return BookingQuery.model_validate(
        {
            "kind": "flight",
            "origin": "PIT",
            "destination": "LAX",
            "start_date": "2099-11-13",
            "limit": 3,
            **changes,
        }
    )


def flight_item() -> dict[str, Any]:
    """Return a synthetic nested Skyscanner response in the inspected actor shape."""
    return {
        "id": "fixture-flight",
        "price": {"raw": 203},
        "legs": [
            {
                "origin": {"displayCode": "PIT"},
                "destination": {"displayCode": "LAX"},
                "departure": "2099-11-13T12:00:00",
                "durationInMinutes": 300,
                "carriers": {"marketing": [{"name": "Fixture Air"}]},
                "segments": [
                    {
                        "origin": {"displayCode": "PIT"},
                        "destination": {"displayCode": "LAX"},
                        "departure": "2099-11-13T12:00:00",
                        "arrival": "2099-11-13T14:00:00",
                        "durationInMinutes": 300,
                        "operatingCarrier": {"name": "Fixture Air"},
                    }
                ],
            }
        ],
    }


def test_named_source_validation_and_explicit_rental_conditions() -> None:
    """Reject unsupported substitutions and actor-selected time/age defaults."""
    assert flight_query().platform == "skyscanner"
    with pytest.raises(ValidationError, match="no automatic platform substitution"):
        flight_query(platform="kayak")
    with pytest.raises(ValidationError, match="explicit pickup/return times"):
        BookingQuery(
            kind="car",
            location="LAX-a3072",
            start_date=date(2099, 11, 13),
            end_date=date(2099, 11, 15),
        )
    query = BookingQuery(
        kind="car",
        location="LAX-a3072",
        start_date=date(2099, 11, 13),
        end_date=date(2099, 11, 15),
        pickup_time=time(12),
        return_time=time(13, 30),
        driver_age=30,
    )
    assert "/2099-11-13-12h00/2099-11-15-13h30" in query.source_url()
    assert query.actor_input()["startUrls"] == [query.source_url()]
    assert query.actor_input()["driverAge"] == 30


def test_flight_mismatch_party_basis_and_unknowns_are_not_invented() -> None:
    """Never multiply unverified multi-person prices or hide a missing return leg."""
    single = normalize_quotes(flight_query(), [flight_item()], OBSERVED)[0]
    assert single.price_total == 203
    assert single.source == "skyscanner"
    assert single.url is None
    assert not single.option()["comparable"]
    assert single.option()["listed_price"] == "USD 203.00"
    party = normalize_quotes(flight_query(adults=4), [flight_item()], OBSERVED)[0]
    assert party.price_total is None
    assert party.listed_total == 203
    assert "whole_party_price_basis_unverified" in party.unknowns
    returning = normalize_quotes(flight_query(end_date="2099-11-15"), [flight_item()], OBSERVED)[0]
    assert not returning.conditions_match
    assert returning.price_total is None
    assert "route_or_dates_mismatch" in returning.unknowns


@pytest.mark.parametrize("bad_price", [True, 0, -1, float("nan"), float("inf"), "203", None])
def test_invalid_prices_remain_unknown(bad_price: Any) -> None:
    """Invalid supplier amounts never become zero-priced or valid paid offers."""
    item = flight_item()
    item["price"]["raw"] = bad_price
    row = normalize_quotes(flight_query(), [item], OBSERVED)[0]
    assert row.listed_total is None
    assert row.price_total is None


def test_hotel_rates_keep_totals_and_skip_ads_and_membership_prices() -> None:
    """Nightly base × nights is not an all-in total; locked rates are not public quotes."""
    query = BookingQuery(
        kind="hotel",
        location="Los-Angeles,CA-c16078",
        start_date=date(2099, 11, 13),
        end_date=date(2099, 11, 15),
    )
    rate = {
        "booking_id": "public",
        "provider_code": "EXAMPLE",
        "price": {"price": 163},
        "total_price": {"price": 377, "currency": "USD"},
        "localized_provider_name": "Example Seller",
        "booking_url": "/book/hotel?code=fixture",
    }
    item = {
        "hid": 1,
        "localized_hotel_name": "Fixture hotel",
        "from_url": query.source_url(),
        "providers": [
            rate,
            {**rate, "booking_id": "locked", "locked_deal": True},
            {**rate, "booking_id": "private", "private_deal": True},
            {**rate, "booking_id": "nightly-only", "total_price": None},
        ],
    }
    rows = normalize_quotes(query, [item, {"result_type": "display"}], OBSERVED)
    assert len(rows) == 2
    assert rows[0].price_total == 377  # NOT 163 * 2
    assert rows[0].url == "https://www.kayak.com/book/hotel?code=fixture"
    assert rows[0].refundable is None
    assert rows[1].price_total is None
    assert "total_missing_not_derived_from_nightly_rate" in rows[1].unknowns
    result = BookingSearchResult(query=query, actor="fixture", status="ready", quotes=rows)
    metadata = comparison_metadata(result)
    reservation = Reservation(id="r", type="lodging", title="Research", metadata=metadata)
    assert (
        priced_option_count(reservation) == 0
    )  # Incomplete research cannot certify enough options.
    assert metadata["option_columns"][3]["kind"] == "number"  # numeric price sorting
    assert metadata["option_columns"][4]["key"] == "currency"  # not the trip's default currency


def test_car_url_mode_preserves_time_but_dated_only_results_do_not_match() -> None:
    """Reproduce the live actor's ignored pickupTime bug and its startUrls workaround."""
    query = BookingQuery(
        kind="car",
        location="LAX-a3072",
        start_date=date(2099, 11, 13),
        end_date=date(2099, 11, 15),
        pickup_time=time(12),
        return_time=time(12),
        driver_age=30,
    )
    item = {
        "recordType": "carRentalOffer",
        "bookingId": "fixture",
        "totalPrice": 26,
        "currency": "USD",
        "sourceUrl": "https://www.kayak.com/cars/LAX-a3072/2099-11-13-12h/2099-11-15-12h",
    }
    timed = normalize_quotes(query, [item], OBSERVED)[0]
    assert timed.conditions_match
    assert timed.price_total == 26
    dated = normalize_quotes(
        query,
        [{**item, "sourceUrl": "https://www.kayak.com/cars/LAX-a3072/2099-11-13/2099-11-15"}],
        OBSERVED,
    )[0]
    assert not dated.conditions_match
    assert dated.price_total is None
    assert dated.listed_total == 26
    assert not timed.option()["comparable"]


def test_airbnb_keeps_calculated_estimates_out_of_confirmed_totals() -> None:
    """Do not certify an actor-derived nightly multiplication as a source total."""
    query = BookingQuery(
        kind="home",
        location="Los Angeles",
        start_date=date(2099, 11, 13),
        end_date=date(2099, 11, 15),
    )
    item = {
        "id": "fixture",
        "isAvailable": True,
        "seoTitle": "Fixture home",
        "url": "https://www.airbnb.com/rooms/fixture?adults=1&currency=USD",
        "checkIn": "2099-11-13",
        "checkOut": "2099-11-15",
        "roomType": "Entire home/apt",
        "price": {
            "breakDown": {
                "total": {"price": "$112", "description": "Total (calculated price, may vary)"}
            }
        },
    }
    row = normalize_quotes(query, [item], OBSERVED)[0]
    assert row.listed_total == 112
    assert row.price_total is None
    assert "actor_calculated_estimate_not_final_total" in row.unknowns
    item["price"]["breakDown"]["total"] = {"price": "$2,441.45", "description": "Total"}
    actual = normalize_quotes(query, [item], OBSERVED)[0]
    assert actual.listed_total == 2441.45
    assert actual.price_total == 2441.45
    assert not actual.option()["comparable"]  # Missing final fees/terms remain explicit.
    assert query.platform == "airbnb"
    assert query.actor_input()["adults"] == 1


def test_tripcom_rate_evidence_is_not_domestic_ctrip_and_nightly_is_not_total() -> None:
    """Preserve explicit source, room, occupancy, tax and cancellation evidence."""
    query = BookingQuery(
        kind="hotel",
        platform="tripcom",
        location="Shanghai",
        currency="CNY",
        start_date=date(2099, 11, 13),
        end_date=date(2099, 11, 15),
    )
    item = {
        "hotelId": "1",
        "rateId": "rate",
        "hotelName": "Fixture Hotel",
        "roomType": "Double King Room",
        "city": "Shanghai",
        "adults": 1,
        "rooms": 1,
        "guests": 2,
        "checkIn": "2099-11-13",
        "checkOut": "2099-11-15",
        "currency": "CNY",
        "price": 348,
        "totalWithTax": "CNY 738.00",
        "beds": ["1 double bed"],
        "freeCancellation": True,
        "cancellationDeadline": "Before 12:00, Nov 12, 2099",
        "hotelUrl": "https://www.trip.com/hotels/detail/?hotelId=1",
    }
    row = normalize_quotes(query, [item], OBSERVED)[0]
    assert row.source == "tripcom"
    assert row.price_total == 738  # Not nightly base * nights (696).
    assert row.conditions_match  # Capacity guests=2 is not requested occupancy adults=1.
    assert row.details["cancellationDeadline"] == item["cancellationDeadline"]
    assert row.details["beds"] == ["1 double bed"]
    assert row.option()["beds"] == "1 double bed"
    assert "cancellation" in row.option()
    assert not row.option()["comparable"]
    missing = normalize_quotes(query, [{**item, "totalWithTax": None}], OBSERVED)[0]
    assert missing.price_total is None
    with pytest.raises(ValidationError, match="no automatic platform substitution"):
        query.model_validate({**query.model_dump(), "platform": "ctrip"})
    assert query.actor_input()["language"] == "en-XX"


def shenzhou_query(**changes: Any) -> BookingQuery:
    """Build an explicit synthetic China-local airport rental request."""
    return BookingQuery.model_validate(
        {
            "kind": "car",
            "platform": "shenzhou",
            "location": "首都机场T3",
            "start_date": "2099-11-13",
            "end_date": "2099-11-15",
            "pickup_time": "12:00",
            "return_time": "13:30",
            "driver_age": 30,
            "currency": "CNY",
            "limit": 3,
            "shenzhou_location": {
                "pickup_city_id": "1",
                "return_city_id": "1",
                "latitude_gcj02": 40.052113,
                "longitude_gcj02": 116.620758,
            },
            **changes,
        }
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"shenzhou_location": None},
        {"currency": "USD"},
        {"pickup_time": "12:00+08:00"},
        {"dropoff_location": "Different city"},
    ],
)
def test_shenzhou_requires_source_resolved_location_and_local_clocks(
    changes: dict[str, Any],
) -> None:
    """Reject guessed city/coordinate context, offsets and unused return-place strings."""
    with pytest.raises(ValidationError):
        shenzhou_query(**changes)
    with pytest.raises(ValidationError, match="different source"):
        shenzhou_query(platform="kayak", location="LAX-a3072")


def test_new_adapter_preserves_existing_cache_identity() -> None:
    """Adding optional source context must not recharge old cached searches."""
    query = flight_query()
    previous_json = query.model_dump_json(exclude={"shenzhou_location"})
    assert query.cache_key() == hashlib.sha256(previous_json.encode()).hexdigest()
    airport = shenzhou_query()
    other_city = shenzhou_query(
        shenzhou_location={
            **airport.shenzhou_location.model_dump(),  # type: ignore[union-attr]
            "return_city_id": "2",
        }
    )
    assert airport.cache_key() != other_city.cache_key()


@pytest.mark.parametrize("token", ["", "fixture-secret"])
def test_shenzhou_public_daily_rates_not_totals_and_no_apify_auth(
    tmp_path: Path, token: str
) -> None:
    """Use official local-time DTO without credentials, fees or total-price invention."""
    query = shenzhou_query(limit=2)
    client = BookingSearchClient(Settings(_env_file=None, APIFY_TOKEN=token), tmp_path)
    model = {
        "modelId": "model1",
        "modelName": "Fixture sedan",
        "bookFlag": True,
        "dailyPrice": "163",
    }
    group = {"deptName": "Fixture airport", "deptAddress": "Fixture address", "cityId": "1"}
    with respx.mock as mock:
        source = mock.post("https://m.zuche.com/api/gw.do").respond(
            200,
            json={
                "status": "SUCCESS",
                "content": {
                    "deptHangModels": [
                        {**group, "models": [model, model]},
                        {**group, "deptName": "Another branch", "models": [model]},
                    ]
                },
            },
        )
        result = client.search(query)
        assert result.status == "ready"
        assert len(result.quotes) == 2  # Same model at distinct branches is distinct.
        assert len({row.id for row in result.quotes}) == 2
        assert all(row.price_total is None and row.listed_total is None for row in result.quotes)
        assert all(row.details["daily_price"] == 163 for row in result.quotes)
        assert all(not row.option()["comparable"] for row in result.quotes)
        assert result.quotes[0].source_url == "https://m.zuche.com/#/rent"
        assert result.metadata["options"][0]["daily_price"] == 163
        assert any(col["key"] == "daily_price" for col in result.metadata["option_columns"])
        request = source.calls[0].request
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        assert request.url.params["uri"] == "/resource/carrctapi/order/chooseCar/v3"
        payload = json.loads(httpx.QueryParams(request.content.decode())["data"])
        assert payload["pickupTime"] == "2099-11-13 12:00"
        assert payload["returnTime"] == "2099-11-15 13:30"
        assert payload["pickupCityId"] == payload["returnCityId"] == "1"
        assert payload["userChooseLat"] == "40.052113"
        assert payload["userChooseLon"] == "116.620758"
        cached = client.search(query)
        assert cached.observed_at == result.observed_at
        assert source.call_count == 1
        assert result.run_id is None
    assert token == "" or token not in next(tmp_path.glob("*.json")).read_text()


def test_shenzhou_failure_is_not_no_inventory(tmp_path: Path) -> None:
    """Report failed public extraction as unavailable evidence, not sold-out inventory."""
    client = BookingSearchClient(Settings(_env_file=None, APIFY_TOKEN=""), tmp_path)
    with respx.mock as mock:
        mock.post("https://m.zuche.com/api/gw.do").respond(200, json={"status": "BASE001"})
        result = client.search(shenzhou_query())
    assert result.status == "unavailable"
    assert result.reason == "shenzhou_listing_unavailable_or_invalid"
    assert result.quotes == []


def free_account(mock: respx.MockRouter) -> None:
    """Mock a non-paying free account with enough existing allowance."""
    mock.get(f"{API_ROOT}/users/me").respond(
        200,
        json={
            "data": {
                "isPaying": False,
                "plan": {"id": "FREE", "monthlyUsageCreditsUsd": 5, "maxMonthlyUsageUsd": 5},
            }
        },
    )
    mock.get(f"{API_ROOT}/users/me/usage/monthly").respond(
        200, json={"data": {"monthlyServiceUsage": {}}}
    )


def test_search_resumes_one_run_and_caches_observed_time(tmp_path: Path) -> None:
    """Pending retries and completed retries do not start a second metered run."""
    query = flight_query()
    finished = datetime.now(UTC).isoformat()
    client = BookingSearchClient(Settings(_env_file=None, APIFY_TOKEN="fixture-secret"), tmp_path)  # noqa: S106 - explicit fake credential
    with respx.mock as mock:
        free_account(mock)
        start = mock.post(f"{API_ROOT}/acts/memo23~skyscanner-scraper/runs").respond(
            201, json={"data": {"id": "run"}}
        )
        status = mock.get(f"{API_ROOT}/actor-runs/run")
        status.respond(200, json={"data": {"status": "RUNNING", "buildId": "pin"}})
        first = client.search(query)
        assert first.status == "pending"
        status.respond(
            200,
            json={
                "data": {
                    "status": "SUCCEEDED",
                    "finishedAt": finished,
                    "defaultDatasetId": "dataset",
                    "buildId": "pin",
                    "usageTotalUsd": 0.012,
                }
            },
        )
        mock.get(f"{API_ROOT}/datasets/dataset/items").respond(200, json=[flight_item()])
        second = client.search(query)
        assert second.status == "ready"
        assert second.build_id == "pin"
        assert second.observed_at == datetime.fromisoformat(finished)
        assert client.search(query) == second
        assert start.call_count == 1
        assert all("fixture-secret" not in p.read_text() for p in tmp_path.glob("*.json"))


def test_start_lost_ack_requires_explicit_refresh_not_another_charge(tmp_path: Path) -> None:
    """A start timeout is an unknown external outcome, not authorization to start twice."""
    client = BookingSearchClient(Settings(_env_file=None, APIFY_TOKEN="fixture"), tmp_path)  # noqa: S106 - explicit fake credential
    with respx.mock as mock:
        free_account(mock)
        start = mock.post(f"{API_ROOT}/acts/memo23~skyscanner-scraper/runs")
        start.mock(side_effect=httpx.ReadTimeout("fixture"))
        result = client.search(flight_query())
        assert result.reason == "actor_start_outcome_unknown"
        assert client.search(flight_query()).reason == result.reason
        assert start.call_count == 1


def test_no_paid_account_calls_or_silent_source_fallback(tmp_path: Path) -> None:
    """Starting on a paid plan is not authorized by the free-credit integration."""
    client = BookingSearchClient(Settings(_env_file=None, APIFY_TOKEN="fixture"), tmp_path)  # noqa: S106 - explicit fake credential
    with respx.mock as mock:
        mock.get(f"{API_ROOT}/users/me").respond(
            200, json={"data": {"isPaying": True, "plan": {"id": "BRONZE"}}}
        )
        result = client.search(flight_query())
        assert result.reason == "free_allowance_not_verified"
        assert len(mock.calls) == 1


def test_exhausted_allowance_does_not_start_actor(tmp_path: Path) -> None:
    """No metered run starts when the existing free allowance cannot cover it."""
    settings = Settings(_env_file=None, APIFY_TOKEN="fixture")  # noqa: S106
    with respx.mock as mock:
        free_account(mock)
        mock.get(f"{API_ROOT}/users/me/usage/monthly").respond(
            200,
            json={
                "data": {"monthlyServiceUsage": {"actors": {"amountAfterVolumeDiscountUsd": 4.99}}}
            },
        )
        result = BookingSearchClient(settings, tmp_path).search(flight_query())
        assert result.reason == "free_allowance_exhausted"
        assert len(mock.calls) == 2


def test_legacy_flight_default_is_skyscanner_and_cache_is_source_scoped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old public client must not keep using Google behind a requested source."""
    monkeypatch.setattr("travel_planner.sources.flights.FLIGHTS_CACHE_DIR", tmp_path)
    settings = Settings(_env_file=None, APIFY_TOKEN="", SERPAPI_API_KEY="fixture", RAPIDAPI_KEY="")
    client = FlightSearchClient(settings)
    with respx.mock(assert_all_called=False) as mock:
        with pytest.raises(RuntimeError, match="APIFY_TOKEN_missing"):
            client.search(SearchParams("PIT", "LAX", "2099-11-13"))
        assert len(mock.calls) == 0
    default = SearchParams("PIT", "LAX", "2099-11-13")
    explicit = SearchParams("PIT", "LAX", "2099-11-13", platform="google_flights")
    assert client._cache_key(default) != client._cache_key(explicit)


@pytest.mark.asyncio
async def test_mcp_tool_network_policy_and_existing_comparison_roundtrip(tmp_path: Path) -> None:
    """Real SDK calls reuse metadata tables without altering the active trip."""
    server = build_server(tmp_path)
    async with Client(server) as client:
        result = await client.call_tool(
            "booking_search", {"query": flight_query().model_dump(mode="json")}
        )
        assert result.is_error
        assert "network_disabled" in str(result.content)
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert tools["booking_search"].annotations.read_only_hint
        assert tools["booking_search"].annotations.open_world_hint
    assert not (tmp_path / "plans" / "current.yaml").exists()

    query = flight_query()
    research = BookingSearchResult(
        query=query,
        actor="fixture",
        status="ready",
        observed_at=datetime.now(UTC),
        quotes=normalize_quotes(query, [flight_item()], OBSERVED),
    )
    research.metadata = comparison_metadata(research)
    key = query.cache_key()
    cache = tmp_path / "plans" / "cache" / "booking-search"
    cache.mkdir(parents=True)
    (cache / f"{key}.json").write_text(research.model_dump_json())
    (tmp_path / ".env").write_text("APIFY_TOKEN=fixture\n")
    async with Client(build_server(tmp_path, allow_network=True)) as client:
        fetched = await client.call_tool("booking_search", {"query": query.model_dump(mode="json")})
        assert not fetched.is_error
        assert fetched.structured_content is not None
        table_metadata = fetched.structured_content["metadata"]
        assert table_metadata["options"][0]["source"] == "skyscanner"
        created = await client.call_tool(
            "plan_create",
            {
                "metadata": {
                    "id": "fixture",
                    "title": "Fixture",
                    "primary_destination": "Los Angeles",
                    "start_date": "2099-11-13",
                    "end_date": "2099-11-13",
                    "timezone_default": "America/Los_Angeles",
                }
            },
        )
        assert created.structured_content is not None
        draft = created.structured_content["draft"]
        draft["reservations"] = [
            {
                "id": "flight",
                "type": "flight",
                "title": "Flight candidates",
                "metadata": table_metadata,
            }
        ]
        replaced = await client.call_tool(
            "plan_replace_draft",
            {
                "plan_id": "fixture",
                "expected_revision": created.structured_content["revision"],
                "draft": draft,
            },
        )
        assert not replaced.is_error, replaced.content
        assert replaced.structured_content is not None
        assert replaced.structured_content["draft"]["reservations"][0]["metadata"] == table_metadata
    assert not (tmp_path / "plans" / "current.yaml").exists()
