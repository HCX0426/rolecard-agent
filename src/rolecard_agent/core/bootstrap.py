"""装配根（bootstrap）：内核、它的服务、图与调度器的唯一组装点。

为什么存在（架构审计报告 §0 / §7）：这些装配步骤原先写在 `api/main.py::create_app` 里，
于是"装配一个能对话的内核"这件事**只有起 HTTP 服务才能做**。C/S 桌宠壳、评测脚本、冒烟
脚本要的其实是同一套东西（建库 → 播种 → 实例化服务 → 建图 → 可热重建），而它们都不该
import FastAPI。抽出来之后 `api/main.py` 只剩 HTTP 绑定：路由、中间件、鉴权、静态托管、
生命周期。

本模块**不知道任何具体域**：域名单、各域查询服务、域种子角色与工具注册表都由宿主注入
（`domains` / `query_services_factory` / `domain_seed_roles` / `registry_factory`）。这既是
分层的硬要求（`check_core_no_domain_token` 会拦下 core 里出现域专名），也让"哪些域存在"
继续只有一个声明处（`domains/registry.py` 的目录枚举，2026-10-04 审查快照的域机制条目）。

热重建（`Runtime.rebuild`）的并发纪律沿用原实现：**构建在锁外、换装在锁内**。两个并发
重建各自完整构建（后写者胜出，浪费但正确），而三个可变引用 + 模型缓存的换装是单个临界区
—— 杜绝"新图配旧知识库"这种中间态被 SSE 请求看到。可变状态只有 `Runtime` 这一份，
宿主（`api.deps.AppContext`）一律读穿，所以不存在"两处各存一份、其中一处忘了换"的可能。
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, cast

from rolecard_agent.base.audit import AuditTrail
from rolecard_agent.base.identity import ensure_identity_row, resolve_instance_identity
from rolecard_agent.base.observability import TraceEvent, Tracer, logline, make_tracer
from rolecard_agent.base.paths import user_data_root
from rolecard_agent.config import ChatModelNotSet, Settings

# P2-1 Assembler 刀（2026-10-09）：装配件形状与装配/热重建的实现住 `core/assembler.py`
# （bootstrap → assembler 单向；Runtime 的形状在 assembler 只以 Protocol 出现 —— 依赖方向
# 那把尺子连 TYPE_CHECKING 反指都算环，首版就是这么被它抓的）。
from rolecard_agent.core import assembler, runtime_settings
from rolecard_agent.core.agent.graph import build_model
from rolecard_agent.core.agent.nodes import ChatLike

# 装配件形状的家在 assembler；这里**再导出**（deps / main / tests 的
# `from core.bootstrap import Assembly` 一行不改 —— 它们要的是这个名字，不是这个住址）。
from rolecard_agent.core.assembler import (  # noqa: F401
    Assembly,
    RegistryFactory,
)
from rolecard_agent.core.common.approvals import ApprovalService, sweep_interrupted
from rolecard_agent.core.domain.domain_service import DomainQueryService
from rolecard_agent.core.ingest.ingestion import IngestionService
from rolecard_agent.core.ingest.knowledge_sources import KnowledgeSourceStore
from rolecard_agent.core.model_settings import ModelSettingsService, client_style
from rolecard_agent.core.models.model_resolver import ModelResolver
from rolecard_agent.core.models.services import ServiceEndpointService
from rolecard_agent.core.plugins import PluginService, seed_plugin_rows
from rolecard_agent.core.retention import run_retention
from rolecard_agent.core.storage.checkpointer import make_checkpointer
from rolecard_agent.core.storage.migrations import MIGRATION_PLAN
from rolecard_agent.core.telemetry.probes import ollama_keep
from rolecard_agent.core.tools.registry import ToolRegistry
from rolecard_agent.rag.retriever import KnowledgeBase
from rolecard_agent.roles.models import RoleCard
from rolecard_agent.roles.service import RoleCardService
from rolecard_agent.storage.db import (
    RETENTION_BACKUP_DIRNAME,
    SqlConnection,
    ThreadLocalConnection,
    connect_threadlocal,
)
from rolecard_agent.storage.db import bootstrap as apply_schema

EnabledDomains = Callable[[], list[str]]


def heal_knowledge_sources(
    knowledge: KnowledgeBase, conn: SqlConnection, *, tracer: Tracer | None = None
) -> int:
    """投影表的一次性种子（`R102-55` 根治的迁移半边）：把**存量**分块的来源补进表。

    为什么需要：投影表是新加的读侧事实面，而两个真根上都已经有分块 —— 安装根的
    `elysia_lore`（16 条；走的是旁路导入，**没有 ingestion 台账**）与 dev 根的一批旧上传
    （台账在 09-30 清过，如今 0 行）。不做种子，概览页这些来源会当场消失。
    判据：某作用域"投影里没有名字、chroma 里有分块" ⇒ 扫一次它的元数据回填；
    空集合反过来清掉投影里的残留行（自愈）。种子跑过之后这里只花 list + count + 点查。
    返回本次回填的行数（0 = 无事可做）；真回填过才 emit 迁移事件（`R102-64` 的口径）。

    分块数与来源元数据都走只读 sqlite 账本（`collection_counts` / `source_pairs`），
    所以**整条开机种子路径都不导入 chromadb、不起客户端** —— 一次性回填也不再进入
    原生绑定，避免 Windows 并行测试里 chroma Rust 层的偶发 access violation。
    """
    store = KnowledgeSourceStore(conn)
    seeded = 0
    for scope, count in knowledge.collection_counts():
        if count == 0:
            store.forget_scope(scope)
            continue
        if store.names(scope):
            continue
        for source_key, name in knowledge.source_pairs(scope):
            store.remember(scope, source_key, name)
            seeded += 1
    if seeded and tracer is not None and hasattr(tracer, "emit"):
        tracer.emit(TraceEvent(event="knowledge_sources_seeded", detail={"rows": seeded}))
    return seeded


@dataclass(frozen=True, slots=True)
class GatewayContext:
    """交给宿主"主动开口接线工厂"的那几件**只读**引用。

    与 `Assembly` 同一条理由：接线只需要这几件，不该拿到能换图、能触发重建的可变运行时。
    `identity` 是闭包而不是值 —— 实例主人的解析只留 `Runtime.identity` 那一处。
    """

    conn: ThreadLocalConnection
    tracer: Tracer
    plugins: PluginService
    state: dict[str, Any]
    identity: Callable[[], str]


class BackgroundTask(Protocol):
    """宿主注册给内核的后台任务**形状**（内核只认两个动作，不认它是什么功能）。

    为什么要有这一格（2026-10-04 审查快照"后台任务改宿主注册"）：主动开口的调度器是一件
    **产品功能**，从前由装配根自己 new 出来 —— 于是内核认识这个功能，而快照要的终态是
    `features/` 单向依赖 core。把形状收到"能 start / 能 stop"这一层，内核就只负责统一
    启停与**退出顺序**（先 stop 再关连接，R26 那族停机竞态），功能归宿主接线。
    """

    def start(self) -> None: ...

    def stop(self) -> None: ...


class ProactiveGatewayLike(Protocol):
    """主动开口的投递与会话上下文那一族的**形状**（同上，但四个方法都是内核自己要用的）。

    内核确实要用它：图装配时的 `memory_provider`（本轮她该看见什么）与端点/调度器读的
    三个上下文取法。所以不能像调度器那样只在宿主用 —— 那就得让内核反向 import 功能。
    解法与 `BackgroundTask` 同一形状：**内核只认这四下**，实现在 `features/proactive.py`，
    由宿主经 `build_runtime(proactive_factory=…)` 交进来。四下的语义（checkpoint 是唯一
    真相 / 投递不跑图 / 本轮主人显式传）写在实现那侧。
    """

    def chat_memory(
        self, role_id: str | None, thread_id: str | None, user_id: str | None = None
    ) -> str: ...

    def recent_lines(self, role_id: str, *, limit: int = 6) -> str: ...

    def recent_window(self, role_id: str, *, limit: int = 8) -> str: ...

    def deliver(self, role: RoleCard, text: str) -> str | None: ...


@dataclass
class Runtime:
    """装配完成的内核运行时。可变量（state / knowledge / registry）只有这一份。"""

    #: 进程构建期的 env 快照（鉴权档位、数据路径等只能重启生效的项从它读）。
    env_settings: Settings
    assembly: Assembly
    model_settings: ModelSettingsService
    services: ServiceEndpointService
    knowledge: KnowledgeBase
    registry: ToolRegistry
    approvals: ApprovalService
    #: 端点/图共享的可变槽位：graph / effective / default_model。
    state: dict[str, Any]
    registry_factory: RegistryFactory
    model_factory: Callable[..., ChatLike] = build_model
    checkpointer: Any = None
    #: **宿主注册**的后台任务（名字 → 任务；名字由宿主定，内核不认识任何功能）。
    #: 内核不建、也不认识它们（2026-10-04 审查快照"后台任务改宿主注册"那一格）：这里只
    #: 留"统一启停"与"退出前逐个 stop 排在关连接之前"那条承重顺序（R26 的停机竞态）。
    background: dict[str, BackgroundTask] = field(default_factory=dict, repr=False)
    #: `start_background` 只认第一次（见该方法 docstring 里"两条循环"那条症状）。
    _background_started: bool = field(default=False, repr=False)
    rebuild_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    #: 模型解析那一格（两份缓存 + 代数）搬进 `core/models/model_resolver.py`（2026-10-04 审查
    #: 快照里"Runtime 单对象多职责"那一格）：本对象只留 `effective_for` /
    #: `resolve_role_model` 两个**转调**方法（对外形状不变，调用方与代数测试零改）。
    #: 装配末尾在 `build_runtime` 里挂上（它要读实例主人那份配置，构造期还没有）。
    models: ModelResolver = field(init=False, repr=False)
    #: 主动开口的投递与会话上下文那一族（`recent_lines` / `recent_window` / `deliver` /
    #: `chat_memory`）的**实现**住在 `features/proactive.py`：本对象只认 `ProactiveGatewayLike`
    #: 那个形状，实例由宿主经 `build_runtime(proactive_factory=…)` 交进来（同一格的调度器
    #: 走 `register_background`）。本对象只留**转调**，调度器与端点的调用形状不变。
    proactive: ProactiveGatewayLike = field(init=False, repr=False)

    # -- 稳定引用的读穿 ------------------------------------------------------
    #
    # 从前这里有 7 个 `assembly.*` 转调门面（conn / roles / audit / plugins / ingestion /
    # tracer / query_service / candidate_ids 共 8 名成员）。P2-1「门面收掉」那刀（2026-10-09）
    # 把它们删了：调用方一律走 `rt.assembly.conn` / `runtime.assembly.queries[...]` ——
    # Assembly 本来就是"装配完成后那几件只读引用"的容器（它自己的 docstring 说的），
    # Runtime 再转调一遍 = 同一句"稳定引用"两张事实面，41 个调用点改完后全部直读容器。
    # **模型与网关那两族转调刻意保留**（`effective_for` / `resolve_role_model` / `role_models`
    # / `chat_memory` / `deliver_proactive` / `proactive_recent_*`）：它们是行内验收
    # "代数测试不改一行仍绿"的承重面（R28-05 那条代数钉在 `runtime.role_models` 上），
    # 不是本刀的对象。`identity` 是实例主人解析的唯一出处，也留。
    #
    # `candidate_ids` 是例外：它不是"读穿一个引用"而是转调 assembler 的纯函数
    # （`assembler.candidate_ids(self.services, key)`），保留方法形状 —— deps 端点用它。

    @property
    def identity(self) -> str:
        """**这台实例的主人**（`IDENTITY_USER_ID`，空=本机那份）。

        后台那条链（主动开口的投递、图里的域工具）没有"这次请求"可问，读的就是这一个。
        请求级的解析以它为底（`AppContext.current_user()`），两层的关系写在
        `base/identity.resolve_instance_identity` 的 docstring 里。**保留**：实例主人解析
        的唯一出处（`build_runtime` 的两处闭包与 assembler.rebuild 都读它），不是读穿门面。
        """
        return resolve_instance_identity(self.env_settings)

    @property
    def effective(self) -> Settings:
        """叠加了模型页配置与「运行环境」覆盖之后的**有效**配置 —— `state["effective"]` 的读穿。

        从前它是两个家：本对象上一个字段、`state` 里一个槽位，`rebuild` 的临界区里各写
        一遍 —— 漏写任何一个就是"热重建后有人读到旧配置"的静默接缝。单一事实面收进
        `state` 共享槽位（`ModelResolver` 与宿主网关本来就从那里读），这里只留读穿形状，
        `assembler.rebuild` 因此只写一处。api 层的调用方走 `AppContext.settings`（同源）。
        """
        return self.state["effective"]

    def candidate_ids(self, key: str) -> list[str]:
        return assembler.candidate_ids(self.services, key)

    def query_service(self, domain_id: str) -> DomainQueryService:
        """按域 id 取**该域自己的**查询服务 —— 缺域就 loud，不回落到别的域。

        为什么不留一个"唯一查询服务"的属性：v1 只有一个富域时那样写省事，但第二个域
        一来它就变成"谁碰到谁拿走"的共享槽（拿错域的服务 = 读写落进另一套表）。域名单
        来自宿主注入的映射，本模块仍然不认识任何域名。**保留方法而非删掉**：它有真逻辑
        （缺域 loud 的 KeyError 措辞是判据），不是一个纯读穿。
        """
        try:
            return self.assembly.queries[domain_id]
        except KeyError:
            raise KeyError(
                f"域 {domain_id!r} 没有查询服务（已装配：{sorted(self.assembly.queries)}）"
            ) from None

    # -- 模型解析与图 --------------------------------------------------------

    def effective_for(self, user_id: str | None = None) -> Settings:
        """**这一次模型调用花谁的 key** 的那份有效配置（转调 `ModelResolver`）。

        实现与它买的那两条纪律（按人取凭据 / 缓存代数）都在 `core/models/model_resolver.py`；
        这里保留方法本身，是因为它是 Runtime 的稳定对外形状（节点、调度器、端点都调它），
        拆职责不该让调用方跟着搬家。
        """
        return self.models.effective_for(user_id)

    def resolve_role_model(
        self,
        backend_name: str | None,
        temperature: float | None = None,
        *,
        user_id: str | None = None,
    ) -> ChatLike:
        """US-8：角色声明了后端名 → 按名解析；未声明 → 默认模型（转调 `ModelResolver`）。

        凭据按本轮主人取、未知后端降级留痕、缓存代数挡旧值 —— 三条都住在
        `core/models/model_resolver.py::resolve_role_model`，本方法只是门面。
        """
        return self.models.resolve_role_model(backend_name, temperature, user_id=user_id)

    @property
    def role_models(self) -> dict[tuple[str, str | None, float | None], ChatLike]:
        """角色级模型缓存的**只读穿**（转调 `ModelResolver`）。

        为什么留这一格而不是让调用方去摸 `models.role_models`：缓存本体搬了家，但钉它
        那条纪律的代数测试（`R28-05`，`test_an_inflight_build_...`）不该跟着搬 —— 拆职责
        的验收就是"守语义的用例一行不改仍然绿"。写路径只有 `models` 自己与 `rebuild`。
        """
        return self.models.role_models

    def chat_memory(
        self, role_id: str | None, thread_id: str | None, user_id: str | None = None
    ) -> str:
        """这一轮她该看见什么：记忆 + 最近主动说过的原话（转调宿主交进来的网关实现）。

        `user_id` 是**本轮主人**（图从 `state["user_id"]` 现传；None = 老线程/直连门面，
        实现侧落实例主人）。回声那半边的全部道理（为什么补、什么时候**不**补）住在
        `features/proactive.py::chat_memory`；这里是图装配用的挂点。
        """
        return self.proactive.chat_memory(role_id, thread_id, user_id)

    # -- 热重建 --------------------------------------------------------------
    #
    # `build_graph` 与 `rebuild` 的实现搬进 `core/assembler.py`（P2-1「Runtime ≤150」那刀的
    # Assembler 半边，2026-10-09）：类上只留**绑定转调**（形状不变，`deps.rebuild_runtime`
    # 返回的正是这个绑定；`build_runtime` 构造序里的 `runtime.build_graph(...)` 也照旧）。
    # 实现的搬移注释与全部判据编号（R28-05 / R26 等）现在住 assembler 那边。

    def build_graph(self, model: ChatLike, registry: ToolRegistry, eff: Settings) -> Any:
        return assembler.build_graph(self, model, registry, eff)

    def rebuild(self) -> None:
        assembler.rebuild(self)

    # -- 进程生命周期（宿主在自己的启动/退出路径里调用）------------------------

    def register_background(self, name: str, task: BackgroundTask) -> None:
        """宿主把一件后台任务交给内核**统一启停**（名字由宿主定，内核不认识功能）。

        为什么不在装配根里 new 调度器：那是把一件产品功能焊进内核（快照"后台任务改宿主
        注册"那一格）。内核在这里只买两样东西：统一的 start/stop 入口，以及**退出顺序**
        —— 必须"先 stop 任务、再 checkpoint/关连接"（R26 那族停机竞态：一次 tick 里
        有真模型调用与 `graph.update_state` 写库，先关连接就是让它往已关的连接上写）。
        """
        self.background[name] = task

    def background_task(self, name: str) -> BackgroundTask | None:
        """按名字取宿主注册的那件后台任务（没注册 = None，不猜也不报错）。

        探针脚本用它拿调度器跑单次 tick；名字是宿主注册时给的那个 —— 内核不持有功能名。
        """
        return self.background.get(name)

    def start_background(self) -> None:
        """起宿主注册的全部后台任务；按配置决定要不要把默认本地模型预热进显存。

        **幂等**：从前那份惰性构造顺带挡住了重复启动，改成注册表之后这层得自己守住 ——
        同一个任务被 start 两次就是两条循环（两个调度器各 tick 各写库，症状是"同一句
        主动消息冒两遍"，与 R26-40 那族同形）。预热那一路同理，只跑一次。
        """
        if self._background_started:
            return
        self._background_started = True
        for task in self.background.values():
            task.start()
        if self.env_settings.model_pin_on_startup:
            threading.Thread(target=self.pin_default_model, daemon=True).start()

    def pin_default_model(self) -> None:
        """启动即预热默认模型：仅本地 Ollama(native) 有意义，按后端配置的 num_ctx
        以 keep_alive=-1 常驻。best-effort —— Ollama 没起 / 默认是云端 / 未配默认后端 /
        任何异常都静默跳过，绝不阻断启动或抛到请求路径。
        """
        with contextlib.suppress(Exception):
            backend = self.effective.backend(None)  # 未配默认 → KeyError，被 suppress 吞掉
            if client_style(backend.provider) == "native":
                ollama_keep(backend.base_url, backend.model, -1, num_ctx=backend.num_ctx)

    # -- 主动开口的投递与会话上下文（转调宿主交进来的网关实现）--------------------
    #
    # 实现与它买的那些道理（checkpoint 是唯一真相 / 不跑图 / 拿不到锁就不投但不算丢 /
    # 本轮主人现取）都住在 `features/proactive.py`。这里留门面，是因为它们是调度器、端点与
    # 探针脚本的稳定调用形状 —— 拆职责不该让调用方跟着搬家。

    def proactive_recent_lines(self, role_id: str, *, limit: int = 6) -> str:
        return self.proactive.recent_lines(role_id, limit=limit)

    def proactive_recent_window(self, role_id: str, *, limit: int = 8) -> str:
        return self.proactive.recent_window(role_id, limit=limit)

    def deliver_proactive(self, role: RoleCard, text: str) -> str | None:
        return self.proactive.deliver(role, text)

    def shutdown(self) -> None:
        """释放本运行时持有的资源：sqlite 连接、知识库的 httpx 客户端、调度线程。

        对话线程池（`api/chat.py` 的模块级 `_CHAT_POOL`）**不在这里关**：它是进程级对象，
        在一个运行时的收尾里关掉它，会让同进程里后续创建的运行时全部拿不到线程池
        （测试就是这么互相干扰的）—— 它的释放放在真实的进程退出路径
        （`scripts/run_api.py` 里 uvicorn.run 返回之后）。
        """
        # **顺序承重**：先停全部宿主注册的任务，再做 WAL checkpoint 与关连接。一次 tick 里
        # 有真模型调用与 `graph.update_state` 写库，先关连接就是让它往已关的连接上写
        # （`scheduler.stop` 自带 join，见 R26 那族停机竞态）。
        for task in self.background.values():
            task.stop()
        # 关掉之前先把 WAL 落回主库（`R28-16` 的另一半）：自动检查点只在**有写**时触发，
        # 而一台闲置的机器可能连着两天不再写一笔 —— 那近两天的数据就一直只活在 -wal 里，
        # 而 -wal 坏掉等于那两天全没（备份走的是 sqlite `backup()`，它读得到 WAL，所以
        # **备份不受影响**，受影响的是"盘坏 / 文件被删"这一条）。正常退出路径上做一次
        # `TRUNCATE`，界面上就回到"主文件是最新的、WAL 是空的"这个可判断的形状。
        # ⚠️ 但**别把这件事只指望在这里**（`R28-48`）：这台机器的发版形态没有一条退出路径跑得
        # 到这一行 —— 壳自己退出与安装包关旧进程都是 `taskkill /T /F`（硬杀），跑不到 lifespan
        # 的 `finally`。真正天天兑现的那一次在启动：`checkpointer.truncate_wal_at_boot`。
        # 这里留着，管的是能走到这一步的另外两条路（POSIX 的 SIGTERM、开发态 Ctrl+C）。
        with contextlib.suppress(Exception):
            self.assembly.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        with contextlib.suppress(Exception):
            self.assembly.conn.close()
        with contextlib.suppress(Exception):
            if hasattr(self.knowledge, "close"):
                self.knowledge.close()


def build_runtime(
    *,
    domains: Sequence[str],
    query_services_factory: Callable[[SqlConnection], Mapping[str, DomainQueryService]],
    registry_factory: RegistryFactory,
    proactive_factory: Callable[[GatewayContext], ProactiveGatewayLike],
    sqlite_path: Path | None = None,
    env_settings: Settings | None = None,
    model: ChatLike | None = None,
    model_factory: Callable[..., ChatLike] | None = None,
    tracer: Tracer | None = None,
) -> Runtime:
    """装配内核：建库 → 播种 → 服务实例化 → 知识库/注册表/图 → 可热重建的 `Runtime`。

    `domains` / `query_services_factory` / `registry_factory` /
    `proactive_factory` 由宿主给出（本模块不认识任何具体域，也不认识任何产品功能）：各域的
    查询服务以**工厂**传入（它要拿装配过程中建好的连接），域种子角色是**已经聚合好的一沓
    卡**（宿主从各域 `SPEC.seed_roles` 聚出来，见 `domains.registry.domain_seed_roles`）——
    这些刻意**没有默认值**：给个默认就等于允许某个宿主"忘了接"而没有任何声音，那是本项目
    最不接受的静默降级。`proactive_factory` 拿一个 `GatewayContext`（装配到这里都建好了的
    那几件只读引用），交回实现 `ProactiveGatewayLike` 的对象 —— 主动开口的实现在
    `features/`，内核只认形状。
    `sqlite_path` 可注入便于测试用临时库，省略时回退 `Settings.sqlite_path`。
    `model` / `tracer` / `model_factory` 同理：测试注入替身即可全离线跑通对话链路
    （本项目铁律：测内核行为，不测 LLM 本身）。`model_factory` 会在**默认模型构建、
    角色级路由解析、热重建**三处被调用，省略时用 `core.graph.build_model`。
    """
    settings = env_settings or Settings.from_env()
    db_path = sqlite_path or settings.sqlite_path
    # `connect_threadlocal` 而不是 `connect`：同一进程里 HTTP 端点与图执行会并发使用这个
    # 对象，而 sqlite3 连接不是线程安全的。对外仍表现为"一条连接"（见 storage/db.py）。
    conn = connect_threadlocal(db_path)
    # 每个 REGISTERED 域的 schema 都建好，表因此永远存在，重新启用插件无需 DDL。
    # 搬层那一步由装配根交给 storage（`R102-08`）：内核认识自己的上层形状，storage 不必
    # 反过来 import core —— 全仓那条唯一的模块级真环就此断开。
    # `plan` 是业务迁移的**全部**（清重 / 滞留自愈 / 整表重建 / 搬层）：步骤的清单与顺序
    # 住在 `core/storage/migrations.py`，storage 只认这个形状（P1-6 的 split-brain 收口）。
    apply_schema(conn, enabled_domains=domains, plan=MIGRATION_PLAN)
    seed_plugin_rows(conn, domains)
    # 出厂卡也有主人：这台实例的主人（`IDENTITY_USER_ID`，空=本机那份）。§4.1 的"两份完整
    # 数据集"落到角色卡上就是这句 —— 每张卡都有归属，读路径只认 `RoleCards` 那个按人过滤的视图。
    owner = resolve_instance_identity(settings)
    # 外键要有对象可指：演示身份 + **这台实例的主人**各一行（同一枚名字时第二次是空转）。
    # 只种演示身份的那一版，在 `IDENTITY_USER_ID` 真的指向第二个人时会让 `POST /api/session`
    # 当场 IntegrityError —— 见 `base/identity.py` 里那句"为什么实例主人也要走这里"。
    ensure_identity_row(conn)
    ensure_identity_row(conn, owner)
    # 终态兜底的崩溃半边（`R102-47`）：进程在命令执行期间被硬杀（本仓装机路径就是
    # `taskkill /F`）没有异常可接，approved 行会永远挂着 —— 开机一次清扫把它收成
    # done + error，模型读到"执行结果丢失"而不是永久的"正在执行"。
    sweep_interrupted(conn)
    audit = AuditTrail(conn)
    roles = RoleCardService(conn)
    roles.seed_builtins(user_id=owner)
    # 域角色**不再开机播种**（2026-10-31 用户拍板："默认的只有通用助手才是常驻的"）——
    # 开机自动种 = 用户删掉的角色每次重启都回来（真机实测复现过）。机制保留在
    # `seed_domain_roles`（显式调用仍然可用：init 流程或测试自己决定要不要）。
    # 域能力不依赖种子卡：工具白名单归角色管，用户建卡勾上就能用。
    plugins = PluginService(conn, known_plugins=domains)
    ingestion = IngestionService(conn)
    model_settings = ModelSettingsService(conn)
    services = ServiceEndpointService(conn, owner=owner)
    # 一次性播种默认服务端点行（幂等）：此后「服务」页是后端的唯一事实面。
    services.seed_once()
    # env 后端播种进模型设置表（幂等，此后操作员在 UI 里改），再归一历史行的 provider。
    model_settings.seed_from_env(settings, user_id=owner)
    model_settings.normalize_providers()
    # 轨迹器先于注册表：`search_knowledge` 闭包要持有它，否则 rag_search / rerank_fallback
    # 两个事件永远不会被 emit（审查报告 M3）。
    resolved_tracer = tracer or make_tracer(settings)
    # 有效配置 = 模型页（DB）配置 ⊕ 运行环境覆盖。必须先于知识库与注册表构建：嵌入器、
    # 联网与比对工具的闭包拿的都是**叠加后**的配置，而不是裸 env 快照。
    effective = runtime_settings.apply_overrides(
        model_settings.effective_settings(settings, user_id=owner),
        runtime_settings.load_overrides(conn),
    )
    # 三张只增表的 retention（`R102-29`；2026-10-02 拍板：分表定档）。
    # 0 = 该档永不清理（旧行为）。reachout 走 per-role `reachout_keep` 的既有机制。
    # 有清理量才落事件（`R102-64` 的事件流），每次开机刷屏没有信息量。
    # 2026-11-09：读 **effective** 而不是裸 env —— 保留档位从这天起能在「运行环境」页设，
    # 存的是 DB 覆盖；从前这一句拿 `settings`，界面改了要等重启才咬合，等于开机这条
    # 永远只认 env。同一个 `run_retention` 也被 PUT 路由当场调（保存即清，不重跑
    # 一遍装配），所以档位这件事只有一份读取姿势。
    # 「先备份再删」的那一半（`R102-29` 拍板的第三句，10-03 才补上）：要删的行先落成
    # JSONL 再 DELETE。目录由装配根算 —— storage 不 import core（`R102-08` 的尺子）。
    pruned = run_retention(conn, effective, backup_dir=user_data_root() / RETENTION_BACKUP_DIRNAME)
    if any(pruned.values()):
        logline(
            "notice",
            "schema-migrate",
            "retention 清理：" + ", ".join(f"{key}={count}" for key, count in pruned.items()),
        )
    assembly = Assembly(
        sqlite_path=db_path,
        conn=conn,
        roles=roles,
        audit=audit,
        plugins=plugins,
        ingestion=ingestion,
        queries=query_services_factory(conn),
        tracer=resolved_tracer,
    )
    knowledge = assembler.build_knowledge(effective, services, conn)
    # 库文件没建过才建（新装机那一次）；建过的机器这里**不碰 chromadb**（开机提速：
    # 客户端本身懒建，开机只读 sqlite 账本，见 `KnowledgeBase.ensure_store`）。
    knowledge.ensure_store()
    # 投影表的一次性种子（`R102-55`）：存量分块（旁路导入的 lore、旧上传）回填来源清单。
    # 热重建不再跑：表在库里，换装知识库实例不影响它。
    heal_knowledge_sources(knowledge, conn, tracer=resolved_tracer)
    # 孤儿 segment 清扫（R1031-33 第二层）：chroma 删集合掉账不掉盘（实测），而删除当场
    # 的回收在 Windows 上结构性删不动（自己的句柄锁着）。**开机这个时刻句柄是干净的**
    # （旧进程已死、新 client 不开账外目录）——差集的账本层已把危险形状挡在结构里，
    # 判据见 `KnowledgeBase.sweep_orphan_segments`。热重建不跑：新 client 与上一任同
    # 进程时句柄形状不可靠，而这只是回收优化不是正确性 —— 漏一趟下次开机补。
    knowledge.sweep_orphan_segments()
    registry = assembler.assemble_registry(assembly, registry_factory, effective, knowledge)
    factory = model_factory or build_model
    # 绝对无默认（2026-10-31）：新装机/未设置时 `backend(None)` 抛 ChatModelNotSet ——
    # 启动**必须**活下来：default_model 记 None，发送那一刻由解析层把"去哪里设置"
    # 通知给用户，而不是启动就 500。
    try:
        default_model = model or factory(effective, None)
    except ChatModelNotSet:
        default_model = None
    state: dict[str, Any] = {
        "graph": None,  # 下面 build 后回填；对话端点每次请求从这里取当前图
        "effective": effective,
        "default_model": default_model,
    }
    runtime = Runtime(
        env_settings=settings,
        assembly=assembly,
        model_settings=model_settings,
        services=services,
        knowledge=knowledge,
        registry=registry,
        approvals=ApprovalService(conn),
        state=state,
        registry_factory=registry_factory,
        model_factory=factory,
        checkpointer=make_checkpointer(conn),
    )
    # 模型解析那一格（审查快照的"Runtime 拆 ModelResolver"）：它要读**实例主人**那份
    # 当前配置，而配置的家在 Runtime 上，所以挂在对象建好之后 —— `identity` 也走闭包，
    # 实例主人的解析只留一处。
    runtime.models = ModelResolver(
        model_settings=model_settings,
        model_factory=factory,
        env_settings=settings,
        conn=conn,
        state=state,
        tracer=resolved_tracer,
        identity=lambda: runtime.identity,
        injected_model=model,
    )
    # 主动开口那一格（同一审查快照的第二刀）：连接、插件表（tool_epoch）与那份共享槽位
    # 都在装配末尾就位，交给宿主的接线工厂；`identity` 同样走闭包 —— 实例主人的解析只留一处。
    runtime.proactive = proactive_factory(
        GatewayContext(
            conn=conn,
            tracer=resolved_tracer,
            plugins=plugins,
            state=state,
            identity=lambda: runtime.identity,
        )
    )
    # 绝对无默认：default_model 可能是 None（未设置）—— 图**照常建**（build_graph 对
    # None 主模型合法，节点按轮走解析层），发送时解析层把"去哪里设置"通知给用户。
    # runtime 值可为 None（未设置，绝对无默认）——build_graph 与图节点按轮走解析层，
    # 不解引用这个绑定；类型面仍是历史签名 ChatLike，这里显式 cast。
    state["graph"] = assembler.build_graph(
        runtime, cast("ChatLike", default_model), registry, effective
    )
    return runtime
