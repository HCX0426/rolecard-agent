"""跨会话记忆：开关与节奏、整桶文本、逐条增删改、合并与模型整理。

从 `settings.py` 按职责拆出的第四组。作用域口径统一走 `?role_id=`（缺省 = 全局桶），
`?category=` 再限定一层；管理动作一律写审计，但**只记结构与体量**，不记记忆内容。

不管：记忆的存储与渲染（`core/memory/`）、提取与整理算法（`core/memory/memory_distill.py`）、
运行环境页签（`settings_runtime.py`）。聚合入口是 `settings.py`。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from rolecard_agent.api.auth import Actor
from rolecard_agent.api.deps import AppContext, get_actor, get_context, reload_fields
from rolecard_agent.base.observability import TraceEvent
from rolecard_agent.contracts.handwritten_models import (
    MemoryConsolidatedView,
    SettingsMemoryView,
)
from rolecard_agent.core import runtime_settings

router = APIRouter()


# ---------------------------------------------------------------- 跨会话记忆


class MemoryBody(BaseModel):
    """记忆面板的保存负载：任选其一提交，缺省 = 该字段不变。

    `enabled` = 总开关（走 runtime 覆盖保存 + 热重建，下一轮对话即生效）；
    `content`  = 记忆全文（None = 不变；"" = 清空）；
    `extract_turns` = 自动提取的节奏（None = 不变；**0 = 关掉自动那条，只留手动按钮**）；
    `category` = 只作用在**某一层**（记忆分层，2026-10-30；None = 整桶，旧语义）。

    为什么整段覆写要能限定层：界面按板块显示某一层的文本，用户在"项目记忆"板块里点保存 ——
    若还按整桶删，他另外三层的条目就全没了。一个"保存"毁掉没看见的内容是最坏的交互。
    """

    enabled: bool | None = None
    content: str | None = None
    extract_turns: Annotated[int | None, Field(ge=0, le=200)] = None
    category: Annotated[str | None, Field(default=None, max_length=16)] = None


def _require_role(ctx: AppContext, role_id: str) -> None:
    """角色作用域的守卫：角色不存在 → 404（避免凭空造出孤立的记忆桶）。"""
    if not ctx.role_cards.exists(role_id):
        raise HTTPException(status_code=404, detail=f"角色 {role_id!r} 不存在。")


def _memory_payload(
    ctx: AppContext, role_id: str | None = None, category: str | None = None
) -> dict[str, object]:
    """记忆面板数据。role_id=None → 全局用户记忆；给定 → 该角色专属记忆。

    `items` 是事实面（逐条可编辑/钉住/删除），`content` 是按注入顺序渲染出来的同一份 ——
    两个字段不是两处真相：前者是行，后者是那几行的文本视图，界面两种用法都能拿。
    `over_limit` 用来提示"建议整理"（超限的保底淘汰在写入时已做，模型合并是显式动作）。

    `category` = 只看某一层（记忆分板块，2026-10-30）；None = 全部层。
    """
    from rolecard_agent.core import memory as mem

    bucket = role_id if role_id else mem.GLOBAL_BUCKET
    all_items = mem.list_items(ctx.conn, user_id=ctx.current_user(), bucket=bucket)
    items = [i for i in all_items if category is None or i["category"] == category]
    content, _ = mem.render_memory(
        ctx.conn,
        user_id=ctx.current_user(),
        bucket=bucket,
        categories=(category,) if category else None,
    )
    active = [i for i in all_items if i["invalidated_at"] is None]
    # 每层各几条 —— 面板上的分板块标签要显示"长期记忆 5 / 会话记忆 2"，那两个数得在
    # 同一次读取里给齐，不能让前端再发 N 次请求自己数（那就是第二个事实面）。
    counts = {
        layer: sum(1 for i in active if i["category"] == layer) for layer in mem.MEMORY_CATEGORIES
    }
    return {
        "enabled": ctx.settings.memory_enabled,
        "role_id": role_id,
        "category": category,
        "content": content,
        "items": items,
        "counts": counts,
        "active_count": len(active),
        "limit": mem.MAX_ITEMS_PER_BUCKET,
        "over_limit": len(active) >= mem.MAX_ITEMS_PER_BUCKET,
        # 自动提取那一档的回显（0 = 关，只留手动按钮）：读的是**有效值**，与那个开关同源。
        "extract_turns": (
            ctx.settings.memory_extract_turns if ctx.settings.memory_extract_auto else 0
        ),
    }


@router.get(
    "/api/settings/memory",
)
def get_memory(
    ctx: AppContext = Depends(get_context),
    role_id: str | None = Query(None, max_length=64),
    category: str | None = Query(None, max_length=16),
) -> object:
    """跨会话记忆：开关（有效值）+ 条目 + 渲染文本。

    `?role_id=` 切到该角色的专属记忆；`?category=` 只看某一层（记忆分板块）。
    """
    if role_id:
        _require_role(ctx, role_id)
    return _memory_payload(ctx, role_id, category)


@router.put(
    "/api/settings/memory",
    response_model=SettingsMemoryView,
    response_model_exclude_unset=True,
)
def put_memory(
    body: MemoryBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
    role_id: str | None = Query(None, max_length=64),
) -> object:
    """保存记忆。全局作用域：开关变化走 runtime 覆盖（保存即热重建）+ 整段文本按行覆写条目；
    角色作用域（`?role_id=`）：只改该角色的桶，**不接受改开关**（开关是全局的）。

    整段覆写只动**未钉住**的条目 —— 用户特意钉的东西不该被一次整段保存抹掉。
    审计只记结构与体量（开关/字符数/作用域），不记记忆内容。
    """
    from rolecard_agent.core import memory as mem

    bucket = role_id if role_id else mem.GLOBAL_BUCKET
    if role_id:
        _require_role(ctx, role_id)
        if body.enabled is not None:
            raise HTTPException(
                status_code=400, detail="记忆注入开关是全局设置，不能在角色作用域下修改。"
            )
        if body.extract_turns is not None:
            raise HTTPException(
                status_code=400, detail="自动提取的节奏是全局设置，不能在角色作用域下修改。"
            )
        if body.content is None:
            raise HTTPException(status_code=400, detail="没有要保存的内容。")
        mem.replace_bucket_from_text(
            ctx.conn,
            user_id=ctx.current_user(),
            bucket=bucket,
            text=body.content,
            category=body.category,
        )
        ctx.audit.log(
            actor=actor.id,
            action="update_role_memory",
            target=f"memory:{role_id}",
            detail={"chars": len(body.content), "category": body.category},
        )
        return _memory_payload(ctx, role_id, body.category)

    if body.enabled is None and body.content is None and body.extract_turns is None:
        raise HTTPException(status_code=400, detail="没有要保存的内容。")
    saved_chars = 0 if body.content is None else len(body.content)
    rebuilt = False
    if body.content is not None:
        mem.replace_bucket_from_text(
            ctx.conn,
            user_id=ctx.current_user(),
            bucket=mem.GLOBAL_BUCKET,
            text=body.content,
            category=body.category,
        )
    if body.enabled is not None:
        runtime_settings.save_overrides(ctx.conn, {"memory_enabled": "1" if body.enabled else "0"})
        rebuilt = True
    if body.extract_turns is not None:
        # 界面上只有**一个**控件（关闭 / 每 N 轮），落到配置里是两个字段：
        # 0 = 关掉自动那条并把节奏留在原值（下次打开还是原来那个 N），>0 = 开 + 设成 N。
        # env 侧那两个字段仍各自独立可配，这里只是不逼用户在界面上做两次决定。
        turns = body.extract_turns
        values: dict[str, str | None] = (
            {"memory_extract_auto": "0"}
            if turns == 0
            else {"memory_extract_auto": "1", "memory_extract_turns": str(turns)}
        )
        runtime_settings.save_overrides(ctx.conn, values)
        rebuilt = True
    ctx.audit.log(
        actor=actor.id,
        action="update_memory",
        target="memory",
        detail={
            "enabled": body.enabled,
            "chars": saved_chars,
            "extract_turns": body.extract_turns,
        },
    )
    # 开关已经落库（`save_overrides` 内部 commit）：这一轮不重建不该被讲成保存失败 ——
    # 用户按「失败」回滚界面，库里却是新值，两处真相互相矛盾。
    extra = reload_fields(ctx.reload_runtime("保存记忆设置")) if rebuilt else {}
    return _memory_payload(ctx) | extra


class MemoryItemBody(BaseModel):
    """新增一条记忆。`role_id` 走查询参数，与整桶接口同一个作用域口径。

    `category` = 落在哪一层（longterm/session/project/self）；不传 = longterm。
    """

    text: Annotated[str, Field(min_length=1, max_length=2000)]
    category: Annotated[str | None, Field(default=None, max_length=16)] = None


class MemoryItemPatchBody(BaseModel):
    """改一条：文本、钉住状态、显著性档位任选其一。

    `importance` 用 `int | None` 而不是 `int`：0（次要）是一个**要能显式写进去**的值，
    拿 None 当"没给"才能把"改成 0"和"没打算改"分开。
    """

    text: Annotated[str | None, Field(default=None, max_length=2000)] = None
    pinned: bool | None = None
    importance: int | None = None
    #: 落在哪一层（记忆分层，2026-10-30）。空 = 不改（PATCH 时）；新增时默认 longterm。
    category: str | None = None


@router.post("/api/settings/memory/item")
def post_memory_item(
    body: MemoryItemBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
    role_id: str | None = Query(None, max_length=64),
) -> object:
    """面板手动加一条事实（source=manual）。角色作用域必须先有该角色。

    `body.category` = 落在哪一层（longterm/session/project/self）；不传 = longterm。
    """
    from rolecard_agent.core import memory as mem

    if role_id:
        _require_role(ctx, role_id)
    bucket = role_id if role_id else mem.GLOBAL_BUCKET
    added = mem.add_item(
        ctx.conn,
        user_id=ctx.current_user(),
        bucket=bucket,
        text=body.text,
        source="manual",
        category=body.category or "longterm",
    )
    if added is None:
        raise HTTPException(status_code=400, detail="传入的记忆内容为空。")
    ctx.audit.log(
        actor=actor.id,
        action="add_memory_item",
        target=f"memory:{bucket}",
        detail={"chars": len(added["text"])},
    )
    return _memory_payload(ctx, role_id)


@router.patch("/api/settings/memory/item/{item_id}")
def patch_memory_item(
    item_id: int,
    body: MemoryItemPatchBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
    role_id: str | None = Query(None, max_length=64),
) -> object:
    """改一条的文本、钉住状态、显著性档位（0 次要 / 1 一般 / 2 要紧），或把它移到另一层。"""
    from rolecard_agent.core import memory as mem

    if mem.get_item(ctx.conn, item_id, user_id=ctx.current_user()) is None:
        raise HTTPException(status_code=404, detail=f"记忆条目不存在：{item_id}")
    updated: dict[str, object] = {}
    owner = ctx.current_user()
    if body.text is not None:
        updated = mem.edit_item(ctx.conn, user_id=owner, item_id=item_id, text=body.text) or {}
    if body.category is not None:
        # 改层：只动 category，文本不动（所以传空文本 + category 即可）。
        updated = (
            mem.edit_item(
                conn=ctx.conn, user_id=owner, item_id=item_id, text="", category=body.category
            )
            or {}
        )
    if body.pinned is not None:
        updated = mem.set_pinned(ctx.conn, user_id=owner, item_id=item_id, pinned=body.pinned) or {}
    if body.importance is not None:
        updated = (
            mem.set_importance(ctx.conn, user_id=owner, item_id=item_id, importance=body.importance)
            or {}
        )
    if not updated:
        raise HTTPException(status_code=400, detail="没有要保存的内容。")
    ctx.audit.log(
        actor=actor.id,
        action="update_memory_item",
        target=f"memory_item:{item_id}",
        detail={
            "pinned": updated.get("pinned"),
            "importance": updated.get("importance"),
            "category": updated.get("category"),
            "chars": len(str(updated.get("text") or "")),
        },
    )
    return _memory_payload(ctx, role_id)


class MemoryMergeBody(BaseModel):
    """合并两条时**留下的那条改成什么句子**。不给就退回"两句拼一起"那个兜底写法。

    为什么允许不给：合并这条路将来会被「整理记忆」那种批量动作复用，那时没人逐条改句子。
    为什么界面一定要给（面板上是可编辑的预填框）：拼出来的句子会重复、常常也读不通，
    它是兜底不是结果。
    """

    text: Annotated[str | None, Field(default=None, max_length=2000)] = None


@router.post("/api/settings/memory/item/{keep_id}/merge/{drop_id}")
def merge_memory_item(
    keep_id: int,
    drop_id: int,
    body: MemoryMergeBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
    role_id: str | None = Query(None, max_length=64),
) -> object:
    """把两条合成一条（S-3 的后端那一半，零迁移：`superseded_by` / `invalidated_at` 早就在表里）。

    三条挡在门口的判定，都是"这一步会不会污染记忆"而不是参数校验：
      - 任一条不存在 → 404；
      - **同一条记忆不许跟自己合** → 400（否则留下的那条会被自己退役，界面上凭空少一条）；
      - **跨角色不许合** → 400：那不是整理，是把一个人的事实搬进另一个人的脑子。
    被合掉那条走 `invalidate_item`（退役不物理删），所以整理错了能回滚、能查来路。
    """
    from rolecard_agent.core import memory as mem

    keep = mem.get_item(ctx.conn, keep_id, user_id=ctx.current_user())
    drop = mem.get_item(ctx.conn, drop_id, user_id=ctx.current_user())
    if keep is None or drop is None:
        raise HTTPException(
            status_code=404,
            detail=f"记忆条目不存在：{keep_id if keep is None else drop_id}",
        )
    if keep_id == drop_id:
        raise HTTPException(status_code=400, detail="不能把一条记忆和它自己合并。")
    if keep["role_id"] != drop["role_id"]:
        raise HTTPException(
            status_code=400,
            detail="只能合并同一个记忆桶里的两条（全局与角色之间不许互搬）。",
        )
    merged = mem.merge_items(
        ctx.conn,
        user_id=ctx.current_user(),
        keep_id=keep_id,
        drop_id=drop_id,
        text=body.text,
    )
    if merged is None:
        raise HTTPException(status_code=400, detail="合并没做成（条目可能刚被删掉）。")
    ctx.audit.log(
        actor=actor.id,
        action="merge_memory_item",
        target=f"memory_item:{keep_id}",
        detail={"dropped": drop_id, "chars": len(str(merged.get("text") or ""))},
    )
    return _memory_payload(ctx, role_id)


@router.delete("/api/settings/memory/item/{item_id}")
def remove_memory_item(
    item_id: int,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
    role_id: str | None = Query(None, max_length=64),
) -> object:
    """删除一条。用户明确删除 = **物理删**（留个"已删除"的行只是把隐私留在盘上）；
    自动退役才走 `invalidated_at`。"""
    from rolecard_agent.core import memory as mem

    if not mem.delete_item(ctx.conn, user_id=ctx.current_user(), item_id=item_id):
        raise HTTPException(status_code=404, detail=f"记忆条目不存在：{item_id}")
    ctx.audit.log(
        actor=actor.id, action="delete_memory_item", target=f"memory_item:{item_id}", detail={}
    )
    return _memory_payload(ctx, role_id)


@router.post(
    "/api/settings/memory/consolidate",
    response_model=MemoryConsolidatedView,
    response_model_exclude_unset=True,
)
def consolidate_memory(
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
    role_id: str | None = Query(None, max_length=64),
) -> object:
    """「整理记忆」：让模型对一个记忆桶做 MERGE / INVALID（一次真模型调用，用户点才跑）。

    为什么不是超限自动触发（写路径上）：一次整理是一次模型调用，把它塞进"记一条事实"
    会让那件本该秒回的事变慢且可能失败 —— 超限时的**保底淘汰**（最弱的转失效）留在
    写入路径上，真正的合并是这里的显式动作（设计稿 §3 决策点 C）。
    只写 `invalidated_at` / `superseded_by`，不物理删任何行 —— 整理坏了最坏是回滚一个标记。
    """
    from rolecard_agent.core import memory as mem
    from rolecard_agent.core.memory import memory_distill

    if not ctx.settings.memory_enabled:
        raise HTTPException(status_code=400, detail="跨会话记忆当前是关闭的 —— 先打开它再整理。")
    if role_id:
        _require_role(ctx, role_id)
    bucket = role_id or mem.GLOBAL_BUCKET
    # 「提取精华」和「整理记忆」是同一件事的两个入口（都要判断"哪些是事实、谁顶替谁"），
    # 所以共用 `MEMORY_EXTRACT_BACKEND` 这一个旋钮：填了就用它，没填就用默认后端 —— 与今天
    # 完全一致。**"哪个模型碰过我的记忆文本"必须只有一个答案**（审计「档案角色的记忆该由谁来判」）。
    backend = (ctx.settings.memory_extract_backend or "").strip() or None
    outcome = memory_distill.consolidate(
        ctx.conn,
        user_id=ctx.current_user(),
        model=ctx.runtime.resolve_role_model(backend),
        bucket=bucket,
        # 后端名跟着模型一起进账：默认那条记在"未指名"下，指定了就该记在它名下（「云端 token
        # 与成本累计」）。
        backend=backend,
        tracer=ctx.tracer,
    )
    report = outcome["report"]
    ctx.audit.log(
        actor=actor.id,
        action="consolidate_memory",
        target=f"memory:{bucket}",
        detail={k: v for k, v in report.items() if v and k != "detail"},
    )
    ctx.tracer.emit(
        TraceEvent(
            event="memory_consolidate",
            node="memory",
            role_id=role_id,
            tokens=report.get("tokens"),
            detail={k: v for k, v in report.items() if v},
        )
    )
    if not outcome["ok"]:
        raise HTTPException(status_code=502, detail=report["detail"] or "模型调用失败。")
    return {"report": report, **_memory_payload(ctx, role_id)}


@router.delete("/api/settings/memory")
def delete_memory(
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
    role_id: str | None = Query(None, max_length=64),
    category: str | None = Query(None, max_length=16),
) -> object:
    """清空记忆桶（开关不动）。给定 role_id 只清该角色的；给定 category 只清那一层。

    管理动作必须留痕。
    """
    from rolecard_agent.core import memory as mem

    bucket = role_id if role_id else mem.GLOBAL_BUCKET
    if role_id:
        _require_role(ctx, role_id)
    rows = mem.list_items(
        ctx.conn,
        user_id=ctx.current_user(),
        bucket=bucket,
        include_invalidated=True,
    )
    if category:
        rows = [r for r in rows if r["category"] == category]
    for item in rows:
        mem.delete_item(ctx.conn, user_id=ctx.current_user(), item_id=item["id"])
    ctx.audit.log(
        actor=actor.id,
        action="clear_role_memory" if role_id else "clear_memory",
        target=f"memory:{bucket}",
        detail={"items": len(rows), "category": category},
    )
    return _memory_payload(ctx, role_id, category)
