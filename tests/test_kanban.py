"""Unit tests for KanbanStore, Voice policy, FastAPI router, and Harness tools."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from octop_kanban.events import KanbanEventHub
from octop_kanban.models import VoiceSettings
from octop_kanban.router import build_kanban_router
from octop_kanban.store import KanbanStore
from octop_kanban.voice import build_announcement, classify_event_priority, is_in_quiet_hours


def test_store_board_card_lifecycle(tmp_path: Path) -> None:
    store = KanbanStore(tmp_path / "kanban.db")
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
        title="实现看板扩展",
        column="ready",
        priority="urgent",
        assignee_type="agent",
        assignee_id="expert-dev",
        assignee_name="开发专家",
        tags=["kanban", "voice"],
        depends_on=[dep["id"]],
    )

    assert not store.are_dependencies_done(card)
    store.update_card(dep["id"], user_id=1, fields={"column": "done"})
    assert store.are_dependencies_done(card)

    candidates = store.list_ready_dispatch_candidates()
    assert [c["id"] for c in candidates] == [card["id"]]

    # Simulate orphan running state reset on restart
    store.update_card(card["id"], user_id=1, fields={"column": "in_progress", "run_status": "running"})
    assert store.count_running_cards_for_agent("expert-dev") == 1
    reset_count = store.reset_orphaned_running_cards()
    assert reset_count == 1
    reloaded = store.get_card(card["id"], user_id=1)
    assert reloaded is not None
    assert reloaded["column"] == "blocked"
    assert reloaded["run_status"] == "interrupted"

    # Comments & events
    cmt = store.add_comment(card_id=card["id"], user_id=1, body="请重新派发")
    assert cmt["body"] == "请重新派发"
    assert len(store.list_comments(card["id"])) == 1

    evt = store.record_event(
        board_id=board["id"],
        card_id=card["id"],
        user_id=1,
        event_type="card.created",
        message="ok",
    )
    assert store.list_events(user_id=1)[0]["id"] == evt["id"]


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
    assert is_in_quiet_hours(settings, now=dt.datetime(2026, 12, 7, 7, 15))
    assert not is_in_quiet_hours(settings, now=dt.datetime(2026, 12, 7, 14, 0))

    # Quiet hour suppresses non-forced announcement
    assert (
        build_announcement(
            event_type="card.failed",
            settings=settings,
            card={"id": "crd_1", "title": "构建", "assignee_id": "expert-qa"},
            now=dt.datetime(2026, 12, 7, 23, 45),
        )
        is None
    )

    # Active hour generates P0 announcement with per-agent voice mapping
    ann = build_announcement(
        event_type="card.hitl_required",
        settings=settings,
        card={"id": "crd_1", "title": "发布生产", "assignee_id": "expert-qa", "assignee_name": "测试专家"},
        now=dt.datetime(2026, 12, 7, 15, 0),
    )
    assert ann is not None
    assert ann["priority"] == "P0"
    assert ann["voice_id"] == "nova"
    assert "人工审批" in ann["text"]

    # P2 is disabled
    assert (
        build_announcement(
            event_type="card.created",
            settings=settings,
            card={"id": "crd_1", "title": "常规"},
            now=dt.datetime(2026, 12, 7, 15, 0),
        )
        is None
    )


def test_router_api_and_static_spa(tmp_path: Path) -> None:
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
    fake_server = SimpleNamespace(
        app_runtime=SimpleNamespace(
            agent_registry=SimpleNamespace(
                list_agents=lambda uid: [fake_agent],
                get_row=lambda aid: fake_agent if aid == "expert-1" else None,
            ),
            gateway=SimpleNamespace(ws_hub=SimpleNamespace(_active_turns=set())),
            cron_manager=SimpleNamespace(list_all=lambda include_disabled=True: []),
        ),
        services=SimpleNamespace(
            agent_repo=SimpleNamespace(list_shared=lambda **kw: []),
            usage_repo=SimpleNamespace(
                summary=lambda **kw: {"totals": {"total_tokens": 1234, "turns": 5}},
                thread_totals=lambda **kw: {"total_tokens": 420, "input_tokens": 300, "output_tokens": 120},
            ),
            settings_repo=None,
            voice_provider_repo=None,
        ),
    )

    app = FastAPI()
    app.dependency_overrides[current_user] = lambda: fake_user
    app.dependency_overrides[get_server] = lambda: fake_server
    app.include_router(build_kanban_router(store=store, hub=hub, get_dispatcher=lambda: None))

    client = TestClient(app)

    # SPA & static files
    assert client.get("/kanban").status_code == 200
    assert "Mission Control" in client.get("/kanban").text
    assert client.get("/kanban/static/app.js").status_code == 200
    assert client.get("/kanban/static/voice.js").status_code == 200
    assert client.get("/kanban/static/../extension.py").status_code == 404

    # Bootstrap
    boot = client.get("/api/kanban/bootstrap").json()
    assert boot["active_board"]["name"] == "Mission Control"
    assert boot["telemetry"]["summary"]["agents_online"] == 1
    assert boot["telemetry"]["usage"]["today"]["total_tokens"] == 1234

    # Create & patch card
    created = client.post(
        "/api/kanban/cards",
        json={"title": "联调看板接口", "assignee_type": "agent", "assignee_id": "expert-1"},
    )
    assert created.status_code == 201
    cid = created.json()["id"]
    assert created.json()["assignee_name"] == "架构专家"

    patched = client.patch(f"/api/kanban/cards/{cid}", json={"column": "ready", "priority": "urgent"})
    assert patched.status_code == 200
    assert patched.json()["column"] == "ready"

    # Voice settings & test endpoint
    v_put = client.put("/api/kanban/voice/settings", json={"engine": "browser", "speed": 1.2})
    assert v_put.status_code == 200
    assert v_put.json()["engine"] == "browser"
    assert v_put.json()["speed"] == 1.2

    v_test = client.post("/api/kanban/voice/test", json={"text": "播报正常"})
    assert v_test.status_code == 200
    assert v_test.json()["text"] == "播报正常"


@pytest.mark.asyncio
async def test_harness_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OCTOP_KANBAN_DB", str(tmp_path / "tools.db"))
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "octop_kanban_plugin_main",
        Path(__file__).resolve().parents[1] / "main.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    created = json.loads(await mod.kanban_create(title="工具测试任务", priority="high", tags="qa"))
    cid = created["id"]
    listed = json.loads(await mod.kanban_list())
    assert len(listed) == 1 and listed[0]["id"] == cid

    await mod.kanban_comment(cid, "已完成初步分析")
    completed = json.loads(await mod.kanban_complete(cid, "全部测试通过", move_to="review"))
    assert completed["column"] == "review"
    detail = json.loads(await mod.kanban_show(cid))
    assert len(detail["comments"]) == 1
