"""模型页的路由：读 / 整表保存 / 逐行改（上下文、采样、能力位）/ 增删，以及供应商目录。

从 `settings.py` 按职责拆出的第一组。**凭据语义住在这里**：`api_key` 只写不回读
（缺省 = 保留、空串 = 清除），读侧永远只回 `has_key` 掩码预览。热重建通过
`ctx.rebuild_runtime` —— 重建逻辑属于宿主（create_app），router 只负责在保存成功后调用它。

不管：探活与目录拉取（`settings_probes.py`）、运行环境页签的 env 只读视图
（`settings_runtime.py`）、跨会话记忆（`settings_memory.py`）。聚合入口是 `settings.py`。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from rolecard_agent.api.auth import Actor
from rolecard_agent.api.deps import AppContext, get_actor, get_context, reload_fields
from rolecard_agent.contracts.response_models import (
    ModelProvidersView,
    ModelSettingsView,
)
from rolecard_agent.core.model_settings import (
    ModelSettingsError,
    is_keyless_provider,
    provider_catalog,
)

router = APIRouter()


class BackendSpec(BaseModel):
    """One model backend row from the settings page.

    `api_key` is write-only: omitted/None = keep the stored key for this name; "" = clear it.
    The GET endpoint never returns keys, so this round-trip rule is what keeps saves from
    silently erasing them.
    """

    name: str = Field(min_length=1, max_length=32)
    provider: str = Field(min_length=1)
    base_url: str | None = None
    model: str = Field(min_length=1)
    api_key: str | None = None
    # 用途（chat/embedding/rerank/ocr）：**过渡字段**，界面不再选它。写进来只翻译成
    # `service_endpoint` 的引用行（chat 由它决定，其余三类由服务页写），读出去是派生值。
    usage: str = "chat"
    # 本地 Ollama 的实际上下文窗口（tokens）；None = 引擎默认（常为 2048）。
    num_ctx: int | None = None
    # 后端能力位（换模型对所有角色统一生效）：视觉=能否收图（徽标 + 调用前拦截的一半证据，
    # 见 core/nodes._reject_unsupported_vision）；
    # 工具=工具调用是否可用（某些云端 VLM 带 tools 会返回空 → 关掉后该轮不绑工具）。
    supports_vision: bool = False
    supports_tools: bool = True


class ModelSettingsBody(BaseModel):
    default: str | None = None
    backends: list[BackendSpec]
    # None = 保留当前回退链（默认/回退的编辑入口已统一到「服务」页签的优先级列表；
    # 模型页保存不再顺带覆写，避免两个入口互相覆盖）。
    fallbacks: list[str] | None = None


def _models_payload(ctx: AppContext) -> dict[str, object]:
    """模型页的读形状（GET 与 PUT 响应同一份，前端不必猜两次不一样）。

    `providers` 按**这次请求的主人**过滤（M2d）：他只看得见自己的凭据组。
    `default`/`fallbacks` 读的也是**这个人的** chat 引用序列（多租户 B1b，方案 A 收了
    §4.1 的尾巴）：对话默认/回退链花谁的 key 由谁定 —— 界面的"当前默认"从此对得上
    实际跑的那台。
    """
    user = ctx.current_user()
    return {
        "default": ctx.model_settings.default_backend(user_id=user),
        "providers": ctx.model_settings.list_providers(user_id=user),
        "fallbacks": ctx.model_settings.list_fallbacks(user_id=user) or [],
    }


@router.get(
    "/api/settings/models",
    response_model=ModelSettingsView,
    response_model_exclude_unset=True,
)
def get_model_settings(ctx: AppContext = Depends(get_context)) -> object:
    """模型设置。api_key 永不回明文 —— 只有 has_key 掩码预览。

    只有 `providers` 一个视图（批次②③ 之后旧 `backends` 平铺投影已随界面一起下线）：
    凭据组 → 组下模型行，`used_by` 是派生只读值。内部的 `list_backends()` 还在（服务页与
    工厂消费那套"后端行"形状），但它不再是对外契约。
    """
    return _models_payload(ctx)


@router.get(
    "/api/settings/model-providers",
    response_model=ModelProvidersView,
    response_model_exclude_unset=True,
)
def get_model_providers() -> object:
    """供应商目录（动态扩展）：设置页「模型」页签的下拉从这里取，不再写死前端。"""
    return {"providers": provider_catalog()}


class ModelContextBody(BaseModel):
    """只改一个后端的上下文窗口；null = 回落到引擎默认。"""

    num_ctx: int | None = None


@router.patch("/api/settings/models/{name}/context")
def patch_model_context(
    name: str,
    body: ModelContextBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """单独改某后端的 num_ctx 并热重建（对话菜单悬浮面板的快速通道）。

    为什么不让前端走整表 PUT：那要求前端持有全部行与回退链，改一个数字却要重传整套
    配置——写放大且易把并发编辑互相覆盖。这里只改一列。名称不存在 → 404（KeyError）。
    """
    try:
        ctx.model_settings.set_num_ctx(name, body.num_ctx, user_id=ctx.current_user())
    except KeyError:
        raise HTTPException(status_code=404, detail=f"模型 {name!r} 不存在。") from None
    ctx.audit.log(
        actor=actor.id,
        action="update_model_context",
        target=name,
        detail={"num_ctx": body.num_ctx},
    )
    return {"name": name, "num_ctx": body.num_ctx} | reload_fields(
        ctx.reload_runtime("改上下文窗口")
    )


class ModelSamplingBody(BaseModel):
    """只改一个后端的采样惩罚。**字段不给默认值**：没出现的键不动，出现且为 null = 清回"不传"。

    与 `ModelContextBody` 同一套取舍 —— 走整表 PUT 要前端持有全部行与回退链，改一个数
    却重传整套配置，写放大且并发编辑互相覆盖。
    """

    repeat_penalty: float | None = None
    frequency_penalty: float | None = None
    presence_penalty: float | None = None

    def given(self) -> dict[str, float | None]:
        return self.model_dump(exclude_unset=True)


@router.patch("/api/settings/models/{name}/sampling")
def patch_model_sampling(
    name: str,
    body: ModelSamplingBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """改一行的采样惩罚（重复 / 频率 / 存在）并热重建。回的是**库里的现值**，不是请求回显。

    惩罚项与 temperature 一样只能在**构造期**传进客户端（调用期 bind 会被 Ollama 丢到
    请求顶层而忽略），所以这里必须 `rebuild_runtime()` —— 不重建就是"存下了但没生效"。
    """
    given = body.given()
    if not given:
        raise HTTPException(status_code=400, detail="没有要保存的内容。")
    try:
        stored = ctx.model_settings.set_sampling(name, given, user_id=ctx.current_user())
    except KeyError:
        raise HTTPException(status_code=404, detail=f"模型 {name!r} 不存在。") from None
    # dict 不变：`dict[str, float | None]` 不是 `dict[str, object]`，交给审计要显式过一道。
    detail: dict[str, object] = dict(given)
    ctx.audit.log(actor=actor.id, action="update_model_sampling", target=name, detail=detail)
    return {"name": name, **stored} | reload_fields(ctx.reload_runtime("改采样惩罚"))


@router.put("/api/settings/models")
def put_model_settings(
    body: ModelSettingsBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """保存后端集合并热重建（下一轮对话即用新后端，无需重启进程）。

    api_key 语义：缺省/None = 保留**该凭据组**已存的 key；空串 = 清除 —— 否则每次没重输
    key 的保存都会把 key 抹掉。同一 (供应商, 端点) 下的多个模型共用一把 key，所以"在已有
    供应商下再加一个模型"不需要重填凭据。fallbacks = 失败自动回退链（≤2 级，按序尝试）。"""
    # 凭据校验前置：需要 key 的端点没有 key 时，保存即拒绝 —— 否则会存进一个
    # "重建时才炸"的配置（实测：热重建抛 Missing credentials）。
    for b in body.backends:
        if is_keyless_provider(b.provider):
            continue
        if b.api_key:
            continue
        if ctx.model_settings.has_key_for_endpoint(
            b.provider, b.base_url, user_id=ctx.current_user()
        ):
            continue  # 组里已有 key：这一行只是同端点的另一个模型，不必重输
        raise ModelSettingsError(
            f"模型 {b.name} 用的厂商 {b.provider} 还没有密钥（api_key）；本地 Ollama 无需填写。"
        )
    # default/fallbacks 缺省 = 保留当前值（编辑入口已统一到「服务」页签优先级列表）。
    current_default = ctx.model_settings.default_backend(user_id=ctx.current_user()) or "local"
    ctx.model_settings.save(
        user_id=ctx.current_user(),
        default=body.default or current_default,
        backends=[b.model_dump() for b in body.backends],
        fallbacks=body.fallbacks,
    )
    # 管理面变更必须留痕（H3）。审计只记**结构**（名称/用途/默认/回退链），绝不记 key。
    ctx.audit.log(
        actor=actor.id,
        action="update_model_settings",
        target=body.default or current_default,
        detail={
            "backends": [
                {
                    "name": b.name,
                    "provider": b.provider,
                    "usage": b.usage,
                    "key_changed": b.api_key is not None,
                }
                for b in body.backends
            ],
            "fallbacks": body.fallbacks,
        },
    )
    # 同上：`save()` 已经提交，建不起来只该是「存下了、没装上」，不是「保存失败」。
    return _models_payload(ctx) | reload_fields(ctx.reload_runtime("整表保存模型设置"))


# ---------------------------------------------------------------- 逐条写入（新模型页）


class AddModelBody(BaseModel):
    """添加一行模型（测连通过之后才允许调这里）。"""

    model: str = Field(min_length=1)
    provider_id: str | None = None
    provider: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    # 配置名（session/角色卡引用它）；缺省由 (供应商, 模型名) 生成
    name: str | None = None
    num_ctx: int | None = None
    supports_vision: bool | None = None
    supports_tools: bool | None = None


@router.post("/api/settings/models", status_code=201)
def post_add_model(
    body: AddModelBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """只加一行：不重排别的行、不覆写回退链（那是整表 `PUT` 的旧习惯）。

    加完热重建，下一轮对话就能选到它；如果这是整套配置里的第一行，它同时成为对话默认
    （否则"加完模型仍然不能对话"是最难查的那种空配置）。
    """
    added = ctx.model_settings.add_model(
        user_id=ctx.current_user(),
        model=body.model,
        provider=body.provider,
        base_url=body.base_url,
        api_key=body.api_key,
        group_id=body.provider_id,
        name=body.name,
        num_ctx=body.num_ctx,
        supports_vision=body.supports_vision,
        supports_tools=body.supports_tools,
    )
    ctx.audit.log(
        actor=actor.id,
        action="add_model",
        target=added["name"],
        detail={
            "provider_id": added["provider_id"],
            "model": body.model,
            "key_given": bool(body.api_key),
        },
    )
    # 201 + `reloaded` 而不是 500：配置已经写进库了，用 5xx 讲这件事会让前端整笔回滚，
    # 用户按提示重试又撞「这个配置名已经存在」—— 他既不知道该信哪句，也没法再试一次。
    return _models_payload(ctx) | {"added": added} | reload_fields(ctx.reload_runtime("加模型"))


@router.delete("/api/settings/models/{name}", status_code=204, response_model=None)
def delete_model(
    name: str,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> Response:
    """删一行模型。组里没别的模型时连凭据一起删；服务页引用行同步删除（2026-11-08 起，
    原为呈现「失效」不动 —— 模型页删了，服务页不许再挂「引用已失效」幽灵行）。"""
    try:
        ctx.model_settings.remove_model(name, user_id=ctx.current_user())
    except KeyError:
        raise HTTPException(status_code=404, detail=f"模型 {name!r} 不存在。") from None
    ctx.audit.log(actor=actor.id, action="delete_model", target=name, detail={})
    outcome = ctx.reload_runtime("删模型")
    if not outcome.reloaded:
        # 行（连同凭据组）已经删了；204 装不下「但运行期没重载」这句话，改回 200 说清。
        return JSONResponse(
            status_code=200,
            content={
                "deleted": True,
                **reload_fields(outcome),
                "detail": f"已删除，但运行期未重载：{outcome.error}",
            },
        )
    return Response(status_code=204)


class CapabilityBody(BaseModel):
    """探测结论写回。`null` = 这一项没测过（保持 `?`），不是"测过且不支持"。

    只有**出现在请求里**的字段会被写：`{"supports_tools": null}` 是把工具改回"没测过"，
    不带这个键才是"别动它"。
    """

    supports_vision: bool | None = None
    supports_tools: bool | None = None


@router.patch("/api/settings/models/{name}/capabilities")
def patch_model_capabilities(
    name: str,
    body: CapabilityBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """写回能力位并热重建（徽标与调用前拦截都读这一处，界面不再自己判）。"""
    given = body.model_dump(exclude_unset=True)
    try:
        ctx.model_settings.set_capabilities(name, given, user_id=ctx.current_user())
    except KeyError:
        raise HTTPException(status_code=404, detail=f"模型 {name!r} 不存在。") from None
    ctx.audit.log(
        actor=actor.id,
        action="update_model_capabilities",
        target=name,
        detail=dict(given),
    )
    row = next(
        b
        for b in ctx.model_settings.list_backends(user_id=ctx.current_user())
        if str(b["name"]) == name
    )
    return {**row, **reload_fields(ctx.reload_runtime("写回能力位"))}
