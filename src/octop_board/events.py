"""Per-user WebSocket broadcast hub, one-time WS tickets, and incremental sync buffer."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time
from collections import deque
from typing import Any

from fastapi import WebSocket
from starlette.websockets import WebSocketState

logger = logging.getLogger(__name__)

_MAX_BUFFERED_FRAMES_PER_USER = 250
_MAX_PENDING_TICKETS_PER_USER = 16


class KanbanEventHub:
    """Manages active /ws/board sockets, one-time tickets, and per-user event ring buffers."""

    def __init__(self) -> None:
        self._sockets: dict[int, set[WebSocket]] = {}
        self._lock = asyncio.Lock()
        self._seq_by_user: dict[int, int] = {}
        self._buffers: dict[int, deque[tuple[int, dict[str, Any]]]] = {}
        # ticket -> (user_id, expires_at)
        self._ws_tickets: dict[str, tuple[int, float]] = {}

    def _prune_expired_tickets(self, now: float | None = None) -> None:
        cutoff = time.monotonic() if now is None else now
        expired = [tok for tok, (_uid, exp) in self._ws_tickets.items() if exp <= cutoff]
        for tok in expired:
            self._ws_tickets.pop(tok, None)

    def issue_ws_ticket(self, user_id: int, ttl_seconds: float = 30.0) -> str:
        """Mint a short-lived one-time WebSocket ticket scoped to ``user_id``."""
        now = time.monotonic()
        self._prune_expired_tickets(now)
        # Bound pending tickets per user to prevent unbounded memory growth.
        user_tickets = [(exp, tok) for tok, (uid, exp) in self._ws_tickets.items() if uid == user_id]
        if len(user_tickets) >= _MAX_PENDING_TICKETS_PER_USER:
            user_tickets.sort()
            for _exp, old_tok in user_tickets[: len(user_tickets) - _MAX_PENDING_TICKETS_PER_USER + 1]:
                self._ws_tickets.pop(old_tok, None)
        ticket = secrets.token_urlsafe(24)
        self._ws_tickets[ticket] = (int(user_id), now + max(5.0, float(ttl_seconds)))
        return ticket

    def consume_ws_ticket(self, ticket: str) -> int | None:
        """Consume a one-time WebSocket ticket and return its bound ``user_id`` if valid."""
        cleaned = (ticket or "").strip()
        if not cleaned:
            return None
        now = time.monotonic()
        self._prune_expired_tickets(now)
        entry = self._ws_tickets.pop(cleaned, None)
        if entry is None:
            return None
        user_id, expires_at = entry
        if expires_at <= now:
            return None
        return user_id

    def current_seq(self, user_id: int) -> int:
        return self._seq_by_user.get(int(user_id), 0)

    def frames_since(
        self,
        user_id: int,
        after_seq: int,
        *,
        limit: int = 100,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Return ``(latest_seq, frames)`` for events strictly newer than ``after_seq``."""
        uid = int(user_id)
        latest = self._seq_by_user.get(uid, 0)
        buf = self._buffers.get(uid)
        if not buf or after_seq >= latest:
            return latest, []
        capped = max(1, min(250, int(limit)))
        out = [frame for seq, frame in buf if seq > after_seq]
        if len(out) > capped:
            out = out[-capped:]
        return latest, out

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
        uid = int(user_id)
        async with self._lock:
            seq = self._seq_by_user.get(uid, 0) + 1
            self._seq_by_user[uid] = seq
            enriched = {**frame, "seq": seq}
            buf = self._buffers.get(uid)
            if buf is None:
                buf = deque(maxlen=_MAX_BUFFERED_FRAMES_PER_USER)
                self._buffers[uid] = buf
            buf.append((seq, enriched))
            targets = list(self._sockets.get(uid, ()))
        if not targets:
            return
        payload = json.dumps(enriched, ensure_ascii=False)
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
                bucket = self._sockets.get(uid)
                if bucket is not None:
                    for ws in stale:
                        bucket.discard(ws)
                    if not bucket:
                        self._sockets.pop(uid, None)

    async def close_all(self) -> None:
        async with self._lock:
            all_ws = [ws for bucket in self._sockets.values() for ws in bucket]
            self._sockets.clear()
            self._ws_tickets.clear()
        for ws in all_ws:
            with contextlib.suppress(Exception):
                await ws.close(code=1001, reason="server shutting down")
