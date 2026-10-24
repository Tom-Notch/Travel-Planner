"""Read-only, private downloads of guidebooks prepared by the plan workflow."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, Response
from yaml import YAMLError

from travel_planner import config
from travel_planner.exporters.locale import PdfLocale
from travel_planner.exporters.pdf import _slugify
from travel_planner.live_updates import ActivePlan, PlanRevisionTracker
from travel_planner.models import Trip
from travel_planner.pdf_artifacts import PdfExportStatus, pdf_directory, read_pdf_status
from travel_planner.storage import load_trip

router = APIRouter()
Revision = Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")]


def _export_error(locale: PdfLocale, status_code: int = 503) -> HTMLResponse:
    """Return a localized availability page without renderer logs or credentials.

    Args:
        locale: Requested output language.
        status_code: Conflict for a changed plan, otherwise artifact availability.

    Returns:
        Private error page displayed in the download tab, not the planner tab.
    """
    title, message, back = (
        ("PDF 尚未就绪", "计划更新完成后会自动准备 PDF，请稍后返回下载。", "返回行程")
        if locale == "zh"
        else (
            "PDF not ready",
            "PDFs are prepared after the plan update completes. Return to download when ready.",
            "Back to planner",
        )
    )
    if status_code == 409:
        title, message = (
            ("行程已更新", "请返回行程页面，查看更新后的内容再下载。")
            if locale == "zh"
            else ("Plan updated", "Return to the planner and download the updated itinerary.")
        )
    return HTMLResponse(
        f'<!doctype html><html lang="{locale}"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{title}</title><body style="font:18px system-ui;padding:2rem">'
        f'<h1>{title}</h1><p>{message}</p><a href="/?lang={locale}">{back}</a></body></html>',
        status_code=status_code,
        headers={"Cache-Control": "private, no-store"},
    )


def _active_source(revision: str | None) -> tuple[Trip, str]:
    """Check source validity and pin requests to the plan displayed in the browser.

    Args:
        revision: Displayed content hash, if supplied.

    Returns:
        Source trip and its matching content hash.

    Raises:
        HTTPException: For missing/malformed source or stale/changing plan.
    """
    try:
        snapshot = config.active_snapshot_dir()
        tracker = PlanRevisionTracker()
        before = tracker.revision(ActivePlan.from_directory(snapshot))
        trip = load_trip(snapshot)
        after = tracker.revision(ActivePlan.from_directory(config.active_snapshot_dir()))
    except (OSError, ValueError, YAMLError) as exc:
        raise HTTPException(503, "PDF source unavailable") from exc
    if (revision is not None and revision != before.revision) or after != before:
        raise HTTPException(409, "Plan updated")
    return trip, before.revision


@router.get("/api/export/pdf/status")
def pdf_status(revision: Revision = None) -> Response:
    """Read per-language preparation state without starting any work.

    Args:
        revision: Displayed plan hash; stale pages cannot enable a wrong download.

    Returns:
        Private JSON readiness for both locales.
    """
    _, current = _active_source(revision)
    status: PdfExportStatus = read_pdf_status(config.PLANS_ROOT, current)
    return Response(
        status.model_dump_json(),
        media_type="application/json",
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/api/export/pdf", response_model=None)
def download_pdf(locale: PdfLocale, revision: Revision = None) -> Response:
    """Serve the prebuilt current guidebook; never invoke or enqueue a renderer.

    Args:
        locale: Explicit interface locale, captured when the user clicks.
        revision: Displayed plan hash; reject stale pages rather than sending old files.

    Returns:
        Native PDF attachment, or a localized unavailability/conflict page.
    """
    try:
        trip, current = _active_source(revision)
    except HTTPException as exc:
        return _export_error(locale, exc.status_code)
    status = read_pdf_status(config.PLANS_ROOT, current)
    if status.locales[locale] != "ready":
        return _export_error(locale)
    return FileResponse(
        pdf_directory(config.PLANS_ROOT, current) / f"{locale}.pdf",
        media_type="application/pdf",
        filename=f"{_slugify(trip.metadata.id)}-guide-{locale}.pdf",
        headers={
            "Cache-Control": "private, no-store",
            "Content-Language": locale,
            "X-Trip-Revision": current,
        },
    )
