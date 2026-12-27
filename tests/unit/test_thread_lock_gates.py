"""`any_turn_busy`：全进程此刻有没有**任何**对话轮在跑（提取的资源闸）。

为什么它必须与 `thread_is_busy` 分开存在：自动提取和对话抢的是**同一块本地 GPU**。
提取触发的那一刻，只要有哪个窗口 / 哪个角色的轮次在跑，这一轮提取就得推迟
（游标不动，下一轮兜底再问）。于是这里问的是「全进程有没有」，`thread_is_busy` 问的是
「这条会话有没有」—— 混用的两种坏结果都是真实存在的：

  * 只问会话 ⇒ 别的窗口正在跑时提取照样上 GPU，把那一轮的出字速度按下去；
  * 拿全进程答案当会话答案 ⇒ 一句问候被别处正在跑的轮次挡掉（"我明明能发"）。

所以下面的对照用例断的是"两者不互相冒充"，而不是各自单独返回什么。

**锁表隔离**：`_locks` 是模块级全局，用例之间共用一张表。这里每个用例换一张干净的表，
收尾时再断言"一条都没被落下地占着" —— 漏释放的锁不会当场报错，只会让同进程里后面
某条毫不相干的用例莫名其妙地忙（这类测试最容易写错的地方就在这）。
"""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest

from rolecard_agent.core.common import thread_locks as tl


@pytest.fixture()
def locks(monkeypatch: pytest.MonkeyPatch) -> Iterator[type(tl)]:
    """给本用例一张干净的锁表，收尾检查有没有把锁落在地上。"""
    monkeypatch.setattr(tl, "_locks", {})
    yield tl
    leaked = [tid for tid, lock in tl._locks.items() if lock.locked()]
    assert not leaked, f"用例结束时还占着这些会话的写锁：{leaked}（会污染同进程的其它用例）"


def test_nobody_running_means_false(locks: type(tl)) -> None:
    """一个轮次都没跑 ⇒ False（空表不能因为"没东西可查"就答 True）。"""
    assert locks.any_turn_busy() is False


def test_any_single_running_turn_is_enough(locks: type(tl)) -> None:
    """有一个在跑 ⇒ True。不要求是"当前会话"，也不要求是最新的那个。"""
    with locks.thread_write("会话-甲"):
        assert locks.any_turn_busy() is True
    assert locks.any_turn_busy() is False


def test_one_running_out_of_many_is_still_true(locks: type(tl)) -> None:
    """锁表里有三条、只有一条在跑 ⇒ 仍 True。

    这一条同时钉住另一半：**锁表里有条目 ≠ 有轮次在跑**（被释放过的会话仍留在表里，
    这是"锁表不回收"的既定语义）。若实现改成 `bool(_locks)`，第一步就会红。
    """
    for tid in ("会话-乙", "会话-丙", "会话-丁"):
        assert locks.try_thread_write(tid, timeout=0.0)
        locks.release_thread(tid)
    assert locks.any_turn_busy() is False, "锁表非空但一条都没在跑，不该报忙"

    assert locks.try_thread_write("会话-丙", timeout=0.0)
    try:
        assert locks.any_turn_busy() is True
    finally:
        locks.release_thread("会话-丙")
    assert locks.any_turn_busy() is False


def test_release_is_visible_immediately(locks: type(tl)) -> None:
    """锁释放之后立刻回到 False —— 不许缓存旧值。

    这道闸决定"这一轮提取现在能不能跑"。缓存一个 True 就等于提取被一次早已结束的轮次
    永久推迟（自动提取静默停摆，而界面上什么都不会发生）。
    """
    assert locks.try_thread_write("会话-戊", timeout=0.0)
    assert locks.any_turn_busy() is True
    locks.release_thread("会话-戊")
    for _ in range(5):  # 连问几次：缓存实现在这里会露馅
        assert locks.any_turn_busy() is False

    assert locks.try_thread_write("会话-己", timeout=0.0)
    try:
        assert locks.any_turn_busy() is True, "换一条会话在跑，答案必须跟着变"
    finally:
        locks.release_thread("会话-己")
    assert locks.any_turn_busy() is False


def test_the_two_questions_do_not_impersonate_each_other(locks: type(tl)) -> None:
    """`thread_is_busy` 问"这条会话"，`any_turn_busy` 问"全进程" —— 两条对照。

    对照一：别的会话在跑 ⇒ 问这条会话答 False，问全进程答 True。
    对照二：反过来，某条会话在跑 ⇒ 全进程必然也答 True（不是两个互不相干的开关）。
    """
    assert locks.try_thread_write("正在聊的窗口", timeout=0.0)
    try:
        assert locks.thread_is_busy("另一个窗口") is False
        assert locks.any_turn_busy() is True, "别的窗口在跑，全进程就该是忙的"
    finally:
        locks.release_thread("正在聊的窗口")

    with locks.thread_write("唯一在跑的会话"):
        assert locks.thread_is_busy("唯一在跑的会话") is True
        assert locks.any_turn_busy() is True


def test_a_turn_running_on_another_thread_is_seen(locks: type(tl)) -> None:
    """轮次跑在别的线程里（真实形态：每轮一个工作线程）也必须被看见。

    只看当前线程的状态会在生产里恒为 False —— 提取永远不等，闸形同虚设。
    """
    started = threading.Event()
    finish = threading.Event()

    def holder() -> None:
        with locks.thread_write("后台窗口"):
            started.set()
            finish.wait(5)

    worker = threading.Thread(target=holder)
    worker.start()
    try:
        assert started.wait(5), "后台线程没能占到写锁"
        assert locks.any_turn_busy() is True
    finally:
        finish.set()
        worker.join(5)
    assert locks.any_turn_busy() is False, "线程结束、锁已释放，闸必须跟着落下来"


def test_it_reads_the_real_module_table() -> None:
    """不换锁表：直接对生产那张表读一次（防"函数读的是自己的副本"）。

    这里不断言"释放后全表为假"：那等于断言同进程里没有别人占锁，而这正是本文件
    要避免的脆弱断言。只断自己这把哨兵锁。
    """
    tid = "真实锁表-哨兵"
    try:
        assert tl.try_thread_write(tid, timeout=0.0)
        assert tl.any_turn_busy() is True
    finally:
        tl.release_thread(tid)
    assert tl.thread_is_busy(tid) is False
