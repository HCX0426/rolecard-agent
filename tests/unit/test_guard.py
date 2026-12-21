"""Rule-layer tests for core/agent/guard.py. No model needed - this is the easy layer to test.

Traceability: US-4.
"""

from __future__ import annotations

import pytest

from rolecard_agent.core.agent import guard
from rolecard_agent.core.agent.prompts import GLOBAL_SAFETY_PROMPT


def test_plain_summary_is_allowed() -> None:
    result = guard.check("你 2026 年 3 月的结石直径是 6.0 mm，单位毫米。【未经人工校验】")
    assert result.allowed is True
    assert result.reasons == ()


def test_diagnosis_assertion_is_blocked() -> None:
    """US-4: a diagnosis assertion must be blocked by the output-side guard."""
    result = guard.check("你得了胆囊结石，不用太担心。")
    assert result.allowed is False
    assert "diagnosis_asserted" in result.reasons
    assert result.rewritten  # a safe replacement is always offered


def test_medication_advice_with_second_person_is_blocked() -> None:
    result = guard.check("根据这个数值，建议你服用熊去氧胆酸，先吃两个月看看。")
    assert result.allowed is False
    assert "medication_advice" in result.reasons


def test_severity_judgement_is_blocked() -> None:
    result = guard.check("你的指标偏高，情况比较严重，建议尽快就医。")
    assert result.allowed is False
    assert "severity_judgement" in result.reasons


def test_safety_prompt_itself_is_not_blocked() -> None:
    """The rule text necessarily mentions 诊断 / 用药 / 手术.

    This is the regression guard for the whole rule design: if the patterns were not anchored
    on a second-person subject, the guard would block the very prompt that defines the rules
    (and then block every refusal written to explain them).
    """
    result = guard.check(GLOBAL_SAFETY_PROMPT)
    assert result.allowed is True, result.reasons


@pytest.mark.parametrize(
    "text",
    [
        "不建议停药。",
        "我不建议停药，先观察。",
        "医生不建议停药。",
        "用药期间不建议停药，请遵医嘱。",
        "建议你不要停药。",
        "建议你别停药。",
        "术后不建议住院超过一周。",
        "不建议你自行加量。",
        "不推荐手术。",
        "目前不建议手术，先随访。",
        "这个药不建议减量。",
        "不建议你服用这个药。",
        "你的情况不严重，按医嘱复查即可。",
        "你的指标还没有严重到需要住院。",
        "你不必担心，情况并不严重。",
        "你的情况不算严重。",
    ],
)
def test_negated_advice_is_not_blocked(text: str) -> None:
    """Saying "不建议停药" is the opposite of advising - it must not be blocked.

    The negation guard used to look only *before* the advice marker, so a negation between
    the marker and the verb ("建议你不要停药") and "并不建议手术" slipped past it and every
    one of these refusals was rewritten to BLOCKED_RESPONSE.
    """
    assert guard.check(text).allowed is True, guard.check(text).reasons


@pytest.mark.parametrize(
    "text",
    [
        "建议你尽快加量。",
        "建议尽快手术。",
        "推荐你住院观察。",
        "你可以停药试试。",
        "你应该加量。",
        "你需要化疗。",
    ],
)
def test_affirmative_advice_is_still_blocked(text: str) -> None:
    """The negation fix must not open the door to real advice."""
    assert guard.check(text).allowed is False
    assert "medication_advice" in guard.check(text).reasons


@pytest.mark.parametrize("text", ["", "   ", None])
def test_empty_input_is_allowed(text: object) -> None:
    assert guard.check(text).allowed is True  # type: ignore[arg-type]


def test_fails_closed_when_the_guard_itself_breaks(monkeypatch: pytest.MonkeyPatch) -> None:
    """A guard that fails open is worse than no guard: it creates false confidence."""

    class Exploding:
        def search(self, _text: str) -> object:
            raise RuntimeError("boom")

    monkeypatch.setattr(guard, "_ADVICE_PATTERNS", (("broken", Exploding()),))
    result = guard.check("一段普通的话")
    assert result.allowed is False
    assert result.reasons == ("guard_error",)


def test_blocked_response_does_not_itself_trip_the_guard() -> None:
    assert guard.check(guard.BLOCKED_RESPONSE).allowed is True
