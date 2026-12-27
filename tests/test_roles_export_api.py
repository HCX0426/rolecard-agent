"""角色卡导出（R1031-13，设计稿 §3「隐私出口」的实现验收）。

四波审计与产品代理同日点名的 P1 欠账：设计稿把"导出/分享角色卡时真删记忆行
（只带 pinned+active 且需显式勾选）"当既定规矩引用，实现却不存在 —— 卡只能进不能出。
这一文件钉四件事：V2 形状成立、记忆默认不出门、显式勾选只放 pinned+active、
越权与坏参数大声 4xx。
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rolecard_agent.api.main import create_app
from rolecard_agent.base.identity import DEFAULT_USER_ID
from rolecard_agent.storage.db import connect


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    app = create_app(sqlite_path=tmp_path / "app.db")
    with TestClient(app) as c:
        yield c


def _seed_memory(db_path: Path, role_id: str, *, text: str, pinned: bool) -> None:
    conn = connect(db_path)
    conn.execute(
        "INSERT INTO role_memory_item (role_id, user_id, uid, text, source, importance, category,"
        " pinned, invalidated_at)"
        " VALUES (?, ?, ?, ?, 'manual', 2, 'longterm', ?, ?)",
        (role_id, DEFAULT_USER_ID, uuid.uuid4().hex, text, int(pinned), None),
    )
    conn.commit()
    conn.close()


def _seed_memory_invalidated(db_path: Path, role_id: str, *, text: str) -> None:
    conn = connect(db_path)
    conn.execute(
        "INSERT INTO role_memory_item (role_id, user_id, uid, text, source, importance, category,"
        " pinned, invalidated_at)"
        " VALUES (?, ?, ?, ?, 'manual', 2, 'longterm', 1, CURRENT_TIMESTAMP)",
        (role_id, DEFAULT_USER_ID, uuid.uuid4().hex, text),
    )
    conn.commit()
    conn.close()


def test_export_roundtrips_v2_shape(client: TestClient) -> None:
    """导出是 ST V2 JSON：spec/data 嵌套、name/description/mes_example 都在。"""
    client.post(
        "/api/roles",
        json={
            "role_id": "exporter",
            "role_name": "出口测试员",
            "system_prompt": "你是出口测试员。",
            "description": "一份用于导出的卡",
        },
    )
    res = client.get("/api/roles/exporter/export")
    assert res.status_code == 200, res.text[:200]
    assert res.headers["content-type"].startswith("application/json")
    assert "attachment" in res.headers.get("content-disposition", "")
    payload = json.loads(res.text)
    assert payload["spec"] == "chara_card_v2"
    data = payload["data"]
    assert data["name"] == "出口测试员"
    assert data["description"] == "你是出口测试员。"
    assert data["creator_notes"] == "一份用于导出的卡"
    # 范例通道已删（2026-11-06）：导出不编造 ST 对话示例，键还在、恒为空串
    # （ST 侧对该字段的形状不敏感，空串是它自家的"没有示例"写法）。
    assert data["mes_example"] == ""


def test_export_memory_stays_home_by_default(client: TestClient, tmp_path: Path) -> None:
    """默认导出**不带任何记忆行** —— 设计稿 §3：导出是卡的出口，不是记忆的出口。"""
    db_path = tmp_path / "app.db"
    client.post("/api/roles", json={"role_id": "quiet", "role_name": "q", "system_prompt": "x"})
    _seed_memory(db_path, "quiet", text="对青霉素过敏", pinned=True)
    payload = json.loads(client.get("/api/roles/quiet/export").text)
    ext = payload["data"]["extensions"]["rolecard_agent"]
    assert "memory" not in ext


def test_export_opt_in_memory_carries_only_pinned_active(
    client: TestClient, tmp_path: Path
) -> None:
    """显式勾选 `?include_memory=pinned_active`：置顶且未失效的才出门，其余一律不留。"""
    db_path = tmp_path / "app.db"
    client.post("/api/roles", json={"role_id": "keeper", "role_name": "k", "system_prompt": "x"})
    _seed_memory(db_path, "keeper", text="置顶且活着", pinned=True)
    _seed_memory(db_path, "keeper", text="没置顶", pinned=False)
    _seed_memory_invalidated(db_path, "keeper", text="置顶但已失效")
    payload = json.loads(client.get("/api/roles/keeper/export?include_memory=pinned_active").text)
    memory = payload["data"]["extensions"]["rolecard_agent"]["memory"]
    assert [m["text"] for m in memory] == ["置顶且活着"]


def test_export_rejects_unknown_opt_in_and_missing_role(client: TestClient) -> None:
    assert client.get("/api/roles/keeper/export?include_memory=all").status_code == 400
    missing = client.get("/api/roles/no-such-role/export")
    assert missing.status_code == 404
    # 正文来自 `api/errors._FAMILIES` 的 handler（`str(exc)`），不是路由里手拼的那句
    # "角色不存在：x" —— 那条 catch 是死代码，2026-12-27 审计 P2 已删。钉住正文来源，
    # 因为"同一件事两种说法"正是这次要消灭的东西，而 status 码两种实现都一样、断言不出来。
    assert "role not found" in str(missing.json()["detail"])


def test_export_then_import_restores_the_card_through_http(client: TestClient) -> None:
    """换机场景：导出的文件导回本服务，卡要一模一样。

    这条走的是真实路由（不是 `parse_sillytavern_card` 直调）：导出与导入是两段代码，
    它们各自的用例都能绿，而"中间那份文件"才是唯一的事实 —— 2026-12-27 之前它承载不住参数，
    于是导回去的 `elysia` 变成 `st_27c11479`、0.8 变 0.7、桌宠与主动消息消失。
    """
    body = {
        "role_id": "elysia",
        "role_name": "爱莉希雅",
        "system_prompt": "你是爱莉希雅。\n\n第二段。",
        "description": "粉色妖精小姐",
        "temperature": 0.8,
        "tool_whitelist": ["search_knowledge", "web_search"],
        "knowledge_scopes": ["elysia_lore"],
        "pet_pack": "hiyori",
        "accent": "#ff9ec4",
        "greeting_at": "08:30",
        "reachout_keep": 20,
        "reachout_enabled": True,
    }
    original = client.post("/api/roles", json=body).json()
    exported = client.get("/api/roles/elysia/export").content
    assert client.delete("/api/roles/elysia").status_code == 204

    imported = client.post(
        "/api/roles/import",
        files={"file": ("elysia.card.v2.json", exported, "application/json")},
    )
    assert imported.status_code == 201, imported.text[:200]
    restored = imported.json()["role"]
    for field in (
        "role_id",
        "role_name",
        "system_prompt",
        "description",
        "temperature",
        "tool_whitelist",
        "knowledge_scopes",
        "pet_pack",
        "accent",
        "greeting_at",
        "reachout_keep",
        "reachout_enabled",
    ):
        assert restored[field] == original[field], f"{field} 没能通过文件往返"
    # 同一个 id 导回，不再是 slug 化出来的另一个角色
    assert imported.json()["report"]["role_id_source"] == "extensions"
