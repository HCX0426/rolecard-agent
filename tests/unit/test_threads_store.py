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

import sqlite3
from pathlib import Path

import pytest

from rolecard_agent.base.identity import DEFAULT_TENANT_ID, DEFAULT_USER_ID
from rolecard_agent.core.storage.checkpointer import make_checkpointer
from rolecard_agent.storage.db import bootstrap, connect
from rolecard_agent.storage.threads import (
    bump_message_count,
    create_thread,
    ensure_thread,
    message_count,
    record_message_count,
    rename_thread_id,
    session_list_rows,
    set_distilled_seq,
    set_mode,
    set_model,
    set_title,
    thread_display_state,
    thread_exists,
    thread_row,
    touch_thread,
    touch_user_activity,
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


# ---------------------------------------------------------------- touch_user_activity


def _activity(conn, thread_id: str):
    return conn.execute(
        "SELECT created_at, updated_at, user_activity_at FROM session_thread WHERE thread_id = ?",
        (thread_id,),
    ).fetchone()


def test_touch_user_activity_writes_both_clocks_in_milliseconds(conn) -> None:
    """用户动消息 = 侧栏要"刚刚"，退避锚点要**用户侧**的那个时刻：两列一起刷。

    毫秒不是装饰：`R102-62` 说秒级精度下"同一秒的两次改动"分不出先后，而这里
    两列落在**同一条语句**里，差一拍就等于把"他刚回过话"算在"她刚说过话"之前。
    """
    create_thread(conn, thread_id="s_act", user_id=ME, role_id="girl", tool_epoch=1)
    conn.execute(
        "UPDATE session_thread SET updated_at = '2000-01-01 00:00:00.000', "
        "user_activity_at = '2000-01-01 00:00:00.000' WHERE thread_id = 's_act'"
    )
    conn.commit()
    before = _activity(conn, "s_act")

    touch_user_activity(conn, "s_act")

    after = _activity(conn, "s_act")
    assert after["updated_at"] > before["updated_at"]
    assert after["user_activity_at"] > before["user_activity_at"]
    assert after["user_activity_at"] == after["updated_at"], "两列同一条语句写，不许各取一次 now"
    assert "." in str(after["user_activity_at"]), "毫秒精度：侧栏排序与退避都吃这一列"
    assert after["created_at"] == before["created_at"], "created_at 是线建立那刻，动消息不许改它"


def test_touch_user_activity_commits_on_the_spot(tmp_path) -> None:
    """**当场提交是这条判据的一半**，而且理由不是"省一次 commit"：

    ① 它排在 chat 流式响应**之前**，挂在请求连接的事务里就是整条流期间持着写锁，
       后台提取线程开新连接直接 `database is locked`（改时实测）；
    ② 退出请求时的隐式 rollback 会把这次 touch 一起丢掉 —— 症状是"他回过话，可退避
       还当他没回"，而她连着冒话。

    用另一条**同形状**的连接来读（`connect` 对已存在的库会跑 `auto_vacuum`，那要排他锁，
    所以先关掉本连接 —— 真实启动链上这两步不会同时发生）。
    """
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
    c.commit()
    create_thread(c, thread_id="s_commit", user_id=ME, role_id="girl", tool_epoch=1)

    touch_user_activity(c, "s_commit")
    assert c.in_transaction is False, "当场提交：不许把写锁留给整条流"
    c.close()

    second = connect(tmp_path / "app.db")
    try:
        seen = second.execute(
            "SELECT user_activity_at FROM session_thread WHERE thread_id = 's_commit'"
        ).fetchone()
    finally:
        second.close()
    assert seen is not None and seen["user_activity_at"] is not None, "别的连接必须已经看得见"


def test_touch_user_activity_overwrites_instead_of_appending(conn) -> None:
    """退避读的是"最近一次"，不是"第一次"：`quiet.py` 用 `COALESCE(user_activity_at, created_at)`
    取一个时刻，第二次动消息必须**盖掉**第一次（追加/保留旧值会让"他刚回过话"永远不生效）。

    不断言"第二次 > 第一次"：这一列是毫秒，两次背靠背的调用可以落在同一毫秒里
    （实测就是这么撞上的），断言会被时钟骗。改成钉形状：还是一条 `YYYY-MM-DD HH:MM:SS.mmm`
    （24 个字符）的时刻 —— 拼接 / 追加写法的结果不会是这个形状。"""
    create_thread(conn, thread_id="s_twice", user_id=ME, role_id="girl", tool_epoch=1)
    conn.execute(
        "UPDATE session_thread SET user_activity_at = '2000-01-01 00:00:00.000' "
        "WHERE thread_id = 's_twice'"
    )
    conn.commit()

    touch_user_activity(conn, "s_twice")
    first = str(_activity(conn, "s_twice")["user_activity_at"])
    touch_user_activity(conn, "s_twice")
    second = str(_activity(conn, "s_twice")["user_activity_at"])

    assert second > "2000-01-01 00:00:00.000", "旧值必须被盖掉（保留旧值 = 他刚回过话也不生效）"
    assert second == second.strip() and len(second) == len(first) == 23, (
        "还是一条时刻，不是被拼成两条"
    )


def test_touch_user_activity_only_moves_the_named_line_and_creates_nothing(conn) -> None:
    """主动会话按 (主人, role_id) 推 id：拿错 id 去 touch 不许顺手建一行空会话。"""
    create_thread(conn, thread_id="s_a", user_id=ME, role_id="girl", tool_epoch=1)
    create_thread(conn, thread_id="s_b", user_id=ME, role_id="girl", tool_epoch=1)
    touch_user_activity(conn, "s_ghost")
    assert conn.execute("SELECT COUNT(*) FROM session_thread").fetchone()[0] == 2
    assert _activity(conn, "s_b")["user_activity_at"] is None
    touch_user_activity(conn, "s_a")
    assert _activity(conn, "s_b")["user_activity_at"] is None, "只动点名那一条"


# ---------------------------------------------------------------- message_count / bump / record
#
# **三条路径的口径**（实现读出来的，不是猜的；`_reads.py:81` 真读一遍后 `record` 校准）：
#   * `message_count` 读的列就是 `bump` / `record` 写的同一列（NULL = 从未对账）；
#   * `bump` 是**相对**（`COALESCE(col,0) + delta`），`record` 是**绝对**（`col = ?`）；
#   * `bump` / `record` 都**不自己提交** —— 提交归调用方（chat 收尾、`_history` 的
#     `ctx.conn.commit()`、qq 与 proactive 的 `conn.commit()`），因为它们要与检查点改动
#     同锁同批。所以下面跨连接读之前，要么先 `commit()`，要么关掉本连接。


def test_message_count_is_none_until_someone_reconciles(conn) -> None:
    """NULL = 从未对账（旧会话 / 升级上来的库）：探针靠这个 NULL 决定"这一趟照旧真读、
    顺手校准"，写成 0 就等于告诉探针"这条线一条消息都没有"（那是一条永远显示 0 的会话）。"""
    create_thread(conn, thread_id="s_null", user_id=ME, role_id="girl", tool_epoch=1)
    assert message_count(conn, "s_null") is None


def test_message_count_is_none_for_a_missing_line(conn) -> None:
    """缺行不是 0：0 是"对过账，真的是空的"。"""
    assert message_count(conn, "s_nope") is None
    assert message_count(conn, "") is None


def test_record_then_bump_is_the_same_as_record_alone(conn) -> None:
    """**先 `record` 再 `bump(+2)`，与只 `record(5)` 结果相同** —— 实测结论。

    为什么重要：`_reads` 的 `?limit=1` 探针真读过一遍就 `record(truth)`；紧随其后那一轮
    收尾 `bump(+appended)`。若 `bump` 写成"从 0 起加"或 `record` 写成"加而不是设"，
    这两个口径会在同一条会话上来回拉，而症状只是"探针报的 total 不对"。
    第二条断言钉住"`bump` 绝不清掉对过账的值"（清掉 = 探针又退回全量反序列化）。
    """
    create_thread(conn, thread_id="s_a", user_id=ME, role_id="girl", tool_epoch=1)
    create_thread(conn, thread_id="s_b", user_id=ME, role_id="girl", tool_epoch=1)

    record_message_count(conn, "s_a", 3)
    bump_message_count(conn, "s_a", 2)
    record_message_count(conn, "s_b", 5)
    conn.commit()

    assert message_count(conn, "s_a") == 5
    assert message_count(conn, "s_a") == message_count(conn, "s_b")

    record_message_count(conn, "s_a", 4)
    assert message_count(conn, "s_a") == 4, "record 是绝对值：不许在旧值上加"


def test_bump_starts_from_zero_on_an_never_reconciled_line(conn) -> None:
    """NULL + 2 = 2，不是 NULL（`COALESCE(col, 0)` 那一半）：第一轮 chat 就该有数，
    否则探针要等到某一次全量 `/messages` 才有得读。"""
    create_thread(conn, thread_id="s_bump", user_id=ME, role_id="girl", tool_epoch=1)
    bump_message_count(conn, "s_bump", 2)
    conn.commit()
    assert message_count(conn, "s_bump") == 2


def test_bump_takes_negative_deltas_for_deletes(conn) -> None:
    """删消息 / 编辑重发作废后面那一段走的是**负增量**（`-len(doomed)`）：
    写成 `abs` / 截到 0 的实现会让"删完还是那么多条"。"""
    create_thread(conn, thread_id="s_del", user_id=ME, role_id="girl", tool_epoch=1)
    record_message_count(conn, "s_del", 6)
    bump_message_count(conn, "s_del", -2)
    conn.commit()
    assert message_count(conn, "s_del") == 4


def test_bump_is_relative_so_the_reader_tracks_its_own_truth(conn) -> None:
    """`bump` 两次 = 两次增量之和（相对语义）；`record` 一次就把它整个盖掉（绝对语义）。
    两条路径**同列不同口径**，这正是必须钉住"谁覆盖谁"的地方。"""
    create_thread(conn, thread_id="s_rel", user_id=ME, role_id="girl", tool_epoch=1)
    bump_message_count(conn, "s_rel", 1)
    bump_message_count(conn, "s_rel", 1)
    conn.commit()
    assert message_count(conn, "s_rel") == 2
    record_message_count(conn, "s_rel", 10)
    conn.commit()
    assert message_count(conn, "s_rel") == 10


def test_the_writes_are_visible_to_another_connection_after_commit(tmp_path) -> None:
    """两个写口都不自己提交（要与检查点同批），但**提交之后必须真的落库**：
    探针/侧栏是另一条连接来读的，只写进本连接的事务等于没写。"""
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
    c.commit()
    create_thread(c, thread_id="s_vis", user_id=ME, role_id="girl", tool_epoch=1)
    record_message_count(c, "s_vis", 7)
    bump_message_count(c, "s_vis", 1)
    c.commit()
    c.close()

    second = connect(tmp_path / "app.db")
    try:
        assert message_count(second, "s_vis") == 8
    finally:
        second.close()


def test_the_count_writes_never_create_a_row(conn) -> None:
    """计数是"顺手维护"，不是"顺手建会话"：缺行时两条 UPDATE 都影响 0 行。"""
    bump_message_count(conn, "s_ghost", 3)
    record_message_count(conn, "s_ghost", 3)
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM session_thread").fetchone()[0] == 0


@pytest.mark.parametrize("writer", ["bump", "record"])
def test_the_count_writes_leave_committing_to_the_caller(tmp_path, writer) -> None:
    """**两条计数路径都不许自己提交**（`-> None` 的函数，没有第二处兜底）：

    调用点把计数与检查点改动放在**同一个事务**里（`_history.py` 的 `thread_write` 段、
    `_after_turn_chat`、qq、proactive），函数里多一次 commit 就等于把别人的半截事务
    提前落盘 —— 症状是"删了一半的消息作废了，另一半没作废"。这里用一条同事务的
    兄弟写入当探针：它提交前必须对另一条连接**不可见**。
    """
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
    c.commit()
    create_thread(c, thread_id="s_tx", user_id=ME, role_id="girl", tool_epoch=1)
    # 同事务的兄弟写入：计数函数若自己提交，这行会跟着提前落盘。
    c.execute(
        "INSERT INTO role_card (role_id, user_id, role_name, system_prompt) "
        "VALUES ('sibling', ?, '兄弟行', '')",
        (ME,),
    )
    if writer == "bump":
        bump_message_count(c, "s_tx", 1)
    else:
        record_message_count(c, "s_tx", 1)

    path = c.execute("PRAGMA database_list").fetchone()[2]
    second = sqlite3.connect(path)
    try:
        seen = second.execute(
            "SELECT COUNT(*) FROM role_card WHERE role_id = 'sibling'"
        ).fetchone()[0]
    finally:
        second.close()
    c.rollback()
    c.close()
    assert seen == 0, f"{writer} 不许自己提交：同事务的兄弟写入被提前落盘了"


# ---------------------------------------------------------------- rename_thread_id


def _put_approval(conn, thread_id: str) -> None:
    conn.execute(
        "INSERT INTO command_approval (command, thread_id, status) VALUES ('ls', ?, 'pending')",
        (thread_id,),
    )


def _put_channel(conn, thread_id: str) -> None:
    conn.execute(
        "INSERT INTO channel_session (channel, peer, thread_id, user_id) VALUES ('qq', 'p1', ?, ?)",
        (thread_id, ME),
    )


def test_rename_keeps_the_line_and_everything_hanging_on_it(conn) -> None:
    """主键级操作：改的是 id，不是"把消息挪走"。行还是那一行（`created_at` 都不许变），
    挂在旧 id 上的审批与渠道绑定必须跟着走 —— 漏一张就是"命令的上下文没了"
    （`command_approval.thread_id` 正是从前写死名单漏掉的那张）。"""
    create_thread(conn, thread_id="s_old", user_id=ME, role_id="girl", tool_epoch=1, title="旧标题")
    set_distilled_seq(conn, thread_id="s_old", message_count=9)
    _put_approval(conn, "s_old")
    _put_channel(conn, "s_old")
    conn.commit()
    before = conn.execute(
        "SELECT created_at, title, distilled_at_seq FROM session_thread WHERE thread_id = 's_old'"
    ).fetchone()

    rename_thread_id(conn, old="s_old", new="s_new")
    conn.commit()

    after = conn.execute(
        "SELECT thread_id, created_at, title, distilled_at_seq FROM session_thread "
        "WHERE thread_id = 's_new'"
    ).fetchone()
    assert after is not None, "消息还挂在新 id 下"
    assert after["thread_id"] == "s_new"
    assert tuple(after)[1:] == tuple(before), "改的是 id，标题/游标/建线时刻都不许动"
    assert thread_exists(conn, "s_old") is False, "旧 id 查不到"
    assert thread_row(conn, "s_old") is None
    assert message_count(conn, "s_old") is None

    carriers = dict(
        conn.execute(
            "SELECT 'approval', thread_id FROM command_approval UNION ALL "
            "SELECT 'channel', thread_id FROM channel_session"
        ).fetchall()
    )
    assert carriers == {"approval": "s_new", "channel": "s_new"}


def test_rename_does_not_leave_a_copy_behind(conn) -> None:
    """一次改名只该有**一行**：写成"插新行 + 删旧行"而漏了删，用户就会在侧栏看到两条
    同名会话，其中一条点进去是空的。"""
    create_thread(conn, thread_id="s_one", user_id=ME, role_id="girl", tool_epoch=1)
    rename_thread_id(conn, old="s_one", new="s_renamed")
    conn.commit()
    ids = [r["thread_id"] for r in conn.execute("SELECT thread_id FROM session_thread")]
    assert ids == ["s_renamed"]


def test_rename_of_a_missing_id_is_a_silent_no_op(conn) -> None:
    """**不给返回值**（`-> None`），调用点也不查 rowcount —— 所以它的契约只能是
    "不存在就什么也不做"：迁移步骤对一批 id 逐个改名，中间某个已经不在了不许把整段重建打断。
    另一臂同样钉住：不许顺手建出一行 `s_x`。"""
    create_thread(conn, thread_id="s_keep", user_id=ME, role_id="girl", tool_epoch=1)
    rename_thread_id(conn, old="s_nope", new="s_x")
    conn.commit()
    ids = [r["thread_id"] for r in conn.execute("SELECT thread_id FROM session_thread")]
    assert ids == ["s_keep"]


def test_rename_onto_an_existing_id_raises_and_changes_nothing(conn) -> None:
    """撞主键 = `IntegrityError`，**不是**悄悄覆盖另一条会话。异常交给调用方的显式事务
    去回滚（本函数刻意不提交）：这里断言"库里什么都没变"，因为迁移那一步失败时整段重建
    必须能原样退回。"""
    create_thread(conn, thread_id="s_a", user_id=ME, role_id="girl", tool_epoch=1)
    create_thread(conn, thread_id="s_b", user_id=ME, role_id="girl", tool_epoch=1)

    with pytest.raises(sqlite3.IntegrityError):
        rename_thread_id(conn, old="s_a", new="s_b")
    conn.rollback()

    ids = sorted(r["thread_id"] for r in conn.execute("SELECT thread_id FROM session_thread"))
    assert ids == ["s_a", "s_b"], "两条都还在、都还是原名"


def test_rename_does_not_commit_so_the_caller_owns_atomicity(conn) -> None:
    """docstring 明写"不 commit"：整段重建（删表、换名、插回）由调用方的显式事务包起来，
    这里先提交一次就是给崩溃留一个"表换了一半"的现场。"""
    create_thread(conn, thread_id="s_tx", user_id=ME, role_id="girl", tool_epoch=1)
    rename_thread_id(conn, old="s_tx", new="s_tx2")
    assert conn.in_transaction is True
    conn.rollback()
    assert thread_exists(conn, "s_tx") is True and thread_exists(conn, "s_tx2") is False


# ---------------------------------------------------------------- thread_display_state


def test_display_state_is_the_three_columns_the_ui_echoes(conn) -> None:
    """PATCH 的回显源：只取 `title` / `model_name` / `agent_mode`。多带一列（比如 `user_id`）
    就等于把"这一处也读整行"的错觉留给下一个改代码的人 —— 归属判定是 HTTP 语义。"""
    create_thread(conn, thread_id="s_d", user_id=ME, role_id="girl", tool_epoch=1, title="标题")
    set_model(conn, "s_d", "m-1")
    set_mode(conn, "s_d", "agent")

    row = thread_display_state(conn, "s_d")
    assert row is not None
    assert _cols(row) == {"title", "model_name", "agent_mode"}
    assert (row["title"], row["model_name"], row["agent_mode"]) == ("标题", "m-1", "agent")


def test_display_state_of_a_fresh_line_is_all_null(conn) -> None:
    """**空白那一态**：`create_thread` 只落 id/主人/角色/epoch，标题与两档覆盖都还没有 ——
    界面上"未命名 + 跟随默认"，回显必须如实给 NULL，不许兜成空串或 'chat' 文本
    （回落是 `resolve_agent_mode` 在 service 层做的，不是这里）。"""
    create_thread(conn, thread_id="s_blank", user_id=ME, role_id="girl", tool_epoch=1)
    row = thread_display_state(conn, "s_blank")
    assert row is not None
    assert (row["title"], row["model_name"], row["agent_mode"]) == (None, None, None)


def test_display_state_tracks_the_explicit_clear_of_both_overrides(conn) -> None:
    """两档覆盖的**显式清除**也要回显成 NULL（`None` = 回落默认，不是空串/文本 'None'）。"""
    create_thread(conn, thread_id="s_clear", user_id=ME, role_id="girl", tool_epoch=1, title="t")
    set_model(conn, "s_clear", "m-1")
    set_mode(conn, "s_clear", "agent")
    set_model(conn, "s_clear", None)
    set_mode(conn, "s_clear", None)
    row = thread_display_state(conn, "s_clear")
    assert (row["title"], row["model_name"], row["agent_mode"]) == ("t", None, None)


def test_display_state_of_a_line_whose_role_is_gone(conn) -> None:
    """**角色已删那一臂**：角色 CRUD 的常规后果。这一处必须照旧回显 —— PATCH 端点靠它
    在 `role_name_of` 降级（`RoleNotFound` → `None`）之后仍然把标题回给用户；
    从前缺那份降级，于是"只改个标题"撞上这条会话就 500（审查报告 M1，已复现）。
    降级本身不在这里测（它读 `role_card`，不读本列集），这里钉的是"本列集不受影响"。"""
    _seed_role(conn, "gone", "已删的角色")
    create_thread(conn, thread_id="s_orphan", user_id=ME, role_id="gone", tool_epoch=1)
    set_title(conn, "s_orphan", "改过标题")
    conn.execute("DELETE FROM role_card WHERE role_id = 'gone'")
    conn.commit()

    row = thread_display_state(conn, "s_orphan")
    assert row is not None
    assert _cols(row) == {"title", "model_name", "agent_mode"}
    assert row["title"] == "改过标题"
    assert (
        conn.execute("SELECT COUNT(*) FROM session_thread WHERE thread_id = 's_orphan'").fetchone()[
            0
        ]
        == 1
    ), "会话本身还在"


def test_display_state_is_none_for_a_missing_line(conn) -> None:
    """缺行 = None，让 PATCH 端点的 `if row else None` 那条降级生效。"""
    assert thread_display_state(conn, "s_nope") is None
    assert thread_display_state(conn, "") is None
