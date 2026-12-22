"""上行同步的端点（M7 第一批：角色卡 / 会话 / 记忆 / 主动消息）。

两侧共用这一对路由，因为"对面"其实跑的是同一份代码：

  * `GET  /api/sync/inventory` —— **对面**答的那一份清单：这个身份在这里有哪些条目，
    每条只给身份 + 内容指纹 + 一句预览（**不给载荷**：清单是给比对用的，不是数据出口）。
  * `POST /api/sync/plan` —— **本机**发起：带着对面的地址与凭据来，本机收集自己那份、
    拉对面的清单、比出一个计划（多少独有 / 多少相同 / 哪几条冲突）。这一步**一个字都不写**。
  * `POST /api/sync/apply` —— 人看完计划并裁决过冲突之后，本机把选中的载荷推给
    `POST /api/sync/import`（对面写入）。
  * `POST /api/sync/export` —— **批量载荷出口**（下行那一半的燃料）：对面从清单里挑好的
    idents，这里交出完整载荷。全仓第一扇批量数据出口，三道闩见函数 docstring。
  * `POST /api/sync/pull` —— 下行：把对面那份里本机没有的并回本机；写入走的还是
    `apply_import` 那段代码。没有"整份替换"档（它清的是本机）。
  * `POST /api/sync/reconcile` —— 登录对账：推+拉各一遍，自动策略只走无歧义的那半
    （`features.sync.auto_moves`），歧义的留在返回值里让人去向导里挑。**必须幂等**。

## 三条安全口径

1. **凭据只在请求里过一手**：它存在浏览器那一侧的 `dataSource`，本机后端不留副本；
   不进审计、不进日志、不进异常文本（与 api_key 同一条纪律）。审计只记结构：几类、几条、
   什么模式。
2. **写侧永远以"这次请求解析出来的人"为归属**：对面那台收到 import 时，写进去的行盖的是
   **它自己认出的那个身份**的章，不是载荷里带来的 `user_id`。所以 B 的凭据推不动 A 的数据，
   载荷里塞 `user_id` 也没用。
3. **对面的地址要过校验**（`validate_base_url`：只认 http/https，拒 `file://` 这类）。
   这与探测端点同一条 SSRF 口径 —— 差别只在于这里连凭据一起发出去了，所以那句提示里
   写清了"发给谁由你决定"。
4. **目的地址要过出口策略**（`_guard_target` → `access.outbound_target_allowed`，`R102-58`）：
   这几条端点属**使用者档**（它是"搬自己的数据"这个日常动作），于是从前任意公网地址都收 ——
   多凭据部署里，持使用者凭据者可把该身份的记忆与会话全量推到自己控制的服务器。
   `AUTH_MODE` 开启后收窄为"回环目标或 operator 允许清单（`SYNC_ALLOWED_HOSTS`）"；
   off 档（单机单人）逐字不变。判据收在三个出站执行器的入口，只此一处。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import httpx  # 只用它的异常类型；请求一律走 base/outbound
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from rolecard_agent.api import access
from rolecard_agent.api.auth import ROLE_USER, Actor, basic_header
from rolecard_agent.api.deps import AppContext, get_actor, get_context
from rolecard_agent.base import outbound
from rolecard_agent.contracts.response_models import SyncInventoryView
from rolecard_agent.core.model_settings import validate_base_url
from rolecard_agent.features import sync as sync_lib
from rolecard_agent.features import sync_service

router = APIRouter()

#: 一次比对最多看多少条。超了就是"这份数据大到不该走这条路"，大声拒绝比静默截断好。
MAX_ITEMS = 5000

#: 整份替换的删前备份，每张表各留几份（与 retention 的 `_trim_backups` 同一套哲学，
#: 但落在 `sync/` 子目录 —— 那边只 glob 顶层，互不清对方的账）。
_SYNC_BACKUP_KEEP = 5


def _local_kwargs(ctx: AppContext) -> dict[str, Any]:
    """sync 端点共用的**本机侧实参**（2026-10-24 冗余清单：同一组 user_id/graph/settings
    在本文件原样抄了 9 处）。第一参 `conn` 仍是各调用自己给 —— 它是位置参数且各调用同源
    （`ctx.conn`），收进来反而让 `collect(ctx.conn, **…)` 变成 `collect(**…)` 两套读法。"""
    return {
        "user_id": ctx.current_user(),
        "graph": ctx.app_state["graph"],
        "settings": ctx.settings,
    }


def _replayed(ctx: AppContext, request_id: str) -> dict[str, Any] | None:
    """同一个身份带同一个 `request_id` 重放 → 首次那次的响应原样奉还（不再写第二遍）。

    空 `request_id` 恒回 None：不带幂等键的调用方行为逐字不变。
    """
    return sync_service.replay_result(ctx.conn, user_id=ctx.current_user(), request_id=request_id)


def _remember(ctx: AppContext, request_id: str, result: dict[str, Any]) -> None:
    """记下这次成功的响应，供同 id 重放原样取回（空 id 不记）。"""
    sync_service.remember_result(
        ctx.conn, user_id=ctx.current_user(), request_id=request_id, result=result
    )


def _guard_target(request: Request, ctx: AppContext, base_url: str) -> str:
    """解析并校验目标地址，再过**出站策略**（`R102-58`）。返回归一化后的 base。

    两件事分工写清：地址合不合法归 `validate_base_url`（scheme / 空值），"**谁有资格敲它**"
    归 `access.outbound_target_allowed`。三处出站执行器（`_remote_inventory` /
    `_fetch_remote_payloads` / `_push`）都在入口调它 —— 判据只此一处，而这个文件里所有
    发往对岸的请求都只能从这三个函数走。
    """
    try:
        base = validate_base_url(base_url)
    except Exception as exc:  # noqa: BLE001 - ModelSettingsError 的文案已经能直接给人看
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not base:
        raise HTTPException(status_code=400, detail="要填对面那台程序的地址。")
    actor: Actor | None = getattr(request.state, "actor", None)
    settings = ctx.settings
    allowed = access.outbound_target_allowed(
        base,
        # 来源与分族由认证中间件挂上（`api/main.py`）：XFF 只在那层按可信代理解析。
        ip=str(getattr(request.state, "origin", "") or ""),
        authenticated=actor is not None and not actor.is_anonymous,
        enforce=(settings.auth_mode or "off").strip().lower() != "off",
        role=actor.role if actor is not None else ROLE_USER,
        roles_in_effect=bool(getattr(request.state, "roles_in_effect", False)),
        allowlist=settings.sync_allowed_hosts,
    )
    if not allowed:
        raise HTTPException(
            status_code=403,
            detail=(
                f"这一档不许把数据推到 {base} —— 它不在允许清单里。"
                "让操作员在「设置 → 运行环境」把目的主机加进 SYNC_ALLOWED_HOSTS，"
                "或用操作员凭据 / 本机来源发起（见架构总览 §6）。"
            ),
        )
    return base


@router.get(
    "/api/sync/inventory",
    response_model=SyncInventoryView,
    response_model_exclude_unset=True,
)
def get_inventory(ctx: AppContext = Depends(get_context)) -> dict[str, object]:
    """这个身份在本机上有哪些可同步条目（身份 + 指纹 + 预览，不含载荷）。"""
    items, skipped = sync_lib.collect(ctx.conn, **_local_kwargs(ctx))
    if len(items) > MAX_ITEMS:
        raise HTTPException(status_code=409, detail=f"条目过多（{len(items)}），这一版不做分批比对")
    return {
        "items": [item.brief() for item in items],
        "skipped": skipped,
        "kinds": list(sync_lib.SYNC_KINDS),
    }


class TargetBody(BaseModel):
    """打到哪台、用哪个身份打。`secret` 只在本次请求内存活，绝不回显。"""

    base_url: str = Field(min_length=4)
    user: str = Field(min_length=1)
    secret: str = Field(default="")


def _remote_inventory(
    target: TargetBody, *, request: Request, ctx: AppContext
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    base = _guard_target(request, ctx, target.base_url)
    try:
        res = outbound.get(
            f"{base}/api/sync/inventory",
            headers={"Authorization": basic_header(target.user, target.secret)},
            timeout=20.0,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"连不上 {base}（地址不通，或它没开跨域/同步端点）：{exc}",
        ) from exc
    if res.status_code in (401, 403):
        raise HTTPException(status_code=401, detail="对面拒了这组凭据（账号或密码不对）。")
    if res.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail=f"对面回 HTTP {res.status_code}，不像一个 rolecard 服务。",
        )
    try:
        body: dict[str, Any] = res.json()
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="对面的回答不是 JSON。") from exc
    rows = body.get("items")
    if not isinstance(rows, list):
        raise HTTPException(status_code=502, detail="对面没给出可同步的清单。")
    skipped = body.get("skipped")
    return rows, [s for s in skipped if isinstance(s, dict)] if isinstance(skipped, list) else []


@router.post("/api/sync/plan")
def post_plan(
    target: TargetBody,
    request: Request,
    ctx: AppContext = Depends(get_context),
) -> dict[str, object]:
    """比出计划，**不写任何东西**。界面上"下一步：看差异"就是这一发。"""
    mine, skipped = sync_lib.collect(ctx.conn, **_local_kwargs(ctx))
    theirs, _their_skipped = _remote_inventory(target, request=request, ctx=ctx)
    result = sync_lib.plan(mine, theirs, skipped=skipped)
    return {
        "counts": result.counts(),
        "by_kind": result.by_kind(),
        "remote_counts": result.remote_counts,
        "skipped": result.skipped,
        "conflicts": [
            {
                "kind": c.kind,
                "ident": c.ident,
                "mine": {"at": c.mine.at, "preview": c.mine.preview, "payload": c.mine.payload},
                "theirs": {"at": c.theirs.get("at", ""), "preview": c.theirs.get("preview", "")},
            }
            for c in result.conflicts
        ],
        # 只给身份，不给载荷：这一屏要列"会过去什么"，而载荷由 apply 那一步现收。
        "only_local": [item.brief() for item in result.only_local],
    }


class ImportBody(BaseModel):
    """对面写入的载荷。`items` 由发起方按用户的选择挑好，这里不再判冲突。

    `clear_kinds` 只服务"整份替换"那一档，且必须同时带 `confirm_replace=true`：
    删的是**这台机器上这个身份**的该类条目，删错了没有回头路，所以宁可让协议
    多一个显式的键，也不要"看起来只是个普通参数"。

    `request_id`（可选，2026-12-22 报告 P0-3）：调用方生成一个 id，同一个 id 重放时
    直接返回首次那次的响应、不再写第二遍。上限比发起端点宽 16 个字符 —— `_push` 转发
    过来的派生 id 带着 `:apply` / `:reconcile-push` 后缀。
    """

    items: list[dict[str, Any]] = Field(default_factory=list)
    clear_kinds: list[str] = Field(default_factory=list)
    confirm_replace: bool = False
    request_id: str = Field(default="", max_length=sync_service.REQUEST_ID_MAX + 16)


@router.post("/api/sync/import")
def post_import(
    body: ImportBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> dict[str, object]:
    """对面写入：把推过来的条目落到**这台机器上这个身份**名下。

    入域校验在**任何清空/写入之前**（`R102-48`）：从前未知 kind 会在 apply_import 的
    排序里炸成 ValueError → 500，而 `_clear_for_replace` 的清空已经落盘 —— 两机版本
    偏差多出一个第五类就是"清了不导"。协议枚举只有 `sync_lib.SYNC_KINDS` 一份。

    幂等（2026-12-22 报告 P0-3）：带 `request_id` 时先查这张表 —— 同一个 id 重放直接回
    首次的响应，清空/写入/审计一概不再做第二遍。只有成功的响应（含 partial）才被记下。
    """
    cached = _replayed(ctx, body.request_id)
    if cached is not None:
        return cached
    unknown_clear = sorted(set(body.clear_kinds) - set(sync_lib.SYNC_KINDS))
    unknown_item_kinds = sorted(
        {str(item.get("kind") or "") for item in body.items} - set(sync_lib.SYNC_KINDS)
    )
    if unknown_clear or unknown_item_kinds:
        raise HTTPException(
            status_code=400,
            detail=(
                "载荷里有协议之外的 kind，什么都没动："
                f"clear_kinds 多出 [{', '.join(unknown_clear) or '无'}]，"
                f"items 多出 [{', '.join(unknown_item_kinds) or '无'}]"
                f"（允许：{', '.join(sync_lib.SYNC_KINDS)}）。"
                "两台机器的版本可能不一致 —— 先把两边都升到同一版再同步。"
            ),
        )
    if body.clear_kinds:
        if not body.confirm_replace:
            raise HTTPException(
                status_code=400, detail="整份替换要显式确认（confirm_replace）才允许清空。"
            )
        if not body.items:
            # 空载荷 + 清空指令 = "清了不导"（2026-10-04 审查快照的数据丢失条目）：
            # 发起方该类为空时选 replace，会把这台机器清成空、却什么都不进来 —— 而且从前
            # 连备份都没有。宁可让用户显式重试，也不接这种一眼就是事故形状的请求。
            raise HTTPException(
                status_code=400,
                detail=(
                    "载荷里一条数据都没有，却要求整份替换清空 —— 这一趟会把本机选中的类"
                    "清成空、什么都不导入（清了不导）。请先确认发起方真的有要推的条目；"
                    "若确实想清空这一类，请在本机逐条删除。"
                ),
            )
    # 备份 → 清 thread → 清行类 → 导入 → 收口：整条链的事务边界在 service 里，
    # 这里只做协议校验与"异常 → 状态码"的翻译。
    try:
        outcome = sync_service.run_import(
            ctx.conn,
            **_local_kwargs(ctx),
            items=body.items,
            clear_kinds=body.clear_kinds,
        )
    except sync_service.ReplaceAborted as exc:
        # replace 档导入有失败 = "清了部分不导"，事务里的那半已整批回滚。两种收不回来的格子
        # 必须如实点名，不能说满（2026-12-21，`docs/架构优化评审报告.md` P0-1）：
        #   * card 的写入器自提交，回滚收不回它；
        #   * 会话的级联删在图侧、自带提交，回滚也收不回它 —— 能做的是把删前备份写回去，
        #     写回去了几条、备份在哪个目录，一并说出去。
        parts = []
        if exc.cleared_rows:
            parts.append(f"本机清掉的 {exc.cleared_rows} 行已随回滚还原")
        if exc.cleared_threads:
            if exc.restored_threads:
                parts.append(
                    f"已删会话 {exc.cleared_threads} 条，其中 {exc.restored_threads} 条已从删前备份"
                    "写回（消息历史随备份留在磁盘上，可在界面上按会话重新导入）"
                )
            else:
                parts.append(
                    f"已删会话 {exc.cleared_threads} 条、备份里没能写回"
                    "（消息历史随备份留在磁盘上，可在界面上按会话重新导入）"
                )
        if exc.backup_paths:
            parts.append(f"删前备份在 {exc.backup_paths[0]}（同目录下这一趟的其余备份）")
        if exc.card_partial:
            parts.append("card 类写入自提交、无法随回滚还原")
        raise HTTPException(
            status_code=400,
            detail=(
                f"整份替换的导入有 {exc.failed} 条失败，导入的条目已全部撤销"
                f"（{'；'.join(parts) or '本机没有可还原的行'}）。第一条错误：{exc.first_error}"
            ),
        ) from exc
    # 审计只记结构：几类各写了多少、清了多少、删前备份了几行。
    # **绝不记载荷**（那里面是对话原文与记忆）。
    ctx.audit.log(
        actor=actor.id,
        action="sync_import",
        target="cloud-import",
        detail={
            "written": outcome.written,
            "skipped": outcome.skipped,
            "cleared": outcome.cleared,
            "backed_up": outcome.backed_up,
            "errors": len(outcome.errors),
        },
    )
    result: dict[str, Any] = {
        **outcome.as_dict(),
        "cleared": outcome.cleared,
        # 2026-12-22（报告 P0-3）：有条目没写进去时，状态码仍是 200（那是 per-item 语义：
        # 写进去的留下、失败的记进 errors），但调用方不该只能靠 errors 的条数去猜。
        # 选顶层旗标而不是 207：前端 `toLocal` 把非 2xx 一律抛异常，换状态码要连带改
        # 前端那条错误路径；而"部分成"不是失败，不该被画成失败。
        "partial": bool(outcome.errors),
    }
    _remember(ctx, body.request_id, result)
    return result


MODES = ("merge", "append", "replace")


class ApplyBody(TargetBody):
    """发起方的"开始上行"。

    * `kinds` = 界面上勾了的同步项；**没勾的类一律不动对面**（用户 09-27：
      「可勾选同步项，不勾选的就用云端」）。
    * `mode`：`merge`（默认，逐条合并）/ `append`（只追加）/ `replace`（整份替换，
      会先清对面这一身份名下被选中的那几类）。
    * `resolutions`：冲突的裁决，键是 `kind:ident`，值 `mine` / `theirs` / `both`。
      **没给裁决的冲突默认按对面的**（`theirs`）—— 上行是"把本机这份推过去"，
      但没被明确挑过的东西不该顺手覆盖别人已经写好的。
    * `request_id`（可选）：同 `ImportBody` —— 同 id 重放返回首次结果，不重推第二遍；
      派生的 `:apply` 还会转给对面的 import，超时后同 id 重试不会把对面写两遍。
    """

    kinds: list[str] = Field(default_factory=list)
    mode: str = "merge"
    resolutions: dict[str, str] = Field(default_factory=dict)
    request_id: str = Field(default="", max_length=sync_service.REQUEST_ID_MAX)


def _push(
    ctx: AppContext,
    *,
    request: Request,
    base: str,
    user: str,
    secret: str,
    items: list[dict[str, Any]],
    clear_kinds: list[str] | None = None,
    request_id: str = "",
) -> dict[str, Any]:
    """把选好的载荷推给**对面**的 import 端点。凭据只在这次请求里活着。

    `request_id` 是派生给对面的幂等键（空 = 不带）：同一次发起重试时对面直接回首次结果。
    """
    if not items and not clear_kinds:
        return {"written": {}, "skipped": {}, "errors": []}
    if not items and clear_kinds:
        # 发起侧的同一道闸（2026-10-04 审查快照的数据丢失条目）：replace 档 `_select` 会
        # 无条件返回 clear，本机该类为空时就成了"清对面、不推任何东西"。在离用户最近
        # 的这一端拒绝，比让对面的 400 兜底多一句人话。
        raise HTTPException(
            status_code=400,
            detail=(
                "本机选中的条目为空、却带着整份替换的清空指令 —— 这会把对面清成空、"
                "什么都不推（清了不导）。请确认本机这一类真的有数据，或改用逐条删除。"
            ),
        )
    base = _guard_target(request, ctx, base)
    payload: dict[str, Any] = {
        "items": items,
        "clear_kinds": clear_kinds or [],
        "confirm_replace": bool(clear_kinds),
    }
    if request_id:
        payload["request_id"] = request_id
    try:
        res = outbound.post(
            f"{base}/api/sync/import",
            json=payload,
            headers={"Authorization": basic_header(user, secret)},
            timeout=120.0,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502, detail=f"写到 {base} 时断了（对面可能重启了）：{exc}"
        ) from exc
    if res.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail=f"对面拒绝写入（HTTP {res.status_code}）：{res.text[:180]}",
        )
    out: dict[str, Any] = res.json()
    return out


def _fetch_remote_payloads(
    target: TargetBody, wanted: list[tuple[str, str]], *, request: Request, ctx: AppContext
) -> list[dict[str, Any]]:
    """从对面取选中条目的**完整载荷**（下行那一半的燃料）。

    这是对面那台的批量数据出口 —— `inventory` 刻意不给载荷就是为了不开这扇门，
    所以这里带三道闩：只答"调用者自己名下的"（collect 本来就按身份过滤）、
    一次最多 `MAX_EXPORT_ITEMS` 条、每一次都进对面那台的审计（只记结构与条数）。
    """
    if not wanted:
        return []
    base = _guard_target(request, ctx, target.base_url)
    try:
        res = outbound.post(
            f"{base}/api/sync/export",
            json={"idents": [{"kind": k, "ident": i} for k, i in wanted]},
            headers={"Authorization": basic_header(target.user, target.secret)},
            timeout=120.0,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"从 {base} 取数据时断了：{exc}") from exc
    if res.status_code in (401, 403):
        raise HTTPException(status_code=401, detail="对面拒了这组凭据（账号或密码不对）。")
    if res.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"对面不肯交出数据（HTTP {res.status_code}）。")
    body: dict[str, Any] = res.json()
    rows = body.get("items")
    if not isinstance(rows, list):
        raise HTTPException(status_code=502, detail="对面的回答里没有数据。")
    return rows


def _select(
    result: sync_lib.SyncPlan,
    mine: list[sync_lib.SyncItem],
    *,
    kinds: list[str],
    mode: str,
    resolutions: dict[str, str],
) -> tuple[list[sync_lib.SyncItem], list[str]]:
    """按勾选与裁决挑出要推的条目；返回 (条目, 要清空哪几类)。"""
    if mode == "replace":
        return [item for item in mine if item.kind in kinds], list(kinds)
    selected = [item for item in result.only_local if item.kind in kinds]
    for conflict in result.conflicts:
        if conflict.kind not in kinds:
            continue
        choice = resolutions.get(f"{conflict.kind}:{conflict.ident}", "theirs")
        if choice == "mine":
            selected.append(conflict.mine)
        elif choice == "both":
            # 「两份都留」只有记忆讲得通：卡与会话的身份就是那个 id，留两份 = 覆盖。
            # 所以这里给载荷盖一个 `keep_both` 的章，对面看到它就换新 uid 插一条，
            # 而不是沿用那个已经撞上别人的 uid（那等于把"都留"实现成"按本机的来"）。
            if conflict.kind != sync_lib.KIND_MEMORY:
                continue
            selected.append(
                replace(
                    conflict.mine,
                    payload={**conflict.mine.payload, "keep_both": True},
                )
            )
    return selected, []


@router.post("/api/sync/apply")
def post_apply(
    body: ApplyBody,
    request: Request,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> dict[str, object]:
    """本机挑好要推的东西，交给对面的导入端点写。凭据只在本次请求里活着。

    带 `request_id` 时同 id 重放直接回首次的响应（不再收集、比对、推送第二遍）；
    推给对面时用派生的 `<request_id>:apply`，超时后同 id 重试对面也不会写两遍。
    """
    cached = _replayed(ctx, body.request_id)
    if cached is not None:
        return cached
    kinds = [k for k in (body.kinds or list(sync_lib.SYNC_KINDS)) if k in sync_lib.SYNC_KINDS]
    mode = body.mode if body.mode in MODES else "merge"
    mine, skipped = sync_lib.collect(ctx.conn, **_local_kwargs(ctx))
    theirs, _ = _remote_inventory(body, request=request, ctx=ctx)
    result = sync_lib.plan(mine, theirs, skipped=skipped)
    selected, clear = _select(result, mine, kinds=kinds, mode=mode, resolutions=body.resolutions)
    items = [{"kind": item.kind, "ident": item.ident, "payload": item.payload} for item in selected]
    base = _guard_target(request, ctx, body.base_url)
    written: dict[str, Any] = _push(
        ctx,
        request=request,
        base=base,
        user=body.user,
        secret=body.secret,
        items=items,
        clear_kinds=clear,
        request_id=f"{body.request_id}:apply" if body.request_id else "",
    )
    remote_errors = written.get("errors")
    error_count = len(remote_errors) if isinstance(remote_errors, list) else 0
    # 审计只记**结构**：几类各推了多少、什么模式。对话原文与记忆文本一条都不落。
    ctx.audit.log(
        actor=actor.id,
        action="sync_apply",
        target=f"{base} · {body.user}",
        detail={
            "mode": mode,
            "kinds": kinds,
            "sent": len(items),
            "written": written.get("written"),
            "errors": error_count,
        },
    )
    response: dict[str, Any] = {
        "sent": len(items),
        "mode": mode,
        "kinds": kinds,
        "remote": written,
        "conflicts_left": len(result.conflicts),
        # 2026-12-22（报告 P0-3）：对面有条目没收下时给一个顶层旗标，别让调用方只靠
        # `remote.errors` 的条数去猜。对面那台若还停在旧版（响应里没有这个键），这里
        # 按 errors 自己算一遍 —— 两个信号说的是同一件事，取并集。
        "partial": bool(written.get("partial")) or error_count > 0,
    }
    _remember(ctx, body.request_id, response)
    return response


#: 一次导出最多交出多少条。这扇门对面只该在自己登录后为自己开：
#: 超了就是"这份数据大到不该一口气回家"，大声拒绝比静默截断好。
MAX_EXPORT_ITEMS = 1000


class ExportBody(BaseModel):
    """对面（或本机自己）来取载荷。`idents` 是它从清单里挑好的那几张。"""

    idents: list[dict[str, str]] = Field(default_factory=list)


@router.post("/api/sync/export")
def post_export(
    body: ExportBody,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> dict[str, object]:
    """交出选中条目的**完整载荷** —— 下行那一半的燃料。

    这是全仓第一扇批量数据出口（`inventory` 刻意只给指纹不给载荷，就是为了不开这扇门）。
    三道闩：只答**调用者自己名下的**（collect 按身份过滤，别人的 id 在这里就是查无此条）、
    一次最多 `MAX_EXPORT_ITEMS` 条、每一次都进审计（只记结构与条数，**载荷一个字不落**）。
    """
    mine, _skipped = sync_lib.collect(ctx.conn, **_local_kwargs(ctx))
    if len(body.idents) > MAX_EXPORT_ITEMS:
        raise HTTPException(
            status_code=409,
            detail=f"一次最多取 {MAX_EXPORT_ITEMS} 条（要了 {len(body.idents)}），分几批来。",
        )
    wanted = {(str(r.get("kind")), str(r.get("ident"))) for r in body.idents}
    by_key = {(item.kind, item.ident): item for item in mine}
    out = [
        {"kind": item.kind, "ident": item.ident, "payload": item.payload}
        for key, item in by_key.items()
        if key in wanted
    ]
    # 审计只记结构：谁、取了几类各几条。载荷里是对话原文与记忆，一个字都不落。
    by_kind: dict[str, int] = {}
    for row in out:
        by_kind[str(row["kind"])] = by_kind.get(str(row["kind"]), 0) + 1
    ctx.audit.log(
        actor=actor.id,
        action="sync_export",
        target="cloud-export",
        detail={"kinds": by_kind, "asked": len(wanted), "absent": len(wanted) - len(out)},
    )
    return {"items": out, "absent": len(wanted) - len(out)}


class PullBody(TargetBody):
    """下行：把**对面那份**里本机没有的并回来。

    三条与上行不对称的地方，都是方向本身决定的：
    * **没有"整份替换"这一档** —— 上行的 replace 清的是对面（你刚登录的那份），
      下行的 replace 清的是**本机**：她这几年的记忆所在。要清本机，走界面上的删除，
      一步一确认；同步器不背这个锅。
    * **没裁决的冲突默认"不拉"** —— 默认保护接收侧（这里是本机）。
      上行默认按对面的、下行默认留本机的，同一原则方向反着来。
    * 拉回来的东西走的是**同一段写入代码**（`apply_import`）：归属盖本机解析出的章，
      撞别人的 uid 照样什么都不写 —— 下行不因为方向反了就多一条特权。
    * `request_id`（可选）：同 `ApplyBody` —— 同 id 重放返回首次结果，不再拉取、写入第二遍。
    """

    kinds: list[str] = Field(default_factory=list)
    mode: str = "merge"
    resolutions: dict[str, str] = Field(default_factory=dict)
    request_id: str = Field(default="", max_length=sync_service.REQUEST_ID_MAX)


@router.post("/api/sync/pull")
def post_pull(
    body: PullBody,
    request: Request,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> dict[str, object]:
    """把对面那份里本机没有的并回**本机**。写入走的还是 `apply_import` 那段代码。

    带 `request_id` 时同 id 重放直接回首次的响应（不再取载荷、不再写第二遍）。
    """
    cached = _replayed(ctx, body.request_id)
    if cached is not None:
        return cached
    if body.mode == "replace":
        raise HTTPException(
            status_code=400,
            detail="下行的「整份替换」这一档没有：它清的是本机这份。要清本机走界面上的删除。",
        )
    kinds = [k for k in (body.kinds or list(sync_lib.SYNC_KINDS)) if k in sync_lib.SYNC_KINDS]
    mine, skipped = sync_lib.collect(ctx.conn, **_local_kwargs(ctx))
    theirs, _ = _remote_inventory(body, request=request, ctx=ctx)
    result = sync_lib.plan(mine, theirs, skipped=skipped)
    wanted: list[tuple[str, str]] = [
        (str(row.get("kind")), str(row.get("ident")))
        for row in result.only_remote
        if str(row.get("kind")) in kinds
    ]
    both: set[str] = set()
    for conflict in result.conflicts:
        if conflict.kind not in kinds:
            continue
        choice = body.resolutions.get(f"{conflict.kind}:{conflict.ident}")
        if choice == "theirs":
            wanted.append((conflict.kind, conflict.ident))
        elif choice == "both" and conflict.kind == sync_lib.KIND_MEMORY:
            wanted.append((conflict.kind, conflict.ident))
            both.add(conflict.ident)
    rows = _fetch_remote_payloads(body, wanted, request=request, ctx=ctx)
    for row in rows:
        # 「两份都留」必须**带着章**走完最后一程：export 交出来的是对面那份的原样载荷，
        # 不盖 `keep_both` 的话，apply_import 会沿用同一个 uid 去 UPDATE —— 下行的
        # "都留"就悄悄变成了"按对面的来"（正是单测当场抓出来的那一笔）。
        if str(row.get("ident")) in both:
            row["payload"] = {**(row.get("payload") or {}), "keep_both": True}
    applied = sync_lib.apply_import(
        ctx.conn,
        **_local_kwargs(ctx),
        items=rows,
    )
    ctx.audit.log(
        actor=actor.id,
        action="sync_pull",
        target=f"{body.base_url} · {body.user}",
        detail={
            "kinds": kinds,
            "pulled": len(rows),
            "written": applied["written"],
            "errors": len(applied["errors"]),
        },
    )
    response: dict[str, Any] = {
        "pulled": len(rows),
        "local": applied,
        "conflicts_left": len(result.conflicts),
        # 2026-12-22（报告 P0-3）：同 `post_apply` —— 有条目没写进去时给顶层旗标。
        "partial": bool(applied.get("errors")),
    }
    _remember(ctx, body.request_id, response)
    return response


class ReconcileBody(TargetBody):
    """登录对账：**一次把两边的方向都走完**，用自动策略，人只在最后看一句读数。

    自动策略只走无歧义的那半（`features.sync.auto_moves`）：本机独有的推上去、对面独有的并回来、
    卡按新者胜；**记忆与会话的冲突原地不动**（"两份都留"不幂等，会每登录一次长出两条），
    留在返回值里让人去向导里挑 —— 冲突本该是可数的少数。
    推完再重新比对一次才拉：推上去的东西下一轮就是"两边相同"，不会自己跟自己打架。
    """

    kinds: list[str] = Field(default_factory=list)
    request_id: str = Field(default="", max_length=sync_service.REQUEST_ID_MAX)


@router.post("/api/sync/reconcile")
def post_reconcile(
    body: ReconcileBody,
    request: Request,
    ctx: AppContext = Depends(get_context),
    actor: Actor = Depends(get_actor),
) -> dict[str, object]:
    """登录时那一次自动对账。幂等是它的命：跑两遍，第二遍必须什么都没动。

    带 `request_id` 时同 id 重放直接回首次的响应；推给对面的那一段带派生的
    `<request_id>:reconcile-push`，超时后重试对面也不会写两遍。
    """
    cached = _replayed(ctx, body.request_id)
    if cached is not None:
        return cached
    kinds = [k for k in (body.kinds or list(sync_lib.SYNC_KINDS)) if k in sync_lib.SYNC_KINDS]

    def _plan() -> sync_lib.SyncPlan:
        mine, skipped = sync_lib.collect(ctx.conn, **_local_kwargs(ctx))
        theirs, _ = _remote_inventory(body, request=request, ctx=ctx)
        return sync_lib.plan(mine, theirs, skipped=skipped)

    base = _guard_target(request, ctx, body.base_url)
    first = _plan()
    push, _pull, _ = sync_lib.auto_moves(first)
    push = [item for item in push if item.kind in kinds]
    remote_out = _push(
        ctx,
        request=request,
        base=base,
        user=body.user,
        secret=body.secret,
        items=[{"kind": i.kind, "ident": i.ident, "payload": i.payload} for i in push],
        request_id=f"{body.request_id}:reconcile-push" if body.request_id else "",
    )
    second = _plan()
    _push2, pull, human = sync_lib.auto_moves(second)
    pull = [(k, i) for k, i in pull if k in kinds]
    rows = _fetch_remote_payloads(body, pull, request=request, ctx=ctx)
    local_out = sync_lib.apply_import(
        ctx.conn,
        **_local_kwargs(ctx),
        items=rows,
    )
    ctx.audit.log(
        actor=actor.id,
        action="sync_reconcile",
        target=f"{base} · {body.user}",
        detail={
            "pushed": len(push),
            "pulled": len(rows),
            "left": len(human),
            "written": {"remote": remote_out.get("written"), "local": local_out["written"]},
        },
    )
    response: dict[str, Any] = {
        "pushed": len(push),
        "pulled": len(rows),
        "written": {"remote": remote_out.get("written"), "local": local_out["written"]},
        # 对账是**登录时自动跑**的那一次，没有人盯着向导的两段读数 —— 两边写失败了几条
        # 必须自己站出来（`R102-24`：那一版这一格整个缺席，于是"卡一条都没落"与
        # "今天没有卡要动"在返回值上一字不差）。
        "errors": {
            "remote": remote_out.get("errors") or [],
            "local": local_out["errors"],
        },
        # 2026-12-22（报告 P0-3）：与 apply / pull 同一个顶层旗标，三处口径一致。
        "partial": bool(remote_out.get("errors")) or bool(local_out["errors"]),
        "left_for_human": [
            {
                "kind": c.kind,
                "ident": c.ident,
                "mine": {"at": c.mine.at, "preview": c.mine.preview},
                "theirs": {"at": c.theirs.get("at", ""), "preview": c.theirs.get("preview", "")},
            }
            for c in human
        ],
    }
    _remember(ctx, body.request_id, response)
    return response
