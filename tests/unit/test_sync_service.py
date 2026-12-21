"""`features/sync_service.py` 的形状（2026-10-04 service 收口第一步的回归钉子）。

这批用例存在的理由不是"覆盖率"，而是**这条链的两条判据必须被钉住**，否则下一次有人
"顺手简化"就会把它们拆掉，而拆掉的后果只在真机上以"数据没了"的形式出现：

  1. 先落盘、再删（备份里必须找得回将被删的行，含 blob 的无损还原）；
  2. 清空与导入共一个事务（导入有失败 ⇒ 清掉的行随 rollback 还原；会话那半在图侧、
     罩不进事务，由删前备份**补偿写回**，备份读得回、也写得回去）。从前这一条写的是
     "清掉的行全部还原" —— 那句话在 thread-only 的失败导入上是假的（2026-12-21，
     `docs/架构优化评审报告.md` P0-1），所以用例钉的是三种收口各自的真话。

另外钉一件事：**这条链可以被非 HTTP 宿主复用** —— 建一个连接直接调服务，不起 app、
不造 TestClient。这正是它从前住在 `api/routers/sync.py` 时做不到的事，也是收口的目的
（桌宠壳与 `scripts/` 的取证脚本是同一条诉求）。
"""

from __future__ import annotations

import ast
import base64
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from rolecard_agent.base.identity import DEFAULT_TENANT_ID, DEFAULT_USER_ID
from rolecard_agent.core.storage.checkpointer import make_checkpointer
from rolecard_agent.features import sync_service
from rolecard_agent.storage.db import bootstrap, connect

KINDS = ("card", "memory", "reachout", "thread")


@pytest.fixture
def conn(tmp_path: Path):
    c = connect(tmp_path / "app.db")
    bootstrap(c, enabled_domains=())
    # 检查点两张表由 `SqliteSaver.setup()` 建（不在 schema.sql 里），而备份要读得到它们 ——
    # 用真路径建，别在测试里手搓一份表结构（那就是第二个事实面，列名一改测试先骗自己）。
    make_checkpointer(c)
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


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把数据根指到 tmp：备份落在 `<数据根>/retention-backups/sync/`，不许写进仓库 data/。"""
    root = tmp_path / "data-root"
    monkeypatch.setenv("DATA_ROOT", str(root))
    return root


def _seed_memory(conn: sqlite3.Connection, uid: str, text: str) -> None:
    conn.execute(
        "INSERT INTO role_memory_item (role_id, user_id, uid, text) VALUES ('', ?, ?, ?)",
        (DEFAULT_USER_ID, uid, text),
    )
    conn.commit()


def _count(conn: sqlite3.Connection, table: str, **where: str) -> int:
    col, val = next(iter(where.items()))
    return int(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {col} = ?", (val,)).fetchone()[0])  # noqa: E501


# ---------------------------------------------------------------- 备份那一半


def test_rows_are_dumped_before_they_are_cleared(conn: sqlite3.Connection, data_root: Path) -> None:
    """删前备份里有那一行原文；顺序是判据：**备份写完才允许删**。"""
    _seed_memory(conn, "uid-doomed", "这句要被整份替换清掉")

    dumped = sync_service.dump_before_clear(conn, user_id=DEFAULT_USER_ID, kinds=["memory"])
    assert dumped["role_memory_item"] == 1

    files = list((data_root / "retention-backups" / "sync").glob("role_memory_item-*.jsonl"))
    assert files, "备份文件没落盘 —— '有备份'这件事必须有痕迹，静默写一份等于没有"
    assert "这句要被整份替换清掉" in files[0].read_text(encoding="utf-8")


def test_checkpoint_blob_survives_the_backup_roundtrip(
    conn: sqlite3.Connection, data_root: Path
) -> None:
    """检查点 blob 是 msgpack 字节：备份必须**无损**（base64），不许 `str()` 成一串 repr。

    这一条钉的是合并两份 JSONL 落盘实现时选的那一版语义：从前 retention 那份用
    `default=str`，对没有 bytes 列的三张表没问题，而**需要无损的恰好是检查点这一族**。
    写成 repr 的备份在重放时还原不出原来那 40 个字节，等于白备份。
    """
    payload = bytes(range(256))  # 含 NUL 与全部不可打印字节：`str()` 一定走样
    conn.execute(
        "INSERT INTO session_thread (thread_id, user_id, current_role_id, tool_epoch) "
        "VALUES ('s_blob', ?, 'girl', 1)",
        (DEFAULT_USER_ID,),
    )
    conn.execute(
        "INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id, type, checkpoint,"
        " metadata) VALUES ('s_blob', '', 'ck1', 'msgpack', ?, x'00')",
        (payload,),
    )
    conn.commit()

    dumped = sync_service.dump_before_clear(conn, user_id=DEFAULT_USER_ID, kinds=["thread"])
    assert dumped["checkpoints"] == 1

    files = list((data_root / "retention-backups" / "sync").glob("checkpoints-*.jsonl"))
    record = json.loads(files[0].read_text(encoding="utf-8").splitlines()[0])
    cell = record["checkpoint"]  # langgraph 那列就叫 checkpoint（msgpack 字节）
    assert isinstance(cell, dict) and "__base64__" in cell, f"blob 没走无损编码：{cell!r}"
    assert base64.b64decode(cell["__base64__"]) == payload, "还原出来的字节必须逐字等于原值"


def test_clearing_is_a_single_transaction_with_the_import(
    conn: sqlite3.Connection, data_root: Path
) -> None:
    """清空不自己 commit：调用方（`run_import`）能连导入一起回滚 —— "清了不导"的唯一解。"""
    _seed_memory(conn, "uid-1", "一条")
    cleared = sync_service.clear_rows_for_replace(conn, user_id=DEFAULT_USER_ID, kinds=["memory"])
    assert cleared == {"memory": 1}
    assert conn.in_transaction, "行类清空必须还挂在事务里，否则回滚收不回来"
    conn.rollback()
    assert _count(conn, "role_memory_item", uid="uid-1") == 1, "回滚应当把清掉的行还原"


def test_thread_backup_covers_both_checkpoint_tables(
    conn: sqlite3.Connection, data_root: Path
) -> None:
    """会话正文住在 `checkpoints` / `writes` 两张表里：只备份载体行 = 还原不出那条评论。"""
    conn.execute(
        "INSERT INTO session_thread (thread_id, user_id, current_role_id, tool_epoch) "
        "VALUES ('s_two', ?, 'girl', 1)",
        (DEFAULT_USER_ID,),
    )
    conn.execute(
        "INSERT INTO writes (thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel,"
        " type, value) VALUES ('s_two', '', 'ck1', 't1', 0, 'messages', 'msgpack', X'0102')"
    )
    conn.commit()

    dumped = sync_service.dump_before_clear(conn, user_id=DEFAULT_USER_ID, kinds=["thread"])
    assert dumped["session_thread"] == 1
    assert dumped["writes"] == 1, "writes 表漏备份 ⇒ 那条会话即使重放也少一半内容"
    assert dumped["checkpoints"] == 0, "空结果不该落文件（0 行 = 连目录都不碰）"


def test_every_table_the_cascade_deletes_must_have_been_back_upped(
    conn: sqlite3.Connection, data_root: Path
) -> None:
    """级联删**动过的每一张表**，备份里都得有 —— 两份名单必须是同一份（对盘量出的缺口）。

    这条刻意不点名 `command_approval`：判据写成"塞过行的载体表，删之前都落了文件"，
    所以将来再多一张带 `thread_id` 的表照样会被它抓住（当初立"现数名单"就是为了这个）。
    备份用静态两张检查点表、删除用现数名单那一阵，审批行就是"被删了但没人备份"，
    而这条会红 —— 症状不是报错，是"整份替换之后找不回那条待批审批"。
    """
    from rolecard_agent.storage.threads import thread_id_carriers

    conn.execute(
        "INSERT INTO session_thread (thread_id, user_id, current_role_id, tool_epoch) "
        "VALUES ('s_engi', ?, 'girl', 1)",
        (DEFAULT_USER_ID,),
    )
    conn.execute(
        "INSERT INTO command_approval (command, thread_id, role_id, status) "
        "VALUES ('ls -l', 's_engi', 'girl', 'pending')"
    )
    conn.commit()

    seeded_carriers = [t for t in thread_id_carriers(conn) if _count_by_thread(conn, t, "s_engi")]
    assert "command_approval" in seeded_carriers, "名单没数到审批表，这条会在空转"

    dumped = sync_service.dump_before_clear(conn, user_id=DEFAULT_USER_ID, kinds=["thread"])
    backup_dir = data_root / "retention-backups" / "sync"
    for table in seeded_carriers:
        assert dumped.get(table, 0) >= 1, f"{table} 会被级联删掉，备份里却什么都没有：{dumped}"
        files = list(backup_dir.glob(f"{table}-*.jsonl"))
        assert files, f"{table} 的备份没落盘"
    approval_backup = next(backup_dir.glob("command_approval-*.jsonl"))
    assert "ls -l" in approval_backup.read_text(encoding="utf-8")


def _count_by_thread(conn: sqlite3.Connection, table: str, tid: str) -> int:
    row = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE thread_id = ?", (tid,)).fetchone()
    return int(row[0])


def test_backup_files_are_trimmed_per_table(
    conn: sqlite3.Connection, data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """每表各留 N 份：裁的是**本表**的份数，不能让一个表的备份把另一个表的饿死。"""
    monkeypatch.setattr(sync_service, "SYNC_BACKUP_KEEP", 2)
    backup_dir = data_root / "retention-backups" / "sync"
    backup_dir.mkdir(parents=True)
    for n in range(3):
        (backup_dir / f"role_memory_item-2026010{n}-000000.jsonl").write_text(
            "{}\n", encoding="utf-8"
        )
    (backup_dir / "role_card-20260101-000000.jsonl").write_text("{}\n", encoding="utf-8")

    _seed_memory(conn, "uid-x", "删我")
    sync_service.dump_before_clear(conn, user_id=DEFAULT_USER_ID, kinds=["memory"])

    assert (backup_dir / "role_card-20260101-000000.jsonl").exists(), (
        "另一张表的旧备份被误删：裁必须按表分组"
    )
    survivors = sorted(f.name for f in backup_dir.glob("role_memory_item-*.jsonl"))
    # 三份旧的 + 本轮这一份 = 四份，裁到 keep=2。本轮那份**必须**活着：从前出过一次
    # "备份写完了、紧接着被同一趟裁掉，剩下两份早到没法用"的事故，所以这条断言的
    # 重点不是"等于 2"，是"最新的这一份在幸存者里"。
    assert len(survivors) == 2, survivors
    assert survivors[-1] > "role_memory_item-20260102-000000.jsonl", (
        f"裁完留下的不是最新的两份：{survivors}"
    )
    assert "role_memory_item-20260102-000000.jsonl" in survivors, survivors


def test_clear_threads_sums_both_delete_paths(conn: sqlite3.Connection, data_root: Path) -> None:
    """真删逐条 + 收尾那条**相加**才是条数；只取收尾那个数会恒报 0（`R102-05` 的读数错）。"""
    for tid in ("s_x", "s_y", "s_z"):
        conn.execute(
            "INSERT INTO session_thread (thread_id, user_id, current_role_id, tool_epoch)"
            " VALUES (?, ?, 'girl', 1)",
            (tid, DEFAULT_USER_ID),
        )
    conn.commit()

    class _FakeGraph:
        """级联删那条路要求拿得到检查点；这里只验**计数口径**，不跑真图。"""

    cleared = sync_service.clear_threads_for_replace(
        conn, user_id=DEFAULT_USER_ID, graph=_FakeGraph()
    )
    assert cleared == {"thread": 3}
    assert _count(conn, "session_thread", thread_id="s_x") == 0


def test_service_runs_without_http_for_non_http_hosts(
    conn: sqlite3.Connection, data_root: Path
) -> None:
    """收口的目的：不起 app、不造 TestClient 也能跑这条链（桌宠壳与脚本复用同一段代码）。"""
    assert "api" not in _imported_packages(sync_service), (
        "service 反向依赖 HTTP 层，非 HTTP 宿主就 import 不动它"
    )
    _seed_memory(conn, "uid-quiet", "脚本里也能清")
    cleared = sync_service.clear_rows_for_replace(conn, user_id=DEFAULT_USER_ID, kinds=["memory"])
    assert cleared == {"memory": 1}


def _imported_thread(tid: str) -> dict[str, Any]:
    return {
        "kind": "thread",
        "ident": tid,
        "payload": {
            "thread_id": tid,
            "title": "对岸推来的",
            "messages": [{"role": "user", "text": "你好"}, {"role": "assistant", "text": "在的"}],
        },
    }


class _NoGraph:
    """级联删那条路只要求 `graph is not None`；本组用例验的是**行**的回滚与补偿，不跑图。"""


class _RecordingGraph:
    """检查点那一侧的**记录桩**：只记下被调用过，不碰库、不提交。

    它不是 saver（真 saver 每次写都自己 commit，那一格由删前备份 + 失败补偿兜底，
    见 `run_import` 的 docstring）。这条用例要验的是"会话**行**没有自提交"，桩若也提交
    就会把行一起带进去 —— 那就测不出想测的东西。
    """

    def __init__(self) -> None:
        self.calls: list[Any] = []

    def update_state(self, config: Any, values: Any) -> None:
        self.calls.append(config)


def test_thread_only_replace_failure_raises_and_restores_from_backup(
    conn: sqlite3.Connection, data_root: Path
) -> None:
    """`clear_kinds=["thread"]` + 必失败条目：从前判据漏掉这一格，报成成功（P0-1）。

    现在必须抛 `ReplaceAborted`，并且会话（含检查点 blob）从删前备份**逐字写回** ——
    这是"报了错，本机也确实回到了原样"的那一半；只改判据不改补偿，就只是把
    "清了不导"换成"报错了但其实清了"。
    """
    payload = bytes(range(256))
    conn.execute(
        "INSERT INTO session_thread (thread_id, user_id, current_role_id, tool_epoch) "
        "VALUES ('s_keep', ?, 'girl', 1)",
        (DEFAULT_USER_ID,),
    )
    conn.execute(
        "INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id, type, checkpoint,"
        " metadata) VALUES ('s_keep', '', 'ck1', 'msgpack', ?, x'00')",
        (payload,),
    )
    conn.execute(
        "INSERT OR IGNORE INTO app_user (user_id, tenant_id, display_name) "
        "VALUES ('other', 'local', '别人')"
    )
    conn.execute(
        "INSERT INTO session_thread (thread_id, user_id, current_role_id) "
        "VALUES ('s_foreign', 'other', 'girl')"
    )
    conn.commit()

    with pytest.raises(sync_service.ReplaceAborted) as excinfo:
        sync_service.run_import(
            conn,
            user_id=DEFAULT_USER_ID,
            graph=_NoGraph(),
            settings=None,
            items=[_imported_thread("s_foreign")],
            clear_kinds=["thread"],
        )
    exc = excinfo.value
    assert exc.cleared_threads == 1, "清掉的那条会话数必须报出去"
    assert exc.restored_threads == 1, "删前备份必须被重放回去"
    assert exc.backup_paths, "400 要说出口的备份路径不能是空的"
    assert all(p.endswith(".jsonl") for p in exc.backup_paths), exc.backup_paths
    assert all("retention-backups" in p for p in exc.backup_paths), exc.backup_paths

    back = conn.execute(
        "SELECT user_id, current_role_id FROM session_thread WHERE thread_id = 's_keep'"
    ).fetchone()
    assert (
        back is not None
        and back["user_id"] == DEFAULT_USER_ID
        and back["current_role_id"] == ("girl")
    ), "会话载体行没有从备份写回来"
    blob = conn.execute("SELECT checkpoint FROM checkpoints WHERE thread_id = 's_keep'").fetchone()
    assert blob is not None and bytes(blob[0]) == payload, (
        "检查点 blob 没有逐字写回（base64 解码那半断了，备份读得回、写不回去）"
    )


def test_imported_thread_rows_do_not_commit_when_the_caller_owns_the_txn(
    conn: sqlite3.Connection, data_root: Path
) -> None:
    """`apply_import(commit=False)` 的契约：会话行写入不许自己提交（P0-1）。

    从前 `insert_imported_thread` / `update_imported_thread` 各自在末尾 commit，于是
    会话行在导入进行到一半时就落了盘 —— 后面 `run_import` 就算 rollback 也收不回来。
    这里钉两件事：插入不提交；更新命中 0 行时返回 False（而不是静默报 updated）。
    """
    from rolecard_agent.features import sync as sync_lib

    out = sync_lib.apply_import(
        conn,
        user_id=DEFAULT_USER_ID,
        graph=_RecordingGraph(),
        settings=None,
        items=[_imported_thread("s_new")],
        commit=False,
    )
    assert out["written"].get("thread") == 1, out
    assert conn.in_transaction, "会话行写入自己提交了 —— 清空与导入就不再是同一个事务"
    conn.rollback()
    assert _count(conn, "session_thread", thread_id="s_new") == 0, "回滚应当把它撤掉"

    conn.execute(
        "INSERT INTO session_thread (thread_id, user_id, current_role_id, tool_epoch) "
        "VALUES ('s_mine', ?, 'girl', 1)",
        (DEFAULT_USER_ID,),
    )
    conn.commit()
    from rolecard_agent.storage.threads import update_imported_thread

    assert (
        update_imported_thread(
            conn, thread_id="s_mine", user_id="someone-else", payload={}, commit=False
        )
        is False
    ), "归属不匹配的 UPDATE 命中 0 行，必须如实交回 False"
    conn.rollback()
    assert (
        update_imported_thread(
            conn, thread_id="s_mine", user_id=DEFAULT_USER_ID, payload={"title": "新标题"}
        )
        is True
    )
    assert _count(conn, "session_thread", thread_id="s_mine") == 1


def test_thread_metadata_and_checkpoints_come_from_one_source(
    conn: sqlite3.Connection, data_root: Path
) -> None:
    """判归属、写会话行、换检查点必须在**同一个临界区**（报告 P0-2）。

    从前只有 `update_state` 在锁里，判归属与写会话行在锁外 —— 存在这个窗口：
    判归属读到"这一行是我的"，主线程改成别人，导入方醒来后覆盖检查点。
    同一 `thread_id` 的元数据与消息就可能来自两个不同来源。

    构造：主线程持锁 → 导入方卡在锁上 → 主线程改归属为 `thief` → 放锁。
    导入方醒来后必须读到 `thief`、报 `foreign`，`graph.calls` 为空。

    局限（如实写）：这条用例无法通过外部并发稳定区分"锁包 SELECT+INSERT"与
    "锁只包 update_state" 两种代码形状 —— 导入方在锁外读到 `thief` 后，两种形状
    都报 `foreign`。真正的旧 bug 要求 SELECT 在归属改变前执行、写入在改变后执行，
    这个时序无法用外部线程插入精确复现。所以这条用例守的是**新语义**（归属变更后
    检查点一个字节都不动），不是"能捕获回退到旧锁形状"。那条锁形状本身由代码审阅
    和 `update_imported_thread` 的 `rowcount` 判据兜底。
    """
    import threading
    import time

    from rolecard_agent.core.common.thread_locks import thread_write
    from rolecard_agent.features import sync as sync_lib

    tid = "s_race"
    conn.execute(
        "INSERT INTO session_thread (thread_id, user_id, current_role_id, tool_epoch) "
        "VALUES (?, ?, 'girl', 1)",
        (tid, DEFAULT_USER_ID),
    )
    conn.execute(
        "INSERT OR IGNORE INTO app_user (user_id, tenant_id, display_name) "
        "VALUES ('thief', 'local', '抢走的那个')"
    )
    conn.commit()

    graph = _RecordingGraph()
    out: dict[str, Any] = {}

    def _importer() -> None:
        out["result"] = sync_lib.apply_import(
            conn,
            user_id=DEFAULT_USER_ID,
            graph=graph,
            settings=None,
            items=[_imported_thread(tid)],
        )

    with thread_write(tid):
        worker = threading.Thread(target=_importer)
        worker.start()
        time.sleep(0.2)
        assert worker.is_alive(), "导入方没在等锁 —— 这个窗口没造出来，用例在空转"
        conn.execute("UPDATE session_thread SET user_id = 'thief' WHERE thread_id = ?", (tid,))
        conn.commit()
    worker.join(timeout=10)
    assert not worker.is_alive(), "导入方没能在放锁之后跑完"

    result = out["result"]
    assert result["written"].get("thread", 0) == 0, f"别人的会话被当成自己的导入了：{result}"
    assert result["errors"] and result["errors"][0]["error"] == "这条身份已经属于别人", result
    assert graph.calls == [], "归属已不归我，检查点却仍被整段覆盖了（元数据与消息来自两个来源）"
    owner = conn.execute(
        "SELECT user_id FROM session_thread WHERE thread_id = ?", (tid,)
    ).fetchone()
    assert owner is not None and owner["user_id"] == "thief", "别人的会话行被改写了"


def _imported_packages(module: Any) -> set[str]:
    """这个模块 import 到的 `rolecard_agent.<pkg>` 里的那些 `<pkg>`。"""
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            names = [node.module or ""]
        for name in names:
            if name.startswith("rolecard_agent."):
                found.add(name[len("rolecard_agent.") :].split(".")[0])
    return found
