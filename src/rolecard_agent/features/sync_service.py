"""同步写入侧的服务（2026-10-04 service 收口第一步：sync 那段先从路由里搬出来）。

`api/routers/sync.py` 从前自己写 SQL、自己决定回滚 —— 于是"整份替换"这条最危险的链
（备份 → 清空 → 导入 → 失败整批回滚）是**路由的私有函数**：非 HTTP 宿主（桌宠壳、
`scripts/` 的取证与真机探针）想复用只能再抄一遍，而抄的那一份不跟着事务边界一起改。
归属按本仓一贯的两层：**语句在 `storage/`，顺序与事务在这里，HTTP 语义在路由**。

三条不能动的判据（都在下面的函数里，搬走时别顺手"简化"）：

  1. **先落盘、再删**（`dump_before_clear`）：中途崩掉的可接受结果是"行还在库里 + 多一份
     备份"，绝不该是"行没了 + 无处可找"。
  2. **清空与导入共一个事务**（`clear_rows_for_replace` 刻意不 commit，由 `run_import`
     收口）：这是"清了不导"唯一的原子化办法。card 的写入器（`RoleCards`）内部自 commit，
     它那部分收不回来 —— 所以下面的 `ReplaceAborted.detail` 必须如实点名这一格，
     而不是让用户以为"全部还原"。
  3. **thread 的清空走图侧、罩不进事务**：所以它先清、由删前备份兜底，并且**锁在级联删外面**
     （在飞轮次不该被从脚下抽走检查点）。

`ReplaceAborted` 是新加的异常族成员（错误收口那一族）：服务只说"导入有几条失败、
清掉了多少行"，**由路由翻成 400**。状态码不是业务事实，把它写进服务层就等于让 service
认识 HTTP。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from rolecard_agent.core.common.thread_locks import thread_write
from rolecard_agent.features import sync as sync_lib
from rolecard_agent.storage import sync_requests, sync_rows
from rolecard_agent.storage.db import (
    RETENTION_BACKUP_DIRNAME,
    SqlConnection,
    dump_rows_to_jsonl,
    trim_backups,
)
from rolecard_agent.storage.threads import (
    delete_thread_everywhere,
    delete_threads_for_user,
    restore_thread_backup,
    thread_id_carriers,
)

#: 整份替换的删前备份每张表各留几份。与 retention 同一套哲学，但落在 `sync/` 子目录：
#: `trim_backups` 按目录 glob，两边互不清对方的账（谁裁谁的备份必须只有一处答案）。
SYNC_BACKUP_KEEP = 5

#: 协议里每一类**住在哪张表**。这份映射管两类：按身份的清空按它删（`DELETABLE_KINDS` 是它的
#: 子集）、按身份的备份按它读（card/memory/reachout 三类 + 会话载体行 `session_thread`）。
#: **唯独"按 thread_id 归的那一族"不在这里数** —— 备份与级联删共用 `thread_id_carriers`
#: （现数），因为那张名单会跟着库的形状自己长，而手抄的清单不会（抄的那份迟早"备份少一族"）。
#: 从前这里躺着三份手写字典（备份三张表、清空三张表、会话那半又四张表）—— 加一类时
#: 漏改哪一份都不报错，症状是"备份少一族"或"清空漏一族"，只有真跑一次整份替换才看得见。
#: `session_thread` 在备份里是必须的：检查点那些表只有 blob 与 thread_id，少这一行元数据
#: 就还原不出归属 —— 备份齐不齐的判据是"能不能重放"，不是"表数对不对"。
KIND_TABLE: dict[str, str] = {
    sync_lib.KIND_CARD: "role_card",
    sync_lib.KIND_MEMORY: "role_memory_item",
    sync_lib.KIND_REACHOUT: "agent_reachout",
    sync_lib.KIND_THREAD: "session_thread",
}

#: 能"按身份整类清空"的那几类。差别只有 thread：它的行要连着检查点与审批一起走级联删
#: （`clear_threads_for_replace`），整类 DELETE 会留下孤儿。所以删侧是这份映射的**子集**，
#: 不是第二份映射。
DELETABLE_KINDS: frozenset[str] = frozenset(
    kind for kind in KIND_TABLE if kind != sync_lib.KIND_THREAD
)


class ReplaceAborted(Exception):
    """replace 档的导入有失败，已**整批回滚**（清空与已导入的条目一起还原）。

    带的几个数就是路由那一记 400 要说出口的东西：失败几条、本机清掉了多少行、第一条错是什么。
    `card_partial` 单独一位：card 类写入自提交、回滚收不回来，这句话不能说成"全部还原"。
    `cleared_threads` 与 `backup_paths` 是 2026-12-21（`docs/架构优化评审报告.md` P0-1）加的：
    会话的级联删在图侧、事务罩不住，所以"已删 N 条会话"与"备份在哪个目录"必须如实报出去
    —— 从前这两样都在 400 的响应体里整个缺席，用户只看到一句"已整批回滚"。
    `restored_threads` 是同一趟补偿的读数（`run_import` 在 rollback 之后把删前备份重放回去）：
    报"已还原 M 条"，用户才知道备份该不该自己去翻。
    """

    def __init__(
        self,
        *,
        failed: int,
        cleared_rows: int,
        first_error: str,
        card_partial: bool,
        cleared_threads: int = 0,
        backup_paths: tuple[str, ...] = (),
        restored_threads: int = 0,
    ) -> None:
        super().__init__(f"replace 档导入失败 {failed} 条，已整批回滚")
        self.failed = failed
        self.cleared_rows = cleared_rows
        self.first_error = first_error
        self.card_partial = card_partial
        self.cleared_threads = cleared_threads
        self.backup_paths = backup_paths
        self.restored_threads = restored_threads


@dataclass(slots=True)
class ImportOutcome:
    """一次 import 落库的结果（路由只负责把它序列化成响应，不参与判断）。"""

    written: dict[str, int]
    skipped: dict[str, int]
    errors: list[dict[str, str]]
    cleared: dict[str, int]
    backed_up: dict[str, int]

    def as_dict(self) -> dict[str, Any]:
        return {
            "written": self.written,
            "skipped": self.skipped,
            "errors": self.errors,
            "cleared": self.cleared,
        }


def _backup_dir() -> Path:
    from rolecard_agent.base.paths import user_data_root

    return user_data_root() / RETENTION_BACKUP_DIRNAME / "sync"


def _display_path(path: Path) -> str:
    """备份目录相对**数据根**的写法（报给人看的那一种；拿不到相对关系就退回绝对路径）。"""
    from rolecard_agent.base.paths import user_data_root

    try:
        return path.relative_to(user_data_root()).as_posix()
    except ValueError:
        return path.as_posix()


def _paths_of(dumped: dict[str, int], stamp: str) -> list[Path]:
    """这一趟**真落了盘**的那些备份文件（行数为 0 的表不碰文件系统，所以不在里面）。"""
    return [_backup_dir() / f"{table}-{stamp}.jsonl" for table, n in dumped.items() if n]


def _shown(paths: list[Path]) -> tuple[str, ...]:
    """报给人看的路径（相对数据根）—— 服务层的路径是绝对路径，路由不该自己算一次。"""
    return tuple(_display_path(p) for p in paths)


def dump_before_clear(
    conn: SqlConnection, *, user_id: str, kinds: list[str], stamp: str | None = None
) -> dict[str, int]:
    """整份替换清空**之前**，把将要被删的行先落成 JSONL，返回每张表的行数。

    会话的正文在 langgraph 的检查点表里（blob），载体行 `session_thread` 只是元数据 ——
    两样都要备份，缺一样就还原不出那条对话。检查点的 blob 是 msgpack，由
    `storage.db._json_cell` 走 base64 无损落盘，配着同目录的 `session_thread` 行足以人工重放。

    `stamp` 由调用方**一次算好**传进来（与 `delete_thread_everywhere` 同一口径）：失败
    补偿要按这个时刻把这一趟的备份文件找回来（`_paths_of`），而一次替换会写好几张表 ——
    各表自己取 now 会写出几个不同前缀的文件，补偿时只能靠猜哪些是同一次清空的。

    返回的形状是"表名 → 行数"，**不含**路径：失败的补偿要的是路径，路由要的是路径，
    而这里多塞一个键就会让按表名读数的调用方当场 KeyError（同
    `delete_thread_everywhere` 的理由）。路径由 `stamp` 现推（`_paths_of`）。
    """
    backup_dir = _backup_dir()
    stamp = stamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    dumped: dict[str, int] = {}
    for kind in kinds:
        table = KIND_TABLE.get(kind)
        if table is None:
            continue
        rows = sync_rows.rows_for_user(conn, table, user_id)
        dumped[table] = dump_rows_to_jsonl(backup_dir / f"{table}-{stamp}.jsonl", rows)
    if sync_lib.KIND_THREAD in kinds:
        # 会话族的行按 thread_id 归（那几张表不认 user_id，所以先从 session_thread 换一道）。
        # **名单与级联删共用同一份现数的**（`thread_id_carriers`）：从前这里抄着两张检查点表，
        # 而删侧数的是库的形状 —— 于是 `command_approval` 这种"带 thread_id、但没人会想起
        # 要抄进备份清单"的表被删掉而不备份。抄的那份迟早漏，数的这份不会（2026-10-04
        # 快照对盘会话备份那一格时量出并立案）。
        tids = sync_rows.thread_ids_for_user(conn, user_id)
        for table in thread_id_carriers(conn):
            rows = sync_rows.rows_for_threads(conn, table, tids)
            dumped[table] = dump_rows_to_jsonl(backup_dir / f"{table}-{stamp}.jsonl", rows)
    trim_backups(backup_dir, keep=SYNC_BACKUP_KEEP)
    return dumped


def clear_rows_for_replace(
    conn: SqlConnection, *, user_id: str, kinds: list[str]
) -> dict[str, int]:
    """card/memory/reachout 三类的清空，**不 commit** —— 与后面的导入同一个事务。

    这三类是纯 DB 行，所以清空与导入能共事务：导入有任何一条失败就整批回滚、什么都没动。
    thread 类涉及检查点/图侧删除，事务罩不住，留在 `clear_threads_for_replace` 里先清、
    由删前备份兜底。card 的写入器（`RoleCards`）内部自 commit —— 它的导入一旦成功就落盘、
    回滚收不回来，这一格由 `ReplaceAborted.card_partial` 如实报出去。

    收口点：本模块 `run_import`（成功统一 commit，导入有失败则 rollback 并抛 `ReplaceAborted`）。
    """
    cleared: dict[str, int] = {}
    for kind in kinds:
        if kind not in DELETABLE_KINDS:
            continue  # thread 走 clear_threads_for_replace 的级联真删，整类 DELETE 会留孤儿
        cleared[kind] = sync_rows.delete_rows_for_user(conn, KIND_TABLE[kind], user_id)
    return cleared


def clear_threads_for_replace(conn: SqlConnection, *, user_id: str, graph: Any) -> dict[str, int]:
    """thread 类的清空：级联**真删**（2026-10-02 拍板）并提交 —— 图侧罩不进事务。

    从前这里用 `update_state(REMOVE_ALL)` 留空壳 + 写死删两张表：`command_approval`
    恰好漏掉（孤儿审批挂在已删会话上），空壳检查点还被修剪器**永留**最新一条。
    锁在级联删外面：在飞轮次不该被从脚下抽走检查点。

    返回的条数是"逐条级联删"与"收尾那条"**两个数相加** —— 只取收尾那一个会恒为 0，
    于是报成"清了 0 条"（`R102-05` 复核当场照出的读数错）。
    """
    removed = 0
    for tid in sync_rows.thread_ids_for_user(conn, user_id):
        if graph is not None:
            with thread_write(tid):
                removed += delete_thread_everywhere(conn, tid)["session_thread"]
    removed += delete_threads_for_user(conn, user_id)
    conn.commit()
    return {sync_lib.KIND_THREAD: removed}


def run_import(
    conn: SqlConnection,
    *,
    user_id: str,
    graph: Any,
    settings: Any,
    items: list[dict[str, Any]],
    clear_kinds: list[str],
) -> ImportOutcome:
    """整份替换 + 写入的**完整一次事务**：备份 → 清 thread → 清行类 → 导入 → 收口。

    协议层的校验（kind 在不在枚举里、有没有 `confirm_replace`、空载荷配清空）在**路由**做，
    这里不重复判 —— 那些是"这个请求成形吗"，不是"这批数据怎么写下去"。

    清空与导入共事务：导入有任何一条失败就 `rollback` 并抛 `ReplaceAborted`。
    2026-12-21（`docs/架构优化评审报告.md` P0-1）起这条链分三种收口，别把它们合成一种：

      * **只有行类清空**（card / memory / reachout）：清空不提交、导入也不提交（会话行
        写入透传 `commit=False`），失败即整批 rollback，本机什么都没动 —— 这一格是真原子。
      * **清了会话**（thread 在 `clear_kinds` 里）：级联删在图侧、`clear_threads_for_replace`
        自己提交，事务罩不住。失败时先 rollback（把行类清空与已导入的条目还原），再把这一趟
        的删前备份**重放回去**（`restore_thread_backup`，同一个事务提交）—— 补偿写回之前
        不许报"什么都没动"。
      * **card 写过**：card 的写入器自提交，任何回滚都收不回它，这一格只能如实点名
        （`ReplaceAborted.card_partial`）。

    400 的判据是"**本趟确实动过东西**且有条目失败"：从前只看"清过行类"，于是
    `clear_kinds=["thread"]` 的失败导入既不回滚、又照常 `commit()`，被报成成功。
    普通 merge / append 导入（`clear_kinds` 为空）**不走这里**：per-item 语义下
    "写进去一半、其余记进 errors"是它的正常形态，必须维持 200 + errors。
    """
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backed_up = (
        dump_before_clear(conn, user_id=user_id, kinds=clear_kinds, stamp=stamp)
        if clear_kinds
        else {}
    )
    cleared_threads: dict[str, int] = {}
    cleared_rows: dict[str, int] = {}
    if clear_kinds:
        # 顺序是判据：thread 先清（图侧、自带 commit），行类后清但不 commit，留给下面的导入共事务。
        if sync_lib.KIND_THREAD in clear_kinds:
            cleared_threads = clear_threads_for_replace(conn, user_id=user_id, graph=graph)
        cleared_rows = clear_rows_for_replace(conn, user_id=user_id, kinds=clear_kinds)

    result = sync_lib.apply_import(
        conn,
        user_id=user_id,
        graph=graph,
        settings=settings,
        items=items,
        commit=False,
    )
    moved = bool(cleared_rows or cleared_threads or result["written"])
    if clear_kinds and moved and result["errors"]:
        conn.rollback()
        restored = 0
        if cleared_threads:
            # 会话已在图侧真删 —— 唯一能做的补偿是把删前备份写回去，写不进也要如实报。
            restored = restore_thread_backup(
                conn, paths=_paths_of(backed_up, stamp), user_id=user_id
            )
            conn.commit()
        raise ReplaceAborted(
            failed=len(result["errors"]),
            cleared_rows=sum(cleared_rows.values()),
            first_error=str(result["errors"][0].get("error", ""))[:120],
            card_partial=sync_lib.KIND_CARD in cleared_rows,
            cleared_threads=sum(cleared_threads.values()),
            backup_paths=_shown(_paths_of(backed_up, stamp)),
            restored_threads=restored,
        )
    conn.commit()
    return ImportOutcome(
        written=result["written"],
        skipped=result["skipped"],
        errors=result["errors"],
        cleared={**cleared_rows, **cleared_threads},
        backed_up=backed_up,
    )


#: 幂等键 `request_id` 的长度上限（路由三个发起端点的 pydantic 上限就是它）。
#: `_push` 转发给对面的派生 id 会加 ":apply" / ":reconcile-push" 后缀（最长 15 个字符），
#: 所以接收侧 `ImportBody` 的上限放到 `REQUEST_ID_MAX + 16`。
REQUEST_ID_MAX = 64


def replay_result(conn: SqlConnection, *, user_id: str, request_id: str) -> dict[str, Any] | None:
    """同一身份用同一个 `request_id` 重放时，首次那次的响应原样奉还（不再写第二遍）。

    只读。首次请求完成并 `remember_result` 之后才查得到；空 id 恒回 None（= 不做幂等）。
    """
    return sync_requests.saved_result(conn, user_id=user_id, request_id=request_id)


def remember_result(
    conn: SqlConnection, *, user_id: str, request_id: str, result: dict[str, Any]
) -> None:
    """把本次响应记进 `sync_request` 并当场提交 —— 之后的同 id 重放由 `replay_result` 接住。

    只在成功的响应上调用（含 `partial: true`）；异常路径不记，同一个 id 可以重试。
    """
    sync_requests.remember_result(conn, user_id=user_id, request_id=request_id, result=result)
