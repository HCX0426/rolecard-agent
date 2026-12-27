"""整张卡的全部私事往返（2026-12-27）：记忆 + 关系数值 + 对话历史。

为什么单独一档：这三样从前各断一段 —— 记忆能导出不能导入、好感度根本没进卡文件、
对话历史连导出都没有。而"换机"要的恰恰是三样一起回去：她记得你说过的话（记忆）、
她跟你处到哪一步（好感度）、你俩聊过什么（历史）。少一样，换台机器就是另一个人。

实测现场：真实库里 `elysia` 有 5 条记忆、好感度 5.0、2 个会话 71 条消息 ——
从前的导出这三样一条都带不走。

判据是**逐项相等**，不是"导入 201 了"：卡文件是唯一的事实载体，
它承载不住哪一项，就要在这里红。
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from rolecard_agent.api.main import create_app
from rolecard_agent.base.identity import DEFAULT_USER_ID
from rolecard_agent.storage.db import connect
from tests.conftest import ScriptedChat


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    # 带一个脚本化模型：`/api/chat` 要真跑一轮才会往图里写检查点，
    # 而这一档测的正是"检查点里的历史能不能搬走"。
    app = create_app(
        sqlite_path=tmp_path / "app.db",
        model=ScriptedChat([AIMessage(content="嗯嗯，我在听。") for _ in range(20)]),
    )
    with TestClient(app) as c:
        yield c


def _seed(client: TestClient, db_path: Path, *, role_id: str = "elysia") -> None:
    """造一张带全部私事的卡：记忆 + 好感度 + 一段真聊过的对话。"""
    client.post(
        "/api/roles",
        json={
            "role_id": role_id,
            "role_name": "爱莉希雅",
            "system_prompt": "你是爱莉希雅。",
            "temperature": 0.8,
            "pet_pack": "hiyori",
            "reachout_enabled": True,
        },
    )
    conn = connect(db_path)
    for text, pinned, imp in (
        ("用户希望被多夸奖", True, 2),
        ("用户称呼助手为「小爱莉」", False, 1),
    ):
        conn.execute(
            "INSERT INTO role_memory_item (role_id, user_id, uid, text, source, importance,"
            " category, pinned) VALUES (?, ?, ?, ?, 'extract', ?, 'longterm', ?)",
            (role_id, DEFAULT_USER_ID, uuid.uuid4().hex, text, imp, int(pinned)),
        )
    conn.execute(
        "INSERT INTO role_proactive_state (user_id, role_id, affinity, last_interaction_utc,"
        " calibration_json) VALUES (?, ?, ?, ?, ?)",
        (DEFAULT_USER_ID, role_id, 5.0, "2026-12-27 03:04:48", "{}"),
    )
    # 收件箱：她主动找你说过的话。`agent_reachout` 是第五样私事 —— 实测一张卡 68 条里
    # 只有 22 条能在会话历史里找到，剩下那些只存在于这张表。
    for text, state, fired in (
        ("今天晨跑时看到朝霞特别漂亮♪", "read", "affection"),
        ("我猜你肯定又直接瘫在沙发上了♪", "dismissed", "affection"),
    ):
        conn.execute(
            "INSERT INTO agent_reachout (role_id, user_id, role_name, text, state, fired_by,"
            " created_at, read_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                role_id,
                DEFAULT_USER_ID,
                "爱莉希雅",
                text,
                state,
                fired,
                f"2026-12-2{1 + len(text) % 5} 09:00:00",
                "2026-12-21 09:05:00" if state == "read" else None,
            ),
        )
    conn.commit()
    conn.close()


def _chat(client: TestClient, role_id: str, texts: list[str]) -> str:
    """建一条会话并真聊几句（走 `/api/chat`，测试装配里的脚本化模型）。

    为什么坚持走接口而不是直接 `graph.update_state`：**测试连接的生命周期归 TestClient
    管**，绕过它去碰 `app.state.ctx` 的共享连接会撞 "database is locked"（实测踩过）。
    走接口也顺带证明这条历史是"真聊出来的"而不是手搓的形状。
    """
    thread_id = str(client.post("/api/session", json={"role_id": role_id}).json()["thread_id"])
    for text in texts:
        res = client.post("/api/chat", json={"thread_id": thread_id, "message": text})
        assert res.status_code == 200, res.text[:200]
    return thread_id


EXPORT_ALL = (
    "/api/roles/elysia/export"
    "?include_memory=all_active&include_relationship=true&include_sessions=true&include_inbox=true"
)


def test_full_export_carries_all_three(client: TestClient, tmp_path: Path) -> None:
    """开关全开时，记忆 / 关系 / 会话三样都在信封里。"""
    _seed(client, tmp_path / "app.db")
    _chat(client, "elysia", ["你好呀"])
    ext = json.loads(client.get(EXPORT_ALL).text)["data"]["extensions"]["rolecard_agent"]
    assert len(ext["memory"]) == 2
    assert ext["relationship"]["affinity"] == 5.0
    assert ext["sessions"], "对话历史没进卡文件"
    assert sum(len(s["messages"]) for s in ext["sessions"]) >= 2
    assert len(ext["inbox"]) == 2, "她主动说过的话没进卡文件"


def test_default_export_carries_none_of_them(client: TestClient, tmp_path: Path) -> None:
    """一个开关都不开时，三样私事一条都不许出门（隐私口径没因为加了功能而松动）。"""
    _seed(client, tmp_path / "app.db")
    _chat(client, "elysia", ["你好呀"])
    ext = json.loads(client.get("/api/roles/elysia/export").text)["data"]["extensions"][
        "rolecard_agent"
    ]
    for key in ("memory", "relationship", "sessions", "inbox"):
        assert key not in ext, f"{key} 默认不该随卡走"


def test_relationship_switch_is_independent(client: TestClient, tmp_path: Path) -> None:
    """两个新开关各自独立：只开关系不带历史，只开历史不带关系。"""
    _seed(client, tmp_path / "app.db")
    _chat(client, "elysia", ["你好呀"])

    only_rel = json.loads(client.get("/api/roles/elysia/export?include_relationship=true").text)[
        "data"
    ]["extensions"]["rolecard_agent"]
    assert only_rel["relationship"]["affinity"] == 5.0
    assert "sessions" not in only_rel

    only_hist = json.loads(client.get("/api/roles/elysia/export?include_sessions=true").text)[
        "data"
    ]["extensions"]["rolecard_agent"]
    assert only_hist["sessions"]
    assert "relationship" not in only_hist


def test_import_restores_relationship_and_history(tmp_path: Path) -> None:
    """换机整条路：导出 → 全新库 → 导入 → 三样逐项相等。

    目标库是**新建**的（`general_assistant` 之外什么都没有），所以这里验的是
    "一台空机器能不能靠一个卡文件恢复成原来的她"。
    """
    src_db = tmp_path / "src.db"
    app = create_app(
        sqlite_path=src_db,
        model=ScriptedChat([AIMessage(content="嗯嗯，我在听。") for _ in range(20)]),
    )
    with TestClient(app, base_url="http://127.0.0.1") as c:
        _seed(c, src_db)
        thread_id = _chat(c, "elysia", ["今天有点累", "晚安"])
        before_msgs = _messages_of(src_db, thread_id)
        conn = connect(src_db)
        before_inbox = [
            {k: r[k] for k in ("text", "state", "fired_by", "created_at", "read_at")}
            for r in conn.execute(
                "SELECT text, state, fired_by, created_at, read_at FROM agent_reachout"
                " WHERE role_id = 'elysia' ORDER BY created_at"
            ).fetchall()
        ]
        conn.close()
        card = c.get(EXPORT_ALL).content

    dst_db = tmp_path / "dst.db"
    app2 = create_app(sqlite_path=dst_db)
    with TestClient(app2, base_url="http://127.0.0.1") as c2:
        imp = c2.post(
            "/api/roles/import",
            files={"file": ("elysia.card.v2.json", card, "application/json")},
        )
        assert imp.status_code == 201, imp.text[:300]
        report = imp.json()["report"]
        assert report["memory_items_written"] == 2
        assert report["relationship_restored"] is True
        assert report["sessions_restored"] == 1
        assert report["messages_restored"] == len(before_msgs)
        assert report["inbox_restored"] == 2

    # 好感度
    conn = connect(dst_db)
    row = conn.execute(
        "SELECT affinity, last_interaction_utc FROM role_proactive_state"
        " WHERE user_id = ? AND role_id = 'elysia'",
        (DEFAULT_USER_ID,),
    ).fetchone()
    assert row is not None, "好感度没写回来"
    assert row["affinity"] == 5.0
    assert row["last_interaction_utc"] == "2026-12-27 03:04:48"
    # 会话
    thread = conn.execute(
        "SELECT thread_id, title FROM session_thread WHERE current_role_id = 'elysia'"
    ).fetchone()
    assert thread is not None, "会话没写回来"
    assert thread["thread_id"] == thread_id, "会话 id 变了，编辑历史会寻址不到"
    conn.close()
    # 消息：与源库逐条相等（含 id —— 前端编辑/删除历史靠它）
    assert _messages_of(dst_db, thread_id) == before_msgs
    # 收件箱：内容、状态、由头、时间逐项相等（id 不比较 —— 那是本机自增主键）
    conn = connect(dst_db)
    after_inbox = [
        {k: r[k] for k in ("text", "state", "fired_by", "created_at", "read_at")}
        for r in conn.execute(
            "SELECT text, state, fired_by, created_at, read_at FROM agent_reachout"
            " WHERE role_id = 'elysia' ORDER BY created_at"
        ).fetchall()
    ]
    conn.close()
    assert after_inbox == before_inbox, f"收件箱没能原样回来：{after_inbox} vs {before_inbox}"


def _messages_of(db_path: Path, thread_id: str) -> list[dict[str, object]]:
    """从库里读回一条线程的消息（走图，与前端回放同一入口）。"""
    from rolecard_agent.api.message_view import serialize_message
    from rolecard_agent.core.agent.graph import build_graph_config

    app = create_app(sqlite_path=db_path)
    with TestClient(app, base_url="http://127.0.0.1"):
        # 共享上下文就在 `app.state.ctx` 上（`get_context` 只是给 Request 套一层视图）。
        shared = app.state.ctx  # type: ignore[attr-defined]
        config = build_graph_config(thread_id, shared.settings)
        snapshot = shared.app_state["graph"].get_state(config)
        return [serialize_message(m) for m in list((snapshot.values or {}).get("messages") or [])]


def test_import_without_these_fields_is_still_fine(client: TestClient, tmp_path: Path) -> None:
    """别家产的 ST 卡没有这些段：照旧能导，不多写一条记忆、不多建一个会话。"""
    card = {
        "spec": "chara_card_v2",
        "spec_version": "2.0",
        "data": {"name": "外来的卡", "description": "一段人设。"},
    }
    imported = client.post(
        "/api/roles/import",
        files={"file": ("x.card.v2.json", json.dumps(card).encode(), "application/json")},
    )
    assert imported.status_code == 201, imported.text[:300]
    report = imported.json()["report"]
    assert report["memory_items_written"] == 0
    assert report["relationship_restored"] is False
    assert report.get("sessions_restored", 0) == 0
    assert report.get("inbox_restored", 0) == 0
    conn = connect(tmp_path / "app.db")
    assert conn.execute("SELECT 1 FROM session_thread").fetchone() is None
    conn.close()
