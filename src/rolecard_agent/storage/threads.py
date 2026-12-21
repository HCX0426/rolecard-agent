"""`session_thread` 读写的**唯一 repository**（2026-10-02 轮 `R102-05` 第二步，`R102-62` 的归宿）。

第一步（批 2）收的是两件公共动作：`touch_thread` 唯一出处 + 按 thread_id 级联删唯一入口。
第二步收的是**剩下的全部写点**：从前 `api/routers/sessions.py` 里 5 处、`core/sync.py`
2 处（后迁 `features/`）、`core/reachout/inbox.py` 1 处（后迁 `features/`）、
`core/memory/memory_distill.py` 1 处、`roles/service.py` 1 处、
`api/routers/sync.py` 1 处 —— 一层之上一把六个写入者，而这张表的形状（毫秒 `updated_at`、
`title` 的 COALESCE 语义、`distilled_at_seq` 是游标不是计数）每一条都有它的道理。

判据在门禁的 `session_thread write seam`：**除本模块与 `storage/db.py`（形状迁移与身份
重命名那条路）之外，任何文件写这张表即红。** 越层的坏处不是读不出来，是"改一处口径而
另外五处不动"—— `R102-42` 那一族（同一句理由散在七处、注释传到第二处就停）的正面解法。

2026-10-04 service 收口把**读侧**也收进来（`thread_row` / `thread_exists` /
`thread_display_state` / `session_list_rows`）：从前 `api/deps.py` 与 `api/routers/sessions.py`
各写一份 `SELECT ... FROM session_thread`，加一列要同时记着改三处投影，而"漏了一处"的
症状不是报错，是界面上那一格永远是 NULL。读侧归同一处 repository 之后，**列集只有一份**。
404/归属判定仍留接入层（那是 HTTP 语义，不是这张表的事实）。

这里刻意**不 commit 也不 rollback** 的只有 `set_current_role`（调用方要用 rowcount 判
"这条会话不归他"，未命中必须先结束事务再抛，`R102-42`）；其余写完即提交，与各调用点
从前自己的写法逐字等价。

2026-12-21（`docs/架构优化评审报告.md` P0-1）起多两格：两个导入写入函数加了
`commit: bool = True` —— 整份替换那条链要求"清空与导入共一个事务"，而它们从前各自
收口，会话行在导入进行到一半时就落了盘，`run_import` 后面那次 rollback 收不回来；
`restore_thread_backup` 是删前备份的**重放**入口（整份替换失败时把删掉的会话写回去）。
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from rolecard_agent.storage.db import (
    SqlConnection,
    dump_before_delete,
    quote_ident,
    table_columns,
    trim_backups,
)

#: `touch_thread` 的线格式必须是毫秒（`R102-62`）：侧栏按 `updated_at` 排序，两次改动落在
#: 同一秒时秒级精度分不出先后，症状是"刚聊过的那条沉下去了"。精度依据只许写在这里一次。
_TOUCH_SQL = (
    "UPDATE session_thread SET updated_at = strftime('%Y-%m-%d %H:%M:%f', 'now') "
    "WHERE thread_id = ?"
)


def thread_id_carriers(conn: SqlConnection) -> list[str]:
    """哪些表带着 `thread_id` 列（**现数**，不写死清单）。

    写死的那个版本列了 `session_thread` / `checkpoints` / `writes` 三张，漏了
    `command_approval.thread_id` —— 挂旧 id 的审批行会指向一条不存在的会话（命令、状态、
    `decide_token` 都还在，但那句话的上下文没了）。这类漏法不会因为"这次补上这一张"而
    消失：下一张带 `thread_id` 的表照样被忘。所以判据交给库本身：凡是**有 `thread_id`
    列又不是 `session_thread` 自己**的表，都跟着改。langgraph 那两张（checkpoints / writes）
    本来就在集合里，原来那句"表不存在就不动"的 `has_cp` 特判因此也不需要了 —— 不存在的表
    根本进不了清单。

    住在**线程的 repository** 而不是 `storage/db.py`：db.py 只留连接与声明引擎，不点名
    任何业务表（2026-10-04 审查快照 P1-6）。
    """
    tables = [
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    return [
        t
        for t in sorted(tables)
        if t != "session_thread" and "thread_id" in set(table_columns(conn, t))
    ]


def touch_thread(conn: SqlConnection, thread_id: str) -> None:
    """把会话顶到"刚刚"（毫秒精度，唯一出处）。"""
    conn.execute(_TOUCH_SQL, (thread_id,))


def touch_user_activity(conn: SqlConnection, thread_id: str) -> None:
    """用户侧动消息（chat 轮 / 编辑重发 / 删消息 / 上传说明）：同时刷 updated_at 与
    `user_activity_at`，**当场提交**。后者是主动开口退避的锚点 —— **投递不许碰它**
    （审计 #2：投递自己 touch updated_at 会把"他没回"的计数窗口自己抹掉）。

    自己收口（`touch_thread` 不）的理由：chat 那一处它排在流式响应**之前** —— 挂在
    请求连接的事务里不提交，整条流期间连接都持着写锁，后台提取线程开新连接直接
    "database is locked"（改时实测）。
    """
    conn.execute(
        "UPDATE session_thread SET "
        "updated_at = strftime('%Y-%m-%d %H:%M:%f', 'now'), "
        "user_activity_at = strftime('%Y-%m-%d %H:%M:%f', 'now') "
        "WHERE thread_id = ?",
        (thread_id,),
    )
    conn.commit()


def message_count(conn: SqlConnection, thread_id: str) -> int | None:
    """冗余计数的现值；NULL = 从未对账（旧会话 / 没人维护过）。"""
    row = conn.execute(
        "SELECT message_count FROM session_thread WHERE thread_id = ?", (thread_id,)
    ).fetchone()
    if row is None or row["message_count"] is None:
        return None
    return int(row["message_count"])


def bump_message_count(conn: SqlConnection, thread_id: str, delta: int) -> None:
    """检查点写入口顺手维护的增量（chat 轮 / 编辑重生成 / 删除 / 上传说明 / 主动投递）。"""
    conn.execute(
        "UPDATE session_thread SET message_count = COALESCE(message_count, 0) + ?"
        " WHERE thread_id = ?",
        (delta, thread_id),
    )


def record_message_count(conn: SqlConnection, thread_id: str, count: int) -> None:
    """绝对值对账：全量 /messages 真读过一遍时把列校准到真相。"""
    conn.execute(
        "UPDATE session_thread SET message_count = ? WHERE thread_id = ?", (count, thread_id)
    )


def delete_thread_everywhere(
    conn: SqlConnection,
    thread_id: str,
    *,
    backup_dir: Path | None = None,
    stamp: str | None = None,
) -> dict[str, int]:
    """按 thread_id 级联删的**唯一入口**（`R102-26`/`48`；2026-10-02 拍板：真删）。

    名单**现数现用**（`thread_id_carriers()`）而不是调用点自列清单 —— 从前的两条删除
    路径（单删会话 / 整份替换）各自写死 `("checkpoints", "writes")` 两张表，
    `command_approval` 恰好都不在名单里，已删会话的待批审批就这么永远挂在队列上。
    走 app 连接而不是 saver 自己的 `delete_thread`，是因为**同一连接才能把删检查点、
    删载体行、删 thread 行包进同一个事务**（saver 是另一条连接，跨不过来 —— 那也是
    "整份替换没法包成一个跨两连接大事务"的根源，`R102-48` 的残留窗口）。调用方负责
    先拿 `thread_write(thread_id)`：在飞轮次不该被从脚下抽走检查点（R28-03 同类事故）。

    **给了 `backup_dir` 就先落备份再删**（2026-10-04 快照「会话删除（单删/清空/修剪）
    无先备份」那一格）：这是三条删会话路径里唯一没接备份的那条 —— 整份替换有
    `dump_before_clear`、retention 有 `dump_before_delete`，而"用户在界面上删掉一段对话"
    这个**最常见也最不可逆**的动作反倒什么都没有。要备份的表与要删的表**天然是同一份**
    （就在同一个循环里，名单现数现用）：另列一份清单就是第二份事实面，漏一张 = 静默丢
    一类数据。顺序照 retention 那台机械：先落盘、再删、最后 commit —— 中途崩掉的后果是
    "行还在库里 + 多一个备份文件"，而不是"行没了 + 没有任何地方能找回"。

    目录由**调用方**算：storage 在 base 之下，`user_data_root()` 它结构上够不到（分工与
    retention 同一套：路径与策略在上，机械在这里）。传 `None` = 这里不备份，只有一处这么传：
    `features/sync_service.clear_threads_for_replace`，它在删之前先跑过 `dump_before_clear`。

    **那一处是等价的，判据是"两边共用同一份现数名单"**：`dump_before_clear` 备份的表集合
    就是 `thread_id_carriers(conn)`（与这里循环删的完全同一份），所以"级联删动过却没备份"
    这种形状结构性地不成立。它从前成立过 —— 备份侧抄着两张检查点表的静态名单、删侧数库的
    形状，于是 `command_approval` 被删而不备份（2026-10-04 快照对盘会话备份那一格时量出、
    立案后由 `sync_service` 那侧改成共用现数名单）。**别把它改回抄的**：加一张带 `thread_id`
    的表时数的这份会自己长出来，抄的那份不会。

    返回每张表删掉的行数（审计与测试用）。备份的行数**不进**这个 dict —— 这个形状的
    键是"表名"，混进 `backup:` 之类的键会让按表名读数的调用方（sync 那边把
    `["session_thread"]` 直接求和）当场 KeyError。备份条数走日志（那台机械自己念）。
    """
    stats: dict[str, int] = {}
    if backup_dir is not None and not stamp:
        # 时刻由调用方**一次算好**传进来（与 retention 同一口径）：一次删会话会连写
        # 四五张表的备份，各表自己取 now 就会写出四个不同文件名 —— 还原时要靠猜哪几个文件
        # 是同一次删除。
        raise ValueError("给了 backup_dir 就必须给 stamp（同一次删除共用一个时刻）")
    where, params = "WHERE thread_id = ?", (thread_id,)
    for table in thread_id_carriers(conn):
        if backup_dir is not None:
            dump_before_delete(
                conn,
                table=table,
                where=where,
                params=params,
                backup_dir=backup_dir,
                stamp=stamp or "",
                source="session-delete",
            )
        cur = conn.execute(f"DELETE FROM {table} WHERE thread_id = ?", (thread_id,))
        stats[table] = max(cur.rowcount, 0)
    if backup_dir is not None:
        dump_before_delete(
            conn,
            table="session_thread",
            where=where,
            params=params,
            backup_dir=backup_dir,
            stamp=stamp or "",
            source="session-delete",
        )
    cur = conn.execute("DELETE FROM session_thread WHERE thread_id = ?", (thread_id,))
    stats["session_thread"] = max(cur.rowcount, 0)
    conn.commit()
    if backup_dir is not None:
        # 轮转跟着写备份的这一方做，不交给调用方记着调：一个"只增不减"的备份目录，
        # 是拿另一个只增表换掉刚修好的那张（retention 那三张表的清理正是为此存在）。
        trim_backups(backup_dir)
    return stats


def rename_thread_id(conn: SqlConnection, *, old: str, new: str) -> None:
    """把一条 thread_id 换成新 id，**带 thread_id 列的表一起走**（`R28-23` 的现数名单）。

    名单仍然现数（`thread_id_carriers`），所以将来新增一张带 `thread_id` 的表不必记得改
    这里。写 `session_thread` 的动作收在本模块：`session_thread write seam` 那把尺子只认
    storage（越层写这张表即红），而"谁该改 id"的判断（改名规则、哪些会话要改）住
    `core/storage/migrations.py` 的形状迁移步骤里 —— 判断在 core，落笔在 owner。

    不 commit：整段重建的原子性由调用方的显式事务负责（B2 那一步首尾 BEGIN/COMMIT）。
    """
    conn.execute("UPDATE session_thread SET thread_id = ? WHERE thread_id = ?", (new, old))
    for table in thread_id_carriers(conn):
        conn.execute(
            f"UPDATE {quote_ident(table)} SET thread_id = ? WHERE thread_id = ?", (new, old)
        )


def delete_threads_for_user(conn: SqlConnection, user_id: str) -> int:
    """整份替换那条路径的收尾：删掉这个身份名下**剩下**的会话行。

    逐条级联删（`delete_thread_everywhere`）走的是"有检查点要一起清"的那条路；这里只兜住
    没有载体行的空壳会话。返回真正被这里删掉的行数 —— 调用方要把两个数**相加**才是
    "清了多少条会话"，只取这一个数会报 0（`R102-05` 复核时当场照出的读数错，见
    `api/routers/sync.py::_clear_for_replace`）。
    """
    cur = conn.execute("DELETE FROM session_thread WHERE user_id = ?", (user_id,))
    return max(cur.rowcount, 0)


def create_thread(
    conn: SqlConnection,
    *,
    thread_id: str,
    user_id: str,
    role_id: str,
    tool_epoch: int,
    title: str | None = None,
) -> None:
    """新建一条会话并绑住角色（`tool_epoch` 是"这轮工具集是哪一代"的戳）。"""
    if title is None:
        conn.execute(
            "INSERT INTO session_thread (thread_id, user_id, current_role_id, tool_epoch) "
            "VALUES (?, ?, ?, ?)",
            (thread_id, user_id, role_id, tool_epoch),
        )
    else:
        conn.execute(
            "INSERT INTO session_thread (thread_id, user_id, current_role_id, tool_epoch, title)"
            " VALUES (?, ?, ?, ?, ?)",
            (thread_id, user_id, role_id, tool_epoch, title),
        )
    conn.commit()


def ensure_thread(
    conn: SqlConnection,
    *,
    thread_id: str,
    user_id: str,
    role_id: str,
    tool_epoch: int,
    title: str,
) -> None:
    """主动开口的固定话题线程：已存在就**一个字都不动**（`ON CONFLICT DO NOTHING`）。

    重开一次主动会话不该把既有那台的标题顶掉，也不该把 `distilled_at_seq` 游标清零。
    """
    conn.execute(
        "INSERT INTO session_thread (thread_id, user_id, current_role_id, tool_epoch, title)"
        " VALUES (?, ?, ?, ?, ?) ON CONFLICT(thread_id) DO NOTHING",
        (thread_id, user_id, role_id, tool_epoch, title),
    )
    conn.commit()


def set_model(conn: SqlConnection, thread_id: str, model_name: str | None) -> None:
    """会话级模型覆盖（`None` = 清除覆盖，回到"角色 → 默认"那条解析链）。"""
    conn.execute(
        "UPDATE session_thread SET model_name = ? WHERE thread_id = ?",
        (model_name, thread_id),
    )
    touch_thread(conn, thread_id)
    conn.commit()


def set_mode(conn: SqlConnection, thread_id: str, mode: str | None) -> None:
    """会话级「对话/智能体」覆盖。"""
    conn.execute(
        "UPDATE session_thread SET agent_mode = ? WHERE thread_id = ?",
        (mode, thread_id),
    )
    touch_thread(conn, thread_id)
    conn.commit()


def set_title(conn: SqlConnection, thread_id: str, title: str) -> None:
    """显式改标题（与 `seed_title` 的"只在还没标题时兜一个"是两种语义）。"""
    conn.execute(
        "UPDATE session_thread SET title = ? WHERE thread_id = ?",
        (title, thread_id),
    )
    touch_thread(conn, thread_id)
    conn.commit()


def seed_title(conn: SqlConnection, thread_id: str, fallback: str) -> None:
    """第一条消息到达时给个标题：`COALESCE` 让"已经有标题"的会话不被第二次覆盖。"""
    conn.execute(
        "UPDATE session_thread SET title = COALESCE(title, ?) WHERE thread_id = ?",
        (fallback, thread_id),
    )
    touch_thread(conn, thread_id)
    conn.commit()


def set_distilled_seq(conn: SqlConnection, *, thread_id: str, message_count: int) -> None:
    """提取游标：记的是"上次提取时这个消息数"，差值攒够 N 轮才再提一次。"""
    conn.execute(
        "UPDATE session_thread SET distilled_at_seq = ? WHERE thread_id = ?",
        (message_count, thread_id),
    )
    conn.commit()


def set_current_role(conn: SqlConnection, *, thread_id: str, user_id: str, role_id: str) -> int:
    """换角色：只动 `current_role_id`，**不碰消息历史**。

    `WHERE thread_id = ? AND user_id = ?` 是关键 —— 目标卡已经在调用方按归属查过一遍
    （fail-before-write），这条 UPDATE 再把"这条会话是不是他的"交给库判：返回 0 行就是
    不是他的。调用方拿到 0 必须**先 rollback 再抛**（0 行的 UPDATE 也开了写事务，
    `R102-42`）。
    """
    cur = conn.execute(
        "UPDATE session_thread SET current_role_id = ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE thread_id = ? AND user_id = ?",
        (role_id, thread_id, user_id),
    )
    return max(cur.rowcount, 0)


#: 对面同步过来的会话载荷里，本家会落的字段（多一个都不写：kind 之外的键是第二真相）。
_IMPORTED_COLUMNS = ("current_role_id", "model_name", "agent_mode", "title")


# ---------------------------------------------------------------- 读侧（同一处列集）
#
# 三个读点从前各写一份投影：`api/deps.get_thread` 取五列、`sessions.py` 的改标题回显取三列、
# 主动会话探测取一列。加一列（比如 P1-9 要加的 `message_count`）就得记着改三处，
# 而"漏了一处"不会报错 —— 症状是界面上那一格永远是 NULL。列集收在这里之后只有一份。

_THREAD_COLUMNS = "thread_id, user_id, current_role_id, model_name, agent_mode"


def thread_row(conn: SqlConnection, thread_id: str) -> Any | None:
    """一条会话的**归属与选择**那几列（存在性判定的唯一读法）。

    调用方判"存不存在 / 归不归他"，404 与归属比较留在接入层 —— 那是 HTTP 语义，
    不是这张表的事实。返回行对象（可按列名取），不存在返回 None。
    """
    return conn.execute(
        f"SELECT {_THREAD_COLUMNS} FROM session_thread WHERE thread_id = ?", (thread_id,)
    ).fetchone()


def thread_exists(conn: SqlConnection, thread_id: str) -> bool:
    """这条会话在不在（**只问存在**：主动面板那句"有没有历史"用，不建行也不取列）。"""
    return (
        conn.execute("SELECT 1 FROM session_thread WHERE thread_id = ?", (thread_id,)).fetchone()
        is not None
    )


def thread_display_state(conn: SqlConnection, thread_id: str) -> Any | None:
    """改完标题/模式之后的回显源：只取界面要的那三列。

    刻意**不含 user_id / current_role_id**：回显不需要它们，多带一列就等于把"这一处也读
    整行"的错觉留给下一个改代码的人。
    """
    return conn.execute(
        "SELECT title, model_name, agent_mode FROM session_thread WHERE thread_id = ?",
        (thread_id,),
    ).fetchone()


def session_list_rows(conn: SqlConnection, user_id: str) -> list[Any]:
    """侧栏那份会话清单（按主人过滤、按"刚刚"倒序）。

    两处 JOIN 都是判据，不是顺手写的：
      * `LEFT JOIN role_card` 带出角色名 —— LEFT 而不是 INNER：会话指向已删角色时
        会话本身还在（角色 CRUD 的常规后果），内连接会让那条会话从侧栏**凭空消失**。
      * `EXISTS (SELECT 1 FROM checkpoints ...)` 是"这条线写过东西没有"。它只撑一个
        `is_blank` 旗标：**不给条数** —— 一轮对话在 `checkpoints` 里是好几行
        （`R26-07` 那个平方级增长就是它），把行数当条数报是骗界面，而真要条数得逐条
        线程回放（N 次 msgpack 反序列化），侧栏每次刷新都付一遍不值。

    `role_gone` 与 `role_name` 出自**同一个** LEFT JOIN（`r.role_id IS NULL` ⇔ 没 JOIN
    上卡），不是第二次判"角色还在不在"。为什么要专门把它做成旗标而不是让界面看
    `role_name == null`（2026-11-04 真机冒烟红的根因）：`ChatPage.createSession` 从前
    只按 `is_blank` 复用空白会话，而 `is_blank` 在后端的意思是"一个字的对话都没写过"，
    被界面当成"可以拿来发第一条" —— 一条**指向已删角色**的空白行两样都占：空白 ⇒ 被
    自动复用；角色没了 ⇒ `POST /api/chat` 必 404（`_turn_state` 里 `role_cards.get()`）。
    用户看到的是全新浏览器里第一条消息永远发不出去。库里那个现场：
    `s_177eb77300d3`（`travel_planner`，卡已删，`checkpoints` 零行）。
    "旗标来自后端、界面不猜形状"这条纪律见 `components/chat/SessionSidebar.tsx` 头部。

    ⚠ **JOIN 必须带 `r.user_id = s.user_id`**（这条旗标能不能与 chat 那条判定**同意**的
    关键）：`RoleCards.get()` 的归属规则是 `WHERE role_id = ? AND user_id = ?`
    （`roles/service.py:140`，"内置卡今天不算公共资产"），而 `role_id` 目前是**全局唯一
    主键** —— 少了这个条件，别人的同名卡会把这条 JOIN 上，于是列表说"角色还在"、
    `role_cards.get()` 按本主人查却抛 `RoleNotFound`，两个信号当场分叉：我正要修"两套
    判定"，一不留神就写出了第三套。今天单机单主人看不出差别，`service.py:117-120` 已经
    写明多主人那条路是"`(user_id, role_id)` 复合主键"，所以这里**提前**按同一口径收口。
    `WHERE s.user_id = ?` 与 `ctx.current_user()` 是同一个人（清单本来就按主人过滤），
    所以 `r.user_id = s.user_id` 与 `get()` 里那个 user_id 语义严格等价。
    """
    return list(
        conn.execute(
            "SELECT s.thread_id, s.title, s.current_role_id AS role_id, r.role_name, "
            "(r.role_id IS NULL) AS role_gone, "
            "s.agent_mode, s.updated_at, "
            "EXISTS (SELECT 1 FROM checkpoints c WHERE c.thread_id = s.thread_id) AS has_state "
            "FROM session_thread s "
            "LEFT JOIN role_card r ON r.role_id = s.current_role_id AND r.user_id = s.user_id "
            "WHERE s.user_id = ? ORDER BY s.updated_at DESC, s.thread_id",
            (user_id,),
        ).fetchall()
    )


def _imported_values(payload: Mapping[str, Any]) -> tuple[Any, ...]:
    """`_IMPORTED_COLUMNS` 的取值：导入的两条路（新建与对齐）共用同一份，别各算一遍。

    措辞里刻意不出现写语句的字样：`write txn ownership inventory` 那把尺子按
    "函数体里的 SQL 字样常量"判写点，这里的字符串常量不是语句 —— 写成"INSERT 与 UPDATE"
    会让一个纯取值函数被数成"写了却没收口"的写点。
    """
    return (
        payload.get("title"),
        str(payload.get("current_role_id") or "general_assistant"),
        payload.get("model_name"),
        payload.get("agent_mode"),
    )


def insert_imported_thread(
    conn: SqlConnection,
    *,
    thread_id: str,
    user_id: str,
    payload: Mapping[str, Any],
    commit: bool = True,
) -> None:
    """导入一条对面来的会话（新线程）。

    `current_role_id` 缺失时落到 `general_assistant` —— 对面可能有我们没配的卡，那不该
    让这条会话变成无主行。

    `commit=False` 给整份替换那条链用（2026-12-21，`docs/架构优化评审报告.md` P0-1）：
    它的清空与导入共一个事务，会话行在这里自提交就等于让 `run_import` 的回滚**收不回来**。
    """
    title, role_id, model_name, agent_mode = _imported_values(payload)
    conn.execute(
        "INSERT INTO session_thread (thread_id, user_id, current_role_id, model_name,"
        " agent_mode, title) VALUES (?, ?, ?, ?, ?, ?)",
        (thread_id, user_id, role_id, model_name, agent_mode, title),
    )
    if commit:
        conn.commit()


def update_imported_thread(
    conn: SqlConnection,
    *,
    thread_id: str,
    user_id: str,
    payload: Mapping[str, Any],
    commit: bool = True,
) -> bool:
    """对面同名会话已在本机：只把 `_IMPORTED_COLUMNS` 那几列对上，然后顶到"刚刚"。

    必须**逐列列全**：这里的 UPDATE 手写了列名，漏掉一列就等于那次同步静默丢弃该字段
    —— `model_name` / `agent_mode` 从前就漏了，对面换了模型、改了模式，本机这条会话
    仍停在旧值，而整段替换的消息已经换成对面的历史（"历史是新的、设置是旧的"）。

    返回 `rowcount > 0`：`WHERE thread_id = ? AND user_id = ?` 命中 0 行 = 这条会话
    已经不归这个身份（或刚被删），调用方必须把这一条当失败报出去，而不是记成 `updated`
    （2026-12-21 审查 P0-2 的 `rowcount` 判据；样板是 `set_current_role`）。0 行也开了写事务，
    所以 `commit=True` 时照样要收口，不能把写锁挂在连接上。

    `commit=False` 的理由同 `insert_imported_thread`。
    """
    title, role_id, model_name, agent_mode = _imported_values(payload)
    cur = conn.execute(
        "UPDATE session_thread SET title = ?, current_role_id = ?, model_name = ?,"
        " agent_mode = ? WHERE thread_id = ? AND user_id = ?",
        (title, role_id, model_name, agent_mode, thread_id, user_id),
    )
    hit = max(cur.rowcount, 0) > 0
    if hit:
        touch_thread(conn, thread_id)
    if commit:
        conn.commit()
    return hit


def _decode_backup_cell(value: Any) -> Any:
    """备份里的一格还原成能写回库的形式：base64 包回 bytes，其余原样。

    其余那半在 `storage.db._json_cell`：非 bytes 一律 `str()` 落盘，所以读回来是文本 ——
    INTEGER 列由 SQLite 的列亲和性把 `"7"` 转回 7，TEXT / NULL 列本来就该是文本 / 空。
    两边必须成对改（那一处加编码，这里就得加解码），否则备份读得回、写不回去。
    """
    if isinstance(value, dict) and set(value) == {"__base64__"}:
        return base64.b64decode(value["__base64__"])
    return value


def _replay_insert(conn: SqlConnection, table: str, records: list[dict[str, Any]]) -> int:
    """把一组记录 `INSERT OR IGNORE` 进一张表，返回写进去的行数。

    列集**现算**（`table_columns`）：备份里可能带着库里已经没有的列（形状迁移删过列），
    而手抄列清单正是这条链一直在抓的第二份事实面。复合主键（检查点那两张）与自增主键
    两种形状都靠 `INSERT OR IGNORE` 收住：已经在了的那一行不重写，自增 id 不复用。
    """
    if not records:
        return 0
    pk_cols = conn.execute(f"PRAGMA table_info({quote_ident(table)})").fetchall()
    # 自增主键（`command_approval.id`）不复用旧值：那条 id 可能已经被别的行占了，
    # 写回时让库另发一个，靠唯一索引 + OR IGNORE 兜住"同一条待批"的重复。
    autoincrement = {
        str(r["name"])
        for r in pk_cols
        if int(r["pk"] or 0) > 0 and str(r["type"] or "").upper() == "INTEGER"
    }
    cols = [c for c in table_columns(conn, table) if c in records[0] and c not in autoincrement]
    if not cols:
        return 0
    col_sql = ", ".join(quote_ident(c) for c in cols)
    marks = ", ".join("?" for _ in cols)
    written = 0
    for record in records:
        cur = conn.execute(
            f"INSERT OR IGNORE INTO {quote_ident(table)} ({col_sql}) VALUES ({marks})",
            tuple(_decode_backup_cell(record.get(c)) for c in cols),
        )
        written += max(cur.rowcount, 0)
    return written


def restore_thread_backup(conn: SqlConnection, *, paths: list[Path], user_id: str) -> int:
    """把**删前备份**里的会话族写回本机，返回重放回去的会话行数。**不 commit**。

    这是整份替换失败时的补偿（`docs/架构优化评审报告.md` P0-1）：会话的级联删在图侧、
    罩不进事务，于是 `run_import` 一旦在 thread 已清之后失败，"清了不导"就只剩这一条
    退路 —— 把 `dump_before_clear` 落下的 JSONL 原样写回去。收口归调用方
    （`run_import` 在自己的 rollback 之后提交这一笔），与 `sync_rows` 同一纪律。

    顺序是判据：**先 `session_thread` 再载体表**。库开着 `foreign_keys=ON`，载体行本身
    不引用会话，但会话行引用 `app_user`，而检查点的 `thread_id` 在应用层上是这一行的
    外键 —— 先有归属、再谈正文，重放出来的是"一条能打开的会话"，不是一堆孤儿 blob。

    只重放**这个身份名下**的会话行（备份文件本来就是这个身份那一份，这里再判一次：
    拿错一个文件不该把别人的会话写进来）。列集按表现算、逐格解码（见 `_decode_backup_cell`）。
    """
    by_table: dict[str, list[dict[str, Any]]] = {}
    for path in paths:
        table = path.name.split("-", 1)[0]
        with path.open(encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
        if rows:
            by_table.setdefault(table, []).extend(rows)
    threads = [
        r for r in by_table.pop("session_thread", []) if str(r.get("user_id") or "") == user_id
    ]
    restored = _replay_insert(conn, "session_thread", threads) if threads else 0
    for table in thread_id_carriers(conn):
        if by_table.get(table):
            _replay_insert(conn, table, by_table[table])
    return restored
