"""「服务」子页签的路由：运行时状态视图 + 引用增删 + 优先级/启停 + 深度检测。

架构归一化（引用模型）：模型页（/api/settings/models）是云端端点配置的**唯一事实面**；
这里管理 OCR / 嵌入 / 重排的**引用**——新增 = 从模型页已配置的后端中选择，删除 = 仅把
该后端从本服务的优先级序列中摘除（绝不动模型页配置），配置的编辑只在模型页。
优先级 = 行序，第 1 位即生效。保存即热生效：嵌入/重排经 ctx.rebuild_runtime 重建
KnowledgeBase；OCR 在每次上传时实时读行序。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from rolecard_agent.api.auth import Actor
from rolecard_agent.api.deps import AppContext, get_actor, get_context, reload_fields
from rolecard_agent.api.errors import value_error_to_http
from rolecard_agent.contracts.handwritten_models import (
    ServiceCheckView,
    ServiceProbeItemView,
    ServiceProbeView,
)
from rolecard_agent.contracts.response_models import ServicesView
from rolecard_agent.core.model_settings import client_style
from rolecard_agent.core.probes.model_probe import ProbeTarget, list_models

router = APIRouter()


class EndpointCreateBody(BaseModel):
    """新增引用：从模型页已配置的后端中选择（不做任何配置复制）。"""

    ref_backend: str = Field(min_length=1, max_length=32)


class EndpointPatchBody(BaseModel):
    """启停一行。配置的编辑在模型页 —— 本路由只接受 enabled。"""

    enabled: bool


class ReorderBody(BaseModel):
    """全量优先级：该服务全部端点 id 的一个排列，第 1 位即生效。"""

    order: list[str] = Field(min_length=1)


def _rebuild_if_runtime_affected(ctx: AppContext, key: str, action: str) -> dict[str, Any]:
    """嵌入/重排的实例在 KnowledgeBase 构造时注入，引用变更必须热重建；OCR 每次上传实时读。

    返回要并进响应体的 `reloaded` 字段（成功时为空 dict）。引用变更**已经落库**，
    重建失败不该被讲成整笔失败 —— 尤其是"停用掉唯一可用的嵌入端点"这一步：
    那次重建必然失败（没端点了），用 500 报它，用户会以为没停成、再点一次，
    而此后每次保存都会撞同一个原因，整页像被锁死。
    """
    if key not in ("embedding", "rerank"):
        return {}
    return reload_fields(ctx.reload_runtime(action))


def _row_or_404(ctx: AppContext, key: str, eid: str) -> dict[str, Any]:
    """回写后的那一行。用 `next(..., None)` + 显式 404 —— 旧写法是裸 `next()`，
    未命中会抛 `StopIteration`，被 FastAPI 兜成 500 而不是可读的 404（审查报告 L2）。"""
    for e in ctx.services.rows(key):
        if e.id == eid:
            return dict(e.to_api())
    raise HTTPException(status_code=404, detail=f"服务 {key} 下不存在端点 {eid!r}")


@router.get(
    "/api/services",
    response_model=ServicesView,
    response_model_exclude_unset=True,
)
def list_services(ctx: AppContext = Depends(get_context)) -> object:
    """运行时状态视图（轻检测：配置齐缺 + 本地探活，不发外部请求）。

    能力三类（ocr/embedding/rerank）是本机主人的（设备级）；模型推理序列按**请求的主人**
    过滤 chat 引用（多租户 B1b，方案 A）—— 各看各的对话默认。
    """
    from rolecard_agent.core.models.services import service_status_view

    return service_status_view(
        ctx.services, ctx.model_settings, ctx.settings, user_id=ctx.current_user()
    )


@router.post("/api/services/{key}/endpoints", status_code=201)
def add_service_endpoint(
    key: str,
    body: EndpointCreateBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """新增一条引用（选择模型页已配置的后端；同类服务内一后端至多一条）。"""
    try:
        ctx.services.add(key, ref_backend=body.ref_backend)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"未知服务类别：{key}") from None
    except ValueError as exc:
        raise value_error_to_http(exc) from exc
    ctx.audit.log(
        actor=actor.id,
        action="add_service_endpoint",
        target=f"{key}/{body.ref_backend}",
        detail={"ref_backend": body.ref_backend},
    )
    extra = _rebuild_if_runtime_affected(ctx, key, "新增服务端点")
    return {**_row_or_404(ctx, key, body.ref_backend), **extra}


@router.patch("/api/services/{key}/endpoints/{eid}")
def patch_service_endpoint(
    key: str,
    eid: str,
    body: EndpointPatchBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """启停一行（引用的连接配置在模型页编辑 —— 本路由只管参与与否）。写审计；嵌入/重排热生效。"""
    try:
        ctx.services.patch(key, eid, enabled=body.enabled)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"未知服务类别：{key}") from None
    except ValueError as exc:
        raise value_error_to_http(exc) from exc
    ctx.audit.log(
        actor=actor.id,
        action="update_service_endpoint",
        target=f"{key}/{eid}",
        detail={"enabled": body.enabled},
    )
    extra = _rebuild_if_runtime_affected(ctx, key, "改服务端点")
    return {**_row_or_404(ctx, key, eid), **extra}


@router.delete("/api/services/{key}/endpoints/{eid}", status_code=204, response_model=None)
def delete_service_endpoint(
    key: str,
    eid: str,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> Response:
    """移除一行：引用行只删引用（模型页配置不受影响）；本地实现行不可删。"""
    try:
        ctx.services.delete(key, eid)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"未知服务类别：{key}") from None
    except ValueError as exc:
        raise value_error_to_http(exc) from exc
    ctx.audit.log(
        actor=actor.id,
        action="remove_service_endpoint",
        target=f"{key}/{eid}",
        detail={"scope": "reference_only"},
    )
    extra = _rebuild_if_runtime_affected(ctx, key, "删服务端点")
    if extra:
        # 引用已经删了；204 装不下「但运行期没重载」，改回 200 把话说清。
        return JSONResponse(
            status_code=200,
            content={
                "deleted": True,
                **extra,
                "detail": f"已删除，但运行期未重载：{extra.get('reload_error')}",
            },
        )
    return Response(status_code=204)


@router.put("/api/services/{key}")
def put_service_order(
    key: str,
    body: ReorderBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> object:
    """全量写优先级（第 1 位生效）。嵌入/重排需重建 KnowledgeBase —— 复用热重建通道。

    `key == "models"` 是特例：这一条序列**就是**"哪些模型用于对话"的事实面（拆层后不再
    有 model_backend.usage 列），第 1 位 = 对话默认、其后 = 回退顺序（运行时截到
    `MAX_FALLBACKS` 级）。候选是模型页的全部行，不是"已经用于对话的行"—— 否则第一次
    把某个模型拖进对话就没有入口。改动后热重建默认模型与角色级模型缓存。
    """
    if key == "models":
        # 候选与校验都按**这次请求的主人**那一族后端（M2d）：这一页下面列出的就是这些名字，
        # 换一个集合去校验会出现"界面上有的，保存时说不在配置里"。
        # 写进去的序列也归这个人（多租户 B1b，方案 A 收了 §4.1 的尾巴）：chat 引用行按人，
        # A 存对话序列不会抹掉 B 的，B 的默认/回退各看各的。
        owner = ctx.current_user()
        known = {str(row["name"]) for row in ctx.model_settings.list_backends(user_id=owner)}
        unknown = [n for n in body.order if n not in known]
        if not body.order:
            raise HTTPException(status_code=400, detail="优先级列表不能为空。")
        if unknown:
            raise HTTPException(
                status_code=400,
                detail=f"以下模型不在模型页配置里（或已被删除）：{', '.join(unknown[:3])}",
            )
        if len(set(body.order)) != len(body.order):
            raise HTTPException(status_code=400, detail="优先级列表里出现了重复的模型名。")
        try:
            ctx.model_settings.save_chat_pool(body.order, user_id=owner)
        except Exception as exc:  # noqa: BLE001 - 服务层异常转可读 400
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        ctx.audit.log(
            actor=actor.id,
            action="update_service_order",
            target=key,
            detail={"order": body.order},
        )
        # 默认模型与角色级模型缓存都随优先级变化
        return {
            "service_key": key,
            "order": body.order,
            "reloaded": ctx.reload_runtime("调整服务优先级").reloaded,
        }

    try:
        ctx.services.reorder(key, body.order)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"未知服务类别：{key}") from None
    except ValueError as exc:
        raise value_error_to_http(exc) from exc
    ctx.audit.log(
        actor=actor.id,
        action="update_service_order",
        target=key,
        detail={"order": body.order},
    )
    extra = _rebuild_if_runtime_affected(ctx, key, "调整服务优先级")
    return {"service_key": key, "order": body.order, "reloaded": not extra} | extra


@router.post(
    "/api/services/check",
    response_model=ServiceCheckView,
    response_model_exclude_unset=True,
)
def deep_check(ctx: AppContext = Depends(get_context)) -> object:
    """深度检测：对**当前默认后端**真发一次轻请求（ollama → /api/tags；openai 兼容 → /models）。

    嵌入 / OCR 云端的真实连通性**刻意不在这里自动发起** —— 那会向第三方发请求并消耗
    配额；页面的轻检测（配置齐缺 + 本地探活）已覆盖绝大多数排查场景。

    **这一段从前自己写一遍"探端点 + 列模型"**（审查快照的"三处实现已漂出行为差"那条：
    `base/probes.py` 的 `vision_model_ready` / `core/model_probe.list_models` / 这里）。
    漂出来的第一处实际差别就在这：这里取模型名时**没有过滤空名**，端点回一行缺 `name`
    的怪形状就会在界面上显示出一个空位，而模型页那条路径同一次探测显示的是干净的列表。
    现在这里只负责"探哪一个后端"，**怎么探归 `core.model_probe.list_models` 一处**。
    """
    try:
        backend = ctx.settings.backend(None)
    except KeyError as exc:
        # 默认后端名不在后端集里 = 配置错误。给可读的 400，而不是裸 KeyError → 500。
        raise HTTPException(
            status_code=400,
            detail=f"默认的模型没配好：{exc}。请在「服务」页检查对话优先级的第一位。",
        ) from exc
    # provider 是供应商 id；native 风格（Ollama 及别名）探 /api/tags，openai 兼容探 /models。
    # 这个判定在 `list_models` 的靶子里（`ProbeTarget.style`），这里只留响应键名要用的一面。
    is_ollama = client_style(backend.provider) == "native"
    names, error = list_models(
        ProbeTarget(
            provider=str(backend.provider),
            base_url=backend.base_url,
            api_key=backend.api_key,
            model=backend.model or "",
        )
    )
    probe: dict[str, object] = {"reachable": not error, "detail": error or "200"}
    if names:
        probe["models"] = names[:10]
    # M4：键名按 provider 语义返回（ollama / openai_compatible），不再一律叫 `ollama`，
    # 前端可按 provider 取对应字段，避免错取。
    probe_key = "ollama" if is_ollama else "openai_compatible"
    return {probe_key: probe}


@router.post("/api/services/probe", response_model=ServiceProbeView)
def probe_services(ctx: AppContext = Depends(get_context)) -> object:
    """**真发**一次能力探测并记入探测台账 —— 前端只在首载与「重新检测」调用本路由。

    教训（2026-11-08 实测）：云端的"可用"此前只看配置齐缺，而欠费的硅基流动回
    HTTP 402、`/models` 照回 200 —— 于是服务页写"可用"、对话必挂。判可用的唯一
    诚实办法是真发一次能力请求（嵌入 `/embeddings`、重排 `/rerank`、对话
    `/chat/completions`），所以要有这个**显式**入口。

    配额纪律：普通 `GET /api/services` 只读台账、**绝不**触发外发 —— deep_check 上
    那条"不在页面刷新时向第三方发请求"的规矩原样保留，真请求只来自用户点的这两处。
    跳过规则（本地行 / 无 key 行 / 停用行 / OCR 云端行）与理由见
    `core.probes.service_probe` 的模块契约。
    """
    from rolecard_agent.core.probes.service_probe import probe_all

    results = probe_all(ctx.services, ctx.model_settings, user_id=ctx.current_user())
    return ServiceProbeView(
        probed=len(results),
        results=[ServiceProbeItemView.model_validate(r) for r in results],
    )


__all__ = ["router"]
