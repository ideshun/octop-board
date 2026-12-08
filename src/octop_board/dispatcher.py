"""Background Kanban task dispatcher driving Octop agents asynchronously."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from typing import Any

from octop_board.events import KanbanEventHub
from octop_board.store import KanbanStore
from octop_board.voice import build_announcement, clean_speech_excerpt

logger = logging.getLogger(__name__)

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def _extract_json_array(raw: str) -> list[dict[str, Any]]:
    text = (raw or "").strip()
    match = _JSON_BLOCK_RE.search(text)
    if match:
        text = match.group(1).strip()
    start = text.find("[")
    end = text.rfind("]")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, list):
        raise ValueError("LLM did not return a JSON array")
    return [item for item in parsed if isinstance(item, dict)]


async def polish_task_description(
    server: Any,
    *,
    title: str,
    draft: str,
    model_ref: str | None = None,
) -> str:
    """Use Octop's host model factory to polish or draft structured task requirements."""
    from octop.infra.text_assist import require_host_models
    from octop.infra.utils.llm_text import strip_thinking

    models = require_host_models(server)
    access = models.get((model_ref or "").strip() or None)
    system = (
        "你是资深研发项目经理，负责把用户的简短任务标题或草稿润色成清晰、可执行、面向 AI 专家的任务说明。"
        "使用简洁中文 Markdown，包含：\n"
        "1. **背景与目标**（1-2 句）\n"
        "2. **核心执行步骤**（有序或无序列表）\n"
        "3. **验收标准**（可验证的 2-3 条检查项）\n"
        "直接输出润色后的正文，不要添加额外寒暄或代码围栏包裹。"
    )
    user_msg = f"任务标题：{title.strip() or '未命名任务'}\n\n现有草稿：\n{draft.strip() or '（暂无草稿，请根据标题补全清晰的任务说明与验收标准）'}"
    result = await asyncio.wait_for(
        access.ainvoke_text(user_msg, system=system, timeout_s=35.0),
        timeout=35.0,
    )
    cleaned = strip_thinking(result or "").strip()
    if not cleaned:
        raise RuntimeError("模型未返回有效的润色内容")
    return cleaned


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
        instruction: str = "",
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

        extra_note = instruction.strip()
        if extra_note:
            self._store.add_comment(
                card_id=card_id,
                user_id=user_id,
                body=f"**[派发补充指令]** {extra_note}",
                author_type="human",
                author_id=str(user_id),
                author_name="派发指令",
            )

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
            name=f"octop-board-card-{card_id}",
        )
        self._active_tasks[card_id] = task
        task.add_done_callback(lambda _t, cid=card_id: self._active_tasks.pop(cid, None))
        return updated

    async def decompose_card(
        self,
        card_id: str,
        *,
        user_id: int,
        triage_agent_id: str = "",
        extra_guidance: str = "",
    ) -> dict[str, Any]:
        """Hermes Triage decomposer: break one macro task into linked Todo sub-cards."""
        card = self._store.get_card(card_id, user_id=user_id)
        if card is None:
            raise LookupError(f"card {card_id!r} not found")
        board = self._store.get_board(card["board_id"], user_id=user_id)
        if board is None:
            raise LookupError("board not found")

        from octop.infra.text_assist import require_host_models
        from octop.infra.utils.llm_text import strip_thinking

        # Resolve model: triage agent default_model > card model_ref > host auto model
        chosen_agent_id = (triage_agent_id or board.get("triage_agent_id") or "").strip()
        chosen_model: str | None = (card.get("model_ref") or "").strip() or None
        triage_actor = "Triage 拆解器"
        if chosen_agent_id:
            row = self._resolve_accessible_agent(chosen_agent_id, user_id)
            if row is not None:
                triage_actor = str(getattr(row, "name", None) or chosen_agent_id)
                if not chosen_model and getattr(row, "default_model", None):
                    chosen_model = str(row.default_model)

        # Build roster of available agents so LLM can suggest assignees
        roster_lines: list[str] = []
        valid_agents: dict[str, str] = {}
        runtime = getattr(self._server, "app_runtime", None)
        services = getattr(self._server, "services", None)
        if runtime is not None and services is not None:
            owned = list(runtime.agent_registry.list_agents(user_id))
            shared = list(
                services.agent_repo.list_shared(exclude_user_id=user_id, viewer_user_id=user_id)
            )
            for row in [*shared, *owned]:
                aid = str(row.agent_id)
                name = str(getattr(row, "name", None) or aid)
                desc = str(getattr(row, "description", None) or "")[:80]
                valid_agents[aid] = name
                roster_lines.append(f"- `{aid}` ({name}): {desc}")

        system = (
            "你是 Hermes 风格的看板任务梳理拆解器（Triage Decomposer）。"
            "请把用户的宏观需求拆解为 2 到 5 张独立、可验证、可执行的小任务卡，严格只返回一个 JSON 数组，"
            "不要输出任何额外解释。数组中每个对象的字段：\n"
            '- "title": 简明任务标题（不超过 40 字）\n'
            '- "description": Markdown 格式的任务目标、步骤与验收标准\n'
            '- "priority": "urgent" | "high" | "medium" | "low"\n'
            '- "tags": 字符串数组（1-3 个标签）\n'
            '- "assignee_id": 可选，从下方专家列表中选择最合适的 agent_id，不确定则填空字符串\n'
            '- "depends_on_indices": 可选，整数数组（0-based），表示依赖前面哪些子任务完成后再执行\n'
        )
        roster_block = "\n".join(roster_lines) if roster_lines else "（暂无预设专家，assignee_id 留空即可）"
        user_prompt = (
            f"母任务标题：{card['title']}\n"
            f"母任务说明：\n{card.get('description') or '（无额外说明）'}\n"
            + (f"\n额外拆解指导：\n{extra_guidance.strip()}\n" if extra_guidance.strip() else "")
            + f"\n可用专家列表：\n{roster_block}"
        )

        self._store.update_card(card_id, user_id=user_id, fields={"run_status": "decomposing"})
        try:
            models = require_host_models(self._server)
            access = models.get(chosen_model)
            raw = await asyncio.wait_for(
                access.ainvoke_text(user_prompt, system=system, timeout_s=45.0),
                timeout=45.0,
            )
            items = _extract_json_array(strip_thinking(raw or ""))
            if not items:
                raise ValueError("拆解结果为空，请补充任务描述后重试")
        except Exception as exc:
            self._store.update_card(
                card_id,
                user_id=user_id,
                fields={"run_status": "idle", "last_error": f"拆解失败：{exc}"},
            )
            raise

        created_cards: list[dict[str, Any]] = []
        for item in items[:6]:
            sub_title = str(item.get("title") or "").strip()
            if not sub_title:
                continue
            sub_desc = str(item.get("description") or "").strip()
            sub_prio = str(item.get("priority") or card.get("priority") or "medium").strip().lower()
            if sub_prio not in ("urgent", "high", "medium", "low"):
                sub_prio = "medium"
            raw_tags = item.get("tags")
            sub_tags = [str(t).strip() for t in raw_tags if str(t).strip()] if isinstance(raw_tags, list) else []
            if "triage-subtask" not in sub_tags:
                sub_tags.append("triage-subtask")

            aid = str(item.get("assignee_id") or "").strip()
            if aid not in valid_agents:
                aid = ""
            aname = valid_agents.get(aid, "")

            dep_ids: list[str] = []
            raw_deps = item.get("depends_on_indices")
            if isinstance(raw_deps, list):
                for dep_idx in raw_deps:
                    if isinstance(dep_idx, int) and 0 <= dep_idx < len(created_cards):
                        dep_ids.append(created_cards[dep_idx]["id"])

            child = self._store.create_card(
                board_id=card["board_id"],
                user_id=user_id,
                title=sub_title[:180],
                description=(
                    f"{sub_desc}\n\n---\n> 拆解自母任务 `{card['id']}` · {card['title']}"
                    if sub_desc
                    else f"拆解自母任务 `{card['id']}` · {card['title']}"
                ),
                column="todo",
                priority=sub_prio,
                assignee_type="agent" if aid else "unassigned",
                assignee_id=aid,
                assignee_name=aname,
                tags=sub_tags,
                depends_on=dep_ids,
                auto_dispatch=True,
                model_ref=card.get("model_ref") or "",
            )
            created_cards.append(child)
            await self._hub.broadcast(user_id, {"type": "card_updated", "card": child})

        checklist_lines = [
            f"### 🪄 智能拆解完成（共 {len(created_cards)} 项子任务）",
            "",
        ]
        for i, ch in enumerate(created_cards, start=1):
            who = f" → 指派 `{ch['assignee_name']}`" if ch["assignee_name"] else ""
            deps = f"（依赖 {', '.join(ch['depends_on'])}）" if ch["depends_on"] else ""
            checklist_lines.append(f"{i}. **{ch['title']}** (`{ch['id']}`){who}{deps}")
        checklist_md = "\n".join(checklist_lines)

        self._store.add_comment(
            card_id=card_id,
            user_id=user_id,
            body=checklist_md,
            author_type="agent",
            author_id=chosen_agent_id,
            author_name=triage_actor,
        )
        parent_updated = (
            self._store.update_card(
                card_id,
                user_id=user_id,
                fields={
                    "column": "todo",
                    "run_status": "decomposed",
                    "last_summary": f"已拆解为 {len(created_cards)} 项子任务并放入待办列。",
                    "last_error": "",
                },
            )
            or card
        )
        await self.emit_card_event(
            card=parent_updated,
            event_type="card.decomposed",
            severity="success",
            actor=triage_actor,
            message=f"已拆解为 {len(created_cards)} 项子任务",
            detail=f"共生成 {len(created_cards)} 项待办子任务",
        )
        return {"parent": parent_updated, "children": created_cards}

    async def _poll_loop(self) -> None:
        while not self._stopping:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("octop-board dispatcher poll error")
            await asyncio.sleep(self._poll_interval)

    async def _tick(self) -> None:
        if getattr(self._server, "app_runtime", None) is None:
            return
        # 1. Auto-decompose cards in Triage when board enables triage_auto_decompose
        triage_candidates = self._store.list_triage_decompose_candidates()
        for tcard in triage_candidates:
            if self._stopping:
                return
            cid = tcard["id"]
            if self.is_card_running(cid):
                continue
            try:
                await self.decompose_card(
                    cid,
                    user_id=tcard["user_id"],
                    triage_agent_id=tcard.get("_board_triage_agent_id") or "",
                )
            except Exception as exc:
                logger.warning("octop-board triage auto-decompose skipped for %s: %s", cid, exc)

        # 2. Auto-dispatch Ready cards assigned to online agents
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
                logger.warning("octop-board auto-dispatch skipped for %s: %s", cid, exc)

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
