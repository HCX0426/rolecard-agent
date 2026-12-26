"""历史编辑：改一条并重生成、删问答对。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from langchain_core.messages import HumanMessage, RemoveMessage
from pydantic import BaseModel, Field, model_validator

from rolecard_agent.api.deps import AppContext, get_context
from rolecard_agent.api.message_view import expand_to_turns
from rolecard_agent.api.routers._turn_payload import EMPTY_TURN_DETAIL as _EMPTY_TURN_DETAIL
from rolecard_agent.api.routers._turn_payload import IMAGE_B64_LIMIT as _IMAGE_B64_LIMIT
from rolecard_agent.api.routers._turn_payload import has_text_or_image as _has_text_or_image
from rolecard_agent.api.routers._turn_payload import user_message as _user_message
from rolecard_agent.api.routers.sessions._shared import (
    _bump_count_committed,
    _history_messages,
    _stream_turn,
    _thread_of,
    _turn_state,
    inflight_payload,
)
from rolecard_agent.contracts.response_models import SessionsView, SessionTurnView
from rolecard_agent.core.agent.state import now_ts
from rolecard_agent.core.common.thread_locks import thread_write
from rolecard_agent.core.proactive.proactive_thread import PROACTIVE_THREAD_PREFIX
from rolecard_agent.core.sessions import session_service

router = APIRouter()


class _MessageTarget(BaseModel):
    message_id: str = Field(min_length=1)


class EditMessageBody(_MessageTarget):
    content: str = Field(default="", max_length=8000)  # 与新消息同一上限
    # 编辑/重新生成时保留原图（多模态传图，2026-09-18）：编辑只改文本，图随原消息走。
    image: str | None = Field(default=None, max_length=_IMAGE_B64_LIMIT)

    @model_validator(mode="after")
    def _text_or_image(self) -> EditMessageBody:
        """与 `/api/chat` 同一条判据（`_turn_payload` 里的函数与文案），不另写一份。

        **必须是 after 级模型校验器**：从前这里是 `field_validator("content")`，而字段校验器
        按声明顺序跑 —— `content` 排在 `image` 前面，跑到这里 `info.data` 里还没有 `image`，
        于是"只保留原图、把文字清空"的编辑被当成空消息拒掉（422），而同一形状的
        `/api/chat` 请求是放行的。after 级才看得到两个字段都填好的模型。
        """
        if _has_text_or_image(self.content, self.image):
            return self
        raise ValueError(_EMPTY_TURN_DETAIL)


class DeleteMessagesBody(BaseModel):
    message_ids: list[str] = Field(min_length=1)


@router.post("/api/session/{thread_id}/messages/edit")
# 同上：函数体里的 sqlite / graph.update_state 都是阻塞调用，保持同步路由。
def edit_message_and_regenerate(
    thread_id: str, body: EditMessageBody, ctx: AppContext = Depends(get_context)
):
    """编辑**自己发过的某条消息**并从那里重新生成回答。

    语义（与主流 AI 客户端一致）：改完回车 = **该条之后的历史全部作废**，用它作为新的
    提问重新跑一轮。所以这里先把该条及其之后的消息从 checkpoint 移除，再以编辑后的
    文本作为新输入流式生成 —— 返回的是与 `/api/chat` 完全相同的 SSE 事件流
    （包含 thinking / token / tool_call / message_replace / end），前端无需分叉处理。

    只允许编辑 **user 消息**：编辑助手回答等于伪造模型输出，会让审计与"数据可追溯"失效。
    """
    config, messages = _history_messages(ctx, thread_id)
    graph = ctx.app_state["graph"]
    thread = _thread_of(ctx, thread_id)
    role_id, user_id, session_model, session_mode, role = _turn_state(ctx, thread)

    target = next((m for m in messages if getattr(m, "id", None) == body.message_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="消息不存在（可能已被删除或线程不匹配）。")
    if not isinstance(target, HumanMessage):
        raise HTTPException(status_code=400, detail="只能编辑自己发送的消息。")

    index = messages.index(target)
    # 目标及其之后的全部作废（RemoveMessage 按 id 精确删除，不触碰前面的历史）
    # 无 id 的消息无法被 RemoveMessage 定位（正常不会出现，防御性跳过）。
    doomed = [RemoveMessage(id=m.id) for m in messages[index:] if m.id is not None]
    # 改检查点要占住这条会话（审计 #12）：紧随其后的那一轮由 `run_turn` 自己持锁，
    # 而中间这一秒若被调度线程的主动投递插进来，两边会分叉同一个父检查点。
    with thread_write(thread_id, timeout=session_service.WRITE_WAIT):
        graph.update_state(config, {"messages": doomed})
        # 冗余计数与检查点改动同锁同批维护（后面那一轮的 after_turn 只管它自己的增量）。
        session_service.bump_message_count(ctx.conn, thread_id, -len(doomed))

    graph_input: dict[str, object] = {
        "messages": [_user_message(body.content, body.image, created_at=now_ts())],
        "current_role_id": role_id,
        "model_name": session_model,
        "agent_mode": session_mode,
    }
    session_service.touch_user_activity(ctx.conn, thread_id)
    ctx.conn.commit()

    # 重新生成这一轮同样追加消息：冗余计数由同一机制维护（编辑端不跑提取，
    # 不带 _schedule_distill —— 它的节奏账归 chat 主链路管）。
    return _stream_turn(
        ctx,
        graph=graph,
        config=config,
        graph_input=graph_input,
        role=role,
        user_id=user_id,
        session_model=session_model,
        after_turn=lambda appended: _bump_count_committed(ctx, thread_id=thread_id, delta=appended),
    )


@router.post("/api/session/{thread_id}/messages/delete")
def delete_messages(
    thread_id: str, body: DeleteMessagesBody, ctx: AppContext = Depends(get_context)
) -> dict[str, int]:
    """删除选中的**一或多个问答对**，其余历史不受影响。

    "选中我的或他的，就带上配对的那一问一答"由后端按 `expand_to_turns` 统一扩展：
    用户消息 ↔ 助手回答 ↔ 期间的工具消息属于同一轮，必须整轮增删。
    """
    config, messages = _history_messages(ctx, thread_id)
    graph = ctx.app_state["graph"]
    known = {getattr(m, "id", None) for m in messages}
    unknown = [i for i in body.message_ids if i not in known]
    if unknown:
        raise HTTPException(status_code=404, detail=f"消息不存在：{', '.join(unknown[:3])}")

    doomed_ids = expand_to_turns(messages, list(body.message_ids))
    # 删历史也要占住这条会话（R28-03）：这一句以前是裸 `update_state`，
    # 而用户那一轮正在往同一个父检查点追加 —— 两边后写谁赢，症状是"消息又凭空多回来一条
    # 或者少了一条"。等不到锁就 409（`thread_write` 现在会抛，不再把布尔丢给调用方）。
    with thread_write(thread_id, timeout=session_service.WRITE_WAIT):
        graph.update_state(config, {"messages": [RemoveMessage(id=i) for i in doomed_ids]})
        # 冗余计数与检查点改动同锁同批维护。
        session_service.bump_message_count(ctx.conn, thread_id, -len(doomed_ids))
    # 删消息也是用户动消息（退避锚点跟着刷，审计 #2）。
    session_service.touch_user_activity(ctx.conn, thread_id)
    ctx.conn.commit()
    return {"deleted": len(doomed_ids), "remaining": len(messages) - len(doomed_ids)}


@router.get(
    "/api/sessions",
    response_model=SessionsView,
    response_model_exclude_unset=True,
)
def list_sessions(ctx: AppContext = Depends(get_context)) -> list[object]:
    """会话列表（对话页侧栏）：只列**这次请求那个身份**名下的会话。"""
    rows = session_service.list_rows(ctx.conn, ctx.current_user())
    return [
        {
            # `has_state` 只当内部中间量、**不下线**（`R102-21`）：它在本仓产物/源码/壳三处
            # 0 命中，是一个没人守的线字段 —— 下一次改名没人知道该不该同步。判据仍是
            # "EXISTS 写过东西没有"，但暴露给界面的只有 is_blank 这一个名字。
            **{k: v for k, v in dict(r).items() if k != "has_state"},
            "agent_mode": session_service.resolve_agent_mode(r["agent_mode"], ctx.settings),
            # 侧栏分"她们那条线 / 临时话题"靠的是这个旗标，而不是前端自己拼线程 id 的前缀 ——
            # 那个形状（`s_proactive_<uid>_<role>`，B2 起带身份）的事实归
            # `features/reachout/inbox.py`，写第二处就会漂。
            "is_proactive": str(r["thread_id"]).startswith(PROACTIVE_THREAD_PREFIX),
            # "这一条里一个字的对话都没有"。只给布尔，**不给条数**：一轮对话在 `checkpoints`
            # 里是好几行（R26-07 那个平方级增长就是它），把行数当条数报出去就是骗界面；
            # 而要真条数得逐条线程回放（N 次 msgpack 反序列化），侧栏每次刷新都付一遍不值。
            # EXISTS 判的是"这条线写过东西没有"，正是界面要知道的那一件事。
            "is_blank": not bool(r["has_state"]),
            # 会话指向的角色**在这个主人名下已经不在了**（与 `role_name` 同一个 LEFT JOIN
            # 出来的，见 `storage/threads.session_list_rows` 那段为什么必须带 user_id）。
            # 界面必须拿它而不是拿 `role_name == null` 去猜：`is_blank` 只说"没写过字"，
            # 一条**又空白又角色没了**的行会被 `createSession` 当成"可复用的空白会话"
            # 自动选中，而它发不出第一条消息（`POST /api/chat` 必 404）—— 2026-11-04
            # 真机冒烟红就是撞在这格，库里现场 `s_177eb77300d3`。
            "role_gone": bool(r["role_gone"]),
        }
        for r in rows
    ]


@router.get(
    "/api/session/{thread_id}/turn",
    response_model=SessionTurnView,
    response_model_exclude_unset=True,
)
def get_session_turn(thread_id: str, ctx: AppContext = Depends(get_context)) -> dict[str, object]:
    """ "这一条此刻有没有人在说、说到哪儿了"——**只查进程内登记，不碰检查点**。

    为什么单独一个端点而不是让界面多打几次 `/messages?limit=1`：那一路每次都要
    `graph.get_state()` 把整份检查点快照反序列化回来（一条长会话的快照实测按 MB 计），
    把它当 1 秒一拍的探针用，等于为了问一句"她在吗"每次付一遍全量读的代价。
    这里查的是一次字典查找，跟停旗同一份进程内状态（同一个"这台上后端只有一个进程"的前提）。

    代价是它**看不见已经落地的东西**：没有 `total`，所以主动开口、编辑、删除、别的窗口
    跑完的那一轮全都问不出来 —— 那些还是得靠 `/messages` 那一拍。两个端点是**分工**不是重复：
    这里管"她在说"（要把发现延迟压到 1 秒），`/messages` 管"说完了什么"（5 秒一拍足够）。
    """
    _thread_of(ctx, thread_id)
    return {"inflight": inflight_payload(thread_id)}


# ---------------------------------------------- 只读快照（冗余清单"get_state 4×"的读侧收口）
