"""`session_thread` 写链收进 repository 之后要咬住的东西（`R102-05` 第二步）。

五条判据：

  1. **越层写这张表 = 红**，而且 `pytest` 这一条命令就能否证（门禁的
     `session_thread write seam` 同一条规则，判据不能只住在一个地方）；
  2. **`title` 的两种语义不许被归一**：`set_title` 是"用户显式改名"，`seed_title` 是
     "第一条消息到达时兜一个，已有标题的不覆盖"（`COALESCE`）—— 这是从前散在路由层里的
     两条不同 SQL，搬层时最容易被"顺手合并"的那一对；
  3. **`set_current_role` 改到 0 行时调用方必须能结束事务**（`R102-42` 的那一族：
     0 行的 UPDATE 也开了写锁），而且归属不匹配就是不动别人的会话；
  4. **整份替换报的"清了几条会话"是真的条数**：逐条级联删跑过之后，收尾那句
     `DELETE ... WHERE user_id` 恒为 0 行，从前 `cleared["thread"]` 直接取那一个数，
     于是清了 12 条也报 0 条。
  5. **导入的两条路都逐列列全 `_IMPORTED_COLUMNS`**：`update_imported_thread` 的
     UPDATE 是手写列名的，`model_name` / `agent_mode` 从前就漏在那里 —— 对面换了模型、
     改了模式，本机这条会话的设置仍停在旧值，而消息已经被对面历史整段替换
     （"历史是新的、设置是旧的"，2026-12-21 审查）。
"""

from __future__ import annotations

import ast
import sqlite3
from pathlib import Path

import pytest

from rolecard_agent.base.identity import DEFAULT_TENANT_ID, DEFAULT_USER_ID
from rolecard_agent.storage.db import bootstrap, connect
from rolecard_agent.storage.threads import (
    _IMPORTED_COLUMNS,
    create_thread,
    delete_thread_everywhere,
    delete_threads_for_user,
    insert_imported_thread,
    seed_title,
    set_current_role,
    set_distilled_seq,
    set_model,
    set_title,
    thread_id_carriers,
    touch_thread,
    update_imported_thread,
)

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src" / "rolecard_agent"
SEAM = {"src/rolecard_agent/storage/threads.py", "src/rolecard_agent/storage/db.py"}
MARKERS = (
    "INSERT INTO session_thread",
    "UPDATE session_thread",
    "DELETE FROM session_thread",
)


def _write_sites() -> list[str]:
    """代码里（不含注释/散文）写 `session_thread` 的语句位置。"""
    sites: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(REPO).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and any(marker in node.value for marker in MARKERS)
            ):
                sites.append(f"{rel}:{node.lineno}")
    return sites


@pytest.fixture
def conn(tmp_path: Path):
    c = connect(tmp_path / "app.db")
    bootstrap(c, enabled_domains=())
    c.execute(
        "INSERT OR IGNORE INTO tenant (tenant_id, display_name) VALUES (?, '本地演示')",
        (DEFAULT_TENANT_ID,),
    )
    c.execute(
        "INSERT OR IGNORE INTO app_user (user_id, tenant_id, display_name) VALUES (?, ?, ?)",
        (DEFAULT_USER_ID, DEFAULT_TENANT_ID, "本地用户"),
    )
    c.commit()
    try:
        yield c
    finally:
        c.close()


def test_no_layer_above_storage_writes_this_table() -> None:
    outside = [s for s in _write_sites() if s.split(":")[0] not in SEAM]
    assert outside == []
    # 反向一臂：repository 里必须真的躺着这些写点，否则上面那条永远在空转。
    assert len(_write_sites()) >= 5


def test_seed_title_does_not_overwrite_an_existing_one(conn) -> None:
    create_thread(conn, thread_id="s_1", user_id=DEFAULT_USER_ID, role_id="girl", tool_epoch=1)
    seed_title(conn, "s_1", "第一句的前二十四字")
    assert conn.execute("SELECT title FROM session_thread WHERE thread_id='s_1'").fetchone()[0] == (
        "第一句的前二十四字"
    )
    seed_title(conn, "s_1", "第二句也不该顶掉它")
    assert conn.execute("SELECT title FROM session_thread WHERE thread_id='s_1'").fetchone()[0] == (
        "第一句的前二十四字"
    )
    set_title(conn, "s_1", "用户自己改的名")
    assert conn.execute("SELECT title FROM session_thread WHERE thread_id='s_1'").fetchone()[0] == (
        "用户自己改的名"
    )


def test_millisecond_touch_survives_the_move(conn) -> None:
    """侧栏同秒分先后靠的是 `%f`：改回秒级这一条必须红（变异点）。"""
    create_thread(conn, thread_id="s_2", user_id=DEFAULT_USER_ID, role_id="girl", tool_epoch=1)
    set_model(conn, "s_2", "some-model")
    stamp = str(
        conn.execute("SELECT updated_at FROM session_thread WHERE thread_id='s_2'").fetchone()[0]
    )
    assert "." in stamp, f"updated_at 丢了毫秒：{stamp!r}"
    touch_thread(conn, "s_2")
    conn.commit()
    again = str(
        conn.execute("SELECT updated_at FROM session_thread WHERE thread_id='s_2'").fetchone()[0]
    )
    assert again >= stamp and "." in again
    set_distilled_seq(conn, thread_id="s_2", message_count=7)
    assert (
        conn.execute(
            "SELECT distilled_at_seq FROM session_thread WHERE thread_id='s_2'"
        ).fetchone()[0]
        == 7
    )


def test_foreign_owner_returns_zero_without_hanging_a_write_txn(conn) -> None:
    """0 行的 UPDATE 也开了写事务：repository 交回 rowcount，调用方 rollback 才能放行别人。"""
    create_thread(conn, thread_id="s_3", user_id=DEFAULT_USER_ID, role_id="girl", tool_epoch=1)
    changed = set_current_role(conn, thread_id="s_3", user_id="someone-else", role_id="girl")
    assert changed == 0
    assert conn.in_transaction  # 事务确实开着 —— 这条正是 R102-42 那一族的形状
    conn.rollback()
    assert not conn.in_transaction
    second = sqlite3.connect(conn.execute("PRAGMA database_list").fetchone()[2])
    second.row_factory = sqlite3.Row
    # 归属不匹配就没动过任何一行
    assert (
        second.execute(
            "SELECT current_role_id FROM session_thread WHERE thread_id='s_3'"
        ).fetchone()[0]
        == "girl"
    )
    second.close()


def test_replace_path_reports_the_true_thread_count(conn) -> None:
    """走 `features/sync_service.py::clear_threads_for_replace` 那条真路径：报的必须是真条数。

    `graph` 给了非 None 就会逐条级联删（那正是生产形状），于是收尾那句
    `DELETE ... WHERE user_id` 恒为 0 行 —— 从前 `cleared["thread"]` 只取那一个数，
    清了 3 条也报 0 条。变异：把相加那句改回只取 rowcount ⇒ 这条红。
    （清空拆成行类（与导入共事务）与 thread 类（本函数）两半，thread 的真删与提交住在
    这一个函数里。2026-10-04 service 收口把它从路由搬进 service —— 从前这条用例得
    `from api.routers.sync import _clear_threads_for_replace`，即测试伸手进路由的私有函数，
    那本身就是"业务逻辑住在 HTTP 层"的症状。）
    """
    from rolecard_agent.features.sync_service import clear_threads_for_replace

    for tid in ("s_x", "s_y", "s_z"):
        create_thread(conn, thread_id=tid, user_id=DEFAULT_USER_ID, role_id="girl", tool_epoch=1)

    cleared = clear_threads_for_replace(conn, user_id=DEFAULT_USER_ID, graph=object())
    assert cleared["thread"] == 3, cleared
    assert conn.execute("SELECT COUNT(*) FROM session_thread").fetchone()[0] == 0


def test_replace_reports_the_threads_it_actually_cleared(conn) -> None:
    for tid in ("s_a", "s_b", "s_c"):
        create_thread(conn, thread_id=tid, user_id=DEFAULT_USER_ID, role_id="girl", tool_epoch=1)
    cleared = 0
    for row in conn.execute(
        "SELECT thread_id FROM session_thread WHERE user_id = ?", (DEFAULT_USER_ID,)
    ).fetchall():
        cleared += delete_thread_everywhere(conn, str(row["thread_id"]))["session_thread"]
    cleared += delete_threads_for_user(conn, DEFAULT_USER_ID)
    assert cleared == 3, "逐条级联删之后收尾那句恒为 0，两个数相加才是真条数"
    assert conn.execute("SELECT COUNT(*) FROM session_thread").fetchone()[0] == 0
    # 级联删用的是权威名单，且那张名单里不含 session_thread 自己（它由本模块单独删）
    assert "session_thread" not in thread_id_carriers(conn)


def _row(conn, thread_id: str) -> dict[str, object]:
    cur = conn.execute(
        "SELECT current_role_id, model_name, agent_mode, title FROM session_thread"
        " WHERE thread_id = ?",
        (thread_id,),
    )
    got = cur.fetchone()
    assert got is not None, thread_id
    return dict(zip(("current_role_id", "model_name", "agent_mode", "title"), got, strict=True))


def test_insert_imported_thread_writes_every_imported_column(conn) -> None:
    """新线程那条路（INSERT）必须把 `_IMPORTED_COLUMNS` 四列全落下去。"""
    insert_imported_thread(
        conn,
        thread_id="s_ins",
        user_id=DEFAULT_USER_ID,
        payload={
            "current_role_id": "girl",
            "model_name": "peer-model",
            "agent_mode": "agent",
            "title": "对面的标题",
        },
    )
    assert _row(conn, "s_ins") == {
        "current_role_id": "girl",
        "model_name": "peer-model",
        "agent_mode": "agent",
        "title": "对面的标题",
    }


def test_update_imported_thread_aligns_every_imported_column(conn) -> None:
    """同名会话已在本机：设置必须**全部**对上对面的那份，不能只对齐标题与角色。

    变异：把 UPDATE 的列名改回只写 `title, current_role_id`（修之前的样子）⇒ 这条红，
    报 `model_name` / `agent_mode` 仍是本机的旧值。
    """
    create_thread(conn, thread_id="s_upd", user_id=DEFAULT_USER_ID, role_id="girl", tool_epoch=1)
    set_model(conn, "s_upd", "mine-model")
    set_title(conn, "s_upd", "我这边的标题")
    update_imported_thread(
        conn,
        thread_id="s_upd",
        user_id=DEFAULT_USER_ID,
        payload={
            "current_role_id": "boy",
            "model_name": "peer-model",
            "agent_mode": "agent",
            "title": "对面的标题",
        },
    )
    assert _row(conn, "s_upd") == {
        "current_role_id": "boy",
        "model_name": "peer-model",
        "agent_mode": "agent",
        "title": "对面的标题",
    }, "历史已被对面整段替换，设置却还停在本机 —— 同步静默丢了 model_name / agent_mode"


def test_imported_columns_tuple_is_what_the_update_writes(conn) -> None:
    """`_IMPORTED_COLUMNS` 是这两条路的契约；UPDATE 手写列名，漏列不会报错，只会静默。

    这条把契约钉在**数据**上：载荷里每一列给一个可辨认的值，导入后逐列比对。
    """
    create_thread(conn, thread_id="s_all", user_id=DEFAULT_USER_ID, role_id="girl", tool_epoch=1)
    payload = {col: f"v-{col}" for col in _IMPORTED_COLUMNS}
    update_imported_thread(conn, thread_id="s_all", user_id=DEFAULT_USER_ID, payload=payload)
    got = _row(conn, "s_all")
    for col in _IMPORTED_COLUMNS:
        assert got[col] == payload[col], f"`{col}` 没被 UPDATE 写进去：{got}"


def test_restore_thread_backup_replays_rows_and_blobs(tmp_path: Path) -> None:
    """删前备份的**重放**入口（`docs/架构优化评审报告.md` P0-1 的失败补偿）。

    走真机械：删前备份 → 级联真删 → 重放。断的是三件事：
      1. 载体行逐列回来（含毫秒时刻这类 TEXT 列，靠 SQLite 列亲和性还原）；
      2. 检查点 blob 逐字回来（base64 解码那半）；
      3. 已经在了的行不重写（`INSERT OR IGNORE`，重放两遍不报错、不多行）。
    """
    from rolecard_agent.storage.threads import restore_thread_backup

    c = connect(tmp_path / "replay.db")
    bootstrap(c, enabled_domains=())
    try:
        from rolecard_agent.core.storage.checkpointer import make_checkpointer

        make_checkpointer(c)
        c.execute(
            "INSERT OR IGNORE INTO tenant (tenant_id, display_name) VALUES (?, '本地演示')",
            (DEFAULT_TENANT_ID,),
        )
        c.execute(
            "INSERT OR IGNORE INTO app_user (user_id, tenant_id, display_name) VALUES (?, ?, ?)",
            (DEFAULT_USER_ID, DEFAULT_TENANT_ID, "本地用户"),
        )
        create_thread(
            c,
            thread_id="s_rep",
            user_id=DEFAULT_USER_ID,
            role_id="girl",
            tool_epoch=1,
            title="要被删的那条",
        )
        payload = bytes(range(64))
        c.execute(
            "INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id, type,"
            " checkpoint, metadata) VALUES ('s_rep', '', 'ck1', 'msgpack', ?, x'00')",
            (payload,),
        )
        c.commit()
        from rolecard_agent.storage.db import dump_before_delete

        backup_dir = tmp_path / "backups"
        for table in ("session_thread", "checkpoints"):
            dump_before_delete(
                c,
                table=table,
                where="WHERE thread_id = ?",
                params=("s_rep",),
                backup_dir=backup_dir,
                stamp="20260101-000000",
            )
        delete_thread_everywhere(c, "s_rep")
        assert c.execute("SELECT COUNT(*) FROM session_thread").fetchone()[0] == 0

        paths = sorted(backup_dir.glob("*.jsonl"))
        restored = restore_thread_backup(c, paths=paths, user_id=DEFAULT_USER_ID)
        c.commit()
        assert restored == 1, "载体行没有写回"
        row = c.execute(
            "SELECT user_id, title FROM session_thread WHERE thread_id = 's_rep'"
        ).fetchone()
        assert (
            row is not None
            and row["user_id"] == DEFAULT_USER_ID
            and row["title"] == ("要被删的那条")
        )
        blob = c.execute("SELECT checkpoint FROM checkpoints WHERE thread_id = 's_rep'").fetchone()
        assert blob is not None and bytes(blob[0]) == payload, "检查点 blob 没有逐字写回"
        # 重放两遍：已经在的那一行不重写、不报错
        assert restore_thread_backup(c, paths=paths, user_id=DEFAULT_USER_ID) == 0
        c.commit()
        assert (
            c.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id = 's_rep'").fetchone()[0]
            == 1
        )
    finally:
        c.close()
