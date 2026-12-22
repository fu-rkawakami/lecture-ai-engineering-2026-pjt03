"""Synthetic measurements for the optional related-lecture feature."""

import pytest

from pjt03.evaluation import ratio
from pjt03.evaluation.__main__ import report
from pjt03.evaluation.metrics import lecture_sets


def row(event, accepted, primary, related=None, valid=None):
    return dict(
        event=event,
        accepted=accepted,
        primary=primary,
        related=[] if related is None else related,
        related_valid=valid,
    )


def sample(*rows):
    return dict(reference="human", labels_fixed_at=1, first_run_at=2, rows=list(rows))


def test_primary_alternatives_and_separately_judged_related_explanations():
    data = sample(
        row("a", [4, 13], 13, [6], True),
        row("b", [2], 4, [2], False),  # related cannot rescue an incorrect primary
        row("c", [3], 3, [5]),
        row("d", [4], 0),
        row("e", [8], None),
        row("f", [], 0),
        row("g", [], 1),
        row("h", [], None),
    )
    result = report(dict(mode="synthetic", lecture_sets=data))
    assert result["metrics"]["lecture_sets"] == dict(
        reference="human",
        primary_hit=ratio(2, 5),
        false_accept=ratio(1, 3),
        undecided=2,
        undecided_out=1,
        related_shown=ratio(3, 8),
        related_judged=ratio(2, 3),
        related_precision=ratio(1, 2),
        related_unjudged=1,
    )


def test_no_related_lecture_or_no_judgment_is_not_perfect_precision():
    data = sample(row("a", [], 0))
    data["reference"] = "assisted"
    result = lecture_sets(data)
    assert result["reference"] == "assisted"
    assert result["primary_hit"] == result["related_judged"] == ratio(0, 0)
    assert result["related_precision"] == ratio(0, 0)
    result = lecture_sets(sample(row("b", [1], 1, [13])))
    assert result["related_precision"] == result["false_accept"] == ratio(0, 0)
    assert result["related_unjudged"] == 1


@pytest.mark.parametrize(
    "bad",
    [
        row("a", [1, 1], 1),
        row("a", [0], 1),
        row("a", [14], 1),
        row("a", [True], 1),
        row("a", [1], False),
        row("a", [1], 14),
        row("a", [1], 1, [1]),
        row("a", [1], 1, [2, 3]),
        row("a", [1], 1, [0]),
        row("a", [1], 1, [14]),
        row("a", [1], 1, [2], 1),
        row("a", [1], 1, [], True),
        row("a", [1], 0, [2]),
        row("a", [1], None, [2]),
    ],
)
def test_impossible_measurement_is_rejected(bad):
    with pytest.raises(ValueError):
        lecture_sets(sample(bad))


def test_match_formal_accuracy_mapping_for_rejected_and_undecided():
    rejected = lecture_sets(sample(row("outside", [], None)))
    assert rejected["undecided_out"] == 0
    assert lecture_sets(sample(row("pending", [], 0)))["undecided_out"] == 1


def test_labels_must_precede_first_run_and_events_must_be_unique():
    a = row("a", [1], 1)
    for data in (
        sample(),
        sample(a, a),
        dict(sample(a), labels_fixed_at=2),
        dict(sample(a), first_run_at=0),
    ):
        with pytest.raises(ValueError):
            lecture_sets(data)
