"""Background poller: every 10s, probe the engine catalog (reusing
`routers/engines.py`'s `_catalog`) and publish `engine.status` on the
global SSE topic. Started/cancelled from the app lifespan.
"""

from __future__ import annotations

import asyncio
import logging

from app.services.events import GLOBAL_TOPIC, EventBus

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 10.0


async def poll_loop(bus: EventBus) -> None:
    from app.routers.engines import _catalog  # local import: avoids a cycle at module load

    while True:
        try:
            entries = await _catalog()
            await bus.publish(GLOBAL_TOPIC, "engine.status", [e.model_dump() for e in entries])
        except Exception:
            logger.exception("engine status poll failed")
        await asyncio.sleep(POLL_INTERVAL_S)
