"""并发决定同一条待批 —— `R102-01` 的那次"读—判—写"。

契约写在 `api/routers/approvals.py:4`：**approve = 后台执行一次**。而从前 `decide` 是
"SELECT status 判 pending → UPDATE ... WHERE id = ?"，两个读者可以同时读到 pending、
同时持有同一枚令牌（令牌在**决定之后**才清 NULL），于是两发都过校验、都回 200，
而路由按"每个 200 提交一次执行"办事 ⇒ 那条命令真跑两遍（删档、发消息、跑脚本都是两遍）。

这里把那条交错做成**确定性的**：`_check_token` 是写之前的最后一步，用一道 barrier 让
N 个线程全部走到那一步、再同时放行 —— 不靠睡眠时长撞运气。每个线程各开一条自己的连接
（生产形态就是 `ThreadLocalConnection`：一条连接一个线程），谁也不借谁的句柄。

不 spawn 子进程：执行本体在 `test_run_command.py`，这里只数"谁赢"，因为
**赢几个 = 路由提交几次执行 = 那条命令跑几遍**。
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from rolecard_agent.core.common.approvals import (
    ApprovalAlreadyDecided,
    ApprovalService,
)
from rolecard_agent.core.storage.migrations import MIGRATION_PLAN, dedupe_pending_approvals
from rolecard_agent.storage.db import bootstrap, connect

THREADS = 4


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "app.db"
    conn = connect(path)
    bootstrap(conn, enabled_domains=())
    conn.commit()
    conn.close()
    return path


def _submit_one(path: Path) -> dict[str, Any]:
    conn = connect(path)
    try:
        return ApprovalService(conn).submit(
            "python drop_tables.py", cwd="/task", role_id="r1", role_name="医生"
        )
    finally:
        conn.close()


def _decide_gated(
    path: Path,
    approval_id: int,
    decision: str,
    token: str,
    threads: int,
    monkeypatch: pytest.MonkeyPatch,
) -> list[str]:
    """`threads` 个线程同时决定同一条：每个都走到"写完就放行"那道门，然后一起冲出去。"""
    barrier = threading.Barrier(threads)
    original = ApprovalService._check_token

    def gated(approval: int, expected: str | None, given: str | None, age: float) -> None:
        original(approval, expected, given, age)
        barrier.wait(timeout=15)

    monkeypatch.setattr(ApprovalService, "_check_token", staticmethod(gated))

    results: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        conn = connect(path)
        try:
            ApprovalService(conn).decide(approval_id, decision, token=token)
            tag = "ok"
        except ApprovalAlreadyDecided:
            tag = "lost"
        except BaseException as exc:  # noqa: BLE001 - 别的失败形态必须如实进结果，不许静默
            tag = f"other:{type(exc).__name__}"
        finally:
            conn.close()
        with lock:
            results.append(tag)

    group = [threading.Thread(target=worker) for _ in range(threads)]
    for t in group:
        t.start()
    for t in group:
        t.join(timeout=30)
    return results


def _status(path: Path, approval_id: int) -> tuple[str, Any]:
    conn = connect(path)
    try:
        row = conn.execute(
            "SELECT status, decide_token FROM command_approval WHERE id = ?", (approval_id,)
        ).fetchone()
    finally:
        conn.close()
    return str(row["status"]), row["decide_token"]


def test_four_concurrent_approves_admit_exactly_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _db(tmp_path)
    row = _submit_one(path)
    results = _decide_gated(
        path, int(row["id"]), "approve", str(row["decide_token"]), THREADS, monkeypatch
    )

    assert not [r for r in results if r.startswith("other:")], f"有线程抛了别的错：{results}"
    assert results.count("ok") == 1, (
        f"同一条待批被 {results.count('ok')} 发并发批准接受 —— 每一发都会让路由"
        f"提交一次真执行（读—判—写没有做成一步）：{results}"
    )
    assert results.count("lost") == THREADS - 1, results
    status, token = _status(path, int(row["id"]))
    assert status == "approved", status
    assert token is None, f"决定之后令牌必须清掉，否则同一枚凭据还能再用：{token}"


def test_approve_and_reject_racing_leave_one_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """批准与拒绝同时到：只能有一个兑现。

    这一对比"两发批准"更疼：她点的是「拒绝」，而另一处（第二个页签、第二次点击）同一秒
    点了「批准」——两个都算数的话，被拒的那条命令照样跑了。
    """
    path = _db(tmp_path)
    row = _submit_one(path)
    token = str(row["decide_token"])
    approval_id = int(row["id"])

    barrier = threading.Barrier(2)
    original = ApprovalService._check_token

    def gated(approval: int, expected: str | None, given: str | None, age: float) -> None:
        original(approval, expected, given, age)
        barrier.wait(timeout=15)

    monkeypatch.setattr(ApprovalService, "_check_token", staticmethod(gated))
    outcomes: list[str] = []

    def worker(decision: str) -> None:
        conn = connect(path)
        try:
            ApprovalService(conn).decide(approval_id, decision, token=token)
            tag = decision
        except ApprovalAlreadyDecided:
            tag = "lost"
        finally:
            conn.close()
        outcomes.append(tag)

    group = [threading.Thread(target=worker, args=(d,)) for d in ("approve", "reject")]
    for t in group:
        t.start()
    for t in group:
        t.join(timeout=30)

    assert outcomes.count("lost") == 1, f"两发都算数了：{outcomes}"
    winner = [o for o in outcomes if o != "lost"]
    assert winner in (["approve"], ["reject"]), outcomes
    expected = "approved" if winner == ["approve"] else "rejected"
    assert _status(path, approval_id)[0] == expected, (winner, _status(path, approval_id))


def test_a_cas_loser_does_not_leave_the_database_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """输在 CAS 上的那一发**不许把写锁留在库里**（修 `R102-01` 时自己长出来的坑）。

    `UPDATE ... WHERE status='pending'` 即使改到 0 行，也已经把那条连接推进了一个写事务
    （SQLite 在写语句前隐式 BEGIN；实测 `in_transaction=True`，而第二条连接连
    `PRAGMA journal_mode` 都会 `database is locked`）。输家走的是抛异常那一路、不会
    `commit()` —— 线程池里的线程不死、那条连接也不死（库代际送不进池线程 = `R102-03`），
    这把 RESERVED 锁就没有来路可解：本轮修完并发批准之后，探针正是这么在第 3 轮卡住的。

    所以这里让赢家与输家**都从 barrier 一起冲出去**（输家必须真的输在 CAS 上，
    而不是在读侧就被挡回来），并且**故意不关**那些连接 —— `close()` 会隐式回滚，
    把这个坑抹平，测出来的是假的。
    """
    path = _db(tmp_path)
    row = _submit_one(path)
    approval_id, token = int(row["id"]), str(row["decide_token"])

    barrier = threading.Barrier(2)
    original = ApprovalService._check_token

    def gated(approval: int, expected: str | None, given: str | None, age: float) -> None:
        original(approval, expected, given, age)
        barrier.wait(timeout=15)

    monkeypatch.setattr(ApprovalService, "_check_token", staticmethod(gated))

    outcomes: list[str] = []
    leaked: list[Any] = []  # 故意留着不关
    lock = threading.Lock()

    def worker(decision: str) -> None:
        conn = connect(path)
        with lock:
            leaked.append(conn)
        try:
            ApprovalService(conn).decide(approval_id, decision, token=token)
            tag = "ok"
        except ApprovalAlreadyDecided:
            tag = "lost"
        except BaseException as exc:  # noqa: BLE001
            tag = f"other:{type(exc).__name__}"
        with lock:
            outcomes.append(tag)

    group = [threading.Thread(target=worker, args=(d,)) for d in ("approve", "reject")]
    for th in group:
        th.start()
    for th in group:
        th.join(timeout=30)

    assert outcomes.count("lost") == 1, f"这一趟没有输在 CAS 上的那一发：{outcomes}"

    # 第三者必须写得动：写锁不该因为"有人来晚了"而被留在库里
    checker = connect(path)
    try:
        checker.execute(
            "UPDATE command_approval SET result_json = ? WHERE id = ?",
            ('{"probe": true}', approval_id),
        )
        checker.commit()
    finally:
        checker.close()
    for conn in leaked:
        conn.close()


def test_concurrent_submit_creates_exactly_one_pending(tmp_path: Path) -> None:
    """`R102-52`：submit 的"读—判—写"在并发下不是原子的 —— 两个轮次双双读到 None、
    双双 INSERT 会造出两条 pending，被批两次 = 同一命令真跑两遍（R102-01 的 CAS 只守
    单行，守不住两行）。幂等下沉到库之后：pending 恒 ≤1，所有调用方拿到同一条。
    变异：摘掉 schema.sql 里的部分唯一索引 ⇒ 本条红（pending=2+）。
    """
    path = _db(tmp_path)
    barrier = threading.Barrier(THREADS)
    results: list[dict[str, Any]] = []
    errors: list[Exception] = []

    def worker() -> None:
        conn = connect(path)
        try:
            svc = ApprovalService(conn)
            barrier.wait(timeout=15)
            results.append(svc.submit("python dup.py", cwd="/task"))
        except Exception as exc:  # noqa: BLE001 - 收集后统一断言
            errors.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=worker) for _ in range(THREADS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert not errors, errors
    ids = {str(r["id"]) for r in results}
    assert len(ids) == 1, f"并发 submit 拿到了不同的待批行：{ids}"
    conn = connect(path)
    try:
        pending = conn.execute(
            "SELECT COUNT(*) FROM command_approval WHERE status = 'pending'"
        ).fetchone()[0]
        assert pending == 1
    finally:
        conn.close()


def test_dedupe_rescues_legacy_duplicate_pending(tmp_path: Path) -> None:
    """老库已有同命令多条 pending 时，开机先清重再建索引 —— 不许让一份遗留数据把
    开机堵死（R28-15 的同一条死法）。保留最新一条 pending，其余收成 rejected。
    """
    path = tmp_path / "app.db"
    conn = connect(path)
    try:
        bootstrap(conn, enabled_domains=(), plan=MIGRATION_PLAN)
        conn.execute("DROP INDEX IF EXISTS idx_command_approval_one_pending")
        for _ in range(3):
            conn.execute(
                "INSERT INTO command_approval (command, status) VALUES ('python dup.py', 'pending')"
            )
        conn.commit()
        # 再开一次机：清重先跑（计划里的 pre_ddl 步骤），唯一索引才建得起来。
        bootstrap(conn, enabled_domains=(), plan=MIGRATION_PLAN)
        statuses = [
            str(r[0])
            for r in conn.execute("SELECT status FROM command_approval ORDER BY id").fetchall()
        ]
        assert statuses == ["rejected", "rejected", "pending"]
        has_index = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'index' "
            "AND name = 'idx_command_approval_one_pending'"
        ).fetchone()[0]
        assert has_index == 1
    finally:
        conn.close()


def _index_sql(conn: Any) -> str:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?",
        ("idx_command_approval_one_pending",),
    ).fetchone()
    assert row is not None, "待批唯一索引不见了"
    return str(row[0] or "")


# -- 清重函数本身的直接判据（2026-12-27 审计：157 个零直接覆盖的公开函数，先补这条）----
# 上面两条走的是 `bootstrap` 全链路，钉的是"开机不被堵死"；下面直接调函数，钉的是它的
# **分组键**与**幂等** —— 这两条判据的错法都不会让开机失败（索引照样建得起来），
# 只会悄悄收掉一条本该留下的待批，全链路测试看不见。


def _bootstrap_fresh(path: Path) -> Any:
    conn = connect(path)
    bootstrap(conn, enabled_domains=(), plan=MIGRATION_PLAN)
    conn.execute("DROP INDEX IF EXISTS idx_command_approval_one_pending")
    conn.commit()
    return conn


def test_dedupe_keeps_one_pending_per_role_not_one_per_command(tmp_path: Path) -> None:
    """分组键必须是 `(command, COALESCE(role_id, ''))`，**不是** `command` 单列。

    这条是清重函数的核心理由：按 `command` 单独分组会把"两个角色各有一条同命令待批"
    （新索引下完全合法）当成重复，误收掉其中一条 —— 那是**丢一个角色的人工确认**，
    而库里没有第二个地方记得这件事。零改动是它该有的答案：返回 0。
    """
    conn = _bootstrap_fresh(tmp_path / "app.db")
    try:
        for role in ("role_a", "role_b"):
            conn.execute(
                "INSERT INTO command_approval (command, role_id, status) "
                "VALUES ('python same.py', ?, 'pending')",
                (role,),
            )
        conn.commit()

        removed = dedupe_pending_approvals(conn)

        assert removed == 0, "两个角色各一条同命令待批，不是重复"
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM command_approval WHERE status = 'pending'"
            ).fetchone()[0]
            == 2
        )
    finally:
        conn.close()


def test_dedupe_counts_only_the_rows_it_actually_rejects(tmp_path: Path) -> None:
    """返回值 = 收成 rejected 的行数（调用方/审计靠它说"这次清掉了几条"）。

    三条同命令 pending + 一条不同命令 pending ⇒ 只收两条，最后一条留着；
    收掉的那些必须写明理由（`result_json`），否则运维只看到一堆莫名的 rejected。
    """
    conn = _bootstrap_fresh(tmp_path / "app.db")
    try:
        for _ in range(3):
            conn.execute(
                "INSERT INTO command_approval (command, status) VALUES ('python dup.py', 'pending')"
            )
        conn.execute(
            "INSERT INTO command_approval (command, status) VALUES ('python other.py', 'pending')"
        )
        conn.commit()

        removed = dedupe_pending_approvals(conn)

        assert removed == 2
        rows = conn.execute(
            "SELECT status, result_json FROM command_approval ORDER BY id"
        ).fetchall()
        assert [str(r[0]) for r in rows] == ["rejected", "rejected", "pending", "pending"]
        assert "并发提交产生的重复待批" in str(rows[0][1])
    finally:
        conn.close()


def test_dedupe_is_idempotent_and_a_noop_on_a_clean_table(tmp_path: Path) -> None:
    """幂等是硬要求：bootstrap 每次开机都跑它。干净的表 ⇒ 0 条、一个字节不动。"""
    conn = _bootstrap_fresh(tmp_path / "app.db")
    try:
        conn.execute("INSERT INTO command_approval (command, status) VALUES ('x', 'pending')")
        conn.commit()
        before = conn.execute("SELECT * FROM command_approval").fetchall()

        assert dedupe_pending_approvals(conn) == 0
        assert dedupe_pending_approvals(conn) == 0  # 连跑两次也一样
        assert conn.execute("SELECT * FROM command_approval").fetchall() == before
    finally:
        conn.close()


def test_dedupe_is_a_noop_when_the_table_does_not_exist_yet() -> None:
    """新库开机时这张表**还没建**（schema DDL 排在 pre_ddl 之后）—— 不许炸。

    这是 `if not exists: return 0` 那一臂存在的理由：判据写在函数里而不是 `Step.check`，
    所以"表不在"必须由它自己接住，否则全新安装的第一次开机就死在迁移第 0 步。
    """
    conn = connect(":memory:")
    try:
        assert dedupe_pending_approvals(conn) == 0
    finally:
        conn.close()


@pytest.mark.parametrize(
    "legacy_sql",
    [
        # 老形态：只按 command（跨角色串用的那版）
        "CREATE UNIQUE INDEX idx_command_approval_one_pending "
        "ON command_approval(command) WHERE status = 'pending'",
        # 中间形态：裸 role_id —— SQLite 把 NULL 当互不相等，无角色行不互斥
        "CREATE UNIQUE INDEX idx_command_approval_one_pending "
        "ON command_approval(command, role_id) WHERE status = 'pending'",
    ],
    ids=["command-only", "bare-role-id"],
)
def test_bootstrap_rebuilds_a_legacy_pending_index(tmp_path: Path, legacy_sql: str) -> None:
    """开机必须把两种老索引都换成 `COALESCE(role_id, '')` 那版。

    `CREATE UNIQUE INDEX IF NOT EXISTS` 看见同名索引就跳过 —— 不先拆，老库永远停在
    "全局一条"（串角色）或"无角色行不互斥"（并发插两条）上，schema.sql 改了也白改。
    """
    path = tmp_path / "app.db"
    conn = connect(path)
    try:
        bootstrap(conn, enabled_domains=(), plan=MIGRATION_PLAN)
        conn.execute("DROP INDEX IF EXISTS idx_command_approval_one_pending")
        conn.execute(legacy_sql)
        conn.commit()
        bootstrap(conn, enabled_domains=(), plan=MIGRATION_PLAN)
        rebuilt = _index_sql(conn).replace(" ", "").lower()
        assert "coalesce(role_id" in rebuilt, rebuilt
        # 拆完之后新索引真的生效：无角色的同命令只许一条 pending
        conn.execute("INSERT INTO command_approval (command, status) VALUES ('x', 'pending')")
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO command_approval (command, status) VALUES ('x', 'pending')")
        conn.rollback()
    finally:
        conn.close()
