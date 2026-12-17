"""SQLite (WAL) persistence for boards, cards, comments, events, and voice settings."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from octop_board.models import (
    PRIORITY_ORDER,
    VoiceSettings,
    normalize_assignee_type,
    normalize_column,
    normalize_priority,
)


def default_db_path() -> Path:
    env_path = os.environ.get("OCTOP_BOARD_DB", "").strip()
    if env_path:
        return Path(env_path).expanduser()
    octop_home = os.environ.get("OCTOP_HOME", "").strip()
    base = Path(octop_home).expanduser() if octop_home else (Path.home() / ".octop")
    return base / "board.db"


def _now() -> float:
    return time.time()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _json_loads_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except Exception:
        pass
    return []


def _json_loads_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    return {}


class KanbanStore:
    """Thread-safe SQLite store for Octop Kanban."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=15.0)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA foreign_keys=ON")
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS boards (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    wip_limit_per_agent INTEGER NOT NULL DEFAULT 1,
                    auto_dispatch INTEGER NOT NULL DEFAULT 1,
                    triage_agent_id TEXT NOT NULL DEFAULT '',
                    triage_auto_decompose INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_boards_user ON boards(user_id);

                CREATE TABLE IF NOT EXISTS cards (
                    id TEXT PRIMARY KEY,
                    board_id TEXT NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
                    user_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    column_name TEXT NOT NULL DEFAULT 'todo',
                    priority TEXT NOT NULL DEFAULT 'medium',
                    position INTEGER NOT NULL DEFAULT 0,
                    assignee_type TEXT NOT NULL DEFAULT 'unassigned',
                    assignee_id TEXT NOT NULL DEFAULT '',
                    assignee_name TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    depends_on_json TEXT NOT NULL DEFAULT '[]',
                    auto_dispatch INTEGER NOT NULL DEFAULT 1,
                    allow_all_tools INTEGER NOT NULL DEFAULT 0,
                    model_ref TEXT NOT NULL DEFAULT '',
                    thread_id TEXT NOT NULL DEFAULT '',
                    session_key TEXT NOT NULL DEFAULT '',
                    run_status TEXT NOT NULL DEFAULT 'idle',
                    run_count INTEGER NOT NULL DEFAULT 0,
                    last_summary TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    artifacts_json TEXT NOT NULL DEFAULT '[]',
                    started_at REAL,
                    completed_at REAL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cards_board_col ON cards(board_id, column_name);
                CREATE INDEX IF NOT EXISTS idx_cards_user ON cards(user_id);
                CREATE INDEX IF NOT EXISTS idx_cards_assignee ON cards(assignee_type, assignee_id);

                CREATE TABLE IF NOT EXISTS card_comments (
                    id TEXT PRIMARY KEY,
                    card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                    user_id INTEGER NOT NULL,
                    author_type TEXT NOT NULL DEFAULT 'human',
                    author_id TEXT NOT NULL DEFAULT '',
                    author_name TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_comments_card ON card_comments(card_id, created_at);

                CREATE TABLE IF NOT EXISTS card_events (
                    id TEXT PRIMARY KEY,
                    board_id TEXT NOT NULL,
                    card_id TEXT NOT NULL DEFAULT '',
                    user_id INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    severity TEXT NOT NULL DEFAULT 'info',
                    actor TEXT NOT NULL DEFAULT '',
                    message TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_events_user_time ON card_events(user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS user_settings (
                    user_id INTEGER PRIMARY KEY,
                    voice_json TEXT NOT NULL DEFAULT '{}',
                    ui_prefs_json TEXT NOT NULL DEFAULT '{}',
                    updated_at REAL NOT NULL
                );
                """
            )
            board_cols = {r["name"] for r in conn.execute("PRAGMA table_info(boards)").fetchall()}
            if "triage_agent_id" not in board_cols:
                conn.execute("ALTER TABLE boards ADD COLUMN triage_agent_id TEXT NOT NULL DEFAULT ''")
            if "triage_auto_decompose" not in board_cols:
                conn.execute("ALTER TABLE boards ADD COLUMN triage_auto_decompose INTEGER NOT NULL DEFAULT 0")
            settings_cols = {r["name"] for r in conn.execute("PRAGMA table_info(user_settings)").fetchall()}
            if "ui_prefs_json" not in settings_cols:
                conn.execute("ALTER TABLE user_settings ADD COLUMN ui_prefs_json TEXT NOT NULL DEFAULT '{}'")

    # ------------------------------------------------------------------
    # Boards
    # ------------------------------------------------------------------

    def _board_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        keys = row.keys()
        return {
            "id": row["id"],
            "user_id": int(row["user_id"]),
            "name": row["name"],
            "description": row["description"],
            "wip_limit_per_agent": int(row["wip_limit_per_agent"]),
            "auto_dispatch": bool(row["auto_dispatch"]),
            "triage_agent_id": row["triage_agent_id"] if "triage_agent_id" in keys else "",
            "triage_auto_decompose": (
                bool(row["triage_auto_decompose"]) if "triage_auto_decompose" in keys else False
            ),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def ensure_default_board(self, user_id: int) -> dict[str, Any]:
        existing = self.list_boards(user_id)
        if existing:
            return existing[0]
        return self.create_board(
            user_id=user_id,
            name="Mission Control",
            description="默认多专家协作任务看板",
            wip_limit_per_agent=1,
            auto_dispatch=True,
        )

    def list_boards(self, user_id: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM boards WHERE user_id = ? ORDER BY created_at ASC",
                (user_id,),
            ).fetchall()
            return [self._board_dict(r) for r in rows]

    def get_board(self, board_id: str, *, user_id: int | None = None) -> dict[str, Any] | None:
        with self._connect() as conn:
            if user_id is None:
                row = conn.execute("SELECT * FROM boards WHERE id = ?", (board_id,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM boards WHERE id = ? AND user_id = ?",
                    (board_id, user_id),
                ).fetchone()
            return self._board_dict(row) if row is not None else None

    def create_board(
        self,
        *,
        user_id: int,
        name: str,
        description: str = "",
        wip_limit_per_agent: int = 1,
        auto_dispatch: bool = True,
        triage_agent_id: str = "",
        triage_auto_decompose: bool = False,
    ) -> dict[str, Any]:
        title = name.strip()
        if not title:
            raise ValueError("board name cannot be empty")
        board_id = _new_id("brd")
        now = _now()
        wip = max(1, min(10, int(wip_limit_per_agent)))
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO boards (
                    id, user_id, name, description, wip_limit_per_agent, auto_dispatch,
                    triage_agent_id, triage_auto_decompose, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    board_id,
                    user_id,
                    title,
                    description.strip(),
                    wip,
                    int(bool(auto_dispatch)),
                    triage_agent_id.strip(),
                    int(bool(triage_auto_decompose)),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM boards WHERE id = ?", (board_id,)).fetchone()
            assert row is not None
            return self._board_dict(row)

    def update_board(
        self,
        board_id: str,
        *,
        user_id: int,
        name: str | None = None,
        description: str | None = None,
        wip_limit_per_agent: int | None = None,
        auto_dispatch: bool | None = None,
        triage_agent_id: str | None = None,
        triage_auto_decompose: bool | None = None,
    ) -> dict[str, Any] | None:
        current = self.get_board(board_id, user_id=user_id)
        if current is None:
            return None
        new_name = current["name"] if name is None else name.strip()
        if not new_name:
            raise ValueError("board name cannot be empty")
        new_desc = current["description"] if description is None else description.strip()
        new_wip = (
            current["wip_limit_per_agent"]
            if wip_limit_per_agent is None
            else max(1, min(10, int(wip_limit_per_agent)))
        )
        new_auto = current["auto_dispatch"] if auto_dispatch is None else bool(auto_dispatch)
        new_triage_agent = current["triage_agent_id"] if triage_agent_id is None else triage_agent_id.strip()
        new_triage_auto = (
            current["triage_auto_decompose"] if triage_auto_decompose is None else bool(triage_auto_decompose)
        )
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE boards
                SET name = ?, description = ?, wip_limit_per_agent = ?, auto_dispatch = ?,
                    triage_agent_id = ?, triage_auto_decompose = ?, updated_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (
                    new_name,
                    new_desc,
                    new_wip,
                    int(new_auto),
                    new_triage_agent,
                    int(new_triage_auto),
                    now,
                    board_id,
                    user_id,
                ),
            )
            row = conn.execute("SELECT * FROM boards WHERE id = ?", (board_id,)).fetchone()
            return self._board_dict(row) if row is not None else None

    def delete_board(self, board_id: str, *, user_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM boards WHERE id = ? AND user_id = ?",
                (board_id, user_id),
            )
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Cards
    # ------------------------------------------------------------------

    def _card_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "board_id": row["board_id"],
            "user_id": int(row["user_id"]),
            "title": row["title"],
            "description": row["description"],
            "column": row["column_name"],
            "priority": row["priority"],
            "position": int(row["position"]),
            "assignee_type": row["assignee_type"],
            "assignee_id": row["assignee_id"],
            "assignee_name": row["assignee_name"],
            "tags": _json_loads_list(row["tags_json"]),
            "depends_on": _json_loads_list(row["depends_on_json"]),
            "auto_dispatch": bool(row["auto_dispatch"]),
            "allow_all_tools": bool(row["allow_all_tools"]),
            "model_ref": row["model_ref"],
            "thread_id": row["thread_id"],
            "session_key": row["session_key"],
            "run_status": row["run_status"],
            "run_count": int(row["run_count"]),
            "last_summary": row["last_summary"],
            "last_error": row["last_error"],
            "artifacts": _json_loads_list(row["artifacts_json"]),
            "started_at": float(row["started_at"]) if row["started_at"] is not None else None,
            "completed_at": float(row["completed_at"]) if row["completed_at"] is not None else None,
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def list_cards(
        self,
        *,
        user_id: int | None = None,
        board_id: str | None = None,
        column: str | None = None,
        assignee_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if user_id is not None:
            clauses.append("user_id = ?")
            params.append(user_id)
        if board_id:
            clauses.append("board_id = ?")
            params.append(board_id)
        if column:
            clauses.append("column_name = ?")
            params.append(normalize_column(column))
        if assignee_id:
            clauses.append("assignee_id = ?")
            params.append(assignee_id.strip())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM cards {where} ORDER BY position ASC, updated_at DESC",
                tuple(params),
            ).fetchall()
            cards = [self._card_dict(r) for r in rows]
        cards.sort(
            key=lambda c: (
                c["position"],
                PRIORITY_ORDER.get(c["priority"], 9),
                -c["updated_at"],
            )
        )
        return cards

    def get_card(self, card_id: str, *, user_id: int | None = None) -> dict[str, Any] | None:
        with self._connect() as conn:
            if user_id is None:
                row = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM cards WHERE id = ? AND user_id = ?",
                    (card_id, user_id),
                ).fetchone()
            return self._card_dict(row) if row is not None else None

    def create_card(
        self,
        *,
        board_id: str,
        user_id: int,
        title: str,
        description: str = "",
        column: str = "todo",
        priority: str = "medium",
        assignee_type: str | None = None,
        assignee_id: str = "",
        assignee_name: str = "",
        tags: list[str] | None = None,
        depends_on: list[str] | None = None,
        auto_dispatch: bool = True,
        allow_all_tools: bool = False,
        model_ref: str = "",
    ) -> dict[str, Any]:
        cleaned_title = title.strip()
        if not cleaned_title:
            raise ValueError("card title cannot be empty")
        col = normalize_column(column)
        prio = normalize_priority(priority)
        aid = assignee_id.strip()
        atype = normalize_assignee_type(assignee_type, aid)
        if atype == "unassigned":
            aid = ""
        card_id = _new_id("crd")
        now = _now()
        with self._connect() as conn:
            pos_row = conn.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 AS next_pos FROM cards WHERE board_id = ? AND column_name = ?",
                (board_id, col),
            ).fetchone()
            next_pos = int(pos_row["next_pos"]) if pos_row else 0
            conn.execute(
                """
                INSERT INTO cards (
                    id, board_id, user_id, title, description, column_name, priority, position,
                    assignee_type, assignee_id, assignee_name, tags_json, depends_on_json,
                    auto_dispatch, allow_all_tools, model_ref,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    card_id,
                    board_id,
                    user_id,
                    cleaned_title,
                    description.strip(),
                    col,
                    prio,
                    next_pos,
                    atype,
                    aid,
                    assignee_name.strip(),
                    _json_dumps([str(t).strip() for t in (tags or []) if str(t).strip()]),
                    _json_dumps([str(d).strip() for d in (depends_on or []) if str(d).strip()]),
                    int(bool(auto_dispatch)),
                    int(bool(allow_all_tools)),
                    model_ref.strip(),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
            assert row is not None
            return self._card_dict(row)

    def update_card(
        self,
        card_id: str,
        *,
        user_id: int | None = None,
        fields: dict[str, Any],
    ) -> dict[str, Any] | None:
        current = self.get_card(card_id, user_id=user_id)
        if current is None:
            return None

        updates: dict[str, Any] = {}
        if "title" in fields and fields["title"] is not None:
            title = str(fields["title"]).strip()
            if not title:
                raise ValueError("card title cannot be empty")
            updates["title"] = title
        if "description" in fields and fields["description"] is not None:
            updates["description"] = str(fields["description"]).strip()
        if "column" in fields and fields["column"] is not None:
            updates["column_name"] = normalize_column(str(fields["column"]))
        if "priority" in fields and fields["priority"] is not None:
            updates["priority"] = normalize_priority(str(fields["priority"]))
        if "position" in fields and fields["position"] is not None:
            updates["position"] = int(fields["position"])

        if "assignee_type" in fields or "assignee_id" in fields:
            aid = (
                str(fields["assignee_id"]).strip()
                if "assignee_id" in fields and fields["assignee_id"] is not None
                else current["assignee_id"]
            )
            raw_type = fields.get("assignee_type") if "assignee_type" in fields else current["assignee_type"]
            atype = normalize_assignee_type(raw_type, aid)
            if atype == "unassigned":
                aid = ""
            updates["assignee_type"] = atype
            updates["assignee_id"] = aid
        if "assignee_name" in fields and fields["assignee_name"] is not None:
            updates["assignee_name"] = str(fields["assignee_name"]).strip()
        if "tags" in fields and fields["tags"] is not None:
            updates["tags_json"] = _json_dumps([str(t).strip() for t in fields["tags"] if str(t).strip()])
        if "depends_on" in fields and fields["depends_on"] is not None:
            updates["depends_on_json"] = _json_dumps(
                [str(d).strip() for d in fields["depends_on"] if str(d).strip()]
            )
        if "auto_dispatch" in fields and fields["auto_dispatch"] is not None:
            updates["auto_dispatch"] = int(bool(fields["auto_dispatch"]))
        if "allow_all_tools" in fields and fields["allow_all_tools"] is not None:
            updates["allow_all_tools"] = int(bool(fields["allow_all_tools"]))
        if "model_ref" in fields and fields["model_ref"] is not None:
            updates["model_ref"] = str(fields["model_ref"]).strip()
        if "thread_id" in fields and fields["thread_id"] is not None:
            updates["thread_id"] = str(fields["thread_id"]).strip()
        if "session_key" in fields and fields["session_key"] is not None:
            updates["session_key"] = str(fields["session_key"]).strip()
        if "run_status" in fields and fields["run_status"] is not None:
            updates["run_status"] = str(fields["run_status"]).strip()
        if "run_count" in fields and fields["run_count"] is not None:
            updates["run_count"] = int(fields["run_count"])
        if "last_summary" in fields and fields["last_summary"] is not None:
            updates["last_summary"] = str(fields["last_summary"]).strip()
        if "last_error" in fields and fields["last_error"] is not None:
            updates["last_error"] = str(fields["last_error"]).strip()
        if "artifacts" in fields and fields["artifacts"] is not None:
            updates["artifacts_json"] = _json_dumps(
                [str(a).strip() for a in fields["artifacts"] if str(a).strip()]
            )
        if "started_at" in fields:
            updates["started_at"] = fields["started_at"]
        if "completed_at" in fields:
            updates["completed_at"] = fields["completed_at"]

        if not updates:
            return current

        updates["updated_at"] = _now()
        set_sql = ", ".join(f"{col} = ?" for col in updates)
        params = list(updates.values()) + [card_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE cards SET {set_sql} WHERE id = ?", tuple(params))
            row = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
            return self._card_dict(row) if row is not None else None

    def delete_card(self, card_id: str, *, user_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM cards WHERE id = ? AND user_id = ?",
                (card_id, user_id),
            )
            return cur.rowcount > 0

    def list_ready_dispatch_candidates(self) -> list[dict[str, Any]]:
        """Return cards in ``ready`` column with auto_dispatch enabled and assigned to an agent."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT c.*, b.wip_limit_per_agent AS board_wip_limit
                FROM cards c
                JOIN boards b ON b.id = c.board_id
                WHERE c.column_name = 'ready'
                  AND c.assignee_type = 'agent'
                  AND c.assignee_id != ''
                  AND c.auto_dispatch = 1
                  AND b.auto_dispatch = 1
                  AND c.run_status NOT IN ('running', 'queued')
                ORDER BY c.position ASC, c.created_at ASC
                """
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = self._card_dict(r)
                d["_board_wip_limit"] = int(r["board_wip_limit"])
                out.append(d)
        out.sort(key=lambda c: (PRIORITY_ORDER.get(c["priority"], 9), c["position"], c["created_at"]))
        return out

    def list_triage_decompose_candidates(self) -> list[dict[str, Any]]:
        """Return idle cards in ``triage`` on boards with ``triage_auto_decompose=1``."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT c.*, b.triage_agent_id AS board_triage_agent_id
                FROM cards c
                JOIN boards b ON b.id = c.board_id
                WHERE c.column_name = 'triage'
                  AND b.triage_auto_decompose = 1
                  AND c.run_status = 'idle'
                ORDER BY c.position ASC, c.created_at ASC
                """
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = self._card_dict(r)
                d["_board_triage_agent_id"] = str(r["board_triage_agent_id"] or "")
                out.append(d)
            return out

    def count_running_cards_for_agent(self, agent_id: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM cards
                WHERE assignee_type = 'agent'
                  AND assignee_id = ?
                  AND run_status IN ('running', 'queued')
                """,
                (agent_id,),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def are_dependencies_done(self, card: dict[str, Any]) -> bool:
        deps = card.get("depends_on") or []
        if not deps:
            return True
        placeholders = ",".join("?" for _ in deps)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT id, column_name FROM cards WHERE id IN ({placeholders})",
                tuple(deps),
            ).fetchall()
            done_ids = {r["id"] for r in rows if r["column_name"] == "done"}
        return all(dep in done_ids for dep in deps)

    def reset_orphaned_running_cards(self) -> int:
        """On server boot, clear stale 'running'/'queued' states from an abrupt shutdown."""
        now = _now()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE cards
                SET run_status = 'interrupted',
                    column_name = CASE WHEN column_name = 'in_progress' THEN 'blocked' ELSE column_name END,
                    last_error = CASE WHEN last_error = '' THEN '服务重启，任务执行中断，可手动重试' ELSE last_error END,
                    updated_at = ?
                WHERE run_status IN ('running', 'queued')
                """,
                (now,),
            )
            return cur.rowcount

    # ------------------------------------------------------------------
    # Comments & Events
    # ------------------------------------------------------------------

    def list_comments(self, card_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM card_comments WHERE card_id = ? ORDER BY created_at ASC",
                (card_id,),
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "card_id": r["card_id"],
                    "user_id": int(r["user_id"]),
                    "author_type": r["author_type"],
                    "author_id": r["author_id"],
                    "author_name": r["author_name"],
                    "body": r["body"],
                    "created_at": float(r["created_at"]),
                }
                for r in rows
            ]

    def add_comment(
        self,
        *,
        card_id: str,
        user_id: int,
        body: str,
        author_type: str = "human",
        author_id: str = "",
        author_name: str = "",
    ) -> dict[str, Any]:
        cleaned = body.strip()
        if not cleaned:
            raise ValueError("comment body cannot be empty")
        cid = _new_id("cmt")
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO card_comments (
                    id, card_id, user_id, author_type, author_id, author_name, body, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cid, card_id, user_id, author_type, author_id, author_name, cleaned, now),
            )
            return {
                "id": cid,
                "card_id": card_id,
                "user_id": user_id,
                "author_type": author_type,
                "author_id": author_id,
                "author_name": author_name,
                "body": cleaned,
                "created_at": now,
            }

    def record_event(
        self,
        *,
        board_id: str,
        user_id: int,
        event_type: str,
        message: str,
        card_id: str = "",
        severity: str = "info",
        actor: str = "",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        eid = _new_id("evt")
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO card_events (
                    id, board_id, card_id, user_id, event_type, severity, actor, message,
                    payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eid,
                    board_id,
                    card_id,
                    user_id,
                    event_type,
                    severity,
                    actor,
                    message,
                    _json_dumps(payload or {}),
                    now,
                ),
            )
        return {
            "id": eid,
            "board_id": board_id,
            "card_id": card_id,
            "user_id": user_id,
            "event_type": event_type,
            "severity": severity,
            "actor": actor,
            "message": message,
            "payload": payload or {},
            "created_at": now,
        }

    def list_events(
        self,
        *,
        user_id: int,
        board_id: str | None = None,
        limit: int = 80,
    ) -> list[dict[str, Any]]:
        capped = max(1, min(300, int(limit)))
        with self._connect() as conn:
            if board_id:
                rows = conn.execute(
                    """
                    SELECT * FROM card_events
                    WHERE user_id = ? AND board_id = ?
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (user_id, board_id, capped),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM card_events
                    WHERE user_id = ?
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (user_id, capped),
                ).fetchall()
        return [
            {
                "id": r["id"],
                "board_id": r["board_id"],
                "card_id": r["card_id"],
                "user_id": int(r["user_id"]),
                "event_type": r["event_type"],
                "severity": r["severity"],
                "actor": r["actor"],
                "message": r["message"],
                "payload": _json_loads_dict(r["payload_json"]),
                "created_at": float(r["created_at"]),
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Voice settings
    # ------------------------------------------------------------------

    def get_voice_settings(self, user_id: int) -> VoiceSettings:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT voice_json FROM user_settings WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if row is None:
                return VoiceSettings()
            return VoiceSettings.from_dict(_json_loads_dict(row["voice_json"]))

    def save_voice_settings(self, user_id: int, data: dict[str, Any]) -> VoiceSettings:
        merged = self.get_voice_settings(user_id).to_dict()
        merged.update(data)
        settings = VoiceSettings.from_dict(merged)
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_settings (user_id, voice_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET voice_json = excluded.voice_json, updated_at = excluded.updated_at
                """,
                (user_id, _json_dumps(settings.to_dict()), now),
            )
        return settings

    # ------------------------------------------------------------------
    # Per-user UI preferences (used in sandboxed iframe plugin-app mode)
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_ui_prefs(raw: dict[str, Any]) -> dict[str, Any]:
        layout = str(raw.get("layout_mode") or "two-row").strip()
        if layout not in ("two-row", "single-row"):
            layout = "two-row"
        return {
            "layout_mode": layout,
            "feed_open": bool(raw.get("feed_open", False)),
            "strip_collapsed": bool(raw.get("strip_collapsed", False)),
            "voice_enabled": bool(raw.get("voice_enabled", False)),
        }

    def get_ui_prefs(self, user_id: int) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT ui_prefs_json FROM user_settings WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if row is None:
                return self._normalize_ui_prefs({})
            return self._normalize_ui_prefs(_json_loads_dict(row["ui_prefs_json"]))

    def save_ui_prefs(self, user_id: int, patch: dict[str, Any]) -> dict[str, Any]:
        merged = self.get_ui_prefs(user_id)
        if isinstance(patch, dict):
            for key in ("layout_mode", "feed_open", "strip_collapsed", "voice_enabled"):
                if key in patch:
                    merged[key] = patch[key]
        normalized = self._normalize_ui_prefs(merged)
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_settings (user_id, ui_prefs_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE
                SET ui_prefs_json = excluded.ui_prefs_json, updated_at = excluded.updated_at
                """,
                (user_id, _json_dumps(normalized), now),
            )
        return normalized
