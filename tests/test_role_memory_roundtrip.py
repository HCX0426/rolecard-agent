"""记忆随卡往返（2026-12-27）：导出带得出、导入写得回、置顶不丢。

为什么单独一档：记忆的"出去"与"回来"从前是两条各写一半的路 —— 导出能把记忆写进卡文件
（`?include_memory=pinned_active`），导入却只读正文与参数，**反向根本不存在**。于是
"带着记忆导出 → 重装 → 导入"这一步记忆全掉，而换机恰恰是唯一需要它的场景。

实测现场（真实数据）：`elysia` 8 条记忆（5 条未失效、3 条已失效），`pinned_active`
导出 0 条（一条都没置顶），导回来 0 条。这两件事叠在一起，等于记忆这条路完全不通。

三格判据：
① `all_active` 带全部未失效条目（已失效的不带 —— 那是"能查、能撤销"，不是她记得的事）；
② 导入把条目真的写进库，条数对得上；
③ `pinned` / `importance` / `category` 逐条还原 —— 置顶是**用户亲手给的信号**，
   从前导出只带后两项，往返一趟用户钉过的那几条会悄悄降回普通条目。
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


def _seed_memory(db_path: Path, role_id: str, *, text: str, pinned: bool, **extra: object) -> None:
    conn = connect(db_path)
    conn.execute(
        "INSERT INTO role_memory_item (role_id, user_id, uid, text, source, importance, category,"
        " pinned, invalidated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            role_id,
            DEFAULT_USER_ID,
            uuid.uuid4().hex,
            text,
            str(extra.get("source", "extract")),
            int(extra.get("importance", 1)),  # type: ignore[call-overload]
            str(extra.get("category", "longterm")),
            int(pinned),
            extra.get("invalidated_at"),
        ),
    )
    conn.commit()
    conn.close()


def _create(client: TestClient, role_id: str = "elysia") -> None:
    client.post(
        "/api/roles",
        json={"role_id": role_id, "role_name": "爱莉希雅", "system_prompt": "你是爱莉希雅。"},
    )


def _memory_of(db_path: Path, role_id: str) -> list[dict[str, object]]:
    conn = connect(db_path)
    rows = conn.execute(
        "SELECT text, pinned, importance, category FROM role_memory_item"
        " WHERE role_id = ? AND invalidated_at IS NULL ORDER BY text",
        (role_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def test_all_active_carries_every_active_entry(client: TestClient, tmp_path: Path) -> None:
    """`all_active` 带全部未失效条目；已失效的一条都不带。"""
    db = tmp_path / "app.db"
    _create(client)
    _seed_memory(db, "elysia", text="用户希望被多夸奖", pinned=False)
    _seed_memory(db, "elysia", text="用户称呼助手为小爱莉", pinned=True, importance=2)
    _seed_memory(db, "elysia", text="已经作废的旧事实", pinned=False, invalidated_at="2026-01-01")

    payload = json.loads(client.get("/api/roles/elysia/export?include_memory=all_active").text)
    carried = payload["data"]["extensions"]["rolecard_agent"]["memory"]
    assert sorted(m["text"] for m in carried) == ["用户希望被多夸奖", "用户称呼助手为小爱莉"]
    assert all(m["pinned"] for m in carried if m["text"] == "用户称呼助手为小爱莉")


def test_pinned_active_still_only_pinned(client: TestClient, tmp_path: Path) -> None:
    """老那一档的语义一个字没改：只带置顶且未失效的。"""
    db = tmp_path / "app.db"
    _create(client)
    _seed_memory(db, "elysia", text="钉住的", pinned=True)
    _seed_memory(db, "elysia", text="没钉的", pinned=False)
    payload = json.loads(client.get("/api/roles/elysia/export?include_memory=pinned_active").text)
    carried = payload["data"]["extensions"]["rolecard_agent"]["memory"]
    assert [m["text"] for m in carried] == ["钉住的"]


def test_default_export_carries_no_memory(client: TestClient, tmp_path: Path) -> None:
    """默认仍然不带 —— 设计稿 §3 的隐私口径，这一条没有因为加了新档而松动。"""
    db = tmp_path / "app.db"
    _create(client)
    _seed_memory(db, "elysia", text="私密的事", pinned=True)
    payload = json.loads(client.get("/api/roles/elysia/export").text)
    assert "memory" not in payload["data"]["extensions"]["rolecard_agent"]


def test_roundtrip_restores_memory_with_pinned_and_tiers(
    client: TestClient, tmp_path: Path
) -> None:
    """导出 → 删卡 → 导入：条目、置顶、显著性、分层逐条还原。

    这条是换机场景的整条路。从前它断在第二半：导入侧根本不读 `memory`，
    导回来 0 条，而两侧各自的用例都是绿的。
    """
    db = tmp_path / "app.db"
    _create(client)
    _seed_memory(db, "elysia", text="用户希望被多夸奖，不嫌多", pinned=True, importance=1)
    _seed_memory(db, "elysia", text="用户称呼助手为小爱莉", pinned=False, importance=2)
    _seed_memory(
        db, "elysia", text="用户睡到10点多才起床。", pinned=False, importance=1, category="session"
    )
    before = _memory_of(db, "elysia")
    assert len(before) == 3

    card = client.get("/api/roles/elysia/export?include_memory=all_active").content
    assert client.delete("/api/roles/elysia").status_code == 204

    imported = client.post(
        "/api/roles/import",
        files={"file": ("elysia.card.v2.json", card, "application/json")},
    )
    assert imported.status_code == 201, imported.text[:300]
    assert imported.json()["report"]["memory_items_written"] == 3

    after = _memory_of(db, "elysia")
    assert after == before, f"记忆没能原样回来：\n导入前 {before}\n导入后 {after}"


def test_import_without_memory_is_still_fine(client: TestClient, tmp_path: Path) -> None:
    """没有记忆段的卡（别家产的 ST 卡、或者导出时没勾）照旧能导进来，不多写一条。"""
    card = {
        "spec": "chara_card_v2",
        "spec_version": "2.0",
        "data": {"name": "外来的卡", "description": "一段人设。", "creator_notes": ""},
    }
    imported = client.post(
        "/api/roles/import",
        files={"file": ("x.card.v2.json", json.dumps(card).encode(), "application/json")},
    )
    assert imported.status_code == 201, imported.text[:300]
    assert imported.json()["report"]["memory_items_written"] == 0
    assert _memory_of(tmp_path / "app.db", imported.json()["role"]["role_id"]) == []


def test_bad_memory_entries_are_counted_not_silently_dropped(
    client: TestClient, tmp_path: Path
) -> None:
    """形状不对的记忆条目不静默吞掉：进对账单，好条目照常写入。"""
    card = {
        "spec": "chara_card_v2",
        "spec_version": "2.0",
        "data": {
            "name": "半坏记忆的卡",
            "description": "人设。",
            "extensions": {
                "rolecard_agent": {
                    "memory": [
                        {"text": "这条是好的"},
                        {"text": "   "},
                        {"no_text": True},
                        "不是对象",
                    ]
                }
            },
        },
    }
    imported = client.post(
        "/api/roles/import",
        files={"file": ("x.card.v2.json", json.dumps(card).encode(), "application/json")},
    )
    assert imported.status_code == 201
    report = imported.json()["report"]
    assert report["memory_items_written"] == 1
    assert report["memory_entries_dropped"] == 3
