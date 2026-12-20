"""N02. Calendar dates are single evidence values, never reusable count fragments."""

import pytest

from pjt03.editorial.checks import quantities, unmatched_facts


@pytest.mark.parametrize(
    "basis",
    [
        "Released on April 23, 2026.",
        "Released 23 Apr 2026",
        "Apr. 23, 2026",
        "Release date: 2026-04-23",
        "2026年04月23日公表",
    ],
)
def test_grounded_calendar_date(basis):
    assert not unmatched_facts("２０２６年４月２３日に発表。", basis)


@pytest.mark.parametrize(
    ("text", "basis"),
    [
        ("2026年4月22日", "April 23, 2026"),
        ("23日間", "April 23, 2026"),
        ("23日間", "2026年4月23日"),
        ("2026年4月23日", "2026年4月22日と2026年5月23日"),
        ("2026年4月23日", "2026 releases, 4 models and 23 days"),
        ("2026年4月23日", "v2026.4.23"),
        ("2026年4月23日", "v2026-04-23"),
        ("2026年4月23日", "April 23,\n2026"),
        ("2026年2月29日", "2026年2月29日"),
        ("2026年4月23日に42件", "April 23, 2026 with 24 requests."),
    ],
)
def test_reject_unsupported_date_or_measure(text, basis):
    assert unmatched_facts(text, basis)


def test_date_and_durations_keep_separate_units():
    assert not unmatched_facts("2024年2月29日から23日間", "February 29, 2024 for 23 days")
    assert quantities("2026年4月23日", measured_only=True) == {("2026-04-23", "日付")}
    assert unmatched_facts("2026年4月23日から23日間", "April 23, 2026")


@pytest.mark.parametrize(
    "basis", ["Sept. 23, 2026", "23 Sept 2026", "2026年 9月 23日", "2026年の9月23日"]
)
def test_date_variants_are_one_calendar_value(basis):
    assert not unmatched_facts("2026年9月23日", basis)
    assert unmatched_facts("2026年9月22日", basis)
    assert unmatched_facts("23日間", basis)


@pytest.mark.parametrize(
    ("claim", "basis"),
    [
        ("4月30日に提供終了。", "Retired after 30 days in version 4."),
        ("2026年の4月23日に発表。", "2026 releases, 4 models and 23 days"),
        ("2026年4月", "2026 releases and 4 models"),
        ("23日間", "4月23日"),
        ("4月23日", "April 23, 2026"),
        ("April 23", "23 versions"),
        ("2026年4月23日", "2026年 4月\n23日"),
    ],
)
def test_partial_dates_never_supply_quantities(claim, basis):
    assert unmatched_facts(claim, basis)


@pytest.mark.parametrize(
    "suffix", ["目処に公開", "目途に配信", "間際に発表", "目標", "目安", "目前", "間近"]
)
def test_words_starting_with_me_or_ma_do_not_change_the_date(suffix):
    assert not unmatched_facts("2026年4月30日" + suffix, "Planned for April 30, 2026.")
    assert unmatched_facts("2026年4月30日" + suffix, "Planned for April 29, 2026.")


def test_synthetic_date_pairs():
    import json
    from pathlib import Path

    pairs = json.loads((Path(__file__).parent / "fixtures/news/calendar-pairs.json").read_text())
    assert len({row[0] for row in pairs}) == len(pairs) == 12
    for label, basis, supported, changed in pairs:
        assert not unmatched_facts(supported, basis), label
        assert unmatched_facts(changed, basis), label


@pytest.mark.parametrize(
    "phrase",
    [
        "18日目",
        "18日ごと",
        "3月18日",
        "18日あたり",
        "18日に発表",
        "18日から",
        "18日間際",
        "18日間近",
        "18日間隔",
    ],
)
def test_an_eighteen_day_trial_does_not_support_other_units(phrase):
    assert unmatched_facts(phrase, "An 18-day trial began on March 3, 2029.")


@pytest.mark.parametrize("source", ["An 8-18-day trial", "An 18-daylight experiment"])
def test_range_or_unit_prefix_cannot_support_a_duration(source):
    assert unmatched_facts("18日間の試験", source)


def test_date_labels_must_match_explicit_roles_in_evidence():
    basis = "公開日は2026年1月5日。更新日は2026年2月1日。"
    assert unmatched_facts("更新日は2026-01-05。", basis)
    assert unmatched_facts("公開日：２０２６年２月１日。", basis)
    assert not unmatched_facts("更新日は2026年2月1日。", basis)
    assert not unmatched_facts("更新日は2026年1月5日。", basis + "別の記事の更新日は2026年1月5日。")
    assert not unmatched_facts("更新日は2026年1月5日。", "初版は2026年1月5日。")


def test_role_mismatch_has_its_own_review_reason():
    from pjt03.editorial.checks import evidence_quantities
    from pjt03.editorial.claims import NumberMismatch

    evidence = "受付開始日は2026年2月10日、締切日は2026年2月12日。"
    missing = unmatched_facts("締切日は2026年2月10日。", evidence)
    error = NumberMismatch(
        {"field": "summary", "sentence": 0},
        "fact",
        missing,
        evidence_quantities(evidence),
        [evidence],
    )
    assert error.detail["category"] == "DATE_ROLE_MISMATCH"


def test_same_role_for_different_phases():
    source = "受付開始日は2027年8月1日、審査開始日は2027年9月1日"
    assert unmatched_facts("審査開始日は2027年8月1日", source)
    assert not unmatched_facts("審査開始日は2027年9月1日", source)
    assert not unmatched_facts("開始日は2027年8月1日", source)
    assert unmatched_facts("14日に公表", "A 14-day trial.")


def test_swapped_date_does_not_hide_unrelated_number():
    from types import SimpleNamespace

    from pjt03.editorial.claims import _issues

    lead = SimpleNamespace(facts=["開始日は2026年2月10日、締切日は2026年2月12日。定員30人。"])
    claim = SimpleNamespace(
        field="summary",
        sentence=0,
        kind="fact",
        verdict="一致",
        evidence=(0,),
        text="締切日は2026年2月10日、定員40人。",
    )
    assert [issue.detail["category"] for _, issue in _issues(lead, [claim])] == [
        "DATE_ROLE_MISMATCH",
        "VALUE_UNMATCHED",
    ]
