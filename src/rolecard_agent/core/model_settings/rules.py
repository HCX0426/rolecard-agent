from __future__ import annotations

import re
from urllib.parse import urlparse

from rolecard_agent.config import (
    DEFAULT_LOCAL_BASE_URL,
    DEFAULT_MAGPIE_BASE_URL,
    DEFAULT_SILICONFLOW_BASE_URL,
    MAGPIE_APP_KEY,
)


class ModelSettingsError(Exception):
    """A settings write that would produce an unusable configuration. Message is user-safe."""


class ModelNotFound(ModelSettingsError):
    """按名字找不到这个模型配置（改 num_ctx / 采样 / 能力位 / 删除 都会撞上）。

    为什么挂在 `ModelSettingsError` 族下（2026-12-27，评审 BE-4）：它和"配置不合法"
    都是**用户可读**的写入失败，但状态码不同 —— 前者 404（找不到资源），后者 400
    （读方给的信息不合法）。挂在同一族里，`api/errors.py` 的 `_FAMILIES` 就能先声明
    404 那一格、再落到族的 400，路由侧不再手写 `except KeyError → 404`（从前 4 处各拼
    一遍 `f"模型 {name!r} 不存在。"`）。
    """


#: 上下文窗口（`num_ctx`，tokens）的下限。**两条写路径共用这一个数**：整表保存
#: （`save.py`）与逐项修改（`write.py` 的 `set_num_ctx`）。
#:
#: 为什么抽常量、却**不合并文案**：阈值是判据，文案是入口的话术，两者寿命不同 ——
#: 改阈值必须两处一起变（一处漏改 = 一个入口能存进去另一个入口存不进去的配置），
#: 而两条文案服务不同入口（整表保存要说是**哪个模型**的行错了，逐项修改的调用方
#: 已经知道是哪一个）。**这是真共享 + 假重复**，与"同一句话抄两遍"不是一回事：
#: 那个要删一份（如掩码 `mask_key`），这个要留两份、只共享那个数。
MIN_NUM_CTX = 512


#: 用户从文档里直接抄来的「完整接口地址」尾巴。base_url 只认到 `/v1` 那一层，带上这些尾巴
#: 会让客户端再拼一次路径（`…/v1/chat/completions/chat/completions`）。只认**精确后缀**：
#: 不做模糊匹配，免得把 `/v1/completions-v2` 这种合法自建端点也砍掉。
#:
#: 长后缀在前：`/messages/count_tokens` 必须先于 `/messages` 命中，否则会留下半截 `count_tokens`。
#: Anthropic / Gemini 两族在这里只做**裁尾巴**，不推断 base 该带不带 `/v1`（那由用户在 URL 里写）。
#: 表里一律小写 —— 下面拿它比的是 `text.lower()`，写 `:generateContent` 永远匹配不上。
#:
#: `/models` 不在表里，是**刻意**的：文档把 `GET /v1/models` 写成「目录接口」，不是一个协议的
#: 请求路径 —— 网关本身对它的描述是 base + `/v1` + `/models`。`/v1beta/models/{m}:generateContent`
#: 同样以它开头，裁掉 `:generatecontent` 后的合法 base 正是 `…/v1beta/models`（见下面那条单测），
#: 再加一条 `/models` 就会把它误裁成 `…/v1beta`。真有人把整条 `/v1/models` 粘进来，症状是
#: 请求打到 `…/v1/models/chat/completions` 报 404，一眼看得见；为它冒误裁的风险不值。
_ENDPOINT_SUFFIXES = (
    "/chat/completions",
    "/responses",
    "/completions",
    "/messages/count_tokens",
    "/messages",
    ":streamgeneratecontent",
    ":generatecontent",
)


def validate_base_url(value: str | None) -> str | None:
    """归一并校验 base_url：仅接受 http/https，允许 localhost/私网（自用场景 Ollama 需要）。

    拒绝 file:///gopher 等异常 scheme 与无 scheme 的裸串，避免后续 httpx 把内容当请求发走
    （M8：base_url 此前无校验，错误地址可作内网探测入口）。空值视作"留空/自动"（如 Ollama）。
    抄成完整接口地址（`…/v1/chat/completions`）时砍到 `/v1`：接本机网关时这条路径天天走到。
    """
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    lowered = text.lower()
    if "://" not in lowered:
        raise ModelSettingsError("base_url 必须包含协议（如 http:// 或 https://）。")
    parsed = urlparse(lowered)
    if parsed.scheme not in ("http", "https"):
        raise ModelSettingsError(f"base_url 仅支持 http/https，不支持 {parsed.scheme}://")
    if not parsed.hostname:
        raise ModelSettingsError("base_url 缺少主机名。")
    for suffix in _ENDPOINT_SUFFIXES:
        if lowered.endswith(suffix):
            return text[: -len(suffix)].rstrip("/")
    return text


# Backend names become keys in MODEL_BACKENDS-merged maps and UI list items: keep them tame.
_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

# 供应商目录：设置页「模型」页签的下拉不再写死前端，改由后端提供（动态扩展）。
# id 是**供应商身份**（界面分组/展示用），style 才是运行时客户端风格：
#   native = Ollama 原生端点（base_url 不带 /v1）；openai = OpenAI 兼容（带 /v1）。
# 两者刻意分离：同一"OpenAI 兼容"风格下有很多厂商（SiliconFlow/DeepSeek/…），把厂商
# 写进 provider 才能让界面正确显示"硅基流动"，而不是一句无意义的"openai"。
MODEL_PROVIDERS: tuple[dict[str, object], ...] = (
    {
        "id": "ollama",
        "label": "本地 Ollama",
        "needs_key": False,
        "base_url_hint": f"{DEFAULT_LOCAL_BASE_URL}（可留空）",
        "style": "native",
        "default_base_url": DEFAULT_LOCAL_BASE_URL,
    },
    {
        "id": "openai",
        "label": "OpenAI 兼容",
        "needs_key": True,
        "base_url_hint": "https://api.openai.com/v1",
        "style": "openai",
        "default_base_url": "https://api.openai.com/v1",
    },
    {
        "id": "siliconflow",
        "label": "硅基流动",
        "needs_key": True,
        # 端点不写第二遍（`R28-14`）：这格曾经是该 URL 在 src 里的第二处字面量，而它就在
        # `default_base_url` 隔壁一行 —— 换端点时静静留下一句过期的占位。由 single-source
        # literals 那条门禁看着。
        "base_url_hint": DEFAULT_SILICONFLOW_BASE_URL,
        "style": "openai",
        "default_base_url": DEFAULT_SILICONFLOW_BASE_URL,
    },
    {
        "id": "deepseek",
        "label": "DeepSeek",
        "needs_key": True,
        "base_url_hint": "https://api.deepseek.com/v1",
        "style": "openai",
        "default_base_url": "https://api.deepseek.com/v1",
    },
    {
        "id": "magpie",
        "label": "magpie 本机网关",
        "needs_key": True,
        # 本机网关接受任意 key，写什么都行；官方约定写成 `magpie-<应用名>`，这样 Usage 页
        # 能按名字把调用记到具体项目上（docs/integrating.md「端点归一」第三条）。
        # 这一格就是那个名字：前端在用户没改过 key 时用它预填，省掉「网关要 key 但我不知道写
        # 什么」这一步。空 key 会让用量记到 SDK 的 User-Agent 名下，账目对不上项目。
        "api_key_hint": MAGPIE_APP_KEY,
        "base_url_hint": DEFAULT_MAGPIE_BASE_URL,
        "style": "openai",
        "default_base_url": DEFAULT_MAGPIE_BASE_URL,
    },
)

# 留空 base_url 的厂商 = 用它自己的默认端点。分组必须按**归一后的端点**算：否则
# "硅基流动 + 留空" 与 "硅基流动 + 显式 URL" 会成两个组，于是那把 key 又有了两个家 ——
# 正是拆层要消灭的东西（用户在旧界面加第二个模型时不重填 URL，这条路径天天会走到）。
_DEFAULT_BASE_URLS = {str(p["id"]): str(p["default_base_url"]) for p in MODEL_PROVIDERS}

# 历史 alias：旧数据/旧配置里的 "local" 一律视作 ollama（不再作为可选供应商出现）。
PROVIDER_ALIASES = {"local": "ollama"}

KEYLESS_PROVIDERS = frozenset({"ollama", "local"})

# 一行模型可以参与的服务。模型页**不再选用途**：它与其余三类一样是「服务」页签的一条引用
# 行，模型页只读回显 `used_by`（用途只有一个事实面）。
BACKEND_USAGES = frozenset({"chat", "embedding", "rerank", "ocr"})

# 「模型推理」在 service_endpoint 里的类别键。它刻意**不进** `SERVICE_CATEGORIES`（那三类各有
# 内置本地行、服务页可自由增删引用）：chat 引用只由本模块写，通用 REST 面
# （/api/services/{key}/...）因此碰不到它 —— 少一个能写出半套语义的入口。
CHAT_CATEGORY = "chat"

# `used_by` 的展示序：对话在前，其余按服务页的出现顺序。
USAGE_DISPLAY_ORDER = ("chat", "embedding", "rerank", "ocr")

# 没有被任何服务引用的一行模型。曾经它叫 "chat"（旧列的默认值），但那是撒谎：没人用它，
# 而消费方（对话页/角色页的后端下拉）会因为它是 "chat" 把它列进去。"还没配用途"是个真实
# 状态（刚添加的模型就是还没被任何服务引用），所以它需要自己的值。
UNASSIGNED_USAGE = "unassigned"


def _canonical(provider: str) -> str:
    p = (provider or "").strip().lower()
    return PROVIDER_ALIASES.get(p, p)


def normalize_provider(provider: str, base_url: str | None = None) -> str:
    """把历史/风格性 provider 值归一到供应商目录 id。

    此前云端种子只记端点风格（SiliconFlow 存成 "openai"），界面因此显示错误的供应商。
    这里按 alias 折叠 + base_url 厂商特征推断；识别不出就原样保留（自定义网关仍算 openai）。
    """
    p = _canonical(provider)
    url = (base_url or "").lower()
    if p in ("", "openai"):
        if "siliconflow" in url:
            return "siliconflow"
        if "deepseek" in url:
            return "deepseek"
    return p or "openai"


def client_style(provider: str) -> str:
    """供应商 id → 运行时客户端风格：native 走 Ollama 原生，其余走 OpenAI 兼容。

    `init_chat_model` 只认 "ollama"/"openai" 两类 provider；目录化之后界面上的
    siliconflow/deepseek 都映射到 openai 兼容客户端（base_url 指向各自厂商）。
    """
    p = _canonical(provider)
    for entry in MODEL_PROVIDERS:
        if entry["id"] == p:
            return str(entry["style"])
    return "openai"


def is_keyless_provider(provider: str) -> bool:
    """本地类 provider（Ollama 及其别名 local）不需要 api_key。"""
    return _canonical(provider) in KEYLESS_PROVIDERS


def provider_default_base_url(provider: str) -> str | None:
    """目录里这一档的默认端点；目录外（自定义网关）为 None。

    消费点是 `rows._backend_from_row`：那一行存的是 NULL（用户没填端点）时，运行时得用
    **这个档的**默认端点。不填的话 langchain-openai 落到它自己的 `api.openai.com` ——
    同一个端点，界面与用量账按 `endpoint_key` 认作网关，请求却出网去了 OpenAI。
    """
    return _DEFAULT_BASE_URLS.get(_canonical(provider))


def provider_key_hint(provider: str) -> str | None:
    """目录里这一档「可直接用的 key」；没有这一格（= 要用户自己的凭据）为 None。

    目前只有本机网关有：网关在本机接受任意 key，`magpie-<应用名>` 只是让它按应用名记账。
    这不是凭据回读（那个只有掩码），是公开常量 —— 所以能进目录、能在没填 key 时兜底。
    """
    p = _canonical(provider)
    for entry in MODEL_PROVIDERS:
        if entry["id"] == p:
            hint = entry.get("api_key_hint")
            return str(hint) if hint else None
    return None


def provider_catalog() -> list[dict[str, object]]:
    """返回供应商目录（前端下拉用）。新增供应商只改这里，无需动前端。

    值类型是 object：`needs_key` 是布尔（`R102-16`），与其余 str 字段同表。
    `api_key_hint` 只有本机网关这一档有：它是「可直接用的 key」而不是凭据回读，
    前端仅在用户没编辑过输入框时预填（`AddModelDrawer` 的 `keyTouched`）。"""
    return [dict(p) for p in MODEL_PROVIDERS]


def provider_label(provider: str) -> str:
    """供应商 id 的展示名；目录外的自定义网关显示 id 本身（不编一个假名字）。"""
    p = _canonical(provider)
    for entry in MODEL_PROVIDERS:
        if entry["id"] == p:
            return str(entry["label"])
    return p


def mask_key(raw: str | None) -> str | None:
    """回读的**掩码**密钥（如 `sk-…abcd`）；不足 9 字符全打点。

    `raw[:3]…raw[-4:]` 对 7 字符的 key 等于把整个 key 拼回来，掩码就成了回明文
    （审查报告 L2）。

    **全仓唯一实现**（2026-12-27 审计 P0）：`core/models/services.py` 曾有一份函数体
    逐字相同的 `_mask_key`，两份 docstring 各自写着"与对方同一纪律"—— 那本身就是
    判据会漂移的告示。掩码是**凭据防泄漏**的唯一闸门，改一处漏一处 = 密钥回明文，
    所以只留这一份，引用行（`EndpointConfig.to_api` 的 `key_masked`）从这里 import。
    放在 `rules.py` 而不是反过来：`models` 已经依赖 `model_settings`（见
    `core/models/README.md` 的依赖行），反向会造出环。
    """
    if not raw:
        return None
    text = str(raw)
    if len(text) <= 8:
        return "•" * len(text)
    return f"{text[:3]}…{text[-4:]}"
