"""Development prompt regressions use one immutable payload and no network."""

import json
from pathlib import Path

import pytest

from pjt03.common.config import Hold


@pytest.fixture
def compare_judge(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import compare_judge

    return compare_judge


@pytest.fixture
def judge_pair(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import judge_pair

    return judge_pair


def example(compare_judge, kind="number", field="summary", *, wrong=True):
    return next(
        case
        for case in compare_judge.cases()
        if (case.kind, case.field, case.has_error) == (kind, field, wrong)
    )


def test_same_request_everywhere_except_instructions(compare_judge, judge_pair):
    for c in compare_judge.cases():
        pair = judge_pair.requests(c.selection, c.draft, compare_judge.GRANTS)
        old, data = pair["before"]
        new, same = pair["after"]
        assert old != new and data == same
        assert set(json.loads(data)) == {"source_data", "reference", "sentences", "criteria"}
        assert c.id not in data.decode()
        assert "has_error" not in data.decode()


@pytest.mark.parametrize("change", ["input", "instruction"])
def test_pair_rejects_changed_input_or_identical_prompts(
    monkeypatch, change, compare_judge, judge_pair
):
    c = example(compare_judge)

    def mismatched(*args, edition, **kwargs):
        return ("same", b"same") if change == "instruction" else ("test", bytes([edition.day]))

    monkeypatch.setattr(judge_pair, "inputs", mismatched)
    with pytest.raises(Hold, match="PAIR_MISMATCH"):
        judge_pair.requests(c.selection, c.draft, compare_judge.GRANTS)


def test_distinguish_numeric_check_from_judge_and_detect_missing_field(compare_judge, judge_pair):
    c = example(compare_judge)
    reply = compare_judge.fixed_reply(c)

    def score():
        return judge_pair.decision(c.selection, c.draft, compare_judge.GRANTS, reply)

    assert score() == {"result": "number_hold", "claims": 5, "flagged": []}
    reply["claims"][1].update(verdict="矛盾", reason="件数が異なる")
    assert score() == {"result": "judge_hold", "claims": 5, "flagged": ["summary"]}
    reply["claims"].pop()
    with pytest.raises(Hold, match="UNCHECKED_TEXT"):
        score()


def test_correct_fact_can_pass_and_a_missed_causal_error_is_not_detected_by_numbers(
    compare_judge, judge_pair
):
    for c in (example(compare_judge, wrong=False), example(compare_judge, "cause", "explanation")):
        result = judge_pair.decision(
            c.selection, c.draft, compare_judge.GRANTS, compare_judge.fixed_reply(c)
        )
        assert result["result"] == "pass" and not result["flagged"]


def test_score_keeps_invalids_out_of_accuracy_and_numeric_blocks_out_of_ai_credit(judge_pair):
    def row(i, outcome):
        meter = dict(inputs=100, visible=92, thinking=8100, cap=8192, micros=82120)
        return dict(
            slot=i,
            steps=dict.fromkeys(judge_pair.ARMS, meter),
            arms=dict.fromkeys(judge_pair.ARMS, outcome),
        )

    cases = [
        row(0, dict(result="number_hold", claims=2, flagged=[])),
        row(1, dict(result="judge_hold", claims=2, flagged=["summary"])),
        row(2, dict(result="invalid", reason="OUTPUT_LIMIT")),
    ]
    result = judge_pair.summarize(cases, controls={0: "summary", 1: None, 2: "summary"})
    for arm in result.values():
        assert arm["completed"]["n"] == 2 and arm["completed"]["d"] == 3
        assert arm["unscored"] == arm["output_limits"] == 1
        assert arm["missed_field"]["rate"] == arm["false_alarm"]["rate"] == 1
        assert arm["usage"]["micros"] == 3 * 82120
    assert "missed_field" not in judge_pair.summarize(cases)["before"]
    with pytest.raises(ValueError):
        judge_pair.summarize(cases + cases)
    cases[0]["steps"]["after"]["micros"] += 1
    with pytest.raises(ValueError):
        judge_pair.summarize(cases)


def test_no_completed_pairs_is_not_zero_error(judge_pair):
    result = judge_pair.summarize([], controls={})
    assert result["after"]["missed_field"]["rate"] is None
    assert result["before"]["completed"]["rate"] is None


def test_other_fields_and_unfinished_verdict_do_not_count_as_detection(judge_pair):
    meter = dict(inputs=100, visible=92, thinking=8100, cap=8192, micros=82120)
    row = dict(
        slot=1,
        steps=dict.fromkeys(judge_pair.ARMS, meter),
        arms={
            "before": dict(result="judge_hold", claims=5, flagged=["discussion", "focus"]),
            "after": dict(result="invalid", reason="UNCHECKED_TEXT"),
        },
    )
    result = judge_pair.summarize([row], controls={1: "summary"})
    assert result["before"]["missed_field"]["rate"] == 1
    assert result["after"]["missed_field"]["rate"] is None
    assert result["after"]["output_limits"] == 0
    assert result["after"]["unscored"] == 1
    with pytest.raises(ValueError):
        judge_pair.summarize([row], controls={2: "summary"})
