"""Verify pilot diagnostics with fictional inputs only."""

import json
from copy import deepcopy

import pytest
from test_paper_pilot import AT, papers
from test_paper_pilot import env as env

from pjt03.adapters import models
from pjt03.evaluation.pilot import audit


def test_pilot_counts_only_actual_calls_and_does_not_alter_inputs(env):
    report = json.loads(json.dumps(env.invoke()))
    before = deepcopy(report)
    result = audit(papers(), report)
    assert before == report
    assert result["counts"]["inputs"] == result["counts"]["classified"] == 10
    assert result["counts"]["questions"] == 3
    assert result["costs"]["total_micro_usd"] == report["spent_micro_usd"]
    assert result["costs"]["pending_micro_usd"] == 0
    assert "title" not in repr(result) and papers()[0]["id"] not in repr(result)
    stress = result["fixed_verdict"]
    assert stress["summary_number"] == {"tested": 3, "blocked": 3}
    assert stress["summary_actor"] == {"tested": 3, "blocked": 0}
    for kind in ("actor", "comparison", "cause"):
        assert result["with_review"]["summary_" + kind] == dict(
            tested=3, blocked=0, new_prompt=3, missed=0
        )
    assert len(env.sent) == 19


def test_pilot_does_not_double_count_carried_reservation(env, monkeypatch):
    monkeypatch.setattr(
        models, "send_once", lambda *a, **kw: models.WireReply(400, {}, "invalid_request_error")
    )
    first = env.invoke()
    monkeypatch.setattr(models, "send_once", env.send)
    after = dict(cost_day=AT.date().isoformat(), request_hash=first["calls"][0]["request_hash"])
    env.clock.advance(80)
    report = json.loads(json.dumps(env.invoke(continue_after=after)))
    with pytest.raises(ValueError):
        audit(papers(), report)
    result = audit(papers(), report, first)
    assert result["costs"]["calls"]["select"] == 10
    assert result["costs"]["pending_micro_usd"] == first["pending_micro_usd"]
    assert result["costs"]["allocated_micro_usd"] == report["allocated_micro_usd"]
    first["policy"]["manifest"] = "0" * 64
    with pytest.raises(ValueError):
        audit(papers(), report, first)


@pytest.mark.parametrize("change", ["tokens", "duplicate", "total", "unfinished"])
def test_reject_unreconciled_ledger(env, change):
    report = json.loads(json.dumps(env.invoke()))
    if change == "tokens":
        report["calls"][0]["usage"]["visible"] += 100
    elif change == "duplicate":
        report["calls"].append(report["calls"][0])
    elif change == "total":
        report["spent_micro_usd"] += 1
    else:
        report["result"] = "STOPPED"
    with pytest.raises(ValueError):
        audit(papers(), report)


def test_historical_pilot_replays_neon_price_without_repricing(env):
    from pjt03.editorial.paper_pilot import LIMITS
    from pjt03.run_control.costs import NEON, Usage

    report = json.loads(json.dumps(env.invoke()))
    for call in report["calls"]:
        if call["stage"] in ("article", "question"):
            usage = Usage(**call["usage"])
            call.update(
                model=NEON.model,
                reserved_micro_usd=NEON.micros(*LIMITS[call["stage"]]),
                actual_micro_usd=NEON.micros(usage.inputs, usage.outputs),
            )
    report["allocated_micro_usd"] = sum(c["reserved_micro_usd"] for c in report["calls"])
    report["spent_micro_usd"] = sum(c["actual_micro_usd"] for c in report["calls"])
    assert report["allocated_micro_usd"] == 587_776
    assert audit(papers(), report)["costs"]["total_micro_usd"] == report["spent_micro_usd"]
    next(c for c in report["calls"] if c["stage"] == "question")["model"] = "gemini-helium"
    with pytest.raises(ValueError):
        audit(papers(), report)
