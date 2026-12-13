"""Prebuilt, revision-specific guidebooks published at the end of plan activation."""

from __future__ import annotations

import fcntl
import os
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from travel_planner.config import Settings, detect_map_provider
from travel_planner.exporters.locale import PdfLocale
from travel_planner.exporters.pdf import export_pdf
from travel_planner.live_updates import ActivePlan, PlanRevisionTracker
from travel_planner.storage import _dump_json, load_trip, write_trip
from travel_planner.street_view import forget_preview_cache

# Bump when the guidebook format changes without a source-plan revision change.
PDF_FORMAT_VERSION = "v1"
PDF_LOCALES: tuple[PdfLocale, ...] = ("zh", "en")
PdfState = Literal["missing", "preparing", "ready", "failed", "network_disabled"]


def _initial_locales() -> dict[PdfLocale, PdfState]:
    """Create missing readiness entries for both supported PDF languages.

    Returns:
        Independent per-revision locale state dictionary.
    """
    return {"zh": "missing", "en": "missing"}


class PdfExportStatus(BaseModel):
    """Availability of each language for exactly one browser content revision."""

    revision: str
    locales: dict[PdfLocale, PdfState] = Field(default_factory=_initial_locales)


def pdf_directory(plans_root: Path, revision: str) -> Path:
    """Locate persistent exports outside the hashed source snapshot.

    Args:
        plans_root: Workspace plans directory.
        revision: Browser content hash, never an arbitrary path.

    Returns:
        Directory containing only this revision's guidebooks and status.

    Raises:
        ValueError: If the revision is not a SHA-256 hex digest.
    """
    if len(revision) != 64 or any(char not in "0123456789abcdef" for char in revision):
        raise ValueError("Invalid plan revision")
    return plans_root / "exports" / "pdf" / PDF_FORMAT_VERSION / revision


def read_pdf_status(plans_root: Path, revision: str) -> PdfExportStatus:
    """Read readiness without generating, scheduling, or modifying anything.

    Args:
        plans_root: Workspace plans directory.
        revision: Requested content hash.

    Returns:
        Sanitized status; absent or incomplete files are never advertised as ready.
    """
    directory = pdf_directory(plans_root, revision)
    try:
        status = PdfExportStatus.model_validate_json((directory / "status.json").read_text())
        if status.revision != revision:
            return PdfExportStatus(revision=revision)
    except (OSError, ValueError, ValidationError):
        return PdfExportStatus(revision=revision)
    running = _preparation_running(directory) if "preparing" in status.locales.values() else False
    for locale in PDF_LOCALES:
        state = status.locales.setdefault(locale, "missing")
        if state == "preparing" and not running:
            status.locales[locale] = "failed"
        if state == "ready":
            try:
                if (directory / f"{locale}.pdf").stat().st_size == 0:
                    status.locales[locale] = "missing"
            except OSError:
                status.locales[locale] = "missing"
    return status


def _preparation_running(directory: Path) -> bool:
    """Detect abandoned preparation without changing or locking out the producer.

    Args:
        directory: Revision-specific export directory.

    Returns:
        True while another descriptor holds the cross-process preparation lock.
    """
    try:
        with (directory / ".prepare.lock").open("r") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(lock, fcntl.LOCK_UN)
    except OSError:
        return False
    return False


def prepare_pdf_exports(
    plan: ActivePlan,
    *,
    plans_root: Path,
    settings: Settings,
    web_root: Path,
    allow_network: bool,
    force: bool = False,
) -> PdfExportStatus:
    """Complete both guidebooks before the final workflow call returns.

    Freeze source between matching hash observations. Serialize same-revision
    builders across processes; publish complete PDFs by atomic rename. A retry
    reuses ready languages and rebuilds only missing/failed ones. Download routes
    never call this function. Offline policy renders without provider maps or photos.

    Args:
        plan: Published snapshot with its browser identity.
        plans_root: Workspace plans directory, outside the source snapshot.
        settings: Server-owned provider credentials.
        web_root: Existing web renderer and templates.
        allow_network: Server-owner policy, not a client-controlled permission.
        force: Rebuild existing PDFs for the same plan revision.

    Returns:
        Per-language success/failure, without raw provider errors or secrets.

    Raises:
        ValueError: If the source changes while it is being frozen.
        OSError: If the source or export storage cannot be read or written.
    """
    tracker = PlanRevisionTracker()
    revision = tracker.revision(plan).revision
    trip = load_trip(plan.directory)
    if tracker.revision(plan).revision != revision:
        raise ValueError("Plan changed while preparing PDFs")
    # Static Amap tiles do not need a browser-domain whitelist. Keep network
    # access opt-in and let the exporter fill gaps with the local route diagram.
    provider = (
        "amap"
        if allow_network and settings.AMAP_SERVICE_KEY
        else detect_map_provider(trip.metadata.primary_destination, trip.metadata.timezone_default)
    )
    directory = pdf_directory(plans_root, revision)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / ".prepare.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        status = read_pdf_status(plans_root, revision)
        needed = [locale for locale in PDF_LOCALES if force or status.locales[locale] != "ready"]
        for locale in needed:
            status.locales[locale] = "preparing"
        _dump_json(directory / "status.json", status.model_dump(mode="json"))
        if not needed:
            return status
        with tempfile.TemporaryDirectory(prefix=".prepare-", dir=directory) as temporary:
            root = Path(temporary)
            pinned = root / "snapshot"
            write_trip(trip, pinned)
            for locale in needed:
                cache = root / locale / "cache"
                try:
                    result = export_pdf(
                        pinned,
                        settings=settings
                        if allow_network
                        else Settings(
                            _env_file=None,
                            GOOGLE_MAPS_API_KEY="",
                            AMAP_SERVICE_KEY="",
                            AMAP_JS_KEY="",
                            BAIDU_MAPS_AK="",
                        ),
                        locale=locale,
                        map_provider=provider,
                        export_root=root / locale / "output",
                        cache_root=cache,
                        web_root=web_root,
                    )
                    with result.pdf_path.open("rb") as rendered:
                        if rendered.read(5) != b"%PDF-":
                            raise ValueError("Renderer did not produce a PDF")
                    result.pdf_path.chmod(0o600)
                    os.replace(result.pdf_path, directory / f"{locale}.pdf")
                    status.locales[locale] = "ready"
                except Exception:  # noqa: BLE001 - never persist key-bearing provider errors
                    status.locales[locale] = "failed"
                finally:
                    forget_preview_cache(cache / "location_preview.json")
                _dump_json(directory / "status.json", status.model_dump(mode="json"))
        return status
