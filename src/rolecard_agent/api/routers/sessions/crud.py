"""会话 CRUD：建会话 / 主动会话 / 读会话 / 改会话（标题、角色、模型、模式）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from rolecard_agent.api.auth import Actor
from rolecard_agent.api.deps import DEFAULT_ROLE_ID, AppContext, get_actor, get_context
from rolecard_agent.api.routers.sessions._shared import _thread_of
from rolecard_agent.contracts.response_models import SessionThreadView
from rolecard_agent.core.proactive.proactive_thread import (
    ensure_proactive_thread,
    proactive_thread_id,
)
from rolecard_agent.core.sessions import session_service

router = APIRouter()


class SessionCreate(BaseModel):
    """Create-session request. Omitting `role_id` binds the default assistant."""

    role_id: str | None = None


class ProactiveSessionBody(BaseModel):
    """桌宠面板的落点请求：只要角色 id，线程 id 是从它推出来的（不给客户端猜的机会）。"""

    role_id: str = Field(min_length=1, max_length=64)


class SessionPatch(BaseModel):
    """Session partial update: switch role / rename / set session model override /
    set conversation mode. At least one field required."""

    role_id: str | None = None
    title: str | None = Field(default=None, min_length=1, max_length=100)
    model_name: str | None = None
    # 会话级对话模式：'chat' / 'agent'（显式设置）；null / 空串 = 清除，回落全局默认
    # （settings.agent_default_mode）。
    agent_mode: str | None = None


@router.post("/api/session", status_code=201)
def create_session(
    body: SessionCreate,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """Create a session thread bound to a role. The thread row is what makes the
    LangGraph `thread_id` answerable to "who is talking" (core/schema.sql A2)."""
    role_id = body.role_id or DEFAULT_ROLE_ID
    role = ctx.role_cards.get(role_id)
    thread_id = session_service.create(
        ctx.conn,
        user_id=ctx.current_user(),
        role_id=role_id,
        tool_epoch=ctx.plugins.tool_epoch(),
    )
    ctx.audit.log(
        actor=actor.id, action="create_session", target=thread_id, detail={"role_id": role_id}
    )
    return {"thread_id": thread_id, "role_id": role_id, "role_name": role.role_name}


@router.post("/api/session/proactive", status_code=201)
def open_proactive_session(
    body: ProactiveSessionBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """确保该角色的**主动会话**存在并返回它（设计稿 §7.2.1，桌宠面板的落点）。

    为什么桌宠要这个而不是 `POST /api/session`：这条线是"角色主动找我 + 我回它"的同一处
    历史，角色下次开口读的就是它（`deliver_proactive` 写进同一个线程）。另开一条随机线程
    会让两边各记一半 —— 用户拍的那句"不然和人交流就会断掉记忆了"就是这个意思。

    幂等：从没被主动找过的角色也能先在桌宠上聊起来；被删掉后再调一次会长回同一行
    （已提炼进角色记忆的事实不跟着走，那条边界有断言钉着）。
    """
    role = ctx.role_cards.get(body.role_id)
    thread_id = ensure_proactive_thread(
        ctx.conn, role=role, user_id=ctx.current_user(), tool_epoch=ctx.plugins.tool_epoch()
    )
    ctx.audit.log(
        actor=actor.id,
        action="open_proactive_session",
        target=thread_id,
        detail={"role_id": role.role_id},
    )
    return {"thread_id": thread_id, "role_id": role.role_id, "role_name": role.role_name}


@router.get("/api/session/proactive")
def proactive_session_of(
    role_id: str = Query(..., max_length=64),
    ctx: AppContext = Depends(get_context),
) -> object:
    """问一句"这个角色的主动会话在不在、id 是什么"—— **只读，不建行**。

    为什么要有这条（2026-09-23 用户报"桌宠的历史消息没记录了，切换角色也没"）：面板以前
    是从"最近一条主动消息"倒推线程 id 的，于是**清空抽屉**（`DELETE /api/reachouts`）之后
    行没了、面板就没了读的对象，而那条会话连同历史一直好好地在库里。读历史不该依赖投递记录。
    不建行的理由同 `ensure_proactive_session` 的反面：只是打开面板看一眼，不该在侧栏长出
    一条"从没被找过的角色 · 主动找你"。
    """
    tid = proactive_thread_id(role_id, user_id=ctx.current_user())
    return {"thread_id": tid if session_service.exists(ctx.conn, tid) else None, "role_id": role_id}


@router.get(
    "/api/session/{thread_id}",
    response_model=SessionThreadView,
    response_model_exclude_unset=True,
)
def get_session(thread_id: str, ctx: AppContext = Depends(get_context)) -> object:
    row = _thread_of(ctx, thread_id)
    # 会话指向已被删除的角色：会话本身还在，角色信息降级为空（图侧有同样的兜底）。
    # 降级在 service 里收成一处 —— patch 端点当年漏了这格，"只改个标题"也会 500。
    role_name = session_service.role_name_of(ctx.role_cards, str(row["current_role_id"]))
    return {
        "thread_id": row["thread_id"],
        "user_id": row["user_id"],
        "role_id": row["current_role_id"],
        "role_name": role_name,
        "model_name": row["model_name"],
        # 返回**有效**模式（会话覆盖 or 全局默认）：前端切换钮直接按它渲染当前状态。
        "agent_mode": session_service.resolve_agent_mode(row["agent_mode"], ctx.settings),
    }


@router.patch("/api/session/{thread_id}")
def patch_session(
    thread_id: str,
    body: SessionPatch,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """会话局部更新：切角色（US-1，不触碰历史）/ 重命名 / 设置会话级模型覆盖 /
    切换对话模式（chat/agent，下一轮生效）。

    model_name 语义（model_fields_set 区分"未提供"与"显式置空"）：
    未提供 = 不改；null = 清除覆盖（回落 角色.model_name → 默认）；名字 = 会话覆盖。
    覆盖名必须在有效后端列表里，否则 400（回退由模型解析器兜底，但配置错误仍要大声）。

    agent_mode 同款语义：未提供 = 不改；'chat'/'agent' = 显式覆盖；null/空串 = 清除
    （回落全局默认 AGENT_DEFAULT_MODE）。非法值 400 —— 未知字符串既不等于"清除"也
    不等于任一档，静默吞掉会让前端显示与实际生效值不一致。

    顺序：**先校验完全部字段，再逐项写库**。从前切角色先写、模型/模式的校验后做 ——
    一次 PATCH 同时带 `role_id` 和一个非法 `model_name` 会返回 400，角色却已经换掉了，
    前端拿到的错误答复与库里的真实状态对不上（2026-12-21 审查）。
    """
    conn = ctx.conn
    thread = _thread_of(ctx, thread_id)
    touched = body.model_fields_set & {"role_id", "title", "model_name", "agent_mode"}
    if not touched:
        raise HTTPException(status_code=400, detail="没有任何要更新的字段。")

    if body.model_name is not None and body.model_name.strip() == "":
        body.model_name = None  # 空串 = 清除覆盖

    # ---- 校验（不写库）-----------------------------------------------------
    if "model_name" in body.model_fields_set and body.model_name is not None:
        # 可选项来自**这次调用真会花的那一族**（M2d 尾巴收口之后）：图按本轮主人取凭据
        # （`Runtime.effective_for`），所以校验必须按同一个人 —— 按实例主人过滤会放行一个
        # "存得下、却跑不动"的名字（他那份快照里压根没有这个后端）。
        effective = ctx.model_settings.effective_settings(ctx.settings, user_id=ctx.current_user())
        if body.model_name not in effective.model_backends:
            known = ", ".join(sorted(effective.model_backends))
            raise HTTPException(
                status_code=400, detail=f"未知模型 {body.model_name!r}；可用：{known}"
            )

    mode = body.agent_mode
    if "agent_mode" in body.model_fields_set:
        if mode is not None and mode.strip() == "":
            mode = None  # 空串 = 清除覆盖，回落全局默认
        if mode is not None and mode not in session_service.MODE_CHOICES:
            raise HTTPException(
                status_code=400,
                detail=(f"未知对话模式 {mode!r}；可用：{' / '.join(session_service.MODE_CHOICES)}"),
            )

    if body.title is not None and not body.title.strip():
        raise HTTPException(status_code=400, detail="标题不能为空。")

    # ---- 写库 --------------------------------------------------------------
    if body.role_id:
        # 角色/线程不存在都抛 RoleNotFound → 注册表给 404（`api/errors.py` 的
        # `_FAMILIES`）；这里不再自己 catch —— 漏 catch 的下场是 500 空壳。
        ctx.roles.set_thread_role(
            thread_id, body.role_id, user_id=ctx.current_user(), actor=actor.id
        )

    if "model_name" in body.model_fields_set:
        session_service.set_model(conn, thread_id, body.model_name)
        ctx.audit.log(
            actor=actor.id,
            action="set_session_model",
            target=thread_id,
            detail={"model_name": body.model_name},
        )

    if "agent_mode" in body.model_fields_set:
        session_service.set_mode(conn, thread_id, mode)
        ctx.audit.log(
            actor=actor.id,
            action="set_session_mode",
            target=thread_id,
            detail={"agent_mode": mode},
        )

    if body.title is not None:
        session_service.set_title(conn, thread_id, body.title.strip())

    final_role_id = body.role_id or str(thread["current_role_id"])
    # 角色已被删除（角色 CRUD 的常规后果）：必须降级而不是抛 —— 从前 get_session 与这里
    # 各写一份 try/except，本端点漏了那份，于是"只改个标题"也会 500（审查报告 M1，已复现）。
    role_name = session_service.role_name_of(ctx.role_cards, final_role_id)
    row = session_service.display_row(conn, thread_id)
    return {
        "thread_id": thread_id,
        "role_id": final_role_id,
        "role_name": role_name,
        "title": row["title"] if row else None,
        "model_name": row["model_name"] if row else None,
        "agent_mode": (
            session_service.resolve_agent_mode(row["agent_mode"], ctx.settings) if row else "chat"
        ),
    }
