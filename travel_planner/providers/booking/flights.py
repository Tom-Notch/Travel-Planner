"""Flights BookingProvider adapter — wraps the flight search client, emits Offer."""

from __future__ import annotations

from typing import TYPE_CHECKING

from travel_planner.providers.base import Capabilities, ProviderKind
from travel_planner.providers.registry import register
from travel_planner.providers.schemas import FlightLeg, Offer

if TYPE_CHECKING:
    from travel_planner.config import Settings
    from travel_planner.sources.flights import FlightOffer


def _to_offer(o: FlightOffer) -> Offer:
    return Offer(
        provider_id="flights",
        source=o.source,
        kind="flight",
        price=o.price_usd,
        currency="USD",
        passengers=o.passengers,
        legs=[
            FlightLeg(
                origin=s.origin,
                destination=s.destination,
                depart_time=s.depart_time,
                arrive_time=s.arrive_time,
                duration_min=s.duration_min,
                carrier=s.carrier,
                flight_number=s.flight_number,
            )
            for s in o.segments
        ],
        token=o.booking_token,
    )


class FlightsProvider:
    id = "flights"
    kind: ProviderKind = "booking"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            regions=frozenset({"*"}), notes="Skyscanner; explicit Google alternative"
        )

    def is_available(self, settings: Settings) -> bool:
        return bool(settings.APIFY_TOKEN or settings.SERPAPI_API_KEY)

    def search(self, params: object) -> list[Offer]:
        from travel_planner.sources.flights import FlightSearchClient, SearchParams

        if not isinstance(params, SearchParams):
            raise TypeError("FlightsProvider.search expects a SearchParams")
        client = FlightSearchClient()
        return [_to_offer(o) for o in client.search(params)]


register(FlightsProvider())
