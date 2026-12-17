"""FastAPI REST, WebSocket, and SPA routes mounted by the Octop Board extension."""

from __future__ import annotations

import asyncio
import base64
import json
import mimetypes
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from octop_board.dispatcher import KanbanDispatcher, polish_task_description
from octop_board.events import KanbanEventHub
from octop_board.models import COLUMNS, PRIORITIES
from octop_board.store import KanbanStore
from octop_board.telemetry import (
    build_telemetry_snapshot,
    enrich_cards_with_usage,
    list_available_models,
)
from octop_board.voice import build_announcement

WEB_DIR = Path(__file__).parent / "web"


class BoardCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    wip_limit_per_agent: int = Field(default=1, ge=1, le=10)
    auto_dispatch: bool = True
    triage_agent_id: str = ""
    triage_auto_decompose: bool = False


class BoardPatchBody(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    wip_limit_per_agent: int | None = Field(default=None, ge=1, le=10)
    auto_dispatch: bool | None = None
    triage_agent_id: str | None = None
    triage_auto_decompose: bool | None = None


class CardCreateBody(BaseModel):
    board_id: str | None = None
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=8000)
    column: str = "todo"
    priority: str = "medium"
    assignee_type: str | None = None
    assignee_id: str = ""
    assignee_name: str = ""
    tags: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    auto_dispatch: bool = True
    allow_all_tools: bool = False
    model_ref: str = ""


class CardPatchBody(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=8000)
    column: str | None = None
    priority: str | None = None
    position: int | None = None
    assignee_type: str | None = None
    assignee_id: str | None = None
    assignee_name: str | None = None
    tags: list[str] | None = None
    depends_on: list[str] | None = None
    auto_dispatch: bool | None = None
    allow_all_tools: bool | None = None
    model_ref: str | None = None
    last_summary: str | None = None
    last_error: str | None = None


class CommentCreateBody(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


class VoiceAnnounceTestBody(BaseModel):
    text: str = Field(
        default="Octop Board 语音播报测试正常，当前所有监控通道在线。", min_length=1, max_length=500
    )
    agent_id: str = ""
    priority: str = "P1"


class BoardTTSBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    voice_id: str | None = None
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    provider: str | None = None


class UIPrefsPatchBody(BaseModel):
    layout_mode: str | None = None
    feed_open: bool | None = None
    strip_collapsed: bool | None = None
    voice_enabled: bool | None = None


class SessionPromoteBody(BaseModel):
    board_id: str | None = None
    agent_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    title: str = Field(default="", max_length=200)
    column: str = "todo"
    priority: str = "medium"


class DispatchCardBody(BaseModel):
    instruction: str = Field(default="", max_length=4000)
    assignee_id: str | None = None
    model_ref: str | None = None


class CompleteCardBody(BaseModel):
    summary: str = Field(default="", max_length=4000)


class DecomposeCardBody(BaseModel):
    triage_agent_id: str = ""
    extra_guidance: str = Field(default="", max_length=2000)


class PolishDescriptionBody(BaseModel):
    title: str = Field(default="", max_length=200)
    draft: str = Field(default="", max_length=8000)
    model_ref: str = ""


def build_board_router(
    *,
    store: KanbanStore,
    hub: KanbanEventHub,
    get_dispatcher: Any,
    mount_path: str = "/board",
) -> APIRouter:
    from octop.api.deps import current_user, get_server, resolve_user_from_token

    router = APIRouter()

    def _dispatcher() -> KanbanDispatcher | None:
        return get_dispatcher() if callable(get_dispatcher) else None

    @router.get("/api/board/bootstrap")
    async def bootstrap(
        board_id: str | None = Query(default=None),
        user: Any = Depends(current_user),
        server: Any = Depends(get_server),
    ) -> dict[str, Any]:
        default_board = store.ensure_default_board(user.id)
        boards = store.list_boards(user.id)
        selected = next((b for b in boards if b["id"] == board_id), None) if board_id else default_board
        if selected is None:
            selected = default_board
        raw_cards = store.list_cards(user_id=user.id, board_id=selected["id"])
        cards = enrich_cards_with_usage(server, raw_cards)
        telemetry = build_telemetry_snapshot(
            server=server,
            store=store,
            user=user,
            board_id=selected["id"],
        )
        return {
            "user": {
                "id": user.id,
                "username": getattr(user, "username", "") or "",
                "is_admin": bool(getattr(user, "is_admin", False)),
            },
            "columns": list(COLUMNS),
            "priorities": list(PRIORITIES),
            "boards": boards,
            "active_board": selected,
            "cards": cards,
            "models": list_available_models(server, user),
            "telemetry": telemetry,
            "voice_settings": store.get_voice_settings(user.id).to_dict(),
            "ui_prefs": store.get_ui_prefs(user.id),
            "sync_seq": hub.current_seq(user.id),
        }

    @router.get("/api/board/ui-prefs")
    async def get_ui_prefs(user: Any = Depends(current_user)) -> dict[str, Any]:
        return store.get_ui_prefs(user.id)

    @router.put("/api/board/ui-prefs")
    async def put_ui_prefs(
        body: UIPrefsPatchBody,
        user: Any = Depends(current_user),
    ) -> dict[str, Any]:
        return store.save_ui_prefs(user.id, body.model_dump(exclude_unset=True))

    @router.post("/api/board/ws-ticket")
    async def create_ws_ticket(
        request: Request,
        user: Any = Depends(current_user),
    ) -> dict[str, Any]:
        ttl = 30
        ticket = hub.issue_ws_ticket(int(user.id), ttl_seconds=float(ttl))
        forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        scheme = forwarded_proto or request.url.scheme
        ws_scheme = "wss" if scheme == "https" else "ws"
        host = (
            (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
            or request.headers.get("host")
            or request.url.netloc
        )
        ws_url = f"{ws_scheme}://{host}/ws/board?ticket={ticket}" if host else f"/ws/board?ticket={ticket}"
        return {"ticket": ticket, "expires_in": ttl, "ws_url": ws_url}

    @router.get("/api/board/sync")
    async def sync_events(
        since: int = Query(default=0, ge=0),
        board_id: str | None = Query(default=None),
        include_telemetry: bool = Query(default=False),
        user: Any = Depends(current_user),
        server: Any = Depends(get_server),
    ) -> dict[str, Any]:
        latest_seq, frames = hub.frames_since(int(user.id), since)
        payload: dict[str, Any] = {
            "seq": latest_seq,
            "frames": frames,
        }
        if include_telemetry:
            payload["telemetry"] = build_telemetry_snapshot(
                server=server,
                store=store,
                user=user,
                board_id=board_id,
            )
        return payload

    @router.get("/api/board/boards")
    async def list_boards(user: Any = Depends(current_user)) -> list[dict[str, Any]]:
        store.ensure_default_board(user.id)
        return store.list_boards(user.id)

    @router.post("/api/board/boards", status_code=201)
    async def create_board(
        body: BoardCreateBody,
        user: Any = Depends(current_user),
    ) -> dict[str, Any]:
        try:
            return store.create_board(
                user_id=user.id,
                name=body.name,
                description=body.description,
                wip_limit_per_agent=body.wip_limit_per_agent,
                auto_dispatch=body.auto_dispatch,
                triage_agent_id=body.triage_agent_id,
                triage_auto_decompose=body.triage_auto_decompose,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.patch("/api/board/boards/{board_id}")
    async def patch_board(
        board_id: str,
        body: BoardPatchBody,
        user: Any = Depends(current_user),
    ) -> dict[str, Any]:
        try:
            updated = store.update_board(
                board_id,
                user_id=user.id,
                name=body.name,
                description=body.description,
                wip_limit_per_agent=body.wip_limit_per_agent,
                auto_dispatch=body.auto_dispatch,
                triage_agent_id=body.triage_agent_id,
                triage_auto_decompose=body.triage_auto_decompose,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail="board not found")
        return updated

    @router.delete("/api/board/boards/{board_id}")
    async def delete_board(
        board_id: str,
        user: Any = Depends(current_user),
    ) -> dict[str, bool]:
        boards = store.list_boards(user.id)
        if len(boards) <= 1:
            raise HTTPException(status_code=400, detail="至少需要保留一个看板")
        if not store.delete_board(board_id, user_id=user.id):
            raise HTTPException(status_code=404, detail="board not found")
        return {"deleted": True}

    @router.get("/api/board/cards")
    async def list_cards(
        board_id: str | None = Query(default=None),
        column: str | None = Query(default=None),
        assignee_id: str | None = Query(default=None),
        user: Any = Depends(current_user),
        server: Any = Depends(get_server),
    ) -> list[dict[str, Any]]:
        try:
            cards = store.list_cards(
                user_id=user.id,
                board_id=board_id,
                column=column,
                assignee_id=assignee_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return enrich_cards_with_usage(server, cards)

    @router.post("/api/board/cards", status_code=201)
    async def create_card(
        body: CardCreateBody,
        user: Any = Depends(current_user),
        server: Any = Depends(get_server),
    ) -> dict[str, Any]:
        board_id = body.board_id
        if board_id:
            if store.get_board(board_id, user_id=user.id) is None:
                raise HTTPException(status_code=404, detail="board not found")
        else:
            board_id = store.ensure_default_board(user.id)["id"]

        assignee_name = body.assignee_name
        if not assignee_name and body.assignee_id and getattr(server, "app_runtime", None):
            row = server.app_runtime.agent_registry.get_row(body.assignee_id)
            if row is not None:
                assignee_name = str(getattr(row, "name", None) or body.assignee_id)

        try:
            card = store.create_card(
                board_id=board_id,
                user_id=user.id,
                title=body.title,
                description=body.description,
                column=body.column,
                priority=body.priority,
                assignee_type=body.assignee_type,
                assignee_id=body.assignee_id,
                assignee_name=assignee_name,
                tags=body.tags,
                depends_on=body.depends_on,
                auto_dispatch=body.auto_dispatch,
                allow_all_tools=body.allow_all_tools,
                model_ref=body.model_ref,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        disp = _dispatcher()
        if disp is not None:
            await disp.emit_card_event(
                card=card,
                event_type="card.created",
                severity="info",
                actor=getattr(user, "username", "") or "user",
                message=f"新建任务「{card['title']}」",
            )
        return card

    @router.get("/api/board/cards/{card_id}")
    async def get_card_detail(
        card_id: str,
        user: Any = Depends(current_user),
        server: Any = Depends(get_server),
    ) -> dict[str, Any]:
        card = store.get_card(card_id, user_id=user.id)
        if card is None:
            raise HTTPException(status_code=404, detail="card not found")
        enriched = enrich_cards_with_usage(server, [card])[0]
        enriched["comments"] = store.list_comments(card_id)
        return enriched

    @router.patch("/api/board/cards/{card_id}")
    async def patch_card(
        card_id: str,
        body: CardPatchBody,
        user: Any = Depends(current_user),
        server: Any = Depends(get_server),
    ) -> dict[str, Any]:
        before = store.get_card(card_id, user_id=user.id)
        if before is None:
            raise HTTPException(status_code=404, detail="card not found")
        fields = body.model_dump(exclude_unset=True)
        if (
            "assignee_id" in fields
            and fields["assignee_id"]
            and not fields.get("assignee_name")
            and getattr(server, "app_runtime", None)
        ):
            row = server.app_runtime.agent_registry.get_row(fields["assignee_id"])
            if row is not None:
                fields["assignee_name"] = str(getattr(row, "name", None) or fields["assignee_id"])
        try:
            updated = store.update_card(card_id, user_id=user.id, fields=fields)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        assert updated is not None

        disp = _dispatcher()
        if disp is not None and before["column"] != updated["column"]:
            event_type = "card.moved"
            severity = "info"
            if updated["column"] == "done":
                event_type = "card.completed"
                severity = "success"
            elif updated["column"] == "blocked":
                event_type = "card.blocked"
                severity = "warn"
            await disp.emit_card_event(
                card=updated,
                event_type=event_type,
                severity=severity,
                actor=getattr(user, "username", "") or "user",
                message=f"任务「{updated['title']}」从 {before['column']} 移至 {updated['column']}",
                detail=updated.get("last_summary") or updated.get("last_error") or "",
            )
        else:
            await hub.broadcast(user.id, {"type": "card_updated", "card": updated})
        return updated

    @router.delete("/api/board/cards/{card_id}")
    async def delete_card(
        card_id: str,
        user: Any = Depends(current_user),
    ) -> dict[str, bool]:
        disp = _dispatcher()
        if disp is not None and disp.is_card_running(card_id):
            await disp.cancel_card(card_id, user_id=user.id)
        if not store.delete_card(card_id, user_id=user.id):
            raise HTTPException(status_code=404, detail="card not found")
        await hub.broadcast(user.id, {"type": "card_deleted", "card_id": card_id})
        return {"deleted": True}

    @router.post("/api/board/cards/{card_id}/dispatch")
    async def dispatch_card(
        card_id: str,
        body: DispatchCardBody | None = Body(default=None),
        user: Any = Depends(current_user),
        server: Any = Depends(get_server),
    ) -> dict[str, Any]:
        disp = _dispatcher()
        if disp is None:
            raise HTTPException(status_code=503, detail="board dispatcher not started")
        if body is not None:
            patch_fields: dict[str, Any] = {}
            if body.assignee_id is not None and body.assignee_id.strip():
                aid = body.assignee_id.strip()
                patch_fields["assignee_type"] = "agent"
                patch_fields["assignee_id"] = aid
                if getattr(server, "app_runtime", None) is not None:
                    row = server.app_runtime.agent_registry.get_row(aid)
                    if row is not None:
                        patch_fields["assignee_name"] = str(getattr(row, "name", None) or aid)
            if body.model_ref is not None:
                patch_fields["model_ref"] = body.model_ref.strip()
            if patch_fields:
                store.update_card(card_id, user_id=user.id, fields=patch_fields)
        try:
            return await disp.dispatch_card_now(
                card_id,
                user_id=user.id,
                instruction=body.instruction if body is not None else "",
                force=True,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/board/cards/{card_id}/complete")
    async def complete_card(
        card_id: str,
        body: CompleteCardBody | None = Body(default=None),
        user: Any = Depends(current_user),
    ) -> dict[str, Any]:
        card = store.get_card(card_id, user_id=user.id)
        if card is None:
            raise HTTPException(status_code=404, detail="card not found")
        note = body.summary.strip() if body is not None else ""
        if note:
            store.add_comment(
                card_id=card_id,
                user_id=user.id,
                body=f"**[完成备注]** {note}",
                author_type="human",
                author_id=str(user.id),
                author_name=getattr(user, "username", "") or "user",
            )
        updated = store.update_card(
            card_id,
            user_id=user.id,
            fields={
                "column": "done",
                "run_status": "completed",
                "last_summary": note or card.get("last_summary") or "已由人工确认完成。",
                "last_error": "",
                "completed_at": time.time(),
            },
        )
        assert updated is not None
        disp = _dispatcher()
        if disp is not None:
            await disp.emit_card_event(
                card=updated,
                event_type="card.completed",
                severity="success",
                actor=getattr(user, "username", "") or "user",
                message=f"任务「{updated['title']}」已确认完成",
                detail=updated.get("last_summary") or "",
            )
        else:
            await hub.broadcast(user.id, {"type": "card_updated", "card": updated})
        return updated

    @router.post("/api/board/cards/{card_id}/decompose")
    async def decompose_card(
        card_id: str,
        body: DecomposeCardBody | None = Body(default=None),
        user: Any = Depends(current_user),
    ) -> dict[str, Any]:
        disp = _dispatcher()
        if disp is None:
            raise HTTPException(status_code=503, detail="board dispatcher not started")
        try:
            return await disp.decompose_card(
                card_id,
                user_id=user.id,
                triage_agent_id=body.triage_agent_id if body is not None else "",
                extra_guidance=body.extra_guidance if body is not None else "",
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/board/polish")
    async def polish_description(
        body: PolishDescriptionBody,
        _user: Any = Depends(current_user),
        server: Any = Depends(get_server),
    ) -> dict[str, str]:
        if not body.title.strip() and not body.draft.strip():
            raise HTTPException(status_code=400, detail="请先填写任务标题或描述草稿")
        try:
            polished = await polish_task_description(
                server,
                title=body.title,
                draft=body.draft,
                model_ref=body.model_ref,
            )
            return {"text": polished}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/board/cards/{card_id}/cancel")
    async def cancel_card(
        card_id: str,
        user: Any = Depends(current_user),
    ) -> dict[str, Any]:
        disp = _dispatcher()
        if disp is None:
            raise HTTPException(status_code=503, detail="board dispatcher not started")
        updated = await disp.cancel_card(card_id, user_id=user.id)
        if updated is None:
            raise HTTPException(status_code=404, detail="card not found")
        return updated

    @router.get("/api/board/cards/{card_id}/comments")
    async def list_comments(
        card_id: str,
        user: Any = Depends(current_user),
    ) -> list[dict[str, Any]]:
        if store.get_card(card_id, user_id=user.id) is None:
            raise HTTPException(status_code=404, detail="card not found")
        return store.list_comments(card_id)

    @router.post("/api/board/cards/{card_id}/comments", status_code=201)
    async def add_comment(
        card_id: str,
        body: CommentCreateBody,
        user: Any = Depends(current_user),
    ) -> dict[str, Any]:
        card = store.get_card(card_id, user_id=user.id)
        if card is None:
            raise HTTPException(status_code=404, detail="card not found")
        try:
            comment = store.add_comment(
                card_id=card_id,
                user_id=user.id,
                body=body.body,
                author_type="human",
                author_id=str(user.id),
                author_name=getattr(user, "username", "") or "user",
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await hub.broadcast(
            user.id,
            {"type": "comment_added", "card_id": card_id, "comment": comment},
        )
        return comment

    @router.post("/api/board/sessions/promote", status_code=201)
    async def promote_session_to_card(
        body: SessionPromoteBody,
        user: Any = Depends(current_user),
        server: Any = Depends(get_server),
    ) -> dict[str, Any]:
        board_id = body.board_id
        if board_id:
            if store.get_board(board_id, user_id=user.id) is None:
                raise HTTPException(status_code=404, detail="board not found")
        else:
            board_id = store.ensure_default_board(user.id)["id"]

        agent_name = body.agent_id
        if getattr(server, "app_runtime", None) is not None:
            row = server.app_runtime.agent_registry.get_row(body.agent_id)
            if row is not None:
                agent_name = str(getattr(row, "name", None) or body.agent_id)

        title = body.title.strip()
        if not title and getattr(server, "services", None) is not None:
            th = server.services.thread_repo.get(body.thread_id)
            if th is not None and getattr(th, "title", None):
                title = str(th.title).strip()
        if not title:
            title = f"跟进会话 {body.thread_id[:10]}"

        card = store.create_card(
            board_id=board_id,
            user_id=user.id,
            title=title,
            description=f"由专家「{agent_name}」的会话 `{body.thread_id}` 转入看板跟进。",
            column=body.column,
            priority=body.priority,
            assignee_type="agent",
            assignee_id=body.agent_id,
            assignee_name=agent_name,
            tags=["from-session"],
            auto_dispatch=False,
        )
        updated = (
            store.update_card(
                card["id"],
                user_id=user.id,
                fields={"thread_id": body.thread_id},
            )
            or card
        )
        disp = _dispatcher()
        if disp is not None:
            await disp.emit_card_event(
                card=updated,
                event_type="card.created",
                severity="info",
                actor=getattr(user, "username", "") or "user",
                message=f"已将会话「{updated['title']}」转为看板任务",
            )
        return updated

    @router.get("/api/board/telemetry")
    async def get_telemetry(
        board_id: str | None = Query(default=None),
        user: Any = Depends(current_user),
        server: Any = Depends(get_server),
    ) -> dict[str, Any]:
        return build_telemetry_snapshot(server=server, store=store, user=user, board_id=board_id)

    @router.get("/api/board/events")
    async def list_events(
        board_id: str | None = Query(default=None),
        limit: int = Query(default=60, ge=1, le=200),
        user: Any = Depends(current_user),
    ) -> list[dict[str, Any]]:
        return store.list_events(user_id=user.id, board_id=board_id, limit=limit)

    @router.get("/api/board/voice/settings")
    async def get_voice_settings(user: Any = Depends(current_user)) -> dict[str, Any]:
        return store.get_voice_settings(user.id).to_dict()

    @router.put("/api/board/voice/settings")
    async def put_voice_settings(
        payload: dict[str, Any],
        user: Any = Depends(current_user),
    ) -> dict[str, Any]:
        saved = store.save_voice_settings(user.id, payload).to_dict()
        await hub.broadcast(user.id, {"type": "voice_settings_updated", "voice_settings": saved})
        return saved

    @router.post("/api/board/voice/test")
    async def test_voice_announcement(
        body: VoiceAnnounceTestBody,
        user: Any = Depends(current_user),
    ) -> dict[str, Any]:
        settings = store.get_voice_settings(user.id)
        announcement = build_announcement(
            event_type="voice.test",
            settings=settings,
            card={"id": "", "title": "测试", "assignee_id": body.agent_id},
            detail=body.text,
            force=True,
        )
        assert announcement is not None
        announcement["priority"] = body.priority if body.priority in ("P0", "P1", "P2") else "P1"
        announcement["text"] = body.text
        await hub.broadcast(user.id, {"type": "voice_announcement", "announcement": announcement})
        return announcement

    @router.post("/api/board/voice/tts")
    async def synthesize_board_tts(
        body: BoardTTSBody,
        _user: Any = Depends(current_user),
        server: Any = Depends(get_server),
    ) -> dict[str, Any]:
        """Synthesize TTS audio as a JSON data URL for sandboxed plugin-app iframes."""
        services = getattr(server, "services", None)
        if services is None:
            raise HTTPException(status_code=503, detail="voice service unavailable")
        try:
            from octop.infra.voice.manager import VoiceManager
        except Exception as exc:
            raise HTTPException(status_code=503, detail="voice service unavailable") from exc

        mgr = VoiceManager(
            settings_repo=services.settings_repo,
            voice_provider_repo=services.voice_provider_repo,
        )
        max_bytes = 8 * 1024 * 1024
        buf = bytearray()
        try:
            async for chunk in mgr.synthesize(
                body.text,
                voice_id=body.voice_id,
                speed=body.speed,
                provider_name=body.provider,
            ):
                if not chunk:
                    continue
                if len(buf) + len(chunk) > max_bytes:
                    raise HTTPException(status_code=413, detail="TTS audio payload too large")
                buf.extend(chunk)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc) or "TTS synthesis failed") from exc

        if not buf:
            raise HTTPException(status_code=502, detail="empty TTS audio")
        media_type = mgr.media_type(body.provider) or "audio/mpeg"
        encoded = base64.b64encode(bytes(buf)).decode("ascii")
        return {
            "media_type": media_type,
            "audio_data_url": f"data:{media_type};base64,{encoded}",
        }

    @router.websocket("/ws/board")
    async def board_ws(
        websocket: WebSocket,
        token: str | None = Query(default=None),
        ticket: str | None = Query(default=None),
    ) -> None:
        server = websocket.app.state.octop_server
        user_id: int | None = None
        if ticket:
            user_id = hub.consume_ws_ticket(ticket)
            if user_id is None:
                await websocket.close(code=4001, reason="invalid or expired ticket")
                return
        elif token:
            try:
                user = resolve_user_from_token(server, token)
                user_id = int(user.id)
            except Exception:
                await websocket.close(code=4001, reason="auth failed")
                return
        else:
            await websocket.close(code=4001, reason="missing token or ticket")
            return

        await websocket.accept()
        await hub.register(user_id, websocket)
        try:
            await websocket.send_text(
                json.dumps(
                    {"type": "connected", "user_id": user_id, "seq": hub.current_seq(user_id)},
                    ensure_ascii=False,
                )
            )
            while True:
                try:
                    raw = await asyncio.wait_for(websocket.receive_text(), timeout=25.0)
                    if raw.strip() == "ping":
                        await websocket.send_text('{"type":"pong"}')
                except TimeoutError:
                    await websocket.send_text('{"type":"heartbeat"}')
        except WebSocketDisconnect:
            pass
        finally:
            await hub.unregister(user_id, websocket)

    # ------------------------------------------------------------------
    # Static SPA mounted at configured path (and /board fallback)
    # ------------------------------------------------------------------

    normalized_mount = mount_path.rstrip("/") if mount_path and mount_path != "/" else "/board"

    def _serve_web_asset(file_path: str) -> Any:
        rel = Path(file_path)
        if rel.is_absolute() or ".." in rel.parts:
            raise HTTPException(status_code=404, detail="Not Found")
        target = (WEB_DIR / rel).resolve()
        try:
            target.relative_to(WEB_DIR.resolve())
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Not Found") from exc
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Not Found")
        media_type = mimetypes.guess_type(str(target))[0]
        if target.suffix == ".js":
            media_type = "text/javascript; charset=utf-8"
        elif target.suffix == ".css":
            media_type = "text/css; charset=utf-8"
        return FileResponse(target, media_type=media_type, headers={"Cache-Control": "no-cache"})

    def _redirect_with_slash(request: Request, target_base: str) -> RedirectResponse:
        qs = request.url.query
        url = f"{target_base}/" + (f"?{qs}" if qs else "")
        return RedirectResponse(url=url, status_code=307)

    @router.get("/kanban", include_in_schema=False)
    @router.get("/kanban/", include_in_schema=False)
    async def legacy_kanban_redirect() -> RedirectResponse:
        return RedirectResponse(url=f"{normalized_mount}/", status_code=302)

    @router.get("/board", include_in_schema=False)
    async def board_index_redirect(request: Request) -> RedirectResponse:
        return _redirect_with_slash(request, "/board")

    @router.get("/board/", include_in_schema=False)
    async def board_index() -> Any:
        index_path = WEB_DIR / "index.html"
        if not index_path.is_file():
            return HTMLResponse("<h1>octop-board UI missing</h1>", status_code=500)
        return FileResponse(index_path, headers={"Cache-Control": "no-cache"})

    if normalized_mount != "/board":

        @router.get(normalized_mount, include_in_schema=False)
        async def custom_board_index_redirect(request: Request) -> RedirectResponse:
            return _redirect_with_slash(request, normalized_mount)

        @router.get(f"{normalized_mount}/", include_in_schema=False)
        async def custom_board_index() -> Any:
            return await board_index()

        @router.get(f"{normalized_mount}/{{file_path:path}}", include_in_schema=False)
        async def custom_board_relative_asset(file_path: str) -> Any:
            return _serve_web_asset(file_path)

    @router.get("/board/static/{file_path:path}", include_in_schema=False)
    async def board_static(file_path: str) -> Any:
        return _serve_web_asset(file_path)

    @router.get("/board/{file_path:path}", include_in_schema=False)
    async def board_relative_asset(file_path: str) -> Any:
        return _serve_web_asset(file_path)

    return router
