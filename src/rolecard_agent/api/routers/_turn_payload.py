"""一轮用户消息的请求形状与构造（从 `sessions.py` 抽出，2026-12-27）。

为什么单独一个文件：`ChatMessage` 的校验器与 `user_message` 都是纯的 —— 一个把请求体
校验成"至少得有文字或图"，一个把两者拼成 `HumanMessage`。它们跑在**每一次发送**的入口上，
而 `tests/` 里从来没有直接调用过它们（`test_nodes.py` 里那条是复刻、不是调用），
所以"空消息 + 没图"与"纯图零字"这两条口径其实没被钉住。

不在本文件的东西：鉴权、会话查找、SSE 成帧 —— 那些留在路由里。
"""

from __future__ import annotations

from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field, model_validator

from rolecard_agent.config import Settings

# 单张图片原始上限的唯一出处是 `config.Settings.max_image_bytes`；base64 载荷按
# 3 字节 → 4 字符放大（15MB → 20MB，整除无余），Field 的静态边界在导入期定死 ——
# 运行时用 env 覆盖 max_image_bytes 不会改它（要动就得换模型形状，刻意省略）。
IMAGE_B64_LIMIT = int(Settings.model_fields["max_image_bytes"].default) * 4 // 3

#: "至少得有文字或图"这条判据的**唯一文案**。两个请求体（发送 / 编辑重生成）共用它：
#: 判据只要写两遍就会漂成两句话，而用户看到的是同一个动作被拒 —— 文案不同就成了
#: "同一个毛病两种说法"。所以判据本身也是一个函数，两边都调它，不各抄一份 if。
EMPTY_TURN_DETAIL = "message 为空且未附图片"


def has_text_or_image(text: str | None, image: str | None) -> bool:
    """一轮请求是否"至少得有一样"：纯文字 or 文字+图 or 纯图都算，两样都空才算无效。

    为什么要露成函数：调用它的模型类有两个字段名各不相同（发送用 `message`、编辑用
    `content`），而判据只关心"文字"和"图"两段值 —— 让模型校验器各自取字段、共用这一个判断。
    """
    return bool((text or "").strip() or (image or "").strip())


class ChatMessage(BaseModel):
    """One user turn. Length-capped so a pasted novel cannot become a checkpoint bomb."""

    thread_id: str
    message: str = Field(default="", max_length=8000)
    # 多模态传图（用户 2026-09-18）：data URL（data:image/...;base64, ...）。
    # None = 纯文本。原始上限与 OCR 同一档（config.max_image_bytes）：base64 放大 4/3
    # 见 `IMAGE_B64_LIMIT`；前端读文件前先行检查（同源现读 /api/health）。
    # 是否真正接受取决于**当前生效后端**是否支持视觉 —— 由模型能力决定，界面按探测禁用。
    image: str | None = Field(default=None, max_length=IMAGE_B64_LIMIT)

    @model_validator(mode="after")
    def _text_or_image(self) -> ChatMessage:
        """至少得有一样：纯文字 or 文字+图 or 纯图。空消息没有任何文本时必须有图，
        否则是无效轮次（防止"点发送无事发生"的静默失败）。

        **必须是 after 级模型校验器，不能是 `field_validator("message")`**：字段校验器按
        声明顺序跑，`message` 排在 `image` 前面，那时 `info.data` 里还没有 `image`
        （实测拿到的是空 dict）—— 于是"纯图零字"这条合法轮次会被当成空消息拒掉，
        用户只发一张图就是 422。改成 after 级才看得到两个字段都填好的模型。
        """
        if has_text_or_image(self.message, self.image):
            return self
        raise ValueError(EMPTY_TURN_DETAIL)


def user_message(text: str, image: str | None, *, created_at: str) -> HumanMessage:
    """构造用户消息：纯文本 or 文本 + 图片（多模态 content 块，langchain 会按模型能力解析）。

    langchain_ollama 把 `{"type": "image_url", "image_url": {"url": data_url}}` 转成
    Ollama 的 images 数组（源码 verified）；openai 兼容路径走标准 image_url。
    **现状**：两条路并存 ——
    ① 调用前拦截（P1-2，2026-09-20 落地）：这一轮要送出去的内容含图片、且"该行声明
    `supports_vision=false`"与"Ollama `/api/show` 实测 capabilities 不含 vision"**两条同时
    成立**时，`core/nodes._reject_unsupported_vision` 直接拒，不发那次调用；
    ② 反应式兜底仍然留着：云端行探不了视觉、探测问不到答案（老版本 Ollama / 超时）时
    一律放行，由供应商 400 再翻成同一句可读答复（`core/turn._VISION_MISMATCH_SIGNALS`）。
    前端仍只渲染「视觉」徽标、**发图按钮不 disabled** —— 拦与不拦的判定在后端，界面不
    复制一份（复制就是两处事实面）。

    `has_image` 标记不是给供应商看的，是给内核判"这一轮含图"用的（见
    `core/agent/message_shape.message_has_image`）。
    """
    if not image:
        return HumanMessage(content=text, additional_kwargs={"created_at": created_at})
    return HumanMessage(
        content=[
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": image}},
        ],
        additional_kwargs={"created_at": created_at, "has_image": True},
    )
