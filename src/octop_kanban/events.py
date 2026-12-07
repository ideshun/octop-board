"""Per-user WebSocket broadcast hub for live board sync and voice announcements."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import Any

from fastapi import WebSocket
from starlette.websockets import WebSocketState

logger = logging.getLogger(__name__)


class KanbanEventHub:
    """Manages active /ws/kanban sockets grouped by authenticated ``user_id``."""

    def __init__(self) -> None:
        self._sockets: dict[int, set[WebSocket]] = {}
        self._lock = asyncio.Lock()

    async def register(self, user_id: int, ws: WebSocket) -> None:
        async with self._lock:
            self._sockets.setdefault(user_id, set()).add(ws)

    async def unregister(self, user_id: int, ws: WebSocket) -> None:
        async with self._lock:
            bucket = self._sockets.get(user_id)
            if bucket is not None:
                bucket.discard(ws)
                if not bucket:
                    self._sockets.pop(user_id, None)

    async def broadcast(self, user_id: int, frame: dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._sockets.get(user_id, ()))
        if not targets:
            return
        payload = json.dumps(frame, ensure_ascii=False)
        stale: list[WebSocket] = []
        for ws in targets:
            if ws.application_state != WebSocketState.CONNECTED:
                stale.append(ws)
                continue
            try:
                await ws.send_text(payload)
            except Exception:
                logger.debug("kanban ws send failed; dropping socket", exc_info=True)
                stale.append(ws)
        if stale:
            async with self._lock:
                bucket = self._sockets.get(user_id)
                if bucket is not None:
                    for ws in stale:
                        bucket.discard(ws)
                    if not bucket:
                        self._sockets.pop(user_id, None)

    async def close_all(self) -> None:
        async with self._lock:
            all_ws = [ws for bucket in self._sockets.values() for ws in bucket]
            self._sockets.clear()
        for ws in all_ws:
            with contextlib.suppress(Exception):
                await ws.close(code=1001, reason="server shutting down")
