"""Offline N02 checks. The two values in each example differ in meaning."""

from datetime import date

import pytest

from pjt03.editorial.checks import unmatched_facts
from pjt03.editorial.numeric_notation import normalize_measurements
from pjt03.editorial.paper_pilot import inputs
from scripts.check_number_notation import PAIRS, measure


@pytest.mark.parametrize("pair", PAIRS)
def test_daily_checks_both_sides_of_notation_pairs(pair):
    assert not unmatched_facts(pair.faithful, pair.source)
    assert unmatched_facts(pair.changed, pair.source)


@pytest.mark.parametrize("text", ["0.40--−0.62", "−0.23", "$-$0.45", "81--92%", "-0.01"])
def test_normalization_is_idempotent(text):
    assert normalize_measurements(normalize_measurements(text)) == normalize_measurements(text)


def test_compare_counts_each_pair_once():
    results = measure()
    assert sum(results[k, "pairs"] for k in {p.kind for p in PAIRS}) == len(PAIRS)
    assert all(p.faithful != p.changed for p in PAIRS)


@pytest.mark.parametrize(
    ("claim", "basis"),
    [
        ("差は−0.41。", "Difference: $-$0.41."),
        ("スコアは0.53。", "The score was 0.530."),
        ("範囲は0.30〜0.55。", "The interval was 0.30--0.55."),
        ("精度は72%〜87%。", "Accuracy: 72--87%."),
        ("研究者プロフィールは1,202件。", "We examined 1,202 OpenAlex researcher profiles."),
        ("4つの成功条件を特定。", "We identified four empirical success criteria."),
        ("6つの成功要因を特定。", "We found six success factors."),
    ],
)
def test_other_valid_values(claim, basis):
    assert not unmatched_facts(claim, basis)


@pytest.mark.parametrize(
    ("claim", "basis"),
    [
        ("差は0.41。", "Difference: $-$0.41."),
        ("スコアは0.53。", "The score was 0.5301."),
        ("モデルは2.1。", "Version 2.10."),
        ("スコアは0.8。", "Version 0.80."),
        ("範囲は0.55〜0.30。", "The interval was 0.30--0.55."),
        ("精度は72〜87%。", "Accuracy: 72--81% and 82--87%."),
        ("範囲は2〜5。", "Subtract 2--5."),
        ("範囲は2〜5。", "build-2--5."),
        ("範囲は2〜5。", "x=2--5"),
        ("精度は72〜87%。", "Accuracy: 72--87 percentage points."),
        ("登録者は1,202人。", "We examined 1,202 OpenAlex researcher profiles."),
        ("研究者プロフィールは1,202件。", "We examined about 1,202 researcher profiles."),
        ("8件の事例を試した。", "We ran eight cases per day."),
        ("約4つの成功条件。", "We identified four empirical success criteria."),
        ("4つの成功要因。", "We identified four empirical success criteria."),
        ("3つの保持方針。", "We compared thirty three retention policies."),
        ("PDFを31件確認。", "We checked 31 PDFs per minute."),
    ],
)
def test_do_not_lose_sign_unit_scope_or_version(claim, basis):
    assert unmatched_facts(claim, basis)


@pytest.mark.parametrize("release", [True, False])
@pytest.mark.parametrize("early", [True, False])
def test_numeric_judge_uses_same_evidence_and_previous_edition_is_replayable(release, early):
    from test_paper_repair_findings import paper

    event = paper(("bulletin",) if release else ("arxiv",))

    def check(day, *, trial=False):
        return inputs(
            event,
            "check",
            daily=True,
            early=early,
            numeric_trial=trial,
            edition=date(2026, 12, day),
            sentences=[dict(sentence=0, field="summary", text="登録者は2人。")],
        )

    old, before = check(24)
    from pjt03.common.config import Hold

    assert (old, before) == check(25) == check(27)
    with pytest.raises(Hold):
        check(24, trial=True)
    if not early:
        with pytest.raises(Hold):
            check(25, trial=True)
        return
    new, after = check(25, trial=True)
    assert before == after
    assert "プロフィール件数" not in old
    assert "プロフィール件数" in new and "対応が確認できなければ不足" in new


@pytest.mark.parametrize("mode", ["valid", "wrong_subject", "other_evidence", "insufficient"])
def test_profile_count_needs_cited_evidence_and_judge_agreement(mode):
    from dataclasses import replace

    from test_detail_premises import GRANTS, example

    from pjt03.editorial.claims import (
        JudgeHold,
        NumberMismatch,
        reference,
        verify_claims,
    )
    from pjt03.editorial.units import split_source

    draft, sel, reply = example()
    lead = sel.event.lead
    facts = (*lead.facts, "We examined 423 researcher profiles.")
    sel = replace(sel, event=replace(sel.event, stories=(replace(lead, facts=facts),)))
    summary = "研究者は423人。" if mode == "wrong_subject" else "研究者プロフィールは423件。"
    draft = replace(draft, summary=summary)
    reply["reference"] = reference(sel, draft, GRANTS)
    claim = reply["claims"][1]["verdicts"][0]
    if mode != "other_evidence":
        claim["evidence"] = [split_source(facts)[-1].tag]
    if mode == "insufficient":
        claim["verdict"] = "不足"

    def verify():
        return verify_claims(draft, sel, GRANTS, reply)

    if mode == "valid":
        assert verify().refs("summary") == (len(facts) - 1,)
    else:
        expected = dict(
            insufficient=JudgeHold, wrong_subject=NumberMismatch, other_evidence=NumberMismatch
        )
        with pytest.raises(expected[mode]):
            verify()


def test_preserve_literal_duration_range_and_units():
    assert not unmatched_facts("遅延は10〜20ミリ秒。", "遅延は10〜20ミリ秒。")
    assert unmatched_facts("遅延は10〜20秒。", "遅延は10〜20ミリ秒。")
    assert unmatched_facts("遅延は10〜20ミリ秒。", "遅延は10〜15ミリ秒と16〜20ミリ秒。")


@pytest.mark.parametrize(
    ("basis", "faithful", "changed"),
    [
        (
            "A study of 852 researcher profiles, in two groups.",
            "研究者プロフィールは852件。",
            "研究者は852人。",
        ),
        (
            "The four empirical success rates guide the choice.",
            "4つの成功率を使う。",
            "4つの成功要因を使う。",
        ),
        ("The two success rates inform policy.", "2つの成功率を使う。", "2つの成功条件を使う。"),
        ("For the score, $ρ$ = 0.51--0.64.", "相関係数は0.51〜0.64。", "相関係数は0.51〜−0.64。"),
        ("For the score, ρ = 0.30--0.45.", "相関係数は0.3〜0.45。", "相関係数は0.35〜0.45。"),
    ],
)
def test_numeric_context_in_research_prose(basis, faithful, changed):
    assert not unmatched_facts(faithful, basis)
    assert unmatched_facts(changed, basis)


@pytest.mark.parametrize(
    ("basis", "claim"),
    [
        ("An analysis of about 852 researcher profiles.", "研究者プロフィールは852件。"),
        ("The four empirical success rates per group.", "4つの成功率を使う。"),
        ("The three empirical success criteria guide us.", "3つの成功率を使う。"),
        ("A variable xρ = 2--5.", "範囲は2〜5。"),
    ],
)
def test_do_not_infer_totals_or_signed_intervals(basis, claim):
    assert unmatched_facts(claim, basis)
