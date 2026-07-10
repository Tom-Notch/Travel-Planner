"""Provider contracts + capability metadata.

Each provider *kind* (geo / guide / booking) has its own Protocol — they do
genuinely different things, so we don't force one god-interface. What they share
is metadata (``id``, ``kind``, ``capabilities``, ``is_available``) that the
registry uses for credential-gating and region selection.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

if TYPE_CHECKING:
    from travel_planner.config import Settings
    from travel_planner.providers.schemas import GuideNote, Offer, Route

ProviderKind = Literal["geo", "guide", "booking"]

# Region tags a provider serves. "*" = anywhere.
Region = Literal["CN", "INTL", "*"]


@dataclass(frozen=True)
class Capabilities:
    """What a provider can do — used by the registry to pick the right one."""

    regions: frozenset[str] = field(default_factory=lambda: frozenset({"*"}))
    notes: str = ""

    def serves(self, region: str | None) -> bool:
        if region is None or "*" in self.regions:
            return True
        return region in self.regions


@runtime_checkable
class Provider(Protocol):
    """Common metadata every provider exposes."""

    id: str
    kind: ProviderKind

    def capabilities(self) -> Capabilities: ...
    def is_available(self, settings: Settings) -> bool: ...


class GuideProvider(Provider, Protocol):
    def search(self, keywords: list[str], *, max_pages: int = 1) -> list[GuideNote]: ...


class BookingProvider(Provider, Protocol):
    def search(self, params: object) -> list[Offer]: ...


class GeoProvider(Provider, Protocol):
    def route(
        self,
        from_id: str,
        to_id: str,
        from_lat: float,
        from_lng: float,
        to_lat: float,
        to_lng: float,
        mode: str = "driving",
    ) -> Route | None: ...
