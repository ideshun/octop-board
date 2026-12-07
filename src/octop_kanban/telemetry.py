"""Mission Control telemetry aggregator (read-only view over OctopServer + KanbanStore)."""

from __future__ import annotations

import logging
import time
from typing import Any

from octop_kanban.models import COLUMNS
from octop_kanban.store import KanbanStore

logger = logging.getLogger(__name__)


def list_accessible_agent_rows(server: Any, user: Any) -> list[Any]:
    """Return AgentRow objects accessible to *user* (owned + shared, matching /api/agents)."""
    runtime = getattr(server, "app_runtime", None)
    services = getattr(server, "services", None)
    if runtime is None or services is None:
        return []
    registry = runtime.agent_registry
    owned = list(registry.list_agents(user.id))
    shared = list(
        services.agent_repo.list_shared(
            exclude_user_id=user.id,
            viewer_user_id=None if getattr(user, "is_admin", False) else user.id,
        )
    )
    by_id: dict[str, Any] = {}
    for row in [*shared, *owned]:
        by_id[row.agent_id] = row
    return list(by_id.values())


def serialize_agent_summary(
    server: Any,
    row: Any,
    *,
    running_cards: list[dict[str, Any]],
    active_thread_ids: set[str],
) -> dict[str, Any]:
    agent_id = str(row.agent_id)
    state = str(getattr(row, "last_state", None) or "stopped")
    assigned_active = [c for c in running_cards if c.get("assignee_id") == agent_id]
    active_threads_for_agent = [
        c["thread_id"] for c in assigned_active if c.get("thread_id") in active_thread_ids
    ]
    kind = str(getattr(row, "kind", None) or "expert")
    icon_url = None
    try:
        from octop.infra.agents.experts.avatar import display_agent_icon_url
        from octop.infra.agents.settings.profile import parse_config_json

        cfg = parse_config_json(getattr(row, "config_json", None))
        stored = getattr(row, "icon_url", None) or cfg.get("icon_url")
        icon_url = display_agent_icon_url(
            agent_id=agent_id,
            stored=stored,
            updated_at=getattr(row, "updated_at", None),
        )
    except Exception:
        icon_url = None

    return {
        "agent_id": agent_id,
        "name": str(getattr(row, "name", None) or agent_id),
        "description": str(getattr(row, "description", None) or ""),
        "kind": kind,
        "state": state,
        "busy": bool(assigned_active or active_threads_for_agent),
        "last_error": getattr(row, "last_error", None) or "",
        "default_model": getattr(row, "default_model", None) or "",
        "icon": getattr(row, "icon", None) or "",
        "icon_name": getattr(row, "icon_name", None) or "",
        "icon_url": icon_url,
        "color": getattr(row, "color", None) or "",
        "running_card_ids": [c["id"] for c in assigned_active],
        "running_card_titles": [c["title"] for c in assigned_active],
    }


def enrich_cards_with_usage(server: Any, cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach per-card token usage computed from Octop's usage_log via bound thread_id."""
    services = getattr(server, "services", None)
    usage_repo = getattr(services, "usage_repo", None) if services is not None else None
    thread_totals_fn = getattr(usage_repo, "thread_totals", None) if usage_repo is not None else None
    if not callable(thread_totals_fn):
        return cards
    enriched: list[dict[str, Any]] = []
    for card in cards:
        item = dict(card)
        tid = str(card.get("thread_id") or "").strip()
        aid = str(card.get("assignee_id") or "").strip()
        if tid and aid:
            try:
                totals = thread_totals_fn(agent_id=aid, thread_id=tid)
                if isinstance(totals, dict):
                    item["usage"] = {
                        "total_tokens": int(totals.get("total_tokens", 0) or 0),
                        "input_tokens": int(totals.get("input_tokens", 0) or 0),
                        "output_tokens": int(totals.get("output_tokens", 0) or 0),
                    }
            except Exception:
                logger.debug("kanban usage lookup failed for thread %s", tid, exc_info=True)
        enriched.append(item)
    return enriched


def build_telemetry_snapshot(
    *,
    server: Any,
    store: KanbanStore,
    user: Any,
    board_id: str | None = None,
) -> dict[str, Any]:
    """Assemble combined Kanban + Mission Control telemetry for *user*."""
    cards = store.list_cards(user_id=user.id, board_id=board_id)
    running_cards = [c for c in cards if c.get("run_status") in ("running", "queued")]

    runtime = getattr(server, "app_runtime", None)
    ws_hub = getattr(getattr(runtime, "gateway", None), "ws_hub", None)
    active_turns: set[str] = set()
    if ws_hub is not None:
        raw_active = getattr(ws_hub, "_active_turns", None)
        if isinstance(raw_active, set):
            active_turns = set(raw_active)

    agent_rows = list_accessible_agent_rows(server, user)
    agents = [
        serialize_agent_summary(
            server,
            row,
            running_cards=running_cards,
            active_thread_ids=active_turns,
        )
        for row in agent_rows
    ]
    agents.sort(key=lambda a: (0 if a["busy"] else (1 if a["state"] == "running" else 2), a["name"]))

    column_counts = {col: 0 for col in COLUMNS}
    for card in cards:
        col = card.get("column")
        if col in column_counts:
            column_counts[col] += 1

    # Usage totals (today + 7d) for this user
    usage_today: dict[str, int] = {"total_tokens": 0, "input_tokens": 0, "output_tokens": 0, "turns": 0}
    usage_7d: dict[str, int] = {"total_tokens": 0, "input_tokens": 0, "output_tokens": 0, "turns": 0}
    services = getattr(server, "services", None)
    usage_repo = getattr(services, "usage_repo", None) if services is not None else None
    if usage_repo is not None and callable(getattr(usage_repo, "summary", None)):
        for window_name, target in (("today", usage_today), ("last_7d", usage_7d)):
            try:
                res = usage_repo.summary(user_id=user.id, window=window_name)
                totals = res.get("totals") if isinstance(res, dict) else None
                if isinstance(totals, dict):
                    target["total_tokens"] = int(totals.get("total_tokens", 0) or 0)
                    target["input_tokens"] = int(totals.get("input_tokens", 0) or 0)
                    target["output_tokens"] = int(totals.get("output_tokens", 0) or 0)
                    target["turns"] = int(totals.get("turns", totals.get("ledger_rows", 0)) or 0)
            except Exception:
                logger.debug("kanban usage summary (%s) failed", window_name, exc_info=True)

    # Cron overview
    cron_stats = {"total": 0, "enabled": 0}
    cron_mgr = getattr(runtime, "cron_manager", None)
    if cron_mgr is not None and callable(getattr(cron_mgr, "list_all", None)):
        try:
            all_crons = cron_mgr.list_all(include_disabled=True)
            user_crons = [
                c
                for c in all_crons
                if getattr(user, "is_admin", False) or getattr(c, "user_id", None) == user.id
            ]
            cron_stats["total"] = len(user_crons)
            cron_stats["enabled"] = sum(1 for c in user_crons if bool(getattr(c, "enabled", False)))
        except Exception:
            logger.debug("kanban cron stats lookup failed", exc_info=True)

    # Voice active provider info
    voice_status: dict[str, Any] = {"tts_provider": None, "tts_available": False}
    if services is not None:
        try:
            from octop.infra.voice.manager import VoiceManager

            vm = VoiceManager(
                settings_repo=services.settings_repo,
                voice_provider_repo=services.voice_provider_repo,
            )
            active = vm.get_active()
            tts_name = active.get("tts") if isinstance(active, dict) else None
            voice_status["tts_provider"] = tts_name
            voice_status["tts_available"] = bool(tts_name)
        except Exception:
            logger.debug("kanban voice status lookup failed", exc_info=True)

    return {
        "ts": time.time(),
        "agents": agents,
        "summary": {
            "agents_total": len(agents),
            "agents_online": sum(1 for a in agents if a["state"] == "running"),
            "agents_busy": sum(1 for a in agents if a["busy"]),
            "active_turns": len(active_turns),
            "cards_total": len(cards),
            "cards_in_progress": column_counts["in_progress"],
            "cards_review": column_counts["review"],
            "cards_blocked": column_counts["blocked"],
            "cards_ready": column_counts["ready"],
            "cards_done": column_counts["done"],
            "columns": column_counts,
        },
        "usage": {
            "today": usage_today,
            "last_7d": usage_7d,
        },
        "cron": cron_stats,
        "voice": voice_status,
        "events": store.list_events(user_id=user.id, board_id=board_id, limit=40),
    }
