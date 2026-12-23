"""通用门禁 runner 的每步超时、全局墙钟与看门狗（2026-10-09 两趟"什么都没报错的 cancel"换来的）。

形状：一步吊住不动 → runner 在 job 预算上把整条 job 杀掉 → **GitHub 对 cancelled job 不上传
日志**（run 37804463056 / 37815831250 / 37823819338 连续三趟，现场三次都只能从相邻臂倒推）。
所以挂死必须变成**带日志的红** —— 三层各挡一种形状，这一档用例逐层钉：

  * **步级超时**：单步吊住 → 那一步红（rc=-1），别的照常被测；
  * **读流并发**：正常但输出巨大的步不许被读成挂死（管道死锁是反方向的红）；
  * **看门狗**：挂死点在步骤之外（`_git` 那类无界调用）时，步级预算全部界得住却照样救不了
    这趟 —— 只有独立的刀能在主线程配合不了的时候把现场打出来。
"""

from __future__ import annotations

import importlib.util
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "dev-skills" / "scripts" / "gate.py"


def _load_gate():
    spec = importlib.util.spec_from_file_location("gate_to", str(RUNNER))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_chatty_but_healthy_step_is_not_read_as_hung() -> None:
    """输出远超 OS 管道缓冲（~4–64KB）的正常一步，不许被读成挂死。

    这是"读流必须与等待**并发**"那句注释的证据。反证实测过：主线程 `proc.wait(timeout)`
    而没人读管道时，这一格（15000 行 / 约 3MB，本仓 pytest 一步就是这个量级）在 12s 预算里
    **必然到点** —— 子进程写满管道后阻塞在 write 上。谁把泵线程"简化"回顺序读，这条当场红。
    """
    gate = _load_gate()
    chatty = "import time;[print('x' * 200) for _ in range(15000)];time.sleep(0.3)"
    rc, out = gate._run_popen(
        {"name": "吵但不挂", "timeout": 45}, [sys.executable, "-c", chatty], ROOT, echo=False
    )
    assert rc == 0, "正常但输出巨大的步骤被读成挂死 = 管道死锁，读流没有并发"
    assert out.count("\n") > 14000, "输出被截断：泵线程提前收了"
    assert "没跑完" not in out, "没到点却打了挂死那句：预算被谁提前掐了"


def test_a_genuinely_hung_step_goes_red_within_its_budget(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """真挂死的一步：几秒内红、挂死前的输出留着、点名那句在 —— 现场不再丢。"""
    gate = _load_gate()
    hang = "import sys,time;print('开工');sys.stdout.flush();time.sleep(600)"
    t0 = time.perf_counter()
    rc, out = gate._run_popen(
        {"name": "挂死的那步", "timeout": 3}, [sys.executable, "-c", hang], ROOT
    )
    wall = time.perf_counter() - t0
    assert rc == -1, f"挂死的一步必须按超时判红（rc=-1），拿到 {rc}"
    # 界限取**宽**：这一格要的是"到点收摊、别吊着"，不是计时器精度。下界 1.5s（预算 3s，
    # 不许提前掐），上界 45s（本机 3.7s 实测过；慢机器上起 python + 收整棵树多花十几秒是
    # 正常负载，把这种抖动画成红会毒化每一次 push）。
    assert 1.5 < wall < 45.0, f"到点没收掉进程树（墙上 {wall:.1f}s）"
    assert "开工" in out, "挂死前打出的输出要原样留着 —— 这整个机制就是为了留现场"
    assert "没跑完" in out, "红必须自带那句解释（`_timeout_note` 的子串）"
    capsys.readouterr()  # 吞掉流式打印，别灌进测试输出


def test_a_step_without_a_timeout_falls_back_to_the_default(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """没写 `timeout` 的步骤走 `DEFAULT_TIMEOUT` —— 缺省值本身就是一条判据，不能退成无界。"""
    gate = _load_gate()
    monkeypatch.setattr(gate, "DEFAULT_TIMEOUT", 1.0)
    hang = "import time;print('开工');time.sleep(600)"
    t0 = time.perf_counter()
    rc, out = gate._run_popen(
        {"name": "没写超时的步"}, [sys.executable, "-c", hang], ROOT, echo=False
    )
    wall = time.perf_counter() - t0
    assert rc == -1 and "没跑完" in out, "没声明 timeout 的步骤退成了无界调用"
    assert wall < 45.0, f"缺省预算没生效（墙上 {wall:.1f}s）"
    capsys.readouterr()


def test_the_watchdog_fires_while_the_main_thread_is_stuck(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """看门狗是**独立的刀**：主线程卡住不动，它照样到点点名、记退码。

    `_WATCHDOG_EXIT` 换成记账替身 —— 默认那把是真 `os._exit`，测试不换掉就会把跑自己的
    pytest 一起带走（这正是它非 `os._exit` 不可的理由：真触发时主线程已经配合不了，
    `SystemExit` 走不到解释器）。
    """
    gate = _load_gate()
    fired: list[int] = []
    monkeypatch.setattr(gate, "_WATCHDOG_EXIT", lambda code: fired.append(code))
    # 现场打在**另一条线程**上（那条线程可以卡住、可以被打断，见下面两格），所以这里
    # 轮询到"退码出现"为止，不能睡固定时长就断言 —— 那是给自己造一条抖动的用例。
    gate._arm_watchdog(0.3, ["pytest(-x, 无覆盖率)"], ["演示：卡住的这步"])
    out = ""
    stop = time.perf_counter() + 6.0
    while time.perf_counter() < stop:
        out += capsys.readouterr().out
        if fired:
            break
        time.sleep(0.05)
    out += capsys.readouterr().out
    assert fired == [3], f"到点没退出（或退错码）：{fired}"
    assert "被全局墙钟掐停" in out and "演示：卡住的这步" in out, "要点名此刻在跑哪一步"
    assert "pytest(-x, 无覆盖率)" in out, "已完成步骤的汇总不能丢 —— 那是唯一的时间线"


def test_the_watchdog_exits_even_when_the_scene_itself_blocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """打现场这件事**自己**卡住时，退出照样发生 —— 这条是 run 37830147312 的直接教训。

    那一趟带着 21 分钟的 deadline 仍被杀在 25 分钟（日志照旧没上传）。看门狗到点后原本
    做三件事：`print` 现场（往 runner 日志管道写：管道没人消化就是阻塞在 write 里）、
    一次**惰性 import**（主线程卡在 import 上时它握着 import 锁，看门狗排在锁后面）、然后
    才 `os._exit` —— 前两件任意一件卡住，那把刀就永远轮不到，而这恰恰是"最需要它退出"的
    那种现场。现在：现场与收孩子放进另一条线程、join 有超时，退出这条路上**一个可阻塞的
    调用都不留**。宁可丢掉现场那几行，也要换 job 自己结束（failure 上传日志，cancelled
    什么都不剩）。

    这一格把 `print`（现场唯一的出口）换成一个永不返回的替身：到点必须仍然退，
    且不退在现场线程身上。
    """
    gate = _load_gate()
    fired: list[int] = []
    stuck = threading.Event()

    def never_returns(*_a: object, **_k: object) -> None:
        stuck.wait()  # 永不返回：扮演"管道堵死"

    monkeypatch.setattr(gate, "_WATCHDOG_EXIT", lambda code: fired.append(code))
    monkeypatch.setattr("builtins.print", never_returns)
    # join 预算缩到 0.5s：这一格要量的不是"十秒够不够"，是"等不到也照退"。
    monkeypatch.setattr(gate, "_SCENE_BUDGET_SECONDS", 0.5)
    try:
        gate._arm_watchdog(0.3, [], [])
        deadline = time.perf_counter() + 8.0  # 0.3 上膛 + 0.5 预算，本机 ~0.9s；8s 给慢机器
        while not fired and time.perf_counter() < deadline:
            time.sleep(0.05)
    finally:
        stuck.set()  # 放掉那条线程，别让它挂在测试进程里
    assert fired == [3], f"现场卡住 ⇒ 看门狗也跟着不退出（这就是那一趟的形状）：{fired}"


def test_a_hanging_child_killer_does_not_stall_the_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """收孩子卡住（那句惰性 import 排在主线程的 import 锁后面就是这种形状）也不许拖住退出。

    10-09 定过一次"上膛时就把整树终止的实现取到手"，实测代价 454ms + 把 15 个 app 模块拖进
    门禁进程，撤了；撤的依据不是"卡住不要紧"，而是**形状变了**：收孩子现在跑在一条可以被
    放弃的线程里。这条用例量的就是这个依据 —— 把 `_terminate_tree` 换成永不返回的替身、
    注册一个"活着的孩子"，到点必须仍然退。谁把收孩子挪回退出那条路上，这条红。
    """
    gate = _load_gate()
    fired: list[int] = []
    hung = threading.Event()

    class FakeProc:
        pid = 4242

    def never_finishes(_proc: object) -> None:
        hung.wait()

    monkeypatch.setattr(gate, "_WATCHDOG_EXIT", lambda code: fired.append(code))
    monkeypatch.setattr(gate, "_terminate_tree", never_finishes)
    monkeypatch.setattr(gate, "_SCENE_BUDGET_SECONDS", 0.5)
    with gate._ACTIVE_LOCK:
        gate._ACTIVE.add(FakeProc())  # type: ignore[arg-type]
    try:
        gate._arm_watchdog(0.3, [], [])
        stop = time.perf_counter() + 8.0
        while not fired and time.perf_counter() < stop:
            time.sleep(0.05)
    finally:
        with gate._ACTIVE_LOCK:
            gate._ACTIVE.clear()
        hung.set()  # 放掉那条线程，别让它挂在测试进程里
    assert fired == [3], f"收孩子卡住把退出一起拖住了：{fired}"


def test_the_watchdog_is_not_armed_without_a_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """本机默认（不传 `--deadline-minutes`）= 不约束：看门狗一枪不放。"""
    gate = _load_gate()
    fired: list[int] = []
    monkeypatch.setattr(gate, "_WATCHDOG_EXIT", lambda code: fired.append(code))
    gate._arm_watchdog(0.0, [], [])  # deadline<=0 → 根本不启动
    time.sleep(0.5)
    assert fired == [], f"没设预算也掐：{fired}"


def test_git_queries_have_a_timeout_now() -> None:
    """`_git()` 不许回到无超时 —— 它是步骤之外唯一一类无界 subprocess。

    行为形状（`_run_popen` 那层的超时）覆盖不到它：它不在任何一步里，跑在每步之前。
    """
    import inspect

    src = inspect.getsource(_load_gate()._git)
    assert "timeout=60" in src, "_git 又回到无超时了"
