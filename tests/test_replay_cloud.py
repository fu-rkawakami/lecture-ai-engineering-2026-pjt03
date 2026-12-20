"""Replay with in-memory fixtures only, never creating a live grant."""

import runpy
from datetime import date, timedelta

import pytest
from test_cloud_notes import FEATURE, NOW, feed
from test_paper_pilot import SAMPLE, manifest, papers

from pjt03.editorial import paper_pilot as pilot
from pjt03.editorial.selection import ROOT, Hold

module = runpy.run_path(str(ROOT / "scripts/replay_cloud.py"))
sample = module["sample"]
evaluate = module["evaluate"]
START = date(2026, 12, 1)


def test_only_two_distinct_notes_and_no_future_or_ambiguous_section():
    extra = FEATURE.replace("Marble", "Pine").replace("marble", "pine")
    third = FEATURE.replace("Marble", "Quartz").replace("marble", "quartz")
    data = feed(third + extra + FEATURE)
    assert [i.product for i in sample(data, START, NOW)] == ["Gemini Marble", "Gemini Pine"]
    assert sample(data, START, NOW - timedelta(days=1)) == ()
    assert sample(data, NOW.date() + timedelta(days=1), NOW) == ()
    assert [i.product for i in sample(feed(extra + FEATURE + FEATURE), START, NOW)] == [
        "Gemini Pine"
    ]
    with pytest.raises(ValueError):
        sample(data, START, NOW.replace(tzinfo=None))


@pytest.mark.parametrize("stop", ["select", "article", "check", None])
def test_each_stage_at_most_once_no_original_text_or_question(stop):
    event = pilot.load_batch(papers(), manifest(papers()))[0]
    called = []

    def invoke(e, stage, **payload):
        called.append(stage)
        if stage == stop:
            raise Hold("INVALID_OUTPUT")
        result = SAMPLE["responses"][stage]
        return dict(result, reference=payload["reference"]) if stage == "check" else result

    result = evaluate(event, invoke, "f" * 64, ())
    assert result["state"] == ("HELD" if stop else "VERIFIED")
    assert tuple(called) == module["STAGES"][: len(called)]
    assert called[-1] == (stop or "check")
    assert set(result) <= {"state", "stage", "lecture", "claims", "reason"}


def test_unreadable_section_does_not_release_a_partial_day():
    assert sample(feed(FEATURE + "<h3>Feature</h3>"), START, NOW) == ()


def test_unrelated_note_stops_after_one_selection():
    event = pilot.load_batch(papers(), manifest(papers()))[0]
    calls = []

    def invoke(e, stage, **payload):
        calls.append(stage)
        return dict(
            SAMPLE["responses"]["select"],
            primary=None,
            related=[],
            topic=None,
            relation=None,
            strength="該当なし",
            evidence=None,
            condition=None,
            deadline=None,
            deadline_evidence=None,
            nearest_topic=None,
            proximity="低",
        )

    assert evaluate(event, invoke, "f" * 64, ()) == {"stage": "select", "state": "EXCLUDED"}
    assert calls == ["select"]


@pytest.mark.parametrize(
    ("incomplete", "reason"), [(False, "CONTRADICTION"), (True, "UNCHECKED_TEXT")]
)
def test_incomplete_reply_is_not_counted_as_judge_rejection(incomplete, reason):
    event = pilot.load_batch(papers(), manifest(papers()))[0]

    def invoke(e, stage, **payload):
        result = SAMPLE["responses"][stage]
        if stage != "check":
            return result
        first, *rest = result["claims"]
        claims = [dict(first, verdict="矛盾"), *rest]
        return dict(reference=payload["reference"], claims=claims[:-1] if incomplete else claims)

    result = evaluate(event, invoke, "f" * 64, ())
    assert (result["stage"], result["state"], result["reason"]) == ("check", "HELD", reason)
    assert result["check_origin"] == ("validation" if incomplete else "judge")


@pytest.mark.parametrize(
    ("origin", "patch"),
    [
        ("judge", {"verdict": "前提不足"}),
        ("validation", {"verdict": "妥当", "premise_ids": []}),
    ],
)
def test_premise_required_distinguishes_judge_and_validation(origin, patch):
    event = pilot.load_batch(papers(), manifest(papers()))[0]

    def invoke(e, stage, **payload):
        result = SAMPLE["responses"][stage]
        if stage != "check":
            return result
        items = result["claims"]
        target = next(
            (i for i, item in enumerate(items) if item["kind"] == "inference"),
            None,
        )
        assert target is not None, "SAMPLE check claims must include an inference claim"
        patched = [dict(item, **patch) if i == target else item for i, item in enumerate(items)]
        return dict(reference=payload["reference"], claims=patched)

    result = evaluate(event, invoke, "f" * 64, ())
    assert (
        result["stage"],
        result["state"],
        result["reason"],
        result["check_origin"],
    ) == ("check", "HELD", "PREMISE_REQUIRED", origin)
