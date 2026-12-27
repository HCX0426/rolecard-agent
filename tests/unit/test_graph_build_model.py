"""`build_model` 的构造契约：选出的客户端与传入配置一致，**零网络**。

它只负责**构造**对象 —— 把配置里的 provider / model / num_ctx / 端点 / 凭据 / 温度落到
对应客户端上，再按 `resolve_fallbacks` 的链包一层 `with_fallbacks`。构造期真发请求是
一种独立的失败模式：装错机器、没装 Ollama、网还没通，开机就会失败，而不是等首轮对话
才失败（本文件装了 socket 哨兵，谁在构造期连网谁红）。

配错的口径也钉在这里：抛的必须是**人话**（`ChatModelNotSet` 的用户面文案、`KeyError`
里带已配的后端名、缺凭据时的 `OpenAIError`），不是裸 `TypeError` —— 后者会被调用方
当成代码 bug 吞掉，用户只看到"对话没反应"。
"""

from __future__ import annotations

import socket

import pytest
from langchain_core.runnables.fallbacks import RunnableWithFallbacks
from langchain_ollama import ChatOllama
from openai import OpenAIError
from pydantic import ValidationError

from rolecard_agent.config import ChatModelNotSet, ModelBackend, Settings
from rolecard_agent.core.agent import graph
from rolecard_agent.core.agent.openai_reasoning import ReasoningAwareChatOpenAI


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """构造期一律不许连网：连一下就红，而不是让它悄悄发出一个探测请求。"""

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"构造客户端时发起了网络连接：{args!r} {kwargs!r}")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)


def _local(**fields: object) -> Settings:
    return Settings(
        model_default="local",
        model_backends={
            "local": ModelBackend(model="qwen3:8b", provider="ollama", **fields),  # type: ignore[arg-type]
        },
    )


def _cloud(**fields: object) -> Settings:
    return Settings(
        model_default="cloud",
        model_backends={
            "cloud": ModelBackend(model="deepseek-chat", provider="siliconflow", **fields),  # type: ignore[arg-type]
        },
    )


def test_the_guard_itself_is_live() -> None:
    """哨兵自证：它真的会拦住一次连接（否则整份"零网络"就是空话）。

    用裸 socket 而不是 `create_connection`：后者在调 `connect` 之前就建好了 fd，
    哨兵一抛那个 fd 就没人关（实测一条 ResourceWarning）。
    """
    with (
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock,
        pytest.raises(AssertionError, match="网络连接"),
    ):
        sock.connect(("127.0.0.1", 9))


def test_local_backend_lands_model_and_num_ctx() -> None:
    """本地档：落到 Ollama 原生客户端，model 与 num_ctx 都是配置里那个。

    num_ctx 不传的后果是 Ollama 用自己的 2048 窗口静默截断历史（我们裁到 24000 字符），
    所以这条断的是"配置真的到了客户端上"，不是"参数名拼对了"。
    """
    model = graph.build_model(_local(num_ctx=8192), "local")
    assert isinstance(model, ChatOllama)
    assert model.model == "qwen3:8b"
    assert model.num_ctx == 8192


def test_legacy_local_provider_alias_still_gets_the_ollama_client() -> None:
    """历史值 `provider="local"` 是 Ollama 的别名，仍按 native 处理（存量 .env 不能炸）。"""
    s = Settings(
        model_default="local",
        model_backends={"local": ModelBackend(model="qwen3:8b", provider="local")},
    )
    assert isinstance(graph.build_model(s, "local"), ChatOllama)


def test_cloud_backend_keeps_its_own_endpoint_and_key() -> None:
    """云端档：OpenAI 兼容客户端 + 配置里那个端点与 key（走厂商目录映射，不是 openai.com）。"""
    model = graph.build_model(
        _cloud(api_key="sk-from-config", base_url="https://api.siliconflow.cn/v1"), "cloud"
    )
    assert isinstance(model, ReasoningAwareChatOpenAI)
    assert model.model_name == "deepseek-chat"
    assert str(model.openai_api_base) == "https://api.siliconflow.cn/v1"
    assert model.openai_api_key is not None
    assert model.openai_api_key.get_secret_value() == "sk-from-config"


def test_credentials_come_from_the_backend_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """凭据来源是**这台后端的配置**，不是进程环境变量（多后端各用各家 key）。"""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")
    model = graph.build_model(_cloud(api_key="sk-from-config"), "cloud")
    assert isinstance(model, ReasoningAwareChatOpenAI)
    assert model.openai_api_key is not None
    assert model.openai_api_key.get_secret_value() == "sk-from-config"


def test_cloud_backend_never_receives_num_ctx() -> None:
    """云端窗口由服务商固定：配了 num_ctx 也不该出现在客户端上（传了是噪音）。"""
    model = graph.build_model(_cloud(api_key="sk-k", num_ctx=8192), "cloud")
    assert getattr(model, "num_ctx", None) is None
    assert "num_ctx" not in (getattr(model, "model_kwargs", None) or {})


def test_temperature_is_set_at_construction_for_primary_and_fallback() -> None:
    """温度是"这个角色怎么说话"，与哪台后端接住无关 ⇒ 主档与回退档用同一个值。

    且必须在**构造期**设：调用期 `.bind(temperature=...)` 会被 ChatOllama 放进请求顶层，
    Ollama 直接忽略（审查报告 P1-2）。
    """
    s = Settings(
        model_default="local",
        model_fallbacks=["cloud"],
        model_backends={
            "local": ModelBackend(model="qwen3:8b", provider="ollama"),
            "cloud": ModelBackend(model="deepseek-chat", provider="siliconflow", api_key="sk-k"),
        },
    )
    model = graph.build_model(s, "local", 0.35)
    assert isinstance(model, RunnableWithFallbacks)
    assert model.runnable.temperature == 0.35
    assert [f.temperature for f in model.fallbacks] == [0.35]


def test_fallback_chain_follows_the_resolved_order() -> None:
    """有回退档时返回带链的 Runnable：主档在前，回退档按 `resolve_fallbacks` 的顺序。"""
    s = Settings(
        model_default="local",
        model_fallbacks=["cloud"],
        model_backends={
            "local": ModelBackend(model="qwen3:8b", provider="ollama"),
            "cloud": ModelBackend(model="deepseek-chat", provider="siliconflow", api_key="sk-k"),
        },
    )
    model = graph.build_model(s, "local")
    assert isinstance(model, RunnableWithFallbacks)
    assert isinstance(model.runnable, ChatOllama)
    assert model.runnable.model == "qwen3:8b"
    assert [f.model_name for f in model.fallbacks] == ["deepseek-chat"]


def test_a_single_backend_returns_the_client_itself() -> None:
    """没有回退档就返回客户端本身 —— 别为了"统一形状"白包一层。"""
    assert isinstance(graph.build_model(_local(), "local"), ChatOllama)


def test_unset_default_raises_a_readable_configuration_error() -> None:
    """没设默认模型 ⇒ `ChatModelNotSet`，文案告诉用户**去哪里设**。

    绝不是 TypeError：那条会被当成代码 bug，而这里是一条用户自己能修的配置问题。
    """
    with pytest.raises(ChatModelNotSet) as info:
        graph.build_model(Settings(model_default="", model_backends={}), None)
    assert isinstance(info.value, RuntimeError)
    assert "设置" in str(info.value)


def test_unknown_backend_name_lists_what_is_configured() -> None:
    """后端名拼错 ⇒ `KeyError`，消息里带着已配的名字（否则"到底该填什么"要靠猜）。"""
    with pytest.raises(KeyError) as info:
        graph.build_model(_local(), "拼错的后端名")
    message = str(info.value)
    assert "拼错的后端名" in message
    assert "local" in message


def test_missing_credentials_raise_a_readable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """云端档缺 key ⇒ `OpenAIError` 且说得出"缺凭据"，不是 TypeError、不是空指针。"""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_ADMIN_KEY", raising=False)
    with pytest.raises(OpenAIError) as info:
        graph.build_model(_cloud(), "cloud")
    assert "credential" in str(info.value).lower()


def test_a_typo_in_the_backend_config_names_the_bad_field() -> None:
    """配置字段拼错当场报错并点名字段名（`extra="forbid"`）。

    从前 pydantic 会静默丢掉这个字段、那一项用默认值跑起来 —— 症状是"我明明设了 num_ctx"
    而它从来没生效，且没有任何地方会红。
    """
    with pytest.raises(ValidationError) as info:
        ModelBackend(model="m", provder="ollama")  # type: ignore[call-arg]
    assert "provder" in str(info.value)
