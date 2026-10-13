"""Drive a streaming ASGI response in-process.

Starlette's ``TestClient`` (like httpx's ``ASGITransport``) runs the app to
completion before returning, so it cannot read an endless event stream. This
harness starts the app as a task, exposes each body chunk as it is sent, and
disconnects on demand the way uvicorn does.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field

from starlette.types import ASGIApp, Message, Scope


@dataclass(frozen=True)
class SseMessage:
    """One parsed Server-Sent Events message (or comment)."""

    event: str | None
    data: str | None
    retry: int | None
    comment: str | None


def parse_sse_message(raw: str) -> SseMessage:
    """Parse one ``\\n\\n``-terminated SSE message.

    Args:
        raw (str): The message text.

    Returns:
        SseMessage: Its fields; ``comment`` is set for ``: ...`` lines.
    """
    event: str | None = None
    data: str | None = None
    retry: int | None = None
    comment: str | None = None
    line: str
    for line in raw.strip("\n").split("\n"):
        if line.startswith(":"):
            comment = line[1:].strip()
        elif line.startswith("event: "):
            event = line.removeprefix("event: ")
        elif line.startswith("data: "):
            data = line.removeprefix("data: ")
        elif line.startswith("retry: "):
            retry = int(line.removeprefix("retry: "))
    return SseMessage(event=event, data=data, retry=retry, comment=comment)


@dataclass
class StreamingCall:
    """An in-flight streaming request."""

    status: int
    headers: dict[str, str]
    task: asyncio.Task[None]
    chunks: asyncio.Queue[bytes | None]
    disconnect_event: asyncio.Event
    _ended: bool = field(default=False)

    async def next_chunk(self, timeout: float = 5.0) -> bytes | None:
        """Wait for the next body chunk.

        Args:
            timeout (float, optional): Seconds to wait. Defaults to 5.0.

        Returns:
            bytes | None: The chunk, or None once the response has ended.

        Raises:
            TimeoutError: If nothing arrives in time.
        """
        if self._ended:
            return None
        chunk: bytes | None = await asyncio.wait_for(self.chunks.get(), timeout)
        if chunk is None:
            self._ended = True
        return chunk

    async def next_message(self, timeout: float = 5.0) -> SseMessage:
        """Wait for the next SSE message or comment.

        Args:
            timeout (float, optional): Seconds to wait. Defaults to 5.0.

        Returns:
            SseMessage: The parsed message.

        Raises:
            EOFError: If the stream ended instead.
        """
        chunk: bytes | None = await self.next_chunk(timeout)
        if chunk is None:
            raise EOFError("event stream ended")
        return parse_sse_message(chunk.decode("utf-8"))

    async def next_event(self, timeout: float = 5.0) -> SseMessage:
        """Wait for the next real event, skipping keepalive comments.

        Args:
            timeout (float, optional): Overall seconds to wait. Defaults to 5.0.

        Returns:
            SseMessage: The next message that carries an event.
        """
        deadline: float = asyncio.get_running_loop().time() + timeout
        while True:
            remaining: float = deadline - asyncio.get_running_loop().time()
            message: SseMessage = await self.next_message(max(remaining, 0.001))
            if message.event is not None:
                return message

    async def events_within(self, seconds: float) -> list[SseMessage]:
        """Collect every real event that arrives within a time window.

        Args:
            seconds (float): Window length.

        Returns:
            list[SseMessage]: Events (comments excluded) in arrival order.
        """
        events: list[SseMessage] = []
        deadline: float = asyncio.get_running_loop().time() + seconds
        while True:
            remaining: float = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return events
            try:
                message: SseMessage = await self.next_message(remaining)
            except TimeoutError:
                return events
            if message.event is not None:
                events.append(message)

    async def close(self, timeout: float = 5.0) -> None:
        """Disconnect like a browser closing the tab and wait for the app to finish.

        Args:
            timeout (float, optional): Seconds to wait for the app task. Defaults to 5.0.

        Raises:
            TimeoutError: If the app does not stop in time.
        """
        self.disconnect_event.set()
        await asyncio.wait_for(self.task, timeout)


async def open_stream(
    app: ASGIApp,
    path: str,
    headers: Sequence[tuple[str, str]] = (),
    *,
    spec_version: str = "2.3",
    timeout: float = 5.0,
) -> StreamingCall:
    """Start a GET request and return once the response has started.

    Args:
        app (ASGIApp): Application under test.
        path (str): Request path.
        headers (Sequence[tuple[str, str]], optional): Request headers. Defaults to ().
        spec_version (str, optional): ASGI HTTP spec version to advertise; uvicorn
            sends "2.3", and "2.4" disables Starlette's disconnect listener.
            Defaults to "2.3".
        timeout (float, optional): Seconds to wait for the response start.
            Defaults to 5.0.

    Returns:
        StreamingCall: Handle for reading chunks and disconnecting.

    Raises:
        TimeoutError: If the response does not start in time.
    """
    loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
    started: asyncio.Future[Message] = loop.create_future()
    chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
    disconnect_event: asyncio.Event = asyncio.Event()
    request_delivered: list[bool] = [False]

    async def receive() -> Message:
        """Deliver the empty request body once, then block until disconnect.

        Returns:
            Message: ``http.request`` first, ``http.disconnect`` afterwards.
        """
        if not request_delivered[0]:
            request_delivered[0] = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnect_event.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        """Record the response start and each body chunk.

        Args:
            message (Message): ASGI message from the app.
        """
        if message["type"] == "http.response.start":
            started.set_result(message)
        elif message["type"] == "http.response.body":
            body: bytes = message.get("body", b"")
            if body:
                chunks.put_nowait(body)
            if not message.get("more_body", False):
                chunks.put_nowait(None)

    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            *((name.lower().encode("latin-1"), value.encode("latin-1")) for name, value in headers),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    task: asyncio.Task[None] = asyncio.create_task(app(scope, receive, send))
    await asyncio.wait({started, task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    if not started.done():
        if task.done():
            task.result()
        task.cancel()
        raise TimeoutError(f"{path} did not start a response within {timeout}s")
    start: Message = started.result()
    response_headers: dict[str, str] = {
        key.decode("latin-1"): value.decode("latin-1") for key, value in start["headers"]
    }
    return StreamingCall(
        status=start["status"],
        headers=response_headers,
        task=task,
        chunks=chunks,
        disconnect_event=disconnect_event,
    )
