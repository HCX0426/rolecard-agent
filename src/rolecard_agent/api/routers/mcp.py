"""MCP server 接入路由（架构计划 C·§6.1 的 operator 自助入口）。

四态：list / create / update / delete + 单服务器"测试连接"。所有写操作：
  * 经 `mcp_store` 校验（http/https 带主机、id 合法；URL 由 operator 主动填 → 本机/内网亦可）；
  * 写审计（actor=操作者，detail **不含 headers 值**，只记 url/transport/enabled）；
  * 成功后 `ctx.reload_runtime()` 热重载 registry（新增/停用即时生效，无需重启）；
    重载失败只降级成「存下了、暂时没生效」，不报成整笔失败。

安全红线：这是 operator 动作，绝不注册成 LLM 可调用工具（自我扩权）。headers 里的密钥
只写不回读：GET/写响应一律掩码，PATCH 省略 headers = 保留原值、传 {{}} = 清空。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from rolecard_agent.api.auth import Actor
from rolecard_agent.api.deps import AppContext, get_actor, get_context, reload_fields
from rolecard_agent.api.errors import value_error_to_http
from rolecard_agent.contracts.handwritten_models import McpTestResultView
from rolecard_agent.contracts.response_models import ChannelsView, McpServersView
from rolecard_agent.core.plugins import mcp_store

router = APIRouter()


class McpCreateBody(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=80)
    url: str
    headers: dict[str, str] | None = None
    enabled: bool = True


class McpPatchBody(BaseModel):
    display_name: str | None = Field(default=None, max_length=80)
    url: str | None = None
    headers: dict[str, str] | None = None
    enabled: bool | None = None


@router.get(
    "/api/mcp/servers",
    response_model=McpServersView,
    response_model_exclude_unset=True,
)
def list_mcp_servers(ctx: AppContext = Depends(get_context)) -> dict[str, Any]:
    """受管 MCP server 列表（headers 掩码）。env 侧高级配置不进本视图。"""
    rows = mcp_store.list_rows(ctx.conn)
    effective = mcp_store.effective_servers(ctx.conn, ctx.settings.mcp_servers)
    return {
        "servers": [mcp_store.to_api(r) for r in rows],
        "effective_count": len(effective),
    }


@router.post("/api/mcp/servers", status_code=201)
def create_mcp_server(
    body: McpCreateBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> dict[str, Any]:
    try:
        row = mcp_store.create(
            ctx.conn,
            id=body.id,
            display_name=body.display_name,
            url=body.url,
            headers=body.headers,
            enabled=body.enabled,
        )
    except ValueError as exc:
        raise value_error_to_http(exc) from exc
    ctx.audit.log(
        actor=actor.id,
        action="add_mcp_server",
        target=f"mcp:{row['id']}",
        detail={"url": row["url"], "transport": "http", "enabled": bool(row["enabled"])},
    )
    return mcp_store.to_api(row) | reload_fields(ctx.reload_runtime("新增 MCP server"))


@router.patch("/api/mcp/servers/{server_id}")
def patch_mcp_server(
    server_id: str,
    body: McpPatchBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> dict[str, Any]:
    try:
        row = mcp_store.update(
            ctx.conn,
            server_id,
            display_name=body.display_name,
            url=body.url,
            headers=body.headers,
            enabled=body.enabled,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail=f"MCP server {server_id!r} 不存在。") from None
    except ValueError as exc:
        raise value_error_to_http(exc) from exc
    ctx.audit.log(
        actor=actor.id,
        action="update_mcp_server",
        target=f"mcp:{server_id}",
        detail={"url": row["url"], "enabled": bool(row["enabled"])},
    )
    return mcp_store.to_api(row) | reload_fields(ctx.reload_runtime("修改 MCP server"))


@router.delete("/api/mcp/servers/{server_id}", status_code=204, response_model=None)
def delete_mcp_server(
    server_id: str,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> Response:
    try:
        mcp_store.delete(ctx.conn, server_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"MCP server {server_id!r} 不存在。") from None
    ctx.audit.log(actor=actor.id, action="remove_mcp_server", target=f"mcp:{server_id}", detail={})
    outcome = ctx.reload_runtime("删除 MCP server")
    if not outcome.reloaded:
        # 204 带不了正文，而「删了但没重载」必须说出口 —— 降成 200 才装得下这句话。
        return JSONResponse(
            status_code=200,
            content={
                "deleted": True,
                "reloaded": False,
                "reload_error": outcome.error,
                "detail": f"已删除，但运行期未重载：{outcome.error}",
            },
        )
    return Response(status_code=204)


@router.post(
    "/api/mcp/servers/{server_id}/test",
    response_model=McpTestResultView,
    response_model_exclude_unset=True,
)
def test_mcp_server(
    server_id: str,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> dict[str, Any]:
    """真连一次列工具（不落库、不改配置）。失败即结果，返回 200 而非 500。"""
    row = mcp_store.get(ctx.conn, server_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"MCP server {server_id!r} 不存在。")
    from rolecard_agent.core.tools.mcp import _fetch_one, _run_async

    cfg = mcp_store.row_to_cfg(row)
    result: dict[str, Any] = {"id": server_id, "ok": False, "tool_count": 0, "tools": []}
    try:
        tools = _run_async(_fetch_one(cfg))
        result["ok"] = True
        result["tool_count"] = len(tools)
        result["tools"] = [t.name for t in tools][:50]
    except Exception as exc:  # noqa: BLE001 - 连通性失败本身就是检测结果
        result["error"] = f"{type(exc).__name__}: {exc}"[:200]
    ctx.audit.log(
        actor=actor.id,
        action="test_mcp_server",
        target=f"mcp:{server_id}",
        detail={"ok": result["ok"], "tool_count": result["tool_count"]},
    )
    return result


__all__ = ["router"]


@router.get(
    "/api/channels",
    response_model=ChannelsView,
    response_model_exclude_unset=True,
)
def list_channels(ctx: AppContext = Depends(get_context)) -> dict[str, Any]:
    """外部聊天渠道的**运行状态**（工具页「渠道」区块的状态灯与禁用原因）。

    状态判定住在 `QQChannelSource.status()`（与 start 的三道闸同序），本端点只做
    转接 —— 宿主没注册该任务（未来有第二个渠道宿主）时如实返回空清单，不猜。
    """
    channel = ctx.runtime.background_task("qq-channel")
    status = channel.status() if channel is not None and hasattr(channel, "status") else None
    return {
        "channels": (
            [
                {
                    "id": "qq",
                    "label": "QQ（官方机器人）",
                    **status,
                }
            ]
            if status is not None
            else []
        )
    }
