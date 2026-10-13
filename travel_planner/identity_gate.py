"""Tailnet identity gate for publishing the planner through ``tailscale serve``.

``tailscale serve`` proxies tailnet HTTPS traffic to a loopback port. It drops
any client-supplied ``Tailscale-User-*`` headers and, only for requests from
user-owned (non-tagged) devices, sets ``Tailscale-User-Login`` to the caller's
authenticated login. Tagged devices (shared robots, servers) never carry the
header. :class:`TailscaleIdentityGate` admits a request only when that header
names an allowlisted login, so a tagged device on the same tailnet cannot read
the plan.

The header is only trustworthy while ``tailscale serve`` is the sole way in:
bind the gated instance to loopback, never publish it with Funnel, and never
expose its port on a LAN or tailnet interface directly.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

TAILSCALE_LOGIN_HEADER: Final[str] = "Tailscale-User-Login"
_LOGIN_HEADER_KEY: Final[bytes] = TAILSCALE_LOGIN_HEADER.lower().encode("latin-1")
_FORBIDDEN_TEXT: Final[str] = "403 Forbidden: this tailnet identity may not use Travel-Planner.\n"
_WEBSOCKET_POLICY_VIOLATION: Final[int] = 1008


def normalize_login(value: str) -> str:
    """Normalize a Tailscale login for allowlist comparison.

    Args:
        value (str): Raw login from configuration or a request header.

    Returns:
        str: The login with surrounding whitespace removed, lower-cased.
    """
    return value.strip().lower()


def parse_login_allowlist(values: str | Iterable[str]) -> frozenset[str]:
    """Parse comma-separated logins into a normalized allowlist.

    Args:
        values (str | Iterable[str]): One comma-separated string, or several
            (for example repeated CLI options), each of which may itself hold a
            comma-separated list.

    Returns:
        frozenset[str]: Normalized, non-empty logins. Empty when nothing usable
        was given, which callers treat as "gate disabled".
    """
    chunks: Iterable[str] = [values] if isinstance(values, str) else values
    logins: set[str] = set()
    chunk: str
    part: str
    for chunk in chunks:
        for part in chunk.split(","):
            login: str = normalize_login(part)
            if login:
                logins.add(login)
    return frozenset(logins)


def request_login(scope: Scope) -> str | None:
    """Return the request's normalized ``Tailscale-User-Login``, if unambiguous.

    Args:
        scope (Scope): ASGI connection scope of an HTTP or WebSocket request.

    Returns:
        str | None: The login when exactly one non-empty header is present.
        ``None`` when it is missing, empty, or repeated (ambiguous).
    """
    values: list[bytes] = [
        value for key, value in scope.get("headers", []) if key.lower() == _LOGIN_HEADER_KEY
    ]
    if len(values) != 1:
        return None
    login: str = normalize_login(values[0].decode("latin-1"))
    return login or None


class TailscaleIdentityGate:
    """Pure ASGI middleware that admits only allowlisted tailnet identities.

    Every HTTP request (API, static files, Server-Sent Events) and WebSocket
    handshake is checked before routing. Rejected HTTP requests get a plain-text
    403; rejected WebSocket handshakes are closed with policy-violation code
    1008, which ASGI servers turn into a 403. Lifespan events pass through.
    An empty allowlist admits nobody (fail closed); install the middleware only
    when an allowlist is configured.
    """

    def __init__(self, app: ASGIApp, allowed_logins: Iterable[str]) -> None:
        """Wrap ``app`` behind the identity check.

        Args:
            app (ASGIApp): The application to protect.
            allowed_logins (Iterable[str]): Logins that may access ``app``;
                normalized with :func:`normalize_login`.
        """
        self.app: ASGIApp = app
        self.allowed_logins: frozenset[str] = frozenset(
            normalize_login(login) for login in allowed_logins
        )

    def admits(self, scope: Scope) -> bool:
        """Decide whether a connection may reach the wrapped application.

        Args:
            scope (Scope): ASGI scope of an HTTP or WebSocket connection.

        Returns:
            bool: True when the request carries exactly one allowlisted login.
        """
        login: str | None = request_login(scope)
        return login is not None and login in self.allowed_logins

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Forward admitted connections and reject everything else.

        Args:
            scope (Scope): ASGI connection scope.
            receive (Receive): ASGI receive channel.
            send (Send): ASGI send channel.
        """
        if scope["type"] not in ("http", "websocket") or self.admits(scope):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": _WEBSOCKET_POLICY_VIOLATION})
            return
        response: PlainTextResponse = PlainTextResponse(_FORBIDDEN_TEXT, status_code=403)
        await response(scope, receive, send)
