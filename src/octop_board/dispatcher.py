"""Background Kanban task dispatcher driving Octop agents asynchronously."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

from octop_board.events import KanbanEventHub
from octop_board.store import KanbanStore
from octop_board.voice import build_announcement, clean_speech_excerpt

logger = logging.getLogger(__name__)


def _build_task_prompt(card: dict[str, Any], comments: list[dict[str, Any]]) -> str:
    lines = [
        "你正在执行来自 Octop Mission Control 看板的任务卡，请直接完成目标并给出清晰的结果摘要。",
        f"- 任务 ID: `{card['id']}`",
        f"- 标题: {card['title']}",
        f"- 优先级: {card['priority']}",
    ]
    tags = card.get("tags") or []
    if tags:
        lines.append(f"- 标签: {', '.join(tags)}")
    desc = (card.get("description") or "").strip()
    if desc:
        lines.extend(["", "## 任务说明", desc])
    if comments:
        lines.extend(["", "## 已有评论与上下文"])
        for cmt in comments[-6:]:
            who = cmt.get("author_name") or cmt.get("author_type") or "user"
            lines.append(f"- [{who}] {cmt['body']}")
    lines.extend(
        [
            "",
            "## 交付要求",
            "1. 如已完成，请在结尾提供不超过 3 句的简明成果摘要（便于看板验收与语音播报）。",
            "2. 如遇到缺少权限/信息无法继续，请明确说明阻塞原因与所需输入。",
            "3. 若当前环境已启用 `board_*` 工具，也可调用工具记录评论或更新进度。",
        ]
    )
    return "\n".join(lines)


class KanbanDispatcher:
    """Polls ``ready`` cards and dispatches them to Octop agents respecting WIP limits."""

    def __init__(
        self,
        *,
        server: Any,
        store: KanbanStore,
        hub: KanbanEventHub,
        poll_interval: float = 3.0,
    ) -> None:
        self._server = server
        self._store = store
        self._hub = hub
        self._poll_interval = max(1.0, float(poll_interval))
        self._loop_task: asyncio.Task[None] | None = None
        self._active_tasks: dict[str, asyncio.Task[None]] = {}
        self._stopping = False

    async def start(self) -> None:
        self._stopping = False
        orphans = self._store.reset_orphaned_running_cards()
        if orphans:
            logger.info("octop-kanban: reset %d interrupted cards from previous run", orphans)
        self._loop_task = asyncio.create_task(self._poll_loop(), name="octop-kanban-dispatcher")

    async def stop(self) -> None:
        self._stopping = True
        if self._loop_task is not None:
            self._loop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._loop_task
            self._loop_task = None
        running = list(self._active_tasks.values())
        for task in running:
            task.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)
        self._active_tasks.clear()

    def is_card_running(self, card_id: str) -> bool:
        task = self._active_tasks.get(card_id)
        return task is not None and not task.done()

    async def cancel_card(self, card_id: str, *, user_id: int) -> dict[str, Any] | None:
        card = self._store.get_card(card_id, user_id=user_id)
        if card is None:
            return None
        task = self._active_tasks.get(card_id)
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        updated = self._store.update_card(
            card_id,
            user_id=user_id,
            fields={
                "run_status": "cancelled",
                "column": "todo" if card["column"] == "in_progress" else card["column"],
            },
        )
        if updated is not None:
            await self.emit_card_event(
                card=updated,
                event_type="card.cancelled",
                severity="warn",
                actor="human",
                message=f"已取消执行任务「{updated['title']}」",
            )
        return updated

    async def dispatch_card_now(
        self,
        card_id: str,
        *,
        user_id: int,
        force: bool = True,
    ) -> dict[str, Any]:
        card = self._store.get_card(card_id, user_id=user_id)
        if card is None:
            raise LookupError(f"card {card_id!r} not found")
        if card["assignee_type"] != "agent" or not card["assignee_id"]:
            raise ValueError("请先为任务卡指派一名专家后再派发")
        if self.is_card_running(card_id):
            return card
        if not force and not self._store.are_dependencies_done(card):
            raise ValueError("该任务卡存在尚未完成的前置依赖")

        # Validate agent accessibility & running state
        agent_row = self._resolve_accessible_agent(card["assignee_id"], user_id)
        if agent_row is None:
            raise ValueError(f"专家 {card['assignee_id']!r} 不存在或无权访问")
        if str(getattr(agent_row, "last_state", "") or "") != "running":
            raise ValueError(f"专家「{agent_row.name}」当前未启动，请先启动该专家")

        updated = self._store.update_card(
            card_id,
            user_id=user_id,
            fields={
                "column": "in_progress",
                "assignee_name": str(getattr(agent_row, "name", None) or card["assignee_id"]),
                "run_status": "queued",
                "last_error": "",
            },
        )
        assert updated is not None
        task = asyncio.create_task(
            self._run_card(updated),
            name=f"octop-kanban-card-{card_id}",
        )
        self._active_tasks[card_id] = task
        task.add_done_callback(lambda _t, cid=card_id: self._active_tasks.pop(cid, None))
        return updated

    async def _poll_loop(self) -> None:
        while not self._stopping:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("octop-kanban dispatcher poll error")
            await asyncio.sleep(self._poll_interval)

    async def _tick(self) -> None:
        if getattr(self._server, "app_runtime", None) is None:
            return
        candidates = self._store.list_ready_dispatch_candidates()
        if not candidates:
            return
        for card in candidates:
            if self._stopping:
                return
            cid = card["id"]
            if self.is_card_running(cid):
                continue
            agent_id = card["assignee_id"]
            wip_limit = max(1, int(card.get("_board_wip_limit", 1)))
            if self._store.count_running_cards_for_agent(agent_id) >= wip_limit:
                continue
            if not self._store.are_dependencies_done(card):
                continue
            agent_row = self._resolve_accessible_agent(agent_id, card["user_id"])
            if agent_row is None:
                continue
            if str(getattr(agent_row, "last_state", "") or "") != "running":
                continue
            try:
                await self.dispatch_card_now(cid, user_id=card["user_id"], force=False)
            except Exception as exc:
                logger.warning("octop-kanban auto-dispatch skipped for %s: %s", cid, exc)

    def _resolve_accessible_agent(self, agent_id: str, user_id: int) -> Any | None:
        runtime = getattr(self._server, "app_runtime", None)
        services = getattr(self._server, "services", None)
        if runtime is None or services is None:
            return None
        row = runtime.agent_registry.get_row(agent_id)
        if row is None:
            return None
        if getattr(row, "user_id", None) == user_id:
            return row
        user_row = services.user_repo.get(user_id)
        is_admin = bool(getattr(user_row, "is_admin", False)) if user_row is not None else False
        if is_admin:
            return row
        shared = services.agent_repo.list_shared(exclude_user_id=user_id, viewer_user_id=user_id)
        if any(r.agent_id == agent_id for r in shared):
            return row
        return None

    async def emit_card_event(
        self,
        *,
        card: dict[str, Any],
        event_type: str,
        severity: str = "info",
        actor: str = "",
        message: str = "",
        detail: str = "",
        force_voice: bool = False,
    ) -> dict[str, Any]:
        user_id = int(card["user_id"])
        event = self._store.record_event(
            board_id=card["board_id"],
            card_id=card["id"],
            user_id=user_id,
            event_type=event_type,
            severity=severity,
            actor=actor or card.get("assignee_name") or card.get("assignee_id") or "",
            message=message,
            payload={"column": card.get("column"), "run_status": card.get("run_status")},
        )
        voice_settings = self._store.get_voice_settings(user_id)
        announcement = build_announcement(
            event_type=event_type,
            settings=voice_settings,
            card=card,
            actor=actor,
            detail=detail,
            force=force_voice,
        )
        await self._hub.broadcast(
            user_id,
            {
                "type": "card_event",
                "event": event,
                "card": card,
                "announcement": announcement,
            },
        )
        return event

    async def _run_card(self, card: dict[str, Any]) -> None:
        card_id = card["id"]
        user_id = int(card["user_id"])
        agent_id = str(card["assignee_id"])
        runtime = getattr(self._server, "app_runtime", None)
        services = getattr(self._server, "services", None)
        if runtime is None or services is None:
            return

        agent_manager = runtime.agent_registry
        gateway = runtime.gateway
        repos = services.repos

        started = time.time()
        card = (
            self._store.update_card(
                card_id,
                user_id=user_id,
                fields={
                    "column": "in_progress",
                    "run_status": "running",
                    "run_count": int(card.get("run_count", 0)) + 1,
                    "started_at": started,
                    "last_error": "",
                },
            )
            or card
        )

        await self.emit_card_event(
            card=card,
            event_type="card.dispatched",
            severity="info",
            actor=card.get("assignee_name") or agent_id,
            message=f"已派发给 {card.get('assignee_name') or agent_id} 执行",
        )

        from octop.infra.agents.security.hitl_session import HitlSessionPolicy, ephemeral_hitl_policy
        from octop.infra.agents.turn_resources import resolve_turn_mcp
        from octop.infra.gateway.process import build_harness_request
        from octop.infra.gateway.process.usage_record import UsageTracker, record_turn_usage
        from octop.infra.gateway.threads import ThreadRegistry
        from octop.infra.history.projection import TurnHistoryTracker, message_inputs
        from octop.infra.utils.llm_text import strip_thinking

        # Use the user's standard dashboard session key with create_thread (rebind=False)
        # so the thread appears in Octop Chat and opens cleanly at /chat/{agentId}/{threadId}
        # without displacing the user's currently active 1:1 DM thread.
        session_key = ThreadRegistry.dashboard_key(agent_id=agent_id, user_id=user_id)

        thread_id = ""
        ws_hub = getattr(gateway, "ws_hub", None)
        try:
            existing_tid = str(card.get("thread_id") or "").strip()
            existing_row = gateway.thread_registry.get_thread(existing_tid) if existing_tid else None
            if existing_row is not None and getattr(existing_row, "agent_id", "") == agent_id:
                thread_id = existing_tid
            else:
                thread_id = gateway.thread_registry.create_thread(
                    agent_id=agent_id,
                    user_id=user_id,
                    channel_type=ThreadRegistry.CHANNEL_DASHBOARD,
                    session_key=session_key,
                    title=f"[看板] {card['title'][:60]}",
                )

            card = (
                self._store.update_card(
                    card_id,
                    user_id=user_id,
                    fields={"thread_id": thread_id, "session_key": session_key},
                )
                or card
            )

            comments = self._store.list_comments(card_id)
            prompt = _build_task_prompt(card, comments)

            resolved_mcp = await resolve_turn_mcp(
                agent_manager,
                agent_id=agent_id,
                user_id=user_id,
                explicit=None,
                apply_defaults=True,
            )
            servers = resolved_mcp.harness if resolved_mcp is not None else []
            requested_model = (card.get("model_ref") or "").strip() or None

            request = build_harness_request(
                thread_id=thread_id,
                user_id=user_id,
                agent_id=agent_id,
                session_key=session_key,
                source=ThreadRegistry.CHANNEL_DASHBOARD,
                text=prompt,
                model=requested_model,
            )
            if servers:
                request["mcp_servers"] = servers

            tracker = TurnHistoryTracker.from_request(request)
            usage = UsageTracker()
            parts: list[str] = []
            hitl_required = False
            last_stream_emit = 0.0

            if ws_hub is not None:
                ws_hub.mark_turn_active(thread_id)

            try:
                store_hitl = getattr(agent_manager, "_hitl_session_store", None)
                policy = ephemeral_hitl_policy(
                    store_hitl if card.get("allow_all_tools") else None,
                    thread_id,
                    HitlSessionPolicy(mode="allow_all"),
                )
                with policy:
                    async for chunk in agent_manager.stream(agent_id, request):
                        tracker.observe(chunk)
                        usage.observe(chunk)
                        kind = chunk.get("type")
                        if kind in ("token", "delta"):
                            text_piece = str(chunk.get("content") or chunk.get("text") or "")
                            if text_piece:
                                parts.append(text_piece)
                                now = time.time()
                                if now - last_stream_emit >= 0.45:
                                    last_stream_emit = now
                                    await self._hub.broadcast(
                                        user_id,
                                        {
                                            "type": "card_stream",
                                            "card_id": card_id,
                                            "thread_id": thread_id,
                                            "preview": clean_speech_excerpt(
                                                strip_thinking("".join(parts)),
                                                max_chars=240,
                                            ),
                                        },
                                    )
                        elif kind == "tool_call_chunk":
                            tool_name = str(chunk.get("name") or "")
                            if tool_name:
                                await self._hub.broadcast(
                                    user_id,
                                    {
                                        "type": "card_tool",
                                        "card_id": card_id,
                                        "tool_name": tool_name,
                                    },
                                )
                        elif kind == "hitl_required":
                            hitl_required = True
            finally:
                if ws_hub is not None:
                    ws_hub.mark_turn_idle(thread_id)
                try:
                    projected = list(tracker.inputs)
                    if not projected:
                        from langchain_core.messages import AIMessage, HumanMessage

                        fallback_msgs: list[Any] = [
                            HumanMessage(
                                content=prompt,
                                id=f"kanban:{card_id}:{int(started)}:human",
                            )
                        ]
                        raw_out = "".join(parts).strip()
                        if raw_out:
                            fallback_msgs.append(
                                AIMessage(
                                    content=raw_out,
                                    id=f"kanban:{card_id}:{int(started)}:ai",
                                )
                            )
                        projected = message_inputs(fallback_msgs, dedupe_missing_ids=True)
                    if projected:
                        repos.thread_message_repo.append_if_ready(thread_id, projected)
                    gateway.thread_registry.set_title_if_null(thread_id, f"[看板] {card['title'][:60]}")
                    repos.thread_repo.touch_last_active(thread_id)
                except Exception:
                    logger.warning(
                        "octop-kanban: failed to project history for thread=%s card=%s",
                        thread_id,
                        card_id,
                        exc_info=True,
                    )

            if usage.usage is not None:
                with contextlib.suppress(Exception):
                    agent_row = repos.agent_repo.get(agent_id)
                    user_row = repos.user_repo.get(user_id)
                    agent_obj = agent_manager.get_agent(agent_id)
                    cfg = getattr(agent_obj, "config", None) if agent_obj is not None else None
                    resolved_ref = requested_model or (
                        getattr(cfg, "default_model", None) if cfg is not None else None
                    )
                    record_turn_usage(
                        repos.usage_repo,
                        agent_id=agent_id,
                        user_id=user_id,
                        thread_id=thread_id,
                        usage=usage.usage,
                        source="kanban",
                        model_ref=str(resolved_ref) if resolved_ref else None,
                        agent_name=str(getattr(agent_row, "name", "") or ""),
                        username=str(getattr(user_row, "username", "") or ""),
                    )

            output = strip_thinking("".join(parts)).strip()
            latest = self._store.get_card(card_id, user_id=user_id) or card

            if hitl_required:
                updated = (
                    self._store.update_card(
                        card_id,
                        user_id=user_id,
                        fields={
                            "column": "review",
                            "run_status": "awaiting_approval",
                            "last_summary": clean_speech_excerpt(output, max_chars=280)
                            or "需要人工工具审批，请前往对应会话确认。",
                        },
                    )
                    or latest
                )
                await self.emit_card_event(
                    card=updated,
                    event_type="card.hitl_required",
                    severity="warn",
                    actor=updated.get("assignee_name") or agent_id,
                    message="专家触发了工具审批，已转入待验收",
                    detail=updated.get("last_summary") or "",
                )
                return

            summary_text = clean_speech_excerpt(output, max_chars=280) or "专家已完成本轮执行。"
            if output:
                self._store.add_comment(
                    card_id=card_id,
                    user_id=user_id,
                    body=output[:4000],
                    author_type="agent",
                    author_id=agent_id,
                    author_name=latest.get("assignee_name") or agent_id,
                )

            # Respect if the agent already updated column via kanban tools (e.g. blocked/done)
            target_col = latest["column"]
            if target_col == "in_progress":
                target_col = "review"

            updated = (
                self._store.update_card(
                    card_id,
                    user_id=user_id,
                    fields={
                        "column": target_col,
                        "run_status": "completed",
                        "last_summary": summary_text,
                        "last_error": "",
                        "completed_at": time.time(),
                    },
                )
                or latest
            )

            event_type = "card.completed" if target_col == "done" else "card.review_ready"
            await self.emit_card_event(
                card=updated,
                event_type=event_type,
                severity="success",
                actor=updated.get("assignee_name") or agent_id,
                message=summary_text,
                detail=summary_text,
            )
        except asyncio.CancelledError:
            logger.info("octop-kanban card %s execution cancelled", card_id)
            raise
        except Exception as exc:
            err_msg = str(exc).strip() or exc.__class__.__name__
            logger.exception("octop-kanban card %s failed", card_id)
            updated = (
                self._store.update_card(
                    card_id,
                    user_id=user_id,
                    fields={
                        "column": "blocked",
                        "run_status": "failed",
                        "last_error": err_msg[:1000],
                    },
                )
                or card
            )
            await self.emit_card_event(
                card=updated,
                event_type="card.failed",
                severity="error",
                actor=updated.get("assignee_name") or agent_id,
                message=f"执行失败：{err_msg[:240]}",
                detail=err_msg[:120],
            )
