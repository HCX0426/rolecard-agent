"""上传状态机的两个判据（`terminal_outcome` / `processing_outcome`）。

它们不在 `ingest_upload` 的端到端用例里显形：那条路只会走到"该跑"的那一臂，`reused`
终局说明与 `processing` 这个**只存在于响应里**的状态值都得单独打。钉三件事：

  1. **哪些状态算终态**：`indexed` / `parsed` / `extracted` 重传不重跑（OCR 一张图白跑
     120 秒）；`failed` / `pending` 必须返回 `None`（前者是用户在重试，后者是还没跑完）；
  2. **`processing` 不进台账**：它是响应值，台账事实仍然是 `pending` —— 混用会让 OCR 未
     配置那条终局 pending 被前端读成"还在忙"；
  3. **未知状态值**：台账列有 CHECK 约束，正常写不进来；但 `terminal_outcome` 的判据是
     **白名单**（`not in`），未知值落到"该跑"，**不会**被静默当成可复用终态。这一臂最容易
     被"简化"成黑名单（`status not in ("failed", "pending")`），那样一个脏值就会让文件
     永不处理且不报错。`IngestionBadStatus` 挡的是另一条路（`advance` 收到非法字面量）。
"""

from __future__ import annotations

import pathlib

import pytest

from rolecard_agent.core.ingest import upload_service as us
from rolecard_agent.core.ingest.ingestion import (
    INGESTION_STATUSES,
    IngestionBadStatus,
    IngestionService,
)
from rolecard_agent.storage.db import bootstrap, connect

#: 台账里真存在、且重传不必重跑的终态（与实现里的 `_REUSABLE_TERMINAL` 各自独立写死，
#: 这样改实现那一个元组时，这条用例会红而不是跟着一起改）。
REUSABLE = ("indexed", "parsed", "extracted")


def _p(status: str, *, task_id: str = "ing_x", reused: bool = False) -> us.PersistedUpload:
    return us.PersistedUpload(
        task_id=task_id,
        reused=reused,
        target=pathlib.Path("uploads") / "x.txt",
        safe_name="x.txt",
        status=status,
        parseable=True,
    )


def test_three_reusable_statuses_short_circuit_the_rerun() -> None:
    """终态复用：状态原样回显、说明说"无需重复处理"、响应体带 reused。"""
    for status in REUSABLE:
        outcome = us.terminal_outcome(_p(status, reused=True))
        assert outcome is not None, status
        assert outcome.status == status  # 不把终态改写成别的值
        assert outcome.reused is True
        assert "无需重复处理" in outcome.note
        assert outcome.response() == {
            "task_id": "ing_x",
            "reused": True,
            "file": "x.txt",
            "status": status,
        }


@pytest.mark.parametrize("status", ["failed", "pending"])
def test_failed_and_pending_must_rerun(status: str) -> None:
    """`failed` 是用户在重试、`pending` 是没跑完 —— 两者都返回 None（"该跑"）。"""
    assert us.terminal_outcome(_p(status)) is None


@pytest.mark.parametrize("status", ["done", "INDEXED", "", "indexed "])
def test_unknown_status_is_never_treated_as_reusable(status: str) -> None:
    """白名单判据：未知/大小写不对/带空格的值一律落到"该跑"，不许被当成终态短路。"""
    assert us.terminal_outcome(_p(status)) is None


def test_unknown_status_trips_ingestion_bad_status_at_the_ledger() -> None:
    """脏值真进台账时，`advance` 用 `IngestionBadStatus` 挡住，正文点名那个字面量。

    这是"未知状态值"的另一半：`terminal_outcome` 只是不短路（放它去跑），真正拦下来的是
    台账状态机；两边都不许把一个未知值当成合法状态默默接受。
    """
    conn = connect(":memory:")
    bootstrap(conn, enabled_domains=())
    conn.executescript(
        "INSERT OR IGNORE INTO tenant (tenant_id, display_name) VALUES ('t1', 'demo');"
        "INSERT OR IGNORE INTO app_user (user_id, tenant_id, display_name)"
        "  VALUES ('u1', 't1', 'u1');"
    )
    conn.commit()
    svc = IngestionService(conn)
    task_id = svc.create(user_id="u1", file_hash="h" * 64)

    with pytest.raises(IngestionBadStatus) as caught:
        svc.advance(task_id, "done")
    message = str(caught.value)
    assert "'done'" in message  # 点名坏字面量（这句话就是用户看到的 400 detail）
    for allowed in INGESTION_STATUSES:
        assert allowed in message  # 并列出可接受的值
    assert str(svc.get(task_id)["status"]) == "pending"  # 台账没被写脏


def test_processing_outcome_never_writes_the_ledger_status() -> None:
    """`processing` 只活在响应里：响应 status=processing，而台账事实仍是 pending。"""
    p = _p("pending", reused=False)
    outcome = us.processing_outcome(p)
    assert outcome.status == "processing"
    assert "processing" not in INGESTION_STATUSES  # 它不是一个合法的台账值
    assert "正在解析入索引" in outcome.note and "不要假设它已经可以检索" in outcome.note
    # 输入里的台账状态不被改写：入参是 frozen dataclass，返回值也不许回填它。
    assert p.status == "pending"
    assert outcome.response()["status"] == "processing"
    assert outcome.response()["reused"] is False


def test_processing_outcome_keeps_task_and_file_identity() -> None:
    """响应体四个键与 `UploadOutcome.response()` 逐键一致（前端不用改）。"""
    outcome = us.processing_outcome(_p("pending", task_id="ing_abc", reused=True))
    assert outcome.response() == {
        "task_id": "ing_abc",
        "reused": True,
        "file": "x.txt",
        "status": "processing",
    }
    assert "ing_abc" in outcome.note  # 说明里带任务号，进度端点才查得到


def test_terminal_and_processing_disagree_on_purpose() -> None:
    """两个判据的分界：`pending` 走 processing（还在跑），终态走 terminal（不再跑）。"""
    assert us.terminal_outcome(_p("pending")) is None
    assert us.processing_outcome(_p("pending")).status == "processing"
    for status in REUSABLE:
        assert us.terminal_outcome(_p(status)) is not None
