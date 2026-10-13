"""Tailnet identity gate: allowlist parsing and enforcement on API, UI and events."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from tests.unit.asgi_stream import StreamingCall, open_stream
from tests.unit.plan_fixtures import PlanWorkspace
from travel_planner.config import Settings
from travel_planner.identity_gate import (
    TAILSCALE_LOGIN_HEADER,
    TailscaleIdentityGate,
    parse_login_allowlist,
)
from travel_planner.live_updates import LiveUpdateSettings
from travel_planner.server import create_app

TRAVELER: str = "traveler@example.com"
UI_MARKER: str = "<h1>planner ui</h1>"
GATED_GET_PATHS: tuple[str, ...] = ("/api/health", "/api/trip/revision", "/", "/index.html")
QUIET_STREAM: LiveUpdateSettings = LiveUpdateSettings(
    poll_seconds=0.02,
    settle_seconds=0.1,
    keepalive_seconds=60.0,
    retry_ms=1000,
    shutdown_requested=lambda: False,
)

Headers = Sequence[tuple[str, str]]
REJECTED_HEADERS: dict[str, Headers] = {
    "missing": (),
    "empty": ((TAILSCALE_LOGIN_HEADER, "  "),),
    "other user": ((TAILSCALE_LOGIN_HEADER, "someone.else@example.com"),),
    "lookalike": ((TAILSCALE_LOGIN_HEADER, f"{TRAVELER}.evil.example"),),
    "duplicated": (
        (TAILSCALE_LOGIN_HEADER, TRAVELER),
        (TAILSCALE_LOGIN_HEADER, "robot@example.com"),
    ),
}


def gated_app(workspace: PlanWorkspace, logins: frozenset[str]) -> FastAPI:
    """Build an app serving a tiny UI build, gated by ``logins``.

    Args:
        workspace (PlanWorkspace): Plans tree (the app reads it via the working directory).
        logins (frozenset[str]): Allowlist; empty disables the gate.

    Returns:
        FastAPI: The app.
    """
    dist: Path = workspace.root / "dist"
    dist.mkdir(exist_ok=True)
    (dist / "index.html").write_text(UI_MARKER, encoding="utf-8")
    return create_app(allowed_logins=logins, frontend_dir=dist, live_settings=QUIET_STREAM)


def test_allowlist_parsing_normalizes_case_whitespace_and_blanks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Split on commas, trim, lower-case and drop blank entries.

    Args:
        monkeypatch (pytest.MonkeyPatch): Fixture for the environment.
        tmp_path (Path): Working directory without a ``.env``.
    """
    assert parse_login_allowlist(" Traveler@Example.COM , ,b@x ") == frozenset({TRAVELER, "b@x"})
    assert parse_login_allowlist(["a@x", "B@x, c@x", " "]) == frozenset({"a@x", "b@x", "c@x"})
    assert parse_login_allowlist(" , ") == frozenset()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TRAVEL_PLANNER_ALLOWED_TAILSCALE_LOGINS", raising=False)
    assert Settings().allowed_tailscale_logins == frozenset()
    monkeypatch.setenv("TRAVEL_PLANNER_ALLOWED_TAILSCALE_LOGINS", f" {TRAVELER.upper()} ,")
    assert Settings().allowed_tailscale_logins == frozenset({TRAVELER})


@pytest.mark.parametrize("path", GATED_GET_PATHS)
def test_unset_gate_changes_nothing(plan_workspace: PlanWorkspace, path: str) -> None:
    """Serve API and UI to header-less requests when no allowlist is configured.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
        path (str): Path to request.
    """
    client: TestClient = TestClient(gated_app(plan_workspace, frozenset()))
    assert client.get(path).status_code == 200


def test_module_app_reads_the_allowlist_from_the_environment(
    plan_workspace: PlanWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gate the default app when only the environment variable is set.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
        monkeypatch (pytest.MonkeyPatch): Fixture for the environment.
    """
    monkeypatch.setenv("TRAVEL_PLANNER_ALLOWED_TAILSCALE_LOGINS", TRAVELER)
    client: TestClient = TestClient(create_app())
    assert client.get("/api/health").status_code == 403
    assert client.get("/api/health", headers={TAILSCALE_LOGIN_HEADER: TRAVELER}).status_code == 200


@pytest.mark.parametrize("path", GATED_GET_PATHS)
@pytest.mark.parametrize("login", [TRAVELER, " Traveler@Example.COM "])
def test_allowlisted_login_reaches_api_and_ui(
    plan_workspace: PlanWorkspace, path: str, login: str
) -> None:
    """Admit the allowlisted login regardless of case or padding.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
        path (str): Path to request.
        login (str): Header value sent by ``tailscale serve``.
    """
    client: TestClient = TestClient(gated_app(plan_workspace, frozenset({TRAVELER})))
    assert client.get(path, headers={TAILSCALE_LOGIN_HEADER: login}).status_code == 200


@pytest.mark.parametrize("path", GATED_GET_PATHS)
@pytest.mark.parametrize("headers", REJECTED_HEADERS.values(), ids=REJECTED_HEADERS.keys())
def test_other_identities_are_rejected_everywhere(
    plan_workspace: PlanWorkspace, path: str, headers: Headers
) -> None:
    """Reject requests without exactly one allowlisted login with a plain 403.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
        path (str): Path to request.
        headers (Headers): Request headers to send.
    """
    client: TestClient = TestClient(gated_app(plan_workspace, frozenset({TRAVELER})))
    response: httpx.Response = client.get(path, headers=list(headers))
    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/plain")
    assert UI_MARKER not in response.text
    assert "revision" not in response.text


def test_rejected_identity_cannot_switch_snapshots(plan_workspace: PlanWorkspace) -> None:
    """Reject state-changing requests before they reach the route.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    plan_workspace.snapshot("beta").mkdir(parents=True)
    client: TestClient = TestClient(gated_app(plan_workspace, frozenset({TRAVELER})))
    response: httpx.Response = client.post(
        "/api/snapshots/load/beta", headers={TAILSCALE_LOGIN_HEADER: "robot@example.com"}
    )
    assert response.status_code == 403
    current: str = (plan_workspace.plans / "current.yaml").read_text(encoding="utf-8")
    assert current == "snapshot: alpha\n"


async def test_allowlisted_login_receives_the_event_stream(
    plan_workspace: PlanWorkspace,
) -> None:
    """Open ``/api/events`` for the allowlisted login.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    app: FastAPI = gated_app(plan_workspace, frozenset({TRAVELER}))
    call: StreamingCall = await open_stream(
        app, "/api/events", ((TAILSCALE_LOGIN_HEADER, TRAVELER),)
    )
    try:
        assert call.status == 200
        assert (await call.next_message()).event == "revision"
    finally:
        await call.close()


async def test_unset_gate_serves_the_event_stream(plan_workspace: PlanWorkspace) -> None:
    """Open ``/api/events`` without any header when no allowlist is configured.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
    """
    call: StreamingCall = await open_stream(gated_app(plan_workspace, frozenset()), "/api/events")
    try:
        assert call.status == 200
        assert (await call.next_message()).event == "revision"
    finally:
        await call.close()


@pytest.mark.parametrize("headers", REJECTED_HEADERS.values(), ids=REJECTED_HEADERS.keys())
async def test_other_identities_cannot_open_the_event_stream(
    plan_workspace: PlanWorkspace, headers: Headers
) -> None:
    """Answer ``/api/events`` with a finished 403 instead of a stream.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active.
        headers (Headers): Request headers to send.
    """
    call: StreamingCall = await open_stream(
        gated_app(plan_workspace, frozenset({TRAVELER})), "/api/events", headers
    )
    try:
        assert call.status == 403
        body: bytes | None = await call.next_chunk()
        assert body is not None
        assert body.startswith(b"403 Forbidden")
        assert await call.next_chunk() is None
    finally:
        await call.close()


async def test_gate_closes_unauthorized_websockets_and_passes_lifespan() -> None:
    """Close WebSocket handshakes from other identities; pass the rest through."""
    reached: list[str] = []

    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        """Record which connections reach the wrapped app.

        Args:
            scope (Scope): ASGI scope.
            receive (Receive): ASGI receive channel.
            send (Send): ASGI send channel.
        """
        reached.append(scope["type"])

    sent: list[Message] = []

    async def receive() -> Message:
        """Supply the WebSocket connect message.

        Returns:
            Message: ``websocket.connect``.
        """
        return {"type": "websocket.connect"}

    async def send(message: Message) -> None:
        """Collect messages from the gate.

        Args:
            message (Message): ASGI message.
        """
        sent.append(message)

    gate: TailscaleIdentityGate = TailscaleIdentityGate(inner, [TRAVELER])
    robot: Scope = {
        "type": "websocket",
        "path": "/ws",
        "headers": [(b"tailscale-user-login", b"robot@example.com")],
    }
    await gate(robot, receive, send)
    assert sent == [{"type": "websocket.close", "code": 1008}]
    assert reached == []
    await gate({**robot, "headers": [(b"tailscale-user-login", TRAVELER.encode())]}, receive, send)
    await gate({"type": "lifespan"}, receive, send)
    assert reached == ["websocket", "lifespan"]
