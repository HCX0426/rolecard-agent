"""服务端点数据层的两条**零调用**判据（AST 实测：上一轮 `probe_chat` 只以字符串出现，
于是被误记成"有覆盖"，这次按调用点算）：

  * `probe_identity` / `record_probe` / `probe_outcome` —— 真实能力探测的那本**进程内台账**。
    用户 2026-11-08 的现场：硅基流动欠费 402，`/models` 照回 200，服务页写"可用"、对话必挂。
    判可用的唯一诚实办法是真发一次能力请求，但配额是钱 ⇒ 真请求只由 `POST /api/services/probe`
    发起，结论记进台账，普通 GET 只读账不外发。这条链上有两个"能出错还不响"的接缝：
      1. **身份键**（`probe_identity`）：key 换了还继承旧的"不可用"是新的谎言；
      2. **台账查写**（`record_probe` / `probe_outcome`）：重测要覆盖、没测过要给 None ——
         None 让视图退回"配置齐缺"的缺省判定，而查错一格等于把别人的实测结论贴到这一行上。
  * `endpoint_map` —— 工厂按 id 取连接配置（嵌入器 / 重排器 / OCR 选择器直接消费）。
    取错了整条能力链都错，而错法有两种：把停用/失效的行混进去（工厂会用一行不该用的凭据
    发请求），以及**不按 id 键**（`make_embedder` 是 `endpoints.get(cid)`，键一错就取不到，
    嵌入静默退回 hash —— 检索质量掉档，页面看不出来）。
"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from rolecard_agent.base.identity import DEFAULT_USER_ID
from rolecard_agent.config import Settings
from rolecard_agent.core.model_settings import ModelSettingsService
from rolecard_agent.core.models import services as svc_mod
from rolecard_agent.core.models.services import (
    ProbeOutcome,
    ServiceEndpointService,
    probe_identity,
)
from rolecard_agent.core.probes import service_probe
from rolecard_agent.rag import ocr as ocr_mod
from rolecard_agent.rag import text_and_models
from rolecard_agent.storage.db import bootstrap, connect

OWNER = DEFAULT_USER_ID  # 引用行解析凭据时那个主人（= 本机默认那份）
CAT = "embedding"  # 默认播种后必有两行（云端引用 + hash 兜底）的那一类


def _fp(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def _identity(
    *, key: str | None = "sk-x", base_url: str | None = None, model: str | None = None
) -> str:
    return probe_identity(
        category=CAT, row_id="siliconflow", base_url=base_url, model=model, api_key=key
    )


# ------------------------------------------------------------------- probe_identity


def test_probe_identity_pins_the_fingerprint_shape() -> None:
    """正常臂：`类别|行|端点|模型|key指纹`，指纹是 sha256 前 12 hex。

    逐字钉住形状的理由：**写侧与读侧各算一次**（`service_probe` 写、`service_status_view`
    与 `models` 那一节读），两边算出来的字符串必须一模一样，否则台账永远查不中 ——
    而查不中不报错，只是每次都退回"还没测过"的缺省，页面永远显示"已配置 API Key"。
    """
    got = _identity(base_url="https://api.siliconflow.cn", model="BAAI/bge-m3")
    assert got == f"{CAT}|siliconflow|https://api.siliconflow.cn|BAAI/bge-m3|{_fp('sk-x')}"
    assert len(_fp("sk-x")) == 12
    # 明文 key 绝不进键：台账是进程内字典，但它会被日志/断言顺手打出来
    assert "sk-x" not in got


def test_probe_identity_none_fields_are_spelled_the_same_way() -> None:
    """边界：端点/模型/凭据缺失时一律是**空串**（不是 `None`、不是 `null`）。

    缺一列就少一格的话，"端点还没填"和"端点填了空串"会成为两条身份 —— 用户改回空值
    就该复用旧结论，而不是凭空多一条"还没测过"。
    """
    assert _identity(key=None, base_url=None, model=None) == f"{CAT}|siliconflow|||nokey"
    # 显式空串与 None 同键（DB 里读出来可能是任意一种）
    assert _identity(key="", base_url="", model="") == f"{CAT}|siliconflow|||nokey"


def test_probe_identity_a_changed_key_is_a_different_identity() -> None:
    """**判据存在的理由**：换了 key = 另一条身份，旧结论自动作废。

    docstring 原话："换了 key 还继承旧的'不可用'是新的谎言"。反过来说，换了 key 继承旧的
    "可用"更贵：欠费/被封的旧 key 得出的 ok=True 会贴到一把新 key 上，视图于是又写"可用"，
    对话照挂 —— 这正是台账要治的那个现场。另三列（端点/模型/行）同理。
    """
    base = _identity()
    for changed in (
        _identity(key="sk-y"),
        _identity(base_url="https://other.example"),
        _identity(model="BAAI/bge-large-zh"),
        probe_identity(
            category="rerank", row_id="siliconflow", base_url=None, model=None, api_key="sk-x"
        ),
        probe_identity(category=CAT, row_id="other", base_url=None, model=None, api_key="sk-x"),
    ):
        assert changed != base
    # 同一把 key 算两次必须同键（读侧/写侧各算一次的前提）
    assert _identity() == base


# ------------------------------------------------------- record_probe / probe_outcome


@pytest.fixture
def svc() -> Any:
    c = connect(":memory:")
    bootstrap(c, enabled_domains=())
    ModelSettingsService(c).save(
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
    try:
        yield s
    finally:
        c.close()


def test_probe_outcome_is_none_until_something_is_really_probed(svc: Any) -> None:
    """边界（缺省臂）：没探过 → None，不是"可用"也不是"不可用"。

    台账是"上次实测的结论"，不是配置 —— 重启回到"还没测过"正是诚实的缺省。若这里返回
    `ProbeOutcome(ok=True, ...)`，一个从未发过请求的云端行会被显示成"实测可用"；
    若返回 ok=False，配置齐全的行会被无故标红。None 是唯一能退回配置推断的答案。
    """
    assert svc.probe_outcome(_identity()) is None


def test_record_probe_then_read_back_the_same_identity(svc: Any) -> None:
    """正常臂：写什么读什么；而**别的身份**仍然查不到（台账不能串格）。"""
    verdict = ProbeOutcome(ok=False, reason="实测不可用：402 余额不足（去模型页充值）")
    svc.record_probe(_identity(), verdict)
    assert svc.probe_outcome(_identity()) == verdict
    # 同一行、换了 key → 旧结论查不到（这正是 probe_identity 那一条要防的事）
    assert svc.probe_outcome(_identity(key="sk-y")) is None


def test_record_probe_overwrites_on_retest(svc: Any) -> None:
    """**判据存在的理由**：同身份再探 = 覆盖（"重新检测"按钮的语义）。

    台账若做成"只写不覆盖"（比如 `setdefault` 或 append），用户充完值点「重新检测」，
    返回结果说可用、页面却还是红的一直到重启 —— 用户唯一能做的那个动作失效了。
    """
    svc.record_probe(_identity(), ProbeOutcome(ok=False, reason="实测不可用：402"))
    svc.record_probe(_identity(), ProbeOutcome(ok=True, reason="实测可用：能力请求返回 200"))
    outcome = svc.probe_outcome(_identity())
    assert outcome is not None and outcome.ok is True


class _Resp:
    """`outbound.post` 的替身响应（只有 `_capability_thunk` 读的那两个字段）。"""

    def __init__(self, status_code: int, text: str = "") -> None:
        self.status_code = status_code
        self.text = text


def test_the_view_takes_the_ledger_over_the_config_guess(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**判据存在的理由**：写侧（`probe_all`）与读侧（状态视图）算的身份必须同一个字符串，
    而且实测结论要压过配置推断 —— 这就是 2026-11-08 那个现场的正反面。

    推演：云端行只有配置缺省（有 key ⇒ "已配置 API Key"，页面写"可用"），而硅基流动欠费时
    能力端点回 402、`/models` 照回 200。所以：① 探测前视图必须说"可用"（配置齐）；
    ② 真探一次（这里把 `outbound.post` 替成 402，零外发）之后视图必须改口并给处置话术；
    ③ 模型页换一把 key 之后旧结论**不得继承** —— 身份变了，视图退回配置缺省。

    第三臂是承重的：若读侧少算一列（比如漏了 key 指纹），换了 key 的行会一直挂着上一位
    用户的"不可用"，用户充了值、换了 key 还是红的，而错误指向完全无关的地方。
    """
    ms = ModelSettingsService(svc._conn)  # noqa: SLF001 - 测试检视同一连接
    # 本地行的探活会真发网络（Ollama / OCR 解释器）：本条只看云端那一行，替身掉。
    monkeypatch.setattr(svc_mod, "check_availability", lambda cid, _s: (False, f"离线桩：{cid}"))
    # 能力请求 402；对话行（`probe_chat` 那条路）同样按欠费结论 —— 都不出网。
    monkeypatch.setattr(service_probe.outbound, "post", lambda *_a, **_k: _Resp(402, "欠费"))
    monkeypatch.setattr(service_probe, "resolve_target", lambda *_a, **_k: object())
    monkeypatch.setattr(
        service_probe, "probe_chat", lambda _t: (False, "HTTP 402：30001 balance insufficient")
    )

    before = _embedding_row(svc, ms)
    assert before["available"] is True and before["reason"] == "已配置 API Key"

    service_probe.probe_all(svc, ms, user_id=OWNER)
    after = _embedding_row(svc, ms)
    assert after["available"] is False
    assert after["reason"] == "实测不可用：402 额度不足（去厂商页面充值，或去模型页换 key）"

    ms.save(
        default="siliconflow",
        backends=[
            {
                "name": "siliconflow",
                "provider": "siliconflow",
                "model": "deepseek-ai/DeepSeek-V4-Flash",
                "api_key": "sk-fresh",
            }
        ],
        fallbacks=[],
        user_id=OWNER,
    )
    refreshed = _embedding_row(svc, ms)
    assert refreshed["available"] is True and refreshed["reason"] == "已配置 API Key"


def _embedding_row(svc: ServiceEndpointService, ms: ModelSettingsService) -> dict[str, Any]:
    """状态视图里嵌入类那条云端候选（按 id 取，不依赖顺序）。"""
    view = svc_mod.service_status_view(svc, ms, Settings(), user_id=OWNER)
    section = next(s for s in view["services"] if s["key"] == CAT)
    return next(c for c in section["candidates"] if c["id"] == "siliconflow")


# ------------------------------------------------------------------- endpoint_map


def test_endpoint_map_is_keyed_by_id_and_ordered(svc: Any) -> None:
    """正常臂：启用行 id → 快照，顺序 = 优先级序（工厂按 order 逐 id `.get()`）。"""
    endpoints = svc.endpoint_map(CAT)
    assert list(endpoints) == ["siliconflow", "hash"]
    assert endpoints["hash"].builtin is True
    # 键必须就是行 id：`make_embedder` 拿到的是 `candidate_ids()` 给的同一批 id
    assert set(endpoints) == {e.id for e in svc.ordered_candidates(CAT)}
    assert endpoints["siliconflow"].api_key == "sk-x"  # 快照带连接配置（工厂要用）


def test_endpoint_map_carries_no_disabled_row(svc: Any) -> None:
    """边界：停用行不进映射（`rows()` 里有、`ordered_candidates()` 里没有）。

    混进去的后果不是"多一条记录"：工厂按 order 取第一个可用者，停用行带着凭据就能被
    选中 —— 用户在服务页关掉的云端后端照样花钱。
    """
    svc.patch(CAT, "hash", enabled=False)
    assert [e.id for e in svc.rows(CAT)] == ["siliconflow", "hash"]  # 行还在
    assert list(svc.endpoint_map(CAT)) == ["siliconflow"]  # 但不进映射


def test_endpoint_map_passes_the_stale_row_through_and_the_consumers_guard_it(svc: Any) -> None:
    """边界：手工插的失效引用（模型页已删后端）**照原样进映射**，由消费方各自跳过。

    这条一开始写反了（以为映射会过滤掉失效行），实测映射把它带过来了 —— 而这是**有意的**：
    映射的职责只是"启用行 id → 快照"，不替调用方判可用性（`ordered_candidates` 也照样把
    它算进序里）。真正承重的是**每一处消费都自己拦 stale**，因为失效行解析出来是
    `api_key=None` 的快照，一旦被当成可用候选实例化，能力链就落到一个不存在的后端上。
    所以这里两半都钉：映射不偷偷过滤（否则"序里有一行、映射里没有"会让调用方以为配置少了），
    而 `select_ocr_backend` 明确跳过它。
    """
    svc._conn.execute(  # noqa: SLF001 - 测试检视同一连接
        "INSERT INTO service_endpoint (category, id, kind, ref_backend, enabled,"
        " sort_order, builtin) VALUES (?, 'ghost', 'cloud', 'ghost', 1, 0, 0)",
        (CAT,),
    )
    ghost = svc.endpoint_map(CAT)["ghost"]
    assert ghost.stale is True and ghost.api_key is None
    # 消费方（OCR 选择器）自己跳过 stale：映射带着它，但选型绝不会选它
    assert (
        ocr_mod.select_ocr_backend(Settings(), order=["ghost"], endpoints=svc.endpoint_map(CAT))
        is None
    )


def test_endpoint_map_feeds_the_factories_that_own_the_capability_chain(svc: Any) -> None:
    """**判据存在的理由**：三处工厂都靠这张表 + 同一批 id 选型，口径必须一致。

    错法有两种，两种都不响：① 映射的键不是行 id → `endpoints.get(cid)` 取不到，嵌入器
    静默退回 `hash`（检索质量掉档，页面看不出来）；② 嵌进去的行不该被用 → 停用的云端
    后端照样被实例化并发请求。所以这里不另拼输入：**直接用端点层自己的两个出参**喂工厂。
    """
    svc.patch("rerank", "off", enabled=False) if _has(svc, "rerank", "off") else None
    settings = Settings()
    embedder = text_and_models.make_embedder(
        settings,
        order=[c.id for c in svc.ordered_candidates(CAT)],
        endpoints=svc.endpoint_map(CAT),
    )
    # 第 1 位是带 key 的云端行 ⇒ 必须真的落到云端实例（不是 hash 兜底）
    assert isinstance(embedder, text_and_models.SiliconFlowEmbedder)
    assert embedder._model == "BAAI/bge-m3"  # noqa: SLF001 - 断言工厂拿到的是行内模型名
    _close(embedder)

    reranker = text_and_models.make_reranker(
        settings,
        order=[c.id for c in svc.ordered_candidates("rerank")],
        endpoints=svc.endpoint_map("rerank"),
    )
    assert isinstance(reranker, text_and_models.SiliconFlowReranker)
    assert reranker._model == "BAAI/bge-reranker-v2-m3"  # noqa: SLF001
    _close(reranker)

    # OCR：本地行没有解释器（离线铁律不装/不问）⇒ 顺延到引用行，按行内 key 实例化
    svc.add("ocr", ref_backend="siliconflow")
    backend = ocr_mod.select_ocr_backend(
        settings,
        order=[c.id for c in svc.ordered_candidates("ocr") if c.id != "rapidocr"],
        endpoints=svc.endpoint_map("ocr"),
    )
    # 云端 OCR 后端靠 `name == "cloud"` 认（没有 `kind` 属性）
    assert backend is not None and backend.name == "cloud"
    assert backend.available()  # 有 key 才算就绪 —— 凭据必须来自被引用的那一行


def _has(svc: ServiceEndpointService, key: str, eid: str) -> bool:
    return any(e.id == eid for e in svc.rows(key))


def _close(client: Any) -> None:
    """工厂造出来的实例持有 httpx 客户端：用完就关（否则会话收尾留 unclosed socket）。"""
    inner = getattr(client, "_client", None)
    if inner is not None:
        inner.close()
