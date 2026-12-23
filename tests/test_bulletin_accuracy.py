"""No reference answers or operational verdicts in the source audit request."""

import json
from dataclasses import asdict

import pytest
from test_bulletin_policy import EDITION, example, reply

from scripts.bulletin_accuracy import AUDIT, audit, compare
from scripts.compare_bulletins import _trial


def test_blind_comparison_includes_first_rejected_draft():
    sel, draft = example()
    seen = set()

    def send(label, request):
        assert label not in seen
        seen.add(label)
        prompt, wire = request
        data = json.loads(wire)
        if label.endswith("_article"):
            fields = asdict(draft)
            if "repair" in label:
                fields["explanation"] = "人員を増やした影響も考えられる。"
            if label.startswith("basis"):
                return dict(basis=[dict(ref=1, quote=sel.event.lead.facts[1])], draft=fields)
            return fields
        if label.endswith("_check"):
            return reply(data, reject=label == "basis_check")
        assert prompt == AUDIT and set(data) == {"source", "sentences"}
        assert data["source"] == list(sel.event.lead.facts)
        assert all(set(x) == {"field", "sentence", "text"} for x in data["sentences"])
        return dict(
            verdicts=[
                dict(
                    sentence=x["sentence"],
                    label="scope" if label == "basis_initial_audit" and i == 1 else "supported",
                )
                for i, x in enumerate(data["sentences"])
            ]
        )

    result = compare(sel, "fictional", (), EDITION, send, _trial)
    assert set(x for x in seen if x.endswith("_audit")) == {
        "base_initial_audit",
        "basis_initial_audit",
        "basis_repair_audit",
    }
    assert result["base"]["first"] == result["base"]["last"]
    assert result["basis"]["first"] != result["basis"]["last"]
    assert draft.title not in str(result)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        [dict(sentence=0, label="unknown")],
        [dict(sentence=0, label="comment")],
        [dict(sentence=False, label="supported")],
    ],
)
def test_invalid_is_not_accurate(bad):
    assert audit(
        ["source"],
        [dict(sentence=0, field="title", text="article")],
        lambda *_: dict(verdicts=bad),
        "a",
    ) == {"invalid": True}


def fixed_rows():
    from pjt03.editorial.claims import sentences
    from scripts.bulletin_metrics import _truth
    from scripts.editorial_controls import controls

    rows = [dict(slot=i, status="ok", result="EXCLUDED", steps={}) for i in range(12)]
    for i, ((wrong, change), (_, _, _, article)) in enumerate(
        zip(_truth(), controls(), strict=True)
    ):
        flags = [[part["field"], "supported"] for part in sentences(article)]
        if wrong:
            flags[change[1]][1] = "contradiction"
        rows.append(dict(slot=i + 12, status="ok", result=dict(flags=flags), steps={}))
    return rows


def test_score_uses_matched_denominators_even_when_pass_counts_differ():
    from scripts.bulletin_fidelity_metrics import score
    from scripts.bulletin_metrics import PASS

    rows = fixed_rows()
    good = {"flags": [["title", "supported"], ["discussion", "comment"]]}
    bad = {"flags": [["title", "supported"], ["summary", "scope"]]}
    repaired = dict(initial="REJECTED", final=PASS, first=bad, last=good)
    ok = dict(initial=PASS, final=PASS, first=good, last=good)
    missed = dict(initial=PASS, final=PASS, first=bad, last=bad)
    rows[0]["result"] = dict(base=missed, basis=repaired)
    rows[1]["result"] = dict(
        base=ok,
        basis=dict(initial=PASS, final=PASS, first={"invalid": True}, last={"invalid": True}),
    )
    rows[2]["result"] = dict(
        base=dict(initial="REJECTED", final="OUTPUT_LIMIT", first=bad, last=None), basis=ok
    )
    rows[0]["steps"]["basis_repair_article"] = {"micros": 20}
    rows[2]["steps"]["base_repair_article"] = {"micros": 30}
    report = score(rows[::-1])
    assert report["repairs"] == {"base": {"unscored": 1}, "basis": {"flagged_to_clean": 1}}
    assert report["costs"] == {"article": 50}
    assert report["controls"] == {"accepted": 6, "detected": 6}
    assert report["first"]["paired"]["n"] == 2
    assert report["last"]["paired"]["n"] == 1
    assert report["last"]["paired"]["gained"] == 1
    assert report["last"]["basis"]["invalid"] == 1
    assert report["last"]["basis"]["passed"]["clean"] == 2
    assert report["last"]["basis"]["passed"]["factual"] == 2
    assert report["last"]["base"]["missing"] == 10
    assert report["last"]["base"]["passed"]["issues"] == {"scope": 1}
    assert report["last"]["base"]["passed"]["fields"] == {"summary": 1}
    assert report["last"]["base"]["passed"]["factual_by_field"] == {"title": 2, "summary": 1}
    assert report["last"]["paired_passed"]["base"]["clean"] == 0
    with pytest.raises(ValueError, match="incomplete"):
        score(rows[:-1] + rows[:1])


def test_audit_error_is_distinct_from_a_miss_or_incorrect_location():
    from scripts.bulletin_fidelity_metrics import _grade_control

    assert _grade_control({"invalid": True}, True, ("summary", 1)) == "invalid"
    issue = {"flags": [["title", "scope"], ["summary", "supported"]]}
    assert _grade_control(issue, True, ("summary", 1)) == "other"
    assert _grade_control(issue, False, None) == "false_hold"
    assert _grade_control({"flags": [["title", "supported"]]}, True, ("title", 0)) == "miss"
