"""Octop ``octop.extensions`` entry point for Octop Board."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from octop_board.dispatcher import KanbanDispatcher
from octop_board.events import KanbanEventHub
from octop_board.router import build_board_router
from octop_board.store import KanbanStore, default_db_path

logger = logging.getLogger(__name__)


class BoardExtension:
    """Server extension wiring SQLite store, REST/WS/UI routes, and async dispatcher."""

    def __init__(self) -> None:
        self._store: KanbanStore | None = None
        self._hub: KanbanEventHub = KanbanEventHub()
        self._dispatcher: KanbanDispatcher | None = None
        self._router_mounted = False

    def _ensure_store(self, server: Any | None = None) -> KanbanStore:
        if self._store is not None:
            return self._store
        env_db = os.environ.get("OCTOP_BOARD_DB", "").strip() or os.environ.get("OCTOP_KANBAN_DB", "").strip()
        if env_db:
            db_path = Path(env_db).expanduser()
        elif server is not None and getattr(server, "paths", None) is not None:
            root = Path(server.paths.root)
            board_db = root / "board.db"
            legacy_db = root / "kanban.db"
            if not board_db.exists() and legacy_db.exists():
                try:
                    legacy_db.rename(board_db)
                    for suffix in ("-wal", "-shm"):
                        old_sc = Path(f"{legacy_db}{suffix}")
                        if old_sc.exists():
                            old_sc.rename(Path(f"{board_db}{suffix}"))
                except OSError:
                    board_db = legacy_db
            db_path = board_db
        else:
            db_path = default_db_path()
        self._store = KanbanStore(db_path)
        return self._store

    def configure_app(self, app: Any, server: Any) -> None:
        store = self._ensure_store(server)
        router = build_board_router(
            store=store,
            hub=self._hub,
            get_dispatcher=lambda: self._dispatcher,
        )
        app.include_router(router)
        self._router_mounted = True
        logger.info("octop-board: mounted /board, /api/board/*, /ws/board (db=%s)", store.db_path)

    async def on_startup(self, server: Any) -> None:
        store = self._ensure_store(server)
        poll_sec = float(
            os.environ.get("OCTOP_BOARD_POLL_SECONDS") or os.environ.get("OCTOP_KANBAN_POLL_SECONDS") or "3.0"
        )
        self._dispatcher = KanbanDispatcher(
            server=server,
            store=store,
            hub=self._hub,
            poll_interval=poll_sec,
        )
        await self._dispatcher.start()
        logger.info("octop-board: dispatcher started (poll=%.1fs)", poll_sec)

    async def on_shutdown(self, server: Any) -> None:
        if self._dispatcher is not None:
            await self._dispatcher.stop()
            self._dispatcher = None
        await self._hub.close_all()
        logger.info("octop-board: stopped")


extension = BoardExtension()
