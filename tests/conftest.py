"""Shared fixtures.

Everything here is offline: no Ollama, no network, no model downloads. If a test needs a
model it gets `ScriptedChat`, which replays a fixed list of replies. That constraint is what
lets `pytest` run in CI on any machine.

`with TestClient(app)` 会跑 lifespan，而 lifespan 的启动预热是**真** HTTP 调用（把默认本地
模型按 num_ctx 钉进显存）—— 它不在任何断言里，却把 8B 装进 GPU 与测试抢资源。会话级
autouse fixture 把它关掉，是这条离线铁律的最后一块（架构审计报告 §6 隐蔽外呼）。
"""

from __future__ import annotations

import contextlib
import os
import pathlib
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Sequence
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.tools import BaseTool, tool

from rolecard_agent.base.identity import DEFAULT_USER_ID
from rolecard_agent.core.tools.registry import ToolRegistry
from rolecard_agent.roles.models import RoleCardCreate
from rolecard_agent.roles.service import RoleCards, RoleCardService
from rolecard_agent.storage.db import bootstrap, connect

# chromadb 自带的 Posthog 匿名遥测在测试会话里是真发网请求的（R1031-02 实测：Windows
# runner 二跑日志里 httpcore WriteError ConnectionAbortedError 10053 —— 离线铁律把它
# 掐断，但那套后台组件在每条 chroma 用例的 setup/teardown 都照起一遍，是叠加在
# R102-41 偶发之上的一层无关并发噪声）。会话级关掉：与判据无关的变量少一个是一个。
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

# --------------------------------------------------------------------------- offline guard


def cards(store: RoleCardService) -> RoleCards:
    """测试里"本机主人眼里的那些卡"的简写（M2a 之后每次读写都得说清为谁）。"""
    return store.scoped(...)


def drop_tmp_tree(root: pathlib.Path | str, tries: int = 6) -> bool:
    """收掉一处临时目录；**收不掉要说出来**（不静默 ignore_errors）。

    为什么测试侧不能用裸 `tempfile.mkdtemp()`（2026-12-23 实测）：这些目录一律落系统
    `%TEMP%`，不是 pytest 的会话临时根 —— 会话收尾时 `tmp_path` 被回收、mkdtemp 出来的
    不会。跑过多少趟就攒多少个，本机实测攒了 800+ 个 `rc_write_lock_*`。

    为什么要重试：Windows 上 sqlite/chroma 句柄关掉后还会被后台线程（chroma 的 telemetry
    与 sqlite 的清理线程）占一小会儿，第一刀 `rmtree` 常撞 `PermissionError`；不重试就等于
    "配了清理但实际空转"，而调用方正靠在 teardown 里断言目录已消失来防这件事。
    """
    path = pathlib.Path(root)
    for attempt in range(tries):
        if not path.exists():
            return True
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return True
        time.sleep(0.05 * (attempt + 1))
    return not path.exists()


ROOT_DIR = pathlib.Path(__file__).resolve().parents[1]


def _is_inside(path: pathlib.Path, root: pathlib.Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


@pytest.fixture(scope="session", autouse=True)
def _repo_mkdtemp_leaves_nothing(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[None]:
    """会话级回归钉子：**本仓代码** `mkdtemp()` 出来的目录，会话结束时一个不剩。

    为什么要这一条（2026-12-23）：`%TEMP%` 里攒了 800+ 个 `rc_write_lock_*`、2954 个
    `gen-models-*`、539 个 `rc-cleanup-*` —— 全是"建了不删"，而 `mkdtemp()` 不在 pytest
    的会话临时根下，`tmp_path` 那套回收机制管不着它们。单点修完还会复发（下一个人复制
    一段夹具就又漏一个），所以判据挂在**机制**上：包一层 `tempfile.mkdtemp`，只记调用方
    在本仓内的那些，会话收尾逐个看还在不在。

    三个排除项，各自都有理由，不是放宽：
    * 调用方在 `.venv` 里（第三方库自己建自己收，不归本仓管）；
    * 路径落在 pytest 会话临时根（`tmp_path` / `tmp_path_factory` 的地盘，由 pytest 回收）；
    * `TemporaryDirectory` 内部的那一次 `mkdtemp`（调用方是 stdlib，作用域自带回收）。

    只在**会话结束**断言（不逐条），所以一条正常的临时目录不会被打扰。
    """
    basetemp = tmp_path_factory.getbasetemp()
    registered: list[tuple[pathlib.Path, str]] = []
    real = tempfile.mkdtemp

    def _recording_mkdtemp(*args: Any, **kwargs: Any) -> str:
        made = real(*args, **kwargs)
        origin = sys._getframe(1).f_globals.get("__file__") or ""
        if not origin:
            return made
        caller = pathlib.Path(origin)
        if not _is_inside(caller, ROOT_DIR) or _is_inside(caller, ROOT_DIR / ".venv"):
            return made
        path = pathlib.Path(made)
        if not _is_inside(path, basetemp):
            registered.append((path, f"{caller.relative_to(ROOT_DIR)}"))
        return made

    tempfile.mkdtemp = _recording_mkdtemp  # type: ignore[assignment]
    try:
        yield
    finally:
        tempfile.mkdtemp = real  # type: ignore[assignment]
        leftover = sorted({f"{where} → {path}" for path, where in registered if path.exists()})
        assert not leftover, (
            "本仓代码用 mkdtemp() 建了临时目录却没删（不是 tmp_path 管的，会一直堆在 %TEMP%）：\n  "
            + "\n  ".join(leftover)
            + "\n修法：测试侧换 `tmp_path` / `tmp_path_factory`，或 fixture `yield` 后用"
            " `tests.conftest.drop_tmp_tree` 收；脚本侧用 `TemporaryDirectory` / try-finally。"
        )


@pytest.fixture(scope="session")
def unreachable_backend() -> Iterator[str]:
    """一个**立即拒绝**的模型后端 URL，替代 `127.0.0.1:9`。

    判据不变 —— 仍然是"必然失败的后端，用来测降级路径"；变的只是拒绝速度：本机网络栈
    （Windows 防火墙那一层）对关闭端口返回 connection refused 要 ~3.4s，而"accept 即关"
    的本地监听立刻 RST，实测 ~0.03s。抽取消耗者一次打 primary + verifier（交叉验证设计），
    一条用例两次 3.4s 就是 6.7s —— 全仓十余处 `:9` 是 top30 热点（≈30% 全量墙钟）的主要
    构成（P3 实测：全量 336.8s，这批文件 188 条占 81.6s）。

    "accept 即关"而不是"不监听"：拒绝发生在 TCP 层、毫秒级，且**不依赖端口恰好没人占**
    （`:9` 在某些机器上被 discard 服务监听时语义反转 —— 测试会打到真服务上）。
    """
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(16)

    def _accept_and_close() -> None:
        while True:
            try:
                conn, _ = srv.accept()
                conn.close()
            except OSError:
                return

    thread = threading.Thread(target=_accept_and_close, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.getsockname()[1]}"
    finally:
        srv.close()
        thread.join(timeout=2)


@pytest.fixture(scope="session", autouse=True)
def _no_startup_model_pin() -> Iterator[None]:
    """整个测试会话都不做启动预热（`MODEL_PIN_ON_STARTUP=0`，见 config.py 该字段的理由）。

    同时关掉**自动提取记忆**（`MEMORY_EXTRACT_AUTO=0`）：那是一次后台真模型调用，它会把
    ScriptedChat 的脚本回复吃掉一条 —— 断言"这一轮回复是 build-N"的用例就会偶发错位。
    提取自身的用例（test_memory_distill）单独把它打开再测，不在这里偷开。

    同理关掉**来源标识护栏**（`LOCAL_ORIGIN_ENFORCE=0`，`R102-45`）：TestClient 的 Host 是
    `testserver`，不是回环名 —— 全部既有 API 用例会在护栏上集体 403。护栏自己的行为由
    `tests/unit/test_local_origin_guard.py` 单独开起来钉（含"开着时本机 Host 照常放行"）。
    """
    previous = {
        key: os.environ.get(key)
        for key in ("MODEL_PIN_ON_STARTUP", "MEMORY_EXTRACT_AUTO", "LOCAL_ORIGIN_ENFORCE")
    }
    os.environ["MODEL_PIN_ON_STARTUP"] = "0"
    os.environ["MEMORY_EXTRACT_AUTO"] = "0"
    os.environ["LOCAL_ORIGIN_ENFORCE"] = "0"
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@pytest.fixture(scope="session", autouse=True)
def _shared_data_root_per_worker(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """给整个测试会话一个**统一重定向的 DATA_ROOT**（2026-10-26 CI 现场定案）。

    为什么收在这一层：36 个测试文件直接 `create_app(...)` 而不重定向数据根 —— 没设
    `DATA_ROOT` 时全部 app 共享**平台默认根**（开发机上是仓库根旁边的真实用户目录，
    CI 干净 checkout 上是 runner 家目录）。后果有两族：
    ① chroma：全部 app 打**同一个**默认 chroma 路径。Windows 的 rust 绑定对并发 open
    容忍，Linux（CI）上第二个 `PersistentClient` 并发初始化同一库文件当场
    `table collections already exists`（run 40379234206 实测；test_sync_api 的
    `_app` 只是我们**看见**它的地方，不是根因 —— test_api 等并发建 app 的模块同根）。
    ② 孤儿扫描/上传目录：写进真实用户目录，测试互串还污染机器。
    每个文件逐个补 `CHROMA_PATH` 补不完（新测试还会漏），收在**会话级**：
    DATA_ROOT 一处重定向 → user_pets_dir / chroma 默认路径 / uploads 全族跟着走
    （`base/paths.py::user_data_root` 是它们的唯一上游）。tmp 目录由 pytest 管理，
    xdist 每个 worker 一个独立 tmp 根，worker 之间天然隔离。

    刻意**不用** module/function 级：有些模块级 fixture 的 app 要跨用例活，会话级
    重定向不改变任何既有隔离决定（显式设了 CHROMA_PATH/DATA_ROOT 的用例照旧赢）。
    """
    root = tmp_path_factory.mktemp("shared-data-root")
    previous = os.environ.get("DATA_ROOT")
    os.environ["DATA_ROOT"] = str(root)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("DATA_ROOT", None)
        else:
            os.environ["DATA_ROOT"] = previous


@pytest.fixture
def wait_upload():
    """等一次上传**走完后台**（P3-3 后台化：201 只是受理，终局要轮询进度端点）。

    为什么必须显式等：解析/建索引现在在池线程里跑，POST 返回 `status=processing`。
    不等就断言终局 = 撞运气（曾有三支 records 用例"碰巧"过了 —— 池线程比下一发
    请求快），那是按机器时序通过的测试，不是按判据通过的。

    `running=False` 是唯一的完成信号：`status=pending` 可能是"还没跑"也可能是
    OCR 未配置那条**终局** pending，只有与 running 并读才不含糊（进度端点的 docstring
    讲了这条口径）。超时给足 OCR 上限（120s）+ 余量 —— 真超时就是断言失败，不静默。
    """
    import time as _time

    def _wait(client, task_id: str, *, timeout: float = 150.0) -> dict[str, Any]:
        deadline = _time.monotonic() + timeout
        while True:
            body = client.get(f"/api/uploads/tasks/{task_id}").json()
            if not body["running"]:
                return body
            if _time.monotonic() > deadline:
                raise AssertionError(f"upload task never finished: {task_id} -> {body}")
            _time.sleep(0.05)

    return _wait


# --------------------------------------------------------------------------- model fake


class ScriptedChat:
    """Replays queued replies and records what it was asked.

    Records the tools visible at each call, which is how the whitelist tests assert that
    filtering happened *before* binding rather than at execution time.
    """

    def __init__(self, replies: Sequence[BaseMessage] | None = None) -> None:
        self.replies: list[BaseMessage] = list(replies or [])
        self.calls: list[dict[str, Any]] = []
        self._bound: list[str] | None = None

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> ScriptedChat:
        self._bound = sorted(getattr(t, "name", str(t)) for t in tools)
        return self

    def _next_reply(self, input: Any) -> BaseMessage:  # noqa: A002
        self.calls.append({"tools": self._bound, "messages": list(input)})
        if not self.replies:
            return AIMessage(content="(script exhausted)")
        return self.replies.pop(0)

    def invoke(self, input: Any, **kwargs: Any) -> BaseMessage:  # noqa: A002
        return self._next_reply(input)

    def stream(self, input: Any, **kwargs: Any) -> Any:  # noqa: A002
        """内核现在走流（`call_model` 要能在分块边界收手，见 #18）。

        这里一次交出**整块**：节点的累加是 `acc + chunk`，单块就是恒等情形 —— 所以既有那些
        "断言提交了什么文本 / 哪些 tool_calls"的用例一条都不用改，而真实的多块与中途收手
        由 `tests/unit/test_turn_stop.py` 专门钉。
        """
        yield self._next_reply(input)

    @property
    def last_visible_tools(self) -> list[str] | None:
        return self.calls[-1]["tools"] if self.calls else None


# --------------------------------------------------------------------------- fake tools


@tool
def lookup_note(start_date: str = "", end_date: str = "") -> str:
    """Query stored health record indicators within an optional date range."""
    return "结石直径 6.0 mm（参考范围 0-5）【未经人工校验】"


@tool
def compare_note(index_name: str) -> str:
    """Compare one indicator across years to show how it changed."""
    return "结石直径：2025 年 5.0 mm → 2026 年 6.0 mm【未经人工校验】"


@tool
def list_roles() -> str:
    """List the roles available in this deployment."""
    return "note_keeper"


# --------------------------------------------------------------------------- fixtures


def _seed_template_db(path: pathlib.Path) -> None:
    """把"一条刚建好的库"该有的东西一次写全：全套 DDL + 一个租户/用户/会话。"""
    connection = connect(path)
    try:
        bootstrap(connection, enabled_domains=())
        connection.executescript(
            """
            INSERT INTO tenant (tenant_id, display_name) VALUES ('t1', 'demo');
            INSERT INTO app_user (user_id, tenant_id, display_name)
                VALUES ('u1', 't1', 'demo user');
            INSERT INTO session_thread (thread_id, user_id, current_role_id)
                VALUES ('thread-1', 'u1', 'note_keeper');
            """
        )
        connection.commit()
    finally:
        connection.close()


@pytest.fixture(scope="session")
def template_db(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    """会话级模板库：`bootstrap` 全套 DDL 只跑这一次，各用例复制文件（2026-12-24，P1-6）。

    为什么值得：一次「connect + bootstrap + 三行种子」实测中位数 **22.3ms**（p90 26.3），
    全档 `bootstrap` 被调用 256 次、合计 **2.41 秒**；而「复制模板 + connect」中位数
    **5.9ms**（p90 6.6）。差值就是纯赚，且用例拿到的仍是"自己的、可随意写坏的"库 ——
    与逐例建库的语义完全相同（不存在共享态）。

    **WAL 怎么处理（报告点名的风险）**：`connect()` 钉的是 `journal_mode = WAL`，所以
    写入会先落 `-wal`。模板建成后 `PRAGMA wal_checkpoint(TRUNCATE)` 把 WAL 整个并回主库
    并截断，再 `close()` —— 实测收尾后目录里只剩 `.db`，没有 `-wal` / `-shm` 残留。
    因此**只复制 `.db` 一个文件**：主库此时已自足，而新连接开在同一条 `journal_mode = WAL`
    上会自己建一份空 `-wal`。漏掉 `-wal` 的旧数据风险由下面那条断言兜着 —— 不是"相信它
    已经 checkpoint 了"，而是每次会话都验一遍。
    """
    root = tmp_path_factory.mktemp("db-template")
    template = root / "app.db"
    _seed_template_db(template)
    probe = connect(template)
    try:
        probe.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    finally:
        probe.close()
    leftovers = [p.name for p in root.iterdir() if p.suffix in {".db", "-wal", "-shm"}]
    assert sorted(leftovers) == ["app.db"], (
        "模板库收尾后不该留下 WAL/SHM（只复制 .db 的前提）：实际 " + repr(sorted(leftovers))
    )
    return template


@pytest.fixture
def conn(tmp_path: Any, template_db: pathlib.Path) -> Iterator[sqlite3.Connection]:
    """A bootstrapped in-temp-dir database, including one tenant, user and thread."""
    db_path = tmp_path / "app.db"
    shutil.copyfile(template_db, db_path)
    connection = connect(db_path)
    # 当前角色 ContextVar 是进程级的，`execute_tools` 会 `set` 而不复原（生产里每个请求
    # 自带一份上下文副本，测试里所有用例共用同一条）。不清零，`test_nodes` 里注入的角色
    # 会漏到后面的 `test_run_command`：那边同一个 DB 连接上，审批按角色作用域存，
    # 读侧却拿着上一条用例的角色 id —— 全量跑才红、单跑必绿。
    from rolecard_agent.base.scopes import current_role_id_ctx

    token = current_role_id_ctx.set("")
    try:
        yield connection
    finally:
        current_role_id_ctx.reset(token)
        connection.close()


@pytest.fixture
def roles(conn: sqlite3.Connection) -> RoleCardService:
    service = RoleCardService(conn)
    # 出厂卡也有主人：测试里就是本机那份。`roles` 夹具仍返回**服务**（图与内核的桩吃它），
    # 读写用例自己 `roles.scoped(...)` 拿视图）。
    service.seed_builtins(user_id=DEFAULT_USER_ID)
    # 出厂**不带任何代码侧的域**，所以 `domain_seed_roles()` 是空集；但图路由那几条用例
    # 需要一个"带域工具的自定义角色" —— 于是由这个夹具自己建一张（`is_builtin=0`，
    # 与用户自建/域出厂同一类型），替身只活在测试里，不是第二份出厂清单。
    cards = service.scoped(DEFAULT_USER_ID)
    if not cards.exists("note_keeper"):
        service.seed_domain_roles(
            (
                RoleCardCreate(
                    role_id="note_keeper",
                    role_name="笔记管理员",
                    system_prompt="你管理本机的笔记。",
                    tool_whitelist=["lookup_note", "compare_note"],
                    knowledge_scopes=["notes"],
                ),
            ),
            user_id=DEFAULT_USER_ID,
        )
    return service


@pytest.fixture
def registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(list_roles)  # kernel tool: domain=None
    reg.register_many([lookup_note, compare_note], domain="notes")
    return reg


@pytest.fixture
def all_tools() -> list[BaseTool]:
    return [list_roles, lookup_note, compare_note]


def model_rows(payload: dict[str, object]) -> list[dict[str, object]]:
    """把 `GET /api/settings/models` 的分组视图摊平成"行"，给按行断言的用例用。

    放在 conftest 是因为契约只有一个视图（`providers`）：以前响应里还并排放着一份平铺
    `backends`，界面切完就删了 —— 测试不该为了少敲几行键而把那个双形状契约续命。
    摊平时把组上的凭据（provider/base_url/has_key/key_masked）挂到行上，正是"key 属于组"
    这件事在数据结构上的样子。
    """
    rows: list[dict[str, object]] = []
    for group in payload.get("providers", []):  # type: ignore[union-attr]
        for model in group["models"]:
            rows.append(
                {
                    **model,
                    "provider": group["provider"],
                    "provider_id": group["id"],
                    "base_url": group["base_url"],
                    "has_key": group["has_key"],
                    "key_masked": group["key_masked"],
                }
            )
    return rows


def _chroma_registry() -> dict | None:
    """chroma 的进程级 system 注册表（拿不到 = 没装 chromadb，返回 None 让判据退化成不判）。"""
    try:
        from chromadb.api.client import SharedSystemClient
    except Exception:  # noqa: BLE001 - 本机没装 chromadb 的测试环境
        return None
    return getattr(SharedSystemClient, "_identifier_to_system", None)


_CHROMA_REGISTRY_CACHE: list[dict | None] = []


def _chroma_registry_cached() -> dict | None:
    """`_chroma_registry()` 的会话级缓存（2026-12-23）。

    它原本由 autouse 夹具每例调用一次 ⇒ `-n 4` 下 ~640 用例各 import 一遍 chromadb。
    `SharedSystemClient` 是模块级单例，同一进程内拿到的永远是同一张 dict，缓存不改变语义；
    chromadb 缺席那条腿的 None 同样稳定（没有"进程内中途装上"的路径）。
    """
    if not _CHROMA_REGISTRY_CACHE:
        _CHROMA_REGISTRY_CACHE.append(_chroma_registry())
    return _CHROMA_REGISTRY_CACHE[0]


@pytest.fixture(autouse=True)
def _no_chroma_system_leak():
    """用例里新开的 chroma system，结束时统一摘掉（`R102-74`）。

    chroma 本地客户端把 system 记在进程级注册表 `SharedSystemClient._identifier_to_system`
    里（键是 persist_directory），而实测 **`del` 客户端不会摘掉它**（注册表仍是 1），
    只有 `Client.close()` 会。所以每开一个 `KnowledgeBase` 而没人收尾，就往这张表里堆一格，
    sqlite 句柄与后台建索引的线程池都常驻。10-03 的探针（`build/probe_chroma_flake.py`）
    证明"同一进程里并存多格 system"正是 `R102-41` 那记 `Nothing found on disk` 的复现形状。

    放在 conftest 而不是每个用例里手写 `close()`：漏一个就是一格，而漏的那个**不会自己报告** ——
    这正是本仓那一族"注释传知识传两处就停"的形状。
    """
    registry = _chroma_registry_cached()
    before = set(registry) if registry is not None else set()
    yield
    if registry is None:
        return
    for ident in [k for k in registry if k not in before]:
        system = registry.pop(ident, None)
        if system is not None:
            with contextlib.suppress(Exception):
                system.stop()


# --------------------------------------------------------------- R102-41 失败时刻的现场
_SCRIPTS_DIR = pathlib.Path(__file__).resolve().parents[1] / "scripts"
BUILD_DIR = pathlib.Path(__file__).resolve().parents[1] / "build"
# 取证层住 forensics/（脚本分层后各归其层）；签名清单与门禁共用同一份。
_FORENSICS_DIR = _SCRIPTS_DIR / "forensics"


#: R1031-03 心跳：**最近一次被钩子调用的用例/阶段**。住在内存里而不是盘上 ——
#: 从前每条用例在 `setup` 那一拍同步写一次文件（~640 用例 × `-n 4` 同目录同文件名竞争），
#: 而它的用途只有"证明钩子被调过 + 记下最后在跑的那条"。落盘时机见 `_flush_heartbeat`：
#: 出现失败时立刻落，会话收尾时无条件再落一次（绿跑也留一枚）。
_HEARTBEAT_LAST = ""
_HEARTBEAT_FILE = BUILD_DIR / "r102-41-hook-heartbeat.txt"


def _flush_heartbeat() -> None:
    """把内存里那枚心跳落到 `build/`。取不到任何内容时**什么都不写**（不留空文件骗人）。"""
    if not _HEARTBEAT_LAST:
        return
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    _HEARTBEAT_FILE.write_text(_HEARTBEAT_LAST, encoding="utf-8")


def _worker_tag(config: pytest.Config) -> str:
    """心跳里的跑者标识：串行跑是 `serial`，xdist worker 是 `gw0`/`gw1`…。

    从前直接 `getattr(config, "workerinput", "serial")` —— 在 xdist worker 里
    `workerinput` 是**一整个 dict**（含 `mainargv` 全量命令行），f-string 会把几百字符的
    序列化字典印进心跳文件，把"最后在跑的是谁"这条唯一的信息淹掉。只取 `workerid`。
    """
    info = getattr(config, "workerinput", None)
    if not isinstance(info, dict):
        return "serial"
    return str(info.get("workerid") or "?")


# scripts/ 本体也要在 sys.path 上（2026-10-31 收口）：从前只有各个用例自己
# `sys.path.insert(0, ROOT/"scripts")`，于是"按 importlib 加载项目侧脚本"的那一族
# 测的是**文件顺序** —— 整套跑时恰好有别的用例先把 scripts/ 塞了进去才绿。
# 顺序依赖的绿比红贵。（门禁 runner 迁到 dev-skills/ 后仍有一族按路径加载它，见
# tests/unit/test_gate_*.py 的 `_load_gate()`。）
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
if str(_FORENSICS_DIR) not in sys.path:
    sys.path.insert(0, str(_FORENSICS_DIR))

import chroma_flake_evidence as _flake  # noqa: E402  （取证层与门禁共用同一份签名清单）


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call: Any) -> None:
    """命中在册的 chroma 偶发时，把"元数据说在、盘上没了"那一份现场钉进 `build/`。

    为什么挂在 makereport 而不是用例里：这发偶发**不可请求**（约 1.3-2%/轮），而它一红，
    `tmp_path` 在会话收尾时就被回收了 —— 于是每次红完只剩同一句 `Nothing found on disk`，
    十五批取证批批从头。台账要的正是"一次带 chroma 侧状态的现场"（`R102-41`），这一步给它。

    **R1031-03 心跳标记（2026-10-31）**：10-29/10-30 的每一次 CI 命中里，CI 都打印
    "没有任何 r102-41 现场文件"——钩子在单元测试里直接调用能落盘（tests/unit/
    test_chroma_flake_evidence.py 钉着），在真实 pytest 里却**一份现场都没落过**。
    "钩子没被调用"与"被调用但没落盘"两种死法在日志里长得一模一样，十五批取证就是
    这么批批从头的。入口先落一份心跳（带 worker 与阶段），让下次取证第一眼就能把
    两种死法分开。

    **2026-12-23 再改（每例同步写盘的代价）**：心跳改为先在内存里记（`_HEARTBEAT_LAST`），
    只在两处落盘 —— ① 本函数里出现任何失败（`call.excinfo is not None`）时立刻落；
    ② `pytest_sessionfinish` 收尾无条件落一次。绿跑结束时盘上**仍有一枚心跳**
    （"钩子确实被调用过"照样能证），只是不再每条用例都写文件。

    **2026-12-23 修掉的真缺陷（这才是"一份现场都没落过"的机制）**：本钩子原本挂
    `@pytest.hookimpl(trylast=True)`。而 `pytest_runtest_makereport` 是
    **`firstresult=True`** 的钩子 —— 第一个返回非 None 的 impl 结束整轮调用。
    pytest 自带的 `_pytest.runner.pytest_runtest_makereport` 永远会返回一个 `TestReport`，
    而 `trylast` 把它排到**最后** ⇒ 本函数在真实 pytest 里**从未被执行过一次**
    （`tests/unit/test_chroma_flake_evidence.py` 里那些用例是直接调函数，所以照样绿）。
    `trylast` 的初衷是"别抢在 pytest 打报告之前"，但 firstresult 钩子上的"最后"等于"永不"。
    改 `tryfirst=True`：不返回值（返回 None 不短路），先记心跳/落现场，再让 runner 照常出报告。

    **2026-10-09 改掉的两处（原来是两处叠着的缺陷，实测都在这发偶发身上）**：

    ① 从前有一句 `if call.when != "call": return`，理由是"setup 里的错通常是夹具自己的问题"。
       这个闸门是**多余的、而且是错的**：多余因为签名判据本来就会把"不是那一发"的挡掉；
       错因为 run 37860489135 的 Windows 臂那次 chroma `(code: 5) database is locked`
       **正是发生在 setup**（`ERROR at setup of test_…`，fixture 里建 client 就炸了）——
       守卫在它最该起作用的那一形状上失明，"红跑不许没有现场"当场落空。现在**只由签名决定**。

    ② 从前喂判据的是 `str(exc)`，而 `CHROMA_FLAKE_SIGNATURES` 里有一条是**类名**
       （`chromadb.errors.InternalError`）—— `str()` 永远不含自己的类名 ⇒ 那一条签名
       在这个调用点上**物理不可能命中**（实测：同一发偶发，门禁 wrapper 读的日志含类名行 ⇒
       认；钩子读 `str(exc)` ⇒ 不认）。这就是"两台机器各读半张"的**真机制**，
       而它的解不是"两处各写一份判据"（判据早已共用），是让两处**读到语义相同的文本**：
       这里补上限定类名，与 pytest 打报告时的那一行同形。
    """
    global _HEARTBEAT_LAST
    try:
        # 2026-12-22（报告 P1-6）：从前每条用例在 setup/call/teardown 三拍各写一次心跳
        # （~640 用例 × 3 次同步写盘）。心跳的用途是"证明钩子被调过 + 记下最后一个在跑的
        # 用例/阶段"，所以 PASS 的用例只需 setup 那一拍留一枚；失败的那一拍再覆盖一次，
        # 好让取证看到真正出事的阶段。省掉的是每条用例后两拍的写盘。
        # 2026-12-23：连 setup 那一拍也不再同步写盘，只更新内存；落盘见 `_flush_heartbeat`。
        if call.when == "setup":
            _HEARTBEAT_LAST = f"{item.nodeid} {call.when} worker={_worker_tag(item.config)}\n"
    except Exception:  # noqa: BLE001 - 心跳只服务取证，绝不反向影响测试本身
        pass
    if call.excinfo is not None:
        try:
            # 红的那一拍覆盖一次，让取证看到真正出事的阶段，并立刻落盘。
            _HEARTBEAT_LAST = f"{item.nodeid} {call.when} worker={_worker_tag(item.config)}\n"
            _flush_heartbeat()
        except Exception:  # noqa: BLE001 - 心跳只服务取证，绝不反向影响测试本身
            pass
    if call.excinfo is None:
        return
    exc = call.excinfo.value
    try:
        kind = f"{type(exc).__module__}.{type(exc).__qualname__}"
        text = f"{kind}: {exc}"
    except Exception:  # noqa: BLE001 - 取证层不能因为异常没法 str 就崩掉整趟
        return
    if not _flake.hits_signature(text):
        return
    roots: list[pathlib.Path] = []
    tmp = getattr(item, "funcargs", {}).get("tmp_path")
    if isinstance(tmp, pathlib.Path):
        roots.append(tmp)
    path = _flake.dump_evidence(BUILD_DIR, item.nodeid, text, extra_roots=roots)
    phase = "" if call.when == "call" else f"（{call.when} 阶段）"
    print(f"[R102-41 现场] 命中在册 chroma 偶发{phase} ⇒ 盘上形状落到 {path}")


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """会话收尾无条件落一次心跳（2026-12-23）。

    心跳从"每例同步写盘"改成内存 + 按需落盘之后，这里补上那条"绿跑也得留下一枚"的腿：
    没有它，全绿的会话结束时盘上是空的 —— 那正是 R1031-03 里"钩子没被调用"与
    "被调用但没落盘"两种死法重新分不开的形状。`exitstatus` 不参与判断（红了前面已经落过，
    这里覆盖成同值也无害）。`_HEARTBEAT_LAST` 为空（一条用例都没跑）时什么都不写。
    """
    with contextlib.suppress(Exception):
        _flush_heartbeat()
