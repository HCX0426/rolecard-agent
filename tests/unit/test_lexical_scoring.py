"""词法降级检索的打分公式与归一化（`rag/_lexical_scoring.py`）单测。

这层原先零覆盖：`test_rag.py` 只端到端跑 `KnowledgeBase`，从没断言过 idf 一行。
打分公式的**数学约定**（idf 平滑方向、tf 次线性、零分不贡献）在这里钉住 —— 谁把它
改回线性 tf 或经典 `log(N/df)`，这几条会先红。

纯函数部分零 IO、零 chromadb；端到端那条用内存假集合驱动 `_search_lexical`，
只验"抽函数前后 `Hit` 列表形状不变"，不碰真 chroma。
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest

from rolecard_agent.rag._lexical_scoring import normalize_distances, score_terms
from rolecard_agent.rag.retriever import EmbedError, HashEmbedder, Hit, KnowledgeBase

# -- score_terms：idf 方向 --------------------------------------------------------------


def test_rarer_term_scores_higher() -> None:
    """同一个 term，`df` 越大分数越低 —— 词越常见越不区分。

    idf 单调递减是这套公式的**排序意义所在**：`_lex_terms` 的滑窗会产出大量噪音词，
    压住它们的唯一机制就是"文档频率高 ⇒ 权重近零"。
    """
    rare = score_terms("胆囊结石随访", {"结石": 1}, 100)
    common = score_terms("胆囊结石随访", {"结石": 50}, 100)
    assert rare > common > 0


def test_idf_stays_positive_when_term_is_everywhere() -> None:
    """`df == N`（每篇都有）时 idf 仍为正：`log(1 + x)` 那层套壳的意义。

    经典 `log(N/df)` 在这里恰好归零甚至变负，会把分数往回拽。
    """
    assert score_terms("结石", {"结石": 10}, 10) > 0


# -- score_terms：多词相加与 tf ---------------------------------------------------------


def test_two_matching_terms_outscore_one() -> None:
    df = {"结石": 3, "随访": 5}
    both = score_terms("胆囊结石定期随访", df, 100)
    one = score_terms("胆囊结石定期复查", df, 100)
    assert both > one > 0


def test_term_frequency_is_sublinear() -> None:
    """`tf=2` 的分数小于 `tf=1` 的两倍 —— `1 + log(tf)` 的次线性。

    线性 tf 会让长文档靠堆词频无条件霸榜；这条断言是"别改回线性"的哨兵。
    """
    df = {"结石": 2}
    tf1 = score_terms("结石", df, 50)
    tf2 = score_terms("结石结石", df, 50)
    tf3 = score_terms("结石结石结石", df, 50)
    assert tf1 < tf2 < 2 * tf1
    assert tf3 < 3 * tf1
    # 精确形式也钉住，避免"只是碰巧小于两倍"的巧合通过。
    idf = math.log(1.0 + (50 - 2 + 0.5) / (2 + 0.5))
    assert tf2 == pytest.approx(idf * (1.0 + math.log(2)))
    assert tf3 == pytest.approx(idf * (1.0 + math.log(3)))


def test_unmatched_term_contributes_nothing() -> None:
    """`text.count(term) == 0` 的词跳过：既不贡献分数，也不该 `log(0)` 炸掉。"""
    assert score_terms("健康饮食建议", {"结石": 3}, 100) == 0.0
    # 混着来：多给一个不命中的词，分数必须与只给命中的词时一模一样。
    assert score_terms("胆囊结石", {"结石": 3, "随访": 2}, 100) == score_terms(
        "胆囊结石", {"结石": 3}, 100
    )


def test_empty_term_table_scores_zero() -> None:
    assert score_terms("任何文本", {}, 100) == 0.0


# -- normalize_distances ----------------------------------------------------------------


def test_best_score_lands_at_zero_and_others_inside_unit_interval() -> None:
    distances = normalize_distances([3.0, 1.5, 0.5])
    assert distances == [0.0, 0.5, pytest.approx(1.0 - 0.5 / 3.0)]
    assert distances[0] == 0.0
    assert all(0.0 < d <= 1.0 for d in distances[1:])


def test_normalization_keeps_input_order() -> None:
    """距离与入参同序 —— 调用点靠 `zip(scored, distances, strict=True)` 对齐元数据。"""
    scores = [1.0, 4.0, 2.0]
    assert normalize_distances(scores) == [0.75, 0.0, 0.5]


def test_single_score_is_zero_distance() -> None:
    assert normalize_distances([2.5]) == [0.0]


def test_empty_input_returns_empty_list() -> None:
    assert normalize_distances([]) == []


@pytest.mark.parametrize(
    "scores",
    [
        [0.0],
        [0.0, 0.0, 0.0],
        [-1.0, -2.0],
        [-1.0, 0.0],
    ],
    ids=["all-zero-single", "all-zero", "all-negative", "zero-and-negative"],
)
def test_non_positive_best_yields_nothing_instead_of_nan(scores: list[float]) -> None:
    """`best <= 0` 整批作废（返回空列表），而不是 `1 - 0/0` 的 nan。

    下游 `_apply_relevance_floor` 用 `min()`/`<=` 裁剪，nan 参与比较恒为假 ——
    那是"静默丢命中"。这里宁可"没有可比的距离"。
    """
    distances = normalize_distances(scores)
    assert distances == []
    assert all(math.isfinite(d) for d in distances)  # 空列表平凡成立，留作形状说明


def test_no_nan_or_inf_on_normal_path() -> None:
    distances = normalize_distances([5.0, 1e-12, 0.0001, 5.0])
    assert all(math.isfinite(d) for d in distances)
    assert all(0.0 <= d <= 1.0 for d in distances)


# -- 端到端：`_search_lexical` 抽函数前后形状不变 ----------------------------------------


class _FakeCollection:
    """chroma `Collection` 的最小替身：只实现 `_search_lexical` 用到的 `get` / `count`。

    `count()` 可被压低以模拟"索引统计与内容不一致"的脏数据（见负分那条用例）。
    """

    def __init__(self, docs: dict[str, tuple[str, dict[str, Any]]], *, count: int | None) -> None:
        self._docs = docs
        self._count = len(docs) if count is None else count

    def get(self, **kwargs: Any) -> dict[str, Any]:
        where_document = kwargs.get("where_document")
        if where_document is not None:  # `$contains` 服务端 LIKE：只回 ids
            needle = where_document["$contains"]
            return {"ids": [i for i, (doc, _) in self._docs.items() if needle in doc]}
        ids = list(kwargs.get("ids") or [])
        return {
            "ids": ids,
            "documents": [self._docs[i][0] for i in ids],
            "metadatas": [self._docs[i][1] for i in ids],
        }

    def count(self) -> int:
        return self._count


def _lexical_hits(
    tmp_path: Path, collection: _FakeCollection, *, query: str = "结石", k: int = 10
) -> list[Hit]:
    """绕过 chroma：把假集合直接塞进引用缓存（`_collection_cached` 先查缓存，不建客户端）。"""
    kb = KnowledgeBase(tmp_path / "chroma", HashEmbedder())
    kb._collection_cache["notes"] = collection
    return kb._search_lexical(
        ["notes"],
        query,
        k,
        tracer=None,
        embed_error=EmbedError("嵌入不可用（单测）"),
        embed_ms=0.0,
    )


def test_search_lexical_shape_matches_the_inline_formula(tmp_path: Path) -> None:
    """端到端回归：`Hit` 的字段、顺序、`distance` 都等于内联公式的手算结果。

    数据：三篇，两篇含「结石」（`tf` 分别 1 与 2），一篇不含（不进 union）。
    `df=2`、`N=3`，于是 `idf = log(1 + (3-2+0.5)/(2+0.5))`，`tf=2` 的那篇最优、距离 0。
    """
    collection = _FakeCollection(
        {
            "a": (
                "胆囊结石随访：每三个月复查一次超声。",
                {"source": "a.md", "source_name": "随访.md"},
            ),
            "b": ("胆结石、肾结石都需要随访。", {"source": "b.md"}),
            "c": ("健康饮食建议：低脂饮食，规律作息。", {"source": "c.md"}),
        },
        count=None,
    )
    hits = _lexical_hits(tmp_path, collection)

    assert [h.source_key for h in hits] == ["b.md", "a.md"]  # 按 distance 升序
    assert all(h.scope == "notes" for h in hits)
    assert all(h.degraded is True for h in hits)
    assert all(h.similarity is None for h in hits)  # 词法分不许冒充余弦相似度
    assert hits[0].source == "b.md"  # 没有 source_name 就回退到 source
    assert hits[1].source == "随访.md"  # 有 source_name 就用它

    idf = math.log(1.0 + (3 - 2 + 0.5) / (2 + 0.5))
    best = idf * (1.0 + math.log(2))
    worst = idf * 1.0
    assert hits[0].distance == 0.0
    assert hits[1].distance == pytest.approx(1.0 - worst / best)
    # 与纯函数逐位一致：抽出前后是同一条公式，不是"看起来差不多"。
    assert hits[0].distance == normalize_distances([best, worst])[0]
    assert hits[1].distance == normalize_distances([best, worst])[1]


def test_search_lexical_drops_non_positive_scores(tmp_path: Path) -> None:
    """`score > 0` 的防御仍在调用点：`count()` 谎报（`df > N`）时 idf 变负，整篇被丢掉。

    `df=3`、`N=2` ⇒ `idf = log(1 + (2-3+0.5)/(3+0.5)) < 0`。若这条防御丢了，负分会被
    归一化成 `> 1` 的距离混进结果（且 `best <= 0` 还会把整批拖进 nan 那条路）。

    整批被丢掉之后没有任何命中，于是按 docstring 的约定**原样抛 `embed_error`**：
    向量检索没发生过，此时说"没有相关内容"就是替一次没发生的语义检索打包票。
    """
    collection = _FakeCollection(
        {
            "a": ("胆囊结石随访。", {"source": "a.md"}),
            "b": ("胆结石需要随访。", {"source": "b.md"}),
            "c": ("肾结石也需要随访。", {"source": "c.md"}),
        },
        count=2,  # 谎报：内容里 3 篇都命中「结石」
    )
    with pytest.raises(EmbedError):
        _lexical_hits(tmp_path, collection)
    # 而纯函数那一层说得很清楚：负分不产出距离，不是产出 nan。
    assert normalize_distances([-0.1, -0.2]) == []


def test_search_lexical_without_any_term_hit_raises_the_embed_error(tmp_path: Path) -> None:
    """一个词都没中的集合走的是"查不成"出口（原样抛 `embed_error`），不是"没有相关内容"。

    这条钉的是降级路的诚实性：字面零命中时，向量检索根本没发生过。
    """
    collection = _FakeCollection({"c": ("健康饮食建议。", {"source": "c.md"})}, count=None)
    with pytest.raises(EmbedError):
        _lexical_hits(tmp_path, collection)
