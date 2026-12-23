"""Octop ``octop.extensions`` entry point for Octop Board."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from octop_board.config import (
    DEFAULT_NAV_LABELS_EXTRA,
    DEFAULT_NAV_PATH,
    BoardConfig,
    load_config,
    resolve_effective_db_path,
    resolve_effective_poll_seconds,
)
from octop_board.dispatcher import KanbanDispatcher
from octop_board.events import KanbanEventHub
from octop_board.router import build_board_router
from octop_board.store import KanbanStore

logger = logging.getLogger(__name__)


class BoardExtension:
    """Server extension wiring SQLite store, REST/WS/UI routes, sidebar nav, and async dispatcher."""

    def __init__(self) -> None:
        self._store: KanbanStore | None = None
        self._hub: KanbanEventHub = KanbanEventHub()
        self._dispatcher: KanbanDispatcher | None = None
        self._router_mounted = False
        self._octop_home: Path | None = None
        self._mounted_path: str = DEFAULT_NAV_PATH

    @property
    def octop_home(self) -> Path | None:
        return self._octop_home

    @property
    def mounted_path(self) -> str:
        return self._mounted_path

    @property
    def active_db_path(self) -> Path | None:
        return self._store.db_path if self._store is not None else None

    @property
    def active_poll_seconds(self) -> float | None:
        return self._dispatcher._poll_interval if self._dispatcher is not None else None

    def _server_home(self, server: Any | None) -> Path | None:
        if server is not None and getattr(server, "paths", None) is not None:
            return Path(server.paths.root)
        return self._octop_home

    def _ensure_store(self, server: Any | None = None) -> KanbanStore:
        if self._store is not None:
            return self._store
        home = self._server_home(server)
        if home is not None:
            self._octop_home = home
        cfg = load_config(self._octop_home)
        db_path, _env = resolve_effective_db_path(cfg, self._octop_home)
        self._store = KanbanStore(db_path)
        return self._store

    def apply_runtime_config(self, cfg: BoardConfig) -> None:
        """Apply hot-reloadable parameters (poll interval) immediately without restart."""
        if self._dispatcher is not None:
            poll_sec, _env = resolve_effective_poll_seconds(cfg, self._octop_home)
            self._dispatcher._poll_interval = poll_sec
            logger.info("octop-board: hot-updated dispatcher poll interval to %.2fs", poll_sec)

    def configure_app(self, app: Any, server: Any) -> None:
        store = self._ensure_store(server)
        cfg = load_config(self._octop_home)
        self._mounted_path = cfg.nav_path
        router = build_board_router(
            store=store,
            hub=self._hub,
            get_dispatcher=lambda: self._dispatcher,
            mount_path=self._mounted_path,
        )
        app.include_router(router)
        self._router_mounted = True
        logger.info(
            "octop-board: mounted %s, /api/board/*, /ws/board (db=%s)",
            self._mounted_path,
            store.db_path,
        )

    @staticmethod
    def _has_active_plugin_app(server: Any) -> bool:
        """True when the host supports either the marketplace or legacy Board app id."""
        if server is None:
            return False
        try:
            from octop.infra.agents.plugins.apps import PluginAppDef  # noqa: F401
        except ImportError:
            return False
        pm = getattr(server, "plugin_manager", None)
        if pm is None:
            runtime = getattr(server, "app_runtime", None)
            registry = getattr(runtime, "agent_registry", None)
            pm = getattr(registry, "plugin_manager", None)
        get_enabled_app = getattr(pm, "get_enabled_app", None)
        if callable(get_enabled_app):
            try:
                return any(
                    get_enabled_app(plugin_id, "board") is not None for plugin_id in ("board", "octop-board")
                )
            except Exception:
                return False
        return False

    def nav_items(self, server: Any, user: Any) -> list[Any]:
        """Contribute the legacy ExtensionNavItem sidebar entry when Plugin Apps is not active."""
        home = self._server_home(server)
        cfg = load_config(home)
        if not cfg.nav_enabled:
            return []
        if self._has_active_plugin_app(server):
            return []
        try:
            from octop.infra.extensions import ExtensionNavItem
        except ImportError:
            return []
        # Serve the currently mounted route until restart so clicking never 404s.
        active_path = self._mounted_path if self._router_mounted else cfg.nav_path
        return [
            ExtensionNavItem(
                key="ext:board",
                path=active_path,
                label=cfg.nav_label_en or cfg.nav_label_zh or "Board",
                labels={
                    **DEFAULT_NAV_LABELS_EXTRA,
                    "zh": cfg.nav_label_zh,
                    "en": cfg.nav_label_en,
                },
                icon=cfg.nav_icon,
                group=cfg.nav_group,
                full_page=False,
                order=25,
            )
        ]

    async def on_startup(self, server: Any) -> None:
        store = self._ensure_store(server)
        cfg = load_config(self._octop_home)
        poll_sec, _env = resolve_effective_poll_seconds(cfg, self._octop_home)
        self._dispatcher = KanbanDispatcher(
            server=server,
            store=store,
            hub=self._hub,
            poll_interval=poll_sec,
        )
        await self._dispatcher.start()
        logger.info("octop-board: dispatcher started (poll=%.2fs)", poll_sec)

    async def on_shutdown(self, server: Any) -> None:
        if self._dispatcher is not None:
            await self._dispatcher.stop()
            self._dispatcher = None
        await self._hub.close_all()
        logger.info("octop-board: stopped")


extension = BoardExtension()
