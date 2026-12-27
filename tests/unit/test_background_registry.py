"""后台任务的注册与启动：**幂等**是那条注释写着、却没人看着的判据。

（`core/bootstrap.Runtime.start_background` / `register_background` / `background_task`）

为什么这条判据存在（2026-12-27 AST 实测：这三条在 tests/ 里零命中）：
`start_background` 的 docstring 原话 —— 「**幂等**：从前那份惰性构造顺带挡住了重复
启动，改成注册表之后这层得自己守住 —— 同一个任务被 start 两次就是两条循环（两个
调度器各 tick 各写库，症状是「同一句主动消息冒两遍」，与 R26-40 那族同形）」。

这条判据的形状决定了它必须**直接**测：走 `build_runtime` 整条装配链去测的话，
看到的只是「启动之后有个任务在跑」，看不到「第二次调用没有把它再起一遍」。
"""

from __future__ import annotations

from types import SimpleNamespace

from rolecard_agent.core.bootstrap import Runtime


class _FakeTask:
    """只数 start 次数的替身 —— 真实的调度器一 start 就起线程，测它等于测 threading。"""

    def __init__(self) -> None:
        self.starts = 0

    def start(self) -> None:
        self.starts += 1


def _runtime() -> Runtime:
    """只造到能调这几个方法为止：它们只碰 `background` 与 `_background_started`。"""
    # `Runtime` 是 dataclass，必填字段不少；这里绕开构造器，只取它需要的两个槽。
    rt = object.__new__(Runtime)
    rt.background = {}
    rt._background_started = False
    # `start_background` 末尾还会问一句要不要预热默认模型。预热那一路会去碰
    # 真实的模型后端，所以这里明确关掉 —— 本条判据是「起几次」，不是「预热几次」。
    rt.env_settings = SimpleNamespace(model_pin_on_startup=False)
    return rt


class TestRegistration:
    def test_a_registered_task_can_be_read_back(self) -> None:
        rt = _runtime()
        task = _FakeTask()
        rt.register_background("reachout", task)
        assert rt.background_task("reachout") is task

    def test_an_unknown_name_is_none_not_an_error(self) -> None:
        # docstring 原话：「没注册 = None，不猜也不报错」
        rt = _runtime()
        assert rt.background_task("nobody") is None

    def test_registering_the_same_name_twice_replaces_it(self) -> None:
        # 注册表是 dict 语义：后注册的顶掉前一个，不该出现两条同名任务。
        rt = _runtime()
        first, second = _FakeTask(), _FakeTask()
        rt.register_background("reachout", first)
        rt.register_background("reachout", second)
        assert rt.background_task("reachout") is second
        assert len(rt.background) == 1


class TestStartIsIdempotent:
    def test_every_registered_task_starts_once(self) -> None:
        rt = _runtime()
        a, b = _FakeTask(), _FakeTask()
        rt.register_background("a", a)
        rt.register_background("b", b)
        rt.start_background()
        assert (a.starts, b.starts) == (1, 1)

    def test_starting_twice_does_not_start_anything_twice(self) -> None:
        # 这一条就是那条判据本身：不幂等 = 两条循环 = 同一句主动消息冒两遍。
        rt = _runtime()
        task = _FakeTask()
        rt.register_background("reachout", task)
        rt.start_background()
        rt.start_background()
        assert task.starts == 1, "第二次 start 又起了一条循环"

    def test_a_task_registered_after_the_first_start_is_not_started(self) -> None:
        # 晚注册的那件**不会**被补启动 —— 这是「幂等」的边界，得钉住：
        # 补启动等于在运行中热插一条循环，而退出顺序只认得启动那一刻的快照。
        rt = _runtime()
        rt.start_background()
        late = _FakeTask()
        rt.register_background("late", late)
        rt.start_background()
        assert late.starts == 0

    def test_no_tasks_is_not_an_error(self) -> None:
        # 没有注册任何任务时启动不该炸（宿主可能一个功能都没开）。
        rt = _runtime()
        rt.start_background()
        assert rt._background_started is True
