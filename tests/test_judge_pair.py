"""Development prompt regressions use one immutable payload and no network."""

import json
from datetime import date
from pathlib import Path

import pytest

from pjt03.common.config import Hold
from pjt03.run_control.costs import ROUTES

DIGEST = "0123456789abcdef" * 4
OTHER_DIGEST = "fedcba9876543210" * 4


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


def _model_step(
    judge_pair,
    name,
    *,
    inputs=100,
    visible=92,
    thinking=8100,
    digest=DIGEST,
):
    route = judge_pair.MODEL_ARMS[name]
    return dict(
        inputs=inputs,
        visible=visible,
        thinking=thinking,
        cap=judge_pair.LIMITS[1],
        micros=route.micros(inputs, visible + thinking),
        model=route.model,
        effort="high",
        schema="verification",
        request_digest=digest,
    )


def _model_row(judge_pair, slot, sol, luna, *, digest=DIGEST):
    return dict(
        slot=slot,
        steps={
            "sol": _model_step(judge_pair, "sol", digest=digest),
            "luna": _model_step(judge_pair, "luna", digest=digest),
        },
        arms={"sol": sol, "luna": luna},
    )


def test_model_requests_identical_without_labels(compare_judge, judge_pair):
    assert judge_pair.MODEL_ARMS == {"sol": ROUTES["check"], "luna": ROUTES["select"]}
    edition = date(2026, 12, 24)
    for c in compare_judge.cases():
        pair = judge_pair.model_requests(c.selection, c.draft, compare_judge.GRANTS, edition)
        assert set(pair) == {"sol", "luna"}
        assert pair["sol"] == pair["luna"]
        assert (
            pair["sol"] == judge_pair.requests(c.selection, c.draft, compare_judge.GRANTS)["after"]
        )
        prompt, data = pair["sol"]
        assert set(json.loads(data)) == {"source_data", "reference", "sentences", "criteria"}
        assert c.id not in data.decode() and c.id not in prompt
        assert "has_error" not in data.decode() and "has_error" not in prompt


def test_model_requests_rejects_mismatch(monkeypatch, compare_judge, judge_pair):
    c = example(compare_judge)
    replies = iter([("p", b"a"), ("p", b"b")])
    monkeypatch.setattr(judge_pair, "inputs", lambda *args, **kwargs: next(replies))
    with pytest.raises(Hold, match="PAIR_MISMATCH"):
        judge_pair.model_requests(c.selection, c.draft, compare_judge.GRANTS, date(2026, 12, 24))


def test_summarize_models_scores_misses_false_alarms_and_invalids(judge_pair):
    rows = [
        _model_row(
            judge_pair,
            0,
            dict(result="judge_hold", claims=2, flagged=["summary"]),
            dict(result="pass", claims=2, flagged=[]),
        ),
        _model_row(
            judge_pair,
            1,
            dict(result="pass", claims=2, flagged=[]),
            dict(result="judge_hold", claims=2, flagged=["summary"]),
        ),
        _model_row(
            judge_pair,
            2,
            dict(result="number_hold", claims=2, flagged=[]),
            dict(result="judge_hold", claims=2, flagged=["summary"]),
        ),
        _model_row(
            judge_pair,
            3,
            dict(result="invalid", reason="OUTPUT_LIMIT"),
            dict(result="invalid", reason="UNCHECKED_TEXT"),
        ),
    ]
    controls = {0: "summary", 1: None, 2: "explanation", 3: "summary"}
    result = judge_pair.summarize_models(rows, controls=controls)
    assert set(result) == {"sol", "luna"}

    sol = result["sol"]
    assert sol["completed"]["n"] == 3 and sol["completed"]["d"] == 4
    assert sol["passed"]["n"] == 1 and sol["passed"]["d"] == 4
    assert sol["output_limits"] == sol["unscored"] == 1
    assert sol["missed_field"]["rate"] == 0.5
    assert sol["false_alarm"]["rate"] == 0
    assert sol["usage"]["micros"] == 4 * ROUTES["check"].micros(100, 8192)

    luna = result["luna"]
    assert luna["completed"]["n"] == 3 and luna["completed"]["d"] == 4
    assert luna["passed"]["n"] == 1 and luna["passed"]["d"] == 4
    assert luna["output_limits"] == 0 and luna["unscored"] == 1
    assert luna["missed_field"]["rate"] == 1
    assert luna["false_alarm"]["rate"] == 1
    assert luna["usage"]["micros"] == 4 * ROUTES["select"].micros(100, 8192)


def test_summarize_models_requires_controls_and_handles_empty(judge_pair):
    with pytest.raises(TypeError):
        judge_pair.summarize_models([])
    with pytest.raises(ValueError):
        judge_pair.summarize_models([], controls=None)
    result = judge_pair.summarize_models([], controls={})
    assert set(result) == {"sol", "luna"}
    for arm in result.values():
        assert arm["completed"]["rate"] is None
        assert arm["missed_field"]["rate"] is None
        assert arm["false_alarm"]["rate"] is None


@pytest.mark.parametrize(
    "bad_digest",
    ["", "a" * 63, "a" * 65, "A" * 64, "g" * 64, b"a" * 64],
)
def test_summarize_models_rejects_invalid_digest(judge_pair, bad_digest):
    outcome = dict(result="pass", claims=2, flagged=[])
    row = _model_row(judge_pair, 0, outcome, outcome, digest=bad_digest)
    with pytest.raises(ValueError):
        judge_pair.summarize_models([row], controls={0: None})


@pytest.mark.parametrize(
    "kind", ["digest", "model", "cost", "effort", "schema", "missing_key", "controls", "steps"]
)
def test_summarize_models_rejects_mismatches(judge_pair, kind):
    outcome = dict(result="pass", claims=2, flagged=[])
    row = _model_row(judge_pair, 0, outcome, outcome)
    controls = {0: None}
    if kind == "digest":
        row["steps"]["luna"]["request_digest"] = OTHER_DIGEST
    elif kind == "model":
        row["steps"]["sol"]["model"] += "-wrong"
    elif kind == "cost":
        row["steps"]["luna"]["micros"] += 1
    elif kind == "effort":
        row["steps"]["sol"]["effort"] = "medium"
    elif kind == "schema":
        row["steps"]["luna"]["schema"] = "selection"
    elif kind == "missing_key":
        del row["steps"]["sol"]["request_digest"]
    elif kind == "controls":
        controls = {1: None}
    elif kind == "steps":
        del row["steps"]["luna"]
    with pytest.raises(ValueError):
        judge_pair.summarize_models([row], controls=controls)
