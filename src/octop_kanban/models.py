"""Domain constants, typed payloads, and validation helpers for Octop Kanban."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

ColumnName = Literal[
    "triage",
    "todo",
    "ready",
    "in_progress",
    "review",
    "blocked",
    "done",
]

PriorityName = Literal["low", "medium", "high", "urgent"]

AssigneeType = Literal["agent", "human", "unassigned"]

VoiceEngine = Literal["octop_tts", "browser", "auto"]

COLUMNS: tuple[ColumnName, ...] = (
    "triage",
    "todo",
    "ready",
    "in_progress",
    "review",
    "blocked",
    "done",
)

PRIORITIES: tuple[PriorityName, ...] = ("low", "medium", "high", "urgent")

ASSIGNEE_TYPES: tuple[AssigneeType, ...] = ("agent", "human", "unassigned")

VOICE_ENGINES: tuple[VoiceEngine, ...] = ("auto", "octop_tts", "browser")

COLUMN_LABELS_ZH: dict[str, str] = {
    "triage": "待梳理",
    "todo": "待办",
    "ready": "就绪",
    "in_progress": "执行中",
    "review": "待验收",
    "blocked": "已阻塞",
    "done": "已完成",
}

COLUMN_LABELS_EN: dict[str, str] = {
    "triage": "Triage",
    "todo": "Todo",
    "ready": "Ready",
    "in_progress": "In Progress",
    "review": "Review",
    "blocked": "Blocked",
    "done": "Done",
}

PRIORITY_ORDER: dict[str, int] = {
    "urgent": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
}


def normalize_column(value: str | None, *, default: ColumnName = "todo") -> ColumnName:
    cleaned = (value or "").strip().lower()
    if not cleaned:
        return default
    if cleaned not in COLUMNS:
        raise ValueError(f"invalid column: {value!r}; expected one of {', '.join(COLUMNS)}")
    return cleaned  # type: ignore[return-value]


def normalize_priority(value: str | None, *, default: PriorityName = "medium") -> PriorityName:
    cleaned = (value or "").strip().lower()
    if not cleaned:
        return default
    if cleaned not in PRIORITIES:
        raise ValueError(f"invalid priority: {value!r}; expected one of {', '.join(PRIORITIES)}")
    return cleaned  # type: ignore[return-value]


def normalize_assignee_type(value: str | None, assignee_id: str | None) -> AssigneeType:
    cleaned = (value or "").strip().lower()
    if cleaned in ASSIGNEE_TYPES:
        return cleaned  # type: ignore[return-value]
    if (assignee_id or "").strip():
        return "agent"
    return "unassigned"


@dataclass
class VoiceSettings:
    enabled: bool = True
    engine: VoiceEngine = "auto"
    speed: float = 1.0
    default_voice_id: str = ""
    announce_p0: bool = True
    announce_p1: bool = True
    announce_p2: bool = False
    coalesce_window_ms: int = 4000
    quiet_hours_enabled: bool = False
    quiet_start: str = "23:00"
    quiet_end: str = "08:00"
    agent_voices: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "engine": self.engine,
            "speed": self.speed,
            "default_voice_id": self.default_voice_id,
            "announce_p0": self.announce_p0,
            "announce_p1": self.announce_p1,
            "announce_p2": self.announce_p2,
            "coalesce_window_ms": self.coalesce_window_ms,
            "quiet_hours_enabled": self.quiet_hours_enabled,
            "quiet_start": self.quiet_start,
            "quiet_end": self.quiet_end,
            "agent_voices": dict(self.agent_voices),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> VoiceSettings:
        if not isinstance(raw, dict):
            return cls()
        engine = str(raw.get("engine") or "auto").strip().lower()
        if engine not in VOICE_ENGINES:
            engine = "auto"
        try:
            speed = float(raw.get("speed", 1.0))
        except (TypeError, ValueError):
            speed = 1.0
        speed = max(0.5, min(2.0, round(speed, 2)))
        try:
            window = int(raw.get("coalesce_window_ms", 4000))
        except (TypeError, ValueError):
            window = 4000
        window = max(0, min(30000, window))
        raw_voices = raw.get("agent_voices")
        agent_voices: dict[str, str] = {}
        if isinstance(raw_voices, dict):
            for k, v in raw_voices.items():
                ks = str(k or "").strip()
                vs = str(v or "").strip()
                if ks and vs:
                    agent_voices[ks] = vs
        return cls(
            enabled=bool(raw.get("enabled", True)),
            engine=engine,  # type: ignore[arg-type]
            speed=speed,
            default_voice_id=str(raw.get("default_voice_id") or "").strip(),
            announce_p0=bool(raw.get("announce_p0", True)),
            announce_p1=bool(raw.get("announce_p1", True)),
            announce_p2=bool(raw.get("announce_p2", False)),
            coalesce_window_ms=window,
            quiet_hours_enabled=bool(raw.get("quiet_hours_enabled", False)),
            quiet_start=str(raw.get("quiet_start") or "23:00").strip()[:5] or "23:00",
            quiet_end=str(raw.get("quiet_end") or "08:00").strip()[:5] or "08:00",
            agent_voices=agent_voices,
        )
