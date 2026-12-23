"""会话正忙时，改历史的 HTTP 口子必须**拒掉并且一个字都不写**（09-28 轮 `R28-02`/`R28-03`）。

症状长什么样（不是假想，是本轮取证读到的形状）：这几条路由里有一处写的是
`with thread_write(tid): graph.update_state(...)` —— `with` 拿不到那个 yield 出来的布尔，
所以**没抢到锁也照样写**；另外几处更干脆，压根没持锁。`update_state` 是
"读最新检查点 → 追加 → 写回"，它读到的若是这一轮开始前的那个父节点，写出来的分支就把这一轮
已经落进去的消息盖掉了：界面上那条消息凭空消失，而检查点里那个分支还在，所以翻不到也说不清。

这里钉三件事，缺一不可：
  1. 忙时 409，而且带一句人话（前端原样显示 detail）；
  2. **409 之后检查点逐字没变** —— 只断状态码会把"拒了但还是写了"当成通过；
  3. 锁放开之后同一句请求照旧成功（不是把门焊死）。

全部离线：`ScriptedChat` 注入，不打真模型、不打用户的 :8000。
"""

from __future__ import annotations

import contextlib
import glob
import pathlib
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from rolecard_agent.api.main import create_app
from rolecard_agent.core.common.thread_locks import release_thread, try_thread_write
from tests.conftest import ScriptedChat


@pytest.fixture
def make_client(tmp_path: Path) -> Callable[..., Iterator[TestClient]]:
    """造一个落 `tmp_path` 的 app + `TestClient`；**库路径交给调用方看**（回归钉子要用）。

    从前这里是裸 `mkdtemp(prefix="rc_write_lock_")` 且**没有 teardown**，每条用例留一个目录
    在 `%TEMP%`（本机实测攒了 825 个）。用例名全是 ASCII、参数化 `edit`/`delete` 也不带
    路径，换 `tmp_path` 不碰任何断言。

    `TestClient` 退出走 lifespan，装配根因此 `shutdown()` 关掉 sqlite 句柄；之后 `tmp_path`
    才删得掉。不显式关的话，pytest 回收 `tmp_path` 会撞 `PermissionError`（Windows 上 sqlite
    句柄不是读完就松手的）。
    """

    @contextlib.contextmanager
    def _make(name: str = "app") -> Iterator[tuple[TestClient, Path]]:
        db = tmp_path / f"{name}.db"
        app = create_app(sqlite_path=db, model=ScriptedChat([AIMessage(content="回答一")]))
        with TestClient(app) as c:
            yield c, db

    return _make


@pytest.fixture
def client(make_client: Callable[..., Any]) -> Iterator[TestClient]:
    with make_client() as (c, _db):
        yield c


def _seed(client: TestClient) -> tuple[str, list[str]]:
    """开一条会话、走一轮对话，返回 thread_id 与当时落库的消息 id 列表。"""
    made = client.post("/api/session", json={"role_id": "general_assistant"})
    assert made.status_code == 201, made.text
    tid = str(made.json()["thread_id"])
    assert client.post("/api/chat", json={"thread_id": tid, "message": "腰疼"}).status_code == 200
    return tid, _ids(client, tid)


def _ids(client: TestClient, tid: str) -> list[str]:
    body = client.get(f"/api/session/{tid}/messages").json()
    return [str(m["id"]) for m in body["messages"]]


@pytest.mark.parametrize(
    ("route", "payload"),
    [
        ("messages/edit", "edit"),
        ("messages/delete", "delete"),
    ],
    ids=["edit", "delete"],
)
def test_busy_session_refuses_and_writes_nothing(
    client: TestClient, route: str, payload: str
) -> None:
    tid, before = _seed(client)
    assert len(before) >= 2, f"夹具没造出至少一轮问答：{before}"

    # 两条路由都以 `message_id` 定位；edit 还带一句新的正文，delete 带一组 id。
    body = (
        {"message_id": before[0], "content": "改过的问题"}
        if payload == "edit"
        else {"message_ids": [before[0]]}
    )

    # 模拟"用户那一轮正持有这条会话的写锁"
    assert try_thread_write(tid, timeout=0.0), "夹具没能占住这把锁"
    try:
        res = client.post(f"/api/session/{tid}/{route}", json=body)
    finally:
        release_thread(tid)

    assert res.status_code == 409, f"{route} 忙时该 409，实得 {res.status_code}：{res.text}"
    detail = str(res.json()["detail"])
    assert "这一轮还在跑" in detail, f"detail 该是一句能照做的人话，实得：{detail}"

    # 决定性的一半：历史逐字没动。只断状态码会放过"拒了但还是写了"。
    assert _ids(client, tid) == before, "409 之后检查点被改了 —— 那正是这条缺陷本身"


def test_the_same_request_succeeds_once_the_lock_is_free(client: TestClient) -> None:
    """门不是焊死的：没人持锁时，改历史照旧走得通并且真的落库。"""
    tid, before = _seed(client)

    res = client.post(
        f"/api/session/{tid}/messages/edit",
        json={"message_id": before[0], "content": "改过的问题"},
    )
    assert res.status_code == 200, res.text

    after = _ids(client, tid)
    assert after != before, "编辑成功了但历史没变 —— 这条路由的另一半契约也没了"


def test_夹具的库落在_tmp_path_里且不在_TEMP_留目录(
    make_client: Callable[..., Any], tmp_path_factory: pytest.TempPathFactory
) -> None:
    """回归钉子（2026-12-23）：本文件从前每条用例留一个 `%TEMP%/rc_write_lock_*`（实测 825 个）。

    判据打在**夹具实际落点**上，而不是「再起一个 pytest 子进程跑本文件」——那样会递归调用
    自己（子进程里这一条又要起子进程），本机实测直接挂死在 `communicate()` 上。

    断两件事：库路径在 pytest 的会话临时根里（换了裸 `mkdtemp` 会当场红）；起停一趟之后
    系统 `%TEMP%` 顶上没有新增 `rc_write_lock_*`（历史残留不算，只看这一趟的增量）。
    """
    pattern = str(pathlib.Path(tempfile.gettempdir()) / "rc_write_lock_*")
    before = set(glob.glob(pattern))

    with make_client("leak-probe") as (c, db):
        assert c.post("/api/session", json={"role_id": "general_assistant"}).status_code == 201
        basetemp = tmp_path_factory.getbasetemp()
        assert db.resolve().is_relative_to(basetemp.resolve()), (
            f"夹具的库不在 pytest 会话临时根里，而是 {db}（多半又用回裸 `mkdtemp` 了）"
        )

    leaked = sorted(set(glob.glob(pattern)) - before)
    assert not leaked, f"这一趟在系统 %TEMP% 顶上新增了 {len(leaked)} 个 rc_write_lock_*：{leaked}"
