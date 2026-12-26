"""每轮共享契约：上下文装配 + 这一轮的后端判定与工具集解析。

从 `nodes.py` 抽出（2026-12-27）。为什么单独一个文件：这里的东西**同时被两侧读** ——
模型侧（`call_model`）拿它决定 bind 哪些工具，工具侧（`execute_tools`）拿它决定 permitted
集合，`_reject_unsupported_vision` 也拿它判能力位。两侧的共用前置条件住在这里，才不必在
`nodes.py` 里来回跳。

这一刀的判据不是行数，是**依赖方向**：本模块只依赖 `Settings` / `resolve_instance_identity` /
`ToolRegistry` / `RoleCardService` 这一层（内核契约与角色/工具注册），**不反向依赖**模型侧的
`call_model`/`_collect_model_stream`，也不依赖工具侧的 `execute_tools`/`_invoke_tool`。
`nodes.py` 依赖本模块，单向。

职责边界：
  * **管**：`KernelContext`、`ChatLike`、每轮后端/工具集解析
    （`turn_settings` / `_turn_backend` / `_backend_supports_tools` / `_thread_owner` /
    `turn_context`），以及 `KernelContext` 各字段的 fail-closed 默认值。
  * **不管**：不组装 prompt、不调用模型、不执行工具、不做路由 —— 那些留在 `nodes.py`。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from rolecard_agent.base.identity import resolve_instance_identity
from rolecard_agent.base.observability import Tracer
from rolecard_agent.config import Settings
from rolecard_agent.core.tools.registry import ToolRegistry
from rolecard_agent.roles.service import RoleCardService

# 默认工具总时长上限（秒）。取 120 与模型超时同量级：单个工具的合理最坏情况（OCR 子进程
# 120s）不会被误杀，而"无限挂起"被挡住。
DEFAULT_TOOL_TIMEOUT_SECONDS = 120.0


# 上下文预算（审查报告 H3）。用**字符数**而不是 token：中文场景下字符数是保守代理，
# 且不引入分词器依赖。
DEFAULT_MAX_CONTEXT_CHARS = 24000


class ChatLike(Protocol):
    """Minimal model interface the kernel needs.

    Narrow on purpose: tests inject a scripted fake, and a Protocol keeps them from having to
    construct a real chat model (which would drag in a running Ollama instance).

    `stream` (not `invoke`) is what the kernel calls since #18: "停止生成" has to reach inside
    the model call, and a call we do not iterate cannot be interrupted. Fakes yield one chunk
    holding the whole scripted reply - accumulation is `acc + chunk`, so a single chunk is the
    identity case.
    """

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> ChatLike: ...

    def invoke(self, input: Any, **kwargs: Any) -> Any: ...

    def stream(self, input: Any, **kwargs: Any) -> Any: ...


def _no_memory(
    _role_id: str | None = None, _thread_id: str | None = None, _user_id: str | None = None
) -> str:
    """Default memory provider: no memory.

    Fails closed on purpose. A context built without a provider injects no memory, rather
    than silently reading from some ambient store that nobody wired in (tests, or a graph
    built before memory existed).
    """
    return ""


def _no_domains() -> Sequence[str]:
    """Default provider: nothing enabled.

    Fails closed on purpose. A context built without a provider binds only kernel tools, rather
    than silently binding every registered domain's tools because nobody said otherwise.
    """
    return ()


def _default_epoch() -> int:
    """Default provider: version 1, matching the `tool_epoch` row the schema seeds.

    Used only when no `PluginService` is wired in (tests, or a graph built before plugins
    existed). The real value is always read live via a `PluginService`, never snapshotted.
    """
    return 1


def _vision_unknown(_base_url: str | None, _model: str) -> bool | None:
    """Default capability probe: **don't know**.

    三态里的 `None`。默认必须是"不知道"而不是"不能"：没接线就拦，等于让一个探测器的缺失
    变成一次功能缺失（用户会撞到"我的模型明明能看图却被挡"）。
    """
    return None


@dataclass(slots=True)
class KernelContext:
    """Everything the nodes need, assembled once at graph build time."""

    model: ChatLike
    registry: ToolRegistry
    roles: RoleCardService
    tracer: Tracer
    settings: Settings

    # A callable, not a list. The enabled plugin set is read fresh on every turn so that
    # "disable a plugin and it takes effect immediately" is literally true. Snapshotting it into
    # session state would make the effective set depend on when the session started - and a stale
    # snapshot that still permits a disabled plugin's tools is a silent permission bug.
    enabled_domains: Callable[[], Sequence[str]] = _no_domains

    # The tool-set version, same shape and for the same reason: read live each turn so a plugin
    # toggle that happened since the session started is detectable (C14). Stored as a callable so
    # the value is never frozen at graph-build time.
    tool_epoch: Callable[[], int] = _default_epoch

    # 角色级模型路由（US-8 后半）：按 role.model_name 解析该角色这轮用的模型。
    # None = 未接线，一律用构建期的 `model`（默认后端）。解析器由宿主提供——缓存、
    # 未知后端降级、重建失效都是宿主（settings/model_factory）的职责，内核只管"问谁要"。
    model_resolver: Callable[..., ChatLike] | None = None

    # 送进模型的历史字符预算（见 trim_history）。<=0 = 不裁剪。
    max_context_chars: int = DEFAULT_MAX_CONTEXT_CHARS

    # 单次工具执行的总时长上限（秒），见 `_invoke_tool`。<=0 = 不设上限。
    tool_timeout_seconds: float = DEFAULT_TOOL_TIMEOUT_SECONDS

    # 跨会话记忆的读取器，每次调用实时取（用户可能在设置面板里改 / 清空记忆）。
    # **按角色取**：给了 role_id 就是"该角色专属记忆，没有则回退全局"，与主动开口同源于
    # `core/memory.memory_for_turn`（以前对话侧只取全局，角色专属内容聊天时模型看不到）。
    # 返回要注入 system prompt 的记忆文本；"" = 本轮无记忆。总开关在 call_model 里
    # 用 ctx.settings.memory_enabled 把关（双保险：这里 fail-closed，门再闭一次）。
    # **第二个参数是本轮那条线程**：宿主拿它判"这句是不是就在她那条主动会话里"，
    # 是的话就不必再把主动开口的原话抄进 system（同一句话在她历史里已经有一份了）。
    # **第三个参数是本轮主人**（`state["user_id"]`，可能 None=老线程）：宿主按它读记忆，
    # 不再自己问 ContextVar —— "本轮为谁"从此只有 graph state 这一个来源
    # （2026-10-04 审查快照"身份显式化"的收拢：调用点 5→3 的其中一刀）。
    memory_provider: Callable[[str | None, str | None, str | None], str] = _no_memory

    # 视觉能力探测（P1-2）：给 (base_url, model) 返回 True/False/**None**。宿主接线到
    # `core/probes.vision_capability`（Ollama `/api/show` 的 capabilities）；没接线就是
    # "永远不知道" ⇒ 永远不拦。内核不自己发 HTTP：能不能看图是**宿主环境**的事实。
    vision_probe: Callable[[str | None, str], bool | None] = _vision_unknown

    # 这一轮的**有效配置**按请求身份现取（M2d 尾巴的收口，§4.1）：它回答的是"这次模型
    # 调用花谁的 key"。**它与 `settings` 不是同一件事** —— `settings` 始终是**实例主人**
    # 那份（编译期定下），知识库、工具闭包、历史预算这些设备级的读法从它取；resolver 只被
    # `_turn_backend` 消费（模型凭据与能力位判定）。不接线 = 一律用构建期那份：单机形态
    # （一台实例一个主人）下两者恒等，测试与纯内核装配就是这一档。
    # **owner 由调用方从 `state["user_id"]` 现传**（不问 ContextVar）：身份显式随 state 走，
    # resolver 只回答"给我 owner 的配置"，"本轮为谁"的判定留在 node 入口那一处。
    settings_resolver: Callable[[str | None], Settings] | None = None


def turn_settings(ctx: KernelContext, owner: str | None = None) -> Settings:
    """这一轮该按**谁**的凭据读配置（M2d 尾巴）。

    接了 resolver 就把 `owner` 传进去现取（没传 = None，resolver 侧按实例主人处理）；
    没接（测试、纯内核装配）就是构建期那份，单机形态下与实例主人那份逐字节相同。
    owner 从哪来：`_turn_backend` 从 `state["user_id"]` 取 —— 与图入口 `bound_user`
    绑的是同一个值，但这里**显式传**而不是再问一次上下文（身份显式随 state 走）。
    """
    if ctx.settings_resolver is None:
        return ctx.settings
    return ctx.settings_resolver(owner)


def _turn_backend(state: dict[str, Any], role: Any, ctx: KernelContext) -> Any | None:
    """这一轮**实际会用到的后端配置**（会话覆盖 > 角色 > 默认）。解析失败返回 None。

    能力位（工具 / 视觉）都从这里取，避免"这一轮到底用哪个后端"出现两份判定。
    读的是 `turn_settings`（按本轮主人的那份），不是 `ctx.settings`：同一台实例上两个身份
    各自配了同名后端、各带自己的 key 时，能力位也必须按**将要真跑的那一份**判。
    """
    name = state.get("model_name") or getattr(role, "model_name", None)
    try:
        # owner 从 state 现取（与图入口 `bound_user` 同一个值）：resolver 只认显式传进来的
        # owner，不问 ContextVar —— 身份随 graph state 走（身份显式化的收拢）。
        return turn_settings(ctx, state.get("user_id") or None).backend(name)
    except Exception:  # noqa: BLE001 - 配置异常不该让整轮挂掉，退回默认（调用方按未知处理）
        return None


def _backend_supports_tools(state: dict[str, Any], role: Any, ctx: KernelContext) -> bool:
    """当前这轮实际用的后端是否支持工具调用。后端名未知/解析失败 → 保守返回 True（照常暴露）。"""
    backend = _turn_backend(state, role, ctx)
    return True if backend is None else bool(backend.supports_tools)


def _thread_owner(ctx: KernelContext, state: dict[str, Any]) -> str:
    """这条线程的主人 —— 角色卡只能按他读（`roles.service.RoleCards` 是唯一读路径）。

    图状态本来就带 `user_id`（`core/state.new_state` 写的），所以这不是第二份事实面。缺了它
    宁可当场炸，也不要在"该为谁读"上猜一个：猜错的表现是"她突然不认识自己的角色卡"，
    而那种现象会被当成模型抽风查一整天。
    """
    owner = state.get("user_id")
    if owner:
        return str(owner)
    # 没有这一项 = 这条线程的状态是在归属落地之前写的（老检查点）。回落到**这台实例的主人**
    # 而不是炸：一台实例一个主人（§4.1），所以这个值今天必然就是它的主人；而炸在图里会表现成
    # "某条老会话突然发不出消息"，那种现象没人会往"历史状态少一个键"上想。
    return resolve_instance_identity(ctx.settings)


def turn_context(state: dict[str, Any], ctx: KernelContext) -> tuple[list[Any], list[str]]:
    """Resolve this turn's permitted tools and the plugin set they were computed against.

    Returns both, from one read, so the model's visible tool set and the executor's permitted set
    can never disagree. `state["enabled_domains"]` is used ONLY as a historical record written
    back by `call_model` - never as an input.
    """
    domains = list(ctx.enabled_domains())
    role = ctx.roles.scoped(_thread_owner(ctx, state)).get(state.get("current_role_id", ""))
    tools = ctx.registry.select(enabled_domains=domains, role_whitelist=role.tool_whitelist)
    # 后端能力位：当前模型不支持工具调用（如某些云端 VLM 一旦附 tools 就返回空）→ 本轮清空工具。
    # 放在这个**唯一入口**：call_model 的 bind 与 execute_tools 的 permitted 同源，模型即便幻觉出
    # tool_calls，执行侧也因不在 permitted 而拒绝（P1-3 纵深防御）。
    if tools and not _backend_supports_tools(state, role, ctx):
        tools = []
    return tools, domains
