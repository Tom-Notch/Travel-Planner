"""Xiaohongshu GuideProvider adapter — wraps the Apify client, emits GuideNote."""

from __future__ import annotations

from typing import TYPE_CHECKING

from travel_planner.providers.base import Capabilities, ProviderKind
from travel_planner.providers.registry import register
from travel_planner.providers.schemas import GuideNote

if TYPE_CHECKING:
    from travel_planner.config import Settings
    from travel_planner.sources.xiaohongshu import XiaohongshuNote


def _to_note(n: XiaohongshuNote) -> GuideNote:
    return GuideNote(
        provider_id="xiaohongshu",
        source_id=n.note_id,
        title=n.title,
        url=n.note_url,
        summary=n.description,
        author=n.user_name,
        images=list(n.image_urls or []),
        likes=n.liked_count,
        keyword=n.keyword,
    )


class XiaohongshuProvider:
    id = "xiaohongshu"
    kind: ProviderKind = "guide"

    def capabilities(self) -> Capabilities:
        return Capabilities(regions=frozenset({"CN"}), notes="RedNote notes via Apify")

    def is_available(self, settings: Settings) -> bool:
        return bool(settings.APIFY_TOKEN)

    def search(self, keywords: list[str], *, max_pages: int = 1) -> list[GuideNote]:
        from travel_planner.config import Settings
        from travel_planner.sources.xiaohongshu import XiaohongshuApifyClient

        token = Settings().APIFY_TOKEN  # type: ignore[call-arg]
        client = XiaohongshuApifyClient(token=token)
        return [_to_note(n) for n in client.search_notes(keywords, max_pages=max_pages)]


register(XiaohongshuProvider())
