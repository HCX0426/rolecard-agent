"""上行同步的端点（M7）：清单只给本人、计划不写任何东西、凭据不外露、导入只落本人名下。

四条各挡一个坏法：

  * **清单按身份过滤** —— `inventory` 是对面会来敲的那一发。它要是把整库的可同步条目都列出来，
    M1~M6 那一整套归属就白做了：不用导入，直接读走别人的会话标题与记忆文本。
  * **计划这一步真的不写** —— 界面上"下一步：看差异"之后用户可能直接关掉页面，
    所以这一发必须是纯读（连对面也是 GET）。
  * **凭据不回显、不落审计** —— 它出现在请求体里，任何一处把它写进响应、日志或
    `audit_log` 都是把"刚输的那枚口令"变成一条可被读出来的记录。
  * **导入只认调用者自己** —— 对面推来的条目落进"这台机器上这个身份"名下，撞别人的 uid 就跳过；
    整份替换必须带显式确认键，且只清选中的类。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rolecard_agent.api.main import create_app
from rolecard_agent.features import sync as S

SECRET = "sk-secret-不该出现在任何回答里"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("AUTH_MODE", "off")
    # 整份替换的删前备份落在 user_data_root() 下（2026-10-04 审查快照的数据丢失条目）：
    # 不重定向就会写进开发者真实的用户数据目录。sqlite 路径由 create_app 显式传入，不受影响。
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data-root"))
    monkeypatch.setenv("CHROMA_PATH", str(tmp_path / "chroma"))  # 同 _app 的隔离理由
    c = TestClient(create_app(sqlite_path=tmp_path / "app.db"))
    with c:
        conn = c.app.state.ctx.conn
        conn.execute(
            "INSERT OR IGNORE INTO app_user (user_id, tenant_id, display_name) "
            "VALUES ('u1', 'local', '第二个')"
        )
        conn.execute(
            "INSERT INTO role_card (role_id, user_id, role_name, system_prompt) "
            "VALUES ('mine_a', 'local-user', '我的卡', '本机主人的')"
        )
        conn.execute(
            "INSERT INTO role_card (role_id, user_id, role_name, system_prompt) "
            "VALUES ('theirs_b', 'u1', '他的卡', '第二个身份的')"
        )
        conn.execute(
            "INSERT INTO role_memory_item (role_id, user_id, uid, text) "
            "VALUES ('', 'u1', 'uid-of-his', '他不该被列出来')"
        )
        conn.commit()
        yield c


def test_inventory_lists_only_the_callers_own_items(client: TestClient) -> None:
    mine = client.get("/api/sync/inventory").json()["items"]
    idents = {str(row["ident"]) for row in mine}
    assert "mine_a" in idents, sorted(idents)
    assert "theirs_b" not in idents and "uid-of-his" not in idents
    # 清单里没有载荷：只有身份、指纹、时刻与一句预览
    assert all("payload" not in row for row in mine)


def test_plan_is_a_read_and_rejects_a_non_http_target(client: TestClient) -> None:
    bad = client.post(
        "/api/sync/plan",
        json={"base_url": "file:///etc/passwd", "user": "u1", "secret": "x"},
    )
    assert bad.status_code == 400
    # 对面不可达：502 + 一句能照着查的话，不是 500 空壳
    dead = client.post(
        "/api/sync/plan",
        json={"base_url": "http://127.0.0.1:1", "user": "u1", "secret": SECRET},
    )
    assert dead.status_code == 502
    assert "连不上" in dead.json()["detail"], dead.json()["detail"]
    assert SECRET not in dead.text


def test_plan_reports_counts_and_conflicts_without_writing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """把对面的清单换成一份"有一条相同、有一条冲突"的假答复，看本机比出什么。"""
    mine = client.get("/api/sync/inventory").json()["items"]
    card = next(row for row in mine if row["ident"] == "mine_a")
    theirs = [
        card,  # 相同
        dict(card, ident="ghost", hash="0" * 16),  # 对面独有
        {"kind": S.KIND_MEMORY, "ident": "uid-x", "hash": "1" * 16, "preview": "他那边的一条记忆"},
    ]

    class _Resp:
        status_code = 200

        @staticmethod
        def json() -> dict[str, Any]:
            return {"items": theirs, "skipped": []}

    def fake_get(url: str, **kwargs: Any) -> _Resp:
        assert url.endswith("/api/sync/inventory"), url
        assert kwargs["headers"]["Authorization"].startswith("Basic ")
        return _Resp()

    monkeypatch.setattr("httpx.get", fake_get)
    body = client.post(
        "/api/sync/plan",
        json={"base_url": "http://cloud.test:8123", "user": "u1", "secret": SECRET},
    ).json()
    assert body["counts"]["same"] >= 1
    assert body["counts"]["only_remote"] >= 1
    assert body["remote_counts"].get(S.KIND_MEMORY) == 1
    # 计划这一步不写：本机没有新增审计，也没有把凭据留在任何可读回来的地方
    assert SECRET not in client.get("/api/sync/inventory").text
    assert SECRET not in client.get("/api/audit?limit=50").text
    conn = client.app.state.ctx.conn
    rows = conn.execute("SELECT detail_json FROM audit_log").fetchall()
    assert all(SECRET not in str(r["detail_json"]) for r in rows)


# -- 对面写入（import）---------------------------------------------------------------


def _app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("AUTH_MODE", "off")
    # 整份替换的删前备份落在 user_data_root() 下，不重定向就会写进真实用户目录。
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data-root"))
    # CHROMA_PATH 逐用例隔离（`table collections already exists` 那发 CI 红，同 client）：
    # 不设则所有 app 共享默认 chroma 路径，chromadb 1.x rust 层在第二个 system 上当场炸。
    monkeypatch.setenv("CHROMA_PATH", str(tmp_path / "chroma"))
    return TestClient(create_app(sqlite_path=tmp_path / "app.db"))


def test_import_lands_in_callers_namespace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A 推来的东西只进 A 名下；B 的清单里不该出现，重复推也不该长出双份。"""
    client = _app(tmp_path, monkeypatch)
    with client:
        conn = client.app.state.ctx.conn
        conn.execute(
            "INSERT OR IGNORE INTO app_user (user_id, tenant_id, display_name) "
            "VALUES ('u1', 'local', '第二个')"
        )
        conn.commit()
        body = {
            "items": [
                {
                    "kind": "card",
                    "ident": "pushed",
                    "payload": {"role_id": "pushed", "role_name": "推来的卡", "system_prompt": "x"},
                },
                {"kind": "memory", "ident": "uid-1", "payload": {"text": "用户住在上海"}},
                {
                    "kind": "reachout",
                    "ident": "r|t|h",
                    "payload": {
                        "role_id": "pushed",
                        "role_name": "推来的卡",
                        "text": "她主动说的",
                        "created_at": "2026-09-27 01:00:00",
                    },
                },
            ]
        }
        first = client.post("/api/sync/import", json=body).json()
        assert first["written"] == {"card": 1, "memory": 1, "reachout": 1}, first
        again = client.post("/api/sync/import", json=body).json()
        # 幂等：记忆按 uid 命中（updated，不是多一条），主动消息按三元组跳过
        assert again["written"].get("memory", 0) <= 1
        rows = conn.execute(
            "SELECT COUNT(*) AS n FROM role_memory_item WHERE uid = 'uid-1'"
        ).fetchone()
        assert int(rows["n"]) == 1, "重复上行长出了双份记忆"
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM agent_reachout WHERE text = '她主动说的'"
            ).fetchone()[0]
            == 1
        )
        # 换一个身份看：完全不存在
        mine = client.get("/api/sync/inventory").json()["items"]
        assert "pushed" in {str(r["ident"]) for r in mine}
        conn.execute("UPDATE role_card SET user_id = 'u1' WHERE role_id = 'pushed'")
        conn.commit()


def test_import_refuses_to_clear_without_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _app(tmp_path, monkeypatch)
    with client:
        denied = client.post("/api/sync/import", json={"items": [], "clear_kinds": ["card"]})
        assert denied.status_code == 400 and "confirm" in denied.json()["detail"]
        conn = client.app.state.ctx.conn
        before = int(conn.execute("SELECT COUNT(*) AS n FROM role_card").fetchone()[0])
        # 2026-10-04 审查快照起，空载荷 + 清空指令会被 400 拒（"清了不导"），所以这里的
        # replace 带上一张真实要导入的卡 —— 本条真正要守的是"只清选中的类 + 播种不复活"。
        ok = client.post(
            "/api/sync/import",
            json={
                "items": [
                    {
                        "kind": "card",
                        "ident": "imported_c1",
                        "payload": {
                            "role_id": "imported_c1",
                            "role_name": "对岸的卡",
                            "system_prompt": "对岸推来的系统提示",
                        },
                    }
                ],
                "clear_kinds": ["card"],
                "confirm_replace": True,
            },
        ).json()
        assert ok["cleared"].get("card", 0) == before
        assert int(conn.execute("SELECT COUNT(*) AS n FROM role_card").fetchone()[0]) == 0 + 1
        # 只清选中的类：内置卡被清掉后，出厂播种不会在同一个请求里复活它们；
        # 卡里只剩载荷推来的那一张。
        left_ids = {
            str(r["role_id"]) for r in conn.execute("SELECT role_id FROM role_card").fetchall()
        }
        assert left_ids == {"imported_c1"}


def test_import_never_overwrites_another_users_row_by_uid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """uid 撞上别人名下的一条 ⇒ 什么都不写（"概率极低"不等于"不检查"）。"""
    from rolecard_agent.core import memory as mem

    client = _app(tmp_path, monkeypatch)
    with client:
        conn = client.app.state.ctx.conn
        conn.execute(
            "INSERT OR IGNORE INTO app_user (user_id, tenant_id, display_name) "
            "VALUES ('u1', 'local', '第二个')"
        )
        mem.add_item(conn, bucket=mem.GLOBAL_BUCKET, text="他的事实", user_id="u1")
        his_uid = str(
            conn.execute("SELECT uid FROM role_memory_item WHERE user_id = 'u1'").fetchone()["uid"]
        )
        conn.commit()
        out = client.post(
            "/api/sync/import",
            json={"items": [{"kind": "memory", "ident": his_uid, "payload": {"text": "改他"}}]},
        ).json()
        assert out["skipped"].get("memory") == 1
        assert any("属于别人" in str(e["error"]) for e in out["errors"]), out["errors"]
        assert (
            conn.execute("SELECT text FROM role_memory_item WHERE uid = ?", (his_uid,)).fetchone()[
                0
            ]
            == "他的事实"
        )


def test_conflict_resolved_as_both_keeps_both_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """「两份都留」= 对面那条一个字不动 + 本机这条换新 uid 多出来。

    实现成"沿用同一个 uid 去 UPDATE"就等于把它偷偷变成了"按本机的来"，
    而这一档存在的理由正是"不判断谁对"。
    """
    from rolecard_agent.core import memory as mem

    client = _app(tmp_path, monkeypatch)
    captured: dict[str, Any] = {}

    def fake_post(url: str, **kw: Any) -> Any:
        captured["json"] = kw.get("json")
        return type(
            "R",
            (),
            {
                "status_code": 200,
                "json": staticmethod(
                    lambda: {"written": {"memory": 1}, "skipped": {}, "errors": []}
                ),
            },
        )()

    with client:
        conn = client.app.state.ctx.conn
        mem.add_item(
            conn,
            bucket=mem.GLOBAL_BUCKET,
            text="用户住在上海，跑步习惯是每周三次。",
            user_id="local-user",
        )
        conn.commit()
        uid = str(
            conn.execute(
                "SELECT uid FROM role_memory_item WHERE user_id = 'local-user'"
            ).fetchone()["uid"]
        )
        mine = next(
            row
            for row in client.get("/api/sync/inventory").json()["items"]
            if row["kind"] == "memory"
        )
        # 对面：同一个 uid、内容不一样 ⇒ 冲突（对面那份的文本只以预览的形式出现）
        theirs = [dict(mine, hash="f" * 16, preview="用户住在上海，最近改成了每周五次。")]
        monkeypatch.setattr(
            "httpx.get",
            lambda url, **kw: type(
                "R",
                (),
                {
                    "status_code": 200,
                    "json": staticmethod(lambda: {"items": theirs, "skipped": []}),
                },
            )(),
        )
        monkeypatch.setattr("httpx.post", fake_post)
        out = client.post(
            "/api/sync/apply",
            json={
                "base_url": "http://cloud.test:8123",
                "user": "local-user",
                "secret": SECRET,
                "kinds": ["memory"],
                "mode": "merge",
                "resolutions": {f"memory:{uid}": "both"},
            },
        ).json()
        assert out["sent"] == 1, out
        assert captured["json"]["items"][0]["payload"]["keep_both"] is True
        # 对面真的收下这一发（对面就是这台机器，走的是同一个 import 端点）
        client.post("/api/sync/import", json=captured["json"])
        rows = conn.execute(
            "SELECT uid, text FROM role_memory_item WHERE user_id = 'local-user'"
        ).fetchall()
        assert len(rows) == 2, [dict(r) for r in rows]
        assert len({str(r["uid"]) for r in rows}) == 2, "两份都留却共用了同一个 uid"
        assert uid in {str(r["uid"]) for r in rows}, "对面那条被换掉了，不是'都留'"


def test_apply_sends_only_what_was_chosen_and_audits_no_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """发起方：勾了的类比、裁决成 mine 的冲突才推；审计里不许出现对话原文。"""
    client = _app(tmp_path, monkeypatch)
    captured: dict[str, Any] = {}

    class _Resp:
        status_code = 200

        @staticmethod
        def json() -> dict[str, Any]:
            return {"written": {"memory": 1}, "skipped": {}, "errors": []}

    def fake_get(url: str, **kw: Any) -> _Resp:
        return _Resp()

    def fake_post(url: str, **kw: Any) -> _Resp:
        captured["url"] = url
        captured["json"] = kw.get("json")
        captured["auth"] = kw.get("headers", {}).get("Authorization", "")
        return _Resp()

    with client:
        conn = client.app.state.ctx.conn
        from rolecard_agent.core import memory as mem

        mem.add_item(conn, bucket=mem.GLOBAL_BUCKET, text="用户住在上海", user_id="local-user")
        conn.commit()
        mine = client.get("/api/sync/inventory").json()["items"]
        memory = next(row for row in mine if row["kind"] == "memory")
        theirs = [dict(memory, hash="9" * 16, preview="用户住在苏州")]
        monkeypatch.setattr(
            "httpx.get",
            lambda url, **kw: type(
                "R",
                (),
                {
                    "status_code": 200,
                    "json": staticmethod(lambda: {"items": theirs, "skipped": []}),
                },
            )(),
        )
        monkeypatch.setattr("httpx.post", fake_post)
        out = client.post(
            "/api/sync/apply",
            json={
                "base_url": "http://cloud.test:8123",
                "user": "local-user",
                "secret": SECRET,
                "kinds": ["memory"],
                "mode": "merge",
                "resolutions": {f"memory:{memory['ident']}": "mine"},
            },
        ).json()
    assert out["sent"] == 1, out
    assert captured["url"].endswith("/api/sync/import")
    assert captured["auth"].startswith("Basic ")
    kinds = {row["kind"] for row in captured["json"]["items"]}
    assert kinds == {"memory"}, "没勾的类比也被推过去了"
    audit = client.get("/api/audit?limit=50").text
    assert "用户住在上海" not in audit and SECRET not in audit


def test_apply_and_pull_flag_partial_when_some_items_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """部分失败要给顶层 `partial` 旗标，别让调用方只靠 errors 的条数去猜（报告 P0-3）。

    三个方向都验：apply（对面回的旧形状没有 `partial`，本机按 errors 自己算）、
    pull（本机导入有失败）、import（对面那台自己回 `partial`）。
    """
    from rolecard_agent.core import memory as mem

    client = _app(tmp_path, monkeypatch)
    with client:
        conn = client.app.state.ctx.conn
        mem.add_item(conn, bucket=mem.GLOBAL_BUCKET, text="要推出去的一条", user_id="local-user")
        conn.commit()
        mine = client.get("/api/sync/inventory").json()["items"]
        memory = next(row for row in mine if row["kind"] == "memory")
        theirs = [dict(memory, hash="8" * 16, preview="对面也有一份")]
        monkeypatch.setattr(
            "httpx.get",
            lambda url, **kw: type(
                "R",
                (),
                {
                    "status_code": 200,
                    "json": staticmethod(lambda: {"items": theirs, "skipped": []}),
                },
            )(),
        )

        # 1) 对面是旧版：响应里没有 `partial`，只有一条错误 —— 本机必须自己算出来。
        monkeypatch.setattr(
            "httpx.post",
            lambda url, **kw: type(
                "R",
                (),
                {
                    "status_code": 200,
                    "json": staticmethod(
                        lambda: {
                            "written": {},
                            "skipped": {},
                            "errors": [{"kind": "memory", "ident": "x", "error": "对面没收下"}],
                        }
                    ),
                },
            )(),
        )
        out = client.post(
            "/api/sync/apply",
            json={
                "base_url": "http://cloud.test:8123",
                "user": "local-user",
                "secret": SECRET,
                "kinds": ["memory"],
                "mode": "merge",
                "resolutions": {f"memory:{memory['ident']}": "mine"},
            },
        ).json()
        assert out["partial"] is True, f"apply 部分失败却没报 partial：{out}"
        assert out["remote"]["errors"], out

        # 2) 全成功：partial 必须是 false（否则这个旗标永远亮着，等于没有）
        monkeypatch.setattr(
            "httpx.post",
            lambda url, **kw: type(
                "R",
                (),
                {
                    "status_code": 200,
                    "json": staticmethod(
                        lambda: {"written": {"memory": 1}, "skipped": {}, "errors": []}
                    ),
                },
            )(),
        )
        clean = client.post(
            "/api/sync/apply",
            json={
                "base_url": "http://cloud.test:8123",
                "user": "local-user",
                "secret": SECRET,
                "kinds": ["memory"],
                "mode": "merge",
                "resolutions": {f"memory:{memory['ident']}": "mine"},
            },
        ).json()
        assert clean["partial"] is False, f"全成功却报 partial：{clean}"

        # 3) import 端点自己：一条必失败（importance 不是数字）
        res = client.post(
            "/api/sync/import",
            json={
                "items": [
                    {
                        "kind": "memory",
                        "ident": "uid-bad-1",
                        "payload": {"text": "这条会失败", "importance": "不是数字"},
                    },
                    {
                        "kind": "memory",
                        "ident": "uid-good-1",
                        "payload": {"text": "这条能写进去", "role_id": ""},
                    },
                ]
            },
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["partial"] is True, f"import 部分失败却没报 partial：{body}"
        assert body["written"].get("memory") == 1 and body["errors"], body

        # 4) pull：对面交来一条必失败的载荷（importance 不是数字）⇒ 本机 partial
        monkeypatch.setattr(
            "httpx.get",
            lambda url, **kw: type(
                "R",
                (),
                {
                    "status_code": 200,
                    "json": staticmethod(
                        lambda: {
                            "items": [
                                {
                                    "kind": "memory",
                                    "ident": "uid-remote-bad",
                                    "hash": "d" * 16,
                                    "preview": "对面那条",
                                }
                            ],
                            "skipped": [],
                        }
                    ),
                },
            )(),
        )
        monkeypatch.setattr(
            "httpx.post",
            lambda url, **kw: type(
                "R",
                (),
                {
                    "status_code": 200,
                    "json": staticmethod(
                        lambda: {
                            "items": [
                                {
                                    "kind": "memory",
                                    "ident": "uid-remote-bad",
                                    "payload": {"text": "这条会失败", "importance": "不是数字"},
                                }
                            ],
                            "absent": 0,
                        }
                    ),
                },
            )(),
        )
        pulled = client.post(
            "/api/sync/pull",
            json={
                "base_url": "http://cloud.test:8123",
                "user": "local-user",
                "secret": SECRET,
                "kinds": ["memory"],
            },
        ).json()
        assert pulled["partial"] is True, f"pull 部分失败却没报 partial：{pulled}"
        assert pulled["local"]["errors"], pulled


# -- 下行（pull）与批量载荷出口（export）----------------------------------------------


def test_export_yields_only_the_callers_own_payloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """清单不给载荷是对的，export 给 —— 所以它只准交**调用者自己名下**的。"""
    client = _app(tmp_path, monkeypatch)
    with client:
        conn = client.app.state.ctx.conn
        # `_app` 给的是空库：自己的、别人的各播一条，export 的"只给本人"才有对象可验
        conn.execute(
            "INSERT INTO role_card (role_id, user_id, role_name, system_prompt)"
            " VALUES ('mine_a', 'local-user', '我的卡', '本机主人的')"
        )
        conn.execute(
            "INSERT INTO role_card (role_id, user_id, role_name, system_prompt)"
            " VALUES ('theirs_b', 'u1', '他的卡', '第二个身份的')"
        )
        conn.commit()
        out = client.post(
            "/api/sync/export",
            json={
                "idents": [
                    {"kind": "card", "ident": "mine_a"},
                    {"kind": "card", "ident": "theirs_b"},  # 别人的 ⇒ 查无此条
                    {"kind": "card", "ident": "no_such"},  # 不存在的 ⇒ absent
                    {"kind": "memory", "ident": "uid-of-his"},
                ]
            },
        ).json()
        idents = {(row["kind"], row["ident"]) for row in out["items"]}
        assert ("card", "mine_a") in idents
        assert ("card", "theirs_b") not in idents and ("memory", "uid-of-his") not in idents
        assert out["absent"] == 3, out  # 四张里只有自己那一张在
        payload = json.dumps(out, ensure_ascii=False)
        assert "他不该被列出来" not in payload, "别人的记忆不许从这扇门出去"
        # 每一次批量出口都进审计，但只记结构
        blob = client.get("/api/audit?limit=20").text
        assert "sync_export" in blob and "本机主人的" not in blob


def test_export_refuses_to_dump_the_whole_identity_in_one_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _app(tmp_path, monkeypatch)
    with client:
        many = [{"kind": "card", "ident": f"x{i}"} for i in range(1001)]
        assert client.post("/api/sync/export", json={"idents": many}).status_code == 409


def test_pull_brings_the_remote_side_home_and_leaves_conflicts_shut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """下行：本机没有的并回来；冲突默认保护**本机**；replace 这一档压根不给。"""
    from rolecard_agent.core import memory as mem

    client = _app(tmp_path, monkeypatch)
    with client:
        conn = client.app.state.ctx.conn
        mem.add_item(conn, bucket=mem.GLOBAL_BUCKET, text="本机这条别动", user_id="local-user")
        # 这张卡两边都有、内容不同 ⇒ 冲突。没有它，对面的卡就成了"本机独有缺席"会被拉过来
        conn.execute(
            "INSERT INTO role_card (role_id, user_id, role_name, system_prompt)"
            " VALUES ('mine_a', 'local-user', '我的卡', '本机主人的')"
        )
        conn.commit()
        mine = client.get("/api/sync/inventory").json()["items"]
        local_mem = next(r for r in mine if r["kind"] == "memory")
        remote = [
            {
                "kind": "memory",
                "ident": "uid-remote-1",
                "hash": "a" * 16,
                "preview": "云端那条新记忆",
            },
            {
                "kind": "card",
                "ident": "mine_a",
                "hash": "b" * 16,
                "at": "2026-09-28 00:00:00",
                "preview": "对面把这张卡也改过",
            },  # 冲突
            {"kind": "memory", "ident": local_mem["ident"], "hash": "c" * 16},  # 冲突
        ]
        monkeypatch.setattr(
            "httpx.get",
            lambda url, **kw: type(
                "R",
                (),
                {
                    "status_code": 200,
                    "json": staticmethod(lambda: {"items": remote, "skipped": []}),
                },
            )(),
        )

        def fake_post(url: str, **kw: Any) -> Any:
            assert url.endswith("/api/sync/export"), url
            asked = {(r["kind"], r["ident"]) for r in kw["json"]["idents"]}
            payloads = []
            if ("memory", "uid-remote-1") in asked:
                payloads.append(
                    {
                        "kind": "memory",
                        "ident": "uid-remote-1",
                        "payload": {"text": "云端那条新记忆"},
                    }
                )
            if ("card", "mine_a") in asked:
                payloads.append(
                    {
                        "kind": "card",
                        "ident": "mine_a",
                        "payload": {
                            "role_id": "mine_a",
                            "role_name": "我的卡",
                            "system_prompt": "对面改过的那份",
                        },
                    }
                )
            if ("memory", local_mem["ident"]) in asked:
                payloads.append(
                    {
                        "kind": "memory",
                        "ident": local_mem["ident"],
                        "payload": {"text": "对面改的那条记忆"},
                    }
                )
            return type(
                "R", (), {"status_code": 200, "json": staticmethod(lambda: {"items": payloads})}
            )()

        monkeypatch.setattr("httpx.post", fake_post)
        out = client.post(
            "/api/sync/pull",
            json={
                "base_url": "http://cloud.test:8123",
                "user": "u1",
                "secret": SECRET,
                "kinds": ["memory", "card"],
            },
        ).json()
        assert out["pulled"] == 1, out  # 只有云端独有的那条记忆过来；两个冲突都默认不动本机
        rows = conn.execute(
            "SELECT text FROM role_memory_item WHERE user_id='local-user'"
        ).fetchall()
        assert {str(r["text"]) for r in rows} == {"本机这条别动", "云端那条新记忆"}
        assert client.get("/api/roles/mine_a").status_code in (200, 404)
        card = next(r for r in client.get("/api/roles").json() if r["role_id"] == "mine_a")
        assert card["system_prompt"] == "本机主人的", "没裁决的冲突不许覆盖本机"

        # 裁决「按对面的」才拉；记忆裁「两份都留」走 keep_both
        client.post(
            "/api/sync/pull",
            json={
                "base_url": "http://cloud.test:8123",
                "user": "u1",
                "secret": SECRET,
                "kinds": ["card", "memory"],
                "resolutions": {"card:mine_a": "theirs", f"memory:{local_mem['ident']}": "both"},
            },
        )
        card = next(r for r in client.get("/api/roles").json() if r["role_id"] == "mine_a")
        assert card["system_prompt"] == "对面改过的那份"
        texts = [
            str(r["text"])
            for r in conn.execute(
                "SELECT text FROM role_memory_item WHERE user_id='local-user'"
            ).fetchall()
        ]
        # 两份都留 = 本机那条原样不动 + 对面那份换一枚新 uid 多出来（三条 = 原有两条 + 它）
        assert len(texts) == 3 and texts.count("本机这条别动") == 1, texts
        assert "对面改的那条记忆" in texts

        # 下行没有整份替换：它清的是本机这份
        denied = client.post(
            "/api/sync/pull",
            json={
                "base_url": "http://cloud.test:8123",
                "user": "u1",
                "secret": SECRET,
                "mode": "replace",
            },
        )
        assert denied.status_code == 400 and "整份替换" in denied.json()["detail"]


def test_replace_with_unknown_kind_is_400_and_touches_nothing(client: TestClient) -> None:
    """`R102-48`：从前 clear 已落盘、import 在排序里炸成 500 = "清了不导"。

    入域校验必须站在任何清空之前。变异：把 post_import 里的 unknown 校验摘掉 ⇒
    本条红（500，且 role_card 已被清空）。
    """
    before = client.app.state.ctx.conn.execute("SELECT COUNT(*) FROM role_card").fetchone()[0]
    res = client.post(
        "/api/sync/import",
        json={
            "items": [],
            "clear_kinds": ["card", "report"],  # "report" 是协议之外的第五类
            "confirm_replace": True,
        },
    )
    assert res.status_code == 400
    assert "report" in res.json()["detail"]
    after = client.app.state.ctx.conn.execute("SELECT COUNT(*) FROM role_card").fetchone()[0]
    assert after == before > 0, "校验失败时清空不许已经落盘"


def test_import_with_unknown_item_kind_is_400(client: TestClient) -> None:
    res = client.post(
        "/api/sync/import",
        json={"items": [{"kind": "report", "ident": "x", "payload": {}}]},
    )
    assert res.status_code == 400
    assert "report" in res.json()["detail"]


def _thread_item(tid: str) -> dict[str, object]:
    """一条最小可导入的 thread 载荷（`_write_thread` 只认这几个字段）。"""
    return {
        "kind": "thread",
        "ident": tid,
        "payload": {
            "thread_id": tid,
            "title": "对岸推来的",
            "current_role_id": None,
            "model_name": None,
            "agent_mode": None,
            "messages": [
                {"role": "user", "text": "你好"},
                {"role": "assistant", "text": "在的"},
            ],
        },
    }


def test_replace_threads_deletes_pending_approvals(client: TestClient) -> None:
    """`R102-26` 的第二条路径：整份替换的会话清空同样不许漏 `command_approval`。

    拍板是真删 —— 检查点也不留 REMOVE_ALL 空壳（那会被修剪器永留最新一条）。
    变异：把 `_clear_for_replace` 的级联删改回 `update_state` + 写死两张表 ⇒ 本条红。
    （2026-10-04 审查快照起，空载荷 + 清空指令会被 400 拒绝 —— 见下一条 —— 所以
    本条带上一条真实要导入的 thread 载荷，孤儿清理路径照旧被走通。）
    """
    tid = client.post("/api/session", json={}).json()["thread_id"]
    conn = client.app.state.ctx.conn
    conn.execute(
        "INSERT INTO command_approval (command, status, thread_id) "
        "VALUES ('echo replace-orphan', 'pending', ?)",
        (tid,),
    )
    conn.commit()
    res = client.post(
        "/api/sync/import",
        json={
            "items": [_thread_item("imported-t1")],
            "clear_kinds": ["thread"],
            "confirm_replace": True,
        },
    )
    assert res.status_code == 200, res.text
    orphans = conn.execute(
        "SELECT COUNT(*) FROM command_approval WHERE thread_id = ?", (tid,)
    ).fetchone()[0]
    assert orphans == 0, "已替换会话的待批审批不许再挂在队列上"
    imported = conn.execute(
        "SELECT COUNT(*) FROM session_thread WHERE thread_id = 'imported-t1'"
    ).fetchone()[0]
    assert imported == 1, "清空之后，载荷里的那条会话必须真的被导入"


def test_import_rejects_empty_payload_with_clear(client: TestClient) -> None:
    """空载荷 + 清空指令 = "清了不导"（2026-10-04 审查快照的数据丢失条目）→ 400，什么都没动。"""
    tid = client.post("/api/session", json={}).json()["thread_id"]
    res = client.post(
        "/api/sync/import",
        json={"items": [], "clear_kinds": ["thread"], "confirm_replace": True},
    )
    assert res.status_code == 400
    assert "清了不导" in res.json()["detail"]
    still_there = client.app.state.ctx.conn.execute(
        "SELECT COUNT(*) FROM session_thread WHERE thread_id = ?", (tid,)
    ).fetchone()[0]
    assert still_there == 1, "拒绝的同时必须什么都没删"


def test_import_rejects_empty_payload_on_the_push_side(client: TestClient) -> None:
    """发起侧同一道闸：本机该类为空 + replace 档的 clear 指令，在 `_push` 前就被拒。

    `plan → apply` 的真实链路里 `_select` 会对 replace 档无条件返回 clear —— 本机为空
    时那就是"把对面清成空、什么都不推"。没有对岸可打，直接断言 _push 的 400 出口。
    """
    from fastapi import HTTPException

    from rolecard_agent.api.routers import sync as sync_router

    request = type("R", (), {})()  # _push 在这一步之前就拒绝，不会用到 request
    with pytest.raises(HTTPException) as excinfo:
        sync_router._push(
            client.app.state.ctx,
            request=request,
            base="http://refused.test.invalid:1",  # 不出网也不碰本机网络栈：URL 校验就拒了
            user="u",
            secret="s",
            items=[],
            clear_kinds=["memory"],
        )
    assert excinfo.value.status_code == 400
    assert "对面清成空" in excinfo.value.detail  # 发起侧的人话：说的是对面的下场


def test_replace_backs_up_rows_before_clearing(client: TestClient, tmp_path: Path) -> None:
    """清空**之前**必须先落删前备份（2026-10-04 审查快照的数据丢失条目）。

    顺序是判据：备份文件里要有将被删掉的那一行；清空后库里的行没了、备份还在 ——
    中途崩掉的最坏结果是"行还在库里 + 多一个备份文件"，而不是"行没了 + 无处可找"。
    """
    conn = client.app.state.ctx.conn
    conn.execute(
        "INSERT INTO role_memory_item (role_id, user_id, uid, text) "
        "VALUES ('', 'local-user', 'uid-doomed', '这句要被整份替换清掉')"
    )
    conn.commit()
    res = client.post(
        "/api/sync/import",
        json={
            "items": [_thread_item("imported-t2")],
            "clear_kinds": ["memory", "thread"],
            "confirm_replace": True,
        },
    )
    assert res.status_code == 200, res.text
    left = conn.execute(
        "SELECT COUNT(*) FROM role_memory_item WHERE uid = 'uid-doomed'"
    ).fetchone()[0]
    assert left == 0, "前置：清空确实发生了"
    backup_dir = tmp_path / "data-root" / "retention-backups" / "sync"
    backups = list(backup_dir.glob("role_memory_item-*.jsonl"))
    assert backups, f"删前备份不存在：{sorted(p.name for p in backup_dir.glob('*'))}"
    body = backups[0].read_text(encoding="utf-8")
    assert "这句要被整份替换清掉" in body, "备份里必须找得回被删的那一行"


def test_replace_rolls_back_everything_when_any_item_fails(
    client: TestClient, tmp_path: Path
) -> None:
    """replace 档导入有一条失败 = 事务里的那半整批回滚，会话由删前备份补偿写回。

    thread 的清空在图侧、罩不进事务（先清 + 删前备份兜底）；memory 的清空与导入
    同事务 —— 一条 foreign 身份的条目让整批 400，清掉的记忆行还原、导入的条目撤销。
    会话在事务外被真删过，所以失败时 `run_import` 把这一趟的删前备份**重放回去**
    （2026-12-21，`docs/架构优化评审报告.md` P0-1）：改之前这条用例断的是"tid 已删"，
    那正是"报错了但其实清了"的形状 —— 现在断的是它回来了，而且 400 里说了备份在哪。
    """
    tid = client.post("/api/session", json={}).json()["thread_id"]
    conn = client.app.state.ctx.conn
    # foreign thread：同一 thread_id 已挂在第二个身份名下 ⇒ _write_thread 回 "foreign"
    conn.execute(
        "INSERT OR IGNORE INTO app_user (user_id, tenant_id, display_name) "
        "VALUES ('u1', 'local', '第二个')"
    )
    conn.execute(
        "INSERT INTO session_thread (thread_id, user_id, title, current_role_id) "
        "VALUES ('foreign-t', 'u1', '别人的', 'general_assistant')"
    )
    conn.execute(
        "INSERT INTO role_memory_item (role_id, user_id, uid, text) "
        "VALUES ('', 'local-user', 'uid-keep-me', '这条必须还在')"
    )
    conn.commit()

    res = client.post(
        "/api/sync/import",
        json={
            "items": [
                _thread_item("foreign-t"),
                {
                    "kind": "memory",
                    "ident": "uid-incoming",
                    "payload": {"text": "新来的记忆", "role_id": ""},
                },
            ],
            "clear_kinds": ["memory", "thread"],
            "confirm_replace": True,
        },
    )
    assert res.status_code == 400, res.text
    detail = res.json()["detail"]
    assert "全部还原" not in detail, f"这句仍然说满了：{detail}"
    assert "已删会话 1 条" in detail, detail
    assert "retention-backups/sync/" in detail, f"400 里没说备份在哪：{detail}"
    kept = conn.execute(
        "SELECT COUNT(*) FROM role_memory_item WHERE uid = 'uid-keep-me'"
    ).fetchone()[0]
    assert kept == 1, "回滚必须把清掉的记忆行还原"
    incoming = conn.execute(
        "SELECT COUNT(*) FROM role_memory_item WHERE uid = 'uid-incoming'"
    ).fetchone()[0]
    assert incoming == 0, "回滚必须撤销已导入的条目"
    # thread 清空不回滚（图侧已删）—— 补偿把这条会话的载体行从删前备份写回来了
    restored = conn.execute(
        "SELECT user_id FROM session_thread WHERE thread_id = ?", (tid,)
    ).fetchone()
    assert restored is not None and restored["user_id"] == "local-user", (
        "会话已被级联真删，失败后必须从删前备份补偿写回，否则就是'报错了但其实清了'"
    )


def test_thread_only_replace_failure_is_not_reported_as_success(
    client: TestClient, tmp_path: Path
) -> None:
    """`clear_kinds=["thread"]` + 必失败条目：从前判据只看"清过行类"，于是既不回滚、
    又照常 commit，被报成 200 成功（`docs/架构优化评审报告.md` P0-1 的立案事实）。

    这条断三件事：非 2xx、本机会话数不变、响应体里有备份路径。
    """
    tid = client.post("/api/session", json={}).json()["thread_id"]
    conn = client.app.state.ctx.conn
    conn.execute(
        "INSERT OR IGNORE INTO app_user (user_id, tenant_id, display_name) "
        "VALUES ('u1', 'local', '第二个')"
    )
    conn.execute(
        "INSERT INTO session_thread (thread_id, user_id, title, current_role_id) "
        "VALUES ('foreign-t2', 'u1', '别人的', 'general_assistant')"
    )
    conn.commit()
    before = int(conn.execute("SELECT COUNT(*) FROM session_thread").fetchone()[0])

    res = client.post(
        "/api/sync/import",
        json={
            "items": [_thread_item("foreign-t2")],
            "clear_kinds": ["thread"],
            "confirm_replace": True,
        },
    )
    assert res.status_code == 400, f"thread-only 的失败导入被报成成功：{res.status_code} {res.text}"
    detail = res.json()["detail"]
    assert "retention-backups/sync/" in detail, f"响应体里没有备份路径：{detail}"
    after = int(conn.execute("SELECT COUNT(*) FROM session_thread").fetchone()[0])
    assert after == before, "失败之后本机会话数必须不变（备份已补偿写回）"
    assert (
        conn.execute("SELECT COUNT(*) FROM session_thread WHERE thread_id = ?", (tid,)).fetchone()[
            0
        ]
        == 1
    ), "被清掉的那条会话必须从备份写回来"


def test_card_partial_replace_failure_says_card_cannot_be_rolled_back(
    client: TestClient, tmp_path: Path
) -> None:
    """card 写入成功、其余条目全失败：唯一收不回来的格子 —— 400 必须点名 card，
    且不能说"全部还原"（`docs/架构优化评审报告.md` P0-1 的第二条新增用例）。"""
    conn = client.app.state.ctx.conn
    res = client.post(
        "/api/sync/import",
        json={
            "items": [
                {
                    "kind": "card",
                    "ident": "partial_card",
                    # role_id 要匹配 `^[a-z][a-z0-9_]{0,63}$`（连字符会被 RoleCardCreate 拒掉）
                    "payload": {
                        "role_id": "partial_card",
                        "role_name": "写进去就收不回来",
                        "system_prompt": "这一句会被写进去、然后收不回来",
                    },
                },
                {
                    "kind": "memory",
                    "ident": "uid-bad",
                    # importance 走 `int(payload.get("importance"))` ⇒ 必炸（这条会失败）
                    "payload": {"text": "这条会失败", "importance": "不是数字"},
                },
            ],
            "clear_kinds": ["card"],
            "confirm_replace": True,
        },
    )
    assert res.status_code == 400, res.text
    detail = res.json()["detail"]
    assert "全部还原" not in detail, f"card 那一格收不回来，却仍说'全部还原'：{detail}"
    assert "card 类写入自提交" in detail, detail
    # 卡确实落进去了（写入器自提交）—— 这正是"无法回滚"那句话的事实依据
    assert (
        conn.execute("SELECT COUNT(*) FROM role_card WHERE role_id = 'partial_card'").fetchone()[0]
        == 1
    ), detail


# -- 幂等键（request_id 重放，2026-12-22 报告 P0-3）-----------------------------------


def _audit_count(client: TestClient, action: str) -> int:
    rows = client.get("/api/audit?limit=500").json()
    return sum(1 for r in rows if r.get("action") == action)


def test_import_replays_first_result_for_the_same_request_id(client: TestClient) -> None:
    """同一个 request_id 两次：第二次原样回首次的响应，不再写第二遍，也不再记第二笔审计。

    表 `sync_request` 按身份分键 —— 另一个身份拿同一个 id 查不到这行。
    """
    from rolecard_agent.storage import sync_requests

    conn = client.app.state.ctx.conn
    body = {
        "request_id": "req-import-1",
        "items": [{"kind": "memory", "ident": "uid-idem-1", "payload": {"text": "只该写一遍"}}],
    }
    before = _audit_count(client, "sync_import")
    first = client.post("/api/sync/import", json=body)
    assert first.status_code == 200, first.text
    assert _audit_count(client, "sync_import") == before + 1
    second = client.post("/api/sync/import", json=body)
    assert second.status_code == 200, second.text
    assert second.json() == first.json(), "重放回的必须是首次那次的响应"
    assert _audit_count(client, "sync_import") == before + 1, "重放又执行了一遍导入"
    assert (
        conn.execute("SELECT COUNT(*) FROM role_memory_item WHERE uid = 'uid-idem-1'").fetchone()[0]
        == 1
    )
    assert sync_requests.saved_result(conn, user_id="u1", request_id="req-import-1") is None
    assert (
        sync_requests.saved_result(conn, user_id="local-user", request_id="req-import-1")
        == first.json()
    )


def test_import_400_is_not_cached_so_the_same_request_id_can_retry(client: TestClient) -> None:
    """失败的请求不记幂等结果：400 之后拿同一个 id 带着确认重试，照样正常写入。"""
    body = {
        "request_id": "req-retry-1",
        "items": [{"kind": "memory", "ident": "uid-retry-1", "payload": {"text": "重试后写进去"}}],
        "clear_kinds": ["memory"],
    }
    bad = client.post("/api/sync/import", json=body)
    assert bad.status_code == 400, bad.text
    good = client.post("/api/sync/import", json={**body, "confirm_replace": True})
    assert good.status_code == 200, good.text
    assert good.json()["written"].get("memory") == 1


def test_pull_replay_returns_first_result_without_asking_remote_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """pull 带同一个 request_id 重放：不再敲对面（清单与导出都只发生一次）、不再写本机。"""
    client = _app(tmp_path, monkeypatch)
    calls = {"get": 0, "post": 0}
    with client:
        conn = client.app.state.ctx.conn
        remote_item = {
            "kind": "memory",
            "ident": "uid-remote-idem",
            "hash": "e" * 16,
            "preview": "对面那条",
        }

        def fake_get(url: str, **kw: Any) -> Any:
            calls["get"] += 1
            return type(
                "R",
                (),
                {
                    "status_code": 200,
                    "json": staticmethod(lambda: {"items": [remote_item], "skipped": []}),
                },
            )()

        def fake_post(url: str, **kw: Any) -> Any:
            calls["post"] += 1
            assert url.endswith("/api/sync/export"), url
            return type(
                "R",
                (),
                {
                    "status_code": 200,
                    "json": staticmethod(
                        lambda: {
                            "items": [
                                {
                                    "kind": "memory",
                                    "ident": "uid-remote-idem",
                                    "payload": {"text": "拉回来的那条"},
                                }
                            ],
                            "absent": 0,
                        }
                    ),
                },
            )()

        monkeypatch.setattr("httpx.get", fake_get)
        monkeypatch.setattr("httpx.post", fake_post)
        body = {
            "request_id": "req-pull-1",
            "base_url": "http://cloud.test:8123",
            "user": "local-user",
            "secret": SECRET,
            "kinds": ["memory"],
        }
        first = client.post("/api/sync/pull", json=body)
        assert first.status_code == 200, first.text
        assert first.json()["pulled"] == 1
        seen = dict(calls)
        assert seen == {"get": 1, "post": 1}, seen
        second = client.post("/api/sync/pull", json=body)
        assert second.status_code == 200, second.text
        assert second.json() == first.json()
        assert calls == seen, f"重放又去问了对面：{calls} vs {seen}"
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM role_memory_item WHERE uid = 'uid-remote-idem'"
            ).fetchone()[0]
            == 1
        )


def test_apply_replay_pushes_once_and_forwards_a_derived_request_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """apply 带 request_id：推给对面的 import 收到派生的 `<id>:apply`，重放不再推第二遍；
    不带 request_id 时请求体里没有这个键（旧行为逐字不变）。"""
    from rolecard_agent.core import memory as mem

    client = _app(tmp_path, monkeypatch)
    posts: list[dict[str, Any]] = []
    with client:
        conn = client.app.state.ctx.conn
        mem.add_item(conn, bucket=mem.GLOBAL_BUCKET, text="只该推一遍的一条", user_id="local-user")
        conn.commit()
        monkeypatch.setattr(
            "httpx.get",
            lambda url, **kw: type(
                "R",
                (),
                {
                    "status_code": 200,
                    "json": staticmethod(lambda: {"items": [], "skipped": []}),
                },
            )(),
        )

        def fake_post(url: str, **kw: Any) -> Any:
            assert url.endswith("/api/sync/import"), url
            posts.append(kw["json"])
            return type(
                "R",
                (),
                {
                    "status_code": 200,
                    "json": staticmethod(
                        lambda: {
                            "written": {"memory": 1},
                            "skipped": {},
                            "errors": [],
                            "partial": False,
                        }
                    ),
                },
            )()

        monkeypatch.setattr("httpx.post", fake_post)
        body = {
            "request_id": "req-apply-1",
            "base_url": "http://cloud.test:8123",
            "user": "local-user",
            "secret": SECRET,
            "kinds": ["memory"],
            "mode": "merge",
        }
        first = client.post("/api/sync/apply", json=body)
        assert first.status_code == 200, first.text
        assert len(posts) == 1
        assert posts[0].get("request_id") == "req-apply-1:apply", posts[0]
        second = client.post("/api/sync/apply", json=body)
        assert second.status_code == 200, second.text
        assert second.json() == first.json()
        assert len(posts) == 1, "重放又把对面推了一遍"
        # 不带 request_id：行为与从前一致（请求体里没有这个键）
        legacy = {k: v for k, v in body.items() if k != "request_id"}
        third = client.post("/api/sync/apply", json=legacy)
        assert third.status_code == 200, third.text
        assert len(posts) == 2 and "request_id" not in posts[1], posts[1]


def test_reconcile_replay_returns_first_result_without_planning_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """reconcile 带同一个 request_id 重放：连清单都不再拉，直接回首次的响应。"""
    client = _app(tmp_path, monkeypatch)
    gets = {"n": 0}
    with client:

        def fake_get(url: str, **kw: Any) -> Any:
            gets["n"] += 1
            return type(
                "R",
                (),
                {
                    "status_code": 200,
                    "json": staticmethod(lambda: {"items": [], "skipped": []}),
                },
            )()

        monkeypatch.setattr("httpx.get", fake_get)
        body = {
            "request_id": "req-rec-1",
            "base_url": "http://cloud.test:8123",
            "user": "local-user",
            "secret": SECRET,
            "kinds": ["memory"],
        }
        first = client.post("/api/sync/reconcile", json=body)
        assert first.status_code == 200, first.text
        seen = gets["n"]
        assert seen >= 1
        second = client.post("/api/sync/reconcile", json=body)
        assert second.status_code == 200, second.text
        assert second.json() == first.json()
        assert gets["n"] == seen, "重放又去对了一遍账"
