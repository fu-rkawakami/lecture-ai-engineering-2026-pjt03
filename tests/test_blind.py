"""Fictional score sheets only. No sign-in, inference, or persisted labels."""

import json

import pytest
from test_paper_pilot import env as env
from test_paper_pilot import papers

from pjt03.evaluation.blind import quality, review
from pjt03.evaluation.demo import records
from pjt03.evaluation.metrics import artificial


def test_do_not_disclose_predictions(env):
    report = json.loads(json.dumps(env.invoke()))
    batch = papers()
    form, predictions = review(batch, report)
    assert form.keys() == {"version", "sources", "drafts"}
    assert len(form["sources"]) == 10 and len(form["drafts"]) == 3
    assert all(row.keys() == {"title", "facts"} for row in form["sources"].values())
    assert all(
        row.keys() == {"summary", "explanation", "focus", "discussion"}
        for row in form["drafts"].values()
    )
    assert quality(batch, report)["human"] is None
    labels = dict(
        version=form["version"],
        lectures={k: dict(primary=v or 0, reason="根拠1") for k, v in predictions.items()},
        accuracy={
            k: dict(summary="supported", explanation="supported", reason="根拠2")
            for k in form["drafts"]
        },
    )
    assert quality(batch, report, labels)["human"]["lecture"]["rate"] == 1
    next(iter(labels["accuracy"].values()))["summary"] = "uncertain"
    assert quality(batch, report, labels)["human"]["correct_drafts"]["n"] == 2
    labels["version"] = "stale"
    with pytest.raises(ValueError):
        quality(batch, report, labels)
    labels["version"] = form["version"]
    next(iter(labels["lectures"].values()))["primary"] = -1
    with pytest.raises(ValueError):
        quality(batch, report, labels)
    labels["lectures"].popitem()
    with pytest.raises(ValueError):
        quality(batch, report, labels)


def test_distinguish_prompts_judge_and_operator():
    rows = records()["artificial"]
    for i, r in enumerate(rows):
        r.update(judge_held=i < 5, review_prompt=8 <= i <= 10, operator_held=i < 9 or i == 10)
    scores = artificial(rows)
    assert not scores["target"] and scores["operator"]["target"]
    assert scores["judge"]["missed"] == 5 and scores["missed"] == 2
    assert scores["prompts"] == 3 and scores["caught_after_prompt"] == 1
    assert scores["new_false_holds"] == 1
    rows[0]["review_prompt"] = True
    with pytest.raises(ValueError):
        artificial(rows)
    rows[0].pop("review_prompt")
    with pytest.raises(ValueError):
        artificial(rows)
