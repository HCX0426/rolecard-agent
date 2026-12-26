"""运行环境页签：env 部署期配置的只读分组视图 + 可编辑子集的在线覆盖。

从 `settings.py` 按职责拆出的第三组。**掩码纪律住在这里**：密钥字段只回掩码，
绝不把明文送出进程（名单唯一出处是 `config.SECRET_FIELD_NAMES`，这里只是引用）。

不管：模型后端与服务引用（`settings_models.py` / `services.py`）、记忆与提示词。
聚合入口是 `settings.py`。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from rolecard_agent.api.auth import Actor
from rolecard_agent.api.deps import AppContext, get_actor, get_context, reload_fields
from rolecard_agent.api.errors import value_error_to_http
from rolecard_agent.base.observability import logline
from rolecard_agent.base.paths import user_data_root
from rolecard_agent.config import SECRET_FIELD_NAMES, Settings
from rolecard_agent.contracts.response_models import RuntimeSettingsView
from rolecard_agent.core import runtime_settings
from rolecard_agent.core.model_settings import declared_model_names
from rolecard_agent.core.retention import run_retention
from rolecard_agent.storage.db import RETENTION_BACKUP_DIRNAME

router = APIRouter()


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
    # 覆盖值已经落库（`save_overrides` 内部 commit）。后面这三件事都是**保存之后的副作用**，
    # 任何一件失败都不该被讲成「保存失败」：用户按失败回滚界面、库里却是新值，
    # 两处真相互相矛盾；而下一次保存还会撞在同一个原因上，页面看起来就锁死了。
    reload_outcome = ctx.reload_runtime("保存运行环境")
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
            try:
                channel.restart()
            except Exception as exc:  # noqa: BLE001 - 渠道重启失败 ≠ 配置没存上
                logline("warning", "channel_restart_failed", f"qq-channel 重启失败：{exc}")
    # 保留档位保存即清（与开机走同一个 `run_retention`，档位读的是 rebuild 刚换进槽位的
    # effective —— `ctx.settings` 读穿同一对象，这里不重新叠覆盖，免得第二份读取姿势）。
    # 每次保存都跑一遍是刻意的：三条判据 0 = 永不清，成本就是几条 DELETE 谓词；而"改了
    # 天数但什么都没发生"才是这条产品承诺最坏的形状。有清理量才落事件（同开机 R102-64）。
    try:
        pruned = run_retention(
            ctx.conn, ctx.settings, backup_dir=user_data_root() / RETENTION_BACKUP_DIRNAME
        )
    except Exception as exc:  # noqa: BLE001 - 清理是副作用，失败不该把保存判红
        # 清理失败要留痕：这条产品承诺（"超过多少天自动删"）静默失效比报错更难查。
        logline("warning", "runtime_retention_failed", f"保存触发清理失败：{exc}")
        pruned = {}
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
    ) | reload_fields(reload_outcome)
