"""Unit tests for Octop Board store, voice policy, API/sessions, dispatcher projection, and tools."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from octop_board.dispatcher import KanbanDispatcher
from octop_board.events import KanbanEventHub
from octop_board.models import VoiceSettings
from octop_board.router import build_board_router
from octop_board.store import KanbanStore
from octop_board.voice import build_announcement, classify_event_priority, is_in_quiet_hours


def test_store_board_card_lifecycle(tmp_path: Path) -> None:
    store = KanbanStore(tmp_path / "board.db")
    board = store.ensure_default_board(user_id=1)
    assert board["name"] == "Mission Control"
    assert store.ensure_default_board(user_id=1)["id"] == board["id"]

    dep = store.create_card(
        board_id=board["id"],
        user_id=1,
        title="前置调研",
        column="todo",
        priority="high",
    )
    card = store.create_card(
        board_id=board["id"],
        user_id=1,
        title="实现总控台扩展",
        column="ready",
        priority="urgent",
        assignee_type="agent",
        assignee_id="expert-dev",
        assignee_name="开发专家",
        tags=["board", "voice"],
        depends_on=[dep["id"]],
    )

    assert not store.are_dependencies_done(card)
    store.update_card(dep["id"], user_id=1, fields={"column": "done"})
    assert store.are_dependencies_done(card)

    candidates = store.list_ready_dispatch_candidates()
    assert [c["id"] for c in candidates] == [card["id"]]

    store.update_card(card["id"], user_id=1, fields={"column": "in_progress", "run_status": "running"})
    assert store.count_running_cards_for_agent("expert-dev") == 1
    assert store.reset_orphaned_running_cards() == 1
    reloaded = store.get_card(card["id"], user_id=1)
    assert reloaded is not None
    assert reloaded["column"] == "blocked"
    assert reloaded["run_status"] == "interrupted"

    cmt = store.add_comment(card_id=card["id"], user_id=1, body="请重新派发")
    assert cmt["body"] == "请重新派发"
    assert len(store.list_comments(card["id"])) == 1


def test_voice_policy_and_quiet_hours() -> None:
    assert classify_event_priority("card.failed") == "P0"
    assert classify_event_priority("card.hitl_required") == "P0"
    assert classify_event_priority("card.review_ready") == "P1"
    assert classify_event_priority("card.created") == "P2"

    settings = VoiceSettings(
        enabled=True,
        engine="auto",
        speed=1.1,
        announce_p0=True,
        announce_p1=True,
        announce_p2=False,
        quiet_hours_enabled=True,
        quiet_start="23:00",
        quiet_end="08:00",
        agent_voices={"expert-qa": "nova"},
    )
    assert is_in_quiet_hours(settings, now=dt.datetime(2026, 12, 7, 23, 30))
    assert not is_in_quiet_hours(settings, now=dt.datetime(2026, 12, 7, 14, 0))

    ann = build_announcement(
        event_type="card.hitl_required",
        settings=settings,
        card={"id": "crd_1", "title": "发布生产", "assignee_id": "expert-qa", "assignee_name": "测试专家"},
        now=dt.datetime(2026, 12, 7, 15, 0),
    )
    assert ann is not None
    assert ann["priority"] == "P0"
    assert ann["voice_id"] == "nova"


def test_router_api_sessions_and_static_spa(tmp_path: Path) -> None:
    from octop.api.deps import current_user, get_server

    store = KanbanStore(tmp_path / "api.db")
    hub = KanbanEventHub()

    fake_user = SimpleNamespace(id=1, username="tester", is_admin=True)
    fake_agent = SimpleNamespace(
        agent_id="expert-1",
        name="架构专家",
        description="desc",
        kind="expert",
        last_state="running",
        last_error="",
        default_model="openai/gpt-5",
        icon="",
        icon_name="",
        icon_url="",
        color="",
        config_json="{}",
        updated_at=0,
        user_id=1,
    )
    fake_thread = SimpleNamespace(
        thread_id="thr_live_001",
        agent_id="expert-1",
        user_id=1,
        title="架构设计讨论",
        channel_type="dashboard",
        session_key="expert-1:dashboard:1:dm",
        last_active=1796654700,
        created_at=1796654000,
    )
    fake_server = SimpleNamespace(
        app_runtime=SimpleNamespace(
            agent_registry=SimpleNamespace(
                list_agents=lambda uid: [fake_agent],
                get_row=lambda aid: fake_agent if aid == "expert-1" else None,
            ),
            gateway=SimpleNamespace(ws_hub=SimpleNamespace(_active_turns={"thr_live_001"})),
            cron_manager=SimpleNamespace(list_all=lambda include_disabled=True: []),
        ),
        services=SimpleNamespace(
            agent_repo=SimpleNamespace(list_shared=lambda **kw: []),
            thread_repo=SimpleNamespace(
                list_visible=lambda **kw: [fake_thread],
                get=lambda tid: fake_thread if tid == "thr_live_001" else None,
            ),
            usage_repo=SimpleNamespace(
                summary=lambda **kw: {
                    "total_tokens": 1234,
                    "input_tokens": 900,
                    "output_tokens": 334,
                    "turns": 5,
                },
                thread_totals=lambda **kw: {"total_tokens": 420, "input_tokens": 300, "output_tokens": 120},
            ),
            settings_repo=None,
            voice_provider_repo=None,
        ),
    )

    app = FastAPI()
    app.dependency_overrides[current_user] = lambda: fake_user
    app.dependency_overrides[get_server] = lambda: fake_server
    app.include_router(build_board_router(store=store, hub=hub, get_dispatcher=lambda: None))

    client = TestClient(app)

    # SPA, static files & legacy /kanban redirect
    assert client.get("/board").status_code == 200
    assert "看板" in client.get("/board").text
    assert client.get("/board/static/app.js").status_code == 200
    assert client.get("/board/static/voice.js").status_code == 200
    assert client.get("/board/static/../extension.py").status_code == 404
    redir = client.get("/kanban", follow_redirects=False)
    assert redir.status_code == 302 and redir.headers["location"] == "/board/"

    # Bootstrap includes sessions & active status
    boot = client.get("/api/board/bootstrap").json()
    assert boot["user"]["id"] == 1
    assert boot["telemetry"]["summary"]["sessions_active"] == 1
    assert boot["telemetry"]["sessions"][0]["thread_id"] == "thr_live_001"
    assert boot["telemetry"]["sessions"][0]["active"] is True

    # Promote existing session to card
    promoted = client.post(
        "/api/board/sessions/promote",
        json={"agent_id": "expert-1", "thread_id": "thr_live_001"},
    )
    assert promoted.status_code == 201
    assert promoted.json()["thread_id"] == "thr_live_001"
    assert promoted.json()["title"] == "架构设计讨论"

    # Direct complete works on any card (even unassigned / human)
    human_card = client.post(
        "/api/board/cards",
        json={"title": "人工验收项", "assignee_type": "human", "column": "review"},
    )
    assert human_card.status_code == 201
    comp = client.post(
        f"/api/board/cards/{human_card.json()['id']}/complete",
        json={"summary": "人工已复核通过"},
    )
    assert comp.status_code == 200
    assert comp.json()["column"] == "done"
    assert comp.json()["last_summary"] == "人工已复核通过"


@pytest.mark.asyncio
async def test_triage_decompose_creates_linked_subtasks(tmp_path: Path) -> None:
    store = KanbanStore(tmp_path / "triage.db")
    hub = KanbanEventHub()
    board = store.create_board(
        user_id=1,
        name="Triage Test",
        triage_agent_id="expert-1",
        triage_auto_decompose=True,
    )
    parent = store.create_card(
        board_id=board["id"],
        user_id=1,
        title="实现 OAuth2 登录",
        description="需要后端接口和前端页面",
        column="triage",
    )
    assert [c["id"] for c in store.list_triage_decompose_candidates()] == [parent["id"]]

    async def fake_ainvoke_text(user_msg: str, *, system: str, timeout_s: float) -> str:
        return json.dumps(
            [
                {
                    "title": "设计 OAuth2 后端回调接口",
                    "description": "实现 `/api/oauth/callback`",
                    "priority": "high",
                    "tags": ["backend"],
                    "assignee_id": "expert-1",
                    "depends_on_indices": [],
                },
                {
                    "title": "接入前端登录按钮与状态页",
                    "description": "依赖后端接口完成后联调",
                    "priority": "medium",
                    "tags": ["frontend"],
                    "assignee_id": "expert-1",
                    "depends_on_indices": [0],
                },
            ],
            ensure_ascii=False,
        )

    fake_agent_row = SimpleNamespace(
        agent_id="expert-1",
        name="架构专家",
        description="全栈",
        last_state="running",
        user_id=1,
        default_model="",
    )
    fake_server = SimpleNamespace(
        app_runtime=SimpleNamespace(
            agent_registry=SimpleNamespace(
                get_row=lambda aid: fake_agent_row if aid == "expert-1" else None,
                list_agents=lambda uid: [fake_agent_row],
                host_models=SimpleNamespace(get=lambda ref: SimpleNamespace(ainvoke_text=fake_ainvoke_text)),
            ),
        ),
        services=SimpleNamespace(
            user_repo=SimpleNamespace(get=lambda uid: SimpleNamespace(id=uid, is_admin=True)),
            agent_repo=SimpleNamespace(list_shared=lambda **kw: []),
        ),
    )

    disp = KanbanDispatcher(server=fake_server, store=store, hub=hub)
    res = await disp.decompose_card(parent["id"], user_id=1)
    children = res["children"]
    assert len(children) == 2
    assert children[0]["column"] == "todo"
    assert children[1]["depends_on"] == [children[0]["id"]]
    assert res["parent"]["column"] == "todo"
    assert res["parent"]["run_status"] == "decomposed"


@pytest.mark.asyncio
async def test_dispatcher_projects_history_to_thread_messages(tmp_path: Path) -> None:
    """Verify completed board run writes visible history via append_if_ready + touch_last_active."""
    store = KanbanStore(tmp_path / "disp.db")
    hub = KanbanEventHub()
    board = store.ensure_default_board(user_id=1)
    card = store.create_card(
        board_id=board["id"],
        user_id=1,
        title="验证聊天记录落库",
        description="返回一句测试结论",
        column="ready",
        assignee_type="agent",
        assignee_id="expert-1",
        assignee_name="测试专家",
    )

    appended: list[tuple[str, list[Any]]] = []
    touched: list[str] = []
    titled: list[tuple[str, str]] = []

    async def fake_stream(agent_id: str, request: dict[str, Any]):
        yield {"type": "token", "content": "任务已完成，结论正常。"}

    fake_agent_row = SimpleNamespace(agent_id="expert-1", name="测试专家", last_state="running", user_id=1)
    fake_thread_registry = SimpleNamespace(
        get_thread=lambda tid: None,
        create_thread=lambda **kw: "thr_board_999",
        set_title_if_null=lambda tid, title: titled.append((tid, title)),
    )
    fake_repos = SimpleNamespace(
        thread_message_repo=SimpleNamespace(
            append_if_ready=lambda tid, msgs: appended.append((tid, list(msgs)))
        ),
        thread_repo=SimpleNamespace(touch_last_active=lambda tid: touched.append(tid)),
        agent_repo=SimpleNamespace(get=lambda aid: fake_agent_row),
        user_repo=SimpleNamespace(get=lambda uid: SimpleNamespace(id=uid, username="tester", is_admin=True)),
        usage_repo=None,
    )
    fake_server = SimpleNamespace(
        app_runtime=SimpleNamespace(
            agent_registry=SimpleNamespace(
                get_row=lambda aid: fake_agent_row,
                get_agent=lambda aid: SimpleNamespace(config=None),
                stream=fake_stream,
                default_mcp_servers=lambda aid: [],
                merge_turn_mcp_servers=lambda *a, **kw: [],
                connectors=None,
            ),
            gateway=SimpleNamespace(
                thread_registry=fake_thread_registry,
                ws_hub=SimpleNamespace(
                    mark_turn_active=lambda tid: None,
                    mark_turn_idle=lambda tid: None,
                ),
            ),
        ),
        services=SimpleNamespace(
            repos=fake_repos,
            user_repo=fake_repos.user_repo,
            agent_repo=SimpleNamespace(list_shared=lambda **kw: []),
        ),
    )

    disp = KanbanDispatcher(server=fake_server, store=store, hub=hub)
    await disp._run_card(card)

    assert appended and appended[0][0] == "thr_board_999"
    assert len(appended[0][1]) >= 2  # Human prompt + AI reply projected
    assert touched == ["thr_board_999"]
    assert titled and titled[0][0] == "thr_board_999"

    done_card = store.get_card(card["id"], user_id=1)
    assert done_card is not None
    assert done_card["thread_id"] == "thr_board_999"
    assert done_card["column"] == "review"


@pytest.mark.asyncio
async def test_harness_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OCTOP_BOARD_DB", str(tmp_path / "tools.db"))
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "octop_board_plugin_main",
        Path(__file__).resolve().parents[1] / "main.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    created = json.loads(await mod.board_create(title="工具测试任务", priority="high", tags="qa"))
    cid = created["id"]
    listed = json.loads(await mod.board_list())
    assert len(listed) == 1 and listed[0]["id"] == cid

    await mod.board_comment(cid, "已完成初步分析")
    completed = json.loads(await mod.board_complete(cid, "全部测试通过", move_to="review"))
    assert completed["column"] == "review"
    detail = json.loads(await mod.board_show(cid))
    assert len(detail["comments"]) == 1


@pytest.mark.asyncio
async def test_config_and_settings_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from octop_board.config import (
        build_settings_payload,
        load_config,
        save_config,
        validate_config_values,
    )
    from octop_board.extension import BoardExtension

    monkeypatch.setenv("OCTOP_HOME", str(tmp_path))
    monkeypatch.delenv("OCTOP_BOARD_DB", raising=False)
    monkeypatch.delenv("OCTOP_BOARD_POLL_SECONDS", raising=False)

    # Reserved paths must be rejected
    for bad in ("/api/board", "/ws/board", "/chat", "/admin/board", "///bad", "/Upper"):
        with pytest.raises(ValueError):
            validate_config_values({"nav_path": bad})

    # Save valid custom config and verify nav_items reflects it
    cfg = validate_config_values(
        {
            "nav_enabled": True,
            "nav_label_zh": "控制总台",
            "nav_label_en": "Mission Board",
            "nav_path": "/ops-board",
            "nav_group": "control",
            "nav_icon": "gauge",
            "poll_seconds": 5.5,
            "db_path": str(tmp_path / "custom.db"),
        }
    )
    save_config(cfg, tmp_path)
    reloaded = load_config(tmp_path)
    assert reloaded.nav_label_zh == "控制总台"
    assert reloaded.nav_path == "/ops-board"
    assert reloaded.nav_group == "control"
    assert reloaded.poll_seconds == 5.5

    ext = BoardExtension()
    fake_server = SimpleNamespace(paths=SimpleNamespace(root=tmp_path))
    items = ext.nav_items(fake_server, SimpleNamespace(id=1, is_admin=True))
    assert len(items) == 1
    assert items[0].key == "ext:board"
    assert items[0].path == "/ops-board"
    assert items[0].full_page is False
    assert items[0].labels["zh"] == "控制总台"
    assert items[0].labels["en"] == "Mission Board"
    assert items[0].labels["ja"] == "ボード"
    assert items[0].group == "control"

    # Disabling nav hides sidebar entry immediately
    save_config(validate_config_values({"nav_enabled": False}, base=reloaded), tmp_path)
    assert ext.nav_items(fake_server, SimpleNamespace(id=1, is_admin=True)) == []

    # Env override takes precedence and is reported in settings payload
    monkeypatch.setenv("OCTOP_BOARD_POLL_SECONDS", "9")
    monkeypatch.setenv("OCTOP_BOARD_DB", str(tmp_path / "env.db"))
    payload = build_settings_payload(octop_home=tmp_path, mounted_path="/board")
    assert payload["env_overrides"]["poll_seconds"] == "9"
    assert payload["env_overrides"]["db_path"] == str(tmp_path / "env.db")
    assert payload["effective"]["poll_seconds"] == 9.0
    assert payload["effective"]["db_path"] == str(tmp_path / "env.db")
    assert payload["restart_required"]["nav_path"] is True


def test_plugin_app_manifest_ws_ticket_sync_and_dedup(tmp_path: Path) -> None:
    from octop.api.deps import current_user, get_server
    from octop.infra.agents.plugins.apps import parse_plugin_apps

    from octop_board.extension import BoardExtension

    plugin_root = Path(__file__).resolve().parents[1]
    apps = parse_plugin_apps(plugin_root, "board")
    assert len(apps) == 1
    app_def = apps[0]
    assert app_def.app_id == "board"
    assert app_def.mode == "iframe"
    assert app_def.entry == "ui/board/index.html"
    assert app_def.localized_name("zh-CN") == "看板"
    assert app_def.localized_name("en-US") == "Board"
    assert parse_plugin_apps(plugin_root, "board")[0].plugin_id == "board"

    store = KanbanStore(tmp_path / "plugin_app.db")
    hub = KanbanEventHub()

    # One-time WS ticket lifecycle
    ticket = hub.issue_ws_ticket(42, ttl_seconds=30.0)
    assert hub.consume_ws_ticket(ticket) == 42
    assert hub.consume_ws_ticket(ticket) is None  # single-use

    # UI prefs persistence
    assert store.get_ui_prefs(1) == {
        "layout_mode": "two-row",
        "feed_open": False,
        "strip_collapsed": False,
        "voice_enabled": False,
    }
    saved_prefs = store.save_ui_prefs(1, {"layout_mode": "single-row", "voice_enabled": True})
    assert saved_prefs["layout_mode"] == "single-row"
    assert saved_prefs["voice_enabled"] is True

    fake_user = SimpleNamespace(id=1, username="tester", is_admin=True)
    fake_server = SimpleNamespace(app_runtime=None, services=None)
    api_app = FastAPI()
    api_app.state.octop_server = fake_server
    api_app.dependency_overrides[current_user] = lambda: fake_user
    api_app.dependency_overrides[get_server] = lambda: fake_server
    api_app.include_router(build_board_router(store=store, hub=hub, get_dispatcher=lambda: None))

    client = TestClient(api_app)
    boot = client.get("/api/board/bootstrap")
    assert boot.status_code == 200
    boot_data = boot.json()
    assert boot_data["ui_prefs"]["layout_mode"] == "single-row"
    assert boot_data["sync_seq"] == 0

    put_prefs = client.put("/api/board/ui-prefs", json={"feed_open": True})
    assert put_prefs.status_code == 200
    assert put_prefs.json()["feed_open"] is True

    # WS ticket + WebSocket connection with ticket
    ticket_res = client.post("/api/board/ws-ticket")
    assert ticket_res.status_code == 200
    ticket_val = ticket_res.json()["ticket"]
    assert "ticket=" in ticket_res.json()["ws_url"]

    with client.websocket_connect(f"/ws/board?ticket={ticket_val}") as ws:
        hello = json.loads(ws.receive_text())
        assert hello["type"] == "connected"
        assert hello["user_id"] == 1

    # Incremental sync captures broadcast frames
    card_res = client.post("/api/board/cards", json={"title": "增量同步验证"})
    assert card_res.status_code == 201
    cid = card_res.json()["id"]
    cmt_res = client.post(f"/api/board/cards/{cid}/comments", json={"body": "同步评论"})
    assert cmt_res.status_code == 201

    sync_res = client.get("/api/board/sync?since=0")
    assert sync_res.status_code == 200
    sync_data = sync_res.json()
    assert sync_data["seq"] >= 1
    assert any(f.get("type") == "comment_added" for f in sync_data["frames"])

    # Relative static asset serving and /board -> /board/ redirect
    redir = client.get("/board", follow_redirects=False)
    assert redir.status_code == 307
    assert redir.headers["location"] == "/board/"
    assert client.get("/board/bridge.js").status_code == 200
    assert client.get("/board/static/bridge.js").status_code == 200

    # Legacy ExtensionNavItem is suppressed when Plugin App is active
    ext = BoardExtension()
    for plugin_id in ("board", "octop-board"):
        fake_pm = SimpleNamespace(
            get_enabled_app=lambda pid, aid, current_id=plugin_id: (
                app_def if (pid, aid) == (current_id, "board") else None
            )
        )
        server_with_plugin_app = SimpleNamespace(paths=SimpleNamespace(root=tmp_path), plugin_manager=fake_pm)
        assert ext.nav_items(server_with_plugin_app, fake_user) == []

    # Plugin App ui/board/index.html must be self-contained (no external CSS/JS subresources
    # that would fail 401 under SameSite=Strict cookie + sandboxed opaque origin)
    bundled_html = (plugin_root / "ui" / "board" / "index.html").read_text(encoding="utf-8")
    assert "<style>" in bundled_html
    assert '<script type="module">' in bundled_html
    assert "./app.css" not in bundled_html
    assert "./app.js" not in bundled_html
