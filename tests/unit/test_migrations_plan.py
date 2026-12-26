"""`Step.applies` / `MigrationPlan.run_pre_ddl` / `run_shape` 的直接覆盖。

审计实测：这三条（`core/storage/migrations.py:62/729/732`）在 tests 里**一次都不出现**，
而它们是"哪一步该跑"的唯一尺子 —— 判据写错 = 该跑的步骤被静默跳过（形状永远不迁移，
bootstrap 照常报绿），或不该跑的步骤每次都跑（幂等被打破 = 每次开机都改一次库）。

**为什么必须自己写而不是借 `bootstrap` 的行为**：`bootstrap` 只交出"最终形状对不对"，
一步被跳过的症状与"这一步本来就无需执行"完全同形；判据本身要单独拿尺子量。

`test_db_epoch.py` 的 `test_dedupe_ingestion_removes_duplicates_keeps_latest` 已经立下了
"裸 `sqlite3` + 手写老形态表"的夹具口径，这里沿用（不另起一套），
只在需要真形状时才用 `connect` + `bootstrap`。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from rolecard_agent.core.storage.migrations import (
    MIGRATION_PLAN,
    MigrationPlan,
    Step,
    build_plan,
)
from rolecard_agent.storage.db import bootstrap, connect


def _conn(tmp_path: Path) -> sqlite3.Connection:
    """裸连接（沿用 `test_db_epoch.py` 的口径）：迁移判据只认"库的形状"，不认 pragma。"""
    conn = sqlite3.connect(tmp_path / "legacy.db")
    conn.row_factory = sqlite3.Row
    return conn


# --------------------------------------------------------------- Step.applies


def test_step_without_a_check_always_applies(tmp_path: Path) -> None:
    """`check is None` = "无条件跑"：`None` 是契约的一半（模块文档"两者都必须幂等"）。"""
    step = Step(id="probe.always", run=lambda _c: None)
    conn = _conn(tmp_path)
    try:
        assert step.applies(conn) is True
    finally:
        conn.close()


def test_step_with_a_true_check_applies(tmp_path: Path) -> None:
    seen: list[str] = []

    def _check(c) -> bool:
        seen.append("asked")
        return True

    step = Step(id="probe.true", run=lambda _c: None, check=_check)
    conn = _conn(tmp_path)
    try:
        assert step.applies(conn) is True
        # 判据必须是**问库**得出的（同一份 check 拿到另一份库就该给另一个答案）——
        # 常量 True 那种"判据"在这里会被抓住。
        assert seen == ["asked"], seen
    finally:
        conn.close()


def test_step_with_a_false_check_must_not_apply(tmp_path: Path) -> None:
    """`False` = "这份库已经是新形态，这步跳过" —— 判据存在的全部理由。

    写反/写漏（`return check(conn)` 变成无条件 `True`）的代价：整表重建在**新库**上重跑
    一遍，DROP/RENAME 踩到的每一张表都是一次数据风险。
    """
    step = Step(id="probe.false", run=lambda _c: None, check=lambda _c: False)
    conn = _conn(tmp_path)
    try:
        assert step.applies(conn) is False
    finally:
        conn.close()


def test_applies_reads_the_conn_it_is_given(tmp_path: Path) -> None:
    """判据是**逐库**的：同一份 `Step` 在两个不同形状的库上必须给出不同答案。

    为什么单立一条：把 `applies` 写成常量（"判一次记住"）在一次开机只处理一份库时恰好
    不炸 —— 判据与库无关这件事就没有任何尺子量它。这里让同一条 `Step` 先后问两份库。
    """

    def _model_backend_is_legacy(conn: sqlite3.Connection) -> bool:
        # 与 `_model_backend_is_legacy` 同形：有 `provider_id` = 已搬层的新形状。
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(model_backend)")}
        return bool(cols) and "provider_id" not in cols

    step = Step(id="probe.legacy", run=lambda _c: None, check=_model_backend_is_legacy)
    for name, columns, expected in (
        ("old.db", "a TEXT", True),
        ("new.db", "a TEXT, provider_id TEXT", False),
        # 表根本不存在 = 空集 ⇒ 判据必须沉默（False）：新库首建时这步不许动手。
        ("absent.db", None, False),
    ):
        conn = sqlite3.connect(tmp_path / name)
        conn.row_factory = sqlite3.Row
        try:
            if columns is not None:
                conn.execute(f"CREATE TABLE model_backend ({columns})")
                conn.commit()
            assert step.applies(conn) is expected, name
        finally:
            conn.close()


# --------------------------------------------------------------- MigrationPlan.run_*


def test_run_pre_ddl_runs_only_the_applicable_steps_in_order(tmp_path: Path) -> None:
    """阶段执行器：跳过判据为假的步骤，其余**按注册顺序**跑（顺序是承重的，见模块文档）。"""
    calls: list[str] = []
    plan = MigrationPlan(
        pre_ddl=(
            Step(id="a", run=lambda _c: calls.append("a")),
            Step(id="b", run=lambda _c: calls.append("b"), check=lambda _c: False),
            Step(id="c", run=lambda _c: calls.append("c"), check=lambda _c: True),
        )
    )
    conn = _conn(tmp_path)
    try:
        plan.run_pre_ddl(conn)
    finally:
        conn.close()
    assert calls == ["a", "c"], calls


def test_run_shape_runs_only_the_applicable_steps_in_order(tmp_path: Path) -> None:
    """同一条执行器，另一个阶段 —— 两个阶段各自成序，互不借用对方的元组。

    必须用**两步都适用**的夹具：只有一步适用时，乱序与正序长得一模一样（判据就白写了）。
    """
    calls: list[str] = []
    plan = MigrationPlan(
        shape=(
            Step(id="x", run=lambda _c: calls.append("x"), check=lambda _c: False),
            Step(id="y", run=lambda _c: calls.append("y")),
            Step(id="z", run=lambda _c: calls.append("z"), check=lambda _c: True),
        ),
        pre_ddl=(Step(id="pre", run=lambda _c: calls.append("pre")),),
    )
    conn = _conn(tmp_path)
    try:
        plan.run_shape(conn)
    finally:
        conn.close()
    assert calls == ["y", "z"], calls


def test_empty_phase_is_a_no_op(tmp_path: Path) -> None:
    """空表（默认 `MigrationPlan()`）不是错误：`run_*` 一个步骤都没有也必须静默通过。

    `build_plan(pre_ddl=(), shape=())` 这种"只补列、不搬层"的计划是合法调用 —— 缺了这条，
    空元组在别处的实现（比如先取 `steps[0]`）就会 IndexError，而症状只在"某项目没写
    pre_ddl"时出现。
    """
    conn = _conn(tmp_path)
    try:
        MigrationPlan().run_pre_ddl(conn)
        MigrationPlan().run_shape(conn)
    finally:
        conn.close()


def test_a_step_that_raises_stops_the_phase(tmp_path: Path) -> None:
    """一步抛异常 = 后面的步骤**不执行**（半途死要停在现场，不是带着残缺形状继续跑）。

    `bootstrap` 之后会把 `user_version` 推到新代际，若这里吞掉异常继续跑，留下的正是
    `_check_schema_generation` docstring 点名的"名义代际新、形状还是旧"的假新库。
    """
    calls: list[str] = []

    def _boom(_c) -> None:
        raise RuntimeError("step died")

    plan = MigrationPlan(
        shape=(
            Step(id="boom", run=_boom),
            Step(id="after", run=lambda _c: calls.append("after")),
        )
    )
    conn = _conn(tmp_path)
    try:
        with pytest.raises(RuntimeError, match="step died"):
            plan.run_shape(conn)
    finally:
        conn.close()
    assert calls == [], "异常之后的步骤不许再跑"


def _column_shape(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """当前全部表的列集合（读数：两遍迁移之间不许有任何形状变化）。"""
    return {
        str(r["name"]): [str(c["name"]) for c in conn.execute(f'PRAGMA table_info("{r["name"]}")')]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def test_default_plan_is_idempotent_on_a_real_db(tmp_path: Path) -> None:
    """`MIGRATION_PLAN` 两阶段在**新形状**库上重跑必须零改动（每次开机都会跑一遍）。

    "幂等"在这里的读数：第二次 `run_shape` / `run_pre_ddl` 不抛异常、不改变列集合。
    """
    conn = connect(tmp_path / "app.db")
    try:
        bootstrap(conn, enabled_domains=(), plan=MIGRATION_PLAN)
        before = _column_shape(conn)
        MIGRATION_PLAN.run_shape(conn)
        MIGRATION_PLAN.run_pre_ddl(conn)
        after = _column_shape(conn)
    finally:
        conn.close()
    assert after == before


def test_build_plan_replaces_the_action_but_keeps_its_position() -> None:
    """`build_plan(provider_layers=…)` 只换**动作**，不换位置（位置是承重的）。

    判据：注入的那一步在 `shape` 里的下标与默认计划逐字相同，且它的 `check` 也被原样
    保留（否则"新库不必搬"那条判据会跟着注入一起消失）。
    """
    default_ids = [step.id for step in MIGRATION_PLAN.shape]
    injected = build_plan(provider_layers=lambda _c: 0)
    injected_ids = [step.id for step in injected.shape]
    assert injected_ids == default_ids
    target = "shape.model_backend_provider_layers"
    idx = default_ids.index(target)
    assert injected.shape[idx].check is MIGRATION_PLAN.shape[idx].check
    assert injected.pre_ddl is MIGRATION_PLAN.pre_ddl
