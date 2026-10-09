"""Content revisions of the active plan and the live-update event stream.

The browser keeps ``GET /api/events`` (Server-Sent Events) open. On every poll
the server takes a cheap stat signature of the active snapshot directory; once a
changed tree has been quiet for the settle window (so multi-file writes land as
one change) it hashes the content and emits ``event: revision`` if the revision
differs from the last one sent. The revision covers file *content*, not mtimes:
touching a file, or rewriting identical bytes as the route backfill does on
every trip load, never produces an event, so a refetch cannot feed itself.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import signal
import stat
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import yaml

from travel_planner import config

# (relative POSIX path, size, mtime_ns, ctime_ns, inode). ctime and inode catch
# rewrites that preserve size and mtime (cp -p, rsync -t, retargeted symlinks).
FileStat = tuple[str, int, int, int, int]

SSE_HEADERS: Final[dict[str, str]] = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
KEEPALIVE_COMMENT: Final[str] = ": keepalive\n\n"
_EXCLUDED_SUFFIXES: Final[tuple[str, ...]] = (".tmp", ".lock", "~")
_REVISION_SALT: Final[bytes] = b"travel-planner/plan-revision/v1\0"
_NO_PLAN_IDENTITY: Final[str] = "none"


@dataclass(frozen=True)
class ActivePlan:
    """Directory holding the plan the UI shows, and its snapshot name if any."""

    directory: Path
    snapshot: str | None

    @classmethod
    def from_directory(cls, directory: Path) -> ActivePlan:
        """Describe an active snapshot directory returned by the config layer.

        Args:
            directory (Path): Result of :func:`travel_planner.config.active_snapshot_dir`.

        Returns:
            ActivePlan: The plan, named after its snapshot when ``directory``
            lives under ``plans/snapshots/``; unnamed for the legacy
            ``plans/active/`` directory.
        """
        snapshot: str | None = directory.name if directory.parent == config.SNAPSHOTS_DIR else None
        return cls(directory=directory, snapshot=snapshot)

    @property
    def identity(self) -> str:
        """Return the identity hashed into every revision of this plan.

        Returns:
            str: ``snapshot:<name>`` for named snapshots, otherwise
            ``directory:<resolved path>``, so switching plans changes the
            revision even when two plans hold identical bytes.
        """
        if self.snapshot is not None:
            return f"snapshot:{self.snapshot}"
        return f"directory:{os.path.realpath(self.directory)}"


@dataclass(frozen=True)
class PlanRevision:
    """Content revision of the active plan, as reported to the browser."""

    revision: str
    snapshot: str | None

    def to_payload(self) -> dict[str, str | None]:
        """Serialize for JSON responses and event data.

        Returns:
            dict[str, str | None]: ``{"revision": ..., "snapshot": ...}``.
        """
        return {"revision": self.revision, "snapshot": self.snapshot}


@dataclass(frozen=True)
class PlanSignature:
    """Stat-level fingerprint of the active plan; equal means "unchanged"."""

    identity: str
    files: tuple[FileStat, ...]


@dataclass(frozen=True)
class PlanState:
    """A plan signature paired with the content revision computed for it."""

    signature: PlanSignature
    revision: PlanRevision


@dataclass(frozen=True)
class SettleState:
    """Debounce state: the last signature seen and whether it is unsettled."""

    signature: PlanSignature
    changed_at: float
    pending: bool = False

    def observe(
        self, signature: PlanSignature, now: float, settle_seconds: float
    ) -> tuple[SettleState, bool]:
        """Fold in a new observation and report whether a change has settled.

        Args:
            signature (PlanSignature): Signature observed at ``now``.
            now (float): Monotonic timestamp of the observation, in seconds.
            settle_seconds (float): How long a changed tree must stay unchanged
                before it counts as settled.

        Returns:
            tuple[SettleState, bool]: The next state, and True exactly once per
            change, after it has been stable for at least ``settle_seconds``.
        """
        if signature != self.signature:
            return SettleState(signature=signature, changed_at=now, pending=True), False
        if self.pending and now - self.changed_at >= settle_seconds:
            return SettleState(signature=signature, changed_at=self.changed_at), True
        return self, False


def server_shutdown_requested() -> bool:
    """Report whether the hosting uvicorn server has started shutting down.

    uvicorn installs ``Server.handle_exit`` as its SIGTERM/SIGINT handler while
    serving and sets ``should_exit`` on the first signal, but then waits for open
    responses to finish. An event stream never finishes on its own, so without
    this check a ``--reload`` restart or Ctrl-C would wait for the browser to
    leave. Reading the installed handler has no side effects; under any other
    server it reports False and streams end on client disconnect instead.

    Returns:
        bool: True once uvicorn has been asked to exit.
    """
    handler: object = signal.getsignal(signal.SIGTERM)
    server: object = getattr(handler, "__self__", None)
    return getattr(server, "should_exit", False) is True


@dataclass(frozen=True)
class LiveUpdateSettings:
    """Timing knobs for the event stream (tests shrink them)."""

    poll_seconds: float = 0.5
    settle_seconds: float = 0.4
    keepalive_seconds: float = 15.0
    retry_ms: int = 3000
    shutdown_requested: Callable[[], bool] = server_shutdown_requested


def resolve_active_plan() -> ActivePlan | None:
    """Resolve the active plan without raising.

    Returns:
        ActivePlan | None: The active plan, or ``None`` when no plan is
        configured or ``plans/current.yaml`` is unreadable (for example while an
        editor is rewriting it; the settle window absorbs that blip).
    """
    try:
        directory: Path = config.active_snapshot_dir()
    except (OSError, ValueError, yaml.YAMLError):
        return None
    return ActivePlan.from_directory(directory)


def _is_excluded(name: str) -> bool:
    """Tell whether a directory entry is editor/OS noise rather than plan data.

    Args:
        name (str): Base name of a file or directory.

    Returns:
        bool: True for dotfiles/dot-directories (``.DS_Store``, swap files) and
        ``*.tmp``, ``*.lock`` and ``*~`` files.
    """
    return name.startswith(".") or name.endswith(_EXCLUDED_SUFFIXES)


def scan_plan_files(directory: Path) -> tuple[FileStat, ...]:
    """Stat every plan file under ``directory`` without reading it.

    Symlinked files and directories are followed; directory cycles are skipped.
    Entries that vanish mid-scan are left out: the tree is changing, so the
    signature already differs and the settle window waits for the next one.

    Args:
        directory (Path): Root of the active plan.

    Returns:
        tuple[FileStat, ...]: Stats of regular files, sorted by relative path.
        Empty when ``directory`` does not exist.
    """
    stats: list[FileStat] = []
    visited: set[tuple[int, int]] = set()
    pending: list[tuple[str, str]] = [(os.fspath(directory), "")]
    abs_dir: str
    rel_dir: str
    entry: os.DirEntry[str]
    while pending:
        abs_dir, rel_dir = pending.pop()
        try:
            dir_stat: os.stat_result = os.stat(abs_dir)
            if (dir_stat.st_dev, dir_stat.st_ino) in visited:
                continue
            visited.add((dir_stat.st_dev, dir_stat.st_ino))
            with os.scandir(abs_dir) as listing:
                entries: list[os.DirEntry[str]] = list(listing)
        except OSError:
            continue
        for entry in entries:
            if _is_excluded(entry.name):
                continue
            rel_path: str = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            try:
                entry_stat: os.stat_result = entry.stat()
            except OSError:
                continue
            if stat.S_ISDIR(entry_stat.st_mode):
                pending.append((entry.path, rel_path))
            elif stat.S_ISREG(entry_stat.st_mode):
                stats.append(
                    (
                        rel_path,
                        entry_stat.st_size,
                        entry_stat.st_mtime_ns,
                        entry_stat.st_ctime_ns,
                        entry_stat.st_ino,
                    )
                )
    stats.sort()
    return tuple(stats)


def _file_digest(path: str) -> bytes:
    """Hash one file's bytes.

    Args:
        path (str): File to read.

    Returns:
        bytes: SHA-256 digest of the file content.

    Raises:
        OSError: If the file cannot be read.
    """
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").digest()


class PlanRevisionTracker:
    """Compute plan revisions, rehashing only files whose stat changed.

    Thread-safe: request handlers and every open event stream share one tracker
    per app, and hashing runs in worker threads.
    """

    def __init__(self, resolve: Callable[[], ActivePlan | None] = resolve_active_plan) -> None:
        """Create a tracker.

        Args:
            resolve (Callable[[], ActivePlan | None], optional): Finds the active
                plan for :meth:`current_signature` and :meth:`current_state`.
                Defaults to :func:`resolve_active_plan`.
        """
        self._resolve: Callable[[], ActivePlan | None] = resolve
        self._lock: threading.Lock = threading.Lock()
        self._digests: dict[str, tuple[FileStat, bytes]] = {}
        self._last: PlanState | None = None

    def signature(self, plan: ActivePlan | None) -> PlanSignature:
        """Take the cheap stat signature of a plan.

        Args:
            plan (ActivePlan | None): Plan to inspect; ``None`` means no plan.

        Returns:
            PlanSignature: Identity plus per-file stats.
        """
        if plan is None:
            return PlanSignature(identity=_NO_PLAN_IDENTITY, files=())
        return PlanSignature(identity=plan.identity, files=scan_plan_files(plan.directory))

    def state(self, plan: ActivePlan | None) -> PlanState:
        """Return the signature and content revision of a plan.

        Args:
            plan (ActivePlan | None): Plan to inspect; ``None`` means no plan.

        Returns:
            PlanState: Reused as-is when the signature is unchanged since the
            last call, so an idle tree is never re-read.
        """
        signature: PlanSignature = self.signature(plan)
        with self._lock:
            if self._last is not None and self._last.signature == signature:
                return self._last
            revision: str
            complete: bool
            revision, complete = self._hash(plan, signature)
            state: PlanState = PlanState(
                signature=signature,
                revision=PlanRevision(
                    revision=revision, snapshot=plan.snapshot if plan is not None else None
                ),
            )
            # A file that vanished between stat and read means the tree is
            # mid-change; do not let this partial view answer later calls.
            self._last = state if complete else None
            return state

    def revision(self, plan: ActivePlan | None) -> PlanRevision:
        """Return the content revision of a plan.

        Args:
            plan (ActivePlan | None): Plan to inspect; ``None`` means no plan.

        Returns:
            PlanRevision: Revision hash and snapshot name.
        """
        return self.state(plan).revision

    def current_signature(self) -> PlanSignature:
        """Take the stat signature of the currently active plan.

        Returns:
            PlanSignature: See :meth:`signature`.
        """
        return self.signature(self._resolve())

    def current_state(self) -> PlanState:
        """Return the signature and revision of the currently active plan.

        Returns:
            PlanState: See :meth:`state`.
        """
        return self.state(self._resolve())

    def _hash(self, plan: ActivePlan | None, signature: PlanSignature) -> tuple[str, bool]:
        """Hash identity, relative paths and file contents into a revision.

        Must be called with ``self._lock`` held.

        Args:
            plan (ActivePlan | None): Plan being hashed.
            signature (PlanSignature): Its freshly taken signature.

        Returns:
            tuple[str, bool]: Hex revision, and False if a file could not be read.
        """
        digest: hashlib._Hash = hashlib.sha256(_REVISION_SALT)
        digest.update(signature.identity.encode("utf-8") + b"\0")
        if plan is None:
            return digest.hexdigest(), True
        root: str = os.path.abspath(plan.directory)
        fresh: dict[str, tuple[FileStat, bytes]] = {}
        complete: bool = True
        file_stat: FileStat
        file_digest: bytes
        for file_stat in signature.files:
            rel_path: str = file_stat[0]
            path: str = os.path.join(root, *rel_path.split("/"))
            cached: tuple[FileStat, bytes] | None = self._digests.get(path)
            if cached is not None and cached[0] == file_stat:
                file_digest = cached[1]
            else:
                try:
                    file_digest = _file_digest(path)
                except OSError:
                    complete = False
                    continue
            fresh[path] = (file_stat, file_digest)
            digest.update(rel_path.encode("utf-8") + b"\0" + file_digest)
        self._digests = fresh
        return digest.hexdigest(), complete


def format_revision_event(revision: PlanRevision, *, retry_ms: int | None = None) -> str:
    """Encode a revision as one Server-Sent Events message.

    Args:
        revision (PlanRevision): Revision to announce.
        retry_ms (int | None, optional): Reconnect delay hint for the browser,
            sent with the first message of a stream. Defaults to None.

    Returns:
        str: ``event: revision`` message terminated by a blank line.
    """
    data: str = json.dumps(revision.to_payload(), separators=(",", ":"))
    retry: str = f"retry: {retry_ms}\n" if retry_ms is not None else ""
    return f"{retry}event: revision\ndata: {data}\n\n"


async def revision_event_stream(
    tracker: PlanRevisionTracker,
    settings: LiveUpdateSettings,
    is_disconnected: Callable[[], Awaitable[bool]],
) -> AsyncIterator[str]:
    """Yield SSE messages: the current revision now, then one per settled change.

    Filesystem work runs in worker threads so the event loop never blocks. The
    stream ends when the client disconnects or the server starts shutting down;
    otherwise a keepalive comment goes out after ``keepalive_seconds`` of
    silence so idle proxies keep the connection open.

    Args:
        tracker (PlanRevisionTracker): Shared revision tracker of the app.
        settings (LiveUpdateSettings): Poll, settle and keepalive timing.
        is_disconnected (Callable[[], Awaitable[bool]]): Reports whether the
            client has gone away (``Request.is_disconnected``).

    Yields:
        str: Complete SSE messages and keepalive comments.
    """
    state: PlanState = await asyncio.to_thread(tracker.current_state)
    sent: PlanRevision = state.revision
    yield format_revision_event(sent, retry_ms=settings.retry_ms)
    settle: SettleState = SettleState(signature=state.signature, changed_at=time.monotonic())
    last_write: float = time.monotonic()
    while True:
        await asyncio.sleep(settings.poll_seconds)
        if settings.shutdown_requested() or await is_disconnected():
            return
        now: float = time.monotonic()
        signature: PlanSignature = await asyncio.to_thread(tracker.current_signature)
        settled: bool
        settle, settled = settle.observe(signature, now, settings.settle_seconds)
        if settled:
            state = await asyncio.to_thread(tracker.current_state)
            settle = SettleState(signature=state.signature, changed_at=now)
            if state.revision != sent:
                sent = state.revision
                yield format_revision_event(sent)
                last_write = now
                continue
        if now - last_write >= settings.keepalive_seconds:
            yield KEEPALIVE_COMMENT
            last_write = now
