# 15. Progress is pushed over SSE, not WebSockets

Date: 2026-09-12

## Status

Accepted

## Context

Extraction progress, chunk readiness, export progress and engine status all
need to reach an open browser as they happen. Every one of them is
server-to-client only; the client's writes are ordinary REST calls.

## Decision

Server-Sent Events, on two endpoints: a per-document stream and a global
one. An in-process `EventBus` fans a publication out to one `asyncio.Queue`
per subscriber, filtered by topic, with a keepalive comment every 15s so
proxies and browsers do not drop an idle connection.

## Consequences

- No second protocol, no connection-state machine, and automatic
  reconnection from the browser for free.
- Events are ephemeral: a client that was not connected missed them. That
  is acceptable because every event has a REST equivalent the client polls
  or re-reads on open.
- Testing SSE needed its own approach: `httpx.AsyncClient` with
  `ASGITransport` (and Starlette's `TestClient`) buffer a whole response
  before returning, which hangs forever against an intentionally endless
  stream. `conftest.py::read_sse` drives the ASGI app callable directly
  and cancels once enough events have arrived; new SSE tests must use it.

## Source

`apps/api/app/services/events.py`, `apps/api/app/routers/events.py`,
`apps/api/tests/conftest.py`
