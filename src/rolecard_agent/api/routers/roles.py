"""管理面配置路由：角色卡 CRUD / 工具目录 / 插件启停。

从 `main.py` 迁出的第一组（C1）。这些都是**操作员动作**，不是 LLM 工具 —— 与
`switch_role` 的设计一致：让模型移动自己的权限边界等于自我授权。

审计（审查报告 M2）：C1 拆分时本文件是"纯搬迁"，于是角色卡 CRUD 成了管理面里唯一
**不写审计**的一组 —— 而 `tool_whitelist` / `knowledge_scopes` / `model_name` 恰恰就是
能力权限、可读文档范围与"数据去哪家模型"的定义，改它们等于改权限。
现在三处都写审计，`detail` 只记**变更了哪些字段**，不记字段内容（角色 prompt 可能很长）。
"""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, UploadFile

from rolecard_agent.api.auth import Actor
from rolecard_agent.api.deps import (
    AppContext,
    get_actor,
    get_context,
)
from rolecard_agent.contracts.response_models import RoleTimelineView, ToolsCatalog
from rolecard_agent.core.memory import (
    add_item as memory_add_item,
)
from rolecard_agent.core.memory import (
    list_items as memory_list_items,
)
from rolecard_agent.core.memory import (
    set_pinned as memory_set_pinned,
)
from rolecard_agent.core.proactive import proactive_state, timeline
from rolecard_agent.features.card_import import (
    CardImportError,
    build_st_v2_card,
    load_card_bytes,
    parse_sillytavern_card,
)
from rolecard_agent.features.reachout import inbox as inbox_store
from rolecard_agent.roles.models import RoleCard, RoleCardCreate, RoleCardUpdate

router = APIRouter()


def _validate_role_model(ctx: AppContext, model_name: str | None) -> None:
    """角色声明的模型后端必须是**这个人真跑得起来**的后端名。

    与 `PATCH /api/session` 的会话级校验同一纪律。角色侧此前不校验，拼错一个名字只能靠
    运行期的"降级 + 留痕"兜 —— 配置错误要当场大声，而不是等用户发现回答质量不对
    （审查报告 L3）。
    按 `current_user()` 而不是实例主人：图取凭据也是按这一轮的主人（`Runtime.effective_for`），
    两处差一个人就会放行一个"存得下、跑不动"的名字。
    """
    if not model_name:
        return
    effective = ctx.model_settings.effective_settings(ctx.settings, user_id=ctx.current_user())
    if model_name not in effective.model_backends:
        known = ", ".join(sorted(effective.model_backends))
        raise HTTPException(status_code=400, detail=f"未知模型 {model_name!r}；可用：{known}")


@router.get(
    "/api/roles",
)
def list_roles(ctx: AppContext = Depends(get_context)) -> list[RoleCard]:
    """All role cards, built-in first.

    `response_model`（P1，2026-10-25）：本仓 107 个端点此前**零处**声明响应模型 ——
    于是 OpenAPI 里 193 个响应只有 82 个带 $ref，且那 82 个全是 `HTTPValidationError`
    （错误响应，不是成功响应）⇒ 前端没有任何"成功响应"的契约可引用，手写类型无法被
    机器校对。声明它之后前端可引用 `components["schemas"]["RoleCard"]`。

    零风险条件（本端点满足）：返回对象本身就是 `RoleCard`（`list_roles()` 的返回类型），
    字段集与模型**完全同源** —— FastAPI 的响应过滤不会切掉任何字段。
    """
    return ctx.role_cards.list_roles()


@router.post("/api/roles", status_code=201)
def create_role(
    data: RoleCardCreate,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    _validate_role_model(ctx, data.model_name)
    created = ctx.role_cards.create(data)
    ctx.audit.log(
        actor=actor.id,
        action="create_role",
        target=created.role_id,
        detail={
            "role_name": created.role_name,
            # 能力权限与知识范围是权限边界，必须留痕；内容本身可能很长，只记条数。
            "tools": None if created.tool_whitelist is None else len(created.tool_whitelist),
            "scopes": len(created.knowledge_scopes or []),
            "model_name": created.model_name,
        },
    )
    return created.model_dump(mode="json")


@router.post("/api/roles/import", status_code=201)
def import_role_card(
    file: UploadFile,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """导入 SillyTavern 角色卡（PNG 内嵌卡或裸 JSON），映射成自家的卡后创建。

    `features/card_import.py` 的 docstring 有完整的字段映射表与对账单口径 —— 路由只做
    三件事：大小闸（与上传同一档）、解析（解不开 400）、落库（重名走 RoleAlreadyExists
    → 409）。世界书/标签这些没有对应物的东西**不静默丢**：report 里计数，界面如实展示。
    """
    raw = file.file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="文件是空的。")
    if len(raw) > ctx.settings.max_upload_bytes:
        raise HTTPException(
            status_code=400,
            detail=f"文件超过上限（{ctx.settings.max_upload_bytes} 字节）。",
        )
    try:
        result = parse_sillytavern_card(load_card_bytes(raw))
    except CardImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    created = ctx.role_cards.create(result.card)
    # 记忆随卡落地（2026-12-27）：解析器只把条目交出来，落库在这里做 —— 用
    # `memory.add_item` 这个唯一写入入口，它自带"完全相同文本不重复插入"。
    # 一条都写不进去不该让整张卡报废（卡已经建好了），所以逐条兜住并如实记账。
    written = 0
    if result.memory:
        for entry in result.memory:
            try:
                stored = memory_add_item(
                    ctx.conn,
                    user_id=ctx.current_user(),
                    bucket=created.role_id,
                    text=entry["text"],
                    source=entry["source"],
                    importance=entry["importance"],
                    category=entry["category"] or "longterm",
                )
            except Exception as exc:  # noqa: BLE001 - 单条坏掉不连累整张卡
                result.report.setdefault("memory_errors", []).append(str(exc)[:200])
                continue
            if stored is None:
                continue
            written += 1
            if entry["pinned"]:
                # `add_item` 不带置顶（那是另一件事：用户亲手钉的）。导出时带了就得还原，
                # 否则往返一趟，用户钉过的那几条会悄悄降回普通条目。
                memory_set_pinned(
                    ctx.conn, user_id=ctx.current_user(), item_id=stored["id"], pinned=True
                )
    result.report["memory_items_written"] = written
    # 关系数值与对话历史（2026-12-27）：与记忆同一条路 —— 有才写，没有就一个字不动。
    restored_relationship = False
    if result.relationship:
        try:
            restored_relationship = _restore_relationship(ctx, created.role_id, result.relationship)
        except Exception as exc:  # noqa: BLE001 - 卡已经建好了，关系没写进去要如实说
            result.report["relationship_error"] = str(exc)[:200]
    result.report["relationship_restored"] = restored_relationship
    if result.sessions:
        try:
            done_s, done_m = _restore_sessions(ctx, created.role_id, result.sessions)
        except Exception as exc:  # noqa: BLE001 - 同上
            result.report["sessions_error"] = str(exc)[:200]
            done_s = done_m = 0
        result.report["sessions_restored"] = done_s
        result.report["messages_restored"] = done_m
    if result.inbox:
        try:
            result.report["inbox_restored"] = inbox_store.restore_inbox(
                ctx.conn, created.role_id, result.inbox, user_id=ctx.current_user()
            )
        except Exception as exc:  # noqa: BLE001 - 卡已经建好了，收件箱没写进去要如实说
            result.report["inbox_error"] = str(exc)[:200]
    ctx.audit.log(
        actor=actor.id,
        action="import_role_card",
        target=created.role_id,
        detail={
            "source_name": result.report.get("source_name"),
            "spec": result.report.get("spec"),
            "memory_items": written,
            "relationship": restored_relationship,
            "sessions": result.report.get("sessions_restored", 0),
            "inbox": result.report.get("inbox_restored", 0),
        },
    )
    return {"role": created.model_dump(mode="json"), "report": result.report}


@router.patch("/api/roles/{role_id}")
def update_role(
    role_id: str,
    data: RoleCardUpdate,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    if "model_name" in data.model_fields_set:
        _validate_role_model(ctx, data.model_name)
    updated = ctx.role_cards.update(role_id, data)
    changed = sorted(data.model_fields_set)
    if changed:  # 空 PATCH 是"什么都没改"，不值得污染审计
        ctx.audit.log(
            actor=actor.id,
            action="update_role",
            target=role_id,
            detail={"fields": changed},
        )
    return updated.model_dump(mode="json")


@router.delete("/api/roles/{role_id}", status_code=204)
def delete_role(
    role_id: str,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> None:
    ctx.role_cards.delete(role_id)
    ctx.audit.log(actor=actor.id, action="delete_role", target=role_id)


@router.get(
    "/api/roles/{role_id}/timeline",
    response_model=RoleTimelineView,
    response_model_exclude_unset=True,
)
def role_timeline(
    role_id: str,
    ctx: AppContext = Depends(get_context),
    limit: int = Query(50, ge=1, le=200),
    before: Annotated[str | None, Query(max_length=120)] = None,
    kinds: Annotated[
        str | None, Query(description="逗号分隔：reachout,memory,memory_correct,thread")
    ] = None,
) -> object:
    """事件簿（设计稿 §6）：把这个角色的主动开口、记下/更正的事实、会话锚点并成一条**只读**轴。

    纯读，所以不写审计 —— "谁翻了时间线"不是运维要关心的事，而这条轴的内容全是用户自己的对话
    与事实，写进审计流水反而是在给它们做第二份留存。
    """
    ctx.role_cards.get(role_id)
    wanted = tuple(k.strip() for k in kinds.split(",") if k.strip()) if kinds else None
    if bad := [k for k in wanted or () if k not in timeline.KINDS]:
        raise HTTPException(
            status_code=400, detail=f"未知的事件种类 {bad}；可用：{' / '.join(timeline.KINDS)}"
        )
    return timeline.build(
        ctx.conn,
        user_id=ctx.current_user(),
        role_id=role_id,
        limit=limit,
        before=before,
        kinds=wanted,
    )


@router.get(
    "/api/tools/catalog",
    response_model=ToolsCatalog,
    response_model_exclude_unset=True,
)
def tools_catalog(ctx: AppContext = Depends(get_context)) -> object:
    """按领域分组的工具目录 —— 角色表单的白名单选择器与插件详情共用。

    工具名对模型有意义，对人是一串"方法名"；每个工具带 docstring 首行作为一句话说明，
    白名单才看得懂。内核工具（domain=None）单独成组。
    """
    kernel: list[dict[str, str]] = []
    domains: dict[str, list[dict[str, str]]] = {}
    for spec in ctx.registry.specs():
        entry = {
            "name": spec.name,
            "description": (spec.tool.description or "").split("\n")[0].strip(),
        }
        if spec.domain is None:
            kernel.append(entry)
        else:
            domains.setdefault(spec.domain, []).append(entry)
    return {"kernel": kernel, "domains": domains}


def _export_relationship(ctx: AppContext, role_id: str) -> dict[str, Any] | None:
    """把关系数值抄成可随卡走的形状；没这行就回 None。

    `affinity` 是"她跟你处到哪一步"的数：从前它只在库里，换机就归零，而她下次开口
    的语气立刻跟着变。语句与口径都在 `core/proactive/proactive_state.exportable()`。
    """
    return proactive_state.exportable(ctx.conn, role_id, user_id=ctx.current_user())


def _export_sessions(ctx: AppContext, role_id: str) -> list[dict[str, Any]]:
    """这个角色的会话 + 每个会话的消息（**每条线程的最新快照**就是全部真相）。

    为什么只取最新一条检查点：langgraph 每轮写的是**整份 state 快照**而不是增量
    （`storage/checkpointer.py` 的模块 docstring 记着这件事），所以一条线程最新的那个
    检查点已经含着完整对话历史；祖先快照是"编辑重跑"的历史版本，对换机没有意义。

    读消息走 `graph.get_state`（与前端回放同一个入口），序列化走
    `message_view.serialize_message`（与前端回放同一个形状）—— 不在这里另写一份，
    否则"导出的历史"与"界面上看到的历史"迟早是两份不一样的。
    """
    from rolecard_agent.api.message_view import serialize_message
    from rolecard_agent.core.agent.graph import build_graph_config
    from rolecard_agent.core.sessions import session_service
    from rolecard_agent.storage import threads as threads_store

    rows = threads_store.role_threads(ctx.conn, role_id, user_id=ctx.current_user())
    graph = ctx.app_state["graph"]
    out: list[dict[str, Any]] = []
    for row in rows:
        thread_id = str(row["thread_id"])
        mode = session_service.resolve_agent_mode(row["agent_mode"], ctx.settings)
        config = build_graph_config(thread_id, ctx.settings, agent_mode=mode == "agent")
        snapshot = graph.get_state(config)
        messages = list((snapshot.values or {}).get("messages") or [])
        out.append(
            {
                "thread_id": thread_id,
                "title": row["title"],
                "model_name": row["model_name"],
                "agent_mode": row["agent_mode"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "messages": [serialize_message(m) for m in messages],
            }
        )
    return out


def _restore_relationship(ctx: AppContext, role_id: str, relationship: dict[str, Any]) -> bool:
    """把关系数值写回去（有就覆盖指定列、没有就新建）。语句归 `proactive_state`。"""
    return proactive_state.restore_exportable(
        ctx.conn, role_id, relationship, user_id=ctx.current_user()
    )


#: 回放形状的 `role` → langchain 消息类。只认导出侧 `serialize_message` 产得出来的那三种。
def _message_of(row: dict[str, Any]) -> Any:
    """把导出时的回放形状还原成 langchain 消息（带 id 与时间戳）。

    `id` 是编辑/删除历史时的寻址依据；回放形状里的 `ts` 背后是
    `additional_kwargs["created_at"]` —— 不还原它，导回去的历史每一行都没有时间，
    而"她什么时候说的这句话"在长会话里是要紧信息（测试实测过：只比正文会漏掉它）。
    """
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    role = str(row.get("role") or "")
    content = row.get("content") or ""
    msg_id = row.get("id")
    extra: dict[str, Any] = {}
    if row.get("ts"):
        extra["created_at"] = row["ts"]
    if role == "user":
        if row.get("image"):
            return HumanMessage(
                content=[
                    {"type": "text", "text": content},
                    {"type": "image_url", "image_url": {"url": row["image"]}},
                ],
                id=msg_id,
                additional_kwargs=extra,
            )
        return HumanMessage(content=content, id=msg_id, additional_kwargs=extra)
    if role == "tool":
        return ToolMessage(
            content=content,
            tool_call_id=str(row.get("tool_call_id") or ""),
            name=str(row.get("name") or ""),
            id=msg_id,
            additional_kwargs=extra,
        )
    kwargs: dict[str, Any] = {"content": content, "id": msg_id, "additional_kwargs": extra}
    if row.get("tool_calls"):
        kwargs["tool_calls"] = row["tool_calls"]
    return AIMessage(**kwargs)


def _restore_sessions(
    ctx: AppContext, role_id: str, sessions: list[dict[str, Any]]
) -> tuple[int, int]:
    """把会话与消息写回去，返回 (会话数, 消息数)。

    已存在的 `thread_id` 跳过而不是覆盖：那是同一台机器上重导同一张卡，
    覆盖等于把用户在这边新聊的内容抹掉 —— 而"导入"从来不该做减法。
    """
    from rolecard_agent.core.agent.graph import build_graph_config
    from rolecard_agent.core.common.thread_locks import thread_write
    from rolecard_agent.core.sessions import session_service
    from rolecard_agent.storage import threads as threads_store

    graph = ctx.app_state["graph"]
    user_id = ctx.current_user()
    done_sessions = done_messages = 0
    for session in sessions:
        thread_id = session["thread_id"]
        if threads_store.thread_exists(ctx.conn, thread_id):
            continue
        threads_store.create_thread(
            ctx.conn,
            thread_id=thread_id,
            user_id=user_id,
            role_id=role_id,
            tool_epoch=ctx.plugins.tool_epoch(),
            title=session.get("title"),
        )
        if session.get("model_name"):
            session_service.set_model(ctx.conn, thread_id, session["model_name"])
        mode = session_service.resolve_agent_mode(session.get("agent_mode"), ctx.settings)
        config = build_graph_config(thread_id, ctx.settings, agent_mode=mode == "agent")
        messages = [_message_of(row) for row in session["messages"]]
        with thread_write(thread_id, timeout=session_service.WRITE_WAIT):
            graph.update_state(config, {"messages": messages, "current_role_id": role_id})
        # 计数在锁外刷（`bump_message_count` 自己就带 `thread_write`，套在里面会自锁死等）
        session_service.bump_message_count(ctx.conn, thread_id, len(messages))
        done_sessions += 1
        done_messages += len(messages)
    return done_sessions, done_messages


__all__ = ["router"]


@router.get("/api/roles/{role_id}/export")
def export_role_card(
    role_id: str,
    include_memory: Annotated[str | None, Query(max_length=32)] = None,
    include_relationship: Annotated[bool, Query()] = False,
    include_sessions: Annotated[bool, Query()] = False,
    include_inbox: Annotated[bool, Query()] = False,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> Response:
    """导出一张角色卡为 ST V2 JSON（设计稿 §3「隐私出口」的实现，R1031-13）。

    **记忆默认不随卡走**；`?include_memory=pinned_active` 显式勾选后只带
    pinned 且 active 的那几行（失效/被取代/未置顶的一律不出门）——借卡、分享、
    换机三种场景里，"她记得什么"永远是你亲手放行的。

    **`?include_memory=all_active`**（2026-12-27）是给**换机 / 重装**这一种场景加的：
    那两档之间从前没有路 —— `pinned_active` 在一条都没置顶的卡上导出 0 条，而换机的
    人恰恰是"想把记忆带走"的那个。这一档带**全部未失效**的条目（仍然不带已失效/被
    取代的：那些留着是为了能查、能撤销，不是"她记得的事"）。

    两档都带 `pinned` / `source` / `importance` / `category`：从前只带后三项，
    于是置顶这条**人工信号**在往返里丢掉了 —— 导出再导入，用户亲手钉过的那几条
    变回普通条目。判据见 `tests/role_memory_export_roundtrip.py`。

    **`include_relationship` / `include_sessions`**（2026-12-27）补的是换机的最后两格：
    好感度这类关系数值（`role_proactive_state`）与对话历史（该角色的会话 + 消息）。
    两个都默认关，与记忆同一条隐私口径 —— 这三样都是"关于你和她的私事"，
    导出/分享不该顺手把它们送出去。开关各自独立，想只要其中一样就只开那一样。
    `include_inbox` 是第五样：她主动找你说过的那些话（`agent_reachout`）。
    实测一张卡 68 条里只有 22 条能在会话历史里找到，剩下 46 条只存在于这张表 ——
    不带走，换台机器后她会忘记自己说过什么。
    """
    if include_memory not in (None, "pinned_active", "all_active"):
        raise HTTPException(
            status_code=400,
            detail=(
                "include_memory 只认 pinned_active（置顶且未失效）"
                "或 all_active（全部未失效，给换机/重装用）。"
            ),
        )
    # 没有 try/except：`RoleNotFound` 已在 `api/errors.py` 的 `_FAMILIES` 里声明为 404，
    # 再 catch 一遍就是第二份文案 —— 从前这里拼 "角色不存在：x"，而 `/api/session` 那条
    # 同族路径给的是异常自带的 "role not found: x"（`test_error_contract.py` 钉的是后者）。
    # 同一个"角色 id 查不到"在同一个 API 上有两种正文，本身就是注册表要消灭的东西。
    # 删前量过：`role_cards.get` 是只读点查，这段里除了 raise 没有任何副作用
    # （不写审计、不回滚、不改状态），所以整段删除，行为只有正文一处的差别。
    card = ctx.role_cards.get(role_id)
    memory_items: list[dict[str, Any]] | None = None
    if include_memory in ("pinned_active", "all_active"):
        active = memory_list_items(ctx.conn, user_id=ctx.current_user(), bucket=role_id)
        picked = [item for item in active if include_memory == "all_active" or item["pinned"]]
        memory_items = [
            {
                "text": item["text"],
                "importance": item["importance"],
                "category": item.get("category"),
                # 置顶是**用户亲手给的信号**，不是模型的判断：往返时丢了它，
                # 用户钉过的那几条会悄悄降回普通条目（2026-12-27 补上）。
                "pinned": bool(item["pinned"]),
                "source": item.get("source") or "manual",
            }
            for item in picked
        ]
    relationship = _export_relationship(ctx, role_id) if include_relationship else None
    sessions = _export_sessions(ctx, role_id) if include_sessions else None
    inbox = (
        inbox_store.exportable_inbox(ctx.conn, role_id, user_id=ctx.current_user())
        if include_inbox
        else None
    )
    payload = build_st_v2_card(card, memory_items, relationship, sessions, inbox)
    ctx.audit.log(
        actor=actor.id,
        action="export_role_card",
        target=role_id,
        detail={
            "include_memory": include_memory,
            "memory_items": len(memory_items or []),
            "relationship": bool(relationship),
            "sessions": len(sessions or []),
            "inbox": len(inbox or []),
        },
    )
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{role_id}.card.v2.json"'},
    )
