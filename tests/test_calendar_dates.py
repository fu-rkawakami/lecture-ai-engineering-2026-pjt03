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
