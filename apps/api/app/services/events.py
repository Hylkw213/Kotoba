"""In-process pub/sub -> Server-Sent Events.

One `EventBus` per process, created in the app lifespan. Each subscriber
gets its own `asyncio.Queue`; publishing fans out to every queue whose
topic matches (`doc:<id>` or the global `"*"` topic subscribed to by
`GET /api/events`). `sse_stream` turns a subscription into a
`text/event-stream` body with `event:`/`data:` lines and a `: keepalive`
comment every 15s so proxies/browsers don't time out an idle connection.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from app.services import shutdown

KEEPALIVE_INTERVAL_S = 15.0
GLOBAL_TOPIC = "*"
# Private topic: commands for the phone and what it follows on the desktop,
# delivered live to the open `GET /api/phone/remote` streams only (never queued).
REMOTE_TOPIC = "phone-remote"

# Events a client must not miss (they end a job's lifecycle). Everything
# else (progress ticks, chunk.ready, status snapshots) is superseded by
# later events, so those are what get shed when a subscriber falls behind.
TERMINAL_EVENTS = frozenset(
    {
        "extract.readable",
        "extract.done",
        "extract.failed",
        "export.done",
        "export.failed",
        "export.cancelled",
        "chunk.failed",
    }
)


@dataclass(eq=False)
class _Subscriber:
    """`eq=False` keeps identity-based hashing (dataclass's generated `__eq__`
    would otherwise make instances unhashable, since they hold a mutable
    `asyncio.Queue` field) — subscribers are tracked in a `set` by identity.
    """

    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=256))


class EventBus:
    def __init__(self) -> None:
        self._subscribers: dict[str, set[_Subscriber]] = {}
        self._lock = asyncio.Lock()

    async def subscribe(self, topic: str) -> _Subscriber:
        sub = _Subscriber()
        async with self._lock:
            self._subscribers.setdefault(topic, set()).add(sub)
        return sub

    async def unsubscribe(self, topic: str, sub: _Subscriber) -> None:
        async with self._lock:
            subs = self._subscribers.get(topic)
            if subs is not None:
                subs.discard(sub)
                if not subs:
                    self._subscribers.pop(topic, None)

    def has_subscribers(self, topic: str) -> bool:
        return bool(self._subscribers.get(topic))

    async def publish(self, topic: str, event: str, data: Any) -> None:
        async with self._lock:
            subs = list(self._subscribers.get(topic, ()))
        payload = (event, data)
        for sub in subs:
            try:
                sub.queue.put_nowait(payload)
            except asyncio.QueueFull:
                self._shed(sub.queue, payload)

    @staticmethod
    def _shed(queue: asyncio.Queue, payload: tuple[str, Any]) -> None:
        """Slow consumer, full queue: make room without losing a terminal
        event. Evict the oldest non-terminal event; if there is none, drop
        the new payload when it is non-terminal, else the oldest event."""
        items = list(queue._queue)  # pyright: ignore[reportAttributeAccessIssue] -- asyncio.Queue can't drop an item from the middle
        victim = next((i for i, (ev, _) in enumerate(items) if ev not in TERMINAL_EVENTS), None)
        if victim is None:
            if payload[0] not in TERMINAL_EVENTS:
                return
            victim = 0
        del queue._queue[victim]  # pyright: ignore[reportAttributeAccessIssue] -- asyncio.Queue can't drop an item from the middle
        queue.put_nowait(payload)


def format_sse(event: str, data: Any) -> str:
    body = json.dumps(data) if not isinstance(data, str) else data
    lines = body.splitlines() or [""]
    out = [f"event: {event}"]
    out.extend(f"data: {line}" for line in lines)
    out.append("")
    return "\n".join(out) + "\n"


async def sse_stream(bus: EventBus, topic: str) -> AsyncIterator[str]:
    """Ends when the api shuts down: uvicorn waits for open requests, and the
    window that has this one open can still be there."""
    sub = await bus.subscribe(topic)
    loop = asyncio.get_running_loop()

    def end() -> None:
        if sub.queue.full():
            sub.queue.get_nowait()
        sub.queue.put_nowait(None)

    try:
        # The answer's headers only leave with its first bytes: without these a
        # window that reconnects doesn't know it is back, and so doesn't ask
        # for what it missed, before the next event or keepalive.
        yield ": connected\n\n"
        with shutdown.on_shutdown(lambda: loop.call_soon_threadsafe(end)):
            while True:
                try:
                    item = await asyncio.wait_for(sub.queue.get(), timeout=KEEPALIVE_INTERVAL_S)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    return
                yield format_sse(*item)
    finally:
        await bus.unsubscribe(topic, sub)
