"""切块与向量化 / 重排模型实现（`rag` 模块）：脱离 Chroma 存储与检索编排。

由 `retriever.py` 兼容重导出；新代码可直接从本模块导入这些实现。
"""

from __future__ import annotations

import contextlib
import hashlib
import re
from collections.abc import Sequence
from typing import Any, cast

from rolecard_agent.config import Settings

_CHUNK_SIZE = 500
_CHUNK_OVERLAP = 80


def chunk_text(text: str, *, size: int = _CHUNK_SIZE, overlap: int = _CHUNK_OVERLAP) -> list[str]:
    """按段落优先、长度兜底切块。空段落丢弃；重叠保证跨块语义不断裂。"""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if not paragraphs:
        return []
    chunks: list[str] = []
    buf = ""
    for para in paragraphs:
        if len(para) > size:  # 超长段落硬切（带重叠）
            # 先把手上攒着的 buf 落成块再切：从前这里直接 `buf = ""`，把此前所有
            # 未成块的小段落**整缓冲丢弃**（docstring 宣称"按段落优先、长度兜底"，
            # 实测 'A\n\nB\n\n<600字段>' ⇒ A/B 双双不进索引，检索永远查不到它们，
            # 且没有任何声音。2026-10-30 引擎审计 #1，真数据丢失级）。
            if buf.strip():
                chunks.append(buf)
            buf = ""
            for i in range(0, len(para), size - overlap):
                chunks.append(para[i : i + size])
            continue
        if buf and len(buf) + len(para) + 2 > size:
            chunks.append(buf)
            buf = para
        else:
            buf = f"{buf}\n\n{para}" if buf else para
    if buf.strip():
        chunks.append(buf)
    return chunks


# ---------------------------------------------------------------- embedders


class Embedder:
    """Common interface: batch text -> vectors. Never raises for empty input."""

    name: str = "base"

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return self._embed_batch(texts)

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:  # pragma: no cover
        raise NotImplementedError


class HashEmbedder(Embedder):
    """确定性哈希向量：离线、零依赖、可复现 —— 质量有限，仅供测试与链路跑通。

    64 维字符 3-gram 词袋哈希。它的存在让"没配任何云 key 的干净环境"也能跑通
    RAG 全链路并测试之；真实检索质量请用 siliconflow（bge-m3）。
    """

    name = "hash"
    DIM = 64

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.DIM
            cleaned = re.sub(r"\s+", "", text)
            for i in range(max(0, len(cleaned) - 2)):
                gram = cleaned[i : i + 3]
                h = int(hashlib.md5(gram.encode("utf-8")).hexdigest()[:8], 16)
                vec[h % self.DIM] += 1.0
            norm = sum(v * v for v in vec) ** 0.5 or 1.0
            out.append([v / norm for v in vec])
        return out


class ChromaDefaultEmbedder(Embedder):
    """chromadb 自带 ONNX MiniLM：离线可用；首次使用会下载模型文件；中文效果一般。"""

    name = "chroma_default"

    def __init__(self) -> None:
        from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2

        self._fn = ONNXMiniLM_L6_V2()

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [list(map(float, v)) for v in self._fn(texts)]


class EmbedError(RuntimeError):
    """嵌入请求失败（分批重试之后仍然失败）。携带可读原因，由接入层翻译成 500。"""


# 单次嵌入请求的条数上限与重试次数（审查报告 M5）。
# 为什么必须分批：一篇长报告的 chunk 数可以上百，一次 POST 全部文本会顶到 httpx 超时，
# 结果是"整个上传以解析失败告终"，而失败原因与文档质量毫无关系。
_EMBED_BATCH = 64
_EMBED_RETRIES = 2

#: 入库（chroma `upsert`）的单批分块数 —— 与 `_EMBED_BATCH` 是**两个数**：64 管的是云端
#: 一次 POST 的条数上限（网络形状），这里管的是 chroma 单包大小。取值来自实测扫描
#: （2000 分块、假 1024 维嵌入器，**只计 upsert 那一程**：`scripts/forensics/`
#: 曾以临时脚本扫过 64/128/256/512/1024/整发）：
#:   64 → 7.0s / 峰值 2.3MB；256 → 4.5s / 9.2MB；整发 → 3.6s / 71.8MB。
#: 全路读数（含嵌入程）：256 时 index() 一趟墙钟 6.8s、Python 峰值 19.2MB
#: （`probe_rag_index_memory.py` 两份 JSON 留档）。256 是"墙钟比整发贵 ~1s、
#: 驻留降到 1/4"的拐点；拿 64 去 upsert 只是把 chroma 调用数涨回 32，多花的 2.5s
#: 全是它的固定开销。两个数各钉各的事，别合并。
_UPSERT_BATCH = 256


class SiliconFlowEmbedder(Embedder):
    """BAAI/bge-m3 via SiliconFlow 的 OpenAI 兼容 /embeddings 端点（中文效果好）。"""

    name = "siliconflow"

    def __init__(self, *, api_key: str, base_url: str, model: str = "BAAI/bge-m3") -> None:
        import httpx

        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=30.0,
            # 带凭据的外发请求不许经手系统代理（口径同 `base/outbound` 的 trust_env=False）：
            # 系统代理会把 Bearer 明文转给一个我们没选过的中间人。
            trust_env=False,
        )
        self._model = model

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        """分批 + 有限重试。任一批失败即整体失败（宁可不入库，也不要半份索引）。"""
        out: list[list[float]] = []
        for start in range(0, len(texts), _EMBED_BATCH):
            out.extend(self._embed_chunk(texts[start : start + _EMBED_BATCH]))
        return out

    def _embed_chunk(self, texts: list[str]) -> list[list[float]]:
        import time

        last: Exception | None = None
        for attempt in range(_EMBED_RETRIES + 1):
            try:
                res = self._client.post("/embeddings", json={"model": self._model, "input": texts})
                res.raise_for_status()
                payload = res.json()
                data = payload["data"]
                # 按响应自带的 index 落位（审计 #3 顺带项）：从前按数组顺序取，
                # provider 乱序返回时向量会配错分块 —— 半份静默错索引比不入库更坏。
                # 全部条目都带合法 index 才按 index 排；缺 index 的响应退回数组序
                # （老行为 —— 部分兼容实现不发 index，按序是唯一信号）。
                if len(data) == len(texts) and all(
                    isinstance(item.get("index"), int) and 0 <= int(item["index"]) < len(texts)
                    for item in data
                ):
                    placed: list[list[float] | None] = [None] * len(texts)
                    for item in data:
                        placed[int(item["index"])] = item["embedding"]
                    if any(vec is None for vec in placed):
                        raise RuntimeError("嵌入响应 index 有重复/缺位")
                    return [cast("list[float]", vec) for vec in placed]
                if len(data) != len(texts):
                    raise RuntimeError(f"嵌入响应条数不符：{len(data)} 条 / 期望 {len(texts)} 条")
                return [item["embedding"] for item in data]
            except Exception as exc:  # noqa: BLE001 - 网络/HTTP/解析失败一视同仁地重试
                last = exc
                if attempt < _EMBED_RETRIES:
                    time.sleep(0.5 * (2**attempt))
        raise EmbedError(
            f"嵌入请求失败（{len(texts)} 条文本，重试 {_EMBED_RETRIES} 次后仍失败）：{last}"
        )

    def close(self) -> None:
        """M1：释放 httpx.Client 连接（rebuild 旧实例此前从不关闭，累积 fd/连接泄漏）。"""
        with contextlib.suppress(Exception):
            self._client.close()


def make_embedder(
    settings: Settings,
    *,
    order: Sequence[str],
    endpoints: Any,
) -> Embedder:
    """按「服务」页签的端点序构建嵌入器 —— **运行期唯一事实面**（架构审计报告 P1-5）。

    `order` + `endpoints`（core/models/services.py 的端点行）按序取第一个可用者：`hash` 恒可用；
    云端行按**行内** base_url/api_key/model 实例化（多云端实例各用各的 key），行内未填
    base_url 时回落 `Settings.siliconflow_base_url`。

    为什么不再有"按 `Settings.embedding_backend` 选型"的第二条路径：`seed_once()` 恒为每类
    服务播种一条启用的内置行 ⇒ **走装配根的进程**里 `order` 永不为空，那条 env 路径
    从不执行，但 `RAG_EMBEDDING` 仍出现在 .env.example 与运行环境页的"可改"清单里 —— 一个改了不生效
    的开关比没有开关更糟（同一件事在 §3 里被记为"死开关 + 重复事实面"）。
    没有可用端点时大声失败，而不是静默降级成质量很差的检索。

    ⚠️ 上面那句"永不为空"只覆盖**装配根之内**。`storage.db.bootstrap()` 不播这些行，
    播种是 `core/bootstrap.py` 的 Runtime 干的 —— 所以任何自己 `connect + bootstrap` 的脚本
    （评测环、演示数据）必须自己补一句 `ServiceEndpointService(conn).seed_once()`，
    否则这里就是空 `order` 直接抛。09-26 那次评测环跑不起来正是这个原因，
    守卫在 `tests/unit/test_eval_ring.py`（不调模型，进 fast 门禁）。
    """
    for cid in order:
        if cid == "hash":
            return HashEmbedder()
        if cid == "chroma_default":
            return ChromaDefaultEmbedder()
        cfg = endpoints.get(cid)
        if cfg is not None and cfg.api_key:
            return SiliconFlowEmbedder(
                api_key=cfg.api_key,
                base_url=cfg.base_url or settings.siliconflow_base_url,
                model=cfg.model or "BAAI/bge-m3",
            )
    raise RuntimeError(
        "服务策略里没有可用的嵌入端点（云端行需在模型页配置 API Key，或保留 hash 内置行）。"
    )


class SiliconFlowReranker:
    """BAAI/bge-reranker-v2-m3 via SiliconFlow 的 /rerank 端点（非 OpenAI 兼容格式）。

    失败语义：调用失败**不抛出**——返回 None 让调用方回退到向量序，同时留痕。
    重排是质量增强，不能变成可用性故障。
    """

    name = "siliconflow"

    def __init__(
        self, *, api_key: str, base_url: str, model: str = "BAAI/bge-reranker-v2-m3"
    ) -> None:
        import httpx

        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=30.0,
            # 带凭据的外发请求不许经手系统代理（口径同 `base/outbound` 的 trust_env=False）。
            trust_env=False,
        )
        self._model = model

    def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]] | None:
        """返回 [(原索引, 相关性分数)] 按分数降序；失败返回 None（调用方回退向量序）。

        **`results` 缺失或为空按"失败"处理，不按"零条相关"**：那几乎总是响应形状漂移
        （网关改写、服务端版本变更），而调用方拿到一个**空列表**会当成"精排后一条都不剩"
        —— 检索从此**静默查无结果**。补错误路径用例时探针实测过这个落差：同一个库、同一个
        查询，不挂重排器命中 2 条，挂上"200 但无 results"这一个命中 0 条。按本类契约
        （"重排是质量增强，不能变成可用性故障"）这条路只能是降级。
        """
        try:
            res = self._client.post(
                "/rerank",
                json={"model": self._model, "query": query, "documents": documents},
            )
            res.raise_for_status()
            results = res.json().get("results") or []
            if not results:
                return None
            pairs = [(int(r["index"]), float(r["relevance_score"])) for r in results]
            # index 是网关原样回传的字段 —— 形状漂移（越界/负数）时调用侧
            # `hits[i]` 会直接 IndexError 把整轮检索炸成 500，而本类的契约是
            # "重排失败不抛出、回退向量序"（2026-10-30 引擎审计 #3）。
            if any(i < 0 for i, _ in pairs):
                return None
            return pairs
        except Exception:  # noqa: BLE001 - 重排失败 = 降级，不是故障
            return None

    def close(self) -> None:
        """M1：释放 httpx.Client 连接。"""
        with contextlib.suppress(Exception):
            self._client.close()


def make_reranker(
    settings: Settings,
    *,
    order: Sequence[str],
    endpoints: Any,
) -> SiliconFlowReranker | None:
    """按「服务」页签的端点序构建重排器；返回 None = 用向量序（架构审计报告 P1-5 收口）。

    `off` 行即关闭（返回 None）；云端行按**行内** key/base_url/model 实例化，没配 key 的行
    跳过（重排是质量增强，缺 key 不是故障，所以这里不像嵌入器那样大声失败）。
    选型路径与 `make_embedder` 同一条：端点行是唯一事实面，`Settings.rag_rerank` 那个
    生产上从不执行的 env 分支已删除。
    """
    for cid in order:
        if cid == "off":
            return None
        cfg = endpoints.get(cid)
        if cfg is not None and cfg.api_key:
            return SiliconFlowReranker(
                api_key=cfg.api_key,
                base_url=cfg.base_url or settings.siliconflow_base_url,
                model=cfg.model or "BAAI/bge-reranker-v2-m3",
            )
    return None
