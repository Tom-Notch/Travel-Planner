"""Provider harness: registry + adapters.

Importing this package registers every in-repo provider (via the adapter
modules' ``register()`` side effects), so ``registry.available(...)`` sees them.
"""

from __future__ import annotations

from travel_planner.providers import registry
from travel_planner.providers.base import Capabilities, ProviderKind

# Import adapters for their registration side effects.
from travel_planner.providers.booking import flights as _flights  # noqa: F401
from travel_planner.providers.geo import amap as _amap  # noqa: F401
from travel_planner.providers.geo import directions as _directions  # noqa: F401
from travel_planner.providers.guide import xiaohongshu as _xiaohongshu  # noqa: F401

__all__ = ["Capabilities", "ProviderKind", "registry"]
