"""Private, revision-pinned PDF downloads using the existing guidebook exporter."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, Response
from starlette.background import BackgroundTask

from travel_planner.config import Settings, active_snapshot_dir, detect_map_provider
from travel_planner.exporters.locale import PdfLocale
from travel_planner.exporters.pdf import _slugify, export_pdf
from travel_planner.live_updates import ActivePlan, PlanRevisionTracker
from travel_planner.storage import load_trip, write_trip

router = APIRouter()
WEB_ROOT = Path(__file__).resolve().parents[1] / "web"


def _export_error(locale: PdfLocale) -> HTMLResponse:
    """Return a localized retry page without exposing renderer logs or credentials.

    Args:
        locale: Requested output language.

    Returns:
        Private error page displayed in the download tab, not the planner tab.
    """
    title, message, back = (
        ("暂时无法导出 PDF", "请返回行程页面后重试。", "返回行程")
        if locale == "zh"
        else ("PDF export unavailable", "Return to the planner and try again.", "Back to planner")
    )
    return HTMLResponse(
        f'<!doctype html><html lang="{locale}"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{title}</title><body style="font:18px system-ui;padding:2rem">'
        f'<h1>{title}</h1><p>{message}</p><a href="/">{back}</a></body></html>',
        status_code=503,
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/api/export/pdf", response_model=None)
def download_pdf(
    locale: PdfLocale,
    revision: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None,
) -> Response:
    """Download a guidebook in the selected UI language without changing the trip.

    Args:
        locale: Explicit interface locale, captured when the user clicks.
        revision: Displayed plan hash; reject stale pages instead of exporting another plan.

    Returns:
        Native PDF attachment, or a localized, retryable renderer error page.

    Raises:
        HTTPException: The displayed revision is stale or source changes while pinning it.
    """
    snapshot = active_snapshot_dir()
    tracker = PlanRevisionTracker()
    before = tracker.revision(ActivePlan.from_directory(snapshot))
    if revision is not None and revision != before.revision:
        raise HTTPException(409, "Plan changed; return to the planner and retry.")
    trip = load_trip(snapshot)
    after = tracker.revision(ActivePlan.from_directory(active_snapshot_dir()))
    if after != before:
        raise HTTPException(409, "Plan changed; return to the planner and retry.")
    temporary = tempfile.TemporaryDirectory(prefix="travel-planner-pdf-")
    root = Path(temporary.name)
    try:
        pinned = root / "snapshot"
        write_trip(trip, pinned)
        result = export_pdf(
            pinned,
            settings=Settings(),
            locale=locale,
            map_provider=detect_map_provider(
                trip.metadata.primary_destination, trip.metadata.timezone_default
            ),
            export_root=root / "output",
            cache_root=root / "cache",
            web_root=WEB_ROOT,
        )
        return FileResponse(
            result.pdf_path,
            media_type="application/pdf",
            filename=f"{_slugify(trip.metadata.id)}-guide-{locale}.pdf",
            headers={
                "Cache-Control": "private, no-store",
                "Content-Language": locale,
                "X-Trip-Revision": before.revision,
            },
            background=BackgroundTask(temporary.cleanup),
        )
    except Exception:  # noqa: BLE001 - never return key-bearing renderer/provider errors
        temporary.cleanup()
        return _export_error(locale)
