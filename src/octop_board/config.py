"""Persistent configuration for Octop Board (~/.octop/board.config.json).

Precedence for runtime parameters:
    environment variable > config file (~/.octop/board.config.json) > built-in default
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

DEFAULT_NAV_ENABLED = True
DEFAULT_NAV_LABEL_ZH = "看板"
DEFAULT_NAV_LABEL_EN = "Board"
DEFAULT_NAV_LABELS_EXTRA: dict[str, str] = {
    "ja": "ボード",
    "ko": "보드",
    "fr": "Tableau",
    "de": "Board",
    "es": "Tablero",
    "pt": "Quadro",
    "ru": "Доска",
}
DEFAULT_NAV_PATH = "/board"
DEFAULT_NAV_GROUP = "top"
DEFAULT_NAV_ICON = "kanban"
DEFAULT_POLL_SECONDS = 3.0

MIN_POLL_SECONDS = 0.5
MAX_POLL_SECONDS = 60.0

VALID_NAV_GROUPS = frozenset({"top", "settings", "control", "admin"})
VALID_NAV_ICONS = frozenset(
    {"kanban", "layout-grid", "blocks", "activity", "gauge", "compass", "clipboard-list"}
)

_NAV_PATH_RE = re.compile(r"^/[a-z0-9][a-z0-9/_-]{0,63}$")

# Built-in Octop SPA / API prefixes that an extension page must not shadow.
RESERVED_PATH_PREFIXES = (
    "/api",
    "/ws",
    "/chat",
    "/experts",
    "/tasks",
    "/token-usage",
    "/personalization",
    "/connectors",
    "/skill-packages",
    "/knowledge-bases",
    "/bridge",
    "/workbench",
    "/remote-desktop",
    "/acp",
    "/admin",
    "/login",
    "/setup",
    "/share",
    "/assets",
)


def resolve_octop_home(explicit_home: Path | None = None) -> Path:
    if explicit_home is not None:
        return Path(explicit_home).expanduser()
    env_home = os.environ.get("OCTOP_HOME", "").strip()
    return Path(env_home).expanduser() if env_home else (Path.home() / ".octop")


def config_file_path(octop_home: Path | None = None) -> Path:
    return resolve_octop_home(octop_home) / "board.config.json"


def normalize_nav_path(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError("页面路径必须是字符串，例如 /board")
    path = raw.strip()
    if not path:
        return DEFAULT_NAV_PATH
    if not path.startswith("/"):
        path = "/" + path
    if len(path) > 1:
        path = path.rstrip("/")
    if "//" in path or ".." in path or _NAV_PATH_RE.fullmatch(path) is None:
        raise ValueError("页面路径格式无效，仅支持小写字母、数字、/、-、_，且以 / 开头（如 /board）")
    for prefix in RESERVED_PATH_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            raise ValueError(f"页面路径不能使用系统保留前缀 {prefix}")
    return path


def normalize_poll_seconds(raw: Any) -> float:
    if isinstance(raw, bool):
        raise ValueError("轮询间隔必须是数字")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("轮询间隔必须是有效数字（0.5 ~ 60 秒）") from exc
    if value < MIN_POLL_SECONDS or value > MAX_POLL_SECONDS:
        raise ValueError(f"轮询间隔需在 {MIN_POLL_SECONDS} ~ {MAX_POLL_SECONDS} 秒之间")
    return round(value, 2)


def normalize_db_path(raw: Any) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValueError("数据库路径必须是字符串")
    cleaned = raw.strip()
    if "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned:
        raise ValueError("数据库路径包含非法字符")
    if len(cleaned) > 512:
        raise ValueError("数据库路径过长（最多 512 字符）")
    return cleaned


def _normalize_label(raw: Any, fallback: str, field_label: str) -> str:
    if raw is None:
        return fallback
    if not isinstance(raw, str):
        raise ValueError(f"{field_label}必须是字符串")
    cleaned = raw.strip()
    if not cleaned:
        return fallback
    if "\n" in cleaned or "\r" in cleaned or "\x00" in cleaned:
        raise ValueError(f"{field_label}不能包含换行或非法字符")
    if len(cleaned) > 40:
        raise ValueError(f"{field_label}最多 40 个字符")
    return cleaned


@dataclass(frozen=True)
class BoardConfig:
    nav_enabled: bool = DEFAULT_NAV_ENABLED
    nav_label_zh: str = DEFAULT_NAV_LABEL_ZH
    nav_label_en: str = DEFAULT_NAV_LABEL_EN
    nav_path: str = DEFAULT_NAV_PATH
    nav_group: str = DEFAULT_NAV_GROUP
    nav_icon: str = DEFAULT_NAV_ICON
    db_path: str = ""
    poll_seconds: float = DEFAULT_POLL_SECONDS

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def validate_config_values(values: dict[str, Any], *, base: BoardConfig | None = None) -> BoardConfig:
    if not isinstance(values, dict):
        raise ValueError("设置参数必须是 JSON 对象")
    cur = base or BoardConfig()
    nav_enabled = bool(values["nav_enabled"]) if "nav_enabled" in values else cur.nav_enabled
    nav_label_zh = (
        _normalize_label(values["nav_label_zh"], DEFAULT_NAV_LABEL_ZH, "中文菜单名称")
        if "nav_label_zh" in values
        else cur.nav_label_zh
    )
    nav_label_en = (
        _normalize_label(values["nav_label_en"], DEFAULT_NAV_LABEL_EN, "英文菜单名称")
        if "nav_label_en" in values
        else cur.nav_label_en
    )
    nav_path = normalize_nav_path(values["nav_path"]) if "nav_path" in values else cur.nav_path
    nav_group = cur.nav_group
    if "nav_group" in values:
        g = str(values["nav_group"] or "").strip()
        if g not in VALID_NAV_GROUPS:
            raise ValueError("侧边栏分组无效，可选：top / control / settings / admin")
        nav_group = g
    nav_icon = cur.nav_icon
    if "nav_icon" in values:
        ic = str(values["nav_icon"] or "").strip()
        if ic not in VALID_NAV_ICONS:
            raise ValueError("图标名称无效")
        nav_icon = ic
    db_path = normalize_db_path(values["db_path"]) if "db_path" in values else cur.db_path
    poll_seconds = (
        normalize_poll_seconds(values["poll_seconds"]) if "poll_seconds" in values else cur.poll_seconds
    )
    return BoardConfig(
        nav_enabled=nav_enabled,
        nav_label_zh=nav_label_zh,
        nav_label_en=nav_label_en,
        nav_path=nav_path,
        nav_group=nav_group,
        nav_icon=nav_icon,
        db_path=db_path,
        poll_seconds=poll_seconds,
    )


def load_config(octop_home: Path | None = None) -> BoardConfig:
    path = config_file_path(octop_home)
    if not path.is_file():
        return BoardConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return BoardConfig()
    if not isinstance(raw, dict):
        return BoardConfig()
    # Tolerate partial/older files gracefully without crashing startup.
    merged: dict[str, Any] = {}
    for key in (
        "nav_enabled",
        "nav_label_zh",
        "nav_label_en",
        "nav_path",
        "nav_group",
        "nav_icon",
        "db_path",
        "poll_seconds",
    ):
        if key in raw:
            merged[key] = raw[key]
    try:
        return validate_config_values(merged)
    except ValueError:
        return BoardConfig()


def save_config(cfg: BoardConfig, octop_home: Path | None = None) -> Path:
    path = config_file_path(octop_home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def resolve_effective_db_path(
    cfg: BoardConfig | None = None, octop_home: Path | None = None
) -> tuple[Path, str | None]:
    """Return ``(effective_db_path, env_override_value_or_none)``."""
    env_db = os.environ.get("OCTOP_BOARD_DB", "").strip()
    if env_db:
        return Path(env_db).expanduser(), env_db
    loaded = cfg if cfg is not None else load_config(octop_home)
    if loaded.db_path:
        return Path(loaded.db_path).expanduser(), None
    return resolve_octop_home(octop_home) / "board.db", None


def resolve_effective_poll_seconds(
    cfg: BoardConfig | None = None, octop_home: Path | None = None
) -> tuple[float, str | None]:
    """Return ``(effective_poll_seconds, env_override_value_or_none)``."""
    env_raw = os.environ.get("OCTOP_BOARD_POLL_SECONDS", "").strip()
    if env_raw:
        try:
            parsed = float(env_raw)
            clamped = max(MIN_POLL_SECONDS, min(MAX_POLL_SECONDS, round(parsed, 2)))
            return clamped, env_raw
        except ValueError:
            pass
    loaded = cfg if cfg is not None else load_config(octop_home)
    return loaded.poll_seconds, None


def build_settings_payload(
    *,
    octop_home: Path | None = None,
    mounted_path: str | None = None,
    active_db_path: Path | None = None,
    active_poll_seconds: float | None = None,
) -> dict[str, Any]:
    cfg = load_config(octop_home)
    eff_db, env_db = resolve_effective_db_path(cfg, octop_home)
    eff_poll, env_poll = resolve_effective_poll_seconds(cfg, octop_home)
    default_db = resolve_octop_home(octop_home) / "board.db"
    cur_mounted = mounted_path or DEFAULT_NAV_PATH
    cur_db = active_db_path or eff_db
    cur_poll = active_poll_seconds if active_poll_seconds is not None else eff_poll
    return {
        "config": cfg.to_dict(),
        "effective": {
            "db_path": str(eff_db),
            "active_db_path": str(cur_db),
            "default_db_path": str(default_db),
            "poll_seconds": eff_poll,
            "active_poll_seconds": cur_poll,
            "mounted_path": cur_mounted,
            "config_path": str(config_file_path(octop_home)),
        },
        "env_overrides": {
            "db_path": env_db,
            "poll_seconds": env_poll,
        },
        "restart_required": {
            "nav_path": cfg.nav_path != cur_mounted,
            "db_path": str(eff_db.resolve(strict=False)) != str(cur_db.resolve(strict=False)),
        },
    }
