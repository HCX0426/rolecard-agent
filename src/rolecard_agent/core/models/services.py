"""运行时服务端点目录 —— 「服务」子页签的数据层（引用模型）。

架构归一化：**模型页（model_backend 表）是云端端点配置的唯一事实面**。本表
（service_endpoint）只存「哪些配置参与这类服务、以什么优先级、是否启用」—— 绝不复制
key/base_url/model：

  * **引用行**（builtin=0）：ref_backend → model_backend.name，id = ref_backend（每类
    服务内一后端至多一条引用）。服务页「新增」= 从模型页已配置的后端中选择；「移除」
    只删引用行，**绝不动模型页配置**；配置的编辑只在模型页。后端被模型页删除时，引用
    行在视图中呈现「失效」（不静默跳过）。
  * **本地行**（builtin=1）：rapidocr / hash / off 等代码能力，id 固定、不可删，同样参与
    排序与启停。
  * **优先级 = sort_order，第 1 位即生效**；启停 = enabled。没有独立的"首选"字段。

三条设计规则（延续）：

  1. **默认行一次性播种**（seed_once + kernel_meta flag）：本地行 + 对已存在后端的默认
     引用；操作员删掉的行重启绝不复活。
  2. **默认优先级按服务类型分别设定**：模型 / OCR 本地优先（隐私 + 数据不出机）；语义
     嵌入云端优先（本地 Hash 兜底只有关键词命中）。
  3. **可用性分两级**：静态检测（配置齐缺 + 本地探活）页面打开即跑；真正的远程调用由
     调用方按需发起（深度检测），避免一次 UI 刷新打爆外部 API。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from rolecard_agent.config import Settings
from rolecard_agent.core.model_settings import ModelSettingsService, client_style
from rolecard_agent.core.telemetry.probes import vision_model_ready
from rolecard_agent.storage.db import SqlConnection

# ---------------------------------------------------------------- 服务类别定义


class ServiceError(Exception):
    """服务端点目录的异常族根。

    为什么要有具名异常而不是继续抛 `KeyError`（2026-12-27，评审 BE-4）：路由侧原先有
    五处 `except KeyError → 404` 各自手拼文案，同一件事（"这个类别/端点不存在"）在四个
    端点里各写一遍。文案带变量（`{key}` / `{eid}`）时，手拼还容易写错 id —— 而"告诉用户
    哪个 id 不存在"恰恰是 404 唯一有价值的信息。收到族里之后，文案只在抛出点写一次，
    路由只负责把族映射成状态码（`api/errors.py` 的 `_FAMILIES`）。
    """


class ServiceCategoryNotFound(ServiceError):
    """服务类别不在 `SERVICE_CATEGORIES` 里（`model` / `embedding` / `rerank` / `ocr` …）。"""


class ServiceEndpointNotFound(ServiceError):
    """某类别下没有这个端点 id。"""


@dataclass(frozen=True, slots=True)
class ServiceCategory:
    """一类服务（OCR / 嵌入 / 重排）：标题 + 兜底说明。候选 = 引用行 + 本地实现行。"""

    key: str
    title: str
    hint: str


SERVICE_CATEGORIES: tuple[ServiceCategory, ...] = (
    ServiceCategory(
        "ocr",
        "OCR（图片文字识别）",
        "本地优先：图片不出本机；本地不可用时才发往云端（有隐私代价）",
    ),
    ServiceCategory(
        "embedding",
        "语义嵌入（知识库检索）",
        "云端优先：本地 Hash 兜底只有关键词命中，语义检索质量大打折扣",
    ),
    ServiceCategory(
        "rerank",
        "检索重排（质量增强）",
        "云端增强：失败自动回退向量序，不会变成可用性故障",
    ),
)

_CATEGORY_KEYS = {c.key for c in SERVICE_CATEGORIES}


def category(key: str) -> ServiceCategory:
    for c in SERVICE_CATEGORIES:
        if c.key == key:
            return c
    raise ServiceCategoryNotFound(f"未知服务类别：{key!r}")


# ------------------------------------------------------------- 真实能力探测的台账
# （用户 2026-11-08：硅基流动欠费 402、`/models` 照回 200，服务页却写"可用"、对话必挂）
# 判可用的唯一诚实办法 = 真发一次能力请求；但配额是钱，所以真请求只由
# `POST /api/services/probe`（前端仅首载与「重新检测」）发起，结论记进这本台账，
# 普通 GET 读账不外发。台账在**进程内**：它是"上次实测的结论"，不是配置 ——
# 重启回到"还没测过"正是诚实的缺省。


@dataclass(frozen=True, slots=True)
class ProbeOutcome:
    """一次真实能力探测的结论（`POST /api/services/probe` 写，GET 视图读）。"""

    ok: bool
    reason: str  # 给人看的原因（402/401/404 已翻译成处置话术）


def probe_identity(
    *,
    category: str,
    row_id: str,
    base_url: str | None,
    model: str | None,
    api_key: str | None,
) -> str:
    """探测台账的身份键：**配置或 key 变了 = 另一条身份**，旧结论自动作废。

    key 进键只打指纹（sha256 前 12 hex，不存明文）：换了 key 还继承旧的"不可用"
    是新的谎言；而"回到还没测过的缺省"永远比过期结论诚实。
    """
    fp = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12] if api_key else "nokey"
    return f"{category}|{row_id}|{base_url or ''}|{model or ''}|{fp}"


# ---------------------------------------------------------------- 端点行（引用 + 本地实现）

# 引用行未指定专用模型时，各能力使用的默认模型名（嵌入/重排模型 ≠ 对话模型）。
_CAPABILITY_DEFAULT_MODEL: dict[str, str | None] = {
    "embedding": "BAAI/bge-m3",
    "rerank": "BAAI/bge-reranker-v2-m3",
    "ocr": None,
}


def _mask_key(raw: str | None) -> str | None:
    """掩码预览（如 `sk-…abcd`）；≤6 字符全 •。与 model_backend.key_masked 同一纪律。

    不足 7 字符时**全打点**：`raw[:3]…raw[-4:]` 对 7 字符的 key 会把整个 key 拼回来
    （审查报告 L2）。这里宁可少显示一个字符，也不把可用的凭据还原出来。
    """
    if not raw:
        return None
    text = str(raw)
    if len(text) <= 8:
        return "•" * len(text)
    return f"{text[:3]}…{text[-4:]}"


@dataclass(frozen=True, slots=True)
class EndpointConfig:
    """视图/工厂消费的端点形态：本地实现行，或引用行解析到 model_backend 后的快照。

    引用行携带的是**被引用后端**的连接配置（base_url/api_key）；model 按「后端用途与
    服务类别一致用后端模型名；类别有能力默认模型（嵌入/重排）则回落默认；否则（OCR
    走视觉 LLM）用后端自己的模型」解析 —— 所以一个对话后端可以同时服务对话与视觉 OCR，
    无需重复建行（用户 2026-09-17："一个名字不能干两件事？"）。
    """

    id: str
    label: str
    kind: str  # local | cloud
    base_url: str | None
    api_key: str | None
    model: str | None
    enabled: bool
    builtin: bool
    ref_backend: str | None = None
    stale: bool = False  # 引用悬空（模型页删行已同步删引用；这只兜手工插的孤儿行）

    def to_api(self) -> dict[str, Any]:
        """API 形状（api_key 永不回传，只回掩码）。"""
        return {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "base_url": self.base_url,
            "model": self.model,
            "enabled": self.enabled,
            "builtin": self.builtin,
            "ref_backend": self.ref_backend,
            "stale": self.stale,
            "key_masked": _mask_key(self.api_key) if self.kind == "cloud" else None,
        }


class ServiceEndpointService:
    """`service_endpoint` 表的读写：引用的增删 + 优先级（sort_order）+ 启停。

    异常语义（接入层据此映射 HTTP 状态，两边必须一致）：

      * `KeyError`   —— **找不到**：未知服务类别、未知端点行 → 404；
      * `ValueError` —— **规则不允许**：引用不存在的后端、要停掉最后一个启用行、
        内置行不可删、优先级序列不是全排列 → 400。

    此前这两类都抛 `ValueError`，于是路由里 `except KeyError: 404` 的分支**永远走不到**
    —— 一个从不执行的分支比没有更糟，它让人以为"不存在返回 404"这件事已经被测过
    （代码审查报告（第二轮）补服务端点测试时发现）。
    """

    SEED_FLAG = "service_endpoints_seeded"

    def __init__(self, conn: SqlConnection, *, owner: str) -> None:
        self._conn = conn
        #: **这台实例的主人**（M2d）：引用行解析到 `model_backend` 时要取凭据组的 key，而
        #: "谁的 key 可以花在这个进程里"是实例级的一件事 —— 不是每次请求现问的那种归属。
        #: 它必须构造期交出来，不能给默认值：给了默认值就等于允许"没答过这个问题"的服务对象。
        self._owner = owner
        #: 探测台账：`probe_identity(...)` → 最近一次实测结论。进程内、不落库 ——
        #: 写时机只有 `POST /api/services/probe`（用户显式发起），读时机是状态视图；
        #: 并发上只有探测路由单点写、dict 赋值原子，无需加锁（写完才进下一次 GET）。
        self._probes: dict[str, ProbeOutcome] = {}

    @property
    def owner(self) -> str:
        """**这台实例的主人**（构造期交出来的那一份）。

        `R102-09`：读侧要问『这台机器的主人是谁』时不该再拿 `settings` 现推一遍 ——
        现推与注入是两个真相，而构造期那份才是引用行解析凭据组时用着的那一份。
        """
        return self._owner

    def record_probe(self, identity: str, outcome: ProbeOutcome) -> None:
        """记下一条实测结论（只由探测路由调用；同身份覆盖 = 重新检测）。"""
        self._probes[identity] = outcome

    def probe_outcome(self, identity: str) -> ProbeOutcome | None:
        """查台账：没探过（或配置已变、身份换了）→ None，视图退回"配置齐缺"的缺省判定。"""
        return self._probes.get(identity)

    # -- 播种 ------------------------------------------------------------------

    def seed_once(self) -> int:
        """一次性播种默认行（flag 之后永不复活被删行）。

        本地实现行必有；默认引用仅在对应后端已存在时创建（嵌入/重排 → `siliconflow`
        后端——对话后端的凭据可直接被嵌入/重排引用，模型名回落到能力默认）。OCR 默认
        无云端引用：OCR.space 账号需显式在模型页建凭据行后再引用（隐私红线，绝不默认）。
        """
        flag = self._conn.execute(
            "SELECT value FROM kernel_meta WHERE key = ?", (self.SEED_FLAG,)
        ).fetchone()
        has_rows = (
            self._conn.execute("SELECT 1 FROM service_endpoint LIMIT 1").fetchone() is not None
        )
        if flag is not None and has_rows:
            return 0
        # flag 在但表全空 = 表曾被整体重建（迁移）而 flag 未清 —— 自愈重播。
        # builtin 行不可删，合法状态下表永不为空，所以这个分支不会误伤操作员。
        ms = ModelSettingsService(self._conn)
        backends = {str(b["name"]) for b in ms.list_backends(user_id=self._owner)}
        # 语义嵌入/重排**云端先行**（与上面规则 2「语义嵌入云端优先」一致）：`sort_order`
        # 由下面的计数器按追加顺序现数，云端行必须排在本地内置行**之前**才会被
        # `make_embedder` 的链首返回选中 —— 曾经反过来播种（hash 先行），结果配了 key
        # 的操作员仍拿到 HashEmbedder，与声明策略相反（见学习材料 study/04 §1 的取证）。
        # OCR 保持本地优先：图片外发第三方是隐私红线，云端 OCR 绝不默认。
        defaults: list[tuple[str, str, str, str | None, int]] = [
            ("ocr", "rapidocr", "local", None, 1),
            ("embedding", "hash", "local", None, 1),
            ("rerank", "off", "local", None, 1),
        ]
        cloud_first: list[tuple[str, str, str, str | None, int]] = []
        if "siliconflow" in backends:
            cloud_first.append(("embedding", "siliconflow", "cloud", "siliconflow", 0))
            cloud_first.append(("rerank", "siliconflow", "cloud", "siliconflow", 0))
        defaults_by_cat: dict[str, list[tuple[str, str, str, str | None, int]]] = {}
        for row in defaults:
            defaults_by_cat.setdefault(row[0], []).append(row)
        for row in cloud_first:
            defaults_by_cat[row[0]].insert(0, row)
        ordered: list[tuple[str, str, str, str | None, int]] = []
        for rows in defaults_by_cat.values():
            ordered.extend(rows)
        counters: dict[str, int] = {}
        for cat, eid, kind, ref, builtin in ordered:
            order = counters.get(cat, 0)
            counters[cat] = order + 1
            self._conn.execute(
                "INSERT OR IGNORE INTO service_endpoint "
                "(category, id, kind, ref_backend, enabled, sort_order, builtin) "
                "VALUES (?, ?, ?, ?, 1, ?, ?)",
                (cat, eid, kind, ref, order, builtin),
            )
        self._conn.execute(
            "INSERT OR IGNORE INTO kernel_meta (key, value) VALUES (?, ?)",
            (self.SEED_FLAG, "1"),
        )
        self._conn.commit()
        return len(ordered)

    # -- 读 --------------------------------------------------------------------

    def _backend_map(self) -> dict[str, dict[str, Any]]:
        # raw_backends 含 api_key 明文：进程内解析引用行凭据用，绝不进 API 响应
        # （对外形状仍由 list_backends/to_api 的掩码纪律保证）。
        # 按本机主人取：一个嵌入端点的引用行解析到别人那一组时，它取到的应当是"没有这个
        # 后端"（呈现为失效），而不是替这台机器花别人的 key。
        return {
            str(b["name"]): b
            for b in ModelSettingsService(self._conn).raw_backends(user_id=self._owner)
        }

    def _resolved(self, key: str) -> list[EndpointConfig]:
        """行 + 引用解析 → EndpointConfig 列表（按优先级序，含失效引用的可见态）。"""
        rows = self._conn.execute(
            "SELECT category, id, kind, ref_backend, enabled, builtin "
            "FROM service_endpoint WHERE category = ? ORDER BY sort_order, id",
            (key,),
        ).fetchall()
        backends = self._backend_map()
        out: list[EndpointConfig] = []
        for r in rows:
            eid = str(r["id"])
            if str(r["kind"]) == "local":
                out.append(
                    EndpointConfig(
                        id=eid,
                        label=eid,
                        kind="local",
                        base_url=None,
                        api_key=None,
                        model=None,
                        enabled=bool(r["enabled"]),
                        builtin=bool(r["builtin"]),
                    )
                )
                continue
            ref = r["ref_backend"] and str(r["ref_backend"])
            b = backends.get(ref or "")
            if b is None:
                out.append(
                    EndpointConfig(
                        id=eid,
                        label=f"{eid}（引用已失效）",
                        kind="cloud",
                        base_url=None,
                        api_key=None,
                        model=None,
                        enabled=bool(r["enabled"]),
                        builtin=False,
                        ref_backend=ref,
                        stale=True,
                    )
                )
                continue
            is_local = client_style(str(b.get("provider", ""))) == "native"
            default_model = _CAPABILITY_DEFAULT_MODEL.get(key)
            # 模型名解析（用户 2026-09-17："一个名字不能干两件事？"）：
            #   * 后端用途（**派生自引用行的 usage 值，拆层④ 后它不再是列**）与服务类别一致
            #     → 用后端模型名；
            #   * 类别有能力默认模型（embedding/rerank 要专用模型）→ 只借凭据，回落默认；
            #   * 类别**没有**能力默认（ocr 走视觉 LLM，用的就是后端自己的多模态模型）
            #     → 用后端模型名。这样一个对话后端可同时服务对话与视觉 OCR，无需重复建行。
            model = (
                str(b["model"])
                if (str(b.get("usage", "chat")) == key or default_model is None) and b.get("model")
                else default_model
            )
            out.append(
                EndpointConfig(
                    id=eid,
                    label=f"{b['name']} · {b['model']}",
                    kind="local" if is_local else "cloud",
                    base_url=b.get("base_url"),
                    api_key=str(b["api_key"]) if b.get("api_key") else None,
                    model=model,
                    enabled=bool(r["enabled"]),
                    builtin=False,
                    ref_backend=ref,
                )
            )
        return out

    def rows(self, key: str) -> list[EndpointConfig]:
        """该类服务的全部端点（含停用与失效引用），按优先级序。"""
        return self._resolved(key)

    def ordered_candidates(self, key: str) -> list[EndpointConfig]:
        """仅启用的端点，按优先级序（OCR 调用点与工厂 order 参数直接消费）。"""
        return [e for e in self._resolved(key) if e.enabled]

    def endpoint_map(self, key: str) -> dict[str, EndpointConfig]:
        """启用端点 id → 配置快照（工厂按 id 取连接配置实例化客户端）。"""
        return {e.id: e for e in self.ordered_candidates(key)}

    # -- 写 --------------------------------------------------------------------

    def _require_category(self, key: str) -> None:
        if key not in _CATEGORY_KEYS:
            # 具名异常（而不是裸 KeyError）：调用方据此回 404 —— "类别不存在"是找不到
            # 资源，不是"参数格式不对"。文案只在抛出点写一次，路由不再各拼一遍。
            raise ServiceCategoryNotFound(f"未知服务类别：{key!r}")

    def _has_row(self, key: str, eid: str) -> bool:
        return (
            self._conn.execute(
                "SELECT 1 FROM service_endpoint WHERE category = ? AND id = ?", (key, eid)
            ).fetchone()
            is not None
        )

    def add(self, key: str, *, ref_backend: str) -> None:
        """新增一条引用（从模型页已配置的后端中选择；每类服务内一后端至多一条）。"""
        self._require_category(key)
        ref = (ref_backend or "").strip()
        if not ref:
            raise ValueError("必须选择模型页里已配置的模型。")
        backends = self._backend_map()
        if ref not in backends:
            raise ValueError(f"模型 {ref!r} 不在模型页配置里 —— 请先在「模型」页新增。")
        if self._has_row(key, ref):
            raise ValueError(f"模型 {ref!r} 已经在这个顺序里了。")
        order = (
            max(
                (
                    int(r["sort_order"])
                    for r in self._conn.execute(
                        "SELECT sort_order FROM service_endpoint WHERE category = ?", (key,)
                    ).fetchall()
                ),
                default=-1,
            )
            + 1
        )
        self._conn.execute(
            "INSERT INTO service_endpoint "
            "(category, id, kind, ref_backend, enabled, sort_order, builtin) "
            "VALUES (?, ?, 'cloud', ?, 1, ?, 0)",
            (key, ref, ref, order),
        )
        self._conn.commit()

    def patch(self, key: str, eid: str, *, enabled: bool | None = None) -> None:
        """启停一行。配置的编辑在模型页 —— 本表只管「参与与否」。

        停用不允许停掉该类服务最后一个启用行（至少保留一个可用实现）。
        """
        self._require_category(key)
        if not self._has_row(key, eid):
            raise ServiceEndpointNotFound(f"服务 {key} 下不存在端点 {eid!r}。")
        if enabled is not None:
            if not enabled:
                remaining = [
                    r
                    for r in self._conn.execute(
                        "SELECT id FROM service_endpoint "
                        "WHERE category = ? AND enabled = 1 AND id != ?",
                        (key, eid),
                    ).fetchall()
                ]
                if not remaining:
                    raise ValueError(f"服务 {key} 至少保留一个启用的端点。")
                self._conn.execute(
                    "UPDATE service_endpoint SET enabled = 0, updated_at = CURRENT_TIMESTAMP "
                    "WHERE category = ? AND id = ?",
                    (key, eid),
                )
            else:
                self._conn.execute(
                    "UPDATE service_endpoint SET enabled = 1, updated_at = CURRENT_TIMESTAMP "
                    "WHERE category = ? AND id = ?",
                    (key, eid),
                )
        self._conn.commit()

    def delete(self, key: str, eid: str) -> None:
        """移除一行。引用行只删**引用**——模型页配置不受影响；本地实现行不可删。"""
        self._require_category(key)
        row = self._conn.execute(
            "SELECT builtin FROM service_endpoint WHERE category = ? AND id = ?", (key, eid)
        ).fetchone()
        if row is None:
            raise ServiceEndpointNotFound(f"服务 {key} 下不存在端点 {eid!r}。")
        if bool(row["builtin"]):
            raise ValueError(f"端点 {eid!r} 是内置本地实现，不可删除（可停用）。")
        self._conn.execute("DELETE FROM service_endpoint WHERE category = ? AND id = ?", (key, eid))
        self._conn.commit()

    def reorder(self, key: str, order: list[str]) -> None:
        """全量写优先级：`order` 必须是该类服务全部行 id 的一个排列（大声拒绝部分序）。"""
        self._require_category(key)
        existing = [
            str(r["id"])
            for r in self._conn.execute(
                "SELECT id FROM service_endpoint WHERE category = ? ORDER BY sort_order, id", (key,)
            ).fetchall()
        ]
        if sorted(order) != sorted(existing):
            raise ValueError("优先级序列必须包含该服务的全部端点（且不重复）。")
        for i, eid in enumerate(order):
            self._conn.execute(
                "UPDATE service_endpoint SET sort_order = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE category = ? AND id = ?",
                (i, key, eid),
            )
        self._conn.commit()


# ---------------------------------------------------------------- 可用性检测


def check_availability(candidate_id: str, settings: Settings) -> tuple[bool, str]:
    """本地实现的廉价静态检测：只看配置齐缺与本地文件探活，**绝不发网络请求**。

    云端引用行的可用性只取决于被引用后端是否配了 key（`endpoint_available`）。
    """
    if candidate_id == "rapidocr":
        # 判定只有一份：问运行时那个后端"你跑得起来吗"。从前这里自己看 `.venv-ocr` 在不在，
        # 于是装机版明明带着随包 worker，服务页却报"未找到独立 OCR 解释器"（两处口径那一族）。
        from rolecard_agent.base.paths import default_ocr_python
        from rolecard_agent.rag.ocr import LocalRapidOcrBackend

        backend = LocalRapidOcrBackend(exe=settings.ocr_python or default_ocr_python())
        return backend.available(), backend.readiness()
    if candidate_id in {"hash", "off"}:
        return True, "始终可用"
    return False, f"未知本地实现 {candidate_id!r}"


def endpoint_available(e: EndpointConfig, settings: Settings) -> tuple[bool, str]:
    """端点的可用性：失效引用 > 云端 key 齐缺 > 本地探活。

    本地引用行分两种，探测必须与 `select_ocr_backend` 的选择语义**同一份判定**
    （原语在 `base/probes.py`，`core/probes.py` 只是再导出）——此前探测不认识视觉模型引用行，
    UI 显示"未知本地实现/不可用"而选择器实际会去试，服务页状态自相矛盾（用户 2026-09-17 反馈）：
      * 带模型的视觉引用行（usage=ocr 的后端引用，如 qwen3-vl）→ 探 Ollama /api/tags
        （3s 网络探测；服务页行数个位数，代价可接受）；
      * 纯本地实现（rapidocr/hash/off）→ 维持廉价静态探活。
    """
    if e.stale:
        return False, "引用的模型已在模型页删除 —— 请移除本行或重新选一个"
    if e.kind == "cloud":
        return bool(e.api_key), (
            "已配置 API Key" if e.api_key else "这个模型的厂商还没有 API Key（去模型页填）"
        )
    if e.model:
        from rolecard_agent.core.telemetry.probes import vision_model_ready

        if vision_model_ready(e.base_url, e.model):
            return True, f"就绪：本地视觉模型 {e.model}"
        return False, f"本地视觉模型不可达或未加载（{e.model}，确认 Ollama 在跑）"
    return check_availability(e.id, settings)


def service_status_view(
    svc: ServiceEndpointService,
    ms: ModelSettingsService,
    settings: Settings,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """「服务」页签的状态视图（每类服务：端点引用、优先级、启停、可用性、当前生效项）。

    生效项 = 优先级第 1 位的**可用**端；第 1 位不可用则顺延到下一个可用者（降级发生在这里，
    并以 degraded_from 留痕）。模型推理类仍只读展示（编辑在「模型」页签）。

    归属切分（多租户 B1b，方案 A）：**能力三类（ocr/embedding/rerank）是本机主人的** ——
    这一节说的是"这台机器现在用什么跑"，引用行解析到别人名下的组时，正确答案是"取不到凭据"
    （呈现为失效），不是花他的 key。**模型推理那一节（chat 引用序列）跟着请求的主人走**：
    默认/回退链花谁的 key 由谁定，所以 B 打开服务页看到的是 B 的序列。`user_id` 缺省 =
    本机主人（单身份与旧调用点行为不变）。

    两件服务都是**注入**进来的（`R102-09`）：从前这里每次调用现建一个
    `ServiceEndpointService`（并用 `resolve_instance_identity(settings)` 现推主人），而调用方
    把 `ctx` 传进来时手上已经有装配期那一份 —— 同一张表两条并行获取路径，新加状态时只会
    有一条看见。视图现在只读注入的那一份。
    """
    owner = svc.owner
    out: list[dict[str, Any]] = []
    for cat in SERVICE_CATEGORIES:
        all_rows = svc.rows(cat.key)
        enabled = [e for e in all_rows if e.enabled]
        # 位置用**身份**而不是相等性：`EndpointConfig` 是 frozen dataclass，默认 `eq=True`，
        # 两个字段完全相同的行（同一后端被两类服务引用、标签一致）在 `list.index()` 下
        # 会被判为同一个 —— 排序号会串（审查报告 L2）。
        order_of = {id(e): i for i, e in enumerate(enabled)}
        items: list[dict[str, Any]] = []
        # 可用性按**行身份**算一次、复用两次（状态行 + 生效判定）：探活对不可达的
        # Ollama 每次要等满 3s 网络超时，重复探测等于把页面等待时间翻倍
        # （用户 2026-09-18：服务页签加载要等一会）。
        available_by_id: dict[int, bool] = {}
        for e in all_rows:
            available, reason = endpoint_available(e, settings)
            # 有 key 的云端行：**实测结论压过配置推断**（台账只由 POST /probe 写 ——
            # 这里零外发）。没探过（None）保持上面的配置缺省；换 key/端点/模型会换
            # 身份键，旧结论自然作废回到缺省（key 指纹见 probe_identity）。
            if e.kind == "cloud" and e.api_key:
                outcome = svc.probe_outcome(
                    probe_identity(
                        category=cat.key,
                        row_id=e.id,
                        base_url=e.base_url,
                        model=e.model,
                        api_key=e.api_key,
                    )
                )
                if outcome is not None:
                    available, reason = outcome.ok, outcome.reason
            available_by_id[id(e)] = available
            item = e.to_api()
            item["available"] = available
            item["reason"] = reason
            item["order"] = order_of.get(id(e)) if e.enabled else None
            items.append(item)
        effective: EndpointConfig | None = None
        for e in enabled:
            if available_by_id[id(e)]:
                effective = e
                break
        fallback_from: str | None = None
        if enabled and effective is not None and effective.id != enabled[0].id:
            fallback_from = enabled[0].id
        out.append(
            {
                "key": cat.key,
                "title": cat.title,
                "hint": cat.hint,
                "effective": effective.id if effective else None,
                "effective_kind": effective.kind if effective else None,
                "degraded_from": fallback_from,
                "readonly": False,
                "candidates": items,
            }
        )

    # 模型推理：这一节的序列**就是**"哪些模型用于对话"的事实面（拆层后 usage 列已删）——
    # 第 1 位 = 对话默认，其后 = 回退顺序（运行时截到 MAX_FALLBACKS 级）。候选来自 chat
    # 引用行，不是某个列的取值；加入/移出也在这一节做（`order_only` 只表示"这里不编辑
    # key/base_url/模型名"，那仍然是模型页的事）。
    # 与上面三类能力不同，这一节**跟请求的主人走**（多租户 B1b，方案 A）：默认/回退链花
    # 谁的 key 由谁定。能力三类是本机主人的（设备级），模型推理不是 —— 两个身份各配自己的
    # 对话序列时，各看各的，换人打开服务页不会看到别人的默认。
    user = user_id or owner
    backends = ms.list_backends(user_id=user)
    default = ms.default_backend(user_id=user) or settings.model_default
    fallbacks = ms.list_fallbacks(user_id=user) or []
    chat_rows = [row for row in backends if str(row.get("usage", "chat")) == "chat"]
    ordered_names = [default, *fallbacks]
    ordered_names = [n for n in ordered_names if n] + [
        str(row["name"]) for row in chat_rows if str(row["name"]) not in ordered_names
    ]
    by_name = {str(row["name"]): row for row in chat_rows}
    model_items: list[dict[str, Any]] = []
    for name in ordered_names:
        row = by_name.get(name)
        if row is None:  # 回退链引用了已删除的后端 —— 不展示，保存时也会被校验拦下
            continue
        # provider 是供应商 id；native 风格 = 本地 Ollama（不外发），openai 兼容 = 云端。
        is_local = client_style(str(row.get("provider", ""))) == "native"
        row_model = str(row.get("model", ""))
        if is_local:
            # 与 OCR 类别**同一份实时探活**（core.probes，带 10s TTL 缓存）：此前这里
            # 是"配置存在即可用"，于是 Ollama 没跑时 OCR 说"不可用"、模型推理说"可用"，
            # 同一页两个结论，用户没法判断到底能不能用（用户 2026-09-18）。
            # 探的是"模型在位"（/api/tags，不发推理请求）；推理健康仍以「深度检测」为准。
            ready = vision_model_ready(
                str(row["base_url"]) if row.get("base_url") else None, row_model
            )
            available, reason = (
                (True, f"就绪：本地模型 {row_model}")
                if ready
                else (False, f"本地模型不可达或未加载（{row_model}，确认 Ollama 在跑）")
            )
        else:
            # 云端**刻意不在这里发请求**（探活会消耗第三方配额）；配置齐缺即状态。
            available, reason = bool(row.get("has_key")), "已配置 key"
            # 实测结论压过配置推断（读台账，仍零外发）：欠费的 key 拿"已配置"冒充可用
            # 正是 2026-11-08 的现场。身份里的 key 指纹要**真 key**——按组取
            # （只在进程内用，见 group_for），与探测路由同一把，指纹才对得上。
            if available and row.get("provider_id"):
                group = ms.group_for(user_id=user, group_id=str(row["provider_id"]))
                raw_key = str((group or {}).get("api_key") or "")
                if raw_key:
                    outcome = svc.probe_outcome(
                        probe_identity(
                            category="chat",
                            row_id=str(row["name"]),
                            base_url=str(row.get("base_url") or ""),
                            model=row_model,
                            api_key=raw_key,
                        )
                    )
                    if outcome is not None:
                        available, reason = outcome.ok, outcome.reason
        model_items.append(
            {
                "id": row["name"],
                "label": f"{row['name']} · {row['model']}",
                "kind": "local" if is_local else "cloud",
                "available": available,
                "reason": reason,
                "enabled": True,
                "builtin": False,
                "key_masked": row.get("key_masked"),
                "base_url": row.get("base_url"),
                "model": row.get("model"),
            }
        )
    # 生效项与降级留痕（ENGI-36 A）：此前 `models` 这一类**永远显示 `effective=配置的默认、
    # degraded_from=None`**，而同页的 OCR/嵌入/重排三类都会算"默认不可用就顺延到下一个可用者"
    # 并留痕。用户 10-08 卸掉 Ollama 后的现场正是这个盲区：默认（本地档）不可达、运行时其实
    # 由云端答话，服务页却报"一切正常" —— 对话内容悄悄出了机器，三处界面（聊天页/服务页/SSE）
    # 没有任何信号。现在与那三类同判据：
    #   * 生效项 = 全局默认可用则默认，否则顺延到**回退链里第一个可用者**；
    #   * 链走 `settings.resolve_fallbacks`（与运行时 `build_model` 同一份、同一策略 ——
    #     `local_only` 时本地默认挂了**不会**顺延到云端，那正是 C 要的效果，此处如实显示
    #     "无生效项"而不是假装降级到云）；
    #   * 只有"默认在场但不可用、且真的换成了别的可用后端"才算降级（没换 = 失败，不虚报）。
    avail_by_name = {str(it["id"]): bool(it["available"]) for it in model_items}
    serve_chain = [default, *settings.resolve_fallbacks(default)]
    effective_name: str | None = next(
        (nm for nm in serve_chain if nm in by_name and avail_by_name.get(nm, False)), None
    )
    models_degraded_from = (
        default
        if default in by_name and not avail_by_name.get(default, False) and effective_name
        else None
    )
    eff_backend = by_name.get(effective_name) if effective_name else None
    models_effective_kind = (
        "local"
        if eff_backend and client_style(str(eff_backend.get("provider", ""))) == "native"
        else ("cloud" if eff_backend else None)
    )
    out.append(
        {
            "key": "models",
            "title": "模型推理（对话与抽取）",
            "hint": "第 1 位 = 对话默认，其后依次回退（仅建流阶段失败会回退，最多 2 级）。"
            "这里的序列就是「哪些模型用于对话」；key/端点/模型名仍在「模型」页签。",
            "effective": effective_name,
            "effective_kind": models_effective_kind,
            "degraded_from": models_degraded_from,
            # 「默认」徽标要钉的是**配置里的第 1 位**（操作员把谁排在最前），不是"现在谁在服务"：
            # 本地默认挂了、运行时由云端兜底时，effective 会变成那台云，但「默认」不该跟着漂走
            # （否则用户看不出"其实该用 local、现在在凑合"）。所以单独给一个稳定字段，
            # 前端徽标读它、降级横幅读 effective —— 两个语义各自一个来源，不再共用一个字段。
            "default_backend": default if default in by_name else None,
            "readonly": False,
            "order_only": True,
            "candidates": model_items,
        }
    )
    return {"services": out}
