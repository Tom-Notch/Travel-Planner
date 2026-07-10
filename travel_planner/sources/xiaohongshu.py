"""Xiaohongshu/RedNote research via Apify actors.

The module intentionally keeps the dependency surface small by calling Apify's
REST API with httpx instead of adding the Apify SDK. Runs are pay-per-result,
so CLI entry points default to dry-run estimates before making calls.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx

DEFAULT_ACTOR_ID = "sian.agency~xiaohongshu-rednote-scraper"
DEFAULT_OPERATION = "searchNote"
SEARCH_RESULT_PRICE_USD = 0.005
RUN_START_PRICE_USD = 0.015
SEARCH_RESULTS_PER_PAGE = 20


@dataclass(frozen=True)
class XiaohongshuNote:
    keyword: str
    note_id: str
    title: str
    description: str
    note_url: str
    user_name: str
    liked_count: int | None = None
    collected_count: int | None = None
    comments_count: int | None = None
    shared_count: int | None = None
    posted_at: int | None = None
    cover_url: str | None = None
    image_urls: list[str] | None = None
    raw: dict[str, Any] | None = None


def normalize_actor_id(actor_id: str) -> str:
    """Accept either Apify web ids (user/name) or API ids (user~name)."""
    return actor_id.replace("/", "~")


def estimate_search_cost_usd(keyword_count: int, max_pages: int) -> float:
    """Conservative-ish estimate for SIAN searchNote pricing."""
    estimated_rows = keyword_count * max_pages * SEARCH_RESULTS_PER_PAGE
    return keyword_count * RUN_START_PRICE_USD + estimated_rows * SEARCH_RESULT_PRICE_USD


def note_from_item(keyword: str, item: dict[str, Any]) -> XiaohongshuNote:
    """Normalize the actor's searchNote item into the fields useful for planning."""
    images = item.get("noteImageUrls")
    return XiaohongshuNote(
        keyword=keyword,
        note_id=str(item.get("noteId") or ""),
        title=str(item.get("noteTitle") or ""),
        description=str(item.get("noteDesc") or ""),
        note_url=str(item.get("notePageUrl") or ""),
        user_name=str(item.get("userName") or ""),
        liked_count=_int_or_none(item.get("likedCount")),
        collected_count=_int_or_none(item.get("collectedCount")),
        comments_count=_int_or_none(item.get("commentsCount")),
        shared_count=_int_or_none(item.get("sharedCount")),
        posted_at=_int_or_none(item.get("postedAt")),
        cover_url=_str_or_none(item.get("noteCoverUrl")),
        image_urls=[str(v) for v in images] if isinstance(images, list) else None,
        raw=item,
    )


class XiaohongshuApifyClient:
    def __init__(
        self,
        token: str,
        actor_id: str = DEFAULT_ACTOR_ID,
        timeout_seconds: float = 180.0,
    ) -> None:
        if not token:
            raise ValueError("APIFY_TOKEN is required")
        self.token = token
        self.actor_id = normalize_actor_id(actor_id)
        self.timeout_seconds = timeout_seconds

    def search_notes(self, keywords: list[str], max_pages: int = 1) -> list[XiaohongshuNote]:
        notes: list[XiaohongshuNote] = []
        for keyword in keywords:
            notes.extend(self._search_one(keyword=keyword, max_pages=max_pages))
        return notes

    def _search_one(self, keyword: str, max_pages: int) -> list[XiaohongshuNote]:
        payload = {
            "operation": DEFAULT_OPERATION,
            "keyword": keyword,
            "maxPages": max_pages,
        }
        url = f"https://api.apify.com/v2/acts/{self.actor_id}/run-sync-get-dataset-items"
        headers = {"Authorization": f"Bearer {self.token}"}
        with httpx.Client(timeout=self.timeout_seconds) as client:
            response = client.post(url, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
        if not isinstance(data, list):
            raise ValueError(f"unexpected Apify response shape for {keyword!r}: {type(data)}")
        return [
            note_from_item(keyword, cast(dict[str, Any], item))
            for item in data
            if isinstance(item, dict) and item.get("status", "success") == "success"
        ]


def write_notes_cache(notes: list[XiaohongshuNote], output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(UTC).isoformat(),
        "source": "apify:sian.agency/xiaohongshu-rednote-scraper",
        "count": len(notes),
        "notes": [asdict(note) for note in notes],
    }
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return output_path


def _int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        digits = "".join(c for c in value if c.isdigit())
        return int(digits) if digits else None
    return None


def _str_or_none(value: object) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text or None
