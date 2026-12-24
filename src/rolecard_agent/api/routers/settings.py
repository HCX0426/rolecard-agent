"""模型后端设置路由：读取（key 只写不回读）与保存（热重建）。

从 `main.py` 迁出的第 5 组（C1）。热重建通过 `ctx.rebuild_graph` —— 重建逻辑属于宿主
（create_app），router 只负责在保存成功后调用它。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from rolecard_agent.api.auth import Actor
from rolecard_agent.api.deps import AppContext, get_actor, get_context
from rolecard_agent.api.errors import value_error_to_http
from rolecard_agent.base.observability import TraceEvent, logline
from rolecard_agent.base.paths import user_data_root
from rolecard_agent.base.text import text_of
from rolecard_agent.config import SECRET_FIELD_NAMES, Settings
from rolecard_agent.contracts.handwritten_models import (
    MemoryConsolidatedView,
    ModelCatalogView,
    ProbeOutcomeView,
    SettingsMemoryView,
)
from rolecard_agent.contracts.response_models import (
    ModelProvidersView,
    ModelSettingsView,
    RuntimeSettingsView,
)

# `/api/settings/memory` 的契约由 `handwritten_models` 接管（R1031-30）。自动生成那份不再
# 出现在这里 —— 同一个名字两个来源就是两套事实；重跑 wire_response_models 会把它接回来，
# 届时按这条注释再删一次（工具的接线表还不知道"手写已接管"这件事）。
from rolecard_agent.core import runtime_settings
from rolecard_agent.core.model_settings import (
    ModelSettingsError,
    declared_model_names,
    is_keyless_provider,
    provider_catalog,
)
from rolecard_agent.core.retention import run_retention
from rolecard_agent.storage.db import RETENTION_BACKUP_DIRNAME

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
    ctx.rebuild_runtime()
    return {"name": name, "num_ctx": body.num_ctx}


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
    ctx.rebuild_runtime()
    return {"name": name, **stored}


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
    try:
        ctx.rebuild_runtime()
    except Exception as exc:  # noqa: BLE001 - 构建失败要给出可读原因，而不是 500 空壳
        raise HTTPException(status_code=500, detail=f"模型建不起来：{exc}") from exc
    return _models_payload(ctx)


# ---------------------------------------------------------------- 逐条写入与探测（新模型页）


class TargetBody(BaseModel):
    """ "给哪个端点问一次"的四种给法，按精确度排：

    1. 只给 `provider_id` —— 已配置的凭据组（key 由服务端取，从不在网络上往返）；
    2. 给 `provider` + `base_url` —— 同端点已被配置过则复用它的 key；
    3. 再带上 `api_key` —— 抽屉里正在填一把新 key（或换一个中转端点复用旧 key）；
    4. 什么都不给只给 `provider` —— 用该厂商的默认端点。
    """

    provider_id: str | None = None
    provider: str | None = None
    base_url: str | None = None
    api_key: str | None = None


class CatalogBody(TargetBody):
    """拉模型列表。没有字段是刻意的：这一步只需要知道问谁。"""


@router.post(
    "/api/settings/models/catalog",
    response_model=ModelCatalogView,
    response_model_exclude_unset=True,
)
def post_model_catalog(body: CatalogBody, ctx: AppContext = Depends(get_context)) -> object:
    """这个端点提供哪些模型名（添加抽屉的第二步：选，而不是抄）。

    为什么是 **POST**：拉 OpenAI 兼容的 `/models` 要带 key，而 key 绝不进 query string
    （会被访问日志、代理日志与浏览器历史留下来）。原设计稿写的是 GET + query，落地时改了。

    **拉不到不是错误**：中转站经常给不全列表，所以这里回 200 + `detail`，界面据此退回
    "手填模型名"，而不是把一次列表失败显示成配置失败。

    **magpie 档多两样**（官方 integrating.md §1）：`catalog` 带上网关 `/v1/models` 多给的
    显示名与上下文窗口（下拉副标题用），`online` 是 `/api/hello` 的结论 —— 对端答的
    `name` 不是 `magpie` 就说明占着这个端口的不是网关。两件都**只在这条分支上问**：
    设置页打开时不跑探活（那会拿 1 秒去赌首屏），失败也只体现在这两个字段上。
    """
    from rolecard_agent.config import magpie_probe
    from rolecard_agent.core.probes.model_probe import list_model_rows, resolve_target

    target = resolve_target(
        ctx.model_settings,
        user_id=ctx.current_user(),
        provider_id=body.provider_id,
        provider=body.provider,
        base_url=body.base_url,
        api_key=body.api_key,
    )
    rows, error = list_model_rows(target)
    result: dict[str, object] = {
        "models": [str(row["id"]) for row in rows],
        "reachable": not error,
        "detail": error,
    }
    if target.provider == "magpie":
        # 探活排在拉列表**之后**：列表通了就已经证明有东西在那儿，`online` 只用来回答
        # "是不是 magpie"，失败时补一句人话，不覆盖 HTTP 层给的原因。
        # 列表**连不上**（不是 HTTP 拒绝，是异常）时不再问 `/api/hello`：两发都是同一个
        # 回环连接超时，叠成两倍，而结论一个字都不会多（2026-12-25 实测 Windows 连死端口
        # 2 秒/发，`MAGPIE_PROBE_TIMEOUT` 压不下去这个数，它是 TCP 栈的）。
        answered = not error or error.startswith(("HTTP ", "返回"))
        online = magpie_probe(target.base_url) if answered else False
        result["catalog"] = rows
        result["online"] = online
        if not online:
            note = (
                "magpie 网关未运行（/api/hello 没答 magpie）"
                if answered
                else "这个端点连不上，没再问 /api/hello"
            )
            result["detail"] = f"{error}；{note}" if error else note
    return result


class ProbeBody(TargetBody):
    model: str = Field(min_length=1)
    # 两项默认 false：工具探测要烧一次配额，视觉探测要**把图片发出去**（红线动作）。
    # 界面上它们是确认卡里的两个按钮，不是"顺手全测"。
    test_tools: bool = False
    test_vision: bool = False


@router.post(
    "/api/settings/models/probe",
    response_model=ProbeOutcomeView,
    response_model_exclude_unset=True,
)
def post_model_probe(
    body: ProbeBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """测连 + 可选的能力探测。**纯测量，不落库** —— 结论由界面确认后另走 capabilities。

    返回里 `calls_used`（真发出去几次推理）与 `vision_source`（free-metadata /
    uploaded-image / not-tested）是给人看的代价账：确认卡上写的"会发几次请求、发不发图片"
    与这里同源，不另编一份。
    """
    from rolecard_agent.core.probes.model_probe import probe, resolve_target

    target = resolve_target(
        ctx.model_settings,
        user_id=ctx.current_user(),
        provider_id=body.provider_id,
        provider=body.provider,
        base_url=body.base_url,
        api_key=body.api_key,
        model=body.model,
    )
    result = probe(target, test_tools=body.test_tools, test_vision=body.test_vision).to_api()
    ctx.audit.log(
        actor=actor.id,
        action="probe_model",
        target=body.model,
        detail={
            "provider": target.provider,
            "test_tools": body.test_tools,
            "test_vision": body.test_vision,
            "reachable": result["reachable"],
            "calls_used": result["calls_used"],
        },
    )
    return result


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
    try:
        ctx.rebuild_runtime()
    except Exception as exc:  # noqa: BLE001 - 配置已写进去，生效失败必须说清而不是静默
        raise HTTPException(status_code=500, detail=f"配置已保存，但生效失败：{exc}") from exc
    return _models_payload(ctx) | {"added": added}


@router.delete("/api/settings/models/{name}", status_code=204)
def delete_model(
    name: str,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> None:
    """删一行模型。组里没别的模型时连凭据一起删；服务页引用行同步删除（2026-11-08 起，
    原为呈现「失效」不动 —— 模型页删了，服务页不许再挂「引用已失效」幽灵行）。"""
    try:
        ctx.model_settings.remove_model(name, user_id=ctx.current_user())
    except KeyError:
        raise HTTPException(status_code=404, detail=f"模型 {name!r} 不存在。") from None
    ctx.audit.log(actor=actor.id, action="delete_model", target=name, detail={})
    ctx.rebuild_runtime()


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
    ctx.rebuild_runtime()
    return next(
        b
        for b in ctx.model_settings.list_backends(user_id=ctx.current_user())
        if str(b["name"]) == name
    )


# ---------------------------------------------------------------- 运行环境（只读展示）

# 密钥类字段：只回掩码，绝不把明文送出进程（与模型页 has_key 纪律一致）。
# 名单不在这里列第二遍（`R28-14` 的②）—— 唯一出处是 `config.SECRET_FIELD_NAMES`，
# 而 `runtime_settings` 在导入时用它校对可编辑注册表，所以这一行是引用而不是清单。
_SECRET_FIELDS = SECRET_FIELD_NAMES


def _display(value: object, *, secret: bool) -> str:
    """把配置值变成可展示文本：None → 未设置；密钥 → 掩码；布尔 → `"0"/"1"`。

    布尔为什么不能"原样"（`str(True)` = `"True"`）：写侧收的是 `"0"/"1"`（truthy/falsy
    同一口径），前端判据是 `value !== "0"` —— 读侧发 `"False"` 两关都过，界面显示
    "已开启"，下一轮对话才知道没关（`R102-15`，truthy/falsy 族的第四个成员）。
    """
    if value is None or value == "" or value == []:
        return "未设置"
    if isinstance(value, bool):
        return "1" if value else "0"
    text = str(value)
    if secret:
        return f"…{text[-4:]}" if len(text) > 8 else "••••"
    return text


def runtime_payload(
    settings: Settings,
    overrides: dict[str, Any] | None = None,
    model_names: list[str] | None = None,
) -> dict[str, object]:
    """env 部署期配置的只读分组视图（运行环境页签的数据源）。

    边界（通用 vs 特有的归一化约定）：**模型后端 / 服务引用是操作员在线配置**
    （模型页 / 服务页签，DB 是事实面）；可编辑子集（EDITABLE 集合）走「运行环境」页签
    保存即热生效（DB 覆盖 env，rebuild 换装）；其余（认证 / 观测 / 路径）仍只读——
    它们随进程构建，改了也只能重启，界面上如实标注。
    """
    overrides = overrides or {}
    defaults = Settings()
    # 动态文案占位（注册表里目前只有 {ocr_python} 一处）：填当前值，其余 note 一律字面量。
    dynamic = {"ocr_python": settings.ocr_python or "(自动发现 .venv-ocr)"}
    groups: list[dict[str, object]] = []
    for group_key, group_label in runtime_settings.RUNTIME_GROUPS:
        rows: list[dict[str, object]] = []
        for spec in runtime_settings.RUNTIME_FIELDS:
            if spec.group != group_key or not spec.show:
                continue
            field = spec.field
            value = getattr(settings, field)
            secret = field in _SECRET_FIELDS
            overridden = field in overrides
            shown = _display(value, secret=secret)
            default_shown = _display(getattr(defaults, field), secret=secret)
            choices: list[str] | None = None
            if spec.choices:
                choices = list(spec.choices)
            elif spec.choices_from == "models":
                choices = model_names or []
            elif spec.choices_from == "backends":
                choices = sorted(settings.model_backends)
            note = spec.note
            for placeholder, current in dynamic.items():
                note = note.replace("{" + placeholder + "}", current)
            rows.append(
                {
                    "key": spec.env_key,
                    "field": field,
                    "label": spec.label,
                    "value": shown,
                    "default": default_shown,
                    # changed = 与出厂默认不同；overridden = DB 覆盖在位（≠ changed：
                    # env 也可能与出厂默认不同）
                    "changed": shown != default_shown,
                    "overridden": overridden,
                    # 秘钥永不出明文：覆盖在位时前端输入框只显示占位
                    "override_value": None if (secret or not overridden) else str(overrides[field]),
                    "kind": spec.kind,
                    "choices": choices,
                    "note": note,
                }
            )
        groups.append({"key": group_key, "label": group_label, "items": rows})
    return {
        "note": "标「可改」的项在本页保存即热生效（DB 覆盖 env，清空即回落 env 值）；"
        "只读项（认证 / 观测 / 路径 / OCR 解释器）随进程构建，需改 .env 重启。"
        "模型本身与它连哪家厂商、以及各用途的优先顺序，在「模型」「服务」两页管。",
        "groups": groups,
    }


@router.get(
    "/api/settings/runtime",
    response_model=RuntimeSettingsView,
    response_model_exclude_unset=True,
)
def get_runtime_settings(ctx: AppContext = Depends(get_context)) -> object:
    """运行环境视图：当前生效值（env + DB 覆盖叠加）vs 默认值，密钥只回掩码。"""
    return runtime_payload(
        ctx.settings,
        runtime_settings.load_overrides(ctx.conn),
        declared_model_names(ctx.conn),
    )


class RuntimeUpdateBody(BaseModel):
    """字段名 → 提交值。None/空串 = 清除该覆盖（回落 env）；未出现的字段 = 不变。"""

    values: dict[str, str | None]


@router.put("/api/settings/runtime")
def put_runtime_settings(
    body: RuntimeUpdateBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """保存运行环境覆盖并热重建：联网/检索/超时/思考等即时生效，无需重启进程。

    校验失败（未知字段/非法枚举/坏数字）整体拒绝 400，不落半套配置；秘钥字段不回明文，
    输入留空 = 保持现状。保留档位（历史数据那三条）保存**当场**清一次（用户 2026-11-09：
    "超过多少天得自动删除旧历史审计数据" —— 从前只在开机跑，改了等重启等于承诺没上线）。
    """
    if not body.values:
        raise HTTPException(status_code=400, detail="没有要保存的配置项。")
    try:
        runtime_settings.save_overrides(ctx.conn, body.values)
    except ValueError as exc:
        raise value_error_to_http(exc) from exc
    ctx.audit.log(
        actor=actor.id,
        action="update_runtime_settings",
        target="runtime",
        detail={"fields": sorted(body.values)},
    )
    ctx.rebuild_runtime()
    # 渠道配置（qq_*）保存后热重启渠道任务（2026-10-25 渠道可配置化）：rebuild 只换
    # 图与注册表，后台任务不跟着换 —— 渠道要 stop(复位)→start(读新配置)。
    # 其余字段保存时 restart 是无害的（总闸关着 → start 留痕即返）。
    # 键的两种形态都要认：前端提交 env 键（QQ_CHANNEL_ENABLED），脚本提交字段名
    # （qq_channel_enabled）—— save_overrides 会归一成后者，所以**这里**判断要在
    # 归一后的形态上做（实测：只看 body.values 时 env 键形态永远不中，restart 静默丢失）。
    saved_fields = {f.lower() for f in body.values}
    if any(f.startswith("qq_") for f in saved_fields):
        channel = ctx.runtime.background_task("qq-channel")
        if channel is not None and hasattr(channel, "restart"):
            channel.restart()
    # 保留档位保存即清（与开机走同一个 `run_retention`，档位读的是 rebuild 刚换进槽位的
    # effective —— `ctx.settings` 读穿同一对象，这里不重新叠覆盖，免得第二份读取姿势）。
    # 每次保存都跑一遍是刻意的：三条判据 0 = 永不清，成本就是几条 DELETE 谓词；而"改了
    # 天数但什么都没发生"才是这条产品承诺最坏的形状。有清理量才落事件（同开机 R102-64）。
    pruned = run_retention(
        ctx.conn, ctx.settings, backup_dir=user_data_root() / RETENTION_BACKUP_DIRNAME
    )
    if any(pruned.values()):
        logline(
            "notice",
            "runtime-retention",
            "retention 清理（保存触发）："
            + ", ".join(f"{key}={count}" for key, count in pruned.items()),
        )
    return runtime_payload(
        ctx.settings,
        runtime_settings.load_overrides(ctx.conn),
        declared_model_names(ctx.conn),
    )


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
    if rebuilt:
        ctx.rebuild_runtime()
    return _memory_payload(ctx)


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


class PromptEnhanceBody(BaseModel):
    # 与 ChatMessage.message 同一个上限：增强提示同样会进模型调用与轨迹，不给上限
    # 就等于允许一次请求把超大文本塞进 checkpoint（审查报告 P2）。
    text: str = Field(min_length=1, max_length=8000)


@router.post("/api/prompt/enhance")
def enhance_prompt(body: PromptEnhanceBody, ctx: AppContext = Depends(get_context)) -> object:
    """增强提示词：把草稿改写得更清晰具体（用户 2026-09-17 提出，照紧凑 IDE 的输入区观感）。

    用默认对话模型做一次纯改写调用——不建会话、不入历史。失败给可读 502，
    空文本 400。这是"工具性请求"，所以不写审计（审计留痕的是管理面变更）。

    从前长在 `sessions.py`（2026-10-24 冗余清单搬层）：它是无状态的模型工具调用，
    与"会话"毫无关系 —— 和模型工具性端点（服务页探针一族）同住本文件才对。
    """
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="没有可增强的内容。")
    model = ctx.app_state["default_model"]
    prompt = (
        "你是提示词工程师。把下面的用户草稿改写为更清晰、具体、信息完整的提示词："
        "补全模糊指代、明确期望的输出与格式；若草稿已足够清晰则做最小润色。"
        "只输出改写后的文本本身，不要解释、不要加引号。保持原语言。\n\n草稿：\n" + text
    )
    try:
        out = model.invoke(prompt)
    except Exception as exc:  # noqa: BLE001 - 模型侧失败给可读原因，不抛栈
        raise HTTPException(
            status_code=502, detail=f"增强失败（模型调用错误）：{type(exc).__name__}"
        ) from exc
    # 分块回复（多模态模型的常态形态）必须走唯一的取值实现：`str(content)` 会把 Python
    # repr 原样贴回用户的输入框（架构审计报告 P1-8）。
    enhanced = text_of(out).strip()
    if not enhanced:
        raise HTTPException(status_code=502, detail="增强失败：模型没有返回内容。")
    return {"text": enhanced}


__all__ = ["router"]
