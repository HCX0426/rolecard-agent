"""对话轮次：SSE 对话、叫停、提取精华。轮次收束的共用件在 `_shared`。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from rolecard_agent.api.auth import Actor
from rolecard_agent.api.deps import AppContext, get_actor, get_context
from rolecard_agent.api.routers._turn_payload import ChatMessage
from rolecard_agent.api.routers._turn_payload import user_message as _user_message
from rolecard_agent.api.routers.sessions._shared import (
    _after_turn_chat,
    _history_messages,
    _stream_turn,
    _thread_model,
    _thread_of,
    _turn_state,
)
from rolecard_agent.base.observability import TraceEvent
from rolecard_agent.contracts.handwritten_models import DistillOutcomeView
from rolecard_agent.core.agent.graph import build_graph_config
from rolecard_agent.core.agent.state import new_state, now_ts
from rolecard_agent.core.common.thread_locks import end_extraction, request_stop, try_extraction
from rolecard_agent.core.memory import memory_distill
from rolecard_agent.core.sessions import session_service

router = APIRouter()


@router.post("/api/chat")
# 刻意**不是** async def：函数体里跑的全是同步阻塞调用（sqlite / graph.get_state /
# checkpointer 读全量历史）。async 版本会把这些阻塞**放到事件循环上**，一次模型等待
# 就能卡住其它会话的 SSE。同步路由由 Starlette 放进线程池执行，而返回的
# StreamingResponse 内部是 async 生成器 —— 流式并不要求路由本身是 async
# （审查报告 P2：异步路由内的同步阻塞）。
def chat(body: ChatMessage, ctx: AppContext = Depends(get_context)) -> StreamingResponse:
    """SSE 流式对话。线程必须已存在（POST /api/session 创建）。

    首轮注入完整初始状态（`new_state`）；续轮只注入新消息 + 实时角色 —— 后者让
    PATCH /api/session 的切角色在下一轮立即生效，而 enabled_domains / tool_epoch 不进
    输入，让 checkpoint 里的旧值保留，`call_model` 的 epoch 漂移检测才能每个变化只报
    一次（C14）。图从 `app_state` 现取：设置页保存热重建后，下一次对话自动用新图。
    """
    conn = ctx.conn
    graph = ctx.app_state["graph"]
    thread = _thread_of(ctx, body.thread_id)
    role_id, user_id, session_model, session_mode, role = _turn_state(ctx, thread)

    # 侧栏标题：首轮消息截断生成；updated_at 每轮刷新，会话列表按它倒序。
    # 纯图消息没有文本 → 标题用 "[图片]"，COALESCE 兜底空标题（首次就覆盖）。
    # 毫秒精度的理由与唯一出处见 `storage/threads._TOUCH_SQL`（`R102-62`），经 service 转发。
    title_fallback = "[图片]" if not body.message.strip() else body.message[:24]
    session_service.seed_title(conn, body.thread_id, title_fallback)
    # 用户真的在这一轮开了口：退避锚点 `user_activity_at` 也刷（seed_title 只推
    # updated_at；审计 #2 —— 投递路径不刷这一列，两列从此各说各话）。
    # 必须当场提交：seed_title 自己带 commit，这句 UPDATE 若挂在事务里，整条流式期间
    # 请求连接都持着写锁 —— 后台提取线程开新连接直接 "database is locked"（改时实测）。
    session_service.touch_user_activity(conn, body.thread_id)
    conn.commit()

    # 步数上限随运行配置一起带上：没有它，模型持续返回 tool_calls 时这一轮不会终止。
    # agent 模式上限放大一倍（见 core/graph.build_graph_config）。
    graph_config = build_graph_config(
        body.thread_id,
        ctx.settings,
        agent_mode=session_mode == "agent",
    )
    snapshot = graph.get_state(graph_config)
    # created_at 随消息入库（additional_kwargs）：历史回放显示时间（用户 2026-09-17）。
    created_at = now_ts()
    pre_turn_messages = list((snapshot.values or {}).get("messages") or [])
    if snapshot.values:
        graph_input: dict[str, object] = {
            "messages": [_user_message(body.message, body.image, created_at=created_at)],
            "current_role_id": role_id,
            "model_name": session_model,  # 每轮实时注入：会话切模型下一轮即生效
            "agent_mode": session_mode,  # 每轮实时注入：会话切模式下一轮即生效
        }
    else:
        graph_input = {
            **new_state(
                thread_id=body.thread_id,
                user_id=user_id,
                current_role_id=role_id,
                model_name=session_model,
                agent_mode=session_mode,
                enabled_domains=ctx.plugins.enabled_domains(),
                tool_epoch=ctx.plugins.tool_epoch(),
            ),
            "messages": [_user_message(body.message, body.image, created_at=created_at)],
        }

    # 轮后钩子（冗余计数 + 自动记忆提取）由 run_turn 的 finally 统一执行：断线
    # 轮次与正常轮次行为一致（从前挂在 async 生成器尾部，断线即丢 —— 收尾不对称
    # 条目）。提交进进程级提取池（连接复用、槽有界），run_turn 的收尾线程不背
    # 122s 的提取。appended = 本轮真进检查点的消息数（含输入那条）。
    return _stream_turn(
        ctx,
        graph=graph,
        config=graph_config,
        graph_input=graph_input,
        role=role,
        user_id=user_id,
        session_model=session_model,
        after_turn=lambda appended: _after_turn_chat(
            ctx,
            thread_id=body.thread_id,
            role_id=role_id,
            appended=appended,
            pre_turn_messages=pre_turn_messages,
        ),
    )


@router.post("/api/session/{thread_id}/stop")
def stop_turn(
    thread_id: str,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """叫停这一轮 —— 只做一件事：立一枚取消旗，别的一律交给正在消费流的那一层去看。

    为什么不"直接取消那个线程"：Python 没有安全的强杀，而 `await run_in_executor(next)` 被
    取消**并不中断**线程池里已经在跑的那次 `next()`（审计「单测绿了不等于生产没发生」② 实测）
    所以停必须走到
    **分块边界**上：`call_model` 自己拿住了模型的流（`_collect_model_stream`），看见旗子就
    `close()` 收手 —— 实测关掉连接后 Ollama 不到 1s 就停止生成（1-token 探针 0.30/0.20/0.16s，
    基线 0.12s），云端同理是连接一断就不再计。

    幂等：按两次停止没有额外后果。这一轮已经跑完时旗子会留到**下一轮开始**才被清
    （`run_turn` 开头），所以这里不需要去问"那轮还在不在"。

    **但要先问这条线程是不是你的**（M4）：旗子是按 `thread_id` 立的，而
    `s_proactive_<uid>_<role_id>` 这种 id 是**可猜的**（角色 id 是公开短串）。不比对归属
    就等于"任何人都能打断别人那一轮" —— 读侧的 404 纪律在这里同样适用，别人名下的线程
    回 404，不承认它存在。
    """
    _thread_of(ctx, thread_id)
    request_stop(thread_id)
    ctx.audit.log(actor=actor.id, action="stop_turn", target=thread_id, detail={})
    return {"thread_id": thread_id, "requested": True}


# -- 提取精华（对话 → 记忆条目）------------------------------------------------


@router.post(
    "/api/session/{thread_id}/distill",
    response_model=DistillOutcomeView,
    response_model_exclude_unset=True,
)
def distill_session(
    thread_id: str,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """手动「提取精华」：把这段会话抽成条目写进该角色的记忆桶（一次真模型调用）。

    为什么按钮在对话页而不在记忆卡：提取的输入是**这段对话**；记忆卡上那个手动按钮做的是
    另一件事（「整理记忆」，输入是已有条目）。两个按钮各自只需要自己那份输入，不互相冒充。
    写进的是该角色的桶（不是全局）—— 对话是跟这个角色说的，回忆也只在它这里被引用。
    """
    if not ctx.settings.memory_enabled:
        raise HTTPException(
            status_code=400,
            detail="跨会话记忆当前是关闭的 —— 先在顶层「记忆」页签打开它。",
        )
    thread = _thread_of(ctx, thread_id)
    _, messages = _history_messages(ctx, thread_id)
    role_id = str(thread["current_role_id"])
    # 手动按钮同一条口径：抽的是"上次提取之后"的那几条，不是整段。第一次点（游标 0）时
    # 两者相等，所以行为不变；变的是"聊了一阵再点一次"——那时不该把老事实换个说法再记一遍。
    pending = memory_distill.pending_messages(ctx.conn, thread_id=thread_id, messages=messages)
    if not pending:
        return {
            "report": memory_distill.nothing_new(
                ctx.conn, user_id=str(thread["user_id"]), bucket=role_id
            ),
            "turns_since": 0,
        }
    model, backend = _thread_model(ctx, thread, role_id)
    # 在飞闸（2026-10-30 引擎审计 #4）：从前手动按钮绕过它，与自动提取并发跑同一窗口 ——
    # 两次调用读到同一份 pending（游标只在各自结束时推进），同一批事实记两遍、后写的
    # 游标覆盖先写的。抢不到 = 上一次（多半是自动那一趟）还在跑，明说而不是排队。
    if not try_extraction(thread_id):
        raise HTTPException(
            status_code=409,
            detail="上一次提取还在跑（自动兜底或刚点过一次）—— 等它跑完再点，内容不会丢。",
        )
    try:
        outcome = memory_distill.extract(
            ctx.conn,
            user_id=str(thread["user_id"]),
            model=model,
            bucket=role_id,
            messages=pending,
            backend=backend,
            tracer=ctx.tracer,
        )
    finally:
        end_extraction(thread_id)
    report = outcome["report"]
    if outcome["ok"]:
        memory_distill.mark_extracted(ctx.conn, thread_id=thread_id, message_count=len(messages))
    # 审计只记**结构与条数**，绝不记提取出来的内容（那是用户的事实）。
    ctx.audit.log(
        actor=actor.id,
        action="extract_memory",
        target=f"memory:{role_id}",
        detail={"thread_id": thread_id, **{k: v for k, v in report.items() if v and k != "detail"}},
    )
    ctx.tracer.emit(
        TraceEvent(
            event="memory_extract",
            node="memory",
            thread_id=thread_id,
            role_id=role_id,
            tokens=report.get("tokens"),
            detail={"trigger": "manual", **{k: v for k, v in report.items() if v}},
        )
    )
    if not outcome["ok"]:
        raise HTTPException(status_code=502, detail=report["detail"] or "模型调用失败。")
    return {"report": report, "turns_since": 0}


# -- 编辑重生成 / 删除问答对 ---------------------------------------------------
