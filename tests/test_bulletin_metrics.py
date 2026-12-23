"""Check matched denominators, blinded labels, and sharing of billable calls."""

import pytest

from scripts.bulletin_metrics import PASS, _classify, _truth, summarize


def trial():
    rows = []
    for i in range(12):
        rows.append(dict(slot=i, status="ok", steps={"select": {"micros": 1}}, result="EXCLUDED"))
    for i, (wrong, (field, pos)) in enumerate(
        (wrong, change or ("summary", 1)) for wrong, change in _truth()
    ):
        old = dict(reason=PASS)
        new = dict(reason="CONTRADICTION", field=field, sentence=pos) if wrong else old
        rows.append(dict(slot=i + 12, status="ok", steps={}, result=dict(old=old, new=new)))
    return rows


def test_fail_closed_on_duplicate_and_missing():
    rows = trial()
    for invalid in (rows[:-1], rows + [rows[1]], rows[:-1] + [rows[1]]):
        with pytest.raises(ValueError, match="incomplete"):
            summarize(invalid)
    metrics = summarize(rows[::-1])
    assert metrics["controls"] == {
        "old": {"miss": 6, "accepted": 6},
        "new": {"detected": 6, "accepted": 6},
    }
    assert metrics["arms"]["base"]["per_pass_micros"] is None
    assert metrics["actual_micros"] == {"openai": 12, "google": 0}


def test_partial_reuses_first_draft_not_full_rewrite_cost():
    rows = trial()
    hold = "INVALID_INFERENCE"
    held = dict(initial=hold, final=hold, targeted=True)
    passed = dict(initial=hold, final=PASS, targeted=True)
    for i in (0, 1):
        rows[i]["steps"].update(
            {
                name: {"micros": cost}
                for name, cost in {
                    "basis_article": 15,
                    "basis_check": 10,
                    "basis_repair_article": 14,
                    "basis_repair_check": 9,
                    "partial_repair_article": 4,
                    "partial_repair_check": 6,
                    "judge_check": 7,
                }.items()
            }
        )
        rows[i]["result"] = dict(
            base=held,
            length=held,
            basis=held if i else passed,
            partial=passed if i else held,
            judge={"reason": PASS},
        )
    rows[0]["result"]["basis"]["initial_chars"] = 300
    m = summarize(rows)
    assert m["arms"]["partial"]["median_chars"] == 300
    assert m["changes"]["partial"] == {"gained": 1, "lost": 1}
    assert m["arms"]["partial"]["micros"] == 12 + 2 * (15 + 10 + 4 + 6)
    assert m["arms"]["basis"]["micros"] == 12 + 2 * (15 + 10 + 14 + 9)
    assert m["actual_micros"] == {"openai": 12 + 2 * (10 + 9 + 6 + 7), "google": 2 * (15 + 14 + 4)}
    assert m["judge_pairs"] == dict(matched=2, before=1, after=2, invalid=0, gained=1, lost=0)
    assert m["arms"]["partial"]["final"] == {hold: 1, PASS: 1, "EXCLUDED": 10}


def test_wrong_location_and_invalid_replies_never_count_as_detections():
    loc = ("summary", 2)
    assert (
        _classify(dict(reason="CONTRADICTION", field="summary", sentence=1), True, loc)
        == "other_hold"
    )
    assert _classify(dict(reason="UNCHECKED_TEXT", invalid=True), True, loc) == "invalid"
    assert _classify(dict(reason="NUMBER_MISMATCH"), True, loc) == "numeric"
    assert _classify(dict(reason="CONTRADICTION"), False, None) == "false_hold"


def test_supplement_counts_only_targeted_cases_and_actual_changes():
    from scripts.bulletin_metrics import revision_summary

    rows = [
        dict(status="ok", slot=i, steps={}, result={"basis": {"targeted": False}}) for i in range(6)
    ]
    rows[0].update(
        steps={"basis_check": {"micros": 4}, "partial_repair_check": {"micros": 3}},
        result={
            "basis": dict(targeted=True, final=PASS, outside_edits=2),
            "partial": dict(targeted=True, final="INVALID_OUTPUT"),
        },
    )
    result = revision_summary(rows)
    assert result["eligible"] == 1
    assert result["partial"]["micros"] == 3
    assert result["partial"]["measured"] == 0
    assert result["basis"]["outside_edits"] == 2
    with pytest.raises(ValueError):
        revision_summary(rows[:-1])


def test_scoring_rejects_changed_records_and_reordered_controls():
    from pjt03.common.config import digest, encoded
    from scripts.bulletin_metrics import _verified_rows

    data = {"kind": "bulletin-stages-20261223", "pins": ["wrong"] * 24, "rows": trial()}
    with pytest.raises(ValueError, match="control mismatch"):
        _verified_rows({**data, "sha256": digest(encoded(data))})
    with pytest.raises(ValueError, match="record changed"):
        _verified_rows({**data, "sha256": "wrong"})


@pytest.mark.parametrize("fault", [None, "miss", "initial", "cost", "lost", "unchanged", "invalid"])
def test_generation_recommendation_compares_to_base_with_unchanged_judge(fault):
    rows = trial()
    if fault != "miss":
        for row in rows[12:]:
            row["result"]["old"] = row["result"]["new"]
    if fault == "invalid":
        rows[12]["result"]["old"] = {"invalid": True}
    for i in range(3):
        held = dict(initial="NUMBER_MISMATCH", final="NUMBER_MISMATCH", targeted=False)
        passed = dict(initial=PASS, final=PASS, targeted=False)
        candidate = (
            held if (fault == "lost" and i == 0) or (fault == "unchanged" and i > 0) else passed
        )
        if fault == "initial":
            candidate = dict(candidate, initial="NUMBER_MISMATCH")
        rows[i]["result"] = dict(
            base=passed if not i else held, length=passed, basis=candidate, partial=candidate
        )
        rows[i]["steps"].update(
            base_article={"micros": 2}, basis_article={"micros": 100 if fault == "cost" else 2}
        )
    decision = summarize(rows[::-1])["recommendation"]
    assert decision["promote"] is (fault is None)
    assert decision["gained"] == (0 if fault == "unchanged" else 2)
    assert decision["lost"] == int(fault == "lost")
