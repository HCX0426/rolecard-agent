"""会话路由的共用件：归属校验、轮次读取器、SSE 收束与提取调度。

为什么单独一个模块（2026-12-27 第五轮）：这些函数从前都长在 1088 行的 `sessions/` 里，
而 `chat` 与「编辑重发送」两条路径都要它们。切包时它们是唯一**跨模块**的东西 ——
放在任一路由模块里，另一个就得反向 import，那等于把文件又缝回去。所以单独一层：
只放"两条以上路由共用、且不属于任何单一路由"的部分。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi.responses import StreamingResponse
from langchain_core.messages import AnyMessage

from rolecard_agent.api.chat import chat_events
from rolecard_agent.api.deps import AppContext, get_thread
from rolecard_agent.api.message_view import serialize_message  # noqa: F401
from rolecard_agent.api.routers._turn_payload import user_message as _user_message  # noqa: F401
from rolecard_agent.core import model_settings
from rolecard_agent.core.agent.graph import build_graph_config
from rolecard_agent.core.agent.state import now_ts  # noqa: F401
from rolecard_agent.core.common.thread_locks import (  # noqa: F401
    end_extraction,
    inflight_text,
    request_stop,
    thread_write,
    try_extraction,
)
from rolecard_agent.core.common.usage import TokenUsage, record_usage
from rolecard_agent.core.memory import memory_distill
from rolecard_agent.core.sessions import session_service
from rolecard_agent.roles.models import RoleCard


def _thread_of(ctx: AppContext, thread_id: str):
    """按 id 取会话行，归属取自当前请求。**不存在或不是你的都 404**（判据在 `deps.get_thread`）。

    为什么再包一层：`_thread_of(ctx, thread_id)` 在这个
    文件里出现过 11 次，11 次都要记得把 `user_id` 传成**当前用户**而不是别的 id —— 而
    漏传或传错正是"任何 thread_id 都解析得开"那条洞的形状。收成一个函数后，端点里只剩
    `_thread_of(ctx, thread_id)`，没有地方能写错归属。
    """
    return get_thread(ctx.conn, thread_id, user_id=ctx.current_user())


def _turn_state(ctx: AppContext, thread: dict) -> tuple[str, str, str | None, str, RoleCard]:
    """发起一轮前**实时读库**的那组会话事实（chat 与编辑重发共用的读取器）。

    返回 `(role_id, user_id, session_model, session_mode, role)`：会话切角色 / 换模型 /
    切模式都要在下一轮立即生效（`sessions/` 的旧注释，2026-10-24 冗余清单「chat vs
    编辑重发」条收编），所以这个读取器每轮现调，不是缓存。
    """
    role_id = str(thread["current_role_id"])
    user_id = str(thread["user_id"])
    session_mode = session_service.resolve_agent_mode(thread["agent_mode"], ctx.settings)
    session_model: str | None = thread["model_name"]
    return role_id, user_id, session_model, session_mode, ctx.role_cards.get(role_id)


def _history_messages(ctx: AppContext, thread_id: str) -> tuple[dict, list[AnyMessage]]:
    """取会话的图配置与 checkpoint 消息列表（类型为 AnyMessage：可安全访问 .id）。"""
    thread = _thread_of(ctx, thread_id)
    graph = ctx.app_state["graph"]
    # 这份 config 既用于 get_state / update_state，也直接喂给下面的 graph.stream ——
    # 所以步数上限在这里就必须带上（否则编辑重生成那条路仍是无上界的）。
    # agent 模式上限放大一倍（与 /api/chat 同一口径，见 core/graph.build_graph_config）。
    mode = session_service.resolve_agent_mode(thread["agent_mode"], ctx.settings)
    config = build_graph_config(thread_id, ctx.settings, agent_mode=mode == "agent")
    snapshot = graph.get_state(config)
    return config, list((snapshot.values or {}).get("messages") or [])


# -- 提取精华（对话 → 记忆条目）------------------------------------------------


def _thread_model(ctx: AppContext, thread: dict, role_id: str) -> tuple[Any, str | None]:
    """提取这一步**真正在用**的模型与它的后端名。

    优先级：`MEMORY_EXTRACT_BACKEND`（运行环境里显式指定的提取后端）> 会话覆盖 > 角色覆盖 > 默认。

    为什么把"提取用谁"与"对话用谁"分开（审计「档案角色的记忆该由谁来判」）：角色留在本地陪聊，不代表它的长期记忆
    也该由 8B 来判 —— 提取与整理是"决定什么将成为关于你的永久事实"那一步，判官强度可以单独选。
    （依据更正两次，见审计「档案角色的记忆该由谁来判」：09-22 那句"本地提 0 条"复现不了
    而把指令的捏造口子与
    "自动提取自我叠加"修掉之后，同一段八轮对话本地 9 条 / 云端 10 条，两边都 0 捏造 0 同义。
    所以这不是"有没有记忆"的开关，是延迟与判断力的取舍。）
    以前这里刻意跟随对话后端，理由是"换到更弱的模型上抽事实会悄悄变笨"；那个理由仍然成立，
    只是它现在有了一个显式的、可清空的答案，而不是只能靠把整个角色搬上云端来解决。
    **没配就是不动**：填了才出网（用户 2026-09-24 同意健康数据可云端分析，但默认值不该替他决定）。

    后端名一起返回（而不是让调用方再解一遍）：token 账要按后端分（审计「云端 token 与成本累计」），
    而"谁在用哪个后端"这件事只该有一处答案。

    **模型必须按这条线程的主人构建**（用 `thread["user_id"]`）：这个函数从"响应流完之后"
    的**池线程**里被调（`memory_distill.after_turn`，经 `_schedule_distill` 提交），
    而 `bound_user` 是 `ContextVar`、不跨线程传播 —— 不显式传就会拿实例主人的凭据替别人
    抽记忆。`ctx.current_user()` 在这里反而是对的（它是请求视图上的备忘属性），
    所以别把两者混起来看。
    """
    owner = str(thread["user_id"])
    want = (ctx.settings.memory_extract_backend or "").strip()
    if want:
        return ctx.runtime.resolve_role_model(want, user_id=owner), want
    name = thread["model_name"]
    if not name:
        try:
            name = ctx.role_cards.get(role_id).model_name
        except Exception:  # noqa: BLE001 - 角色被删了就用默认，提取不该因此 500
            name = None
    return ctx.runtime.resolve_role_model(name, user_id=owner), name


def _usage_ledger(
    conn: Any, backend: str | None, tracer: Any, *, user_id: str
) -> Callable[[TokenUsage | None], None]:
    """这一轮对话的 token 落点（审计「云端 token 与成本累计」/#8）。

    为什么账要由 `core/agent/turn.py` 递出来、而不是在 `call_model` 里记：供应商在每一个流式
    分块里都回一份"累计到此"的 usage，langchain 合并时逐块相加 —— 节点里看到的值是
    真值 × 分块数（实测一条"在吗"：26 → 272,607）。后端名用这一轮**实际服务**的那个，
    否则云端与本地会在账上混成一行。**`user_id` = 这一轮花谁的 key**（多租户 B1a）：
    `backend` 是按 `effective_for(本轮主人)` 解析出来的，账就必须记在同一个主人名下。
    """

    def record(usage: TokenUsage | None) -> None:
        # 返回值不吃掉：记不上账不该影响这一轮（fail-open），而坏账的留声在 `record_usage` 里。
        record_usage(conn, backend=backend, usage=usage, user_id=user_id, tracer=tracer)

    return record


def _stream_turn(
    ctx: AppContext,
    *,
    graph: Any,
    config: Any,
    graph_input: dict[str, object],
    role: RoleCard,
    user_id: str,
    session_model: str | None,
    after_turn: Callable[[int], None],
) -> StreamingResponse:
    """把一轮已构造好的输入收束成 SSE 流（chat 与编辑重发共用的尾段）。

    role_summary、token 账与流式响应头原先在两条路径里各写一遍。后端名按**这条线程的
    主人**解析（`effective_for(user_id)`）：拿实例主人那份去解别人的后端名会落回默认，
    账就记到别人头上了 —— 重新生成花的也是真钱，不记等于"这一轮没发生"。
    """
    return StreamingResponse(
        chat_events(
            graph,
            graph_input=graph_input,
            config=config,
            role_summary={"role_id": role.role_id, "role_name": role.role_name},
            tracer=ctx.tracer,
            usage_recorder=_usage_ledger(
                ctx.conn,
                ctx.runtime.effective_for(user_id).backend_name(session_model or role.model_name),
                ctx.tracer,
                user_id=user_id,
            ),
            after_turn=after_turn,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _bump_count_committed(ctx: AppContext, *, thread_id: str, delta: int) -> None:
    """计数增量 + 当场提交 —— 给不落 ctx.conn 事务的调用方（after_turn 钩子、上传尾）用。"""
    session_service.bump_message_count(ctx.conn, thread_id, delta)
    ctx.conn.commit()


def _after_turn_chat(
    ctx: AppContext,
    *,
    thread_id: str,
    role_id: str,
    appended: int,
    pre_turn_messages: list[Any],
) -> None:
    """chat 轮的统一收尾：冗余计数的增量维护 + 轮前节奏判断后的提取提交。

    `appended` 由内核递出来（本轮真进检查点的消息数，断线轮次数的是实际已提交的
    部分）；`pending_humans` 的 +1 算的是本轮那条用户消息 —— AI/工具消息不进
    「用户轮次」的账。没到提取节奏的轮次不进池：后台那次全量 get_state 整轮省掉
    （2026-10-04 审查快照「每轮两次全量反序列化」条的临时缓解）。
    """
    session_service.bump_message_count(ctx.conn, thread_id, appended)
    # 计数写在**请求线程**的连接槽上：不提交就会握着写锁 until 天荒地老，别的
    # 连接（探针、别的会话）全部 busy 到超时。顺带把缓冲以最短窗口落库。
    ctx.conn.commit()
    _schedule_distill(
        ctx,
        thread_id=thread_id,
        role_id=role_id,
        pending_humans=memory_distill.pending_humans(
            ctx.conn, thread_id=thread_id, messages=pre_turn_messages
        )
        + 1,
    )


def _schedule_distill(
    ctx: AppContext, *, thread_id: str, role_id: str, pending_humans: int | None = None
) -> None:
    """把这一轮的兜底提取提交进池（总闸关闭时是 no-op）。

    状态机整段在 `memory_distill.after_turn`（取行 → 历史 → 游标 → 在飞闸 → 提取 →
    留痕 → 归还），这里只绑它要的两样**数据**并按下提交：取历史要 graph、解析模型要
    runtime，那都是宿主的活；池线程里跑的是回调，不借 AppContext 的任何其它部分。
    池本身也归了服务（`memory_distill.DISTILL_POOL`）。

    `pending_humans` = 轮前同义判断（2026-10-04 审查快照「每轮两次全量反序列化」条的
    临时缓解）：chat 入口为构造 graph_input 本来就 get_state 过一次，那份快照 + 一条
    廉价游标 SQL 就能算出"轮结束后攒够用户轮没有"。没到节奏就**不提交** —— 后台
    那次 MB 级 get_state 在大多数轮次整轮省掉；到节奏的那一轮才进池、由状态机重读
    **真实**列表（truth 仍以那一刻的检查点为准，这里的判断只省成本不改变提取内容）。
    """
    if not (ctx.settings.memory_enabled and ctx.settings.memory_extract_auto):
        return
    if pending_humans is not None and pending_humans < ctx.settings.memory_extract_turns:
        return

    def load_context() -> tuple[Any, list[Any]]:
        # 归属校验与历史读取按原顺序在**池线程里**做（改模型的时机必须是提取那一刻，
        # 不是提交那一刻 —— 用户提交后、提取前换了模型，按提取时的算）。
        thread = _thread_of(ctx, thread_id)
        _, messages = _history_messages(ctx, thread_id)
        return thread, messages

    memory_distill.DISTILL_POOL.submit(
        memory_distill.after_turn,
        ctx.conn,
        thread_id=thread_id,
        role_id=role_id,
        extract_turns=ctx.settings.memory_extract_turns,
        tracer=ctx.tracer,
        load_context=load_context,
        resolve_model=lambda thread: _thread_model(ctx, thread, role_id),
        # 资源闸的判据由宿主供给：后端名 → 是否本机 GPU（native provider）。
        is_local_backend=lambda backend: model_settings.backend_is_local(ctx.conn, backend),
    )


def inflight_payload(thread_id: str) -> dict[str, object] | None:
    """这一条会话此刻在飞的那半句（`None` = 没人在生成）。

    只从进程内的登记读，不碰检查点：LangGraph 要到超步结束才写，而"她在打字"这件事
    恰好是那一段里唯一还活着的信息。键在不在登记里就是"在不在飞"，所以一个字都还没有时
    它也是 dict（`text=""`），界面上那格因此能立刻显出"她在说"而不是空着。
    """
    text = inflight_text(thread_id)
    return None if text is None else {"text": text}
