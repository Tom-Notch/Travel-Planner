"""Named-source booking research via maintained Apify actors, never booking/payment.

Search results are candidates, not checkout-verified offers. Incomplete totals,
locked rates and mismatched search conditions remain explicit in the UI metadata.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from travel_planner.config import Settings
from travel_planner.sources.shenzhou import ShenzhouLocation, fetch_models

ACTORS: dict[str, str] = {
    "skyscanner:flight": "memo23~skyscanner-scraper",
    "kayak:hotel": "stealth_mode~kayak-hotels-search-scraper",
    "kayak:car": "khadinakbar~kayak-car-rental-scraper",
    "airbnb:home": "tri_angle~airbnb-scraper",
    "tripcom:hotel": "zen-studio~ctrip-hotel-prices-scraper",
    "shenzhou:car": "direct:shenzhou-mobile",
}
API_ROOT = "https://api.apify.com/v2"
_UNKNOWN_LABELS: dict[str, str] = {
    "fees_and_baggage_unverified": "Fees and baggage unverified",
    "seller_and_offer_link_missing": "Seller and offer link missing",
    "requested_currency_not_echoed": "Requested currency not independently echoed",
    "route_or_dates_mismatch": "Route or dates do not match",
    "whole_party_price_basis_unverified": "Whole-party price basis unverified",
    "room_and_bed_configuration_unverified": "Room and bed configuration unverified",
    "checkout_fees_unverified": "Checkout fees unverified",
    "cancellation_deadline_unverified": "Cancellation deadline unverified",
    "search_conditions_not_echoed": "Search conditions not echoed",
    "offer_link_missing": "Offer link missing",
    "currency_mismatch_or_missing": "Currency missing or different from request",
    "total_missing_not_derived_from_nightly_rate": "Stay total missing; nightly rate only",
    "insurance_and_mandatory_fees_unverified": "Insurance and mandatory fees unverified",
    "deposit_amount_unverified": "Deposit amount unverified",
    "driver_eligibility_unverified": "Driver eligibility unverified",
    "pickup_return_location_or_time_not_verified": "Pickup/return locations or times unverified",
    "actor_calculated_estimate_not_final_total": "Calculated estimate; source total unverified",
    "property_privacy_and_beds_unverified": "Private/shared space and bed configuration unverified",
    "final_checkout_and_inventory_unverified": "Final checkout price and inventory unverified",
    "tripcom_not_domestic_ctrip_inventory": "Trip.com rate; domestic Ctrip inventory not verified",
    "daily_rate_not_all_in_rental_total": "Daily rate only; rental total unverified",
    "driver_age_pricing_not_applied": "Anonymous rate; driver-age pricing not applied",
}


class BookingQuery(BaseModel):
    """Exact public search conditions with source-specific location identifiers."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    kind: Literal["flight", "hotel", "car", "home"]
    platform: Literal["skyscanner", "kayak", "airbnb", "tripcom", "ctrip", "shenzhou"] | None = None
    start_date: date
    end_date: date | None = None
    origin: str = Field(default="", pattern=r"^([A-Z]{3})?$")
    destination: str = Field(default="", pattern=r"^([A-Z]{3})?$")
    location: str = Field(default="", max_length=160)
    dropoff_location: str = Field(default="", pattern=r"^[A-Za-z0-9,._ -]*$")
    adults: int = Field(default=1, ge=1, le=8)
    cabin: Literal["economy", "premium_economy", "business", "first"] = "economy"
    pickup_time: time | None = None
    return_time: time | None = None
    driver_age: int | None = Field(default=None, ge=18, le=99)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    limit: int = Field(default=20, ge=1, le=100)
    shenzhou_location: ShenzhouLocation | None = None

    @model_validator(mode="after")
    def check_conditions(self) -> Self:
        """Require explicit dates, passengers, airport/city IDs and rental conditions."""
        if self.platform is None:
            if self.kind == "flight":
                self.platform = "skyscanner"
            elif self.kind == "home":
                self.platform = "airbnb"
            else:
                self.platform = "kayak"
        if f"{self.platform}:{self.kind}" not in ACTORS:
            raise ValueError("unsupported named source; no automatic platform substitution")
        if self.end_date is not None and self.end_date < self.start_date:
            raise ValueError("end_date precedes start_date")
        if self.kind == "flight":
            if not self.origin or not self.destination:
                raise ValueError("flights require origin and destination IATA codes")
        elif self.platform == "kayak" and not re.fullmatch(
            r"[A-Za-z0-9,._ -]+-[ac]\d+", self.location
        ):
            raise ValueError("location must be an explicit KAYAK city/airport slug, e.g. LAX-a3072")
        elif not self.location.strip():
            raise ValueError("accommodation search requires an explicit location")
        if self.kind != "flight" and (self.end_date is None or self.end_date <= self.start_date):
            raise ValueError("hotels and cars require a later end_date")
        if self.kind == "car":
            if self.pickup_time is None or self.return_time is None or self.driver_age is None:
                raise ValueError("car search requires explicit pickup/return times and driver_age")
            if self.pickup_time.tzinfo is not None or self.return_time.tzinfo is not None:
                raise ValueError("rental times must be source-local clock values without an offset")
            if (
                self.platform == "kayak"
                and self.dropoff_location
                and not re.fullmatch(r".+-[ac]\d+", self.dropoff_location)
            ):
                raise ValueError("dropoff_location must be a KAYAK city/airport slug")
        if self.platform == "shenzhou":
            if self.shenzhou_location is None or self.currency != "CNY":
                raise ValueError("Shenzhou requires explicit city IDs, GCJ-02 point and CNY")
            if self.dropoff_location:
                raise ValueError("Shenzhou return context uses explicit return_city_id")
        elif self.shenzhou_location is not None:
            raise ValueError("Shenzhou context cannot be applied to a different source")
        return self

    def cache_key(self) -> str:
        """Keep pre-existing source-query cache identities stable when adding adapters."""
        excluded = {"shenzhou_location"} if self.shenzhou_location is None else set()
        return hashlib.sha256(self.model_dump_json(exclude=excluded).encode()).hexdigest()

    def source_url(self) -> str:
        """Build a source-only URL with explicit dates, occupancy and rental times."""
        if self.platform == "shenzhou":
            return "https://m.zuche.com/#/rent"
        if self.platform == "airbnb":
            params = urlencode(
                {
                    "checkin": self.start_date,
                    "checkout": self.end_date,
                    "adults": self.adults,
                    "currency": self.currency,
                }
            )
            return f"https://www.airbnb.com/s/{quote(self.location, safe='')}/homes?{params}"
        if self.platform == "tripcom":
            # The actor resolves city IDs. Do not fabricate a source search URL
            # with an unverified city ID; individual returned hotel links are kept.
            return "https://www.trip.com/hotels/"
        if self.kind == "flight":
            route = f"{self.origin.lower()}/{self.destination.lower()}/{self.start_date:%y%m%d}/"
            if self.end_date:
                route += f"{self.end_date:%y%m%d}/"
            return f"https://www.skyscanner.com/transport/flights/{route}"
        location = quote(self.location, safe=",-._")
        if self.kind == "hotel":
            return (
                f"https://www.kayak.com/hotels/{location}/{self.start_date}/"
                f"{self.end_date}/{self.adults}adults"
            )
        assert self.pickup_time is not None
        assert self.return_time is not None
        if self.dropoff_location:
            location += "/" + quote(self.dropoff_location, safe=",-._")
        return (
            f"https://www.kayak.com/cars/{location}/{self.start_date}-{self.pickup_time:%Hh%M}/"
            f"{self.end_date}-{self.return_time:%Hh%M}?currency={self.currency}"
        )

    def actor_input(self) -> dict[str, Any]:
        """Use the inspected actor schemas; never rely on their date/age defaults."""
        if self.platform == "airbnb":
            return {
                "locationQueries": [self.location],
                "checkIn": str(self.start_date),
                "checkOut": str(self.end_date),
                "adults": self.adults,
                "currency": self.currency,
                "maxResults": self.limit,
            }
        if self.platform == "tripcom":
            return {
                "city": self.location,
                "maxHotels": self.limit,
                "checkIn": str(self.start_date),
                "checkOut": str(self.end_date),
                "adults": self.adults,
                "rooms": 1,
                "currency": self.currency,
                "language": "en-XX",
            }
        if self.kind == "flight":
            return {
                "startUrls": [{"url": self.source_url()}],
                "adults": self.adults,
                "currency": self.currency,
                "locale": "en-US",
                "cabinClass": self.cabin,
                "resultSort": "cheapest",
                "resultLimit": self.limit,
                "maxItems": self.limit,
                "flattenOutput": False,
                "maxConcurrency": 1,
                "maxRequestRetries": 1,
            }
        if self.kind == "hotel":
            return {
                "urls": [self.source_url()],
                "max_items_per_url": self.limit,
                "ignore_url_failures": False,
            }
        assert self.pickup_time is not None
        assert self.return_time is not None
        return {
            "startUrls": [self.source_url()],
            "pickupDate": str(self.start_date),
            "returnDate": str(self.end_date),
            "pickupTime": self.pickup_time.strftime("%H:%M"),
            "returnTime": self.return_time.strftime("%H:%M"),
            "driverAge": self.driver_age,
            "currency": self.currency,
            "maxResults": self.limit,
        }


class BookingQuote(BaseModel):
    """A supplier-listed candidate with preserved unknowns, not a booking guarantee."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str
    kind: Literal["flight", "lodging", "car"]
    name: str
    source: str
    seller: str | None = None
    observed_at: datetime
    currency: str | None = None
    listed_total: float | None = Field(default=None, gt=0)
    price_total: float | None = Field(default=None, gt=0)
    url: str | None = None
    source_url: str
    refundable: bool | None = None
    conditions_match: bool = False
    unknowns: list[str] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)

    def option(self) -> dict[str, Any]:
        """Return an existing metadata.options row, without inventing fees or totals."""
        row = self.model_dump(mode="json")
        row["listed_price"] = (
            f"{self.currency or '?'} {self.listed_total:.2f}" if self.listed_total else None
        )
        row["verification"] = (
            "; ".join(_UNKNOWN_LABELS.get(key, key.replace("_", " ")) for key in self.unknowns)
            or "Supplier-listed; checkout unverified"
        )
        # New structured research is not certified by merely carrying a price.
        row["comparable"] = self.conditions_match and not self.unknowns
        if self.source == "tripcom":
            row["beds"] = ", ".join(str(x) for x in self.details.get("beds") or []) or None
            row["cancellation"] = self.details.get("cancellation")
            row["payment"] = self.details.get("payment")
        elif self.source == "airbnb":
            row["room_type"] = self.details.get("room_type")
            row["capacity"] = self.details.get("capacity")
        elif self.source == "shenzhou":
            row["daily_price"] = self.details.get("daily_price")
            row["department"] = self.details.get("department")
        return row


class BookingSearchResult(BaseModel):
    """Resumable research receipt; a failed/empty actor is not absence of inventory."""

    query: BookingQuery
    status: Literal["pending", "ready", "unavailable"]
    reason: str | None = None
    run_id: str | None = None
    actor: str
    build_id: str | None = None
    observed_at: datetime | None = None
    usage_usd: float | None = None
    quotes: list[BookingQuote] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


def _amount(value: object) -> float | None:
    """Preserve missing, boolean, nonfinite and nonpositive amounts as unknown."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


def _link(value: object, host: str) -> str | None:
    """Resolve source-relative offer links, rejecting script and non-HTTPS URLs."""
    if not isinstance(value, str) or not value:
        return None
    result = urljoin(host, value)
    return result if urlparse(result).scheme == "https" else None


def normalize_quotes(
    query: BookingQuery, items: list[dict[str, Any]], observed_at: datetime
) -> list[BookingQuote]:
    """Normalize the tested actor shapes while excluding ads and locked hotel rates.

    Args:
        query: Exact submitted conditions, not proof they were honored.
        items: Raw actor output, never treated as checkout verification.
        observed_at: The run completion time, retained across cached retrievals.

    Returns:
        Source-attributed candidate rows with missing terms preserved.
    """
    if query.platform in {"airbnb", "tripcom"}:
        return _normalize_accommodations(query, items, observed_at)
    quotes: dict[str, BookingQuote] = {}
    for item in items:
        if query.kind == "flight":
            legs = item.get("legs") or []
            if not legs or not isinstance(legs, list):
                continue
            expected = [(query.origin, query.destination, str(query.start_date))]
            if query.end_date:
                expected.append((query.destination, query.origin, str(query.end_date)))
            actual = [
                (
                    leg.get("origin", {}).get("displayCode"),
                    leg.get("destination", {}).get("displayCode"),
                    str(leg.get("departure", ""))[:10],
                )
                for leg in legs
            ]
            matched = actual == expected
            price = _amount((item.get("price") or {}).get("raw"))
            carriers = sorted(
                {
                    str(c.get("name"))
                    for leg in legs
                    for c in (leg.get("carriers") or {}).get("marketing", [])
                    if c.get("name")
                }
            )
            unknowns = [
                "fees_and_baggage_unverified",
                "seller_and_offer_link_missing",
                "requested_currency_not_echoed",
            ]
            if not matched:
                unknowns.append("route_or_dates_mismatch")
            if query.adults != 1:
                unknowns.append("whole_party_price_basis_unverified")
            row = BookingQuote(
                id="skyscanner:"
                + str(
                    item.get("id")
                    or hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()[:20]
                ),
                kind="flight",
                name=" + ".join(carriers) or "Flight",
                source="skyscanner",
                observed_at=observed_at,
                currency=query.currency,
                listed_total=price,
                price_total=price if matched and query.adults == 1 else None,
                source_url=query.source_url(),
                conditions_match=matched,
                refundable=(item.get("farePolicy") or {}).get("isCancellationAllowed"),
                unknowns=unknowns,
                details={
                    "legs": legs,
                    "fare_policy": item.get("farePolicy"),
                    "self_transfer": item.get("isSelfTransfer"),
                    "protected_self_transfer": item.get("isProtectedSelfTransfer"),
                    "airport_changes": [x for leg in legs for x in leg.get("airportChangesIn", [])],
                },
            )
            quotes[row.id] = row
        elif query.kind == "hotel":
            if not item.get("localized_hotel_name") or not item.get("hid"):
                continue
            for rate in item.get("providers") or []:
                if (
                    rate.get("locked_deal")
                    or rate.get("private_deal")
                    or rate.get("rate_type") in {"memberOnly", "exclusive"}
                ):
                    continue
                total = rate.get("total_price") or {}
                price = _amount(total.get("price"))
                currency = total.get("currency")
                matched = item.get("from_url") == query.source_url()
                link = _link(rate.get("booking_url"), "https://www.kayak.com")
                unknowns = [
                    "room_and_bed_configuration_unverified",
                    "checkout_fees_unverified",
                    "cancellation_deadline_unverified",
                ]
                if not matched:
                    unknowns.append("search_conditions_not_echoed")
                if not link:
                    unknowns.append("offer_link_missing")
                if currency != query.currency:
                    unknowns.append("currency_mismatch_or_missing")
                if price is None:
                    unknowns.append("total_missing_not_derived_from_nightly_rate")
                ident = str(rate.get("booking_id") or rate.get("room_type_code") or "")
                if not ident:
                    continue
                row = BookingQuote(
                    id=f"kayak:hotel:{item['hid']}:{rate.get('provider_code')}:{ident}",
                    kind="lodging",
                    name=item["localized_hotel_name"],
                    source="kayak",
                    seller=rate.get("localized_provider_name"),
                    observed_at=observed_at,
                    currency=currency,
                    listed_total=price,
                    price_total=price if matched and currency == query.currency else None,
                    url=link,
                    source_url=query.source_url(),
                    conditions_match=matched,
                    refundable=True
                    if any(x.get("code") == "freecancellation" for x in rate.get("freebies") or [])
                    else None,
                    unknowns=unknowns,
                    details={
                        "nightly_base": rate.get("price"),
                        "room_type_code": rate.get("room_type_code"),
                        "tax_estimated": rate.get("tax_estimated"),
                        "rating": item.get("rating"),
                    },
                )
                quotes[row.id] = row
        else:
            if item.get("recordType") != "carRentalOffer" or not item.get("bookingId"):
                continue
            actual_url = str(item.get("sourceUrl") or "")
            # In startUrls mode the tested actor drops its separate date fields;
            # the dated, timed source URL is the search-context evidence instead.
            actual_path = re.sub(r"h00(?=/|$)", "h", urlparse(actual_url).path)
            requested_path = re.sub(r"h00(?=/|$)", "h", urlparse(query.source_url()).path)
            matched = actual_path == requested_path
            price = _amount(item.get("totalPrice"))
            unknowns = [
                "insurance_and_mandatory_fees_unverified",
                "deposit_amount_unverified",
                "driver_eligibility_unverified",
            ]
            if not matched:
                unknowns.append("pickup_return_location_or_time_not_verified")
            row = BookingQuote(
                id=f"kayak:car:{item['bookingId']}",
                kind="car",
                name=f"{item.get('agencyName') or ''} · {item.get('vehicleName') or ''}",
                source="kayak",
                seller=item.get("providerName"),
                observed_at=observed_at,
                currency=item.get("currency"),
                listed_total=price,
                price_total=price if matched and item.get("currency") == query.currency else None,
                url=_link(item.get("bookingUrl"), "https://www.kayak.com"),
                source_url=actual_url,
                conditions_match=matched,
                refundable=item.get("freeCancellation"),
                unknowns=unknowns,
                details={
                    key: item.get(key)
                    for key in [
                        "pickupAddress",
                        "pickupAirportCode",
                        "paymentType",
                        "requiresCreditCard",
                        "mileagePolicy",
                        "fuelPolicy",
                        "knownFees",
                        "freeCancellationLimitHours",
                        "driverAge",
                    ]
                },
            )
            quotes[row.id] = row
    return list(quotes.values())


def _currency_amount(value: object, currency: str) -> float | None:
    """Read explicitly denominated source amounts without guessing exchange rates.

    Args:
        value: Source text such as CNY 738.00 or $2,441.45.
        currency: Explicit requested/echoed currency; dollar text is accepted only for USD.

    Returns:
        Finite positive source amount, or unknown for any ambiguous format.
    """
    if not isinstance(value, str):
        return None
    prefix = rf"(?:{re.escape(currency)}\s*|\$)" if currency == "USD" else rf"{currency}\s*"
    matched = re.fullmatch(prefix + r"([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)", value.strip())
    return _amount(float(matched[1].replace(",", ""))) if matched else None


def _normalize_accommodations(
    query: BookingQuery, items: list[dict[str, Any]], observed_at: datetime
) -> list[BookingQuote]:
    """Preserve dated Airbnb/Trip.com room evidence and distinguish estimates.

    Args:
        query: Submitted source, location, dates and adult count; one room for Trip.com.
        items: Original actor rows, not a certification of final checkout inventory.
        observed_at: Completed run observation time, never refreshed by cache retrieval.

    Returns:
        Typed lodging candidates with explicit price and condition uncertainty.
    """
    rows: dict[str, BookingQuote] = {}
    for item in items:
        if query.platform == "airbnb":
            if not item.get("id") or item.get("isAvailable") is not True:
                continue
            url = _link(item.get("url"), "https://www.airbnb.com")
            params = parse_qs(urlparse(url or "").query)
            matched = (
                item.get("checkIn") == str(query.start_date)
                and item.get("checkOut") == str(query.end_date)
                and params.get("adults") == [str(query.adults)]
                and params.get("currency") == [query.currency]
            )
            breakdown = (item.get("price") or {}).get("breakDown") or {}
            total = breakdown.get("total") or {}
            amount = _currency_amount(total.get("price"), query.currency)
            estimated = bool(
                re.search(r"calculated|estimate|may vary", str(total.get("description")), re.I)
            )
            unknowns = [
                "property_privacy_and_beds_unverified",
                "checkout_fees_unverified",
                "cancellation_deadline_unverified",
                "final_checkout_and_inventory_unverified",
            ]
            if estimated:
                unknowns.append("actor_calculated_estimate_not_final_total")
            if not matched:
                unknowns.append("search_conditions_not_echoed")
            row = BookingQuote(
                id=f"airbnb:{item['id']}",
                kind="lodging",
                source="airbnb",
                name=item.get("title") or item.get("seoTitle") or "Airbnb listing",
                observed_at=observed_at,
                currency=query.currency,
                listed_total=amount,
                price_total=amount if matched and not estimated else None,
                url=url,
                source_url=query.source_url(),
                conditions_match=matched,
                unknowns=unknowns,
                details={
                    "property_type": item.get("propertyType"),
                    "room_type": item.get("roomType"),
                    "capacity": item.get("personCapacity"),
                    "price_breakdown": breakdown,
                    "cancellation_policies": item.get("cancellationPolicies"),
                    "house_rules": item.get("houseRules"),
                    "price_estimated": estimated,
                },
            )
        else:
            if not item.get("hotelId") or not item.get("rateId") or item.get("isAd"):
                continue
            currency = item.get("currency")
            matched = (
                item.get("checkIn") == str(query.start_date)
                and item.get("checkOut") == str(query.end_date)
                and item.get("adults") == query.adults
                and item.get("rooms") == 1
                and item.get("cityName", item.get("city")) == query.location
                and currency == query.currency
            )
            amount = _currency_amount(item.get("totalWithTax"), query.currency)
            unknowns = [
                "final_checkout_and_inventory_unverified",
                "tripcom_not_domestic_ctrip_inventory",
            ]
            if not matched:
                unknowns.append("search_conditions_not_echoed")
            if amount is None:
                unknowns.append("total_missing_not_derived_from_nightly_rate")
            row = BookingQuote(
                id=f"tripcom:{item['hotelId']}:{item['rateId']}",
                kind="lodging",
                source="tripcom",
                name=f"{item.get('hotelName') or 'Hotel'} · {item.get('roomType') or 'Room'}",
                observed_at=observed_at,
                currency=currency,
                listed_total=amount,
                price_total=amount if matched else None,
                url=_link(item.get("hotelUrl"), "https://www.trip.com"),
                source_url="https://www.trip.com/hotels/",
                conditions_match=matched,
                refundable=item.get("freeCancellation"),
                unknowns=unknowns,
                details={
                    key: item.get(key)
                    for key in [
                        "ctripUrl",
                        "city",
                        "cityId",
                        "rooms",
                        "roomType",
                        "beds",
                        "roomSize",
                        "priceNote",
                        "priceBasis",
                        "tax",
                        "cancellation",
                        "cancellationDeadline",
                        "cancellationLadder",
                        "payment",
                        "deposit",
                        "breakfastIncluded",
                        "packageItems",
                        "guests",
                        "adults",
                        "bookable",
                    ]
                },
            )
        rows[row.id] = row
    return list(rows.values())


def comparison_metadata(result: BookingSearchResult) -> dict[str, Any]:
    """Use the existing bookings table; listed prices include their own currency."""
    extra_columns = (
        [
            ("beds", "床型", "Beds"),
            ("cancellation", "取消政策", "Cancellation"),
            ("payment", "付款方式", "Payment"),
        ]
        if result.query.platform == "tripcom"
        else [("room_type", "房源类型", "Space type"), ("capacity", "可住人数", "Capacity")]
        if result.query.platform == "airbnb"
        else [
            ("daily_price", "日均价（非总价）", "Daily rate (not total)"),
            ("department", "取车门店", "Pickup department"),
        ]
        if result.query.platform == "shenzhou"
        else []
    )
    return {
        "options": [row.option() for row in result.quotes],
        "priced_at": result.observed_at.isoformat() if result.observed_at else None,
        "option_columns": [
            {
                "key": key,
                "label": zh,
                "label_en": en,
                "kind": "number" if key in {"listed_total", "daily_price"} else "text",
            }
            for key, zh, en in [
                ("name", "候选", "Candidate"),
                ("source", "平台", "Source"),
                ("seller", "销售方", "Seller"),
                ("listed_total", "平台所列金额", "Listed amount"),
                ("currency", "币种", "Currency"),
            ]
            + extra_columns
            + [("verification", "待核实条件", "Unverified conditions")]
        ],
        "booking_research": {
            "query": result.query.model_dump(mode="json"),
            "actor": result.actor,
            "run_id": result.run_id,
            "build_id": result.build_id,
            "observed_at": result.observed_at.isoformat() if result.observed_at else None,
            "status": result.status,
            "reason": result.reason,
        },
    }


class BookingSearchClient:
    """Explicit-source REST adapter, cached/resumable without repeated actor charges."""

    def __init__(self, settings: Settings, cache_dir: Path, *, max_calls: int = 8) -> None:
        """Bind workspace credentials, private cache and the existing call budget."""
        self.settings = settings
        self.cache_dir = cache_dir
        self.max_calls = max_calls

    def search(self, query: BookingQuery, *, refresh: bool = False) -> BookingSearchResult:
        """Start once or resume the same request; pending is not an empty result.

        Args:
            query: Explicit source and exact search conditions.
            refresh: Start new research after a terminal prior run, not while pending.

        Returns:
            Candidates plus directly reusable reservation metadata, or an honest failure.
        """
        actor = ACTORS[f"{query.platform}:{query.kind}"]
        result = BookingSearchResult(query=query, actor=actor, status="unavailable")
        if query.platform != "shenzhou" and not self.settings.APIFY_TOKEN:
            return result.model_copy(update={"reason": "APIFY_TOKEN_missing"})
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        key = query.cache_key()
        path = self.cache_dir / f"{key}.json"
        # Match the repository's cross-process writer-lock pattern. The lock spans
        # run creation so concurrent retries cannot start two metered actor runs.
        with (self.cache_dir / f"{key}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                saved = (
                    BookingSearchResult.model_validate_json(path.read_text())
                    if path.exists()
                    else None
                )
            except ValueError:
                return result.model_copy(update={"reason": "research_cache_invalid"})
            if saved is not None:
                fresh = saved.observed_at is not None and (
                    datetime.now(UTC) - saved.observed_at < timedelta(hours=4)
                )
                uncertain = saved.reason == "actor_start_outcome_unknown"
                if saved.status == "pending" or ((fresh or uncertain) and not refresh):
                    result = saved
                    if result.status != "pending":
                        # Comparison presentation can evolve independently of
                        # supplier observation time and the cached external run.
                        result.metadata = comparison_metadata(result)
                        return result
            if query.platform == "shenzhou":
                result = self._search_shenzhou(query)
                self._save(path, result)
                return result
            terminal_seen = False
            try:
                with httpx.Client(
                    timeout=65, headers={"Authorization": f"Bearer {self.settings.APIFY_TOKEN}"}
                ) as client:
                    if result.run_id is None:
                        if query.start_date < datetime.now(UTC).date():
                            return result.model_copy(update={"reason": "search_date_in_past"})
                        # This implementation is authorized for existing free
                        # allowance, never an account upgrade or out-of-pocket spend.
                        if self.max_calls < 3:
                            return result.model_copy(
                                update={"reason": "provider_call_budget_too_small"}
                            )
                        account_response = client.get(f"{API_ROOT}/users/me")
                        account_response.raise_for_status()
                        account = account_response.json()["data"]
                        plan = account.get("plan") or {}
                        if account.get("isPaying") or plan.get("id") != "FREE":
                            return result.model_copy(
                                update={"reason": "free_allowance_not_verified"}
                            )
                        usage_response = client.get(f"{API_ROOT}/users/me/usage/monthly")
                        usage_response.raise_for_status()
                        usage = usage_response.json()["data"]["monthlyServiceUsage"]
                        used = sum(
                            float(value["amountAfterVolumeDiscountUsd"]) for value in usage.values()
                        )
                        credits = float(plan["monthlyUsageCreditsUsd"])
                        limit = float(plan["maxMonthlyUsageUsd"])
                        if not math.isfinite(used) or min(credits, limit) - used < 0.25:
                            return result.model_copy(update={"reason": "free_allowance_exhausted"})
                        result.reason = "actor_start_outcome_unknown"
                        result.observed_at = datetime.now(UTC)
                        self._save(path, result)
                        response = client.post(
                            f"{API_ROOT}/acts/{actor}/runs",
                            json=query.actor_input(),
                            params={"timeout": 180, "maxTotalChargeUsd": 0.25, "waitForFinish": 0},
                        )
                        if not response.is_success:
                            result.reason = f"actor_start_http_{response.status_code}"
                            self._save(path, result)
                            return result
                        run = response.json()["data"]
                        result.run_id = str(run["id"])
                        result.status = "pending"
                        result.reason = None
                        self._save(path, result)
                        calls = 3
                    else:
                        calls = 0
                    if calls >= self.max_calls:
                        return result
                    response = client.get(
                        f"{API_ROOT}/actor-runs/{result.run_id}", params={"waitForFinish": 30}
                    )
                    response.raise_for_status()
                    run = response.json()["data"]
                    calls += 1
                    result.build_id = run.get("buildId")
                    result.usage_usd = _amount(run.get("usageTotalUsd"))
                    if run["status"] not in {"SUCCEEDED", "FAILED", "TIMED-OUT", "ABORTED"}:
                        self._save(path, result)
                        return result
                    result.observed_at = datetime.fromisoformat(
                        run["finishedAt"].replace("Z", "+00:00")
                    )
                    terminal_seen = True
                    if run["status"] != "SUCCEEDED":
                        result.status = "unavailable"
                        result.reason = "actor_" + str(run["status"]).lower()
                    elif calls >= self.max_calls:
                        return result
                    else:
                        response = client.get(
                            f"{API_ROOT}/datasets/{run['defaultDatasetId']}/items",
                            params={"clean": "true", "limit": query.limit},
                        )
                        response.raise_for_status()
                        items = response.json()
                        if not isinstance(items, list) or any(
                            not isinstance(x, dict) for x in items
                        ):
                            raise ValueError("unexpected dataset shape")
                        result.quotes = normalize_quotes(query, items, result.observed_at)
                        result.status = "ready" if result.quotes else "unavailable"
                        result.reason = (
                            None if result.quotes else "no_usable_quotes_not_no_inventory"
                        )
                    result.metadata = comparison_metadata(result)
                    self._save(path, result)
                    return result
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
                # Do not expose provider URLs, request headers or arbitrary actor text.
                if result.reason != "actor_start_outcome_unknown":
                    result.reason = "provider_response_unavailable_or_invalid"
                if terminal_seen:
                    result.status = "unavailable"
                self._save(path, result)
                return result

    @staticmethod
    def _save(path: Path, result: BookingSearchResult) -> None:
        """Atomically checkpoint run identity and results, never credentials."""
        temporary = path.with_suffix(".tmp")
        temporary.write_text(result.model_dump_json(indent=2))
        os.replace(temporary, path)

    def _search_shenzhou(self, query: BookingQuery) -> BookingSearchResult:
        """Use the official anonymous listing query, never infer a rental total.

        Args:
            query: Explicit China-local dates/times, city IDs and GCJ-02 pickup point.

        Returns:
            Actual daily-rate candidates or a sanitized source-availability failure.
        """
        result = BookingSearchResult(
            query=query,
            actor=ACTORS["shenzhou:car"],
            status="unavailable",
            observed_at=datetime.now(UTC),
        )
        assert query.shenzhou_location is not None
        assert query.end_date is not None
        assert query.pickup_time is not None
        assert query.return_time is not None
        if query.start_date < datetime.now(UTC).date():
            result.reason = "search_date_in_past"
            return result
        if self.max_calls < 1:
            result.reason = "provider_call_budget_too_small"
            return result
        try:
            groups = fetch_models(
                query.shenzhou_location,
                datetime.combine(query.start_date, query.pickup_time),
                datetime.combine(query.end_date, query.return_time),
            )
            rows: dict[str, BookingQuote] = {}
            for group in groups:
                for model in group.get("models") or []:
                    if not model.get("modelId") or model.get("bookFlag") is not True:
                        continue
                    raw_price = model.get("dailyPrice")
                    daily = (
                        _amount(float(raw_price))
                        if isinstance(raw_price, str)
                        and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw_price)
                        else _amount(raw_price)
                    )
                    identity = hashlib.sha256(
                        json.dumps(
                            [
                                group.get("cityId"),
                                group.get("deptName"),
                                group.get("deptAddress"),
                                model["modelId"],
                            ]
                        ).encode()
                    ).hexdigest()[:24]
                    row = BookingQuote(
                        id=f"shenzhou:{identity}",
                        kind="car",
                        source="shenzhou",
                        name=str(model.get("modelName") or "Vehicle"),
                        seller="神州租车",
                        observed_at=result.observed_at,
                        currency="CNY",
                        source_url=query.source_url(),
                        conditions_match=False,
                        unknowns=[
                            "daily_rate_not_all_in_rental_total",
                            "insurance_and_mandatory_fees_unverified",
                            "deposit_amount_unverified",
                            "driver_age_pricing_not_applied",
                            "pickup_return_location_or_time_not_verified",
                        ],
                        details={
                            "daily_price": daily,
                            "package_daily_price": model.get("packagePrice"),
                            "department": group.get("deptName"),
                            "address": group.get("deptAddress"),
                            "city_id": group.get("cityId"),
                            "model_id": model["modelId"],
                            "model_description": model.get("modelDesc"),
                        },
                    )
                    rows[row.id] = row
                    if len(rows) >= query.limit:
                        break
                if len(rows) >= query.limit:
                    break
            result.quotes = list(rows.values())
            result.status = "ready" if rows else "unavailable"
            result.reason = None if rows else "no_usable_quotes_not_no_inventory"
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            result.reason = "shenzhou_listing_unavailable_or_invalid"
        result.metadata = comparison_metadata(result)
        return result
