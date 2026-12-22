"""Replay with in-memory fixtures only, never creating a live grant."""

import runpy
from datetime import date, timedelta

import pytest
from test_cloud_notes import FEATURE, NOW, feed
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_operations_cloud import job as job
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
    assert result["premise_check"] == dict(
        field="explanation", category=("JUDGE_PREMISE" if origin == "judge" else "MISSING_PREMISE")
    )


def repair_trial(*, first="不足", repeat=False, unchanged=False, malformed=False, save_fails=False):
    from copy import deepcopy
    from dataclasses import replace

    event = replace(pilot.load_batch(papers(), manifest(papers()))[0], routes=("cloud_notes",))
    calls = []
    saved = {}
    private = "これは照合用だけの個別の理由です"

    def save(phase, finding):
        assert phase not in saved
        if save_fails:
            raise Hold("PERMISSION_CHANGED")
        saved[phase] = finding

    def invoke(e, stage, **payload):
        phase = payload.get("repair_phase")
        calls.append((stage, phase))
        assert private not in str(payload)
        result = deepcopy(SAMPLE["responses"][stage])
        if stage == "article" and phase == "repair":
            assert saved["initial"]["text"] == payload["repair_request"]["feedback"]["text"]
            if not unchanged:
                result["title"] += "の検証"
        if stage == "check":
            result["reference"] = payload["reference"]
            if phase == "initial" and first:
                result["claims"][0].update(verdict=first, reason=private)
                if malformed:
                    result["claims"].pop()
            if phase == "repair" and repeat:
                result["claims"][0].update(verdict="矛盾", reason="修正後にも不一致がある")
        return result

    outcome = module["evaluate_repair"](event, invoke, "f" * 64, (), save=save)
    assert private not in str(outcome)
    assert SAMPLE["responses"]["article"]["summary"] not in str(outcome)
    assert (
        calls
        == [
            ("select", None),
            ("article", "initial"),
            ("check", "initial"),
            ("article", "repair"),
            ("check", "repair"),
        ][: len(calls)]
    )
    return outcome, calls, saved


@pytest.mark.parametrize("repeat", [False, True])
def test_replay_rechecks_only_once_and_retains_private_diagnostics(repeat):
    result, calls, saved = repair_trial(repeat=repeat)
    assert len(calls) == 5 and result["phase"] == "repair"
    assert result["initial"]["origin"] == "judge"
    assert result["initial"]["code"] == "EVIDENCE_REQUIRED"
    assert saved["initial"]["judge_reason"] == "これは照合用だけの個別の理由です"
    assert saved["initial"]["text"] == "検索の正答率が上昇。"
    if repeat:
        assert result["state"] == "HELD" and result["reason"] == "CONTRADICTION"
        assert saved["repair"]["judge_reason"] == "修正後にも不一致がある"
    else:
        assert result["state"] == "VERIFIED" and result["claims"] > 0
        assert set(saved) == {"initial"}


@pytest.mark.parametrize(
    "options,state,n,reason",
    [
        ({"first": None}, "VERIFIED", 3, None),
        ({"malformed": True}, "HELD", 3, "UNCHECKED_TEXT"),
        ({"save_fails": True}, "HELD", 3, "PERMISSION_CHANGED"),
        ({"unchanged": True}, "HELD", 4, "EVIDENCE_REQUIRED"),
    ],
)
def test_replay_does_not_force_a_repair_or_spend_on_an_unchanged_draft(options, state, n, reason):
    result, calls, saved = repair_trial(**options)
    assert (result["state"], len(calls), result.get("reason")) == (state, n, reason)
    assert bool(saved) == bool(result.get("unchanged")) == (n == 4)


@pytest.fixture
def findings(job):
    from test_cloud_notes import DAY
    from test_operations_cloud import register

    from pjt03.operations import cloud_updates

    desk, journal = job
    key = register(desk)
    desk.clock.advance(3600)
    (event,), _ = cloud_updates.collect(desk, DAY, journal)
    revision = desk.store.get("SETUP", "READY")["revision"]
    cache = module["FindingCache"](desk, "abc", DAY, key, revision)
    return cache, cache.writer(event), event


def test_private_deadline_from_start_and_no_overwrite(findings):
    from pjt03.adapters.dynamo import Conflict
    from pjt03.daily.retention import expire

    cache, write, _ = findings
    desk = cache.desk
    data = dict(text="架空の対象文", judge_reason="架空の指摘")
    write("initial", dict(data, other="不要"))
    assert cache.read("repair") is None
    with pytest.raises(Conflict):
        write("initial", data)
    desk.clock.advance(3599)
    write("repair", data)
    assert cache.read("initial") == cache.read("repair") == data
    desk.clock.advance(1)
    for phase in ("initial", "repair"):
        with pytest.raises(Hold):
            cache.read(phase)
    expire(desk.store, desk.now())
    assert not list(desk.store.query("CACHE", cache.prefix))


def test_withdrawal_or_suspension_blocks_private_diagnostics(findings):
    from test_operations_cloud import remove

    cache, write, event = findings
    data = dict(text="記事", judge_reason=None)
    write("initial", data)
    cache.desk.store.commit(dict(pk="NEWS", sk=event.event_id, state="HIDDEN"))
    with pytest.raises(Hold):
        cache.read("initial")
    remove(cache.desk, cache.rule_id)
    with pytest.raises(Hold):
        write("repair", data)


@pytest.mark.parametrize("which", ["source", "publication"])
def test_shorter_source_or_publication_limit_takes_priority(findings, which):
    from dataclasses import replace

    from pjt03.common.clock import millis

    cache, _, event = findings
    desk = cache.desk
    end = millis(desk.now()) + 30_000
    story = event.lead
    if which == "source":
        story = replace(story, source=replace(story.source, expires_at=end))
    else:
        story = replace(story, published_at=end - 72 * 3600_000)
    event = type(event)(event.event_id, (story,), routes=event.routes)
    write = cache.writer(event)
    value = dict(text="架空の対象文", judge_reason=None)
    write("initial", value)
    desk.clock.advance(29)
    assert cache.read("initial") == value
    desk.clock.advance(1)
    with pytest.raises(Hold):
        write("repair", value)
    desk.clock.advance(1)
    with pytest.raises(Hold):
        cache.read("initial")


def test_setup_revision_change_blocks_private_lookup(findings):
    cache, write, _ = findings
    write("initial", dict(text="記事", judge_reason="指摘"))
    store = cache.desk.store
    store.commit(store.get("SETUP", "READY"))
    with pytest.raises(Hold):
        cache.read("initial")
    with pytest.raises(Hold):
        write("repair", dict(text="修正", judge_reason=None))


def test_replay_heading_is_opt_in_and_append_only():
    (old,) = sample(feed(), START, NOW)
    (fresh,) = sample(feed(), START, NOW, include_heading=True)
    assert fresh.facts == (*old.facts, old.title)
    assert fresh.url == old.url


def test_replay_distinguishes_replaced_findings_from_a_pass():
    passed, _, _ = repair_trial()
    held, _, _ = repair_trial(repeat=True)
    assert passed["repair_comparison"] == dict(resolved=1, persisting=0, added=0)
    assert held["repair_comparison"] == dict(resolved=1, persisting=0, added=1)
    for kw in (dict(unchanged=True), dict(malformed=True), dict(first=None)):
        assert "repair_comparison" not in repair_trial(**kw)[0]


@pytest.mark.parametrize("repair", [False, True])
def test_replay_holds_an_unreferenced_match_before_repair(repair):
    event = pilot.load_batch(papers(), manifest(papers()))[0]
    calls = []

    def invoke(event, stage, **fields):
        calls.append(stage)
        result = SAMPLE["responses"][stage]
        if stage != "check":
            return result
        head, *rest = result["claims"]
        return dict(reference=fields["reference"], claims=[dict(head, evidence=[]), *rest])

    args = event, invoke, "f" * 64, ()
    if repair:
        result = module["evaluate_repair"](*args, save=lambda *_: pytest.fail("malformed"))
    else:
        result = module["evaluate"](*args)
    assert calls == ["select", "article", "check"]
    assert result["state"] == "HELD" and result["check_origin"] == "validation"
    assert result["evidence_gap"] == "MISSING_EVIDENCE_REF"


def test_report_number_location_without_original_values():
    event = pilot.load_batch(papers(), manifest(papers()))[0]

    def invoke(e, stage, **payload):
        result = SAMPLE["responses"][stage]
        if stage == "article":
            return dict(result, summary=result["summary"].replace("84%", "97%"))
        return dict(result, reference=payload["reference"]) if stage == "check" else result

    result = evaluate(event, invoke, "f" * 64, ())
    assert result["state"] == "HELD"
    assert result["reason"] == "NUMBER_MISMATCH"
    assert result["check_origin"] == "validation"
    assert result["number_issue"] == dict(
        field="summary", sentence=2, kind="fact", category="VALUE_UNMATCHED"
    )
    assert "97" not in str(result) and "Kairo" not in str(result)


def test_daily_coverage_counts_once_without_exporting_the_note():
    first = NOW.date()
    last = first + timedelta(days=3)
    observed = NOW + timedelta(days=4)
    report = module["coverage"](feed(), first, last, observed)
    assert report["invalid_days"] == 0
    assert report["distinct_observed"] == 1
    assert [row["fresh"] for row in report["days"]] == [1, 1, 1, 0]
    assert [row["first"] for row in report["days"]] == [1, 0, 0, 0]
    assert all(word not in str(report) for word in ("Gemini", "region", "https://"))


def test_daily_coverage_never_converts_invalid_or_future_data_to_zero():
    first = NOW.date()
    last = first + timedelta(days=3)
    observed = NOW + timedelta(days=4)
    run = module["coverage"]
    report = run(feed(FEATURE + FEATURE), first, last, observed)
    assert report["invalid_days"] == 3
    assert [row["first"] for row in report["days"]] == [None, None, None, 0]
    for start, end, at in [
        (first - timedelta(days=1), last, observed),
        (first, last, NOW),
        (first, last, observed.replace(tzinfo=None)),
        (last, first, observed),
        (first, first + timedelta(days=366), observed + timedelta(days=400)),
    ]:
        with pytest.raises(ValueError):
            run(feed(), start, end, at)
