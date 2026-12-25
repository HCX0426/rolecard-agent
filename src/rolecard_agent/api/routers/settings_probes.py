"""问一次端点：拉模型目录、测连与能力探测，以及一次性的提示词改写。

从 `settings.py` 按职责拆出的第二组。共同点是**工具性调用**：不建会话、不入历史、
不落配置（探测结论由界面确认后另走 `settings_models` 的 capabilities 写回）。
`TargetBody` 的四种给法决定"这次问谁"，key 由服务端取，从不在网络上往返。

不管：模型行的增删改（`settings_models.py`）、env 只读视图（`settings_runtime.py`）。
聚合入口是 `settings.py`。

导出的两个 router 不是随便切的：`/api/prompt/enhance` 在原文件里排在**所有** settings
端点之后（它本就不是设置页的端点，只是同样"问一次模型"），注册顺序一变就改 `app.routes`
的次序，所以 `enhance_router` 与 `router` 分开，由聚合壳把 `enhance_router` 放在最后。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from rolecard_agent.api.auth import Actor
from rolecard_agent.api.deps import AppContext, get_actor, get_context
from rolecard_agent.base.text import text_of
from rolecard_agent.contracts.handwritten_models import (
    ModelCatalogView,
    ProbeOutcomeView,
)

router = APIRouter()

#: `/api/prompt/enhance` 单独一个 router：聚合时要它排在整个设置组之后（原文件里的位置）。
enhance_router = APIRouter()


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


# ---------------------------------------------------------------- 提示词增强


class PromptEnhanceBody(BaseModel):
    # 与 ChatMessage.message 同一个上限：增强提示同样会进模型调用与轨迹，不给上限
    # 就等于允许一次请求把超大文本塞进 checkpoint（审查报告 P2）。
    text: str = Field(min_length=1, max_length=8000)


@enhance_router.post("/api/prompt/enhance")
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
