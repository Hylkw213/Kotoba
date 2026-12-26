"""SSE endpoints: `GET /api/docs/{id}/events` (per-doc topic) and
`GET /api/events` (global topic — `engine.status`, polled every 10s in the
app lifespan from `routers/engines.py`'s catalog probe).
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from app.services.events import GLOBAL_TOPIC, sse_stream
from app.json_body import StrictJSONRoute

router = APIRouter(route_class=StrictJSONRoute, prefix="/api", tags=["events"])


@router.get("/docs/{doc_id}/events")
async def doc_events(doc_id: str, request: Request) -> StreamingResponse:
    bus = request.app.state.bus
    return StreamingResponse(sse_stream(bus, f"doc:{doc_id}"), media_type="text/event-stream")


@router.get("/events")
async def global_events(request: Request) -> StreamingResponse:
    bus = request.app.state.bus
    return StreamingResponse(sse_stream(bus, GLOBAL_TOPIC), media_type="text/event-stream")
