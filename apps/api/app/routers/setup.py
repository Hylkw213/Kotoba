"""`PUT /api/setup`: the desktop app says that everything it was still
downloading is there (`services/later_packages.py`)."""

from __future__ import annotations

from fastapi import APIRouter, Response

from app.json_body import StrictJSONRoute
from app.services import later_packages

router = APIRouter(route_class=StrictJSONRoute, tags=["lifecycle"])


@router.put("/api/setup", status_code=204)
async def setup_done() -> Response:
    later_packages.arrived()
    return Response(status_code=204)
