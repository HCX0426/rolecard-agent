"""检索打分的几个纯函数（`rag/retriever.py`，2026-12-27 补直接覆盖）。

它们此前只被 `KnowledgeBase` 的端到端用例间接走到 —— 分位数算错、相似度换算写反、
尾部裁剪把正确结果砍掉，端到端都可能照样"有结果"，没人会发现。三条口径各一条用例：

  * 空样本的分位数是 None 而不是 0："没有数据"与"0ms"是两回事；
  * l2 距离**不换算**余弦（云端嵌入器不保证归一化，基于错误前提砍结果比不砍更糟）；
  * 尾部裁剪是**相对**最优命中的倍数，且最优距离为 0 时不做裁剪。
"""

from __future__ import annotations

from rolecard_agent.rag.retriever import (
    _apply_relevance_floor,
    _percentile,
    _similarity,
    Hit,
    RAG_TAIL_RATIO,
)


def _hit(distance: float, similarity: float | None = None) -> Hit:
    return Hit(scope="s", source="f", text="t", distance=distance, similarity=similarity)


def test_空样本的分位数是_None_不是_0():
    assert _percentile([], 95) is None


def test_最近秩法分位数():
    values = [10, 20, 30, 40]
    # 最近秩：p=50 → ceil(2)-1 = 1 → 20；p=100 → 最后一条。
    assert _percentile(values, 50) == 20
    assert _percentile(values, 100) == 40
    assert _percentile(values, 1) == 10
    assert _percentile([1], 95) == 1


def test_cosine_与_ip_才换得出余弦():
    assert _similarity("cosine", 0.25) == 0.75
    assert _similarity("ip", 0.25) == 0.75


def test_l2_一律不换算_因为嵌入器不保证归一化():
    # 宁可放弃绝对过滤，也不要基于错误前提去砍检索结果。
    assert _similarity("l2", 0.25) is None


def test_绝对下限只砍算得出相似度的那些():
    kept = _apply_relevance_floor(
        [_hit(0.1, similarity=0.95), _hit(0.1, similarity=0.5), _hit(0.1, similarity=None)],
        min_similarity=0.8,
    )
    assert [h.similarity for h in kept] == [0.95, None]


def test_相对尾部裁剪按最优距离的倍数():
    best = _hit(1.0)
    near = _hit(1.0 * RAG_TAIL_RATIO)
    far = _hit(1.0 * RAG_TAIL_RATIO + 0.01)
    kept = _apply_relevance_floor([best, near, far], min_similarity=0.0)
    assert kept == [best, near]


def test_最优距离为_0_时不做裁剪():
    # 完全命中时"谁更近"已经没有分辨力，硬按 0 的倍数裁会只剩完全相同的那条。
    exact = _hit(0.0)
    others = [_hit(0.5), _hit(2.0)]
    assert _apply_relevance_floor([exact, *others], min_similarity=0.0) == [exact, *others]


def test_单条结果不受尾部裁剪影响():
    only = _hit(9.0)
    assert _apply_relevance_floor([only], min_similarity=0.0) == [only]
