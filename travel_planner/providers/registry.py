"""In-repo provider registry.

Adapters register themselves here. Call sites ask the registry for the
provider(s) that fit a kind + region and have credentials — so adding a new
provider is "write one adapter + register", and credential-gating / region
selection live in exactly one place.

Kept deliberately simple (a dict, not pluggy/entry_points): all providers live
in this repo. If third-party plugins are ever needed, ``load_entry_points`` can
be added here without touching call sites.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from travel_planner.config import Settings
    from travel_planner.providers.base import Provider, ProviderKind

_REGISTRY: dict[str, dict[str, Provider]] = {}


def register(provider: Provider) -> Provider:
    """Register a provider instance (idempotent by kind+id). Returns it."""
    _REGISTRY.setdefault(provider.kind, {})[provider.id] = provider
    return provider


def get(kind: ProviderKind, provider_id: str) -> Provider | None:
    return _REGISTRY.get(kind, {}).get(provider_id)


def all_of(kind: ProviderKind) -> list[Provider]:
    return list(_REGISTRY.get(kind, {}).values())


def available(
    kind: ProviderKind,
    *,
    region: str | None = None,
    settings: Settings | None = None,
) -> list[Provider]:
    """Providers of ``kind`` that serve ``region`` AND have credentials."""
    from travel_planner.config import Settings as _Settings

    s = settings or _Settings()  # type: ignore[call-arg]
    out: list[Provider] = []
    for provider in all_of(kind):
        if not provider.capabilities().serves(region):
            continue
        if not provider.is_available(s):
            continue
        out.append(provider)
    return out


def snapshot() -> dict[str, dict[str, Provider]]:
    """A shallow copy of the registry (for `providers list` / debugging)."""
    return {kind: dict(items) for kind, items in _REGISTRY.items()}
