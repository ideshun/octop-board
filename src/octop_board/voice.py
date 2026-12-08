"""Voice announcement policy, quiet-hour checks, and concise speech synthesis scripts."""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any

from octop_board.models import COLUMN_LABELS_ZH, VoiceSettings

_MARKDOWN_STRIP_RE = re.compile(r"[`*_#>~\[\]\(\)]+")
_WHITESPACE_RE = re.compile(r"\s+")


def _parse_hhmm(value: str) -> int | None:
    parts = value.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def is_in_quiet_hours(settings: VoiceSettings, *, now: _dt.datetime | None = None) -> bool:
    if not settings.quiet_hours_enabled:
        return False
    start_m = _parse_hhmm(settings.quiet_start)
    end_m = _parse_hhmm(settings.quiet_end)
    if start_m is None or end_m is None or start_m == end_m:
        return False
    current = now or _dt.datetime.now()
    cur_m = current.hour * 60 + current.minute
    if start_m < end_m:
        return start_m <= cur_m < end_m
    return cur_m >= start_m or cur_m < end_m


def clean_speech_excerpt(text: str, *, max_chars: int = 56) -> str:
    cleaned = _MARKDOWN_STRIP_RE.sub(" ", text or "")
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 1].rstrip() + "…"


def classify_event_priority(event_type: str) -> str:
    if event_type in {
        "card.failed",
        "card.blocked",
        "card.hitl_required",
        "agent.error",
    }:
        return "P0"
    if event_type in {
        "card.completed",
        "card.review_ready",
        "card.dispatched",
        "card.decomposed",
    }:
        return "P1"
    return "P2"


def format_announcement_text(
    event_type: str,
    *,
    card: dict[str, Any] | None = None,
    actor: str = "",
    detail: str = "",
) -> str:
    title = clean_speech_excerpt(str((card or {}).get("title") or "任务"), max_chars=28)
    agent = (
        str((card or {}).get("assignee_name") or "").strip()
        or actor.strip()
        or str((card or {}).get("assignee_id") or "").strip()
        or "专家"
    )
    excerpt = clean_speech_excerpt(detail, max_chars=52) if detail else ""

    if event_type == "card.hitl_required":
        return f"请注意，{agent}执行任务「{title}」需要人工审批，请前往处理。"
    if event_type == "card.failed":
        suffix = f"，原因：{excerpt}" if excerpt else ""
        return f"告警，{agent}执行任务「{title}」失败{suffix}。"
    if event_type == "card.blocked":
        suffix = f"，原因：{excerpt}" if excerpt else ""
        return f"提示，任务「{title}」已阻塞{suffix}。"
    if event_type == "card.review_ready":
        suffix = f"。摘要：{excerpt}" if excerpt else ""
        return f"{agent}已完成任务「{title}」，等待您验收{suffix}。"
    if event_type == "card.completed":
        suffix = f"。{excerpt}" if excerpt else ""
        return f"任务「{title}」已完成{suffix}。"
    if event_type == "card.decomposed":
        suffix = f"，{excerpt}" if excerpt else ""
        return f"已完成任务「{title}」的智能梳理拆解{suffix}。"
    if event_type == "card.dispatched":
        return f"已将任务「{title}」派发给{agent}开始执行。"
    if event_type == "card.moved":
        col = str((card or {}).get("column") or "")
        col_label = COLUMN_LABELS_ZH.get(col, col)
        return f"任务「{title}」已移动到{col_label}。"
    if event_type == "card.created":
        return f"新任务「{title}」已加入看板。"
    if excerpt:
        return excerpt
    return f"看板事件：{event_type}"


def build_announcement(
    *,
    event_type: str,
    settings: VoiceSettings,
    card: dict[str, Any] | None = None,
    actor: str = "",
    detail: str = "",
    force: bool = False,
    now: _dt.datetime | None = None,
) -> dict[str, Any] | None:
    """Return a structured voice announcement payload, or ``None`` if suppressed."""
    if not force:
        if not settings.enabled:
            return None
        if is_in_quiet_hours(settings, now=now):
            return None

    priority = classify_event_priority(event_type)
    if not force:
        if priority == "P0" and not settings.announce_p0:
            return None
        if priority == "P1" and not settings.announce_p1:
            return None
        if priority == "P2" and not settings.announce_p2:
            return None

    text = format_announcement_text(event_type, card=card, actor=actor, detail=detail)
    agent_id = str((card or {}).get("assignee_id") or "").strip()
    voice_id = settings.agent_voices.get(agent_id) or settings.default_voice_id or None

    return {
        "priority": priority,
        "event_type": event_type,
        "text": text,
        "engine": settings.engine,
        "speed": settings.speed,
        "voice_id": voice_id,
        "card_id": (card or {}).get("id", ""),
        "agent_id": agent_id,
        "coalesce_window_ms": settings.coalesce_window_ms,
    }
