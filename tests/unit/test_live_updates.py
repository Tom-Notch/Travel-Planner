"""Plan revisions, the revision fields of ``/api/trip``, and the ``/api/events`` stream."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
from collections.abc import Callable
from pathlib import Path
from types import FrameType
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.unit.asgi_stream import SseMessage, StreamingCall, open_stream
from tests.unit.plan_fixtures import PlanWorkspace, write_plan
from travel_planner import live_updates
from travel_planner.live_updates import (
    LiveUpdateSettings,
    PlanRevision,
    PlanRevisionTracker,
    PlanSignature,
    SettleState,
    server_shutdown_requested,
)
from travel_planner.server import create_app

DAY_FILE: str = "days/2026-10-10.yaml"
HEX_DIGITS: frozenset[str] = frozenset("0123456789abcdef")


def current_revision() -> PlanRevision:
    """Compute the active plan's revision with a fresh tracker.

    Returns:
        PlanRevision: Revision of the active plan right now.
    """
    return PlanRevisionTracker().current_state().revision


def edit_day(workspace: PlanWorkspace, title: str, snapshot: str = "alpha") -> None:
    """Rewrite the single day file of a snapshot with a new title.

    Args:
        workspace (PlanWorkspace): Plans tree.
        title (str): New day title (distinct titles give distinct content).
        snapshot (str, optional): Snapshot to edit. Defaults to "alpha".
    """
    path: Path = workspace.snapshot(snapshot) / DAY_FILE
    lines: list[str] = path.read_text(encoding="utf-8").splitlines()
    edited: list[str] = [f"title: {title}" if line.startswith("title:") else line for line in lines]
    path.write_text("\n".join(edited) + "\n", encoding="utf-8")


def streaming_app(workspace: PlanWorkspace, settings: LiveUpdateSettings | None = None) -> FastAPI:
    """Build an ungated app with fast event-stream timing.

    Args:
        workspace (PlanWorkspace): Plans tree the app reads (via the working directory).
        settings (LiveUpdateSettings | None, optional): Stream timing. Defaults to
            None, meaning :func:`stream_settings` defaults.

    Returns:
        FastAPI: The app.
    """
    return create_app(
        allowed_logins=frozenset(),
        frontend_dir=workspace.root / "no-ui",
        live_settings=settings or stream_settings(),
    )


def stream_settings(
    *,
    settle_seconds: float = 0.15,
    keepalive_seconds: float = 60.0,
    shutdown_requested: Callable[[], bool] = lambda: False,
) -> LiveUpdateSettings:
    """Build fast stream timing for a test.

    Args:
        settle_seconds (float, optional): Quiet period before an event. Defaults to 0.15.
        keepalive_seconds (float, optional): Keepalive interval. Defaults to 60.0.
        shutdown_requested (Callable[[], bool], optional): Shutdown probe.
            Defaults to never shutting down.

    Returns:
        LiveUpdateSettings: Settings polling every 20 ms.
    """
    return LiveUpdateSettings(
        poll_seconds=0.02,
        settle_seconds=settle_seconds,
        keepalive_seconds=keepalive_seconds,
        retry_ms=1000,
        shutdown_requested=shutdown_requested,
    )


def revision_of(message: SseMessage) -> PlanRevision:
    """Decode the data of a ``revision`` event.

    Args:
        message (SseMessage): Parsed event.

    Returns:
        PlanRevision: The announced revision.
    """
    assert message.event == "revision"
    assert message.data is not None
    payload: dict[str, str | None] = json.loads(message.data)
    revision: str | None = payload["revision"]
    assert revision is not None
    return PlanRevision(revision=revision, snapshot=payload["snapshot"])


def test_revision_is_stable_for_an_untouched_plan(plan_workspace: PlanWorkspace) -> None:
    """Report the same named revision on repeated reads of an idle plan.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    tracker: PlanRevisionTracker = PlanRevisionTracker()
    first: PlanRevision = tracker.current_state().revision
    assert first == tracker.current_state().revision
    assert first == current_revision()
    assert first.snapshot == "alpha"
    assert len(first.revision) == 64
    assert set(first.revision) <= HEX_DIGITS


def test_revision_changes_when_plan_content_changes(plan_workspace: PlanWorkspace) -> None:
    """Change the revision when a day file's content changes.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    tracker: PlanRevisionTracker = PlanRevisionTracker()
    before: PlanRevision = tracker.current_state().revision
    edit_day(plan_workspace, "Day one, revised")
    after: PlanRevision = tracker.current_state().revision
    assert after.revision != before.revision
    assert after.snapshot == "alpha"


def test_touch_and_identical_rewrite_keep_the_revision(plan_workspace: PlanWorkspace) -> None:
    """Keep the revision when files are touched or rewritten with the same bytes.

    This is what the route backfill does to ``route_cache.json`` on every trip
    load; reporting it as a change would make each refetch trigger another.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    tracker: PlanRevisionTracker = PlanRevisionTracker()
    signature_before: PlanSignature = tracker.current_signature()
    before: PlanRevision = tracker.current_state().revision
    snapshot: Path = plan_workspace.snapshot("alpha")
    later: int = (snapshot / "trip.yaml").stat().st_mtime_ns + 5_000_000_000
    os.utime(snapshot / "trip.yaml", ns=(later, later))
    cache: Path = snapshot / "route_cache.json"
    cache.write_bytes(cache.read_bytes())
    assert tracker.current_signature() != signature_before
    assert tracker.current_state().revision == before


def test_switching_snapshot_changes_revision_and_name(plan_workspace: PlanWorkspace) -> None:
    """Change revision and snapshot name on a switch, even to identical content.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    shutil.copytree(plan_workspace.snapshot("alpha"), plan_workspace.snapshot("beta"))
    tracker: PlanRevisionTracker = PlanRevisionTracker()
    alpha: PlanRevision = tracker.current_state().revision
    plan_workspace.activate("beta")
    beta: PlanRevision = tracker.current_state().revision
    assert beta.snapshot == "beta"
    assert beta.revision != alpha.revision
    plan_workspace.activate("alpha")
    assert tracker.current_state().revision == alpha


def test_legacy_active_directory_is_tracked(plan_workspace: PlanWorkspace) -> None:
    """Track ``plans/active/`` (no snapshot name) when no current.yaml exists.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    (plan_workspace.plans / "current.yaml").unlink()
    write_plan(plan_workspace.plans / "active")
    tracker: PlanRevisionTracker = PlanRevisionTracker()
    before: PlanRevision = tracker.current_state().revision
    assert before.snapshot is None
    legacy_day: Path = plan_workspace.plans / "active" / DAY_FILE
    legacy_day.write_text(legacy_day.read_text(encoding="utf-8") + "notes: edited\n", "utf-8")
    after: PlanRevision = tracker.current_state().revision
    assert after.snapshot is None
    assert after.revision != before.revision


def test_missing_plan_has_a_stable_revision(plan_workspace: PlanWorkspace) -> None:
    """Report a stable, unnamed revision when no plan is configured.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    shutil.rmtree(plan_workspace.plans)
    tracker: PlanRevisionTracker = PlanRevisionTracker()
    nothing: PlanRevision = tracker.current_state().revision
    assert nothing.snapshot is None
    assert nothing == current_revision()


def test_editor_and_os_noise_is_ignored(plan_workspace: PlanWorkspace) -> None:
    """Ignore dotfiles, dot-directories and temp, lock and backup files.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    tracker: PlanRevisionTracker = PlanRevisionTracker()
    before: PlanRevision = tracker.current_state().revision
    snapshot: Path = plan_workspace.snapshot("alpha")
    (snapshot / ".DS_Store").write_bytes(b"\0\1")
    (snapshot / "days" / ".2026-10-10.yaml.swp").write_bytes(b"swap")
    (snapshot / "days" / "2026-10-11.yaml.tmp").write_text("partial", encoding="utf-8")
    (snapshot / "trip.yaml.lock").write_text("pid", encoding="utf-8")
    (snapshot / "trip.yaml~").write_text("backup", encoding="utf-8")
    (snapshot / ".git").mkdir()
    (snapshot / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    assert tracker.current_state().revision == before


def test_unchanged_files_are_not_rehashed(
    plan_workspace: PlanWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read only files whose stat changed; an idle tree is never re-read.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
        monkeypatch (pytest.MonkeyPatch): Fixture for counting file reads.
    """
    reads: list[str] = []
    real_digest: Callable[[str], bytes] = live_updates._file_digest

    def counting_digest(path: str) -> bytes:
        """Record and delegate one file hash.

        Args:
            path (str): File being hashed.

        Returns:
            bytes: Its digest.
        """
        reads.append(Path(path).name)
        return real_digest(path)

    monkeypatch.setattr(live_updates, "_file_digest", counting_digest)
    tracker: PlanRevisionTracker = PlanRevisionTracker()
    tracker.current_state()
    assert sorted(reads) == ["2026-10-10.yaml", "museum.json", "route_cache.json", "trip.yaml"]
    reads.clear()
    tracker.current_state()
    assert reads == []
    edit_day(plan_workspace, "Only this file changed")
    tracker.current_state()
    assert reads == ["2026-10-10.yaml"]


def test_settle_state_waits_for_a_quiet_period() -> None:
    """Report a change once, only after the tree stopped changing for the window."""
    a: PlanSignature = PlanSignature(identity="snapshot:alpha", files=(("a", 1, 1, 1, 1),))
    b: PlanSignature = PlanSignature(identity="snapshot:alpha", files=(("a", 2, 2, 2, 1),))
    c: PlanSignature = PlanSignature(identity="snapshot:alpha", files=(("a", 3, 3, 3, 1),))
    state: SettleState = SettleState(signature=a, changed_at=0.0)
    settled: bool
    state, settled = state.observe(a, 1.0, 0.5)
    assert not settled
    state, settled = state.observe(b, 1.25, 0.5)
    assert not settled
    state, settled = state.observe(c, 1.5, 0.5)
    assert not settled
    state, settled = state.observe(c, 1.75, 0.5)
    assert not settled
    state, settled = state.observe(c, 2.0, 0.5)
    assert settled
    state, settled = state.observe(c, 3.0, 0.5)
    assert not settled


def test_trip_payload_carries_the_revision(plan_workspace: PlanWorkspace) -> None:
    """Report in ``/api/trip`` the same revision ``/api/trip/revision`` serves.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    client: TestClient = TestClient(streaming_app(plan_workspace))
    trip_response: httpx.Response = client.get("/api/trip")
    assert trip_response.status_code == 200
    body: dict[str, Any] = trip_response.json()
    assert body["trip"]["metadata"]["id"] == "fixture-trip"
    assert body["snapshot"] == "alpha"
    assert client.get("/api/trip/revision").json() == {
        "revision": body["revision"],
        "snapshot": "alpha",
    }


def test_revision_endpoint_never_backfills(
    plan_workspace: PlanWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Serve ``/api/trip/revision`` from stat + hash alone, without route backfill.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
        monkeypatch (pytest.MonkeyPatch): Fixture for spying on the backfill.
    """
    calls: list[Path] = []

    def spy_backfill(snapshot_dir: Path) -> tuple[int, int]:
        """Record a backfill call.

        Args:
            snapshot_dir (Path): Snapshot the server asked to backfill.

        Returns:
            tuple[int, int]: Nothing filled, nothing skipped.
        """
        calls.append(snapshot_dir)
        return (0, 0)

    monkeypatch.setattr("travel_planner.polyline_backfill.auto_backfill", spy_backfill)
    client: TestClient = TestClient(streaming_app(plan_workspace))
    assert client.get("/api/trip/revision").json()["revision"] == current_revision().revision
    assert calls == []
    client.get("/api/trip")
    assert len(calls) == 1


async def test_event_stream_sends_the_current_revision_on_connect(
    plan_workspace: PlanWorkspace,
) -> None:
    """Open with SSE headers, a retry hint, and the current revision.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    call: StreamingCall = await open_stream(streaming_app(plan_workspace), "/api/events")
    try:
        assert call.status == 200
        assert call.headers["content-type"].startswith("text/event-stream")
        assert call.headers["cache-control"] == "no-cache"
        assert call.headers["x-accel-buffering"] == "no"
        first: SseMessage = await call.next_message()
        assert first.retry == 1000
        assert revision_of(first) == current_revision()
    finally:
        await call.close()


async def test_event_stream_announces_edits_but_not_identical_rewrites(
    plan_workspace: PlanWorkspace,
) -> None:
    """Stay quiet for touch/identical rewrites, then announce a real edit.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    call: StreamingCall = await open_stream(streaming_app(plan_workspace), "/api/events")
    try:
        initial: PlanRevision = revision_of(await call.next_message())
        cache: Path = plan_workspace.snapshot("alpha") / "route_cache.json"
        cache.write_bytes(cache.read_bytes())
        os.utime(plan_workspace.snapshot("alpha") / "trip.yaml")
        assert await call.events_within(0.6) == []
        edit_day(plan_workspace, "Edited while streaming")
        changed: PlanRevision = revision_of(await call.next_event())
        assert changed.revision != initial.revision
        assert changed == current_revision()
    finally:
        await call.close()


async def test_event_stream_announces_a_snapshot_switch(plan_workspace: PlanWorkspace) -> None:
    """Announce the new snapshot name when ``plans/current.yaml`` switches plans.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    write_plan(plan_workspace.snapshot("beta"), day_title="Beta day")
    call: StreamingCall = await open_stream(streaming_app(plan_workspace), "/api/events")
    try:
        assert revision_of(await call.next_message()).snapshot == "alpha"
        plan_workspace.activate("beta")
        switched: PlanRevision = revision_of(await call.next_event())
        assert switched.snapshot == "beta"
        assert switched == current_revision()
    finally:
        await call.close()


async def test_event_stream_debounces_multi_file_writes(plan_workspace: PlanWorkspace) -> None:
    """Emit one event for a burst of writes, once the burst has settled.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    app: FastAPI = streaming_app(plan_workspace, stream_settings(settle_seconds=0.3))
    call: StreamingCall = await open_stream(app, "/api/events")
    place: Path = plan_workspace.snapshot("alpha") / "places" / "museum.json"
    try:
        initial: PlanRevision = revision_of(await call.next_message())
        step: int
        for step in range(12):
            edit_day(plan_workspace, f"Burst step {step}")
            place.write_text(json.dumps({"id": "museum", "name": f"Museum {step}"}), "utf-8")
            assert await call.events_within(0.03) == []
        settled: list[SseMessage] = await call.events_within(1.5)
        assert len(settled) == 1
        final: PlanRevision = revision_of(settled[0])
        assert final != initial
        assert final == current_revision()
    finally:
        await call.close()


async def test_event_stream_sends_keepalive_comments(plan_workspace: PlanWorkspace) -> None:
    """Send a keepalive comment after a quiet keepalive interval.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    app: FastAPI = streaming_app(plan_workspace, stream_settings(keepalive_seconds=0.1))
    call: StreamingCall = await open_stream(app, "/api/events")
    try:
        await call.next_message()
        keepalive: SseMessage = await call.next_message(timeout=2.0)
        assert keepalive.comment == "keepalive"
        assert keepalive.event is None
    finally:
        await call.close()


@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
async def test_event_stream_stops_when_the_client_disconnects(
    plan_workspace: PlanWorkspace, spec_version: str
) -> None:
    """Finish the response promptly after a client disconnect.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
        spec_version (str): ASGI spec version (2.4 relies on the stream's own check).
    """
    call: StreamingCall = await open_stream(
        streaming_app(plan_workspace), "/api/events", spec_version=spec_version
    )
    await call.next_message()
    await call.close(timeout=2.0)
    assert call.task.done()
    assert call.task.exception() is None


async def test_event_stream_ends_when_the_server_shuts_down(
    plan_workspace: PlanWorkspace,
) -> None:
    """End the stream (so graceful shutdown can finish) once shutdown starts.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    shutting_down: list[bool] = [False]
    app: FastAPI = streaming_app(
        plan_workspace, stream_settings(shutdown_requested=lambda: shutting_down[0])
    )
    call: StreamingCall = await open_stream(app, "/api/events")
    try:
        await call.next_message()
        shutting_down[0] = True
        assert await call.next_chunk(timeout=2.0) is None
        await asyncio.wait_for(call.task, 2.0)
    finally:
        await call.close()


class _FakeUvicornServer:
    """Stand-in for ``uvicorn.Server`` whose bound handler owns the exit flag."""

    def __init__(self) -> None:
        """Start in the serving state."""
        self.should_exit: bool = False

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        """Mimic uvicorn's signal handler.

        Args:
            sig (int): Signal number.
            frame (FrameType | None): Interrupted frame.
        """
        self.should_exit = True


def test_shutdown_detection_reads_the_installed_uvicorn_handler() -> None:
    """Follow ``should_exit`` of the server whose handler owns SIGTERM."""
    fake: _FakeUvicornServer = _FakeUvicornServer()
    previous: Callable[[int, FrameType | None], Any] | int | signal.Handlers | None = (
        signal.getsignal(signal.SIGTERM)
    )
    signal.signal(signal.SIGTERM, fake.handle_exit)
    try:
        assert server_shutdown_requested() is False
        fake.should_exit = True
        assert server_shutdown_requested() is True
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert server_shutdown_requested() is False
