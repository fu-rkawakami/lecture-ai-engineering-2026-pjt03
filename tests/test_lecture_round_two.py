"""Offline integrity checks only. No claim about live model quality."""

import json
from dataclasses import asdict

import pytest
from lecture_round_two import ORIGINAL, ROUND_TWO, comparison_request, paired_trials, split_record

from pjt03.common.config import Hold
from pjt03.editorial import claims, mechanisms
from pjt03.editorial.response import parse_response


def test_fixed_comparison():
    pairs = list(paired_trials())
    assert len(pairs) == 16
    assert len({case.name for case in ROUND_TWO}) == 8
    assert {case.name for case in ROUND_TWO if case.short} == {"bulletin-b", "record-a", "record-b"}
    for case in ROUND_TWO:
        assert {order for _, item, order in pairs if item == case} == {
            ("baseline", "candidate"),
            ("candidate", "baseline"),
        }
        assert case.topic == ORIGINAL[case.name].topic
        assert case.lecture == ORIGINAL[case.name].lecture
        if case.name.startswith(("paper-", "release-")):
            assert len(case.facts) > len(ORIGINAL[case.name].facts)
        # Stub a reviewer decision to test serialization, not the match itself.
        baseline, candidate = [
            comparison_request(case, arm, match="一致", evidence=(1,))
            for arm in ("baseline", "candidate")
        ]
        data = json.loads(candidate[1])
        assert data.pop("lecture_mechanism") == mechanisms.lookup(case.selection())
        assert data == json.loads(baseline[1])
        assert "lecture_mechanism" not in baseline[0]
        assert "優先する目的" in candidate[0] and "優先する目的" not in baseline[0]
        assert "両方の選択" in candidate[0]
        if case.name.startswith("bulletin-"):
            assert ("速報。" in candidate[0]) == case.short


@pytest.mark.parametrize(
    "match,indices",
    [
        ("曖昧", (1,)),
        ("なし", ()),
        ("一致", ()),
        ("一致", (-1,)),
        ("一致", (True,)),
        ("一致", (500,)),
    ],
)
def test_ambiguous_or_unsubstantiated_match_stops_both_arms(match, indices):
    for arm in ("baseline", "candidate"):
        with pytest.raises(Hold) as exc:
            comparison_request(ROUND_TWO[0], arm, match=match, evidence=indices)
        assert exc.value.reason == "TOPIC_REVIEW"


def test_fee_is_an_input_not_a_generated_summary():
    with_fee = split_record(with_fee=True)
    without = split_record(with_fee=False)
    assert with_fee.facts[1:] == without.facts[1:]
    assert "固定料金" in with_fee.facts[0]
    assert "固定料金" not in "".join(without.facts)
    assert "固定料金" in ORIGINAL["record-b"].facts[1]
    assert "標準処理" not in ORIGINAL["record-a"].facts[0]
    assert "標準処理" in ROUND_TWO[-2].facts[0]


def test_record_question_routing_and_abstention():
    case = ROUND_TWO[-2]
    selection = case.selection()
    draft = case.sample("利用量を入力と出力に分けて考える。")
    prompt, raw = case.request(
        "question", topic=case.topic, criteria=claims.criteria(selection), draft=asdict(draft)
    )
    assert "choices" in prompt and "5項目だけ" not in prompt
    assert json.loads(raw)["topic"] == case.topic
    for reply, reason in (("{}", "MODEL_ABSTAINED"), ("[]", "INVALID_OUTPUT")):
        with pytest.raises(Hold) as exc:
            parse_response(reply, "question")
        assert exc.value.reason == reason


def test_blind_matching_same_topic_different_facts():
    from lecture_round_two import OTHER_CONCEPT, review_input

    first = review_input(ROUND_TWO[0])
    control = review_input(OTHER_CONCEPT)
    assert set(first) == {"facts", "topic", "definition"}
    assert first["topic"] == control["topic"]
    assert first["definition"] == control["definition"]
    assert first["facts"] != control["facts"]
    with pytest.raises(Hold):
        comparison_request(OTHER_CONCEPT, "candidate", match="一致", evidence=(0,))


def test_precision_controls_without_replacement():
    from fractions import Fraction

    from lecture_round_two import SEARCH_PROBES, search_probe

    changes = []
    for counts in SEARCH_PROBES:
        case = search_probe(counts)
        assert case not in ROUND_TWO
        prompt, data = case.request(lesson_trial=case.selection())
        assert "lecture_mechanism" in prompt
        assert "補充" in json.loads(data)["lecture_mechanism"]["holds_when"]
        relevant, total, lost, excluded = counts
        before = Fraction(relevant, total)
        if total == excluded:
            changes.append(None)
            continue
        after = Fraction(relevant - lost, total - excluded)
        assert (after > before) == (Fraction(lost, excluded) < before)
        changes.append(after - before)
    assert changes == [0, Fraction(1, 4), 0, Fraction(-1, 4), None]


def test_search_limit_diagnostics_are_balanced_and_separate():
    from lecture_round_two import search_limit_probes

    rows = list(search_limit_probes())
    assert len(rows) == 8
    for arm in ("baseline", "candidate"):
        variants = {name: pair for key, name, pair in rows if key == arm}
        assert set(variants) == {"original", "topic", "facts", "format"}
        prompt, data = variants["original"]
        assert variants["topic"][0] == prompt + "\n論点は探索の停止条件。"
        assert variants["topic"][1] == variants["format"][1] == data
        assert "速報。" in prompt and "速報。" not in variants["format"][0]
        assert variants["facts"][0] == prompt and variants["facts"][1] != data
        assert json.loads(data)["source_data"]["facts"] == list(ORIGINAL["bulletin-b"].facts)
        for instruction, payload in variants.values():
            assert len(instruction.encode()) + len(payload) + 512 + 32 <= 8192


def test_department_retrieval_condition_is_explicit_only_in_revised_input():
    revised = next(c for c in ROUND_TWO if c.name == "bulletin-a")
    assert revised.facts[:-1] == ORIGINAL["bulletin-a"].facts
    assert "no replacements" in revised.facts[-1]
    assert "six relevant" in revised.facts[-1]


def test_common_price_basis_keeps_each_amount_and_unit_together():
    from pjt03.editorial.checks import unmatched_facts

    case = next(c for c in ROUND_TWO if c.name == "record-a")
    prompt, _ = comparison_request(case, "candidate", match="一致", evidence=(1,))
    assert "各数値から単位を切り離さず" in prompt
    basis = "Standard pricing is $2 per million input tokens and $8 per million output tokens."
    assert unmatched_facts("百万トークン当たりの米ドル単価は、入力が2、出力が8である。", basis)
    assert not unmatched_facts("百万トークン当たり、入力が2ドル、出力が8ドルである。", basis)
    assert unmatched_facts("百万トークン当たり、入力が8ドル、出力が2ドルである。", basis)
