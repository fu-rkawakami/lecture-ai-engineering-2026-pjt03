"""Offline regression tests for development-only paired drafts."""

import json
import runpy
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import pytest

from pjt03.common.config import Hold

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "compare_judge.py"


@pytest.fixture
def bench(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    import compare_judge

    return compare_judge


def test_one_edited_sentence_per_pair_and_no_answer_in_request(bench):
    cases = bench.cases()
    assert len({c.id for c in cases}) == 20
    assert Counter((c.kind, c.field, c.has_error) for c in cases) == Counter(
        (k, f, e)
        for k in ("number", "unit", "actor", "comparison", "cause")
        for f in ("summary", "explanation")
        for e in (True, False)
    )
    for case in cases:
        paired = next(
            c for c in cases if c.kind == case.kind and c.field == case.field and c != case
        )
        assert case.selection == paired.selection
        assert [k for k, v in asdict(case.draft).items() if getattr(paired.draft, k) != v] == [
            case.field
        ]
        prompt, data = case.request()
        assert prompt and case.id.encode() not in data
        obj = json.loads(data)
        assert set(obj) == {"source_data", "reference", "criteria", "sentences"}
        assert obj["reference"] == bench.fixed_reply(case)["reference"]
        assert all(set(s) == {"field", "sentence", "text"} for s in obj["sentences"])


def test_fixed_verdict_cli_keeps_prompts_separate(capsys):
    runpy.run_path(str(SCRIPT), run_name="__main__")
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["mode"] == "development_only"
    assert report["model_calls"] == 0 and report["verdict_source"] == "fixed_all_pass"
    assert "target" not in output and "operator" not in output and "灯環" not in output
    assert report["judge"]["agreement"] == dict(n=10, d=20, rate=0.5)
    assert report["automatic"]["agreement"] == dict(n=14, d=20, rate=0.7)
    assert report["automatic"]["missed"] == 6
    assert report["automatic"]["false_hold"] == dict(n=0, d=10, rate=0)
    assert report["hold_reasons"] == {"VALUE_UNMATCHED": 2, "UNIT_DIFFERENCE": 2}
    errors = report["errors"]
    assert errors["actor"]["neither"] == errors["comparison"]["neither"] == 1
    assert errors["cause"]["prompted"] == 2
    assert sum(r["prompted"] for r in errors.values()) == 4
    assert report["controls"]["prompted"] == 1


def test_explicit_judge_hold_and_false_hold_are_counted_once(bench):
    rows = []
    for case in bench.cases():
        reply = bench.fixed_reply(case)
        if case.kind == "actor" and case.field == "summary":
            reply["claims"][1]["verdict"] = "矛盾"
        rows.append(bench.score(case, reply))
    result = bench.summarize(rows)
    assert result["judge_flagged_error_sentence"] == 1
    assert result["judge"]["detected"]["n"] == 1
    assert result["automatic"]["detected"]["n"] == 5
    assert result["judge"]["false_hold"]["n"] == result["automatic"]["false_hold"]["n"] == 1
    assert result["errors"]["actor"]["prompted"] == 0
    with pytest.raises(ValueError):
        bench.summarize(rows[:-1] + [rows[0]])


def test_invalid_response_is_not_a_detection(bench):
    case, other = bench.cases()[:2]
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        bench.score(case, bench.fixed_reply(other))
    incomplete = bench.fixed_reply(case)
    incomplete["claims"][0]["verdict"] = "矛盾"
    incomplete["claims"].pop()
    with pytest.raises(Hold, match="UNCHECKED_TEXT"):
        bench.score(case, incomplete)


def test_unrelated_hold_does_not_credit_the_error_sentence(bench):
    case = next(c for c in bench.cases() if c.has_error)
    reply = bench.fixed_reply(case)
    reply["claims"][0]["verdict"] = "不足"
    row = bench.score(case, reply)
    assert row["judge_held"] and row["held"] and not row["judge_flagged_field"]
