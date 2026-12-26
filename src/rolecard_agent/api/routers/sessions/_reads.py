"""只读查询：会话列表 / 轮次状态 / 历史回放 / 上下文预算 / 删除 / 上传。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, UploadFile
from langchain_core.messages import HumanMessage

from rolecard_agent.api.deps import AppContext, get_context
from rolecard_agent.api.message_view import serialize_message
from rolecard_agent.api.routers.sessions._shared import (
    _bump_count_committed,
    _thread_of,
    inflight_payload,
)
from rolecard_agent.base.scopes import UPLOAD_SCOPE
from rolecard_agent.contracts.response_models import SessionContextView, SessionMessagesView
from rolecard_agent.core.common.thread_locks import thread_write
from rolecard_agent.core.ingest import upload_service
from rolecard_agent.core.sessions import session_service

router = APIRouter()


def _read_snapshot(ctx: AppContext, thread_id: str) -> Any:
    """只读场景（历史回放 / 上下文预算）的检查点快照。

    纯读不需要 `recursion_limit` 与对话模式解析 —— 那两样是**跑一轮**才要的（写侧的
    `_history_messages` 是另一个形状）。裸 config 就够了；归属校验由调用方的
    `get_thread` 负责，这里不重复。
    """
    return ctx.app_state["graph"].get_state({"configurable": {"thread_id": thread_id}})


@router.get(
    "/api/session/{thread_id}/messages",
    response_model=SessionMessagesView,
    response_model_exclude_unset=True,
)
def get_session_messages(
    thread_id: str,
    ctx: AppContext = Depends(get_context),
    limit: int = Query(default=500, ge=0),
) -> dict[str, object]:
    """历史消息回放（来源：checkpoint，而非单独的聊天记录表）——
    点击历史会话续聊时，前端用它恢复消息区。

    `limit`：默认只回**最近 500 条**（0 = 全部）。长对话一次全量返回既慢又没用
    （界面本来也只从底部看起）；`total`/`truncated` 让前端能如实说明"只显示了最近 N 条"
    （审查报告 P2：无分页）。
    """
    _thread_of(ctx, thread_id)
    # 探针那一路（前端镜像对每条后台会话周期性打 `?limit=1`，只为 total 与在飞半句）
    # 读冗余计数，**不碰检查点**：一次全量反序列化对"数一下有多少条"是几个数量级的
    # 浪费（2026-10-04 审查快照「5 秒贵探针」条的主修）。NULL = 从未对账（旧会话 /
    # 升级上来的库）：这一趟照旧真读，顺手把列校准 —— 以后每一拍都是廉价的。
    if limit == 1:
        known = session_service.message_count(ctx.conn, thread_id)
        if known is not None:
            return {
                "messages": [],
                "total": known,
                "limit": limit,
                "truncated": False,
                "inflight": inflight_payload(thread_id),
            }
    snapshot = _read_snapshot(ctx, thread_id)
    raw = (snapshot.values or {}).get("messages", [])
    # tool_call_id → 入参：历史工具行要能显示"搜了什么"（单条 ToolMessage 看不到入参）。
    call_args: dict[str, dict] = {}
    for m in raw:
        for tc in getattr(m, "tool_calls", None) or []:
            if tc.get("id"):
                call_args[str(tc["id"])] = dict(tc.get("args") or {})
    rows = [serialize_message(m, call_args) for m in raw]
    total = len(rows)
    if limit and total > limit:
        rows = rows[-limit:]
    # 真读过的这一趟顺手对账：冗余计数校准到检查点的真相（写探针依赖它不走漂）。
    session_service.record_message_count(ctx.conn, thread_id, total)
    ctx.conn.commit()
    return {
        "messages": rows,
        "total": total,
        "limit": limit,
        "truncated": len(rows) < total,
        # 这一条会话此刻有没有"正在生成、还没进检查点"的那一句。`None` = 没有；
        # 有则是 `{"text": 已经投送出去的那段}`，一个字都还没有时是 `{"text": ""}`。
        # 为什么读它而不是把在飞的字提前写进历史：LangGraph 每个**超步**才落一次检查点，
        # 助手整句要等 `call_model` 返回才算一条消息 —— 副本实测那一轮里第二读者要空等
        # 7.6 秒（见 `core/common/thread_locks.py` 那节的数）。而这几个字是**已经过守卫投送**的，
        # 给第二个读者看它不绕过任何 fail-closed 纪律；写进 checkpoint 才是（那会造出
        # 一条"半句的历史"，停止生成与提取都会被它骗）。
        # 它随 `?limit=1` 那个探针一起回，所以对话界面不用多打一次请求就能知道"她在打字"。
        "inflight": inflight_payload(thread_id),
    }


# PromptEnhanceBody / enhance_prompt 搬去了 `api/routers/settings_probes.py`（2026-10-24 冗余
# 清单：它是无状态的模型工具调用，与"会话"毫无关系 —— 长在这里是杂物间的开始；
# 2026-12-25 设置组拆模块后它落在"问一次端点"那一组）。


@router.get(
    "/api/session/{thread_id}/context",
    response_model=SessionContextView,
    response_model_exclude_unset=True,
)
def get_session_context(thread_id: str, ctx: AppContext = Depends(get_context)) -> object:
    """这一会话最近一轮的**上下文预算事实**：模型实际看到了多少条历史、被裁掉多少条。

    为什么需要它（而不是只靠 SSE 的 `context_trimmed` 事件）：事件只在当轮到达浏览器，
    刷新页面就没了；而"早期对话已经被裁掉"是一个**持续为真**的状态 —— 用户重新打开会话
    时同样应该看得到。数值来自 checkpoint 里的 state，所以进程重启也还在。

    `budget` 回的是当前配置值：它可能和当时那一轮不同（操作员改过 `CONTEXT_MAX_CHARS`），
    所以两个数字一起给出，界面不会误导。
    """
    _thread_of(ctx, thread_id)
    snapshot = _read_snapshot(ctx, thread_id)
    values = snapshot.values or {}
    return {
        "trimmed": int(values.get("context_trimmed") or 0),
        "kept": int(values.get("context_kept") or 0),
        "budget": ctx.settings.context_max_chars,
    }


@router.delete("/api/session/{thread_id}", status_code=204)
def delete_session(thread_id: str, ctx: AppContext = Depends(get_context)) -> None:
    """删除会话：thread 行与**全部载体表**一并清掉，不留孤儿（`R102-26`）。

    名单与删除收在 `storage/threads.delete_thread_everywhere` 一处、现数现用，经
    `session_service.delete_everywhere` 持锁调用 —— 从前这里写死 `("checkpoints",
    "writes")` 两张表，`command_approval` 恰好漏掉，已删会话的待批审批就这么永远挂在
    队列上（点它是对一条不存在的会话做决定）。
    """
    _thread_of(ctx, thread_id)
    session_service.delete_everywhere(ctx.conn, thread_id)


@router.post("/api/session/{thread_id}/upload", status_code=201)
def upload_report(
    thread_id: str, file: UploadFile, ctx: AppContext = Depends(get_context)
) -> object:
    """US-7 上传入口：归属校验 → 落盘/登记（同步）→ 解析/建索引（**后台**，P3-3）。

    **同步 `def`** 仍然保留：落盘是流式磁盘 IO、登记是 sqlite，都在本请求里做 ——
    400（超限/空文件）必须当场回答。改掉的是**重活的去向**：OCR 子进程（最长 120 秒）
    与嵌入入索引从"让这个 HTTP 请求挂着等"改成 `submit_processing` 后台跑，201 先回
    `status=processing`，终局说明由后台经 sink 补投回这条会话（进度看
    `GET /api/uploads/tasks/{task_id}`）。事件循环从来不是问题（同步 def 走线程池）——
    这一刀买的是**进度可见**：从前用户只能对着一个挂着的请求干等 120 秒。

    三条分路（判据都在 `upload_service`）：
      * 不可解析（后缀不在白名单）→ 同步算说明并答终局（与旧行为逐键一致，不进后台）；
      * 同字节且台账已过重活（indexed/parsed/extracted）→ 同步答终局，**不再重跑**
        （索引按 task_id 幂等，OCR 重传白跑 120 秒没有意义）；
      * 其余（可解析、failed 重试、pending 补跑）→ 受理说明先注入，**再**起后台 ——
        顺序反了的话，极快完成的后台可能把终局说明抢在受理说明前面写进会话。

    异常映射（超限/空文件 → 400）与归属校验（非本人会话 → 404）不变；登记了但解析
    硬失败从前是本请求翻 500，现在落台账 failed、由进度端点读出（同样的信息，从
    响应头挪进轮询）。
    """
    thread = _thread_of(ctx, thread_id)
    persisted = upload_service.persist_upload(
        reader=file.file,
        filename=file.filename or "report.bin",
        user_id=str(thread["user_id"]),
        upload_dir=ctx.settings.upload_dir,
        ingestion=ctx.ingestion,
        # 传现值而不是吃 UPLOAD_MAX_BYTES 出厂兜底：`MAX_UPLOAD_BYTES` 调小后界面预检
        # 报小值、这里仍按 20MB 放行就是两个事实面（2026-10-30 安全审计 #5；
        # upload_service 那句"HTTP 路由显式传现值"的注释此前从未被兑现）。
        max_bytes=ctx.settings.max_upload_bytes,
    )

    def _inject_note(outcome: upload_service.UploadOutcome) -> None:
        """把这句说明插回**这条会话**的检查点（注入与用户写的是同一份，须持写锁 R28-03）。

        同步答复与后台终局共用这一处：闭包只捕获 `ctx`（属性读穿到 Runtime，热重建后
        读到的是新配置）与 `thread_id`；连接是 `ThreadLocalConnection`，后台线程拿的是
        自己那条 —— 与 reachout 网关把 `conn` 放在数据类字段里给多线程共用同一依据。
        """
        with thread_write(thread_id, timeout=session_service.WRITE_WAIT):
            ctx.app_state["graph"].update_state(
                {"configurable": {"thread_id": thread_id}},
                {"messages": [HumanMessage(content=outcome.note)]},
            )
            # 冗余计数与检查点改动同锁同批维护：说明消息也是一条。
            _bump_count_committed(ctx, thread_id=thread_id, delta=1)
            # 说明消息也是会话内容：updated_at 要动 —— 侧栏"刚刚"、同步指纹都指着它。
            # 上传说明由用户的上传动作触发，算用户侧活动（退避锚点一起刷，审计 #2）。
            session_service.touch_user_activity(ctx.conn, thread_id)
            ctx.conn.commit()

    outcome = upload_service.terminal_outcome(persisted)
    if outcome is None and not persisted.parseable:
        outcome = upload_service.process_upload(
            persisted,
            thread_id=thread_id,
            ingestion=ctx.ingestion,
            knowledge=ctx.knowledge,
            knowledge_scope=UPLOAD_SCOPE,
            ocr_candidates=ctx.ocr_candidates,
            tracer=ctx.tracer,
        )
    if outcome is not None:
        _inject_note(outcome)
        return outcome.response()

    _inject_note(upload_service.processing_outcome(persisted))
    upload_service.submit_processing(
        persisted,
        thread_id=thread_id,
        ingestion=ctx.ingestion,
        knowledge=ctx.knowledge,
        knowledge_scope=UPLOAD_SCOPE,
        ocr_candidates=ctx.ocr_candidates,
        tracer=ctx.tracer,
        sink=_inject_note,
    )
    return upload_service.processing_outcome(persisted).response()


__all__ = ["router"]
