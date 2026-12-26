"""`storage/threads.py` 五个**会话状态判据**的直接覆盖（2026-12-27 补测）。

补测前 `rg` 实测：`ensure_thread` / `set_mode` / `thread_row` / `thread_exists` /
`session_list_rows` 在 `tests/` 里**一次都没出现**（计数全 0），而它们各自都在会话
生命周期的关键路径上。每条判据的"理由"不在这里重讲一遍（正文在 `threads.py` 的
docstring 与调用点），这里只把**理由对应的那一臂**钉成可失败的断言：

  1. `ensure_thread`：幂等还是每次新建 —— 主动会话按 (主人, role_id) 推出确定性 id，
     重开一次不许把标题顶掉、不许把提取游标清零（写错 = 重复线程或"找不到那条线"）；
  2. `set_mode`：`None` 是"清除覆盖、回落全局默认"，不是"写个 NULL 文本"，而且必须
     把会话顶到"刚刚"（侧栏排序）；
  3. `thread_row`：存在性判定的唯一读法，返回**行对象**（可按列名取）且列集只此一份；
  4. `thread_exists`：只问存在、**不建行**（主动面板"有没有历史"那一句）；
  5. `session_list_rows`：列表展示的判据 —— 顺序（`updated_at` 倒序 + id 兜底）、
     按主人过滤、已删角色会话**不许消失**（LEFT JOIN）、`role_gone` 与 chat 那条判定
     同口径（JOIN 必须带 `r.user_id = s.user_id`）。

夹具沿用 `tests/unit/test_thread_repository.py` 那套（`connect(tmp_path/app.db)` +
`bootstrap(enabled_domains=())` + 一个租户/用户），不另造第二套；只有需要
`checkpoints` 的用例多走一步生产装配里的 `make_checkpointer(conn).setup()`。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from rolecard_agent.base.identity import DEFAULT_TENANT_ID, DEFAULT_USER_ID
from rolecard_agent.core.storage.checkpointer import make_checkpointer
from rolecard_agent.storage.db import bootstrap, connect
from rolecard_agent.storage.threads import (
    create_thread,
    ensure_thread,
    session_list_rows,
    set_distilled_seq,
    set_mode,
    thread_exists,
    thread_row,
    touch_thread,
)

ME = DEFAULT_USER_ID
OTHER = "someone-else"


@pytest.fixture
def conn(tmp_path: Path):
    """与 `test_thread_repository.py` 同一套：临时库 + 一个租户/用户，不碰真实数据根。"""
    c = connect(tmp_path / "app.db")
    bootstrap(c, enabled_domains=())
    c.execute(
        "INSERT OR IGNORE INTO tenant (tenant_id, display_name) VALUES (?, '本地演示')",
        (DEFAULT_TENANT_ID,),
    )
    c.execute(
        "INSERT OR IGNORE INTO app_user (user_id, tenant_id, display_name) VALUES (?, ?, ?)",
        (ME, DEFAULT_TENANT_ID, "本地用户"),
    )
    c.execute("INSERT OR IGNORE INTO tenant (tenant_id, display_name) VALUES ('t2', '另一个主人')")
    c.execute(
        "INSERT OR IGNORE INTO app_user (user_id, tenant_id, display_name) VALUES (?, 't2', ?)",
        (OTHER, "别人"),
    )
    c.commit()
    try:
        yield c
    finally:
        c.close()


@pytest.fixture
def list_conn(conn):
    """`session_list_rows` 专用：`checkpoints` 由 langgraph 拥有，生产启动时才建。

    不走 `make_checkpointer` 的话这条查询直接 `no such table: checkpoints` —— 而侧栏
    列表在真机上从来不会撞见它（装配链 `core/bootstrap.py:536` 先建好了）。这里照
    同一条链建，判据才对着真实形状。
    """
    make_checkpointer(conn).setup()
    return conn


def _seed_role(conn, role_id: str, name: str, *, user_id: str = ME) -> None:
    conn.execute(
        "INSERT INTO role_card (role_id, user_id, role_name, system_prompt) VALUES (?, ?, ?, '')",
        (role_id, user_id, name),
    )
    conn.commit()


def _cols(row) -> set[str]:
    return set(row.keys())


# ---------------------------------------------------------------- ensure_thread


def test_ensure_thread_creates_the_fixed_topic_line_once(conn) -> None:
    """正常路径：空表上建一行，五个字段原样落库（title 不是可选的，主动会话靠它认人）。"""
    ensure_thread(
        conn,
        thread_id="s_proactive_x",
        user_id=ME,
        role_id="girl",
        tool_epoch=3,
        title="小满 · 主动找你",
    )
    row = conn.execute(
        "SELECT user_id, current_role_id, tool_epoch, title FROM session_thread "
        "WHERE thread_id = 's_proactive_x'"
    ).fetchone()
    assert row is not None
    assert (row["user_id"], row["current_role_id"], row["tool_epoch"], row["title"]) == (
        ME,
        "girl",
        3,
        "小满 · 主动找你",
    )


def test_ensure_thread_is_idempotent_and_never_rewrites_the_existing_line(conn) -> None:
    """**这条判据存在的理由**：主动会话 id 是 (主人, role_id) 推出来的确定性值，重开一次
    必须落回同一行。若退化成"每次新建"，第二臂先撞主键；退化成 `INSERT OR REPLACE`
    则标题被顶掉、`distilled_at_seq` 游标清零 —— 后者正是 docstring 点名的那两件事。
    """
    kwargs = {"thread_id": "s_proactive_y", "user_id": ME, "role_id": "girl", "tool_epoch": 1}
    ensure_thread(conn, **kwargs, title="第一版的标题")
    conn.execute("UPDATE session_thread SET title = '用户改过的名字'")
    set_distilled_seq(conn, thread_id="s_proactive_y", message_count=42)
    conn.commit()

    ensure_thread(conn, **{**kwargs, "tool_epoch": 9}, title="第二次开口又算出来的标题")

    rows = conn.execute(
        "SELECT title, tool_epoch, distilled_at_seq FROM session_thread "
        "WHERE thread_id = 's_proactive_y'"
    ).fetchall()
    assert len(rows) == 1, "重开一次不许长出第二条线"
    assert rows[0]["title"] == "用户改过的名字"
    assert rows[0]["tool_epoch"] == 1
    assert rows[0]["distilled_at_seq"] == 42, "提取游标不许被重开清零"


def test_ensure_thread_commits_so_a_second_connection_sees_the_line(conn) -> None:
    """「这条线建好了」不能只活在调用方连接里：收件箱跳转/桌宠面板是另一个连接来读的。"""
    import sqlite3

    ensure_thread(
        conn, thread_id="s_proactive_z", user_id=ME, role_id="girl", tool_epoch=1, title="t"
    )
    second = sqlite3.connect(conn.execute("PRAGMA database_list").fetchone()[2])
    try:
        seen = second.execute(
            "SELECT COUNT(*) FROM session_thread WHERE thread_id = 's_proactive_z'"
        ).fetchone()[0]
    finally:
        second.close()
    assert seen == 1


# ---------------------------------------------------------------- set_mode


@pytest.mark.parametrize("mode", ["chat", "agent", None])
def test_set_mode_writes_the_override_including_explicit_clear(conn, mode) -> None:
    """三个档都要原样落库；`None` 是"清除覆盖"（service 层再回落全局默认），
    所以这里断言的是**列真的变成 NULL**，而不是被写成空串或 'None' 文本。"""
    create_thread(conn, thread_id="s_m", user_id=ME, role_id="girl", tool_epoch=1)
    set_mode(conn, "s_m", "chat")
    set_mode(conn, "s_m", mode)
    got = conn.execute("SELECT agent_mode FROM session_thread WHERE thread_id='s_m'").fetchone()[0]
    assert got == mode


def test_set_mode_touches_updated_at_to_millisecond_precision(conn) -> None:
    """改模式也是"动过这条会话"：侧栏按 `updated_at` 倒序，不刷就等于白改。
    毫秒精度那一条已由 `test_thread_repository` 钉住，这里只钉"确实被推到了"。"""
    create_thread(conn, thread_id="s_m2", user_id=ME, role_id="girl", tool_epoch=1)
    conn.execute(
        "UPDATE session_thread SET updated_at = '2000-01-01 00:00:00.000' WHERE thread_id='s_m2'"
    )
    conn.commit()
    set_mode(conn, "s_m2", "agent")
    stamp = str(
        conn.execute("SELECT updated_at FROM session_thread WHERE thread_id='s_m2'").fetchone()[0]
    )
    assert stamp > "2000-01-01 00:00:00.000"


def test_set_mode_on_a_missing_line_is_a_no_op_not_a_new_row(conn) -> None:
    """改一条不存在的会话不许顺手建一行（那条 UPDATE 影响 0 行；404 由接入层判）。"""
    set_mode(conn, "s_ghost", "agent")
    assert conn.execute("SELECT COUNT(*) FROM session_thread").fetchone()[0] == 0


def test_set_mode_only_touches_the_named_line(conn) -> None:
    create_thread(conn, thread_id="s_a", user_id=ME, role_id="girl", tool_epoch=1)
    create_thread(conn, thread_id="s_b", user_id=ME, role_id="girl", tool_epoch=1)
    set_mode(conn, "s_a", "agent")
    rows = dict(
        conn.execute(
            "SELECT thread_id, agent_mode FROM session_thread ORDER BY thread_id"
        ).fetchall()
    )
    assert rows == {"s_a": "agent", "s_b": None}


# ---------------------------------------------------------------- thread_row


def test_thread_row_returns_the_ownership_and_choice_columns_by_name(conn) -> None:
    """归属比较在接入层做（`api/deps.get_thread`），所以 `user_id` 必须在列集里，
    且行要能按列名取 —— 位置取值在加列时会静默错位。"""
    create_thread(conn, thread_id="s_r", user_id=ME, role_id="girl", tool_epoch=1)
    set_mode(conn, "s_r", "chat")
    row = thread_row(conn, "s_r")
    assert row is not None
    assert _cols(row) == {"thread_id", "user_id", "current_role_id", "model_name", "agent_mode"}
    assert row["user_id"] == ME
    assert row["current_role_id"] == "girl"
    assert row["agent_mode"] == "chat"
    assert row["model_name"] is None, "没设过覆盖就是 NULL（回落链的第一步）"


def test_thread_row_is_none_for_a_missing_line(conn) -> None:
    assert thread_row(conn, "s_nope") is None
    assert thread_row(conn, "") is None


def test_thread_row_does_not_filter_by_owner(conn) -> None:
    """故意**不带** `user_id` 条件：归属判定是 HTTP 语义，住在 `api/deps.py`。
    读法在这里按主人过滤，接入层那条 404 就永远看不见"别人的行"这个事实。"""
    create_thread(conn, thread_id="s_other", user_id=OTHER, role_id="girl", tool_epoch=1)
    row = thread_row(conn, "s_other")
    assert row is not None and row["user_id"] == OTHER


# ---------------------------------------------------------------- thread_exists


def test_thread_exists_answers_without_creating_anything(conn) -> None:
    """主动面板那句"有没有历史"：**只问存在，不建行也不取列**。
    这条判据的理由就是"问一句不许有副作用" —— 换成 `ensure_thread` 会让用户只是
    打开一次面板就多出一条空会话。"""
    assert thread_exists(conn, "s_proactive_new") is False
    assert conn.execute("SELECT COUNT(*) FROM session_thread").fetchone()[0] == 0

    create_thread(conn, thread_id="s_proactive_new", user_id=ME, role_id="girl", tool_epoch=1)
    assert thread_exists(conn, "s_proactive_new") is True


def test_thread_exists_after_the_line_is_deleted(conn) -> None:
    """删了就是没有了（下一次开口会重新长出来 —— 那是 ensure 的事，不是这条的）。"""
    create_thread(conn, thread_id="s_gone", user_id=ME, role_id="girl", tool_epoch=1)
    conn.execute("DELETE FROM session_thread WHERE thread_id = 's_gone'")
    conn.commit()
    assert thread_exists(conn, "s_gone") is False
    assert thread_row(conn, "s_gone") is None


# ---------------------------------------------------------------- session_list_rows


def _stamp(conn, thread_id: str, value: str) -> None:
    conn.execute("UPDATE session_thread SET updated_at = ? WHERE thread_id = ?", (value, thread_id))
    conn.commit()


def test_session_list_rows_is_newest_first_with_a_stable_tiebreak(list_conn) -> None:
    """顺序是列表展示的判据：`updated_at DESC`，同一时刻用 `thread_id` 兜底 ——
    少了第二档，SQLite 对同值行的顺序不承诺，界面每次刷新都可能换个次序。"""
    for tid in ("s_c", "s_a", "s_b"):
        create_thread(list_conn, thread_id=tid, user_id=ME, role_id="girl", tool_epoch=1)
    _stamp(list_conn, "s_a", "2026-01-01 00:00:00.000")
    _stamp(list_conn, "s_b", "2026-03-01 00:00:00.000")
    _stamp(list_conn, "s_c", "2026-02-01 00:00:00.000")
    assert [r["thread_id"] for r in session_list_rows(list_conn, ME)] == ["s_b", "s_c", "s_a"]

    _stamp(list_conn, "s_c", "2026-03-01 00:00:00.000")
    assert [r["thread_id"] for r in session_list_rows(list_conn, ME)] == ["s_b", "s_c", "s_a"]

    touch_thread(list_conn, "s_a")
    list_conn.commit()
    assert [r["thread_id"] for r in session_list_rows(list_conn, ME)][0] == "s_a"


def test_session_list_rows_is_scoped_to_the_owner(list_conn) -> None:
    create_thread(list_conn, thread_id="s_mine", user_id=ME, role_id="girl", tool_epoch=1)
    create_thread(list_conn, thread_id="s_theirs", user_id=OTHER, role_id="girl", tool_epoch=1)
    assert [r["thread_id"] for r in session_list_rows(list_conn, ME)] == ["s_mine"]
    assert [r["thread_id"] for r in session_list_rows(list_conn, OTHER)] == ["s_theirs"]
    assert session_list_rows(list_conn, "nobody") == []


def test_a_session_pointing_at_a_deleted_role_stays_in_the_list(list_conn) -> None:
    """**LEFT JOIN 那一臂**：角色被删是常规后果，会话本身还在。换成 INNER JOIN，
    那条会话从侧栏凭空消失（用户丢的是聊天记录，不是角色）。"""
    _seed_role(list_conn, "girl", "小满")
    _seed_role(list_conn, "gone", "已删的角色")
    create_thread(list_conn, thread_id="s_alive", user_id=ME, role_id="girl", tool_epoch=1)
    create_thread(list_conn, thread_id="s_orphan", user_id=ME, role_id="gone", tool_epoch=1)
    list_conn.execute("DELETE FROM role_card WHERE role_id = 'gone'")
    list_conn.commit()

    rows = {r["thread_id"]: r for r in session_list_rows(list_conn, ME)}
    assert set(rows) == {"s_alive", "s_orphan"}
    assert rows["s_alive"]["role_name"] == "小满"
    assert rows["s_alive"]["role_gone"] == 0
    assert rows["s_orphan"]["role_name"] is None
    assert rows["s_orphan"]["role_gone"] == 1, "界面靠这个旗标不复用'角色已没了'的空白会话"
    assert rows["s_orphan"]["role_id"] == "gone", "current_role_id 照旧交出去（角色 CRUD 要它）"


def test_a_role_of_another_owner_does_not_count_as_still_alive(list_conn) -> None:
    """`r.user_id = s.user_id` 这一条**判据**：`RoleCards.get()` 按 `(role_id, user_id)`
    查，别人的同名卡 JOIN 上就会让列表说"角色还在"、chat 那边 404 —— 两套判定当场分叉。"""
    _seed_role(list_conn, "same_id", "别人的卡", user_id=OTHER)
    create_thread(list_conn, thread_id="s_fork", user_id=ME, role_id="same_id", tool_epoch=1)
    row = session_list_rows(list_conn, ME)[0]
    assert row["role_name"] is None
    assert row["role_gone"] == 1


def test_has_state_is_a_flag_not_a_count(list_conn) -> None:
    """一轮对话在 `checkpoints` 里是好几行；旗标只回答"写过东西没有"。
    真给条数就得逐条反序列化（N 次 msgpack），侧栏每次刷新都付一遍不值。"""
    create_thread(list_conn, thread_id="s_blank", user_id=ME, role_id="girl", tool_epoch=1)
    create_thread(list_conn, thread_id="s_used", user_id=ME, role_id="girl", tool_epoch=1)
    for i in range(3):
        list_conn.execute(
            "INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id, type, checkpoint,"
            " metadata) VALUES (?, '', ?, 't', x'00', x'00')",
            ("s_used", f"c{i}"),
        )
    list_conn.commit()
    rows = {r["thread_id"]: r for r in session_list_rows(list_conn, ME)}
    assert rows["s_blank"]["has_state"] == 0
    assert rows["s_used"]["has_state"] == 1
    assert _cols(rows["s_used"]) == {
        "thread_id",
        "title",
        "role_id",
        "role_name",
        "role_gone",
        "agent_mode",
        "updated_at",
        "has_state",
    }


def test_empty_table_gives_an_empty_list(list_conn) -> None:
    assert session_list_rows(list_conn, ME) == []
