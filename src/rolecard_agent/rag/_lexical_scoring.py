"""词法降级检索的打分与归一化（纯函数，零 IO、零 chromadb）。

从 `retriever._search_lexical` 抽出来的内部件（前缀下划线）：公式原先内联在 IO 循环里，
单测只能端到端跑 `KnowledgeBase`，碰不到 idf 一行。抽出来后打分可独立断言。

两个函数都只吃入参、只读模块级常量（无可变全局状态）：给定同一输入必得同一输出。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence


def score_terms(text: str, df: Mapping[str, int], n_total: int) -> float:
    """BM25 式 idf 变体打分：对 `df` 里每个词累加 `idf × (1 + log(tf))`。

    公式（逐字照搬 `_search_lexical` 原内联实现，数学不变）::

        idf = log(1 + (N - df + 0.5) / (df + 0.5))
        tf  = text.count(term)
        score += idf * (1 + log(tf))   # 仅当 tf > 0

    **idf 的平滑**是 BM25 的标准写法：分子分母各加 0.5，外面再套 `log(1 + …)`。加 0.5
    让 `df == N`（词在集合里每篇都出现）时式子仍有定义、不为 0 除；套一层 `log(1 + x)`
    让 idf **恒为正**（不像经典 tf-idf 的 `log(N/df)` 那样在常见词上变负、把分数往回拽）。
    于是"常见词"不是被惩罚成负分，而是自然近零 —— 见下一条。

    **tf 用 `1 + log(tf)` 而不是 `tf`**：次线性。同一个词出现 2 次确实比 1 次相关，但
    "出现 10 次"远不到 10 倍相关（长文档天然堆词频，线性 tf 会让长文无条件霸榜）。
    `log` 把它压平，`1 +` 保证 tf=1 时权重恰为 1、且 tf>0 时恒正。

    **分数是集合内相对的，绝对值没有意义**：`N` 取的是本集合的 `count()`，同一个文档在
    大集合与小集合里算出来的数字不可比。`distance` 只在本集合内比大小（见
    `normalize_distances`），不跨集合、不跨查询。

    `tf == 0` 的词直接跳过：`$contains` 取回的 union 里必有词命中，但滑窗过切的词可能
    在某个具体文档上没出现，它不该贡献（也不能 `log(0)`）。
    """
    score = 0.0
    for term, n_df in df.items():
        tf = text.count(term)
        if tf:
            idf = math.log(1.0 + (n_total - n_df + 0.5) / (n_df + 0.5))
            score += idf * (1.0 + math.log(tf))
    return score


def normalize_distances(scores: Sequence[float]) -> list[float]:
    """把一组分数归一到 `1 - score / best`（`best = max(scores)`），本集合最优 = 0。

    空输入返回空列表（没有"最优"，也就没有距离）。

    **`best <= 0` 的两种情形一律返回空列表**，这是刻意的选择（宁可"没有可比的"，也不
    编一个距离）：

    - `best == 0` 就是"一个正分都没有"，按公式是 `1 - 0/0` = **nan**。这种情况本就该
      丢弃整批（零分命中没有检索价值），而丢弃**全部**是唯一自洽的落点：只丢零分、留下
      "最优零分"就会重演 nan。
    - `best < 0` 只可能来自调用方喂了非法分数，符号翻转同样没有意义，一并按"整批无效"处理。

    于是正常路径（`best > 0`）下返回值**恒为有限值**、与入参等长同序，且最高分那条
    `distance == 0.0`、其余落在 `(0, 1]`。输入含 nan/inf 时不替调用方猜意图（`best` 随之
    非有限、`best <= 0` 为假，结果跟着非有限）—— 那是调用方喂了非法分数。
    """
    if not scores:
        return []
    best = max(scores)
    if best <= 0:
        return []
    return [1.0 - score / best for score in scores]
