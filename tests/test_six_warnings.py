"""Six-field review boundaries with authored drafts and fixed replies only."""

from dataclasses import asdict, replace

import pytest
from test_six_notation import FIELDS, SEL

from pjt03.editorial.checks import parse_article, six_article
from pjt03.editorial.claims import findings, reference, sentences, verify_claims
from pjt03.editorial.paper_pilot import generate_selected
from pjt03.editorial.selection import Hold
from pjt03.editorial.units import tag_sentences


def case(source="資料", other="予備資料", extra="補足", legacy=False, **fields):
    story = replace(SEL.event.lead, facts=(source, other, extra))
    sel = replace(SEL, event=replace(SEL.event, stories=(story,)))
    body = dict(FIELDS, **fields)
    if legacy:
        body.pop("detail")
        draft = parse_article(body)
    else:
        draft = six_article(body, sel, ())
    rows = []
    for line in tag_sentences(sentences(draft)):
        fact = line.field not in ("explanation", "focus")
        refs = ["S002" if line.field == "summary" else "S001"] if fact else ["A01"]
        verdict = dict(
            kind="fact" if fact else "inference",
            verdict="一致" if fact else "妥当",
            evidence=refs,
            reason="架空の判定。",
        )
        rows.append(dict(tag=line.tag, verdicts=[verdict]))
    return draft, sel, ("test",), dict(reference=reference(sel, draft, ("test",)), claims=rows)


def verdict(args, i):
    return args[-1]["claims"][i]["verdicts"][0]


@pytest.mark.parametrize("i,refs", [(3, []), (4, ["A01"])])
def test_review_premise_only(i, refs):
    args = case()
    verdict(args, i).update(verdict="前提不足", evidence=refs)
    proof = verify_claims(*args)
    (warning,) = proof.warnings
    assert warning["code"] == "PREMISE_SHORTAGE" and not warning["citations"]
    assert warning["references"] == (["S001"] if refs else [])
    assert not findings(*args)
    assert proof.claims[i].verdict == "前提不足"
    for bad in ["A88", "A05", "S001"]:
        verdict(args, i)["evidence"] = [bad]
        with pytest.raises(Hold):
            verify_claims(*args)


@pytest.mark.parametrize(
    "source,title",
    [("The total was 40.", "40件を集計"), ("1,300", "計1,300件"), ("総数40、対象30", "40件中30件")],
)
def test_count_same_bare_values(source, title):
    (w,) = verify_claims(*case(source, title=title)).warnings
    assert w["code"] == "NUMBER_MISMATCH" and w["citations"] == ["S001"]


@pytest.mark.parametrize(
    "source,title",
    [
        ("40% and 40", "40件"),
        ("40 kg", "40件"),
        ("40 dollars", "40件"),
        ("40 years", "40件"),
        ("40-50", "40件"),
        ("40 to 50", "40件"),
        ("40", "40人"),
        ("40", "41件"),
        ("40", "40件と5人"),
        ("40", "40件と40%"),
        ("40", "40円"),
        ("40", "40日"),
        ("40", "40〜50件"),
        ("40", "40台と41件"),
        ("In 2026 records increased.", "2026件"),
        ("Orion 3 models", "3件"),
        ("The total. Another 40.", "40件"),
    ],
)
def test_all_detected_numeric_issues_are_reviewed(source, title):
    proof = verify_claims(*case(source, title=title + "を記録"))
    assert [w["code"] for w in proof.warnings] == ["NUMBER_MISMATCH"]


@pytest.mark.parametrize("i", range(5))
@pytest.mark.parametrize("refs", [[], ["S002"]])
def test_fact_shortage_in_every_checked_field(i, refs):
    args = case()
    verdict(args, i).update(kind="fact", verdict="不足", evidence=refs)
    (w,) = verify_claims(*args).warnings
    assert w["code"] == "FACT_SHORTAGE" and w["citations"] == refs and w["claim"] == i
    verdict(args, i)["evidence"] = ["S001", "S099"]
    with pytest.raises(Hold, match="BAD_REFERENCE"):
        verify_claims(*args)


@pytest.mark.parametrize("i", range(3))
@pytest.mark.parametrize("decision", ["妥当", "前提不足"])
def test_inference_in_fact_only_fields_is_a_structural_hold(i, decision):
    args = case()
    verdict(args, i).update(kind="inference", verdict=decision, evidence=["A04"])
    verdict(args, 3).update(kind="fact", verdict="不足", evidence=[])
    with pytest.raises(Hold):
        verify_claims(*args)


@pytest.mark.parametrize("i", [0, 3])
def test_missing_required_reference_still_holds(i):
    args = case("40", title="40件を計測")
    verdict(args, i)["evidence"] = []
    with pytest.raises(Hold, match="EVIDENCE_REQUIRED" if not i else "PREMISE_REQUIRED"):
        verify_claims(*args)
    args = case(legacy=True)
    verdict(args, i).update(verdict="不足" if not i else "前提不足", evidence=[])
    with pytest.raises(Hold):
        verify_claims(*args)


def test_each_shortage_and_machine_reason_has_its_own_claim():
    args = case("40人", "42件", explanation="集計した42件を比べたい。")
    rows = args[-1]["claims"][3]["verdicts"]
    rows[0].update(verdict="前提不足", evidence=["A04"])
    for refs in [[], ["S001"]]:
        rows.append(dict(kind="fact", verdict="不足", evidence=refs, reason="架空の不足。"))
    proof = verify_claims(*args)
    assert [(w["claim"], w["code"]) for w in proof.warnings] == [
        (3, "FACT_SHORTAGE"),
        (3, "NUMBER_MISMATCH"),
        (4, "FACT_SHORTAGE"),
        (4, "NUMBER_MISMATCH"),
        (5, "PREMISE_SHORTAGE"),
    ]
    assert proof.warnings[1]["references"] == ["S002"]
    assert not proof.warnings[1]["citations"]
    assert proof.warnings[3]["citations"] == ["S001"]
    assert proof.warnings[4]["references"] == ["S001"]
    rows.append(dict(rows[-1], verdict="矛盾"))
    with pytest.raises(Hold, match="CONTRADICTION"):
        verify_claims(*args)


@pytest.mark.parametrize(
    "source,phrase",
    [
        ("40人", "40件"),
        ("$3", "4ドル"),
        ("2026-06-02", "2026年6月3日"),
        ("精度30%と40%", "30%〜40%"),
        ("総計10件", "１，２００件"),
        ("20 GB", "21 GB"),
    ],
)
def test_numeric_highlights(source, phrase):
    args = case(source, title="公表値は" + phrase)
    (w,) = verify_claims(*args).warnings
    assert [args[0].title[a:b] for a, b in w["spans"]] == [phrase]
    assert w["code"] == "NUMBER_MISMATCH" and w["category"]


def test_inference_shortage_with_a_number():
    args = case(focus="精度90%を比べる。")
    verdict(args, 4).update(verdict="前提不足", evidence=[])
    assert [w["code"] for w in verify_claims(*args).warnings] == [
        "PREMISE_SHORTAGE",
        "NUMBER_MISMATCH",
    ]


@pytest.mark.parametrize("position,negative", [(1, "矛盾"), (2, "矛盾"), (3, "飛躍"), (4, "飛躍")])
def test_any_hard_hold_wins(position, negative):
    args = case("40", title="計40件")
    verdict(args, position)["verdict"] = negative
    verdict(args, 3 if position == 4 else 4)["verdict"] = "前提不足"
    for _ in range(2):
        with pytest.raises(Hold):
            verify_claims(*args)
        assert [x["category"] for x in findings(*args)] == [negative]
        args[-1]["claims"].reverse()


def test_only_six_and_no_rewrite():
    with pytest.raises(Hold):
        verify_claims(*case("40", title="計40件", legacy=True))
    draft, sel, _, reply = case("40", title="計40件")
    verdict((reply,), 3).update(verdict="前提不足", evidence=[])
    calls = []

    def invoke(event, stage, **fields):
        calls.append(stage)
        return dict(FIELDS, title=draft.title) if stage == "article" else reply

    row = {}
    generate_selected(sel, row, "test", invoke, (), six=True, auto_repair=True)
    assert calls == ["article", "check"] and row["article"] == asdict(draft)
    assert row["status"] == "DRAFT" and len(row["proof"]["warnings"]) == 2
    assert "auto_repair" not in row
    assert "warnings" not in asdict(verify_claims(*case()))


def machine_case(phrase="two-GPU", measurement="utilization 2%", name="GPU"):
    args = case(
        f"The host uses all four of the machine's GPUs despite the {phrase} restriction.",
        measurement,
        "Uncited 2, 4.",
        detail=f"割当は2 {name}でマシン全体は4 GPUだった。",
    )
    verdict(args, 2)["evidence"] = ["S001", "S002"]
    return args


def test_warning_keeps_both_citations_and_numeric_spans():
    args = machine_case()
    (warning,) = verify_claims(*args).warnings
    assert warning["code"] == "NUMBER_MISMATCH" and warning["citations"] == ["S001", "S002"]
    assert warning["spans"] == [[3, 4], [15, 16]]
    verdict(args, 4)["verdict"] = "飛躍"
    with pytest.raises(Hold, match="INVALID_INFERENCE"):
        verify_claims(*args)
    assert verify_claims(*machine_case("two-Array", name="Array")).warnings


@pytest.mark.parametrize("same_paragraph", [False, True])
def test_translated_duration_outside_the_cited_tag(same_paragraph):
    a, b = "The trial started.", "It took two weeks."
    args = case(
        a + " " + b if same_paragraph else a,
        "Other." if same_paragraph else b,
        title="試験に2週間かかった。",
    )
    (warning,) = verify_claims(*args).warnings
    assert warning["category"] == "OUTSIDE_EVIDENCE"
    assert warning["citations"] == ["S001"]
    assert warning["references"] == ["S002"]
    verdict(args, 0)["evidence"] = ["S002"]
    assert not findings(*args)
    assert not getattr(verify_claims(*args), "warnings", ())


def test_legacy_duration_outside_evidence_cannot_trigger_rewrite():
    from pjt03.editorial.claims import EvidenceGap

    args = case(
        "The trial started.", "It took two weeks.", title="試験に2週間かかった。", legacy=True
    )
    with pytest.raises(EvidenceGap) as caught:
        verify_claims(*args)
    assert caught.value.category == "OUTSIDE_EVIDENCE:S002"
