"""`anti_repeat.dice` 与 `persona_meter._dice` 的同口径，以及 jaccard 的边界。

（AST 实测：这两个函数在 tests/ 里零命中）

为什么这条判据存在：`dice` 的 docstring 原话是「**与 `persona_meter._dice` 逐字同口径**，
所以验收时那把尺子读到的就是这里判的东西」。两处一旦漂移，就会出现最难查的那种事故：
**判据与验收用的不是同一把尺子** —— 验收说「重复率 0.3，合格」，而真正拦人的那一侧算出来
是 0.7。这条测试存在的意义就是把两份实现钉在一起，谁改了一边另一边立刻红。

`jaccard` 的 docstring 则写着它是**对称**问题（「这两条像不像同一件事」），与 `dice`
那侧的「草稿里有多少材料是旧的」分工不同 —— 空集合时两者都回 0.0，不许抛。
"""

from __future__ import annotations

import pytest

from rolecard_agent.core.common.anti_repeat import dice, jaccard


class TestDice:
    def test_identical_sets_score_one(self) -> None:
        assert dice(["a", "b", "c"], ["a", "b", "c"]) == 1.0

    def test_disjoint_sets_score_zero(self) -> None:
        assert dice(["a"], ["b"]) == 0.0

    def test_an_empty_side_scores_zero_instead_of_raising(self) -> None:
        # 短句子（不足 n 字）会给空表 —— 那时要 0.0，不能 ZeroDivisionError。
        assert dice([], ["a"]) == 0.0
        assert dice(["a"], []) == 0.0
        assert dice([], []) == 0.0

    def test_duplicates_are_counted_once(self) -> None:
        # 集合语义：`["a","a"]` 与 `["a"]` 一样。docstring 说的是 gram **集合**。
        assert dice(["a", "a"], ["a"]) == 1.0

    def test_the_value_is_the_symmetric_formula(self) -> None:
        # 2|A∩B| / (|A|+|B|)：两个里各有一个相同、另一个不同 ⇒ 2*1/(2+2) = 0.5
        assert dice(["a", "b"], ["a", "c"]) == pytest.approx(0.5)


class TestJaccard:
    def test_identical_sets_score_one(self) -> None:
        assert jaccard(["a", "b"], ["a", "b"]) == 1.0

    def test_disjoint_sets_score_zero(self) -> None:
        assert jaccard(["a"], ["b"]) == 0.0

    def test_both_empty_scores_zero_instead_of_raising(self) -> None:
        # 并集为空时回 0.0 —— 不许 ZeroDivisionError。
        assert jaccard([], []) == 0.0

    def test_the_value_is_intersection_over_union(self) -> None:
        # |A∩B| / |A∪B|：{a,b} 与 {a,c} ⇒ 1/3
        assert jaccard(["a", "b"], ["a", "c"]) == pytest.approx(1 / 3)

    def test_it_is_symmetric(self) -> None:
        # docstring 说它是对称问题 —— 换个顺序结果必须一样（dice 也对称，但这里点名要求）。
        a, b = ["x", "y", "z"], ["y", "z", "w"]
        assert jaccard(a, b) == pytest.approx(jaccard(b, a))


class TestTheTwoScorersAgreeWithPersonaMeter:
    def test_dice_matches_the_acceptance_meter_verbatim(self) -> None:
        # 这一条是这整个文件的目的：判据与验收必须是同一把尺子。
        # 尺子住在 scripts/tools/persona_meter.py（不是包内模块），照
        # tests/unit/test_persona_meter.py 的做法按路径加载。
        import importlib.util
        from pathlib import Path

        script = Path(__file__).resolve().parents[2] / "scripts" / "tools"
        script = script / "persona_meter.py"
        spec = importlib.util.spec_from_file_location("pm_for_dice", str(script))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        meter_dice = mod._dice

        samples = [
            (["a", "b", "c"], ["a", "b", "c"]),
            (["a", "b"], ["a", "c"]),
            (["a"], []),
            ([], []),
            (["p", "q", "r", "s"], ["q", "s", "t"]),
        ]
        for a, b in samples:
            # `dice` 收 Sequence、`_dice` 收 set —— 两边都在入口做 set() 归一，
            # 这里也按各自的签名喂（喂成一样反而测不出归一那一步）。
            judge = dice(a, b)
            meter = meter_dice(set(a), set(b))
            assert judge == pytest.approx(meter), (
                f"两把尺子在 {a!r} / {b!r} 上漂了：判据 {judge} ≠ 验收 {meter}"
            )
