"""服务端点引用（service_endpoint 表）的单元测试 —— 「服务」页签引用模型的数据层。

架构归一化：模型页（model_backend）是云端配置的唯一事实面；本表只存引用 + 优先级 + 启停。
覆盖五条不变量：
  1. seed_once 一次性：重启不复活被删行；默认引用只在对应后端已存在时创建。
  2. 新增 = 引用模型页已配置的后端；一后端一服务至多一条；未配置的后端大声拒绝。
  3. 删除引用行**绝不动** model_backend 配置；模型页删后端时引用行随之删（2026-11-08
     用户改口径），手工插的孤儿行呈现「失效」。
  4. builtin 本地实现不可删，可停用；不能停掉最后一行。
  5. reorder 必须是全排列（部分序大声拒绝）——优先级第 1 位即生效。
"""

from __future__ import annotations

import pytest

from rolecard_agent.core.model_settings import ModelSettingsService
from rolecard_agent.core.models.services import (
    SERVICE_CATEGORIES,
    ServiceCategoryNotFound,
    ServiceEndpointNotFound,
    ServiceEndpointService,
    category,
)
from rolecard_agent.storage.db import bootstrap, connect

# 引用行解析凭据时的那个主人（M2d）= 这台实例默认那份。
OWNER = "local-user"


# -- `category(key)`：类别键 → 目录项（审计 P1：零直接覆盖的判据，先补这条） ----------


def test_category_returns_the_catalog_entry_by_key() -> None:
    """正常臂：登记过的键拿回**目录里那一项本身**（同一对象，不是复制品）。

    同一对象这件事是承重的：`SERVICE_CATEGORIES` 是前端下拉的单一事实面，
    返回复制品的话，调用点改了返回值的字段不会回写目录，两处会各说一套。
    """
    for entry in SERVICE_CATEGORIES:
        assert category(entry.key) is entry


def test_category_raises_the_same_family_the_registry_maps_to_404() -> None:
    """边界：没登记的键 → `ServiceCategoryNotFound`，文案点名是哪个键。

    "点名"是 404 唯一有价值的信息（猜 id 不该得到别的答案，而指错键会让用户去改错地方）。
    """
    with pytest.raises(ServiceCategoryNotFound) as exc:
        category("chat")
    assert "chat" in str(exc.value)
    assert "未知服务类别" in str(exc.value)


def test_category_keys_are_exactly_the_catalog_keys() -> None:
    """**判据存在的理由**：`category()` 的受理集合必须与 `SERVICE_CATEGORIES` 逐字相等。

    从前 `_CATEGORY_KEYS` 是这份集合的第二份副本（集合推导），于是"目录加了第 4 类、
    忘了同步某个判断"这种漂移在代码里看不出来。这条按目录现算一遍期望值 ——
    加一类只改 `SERVICE_CATEGORIES` 一处，这里自动跟着变；若有人把某个键漏进目录外的
    白名单，这条立刻红。
    """
    assert {c.key for c in SERVICE_CATEGORIES} == {category(c.key).key for c in SERVICE_CATEGORIES}
    # 空串与大小写变体都不许被悄悄接受（键是小写字面量，不是"差不多就算"）
    for bogus in ("", "OCR", "embeddings", " "):
        with pytest.raises(ServiceCategoryNotFound):
            category(bogus)


@pytest.fixture
def svc() -> ServiceEndpointService:
    c = connect(":memory:")
    bootstrap(c, enabled_domains=())
    # 模型页先有一个云端配置（引用的前提）——唯一配置面的语义在测试里同样成立。
    ms = ModelSettingsService(c)
    ms.save(
        default="siliconflow",
        backends=[
            {
                "name": "siliconflow",
                "provider": "siliconflow",
                "model": "deepseek-ai/DeepSeek-V4-Flash",
                "api_key": "sk-x",
            },
            {"name": "local", "provider": "ollama", "model": "qwen2.5:7b"},
        ],
        fallbacks=[],
        user_id=OWNER,
    )
    s = ServiceEndpointService(c, owner=OWNER)
    s.seed_once()
    return s


def test_seed_once_is_idempotent(svc: ServiceEndpointService) -> None:
    # 本地行必有；siliconflow 后端存在 → 嵌入/重排各一条默认引用。
    # 语义嵌入/重排**云端先行**（services.py 规则 2「云端优先」的落地）：
    # 曾反过来播种（hash 先行），配了 key 的操作员仍拿到 HashEmbedder。
    assert [e.id for e in svc.rows("ocr")] == ["rapidocr"]
    assert [e.id for e in svc.rows("embedding")] == ["siliconflow", "hash"]
    assert svc.seed_once() == 0  # 重跑不重复播种


def test_seed_does_not_revive_deleted_row(svc: ServiceEndpointService) -> None:
    svc.delete("embedding", "siliconflow")
    assert [e.id for e in svc.rows("embedding")] == ["hash"]
    svc.seed_once()  # flag 已落库：删掉的行绝不复活
    assert [e.id for e in svc.rows("embedding")] == ["hash"]


def test_seed_without_backend_creates_no_reference() -> None:
    c = connect(":memory:")
    bootstrap(c, enabled_domains=())
    s = ServiceEndpointService(c, owner=OWNER)
    s.seed_once()  # model_backend 表为空 → 只有本地行
    assert [e.id for e in svc_rows(s, "embedding")] == ["hash"]
    assert [e.id for e in svc_rows(s, "rerank")] == ["off"]


def svc_rows(s: ServiceEndpointService, key: str) -> list:
    return s.rows(key)


def test_add_reference_selects_from_model_page(svc: ServiceEndpointService) -> None:
    svc.add("ocr", ref_backend="siliconflow")  # OCR 引用对话后端 = 借凭据 + 用它的多模态模型
    ids = [e.id for e in svc.rows("ocr")]
    assert ids == ["rapidocr", "siliconflow"]
    row = next(e for e in svc.rows("ocr") if e.id == "siliconflow")
    assert row.api_key == "sk-x"  # 凭据来自被引用后端（唯一配置面）
    # OCR 没有能力默认模型：引用对话后端时**保留其模型名**（视觉 LLM 直读图片），
    # 一个后端同时服务对话与视觉 OCR，无需重复建行（用户 2026-09-17）。
    assert row.model == "deepseek-ai/DeepSeek-V4-Flash"


def test_add_unknown_backend_rejected(svc: ServiceEndpointService) -> None:
    with pytest.raises(ValueError, match="不在模型页配置里"):
        svc.add("ocr", ref_backend="ghost")


def test_add_duplicate_reference_rejected(svc: ServiceEndpointService) -> None:
    with pytest.raises(ValueError, match="已经在这个顺序里了"):
        svc.add("embedding", ref_backend="siliconflow")


def test_delete_reference_keeps_model_page_config(svc: ServiceEndpointService) -> None:
    svc.delete("embedding", "siliconflow")
    # 引用行没了，但模型页配置原样保留 —— 「删除只摘引用」的核心语义
    assert all(e.id != "siliconflow" for e in svc.rows("embedding"))
    ms = ModelSettingsService(svc._conn)  # noqa: SLF001 - 测试检视同一连接
    assert any(b["name"] == "siliconflow" for b in ms.list_backends(user_id=OWNER))


def test_reference_follows_its_model_when_the_model_page_deletes_it(
    svc: ServiceEndpointService,
) -> None:
    # 模型页删掉 siliconflow（重存为只剩 local）→ 引用行**同步删**（用户 2026-11-08：
    # "模型界面删除对应模型后，服务界面的同步删除"）—— 服务页不留「引用已失效」幽灵。
    ms = ModelSettingsService(svc._conn)  # noqa: SLF001
    ms.save(
        default="local",
        backends=[{"name": "local", "provider": "ollama", "model": "qwen2.5:7b"}],
        fallbacks=[],
        user_id=OWNER,
    )
    assert all(e.id != "siliconflow" for e in svc.rows("embedding"))


def test_stale_reference_is_visible_not_silent(svc: ServiceEndpointService) -> None:
    # 绕过模型页手工插的孤儿行（历史库 / SQL）→ 失效但**可见**（不静默跳过）：
    # 级联删只覆盖模型页这条正规路；插库的行没人替它善后，静默了操作员就以为还在用。
    svc._conn.execute(  # noqa: SLF001 - 测试检视同一连接
        "INSERT INTO service_endpoint (category, id, kind, ref_backend, enabled,"
        " sort_order, builtin) VALUES ('embedding', 'ghost', 'cloud', 'ghost', 1, 99, 0)"
    )
    row = next(e for e in svc.rows("embedding") if e.id == "ghost")
    assert row.stale is True and row.api_key is None


def test_builtin_row_cannot_be_deleted_but_can_be_disabled(
    svc: ServiceEndpointService,
) -> None:
    with pytest.raises(ValueError, match="内置本地实现"):
        svc.delete("embedding", "hash")  # ocr 只有 rapidocr 一行（禁用会触发最后一行守卫）
    svc.patch("embedding", "hash", enabled=False)
    assert next(e for e in svc.rows("embedding") if e.id == "hash").enabled is False


def test_cannot_disable_the_last_enabled_row(svc: ServiceEndpointService) -> None:
    svc.patch("embedding", "siliconflow", enabled=False)
    with pytest.raises(ValueError, match="至少保留一个启用"):
        svc.patch("embedding", "hash", enabled=False)


def test_reorder_requires_full_permutation(svc: ServiceEndpointService) -> None:
    with pytest.raises(ValueError, match="全部端点"):
        svc.reorder("embedding", ["siliconflow"])  # 部分序：大声拒绝
    svc.reorder("embedding", ["siliconflow", "hash"])  # 云端提到第 1 位
    assert [e.id for e in svc.ordered_candidates("embedding")] == ["siliconflow", "hash"]


def test_vision_reference_row_probes_the_model(
    svc: ServiceEndpointService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """视觉 OCR 引用行（usage=ocr 的后端引用）的可用性 = 探测模型是否在位。

    回归：探测原语此前只认识 rapidocr/hash/off，视觉行被判"未知本地实现/不可用"，
    而选择器实际会去试 —— 服务页状态与选择行为自相矛盾（用户 2026-09-17 反馈）。
    修复后判定共用 core/probes.vision_model_ready，这里 monkeypatch 它证明接线：
    探测 True → 行可用；False → 给出"模型未加载"的可读原因。
    """
    from rolecard_agent.core.models.services import EndpointConfig, endpoint_available
    from rolecard_agent.core.telemetry import probes

    # 直接构造视觉引用行（不依赖 Ollama）：frozen dataclass，字段即 to_api 的来源。
    vision = EndpointConfig(
        id="local_vl",
        label="local_vl",
        kind="local",
        base_url="http://127.0.0.1:11434",
        api_key=None,
        model="qwen3-vl:8b",
        enabled=True,
        builtin=False,
        ref_backend="local_vl",
        stale=False,
    )
    monkeypatch.setattr(probes, "vision_model_ready", lambda *a, **k: True)
    ok, reason = endpoint_available(vision, _settings_stub())
    assert ok and "qwen3-vl:8b" in reason

    monkeypatch.setattr(probes, "vision_model_ready", lambda *a, **k: False)
    ok, reason = endpoint_available(vision, _settings_stub())
    assert not ok and "不可达或未加载" in reason


def _settings_stub():
    from rolecard_agent.config import Settings

    return Settings()


def test_unknown_category_rejected(svc: ServiceEndpointService) -> None:
    """未知类别抛 **ServiceCategoryNotFound**（族注册成 404），不是 ValueError。

    异常类型是契约的一部分：404 与 400 两条路必须各自可达，否则 404 那条就是死代码
    （代码审查报告（第二轮）补服务端点测试时发现它们此前永远走不到）。
    2026-12-27：从裸 `KeyError` 换成具名异常，判据不变（"找不到资源"仍要 404），
    只是路由侧不再手写 `except KeyError → 404` —— 族在 `api/errors.py` 里声明一次。
    """
    with pytest.raises(ServiceCategoryNotFound, match="未知服务类别"):
        svc.add("teleport", ref_backend="siliconflow")
    with pytest.raises(ServiceCategoryNotFound, match="未知服务类别"):
        svc.patch("teleport", "hash", enabled=True)
    with pytest.raises(ServiceCategoryNotFound, match="未知服务类别"):
        svc.delete("teleport", "hash")
    with pytest.raises(ServiceCategoryNotFound, match="未知服务类别"):
        svc.reorder("teleport", ["hash"])


def test_unknown_endpoint_is_named_404_but_rule_violations_are_valueerror(
    svc: ServiceEndpointService,
) -> None:
    """**找不到** vs **规则不允许**：前者 404、后者 400，两者不能混。"""
    with pytest.raises(ServiceEndpointNotFound, match="不存在端点"):
        svc.patch("embedding", "ghost", enabled=True)
    with pytest.raises(ServiceEndpointNotFound, match="不存在端点"):
        svc.delete("embedding", "ghost")
    # 规则不允许 → ValueError（400）。ocr 只有 rapidocr 一行，停掉它就等于该类服务没有实现。
    with pytest.raises(ValueError, match="至少保留一个"):
        svc.patch("ocr", "rapidocr", enabled=False)
    with pytest.raises(ValueError, match="不可删除"):
        svc.delete("embedding", "hash")
    with pytest.raises(ValueError, match="全部端点"):
        svc.reorder("embedding", ["hash"])  # 少了一个 → 不是全排列
