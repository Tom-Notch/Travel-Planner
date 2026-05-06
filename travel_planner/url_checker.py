"""Async booking-URL health checker for day YAML files."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import httpx
import yaml


@dataclass
class UrlCheck:
    day: str
    item_id: str
    title: str
    tags: list[str] = field(default_factory=list)
    url: str = ""
    status: int | None = None  # None = connection/timeout error
    final_url: str | None = None  # set when redirected
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 400

    @property
    def inconclusive(self) -> bool:
        """True when the check couldn't verify the URL (timeout / bot-blocked)."""
        if self.error == "timeout":
            return True
        # 403 with no redirect usually means bot-blocking, not a dead page
        if self.status == 403 and not self.final_url:
            return True
        return False

    @property
    def is_must_book(self) -> bool:
        return "must-book" in self.tags

    @property
    def redirect_type(self) -> str | None:
        """Classify redirect: 'trivial' (http→https / www normalization) or 'path'."""
        if not self.final_url or self.final_url == self.url:
            return None
        orig = urlparse(self.url)
        final = urlparse(self.final_url)
        # Strip www. from both sides (handles both www-added and www-removed)
        orig_host = orig.netloc.removeprefix("www.")
        final_host = final.netloc.removeprefix("www.")
        # Normalize empty path to "/" (root redirect adds trailing slash)
        orig_path = orig.path or "/"
        final_path = final.path or "/"
        if orig_host == final_host and orig_path == final_path:
            return "trivial"
        return "path"


def _collect_urls(snapshot_dir: Path) -> list[UrlCheck]:
    days_dir = snapshot_dir / "days"
    results: list[UrlCheck] = []
    for path in sorted(days_dir.glob("*.yaml")):
        data = yaml.safe_load(path.read_text())
        day = str(data.get("date", path.stem))
        for item in data.get("items", []):
            url = item.get("booking_url")
            if url and isinstance(url, str) and url.startswith("http"):
                results.append(
                    UrlCheck(
                        day=day,
                        item_id=item.get("id", ""),
                        title=item.get("title", ""),
                        tags=item.get("tags") or [],
                        url=url,
                    )
                )
    return results


async def _check_one(
    client: httpx.AsyncClient,
    check: UrlCheck,
    semaphore: asyncio.Semaphore,
) -> UrlCheck:
    async with semaphore:
        try:
            resp = await client.head(check.url, follow_redirects=True)
            # Some servers block HEAD — fall back to GET
            if resp.status_code in (405, 403):
                resp = await client.get(check.url, follow_redirects=True)
            final = str(resp.url)
            check.status = resp.status_code
            check.final_url = final if final != check.url else None
        except httpx.TimeoutException:
            check.error = "timeout"
        except Exception as exc:  # noqa: BLE001
            check.error = str(exc)[:80]
    return check


async def check_all(
    snapshot_dir: Path,
    timeout: float = 10.0,
    concurrency: int = 8,
) -> list[UrlCheck]:
    checks = _collect_urls(snapshot_dir)
    if not checks:
        return []
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        )
    }
    semaphore = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(timeout=timeout, headers=headers) as client:
        tasks = [_check_one(client, c, semaphore) for c in checks]
        return await asyncio.gather(*tasks)
