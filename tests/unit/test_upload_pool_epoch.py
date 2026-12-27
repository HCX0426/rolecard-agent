"""上传后台池的 **contextvar 传播**（R102-03 的同族接缝，upload 站点补钉）。

为什么单独一档：`submit_processing` 从前裸 `_UPLOAD_POOL.submit(_run)` —— 不带
`copy_context()`，池线程读到的库代际是默认值 `""`，**永远不变**。于是
`ThreadLocalConnection._current()` 那句"代际变了先回滚上次残留"在这条线程上**一次都不
触发**：上一轮任务若在事务中途抛错，残留的未提交写会占着 WAL 写锁毒害整条池线程 ——
下一轮 `record_failure` 撞 `database is locked`（busy_timeout 5s 到点），被后台兜底的
suppress 吞掉，台账永远悬空 pending。CI 覆盖率档（串行、慢、一个进程跑完全套）实测
抓到这个形状（v0.5.0 发布闸 run 40469897043）：`{'status': 'pending', 'running': False}`
而不是预期的 failed。

两格判据（与 test_chat_epoch 同形）：
① worker 线程看到的代际 = 提交方请求的代际（传播发生）；
② 同一池线程跨"脏上一轮"复用后，第一次摸库先回滚 —— 上一笔未提交的写不许落库。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from rolecard_agent.core.ingest import upload_service
from rolecard_agent.storage.db import set_request_epoch


def test_submit_processing_propagates_request_epoch(monkeypatch: pytest.MonkeyPatch) -> None:
    """① 提交时 contextvar 必须带进 worker —— 裸 submit 在这里红。"""
    seen: dict[str, Any] = {}
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="upload-process-t")
    monkeypatch.setattr(upload_service, "_UPLOAD_POOL", pool)

    def fake_process(*args: Any, **kwargs: Any) -> Any:
        # worker 线程里读代际：没传播 ⇒ ""；传播了 ⇒ 提交方那次请求的号
        from rolecard_agent.storage.db import _REQUEST_EPOCH

        seen["epoch"] = _REQUEST_EPOCH.get()
        raise RuntimeError("只为走兜底路径把线程用起来")

    monkeypatch.setattr(upload_service, "process_upload", fake_process)

    class _P:
        task_id = "ing_test1"
        reused = False
        safe_name = "a.txt"
        target = None  # fake_process 不碰它

    class _Ing:
        def record_failure(self, tid: str, err: str) -> None:
            seen["recorded"] = err

    from typing import cast

    from rolecard_agent.core.ingest.ingestion import IngestionService
    from rolecard_agent.core.ingest.upload_service import PersistedUpload
    from rolecard_agent.rag.retriever import KnowledgeBase

    # 替身按声明类型 cast：这条测的是**上下文传播**，不是签名兼容。
    p = cast(PersistedUpload, _P())
    ing = cast(IngestionService, _Ing())
    kb = cast(KnowledgeBase, object())

    set_request_epoch("EPOCH-UPLOAD-1")
    try:
        started = upload_service.submit_processing(
            p,
            thread_id="s_t",
            ingestion=ing,
            knowledge=kb,
            knowledge_scope="default",
            ocr_candidates=None,
            tracer=_NullTracer(),
            sink=lambda _o: None,
        )
        assert started is True
        import threading
        import time

        deadline = time.monotonic() + 10
        while "epoch" not in seen and time.monotonic() < deadline:
            threading.Event().wait(0.02)
        assert seen.get("epoch") == "EPOCH-UPLOAD-1", (
            f"worker 线程读到的代际是 {seen.get('epoch')!r} —— 提交方的号没送进线程池，"
            "那条线程的『新请求先回滚残留』一次都不会触发（R102-03 的 upload 站点）"
        )
    finally:
        set_request_epoch("")
        pool.shutdown(wait=True)


class _NullTracer:
    def emit(self, *_a: Any, **_k: Any) -> None: ...


# ---------------------------------------------------------------- 登记与提交的先后（2026-12-27）


def _upload_piece(task_id: str) -> Any:
    """最小 `PersistedUpload` 替身：只带 `submit_processing` 会摸的几个字段。"""
    from typing import cast

    from rolecard_agent.core.ingest.upload_service import PersistedUpload

    class _P:
        reused = False
        safe_name = "a.txt"
        target = None
        parseable = True

    _P.task_id = task_id
    return cast(PersistedUpload, _P())


def _submit(upload: Any, ing: Any) -> bool:
    from typing import cast

    from rolecard_agent.core.ingest.ingestion import IngestionService
    from rolecard_agent.rag.retriever import KnowledgeBase

    return upload_service.submit_processing(
        upload,
        thread_id="s_t",
        ingestion=cast(IngestionService, ing),
        knowledge=cast(KnowledgeBase, object()),
        knowledge_scope="default",
        ocr_candidates=None,
        tracer=_NullTracer(),
        sink=lambda _o: None,
    )


class _RecordingIng:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def record_failure(self, _tid: str, err: str) -> None:
        self.errors.append(err)


def test_task_is_visible_as_running_the_instant_submit_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """提交返回的那一刻，任务必须已经**读得到在跑**。

    从前是 `_RUNNING[id] = submit_with_context(...)`：提交先发生、登记后执行，
    中间那一刻 `is_running` 回 False，而进度端点把 `running=False && status=pending`
    读成"终局"。门禁实测读到 `{'status': 'pending', 'running': False}`，任务其实
    已经受理、正在池里排队 —— 那是一次"状态与事实背离"，只是它长得像正常终局。
    """
    import threading
    import time

    gate = threading.Event()
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="upload-race-t")
    monkeypatch.setattr(upload_service, "_UPLOAD_POOL", pool)

    def slow_process(*_a: Any, **_k: Any) -> Any:
        gate.wait(10)  # 卡住 worker，让"刚受理"那一刻可被观测
        raise RuntimeError("收工")

    monkeypatch.setattr(upload_service, "process_upload", slow_process)
    upload = _upload_piece("ing_race_visible")
    try:
        assert _submit(upload, _RecordingIng()) is True
        assert upload_service.is_running("ing_race_visible") is True, (
            "提交已返回却读不到在跑 —— 进度端点会把'刚受理'读成'终局 pending'"
        )
    finally:
        gate.set()
        pool.shutdown(wait=True)
        with upload_service._RUNNING_GUARD:  # noqa: SLF001 - 判据本身要问那本账
            upload_service._RUNNING.pop("ing_race_visible", None)  # noqa: SLF001
    # 等 worker 收尾，别把线程留给下一个用例
    deadline = time.monotonic() + 10
    while upload_service.is_running("ing_race_visible") and time.monotonic() < deadline:
        threading.Event().wait(0.02)


def test_a_worker_that_finishes_immediately_leaves_no_dead_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """worker 跑得比主线程登记还快时，账上不许残留一条已完成的死记录。

    那个形状有两个后果，都实测复现过：`is_running` 永远 False（读起来像"跑完了"，
    实际是"登记坏了"），而 `_RUNNING` 里永久留着一条永不回收的 future —— 每次上传
    漏一条，进程活得越久漏得越多。
    """
    import threading
    import time

    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="upload-fast-t")
    monkeypatch.setattr(upload_service, "_UPLOAD_POOL", pool)

    def instant_fail(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("秒失败")

    monkeypatch.setattr(upload_service, "process_upload", instant_fail)
    ing = _RecordingIng()
    try:
        for i in range(20):
            tid = f"ing_fast_{i}"
            assert _submit(_upload_piece(tid), ing) is True
        deadline = time.monotonic() + 10
        while len(ing.errors) < 20 and time.monotonic() < deadline:
            threading.Event().wait(0.02)
        assert len(ing.errors) == 20, "兜底没把每一次失败都记下来"
        # 全部跑完之后，账本必须回到空 —— 残留一条就是漏一条
        with upload_service._RUNNING_GUARD:  # noqa: SLF001
            leftovers = [k for k in upload_service._RUNNING if k.startswith("ing_fast_")]  # noqa: SLF001
        assert leftovers == [], f"账上残留已完成的死记录：{leftovers}"
    finally:
        pool.shutdown(wait=True)
        with upload_service._RUNNING_GUARD:  # noqa: SLF001
            for i in range(20):
                upload_service._RUNNING.pop(f"ing_fast_{i}", None)  # noqa: SLF001
