"""``travel-planner serve`` options and the identity-gate startup self-test."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from typer.testing import CliRunner, Result

from tests.unit.plan_fixtures import PlanWorkspace
from travel_planner import cli
from travel_planner.identity_gate import TAILSCALE_LOGIN_HEADER

TRAVELER: str = "traveler@example.com"
ALLOWLIST_ENV: str = "TRAVEL_PLANNER_ALLOWED_TAILSCALE_LOGINS"


@dataclass
class UvicornRecorder:
    """Captures ``uvicorn.run`` calls instead of binding a port."""

    calls: list[tuple[object, dict[str, object]]] = field(default_factory=list)

    def run(self, app: object, **kwargs: object) -> None:
        """Record one call.

        Args:
            app (object): Import path or ASGI app.
            **kwargs (object): uvicorn options.
        """
        self.calls.append((app, kwargs))

    @property
    def app(self) -> object:
        """Return what the single recorded call would have served.

        Returns:
            object: Import path or ASGI app.
        """
        assert len(self.calls) == 1
        return self.calls[0][0]

    @property
    def options(self) -> dict[str, object]:
        """Return the options of the single recorded call.

        Returns:
            dict[str, object]: Keyword arguments passed to ``uvicorn.run``.
        """
        assert len(self.calls) == 1
        return self.calls[0][1]


@pytest.fixture
def uvicorn_run(plan_workspace: PlanWorkspace, monkeypatch: pytest.MonkeyPatch) -> UvicornRecorder:
    """Stub out uvicorn, dotenv loading and the route preflight of ``serve``.

    Args:
        plan_workspace (PlanWorkspace): Plans tree with ``alpha`` active (also the cwd).
        monkeypatch (pytest.MonkeyPatch): Fixture for the stubs.

    Returns:
        UvicornRecorder: Collects what ``serve`` would have run.
    """
    recorder: UvicornRecorder = UvicornRecorder()
    snapshot: Path = plan_workspace.snapshot("alpha")
    monkeypatch.setattr("uvicorn.run", recorder.run)
    monkeypatch.setattr(cli, "_load_legacy_dotenv", lambda: None)
    monkeypatch.setattr(cli, "active_snapshot_dir", lambda: snapshot)
    monkeypatch.setattr("travel_planner.polyline_backfill.auto_backfill", lambda _dir: (0, 0))
    monkeypatch.setattr(cli, "_stitch_connections", lambda _dir: None)
    monkeypatch.setattr(cli, "_enforce_route_guarantee", lambda _dir: None)
    return recorder


def invoke(*args: str) -> Result:
    """Run ``travel-planner serve`` with arguments.

    Args:
        *args (str): Options after ``serve``.

    Returns:
        Result: Exit code and output.
    """
    return CliRunner().invoke(cli.app, ["serve", *args])


def flat(result: Result) -> str:
    """Collapse output whitespace so wrapped console lines can be matched.

    Args:
        result (Result): CLI result.

    Returns:
        str: Output with every whitespace run replaced by one space.
    """
    return " ".join(result.output.split())


def test_defaults_keep_reload_and_read_host_and_port_from_settings(
    uvicorn_run: UvicornRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the reload import path and Settings host/port when no option is given.

    Args:
        uvicorn_run (UvicornRecorder): Captured uvicorn call.
        monkeypatch (pytest.MonkeyPatch): Fixture for the environment.
    """
    monkeypatch.setenv("TRAVEL_PLANNER_HOST", "127.0.0.1")
    monkeypatch.setenv("TRAVEL_PLANNER_PORT", "18787")
    result: Result = invoke()
    assert result.exit_code == 0, result.output
    assert uvicorn_run.app == "travel_planner.server:app"
    assert uvicorn_run.options == {
        "host": "127.0.0.1",
        "port": 18787,
        "reload": True,
        "timeout_graceful_shutdown": 3,
    }
    assert ALLOWLIST_ENV not in os.environ
    assert "gate" not in flat(result)


def test_options_override_host_port_and_disable_reload(uvicorn_run: UvicornRecorder) -> None:
    """Serve the app object itself on the given loopback address without reload.

    Args:
        uvicorn_run (UvicornRecorder): Captured uvicorn call.
    """
    result: Result = invoke("--host", "::1", "--port", "18788", "--no-reload")
    assert result.exit_code == 0, result.output
    assert isinstance(uvicorn_run.app, FastAPI)
    assert uvicorn_run.options["host"] == "::1"
    assert uvicorn_run.options["port"] == 18788
    assert uvicorn_run.options["reload"] is False
    assert "starting backend at http://::1:18788" in flat(result)


@pytest.mark.parametrize("port", ["0", "65536", "http"])
def test_invalid_port_is_rejected(uvicorn_run: UvicornRecorder, port: str) -> None:
    """Reject ports outside 1-65535 before anything starts.

    Args:
        uvicorn_run (UvicornRecorder): Captured uvicorn call.
        port (str): Bad ``--port`` value.
    """
    result: Result = invoke("--port", port)
    assert result.exit_code == 2
    assert uvicorn_run.calls == []


def test_allowed_login_starts_only_after_the_gate_self_test(
    uvicorn_run: UvicornRecorder,
) -> None:
    """Self-test the gate, then serve exactly the probed app.

    Args:
        uvicorn_run (UvicornRecorder): Captured uvicorn call.
    """
    result: Result = invoke(
        "--port", "18788", "--no-reload", "--allowed-tailscale-login", " Traveler@Example.COM "
    )
    assert result.exit_code == 0, result.output
    assert f"tailnet identity gate enforcing; allowed: {TRAVELER}" in flat(result)
    assert os.environ[ALLOWLIST_ENV] == TRAVELER
    served: object = uvicorn_run.app
    assert isinstance(served, FastAPI)
    client: TestClient = TestClient(served)
    assert client.get("/api/health").status_code == 403
    assert client.get("/api/health", headers={TAILSCALE_LOGIN_HEADER: TRAVELER}).status_code == 200


def test_repeated_logins_replace_the_environment_allowlist(
    uvicorn_run: UvicornRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use exactly the CLI logins, ignoring a different environment allowlist.

    Args:
        uvicorn_run (UvicornRecorder): Captured uvicorn call.
        monkeypatch (pytest.MonkeyPatch): Fixture for the environment.
    """
    monkeypatch.setenv(ALLOWLIST_ENV, "someone.else@example.com")
    result: Result = invoke(
        "--no-reload",
        "--allowed-tailscale-login",
        TRAVELER,
        "--allowed-tailscale-login",
        "partner@example.com",
    )
    assert result.exit_code == 0, result.output
    assert os.environ[ALLOWLIST_ENV] == f"partner@example.com,{TRAVELER}"
    served: object = uvicorn_run.app
    assert isinstance(served, FastAPI)
    client: TestClient = TestClient(served)
    login: str
    for login in (TRAVELER, "partner@example.com"):
        assert client.get("/api/health", headers={TAILSCALE_LOGIN_HEADER: login}).status_code == 200
    stranger: dict[str, str] = {TAILSCALE_LOGIN_HEADER: "someone.else@example.com"}
    assert client.get("/api/health", headers=stranger).status_code == 403


def test_environment_allowlist_is_self_tested_with_reload(
    uvicorn_run: UvicornRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Self-test an allowlist that comes only from the environment, then reload-serve.

    Args:
        uvicorn_run (UvicornRecorder): Captured uvicorn call.
        monkeypatch (pytest.MonkeyPatch): Fixture for the environment.
    """
    monkeypatch.setenv(ALLOWLIST_ENV, f" {TRAVELER.upper()} ")
    result: Result = invoke()
    assert result.exit_code == 0, result.output
    assert "gate enforcing" in flat(result)
    assert uvicorn_run.app == "travel_planner.server:app"
    assert uvicorn_run.options["reload"] is True
    assert os.environ[ALLOWLIST_ENV] == TRAVELER


def test_refuses_to_start_when_the_gate_does_not_enforce(
    uvicorn_run: UvicornRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exit non-zero, without serving, if the built app ignores the allowlist.

    Args:
        uvicorn_run (UvicornRecorder): Captured uvicorn call.
        monkeypatch (pytest.MonkeyPatch): Fixture for swapping in an ungated app.
    """

    def ungated_app() -> FastAPI:
        """Build an app that forgot to install the gate.

        Returns:
            FastAPI: App answering every health check with 200.
        """
        application: FastAPI = FastAPI()
        application.add_api_route("/api/health", lambda: {"status": "ok"})
        return application

    monkeypatch.setattr("travel_planner.server.create_app", ungated_app)
    result: Result = invoke("--no-reload", "--allowed-tailscale-login", TRAVELER)
    assert result.exit_code == 1
    assert uvicorn_run.calls == []
    output: str = flat(result)
    assert "refusing to start: the tailnet identity gate is not enforcing" in output
    assert "API request without an identity header: expected HTTP 403, got 200" in output


NON_LOOPBACK_HOSTS: tuple[str, ...] = (
    "0.0.0.0",  # noqa: S104 - the bind address the gate must refuse
    "100.101.102.103",
    "laptop.example.ts.net",
)


@pytest.mark.parametrize("host", NON_LOOPBACK_HOSTS)
def test_refuses_the_gate_on_a_non_loopback_host(uvicorn_run: UvicornRecorder, host: str) -> None:
    """Refuse to trust identity headers on an address reachable without tailscale serve.

    Args:
        uvicorn_run (UvicornRecorder): Captured uvicorn call.
        host (str): Non-loopback bind address.
    """
    result: Result = invoke("--host", host, "--allowed-tailscale-login", TRAVELER)
    assert result.exit_code == 1
    assert uvicorn_run.calls == []
    assert f"--host {host} is not a loopback address" in flat(result)


@pytest.mark.parametrize("value", ["", "  ", " , "])
def test_blank_allowed_login_fails_closed(uvicorn_run: UvicornRecorder, value: str) -> None:
    """Reject an allowlist option that names nobody instead of running ungated.

    Args:
        uvicorn_run (UvicornRecorder): Captured uvicorn call.
        value (str): Blank option value.
    """
    result: Result = invoke("--allowed-tailscale-login", value)
    assert result.exit_code == 2
    assert uvicorn_run.calls == []
    assert ALLOWLIST_ENV not in os.environ


@pytest.mark.parametrize(
    ("host", "loopback"),
    [
        ("localhost", True),
        ("127.0.0.1", True),
        ("127.1.2.3", True),
        ("::1", True),
        ("[::1]", True),
        ("0.0.0.0", False),  # noqa: S104 - classified, never bound
        ("::", False),
        ("192.168.1.20", False),
        ("example.com", False),
        ("", False),
    ],
)
def test_loopback_detection(host: str, loopback: bool) -> None:
    """Classify bind addresses.

    Args:
        host (str): Address to classify.
        loopback (bool): Expected classification.
    """
    assert cli._is_loopback_host(host) is loopback
