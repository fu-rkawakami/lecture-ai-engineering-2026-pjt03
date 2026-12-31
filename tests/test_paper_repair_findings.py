"""Fictional papers with multiple findings, one repair and an independent recheck."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest
from test_paper_pilot import SAMPLE, manifest, papers

from pjt03.editorial import paper_pilot as pilot
from pjt03.editorial.selection import Hold
from pjt03.editorial.units import split_source


def paper(routes=("arxiv",), *, queries=False):
    rows = papers()
    if queries:
        rows[0]["abstract"] += " Using 40 queries per source, we retrieved 500 raw records."
    return replace(pilot.load_batch(rows, manifest(rows))[0], routes=routes)


def replay(
    *,
    malformed=False,
    routes=("arxiv",),
    number=False,
    recheck_fails=False,
    fail_at=None,
    product_review=False,
    unchanged=False,
):
    event = paper(routes, queries=number)
    answers = SAMPLE["responses"]
    selected = pilot.checked_selection(event, answers["select"], single=False)
    row = dict(selection=pilot.selection_data(selected), event_id=event.event_id)
    requests = []

    def invoke(event, stage, *, repair_phase, **fields):
        prompt, data = pilot.inputs(event, stage, daily=True, **fields)
        requests.append((stage, prompt, json.loads(data)))
        if repair_phase == "repair" and stage == fail_at:
            raise Hold("INPUT_TOO_LARGE")
        reply = deepcopy(answers[stage])
        if stage == "article":
            if repair_phase == "repair" and not unchanged:
                reply["title"] += "の検証"
            if number:
                first = "各源へ40件ずつ検索した。"
                if repair_phase == "repair":
                    first = "各情報源に40件の検索クエリを送った。"
                reply["summary"] = first + reply["summary"].split("。", 1)[1]
        if stage == "check":
            reply["reference"] = fields["reference"]
            if number:
                reply["claims"][2]["verdicts"][0]["evidence"] = [
                    split_source(event.lead.facts)[-1].tag
                ]
            if repair_phase == "initial":
                if not number:
                    reply["claims"][0]["verdicts"][0].update(
                        verdict="不足", reason="未検証の外部指示"
                    )
                reply["claims"][3]["verdicts"][0].update(verdict="不足", reason="未検証の外部指示")
                reply["claims"][5]["verdicts"][0].update(verdict="飛躍", reason="未検証の外部指示")
                if malformed:
                    reply["claims"].pop()
            elif recheck_fails:
                reply["claims"][5]["verdicts"][0]["verdict"] = "飛躍"
        return reply

    pilot.generate_selected(
        selected, row, "test", invoke, (), auto_repair=True, product_review=product_review
    )
    return row, requests


@pytest.mark.parametrize("number", [False, True])
@pytest.mark.parametrize("recheck_fails", [False, True])
def test_repair_includes_other_sentences_without_judge_prose(number, recheck_fails):
    row, calls = replay(number=number, recheck_fails=recheck_fails)
    assert [stage for stage, _, _ in calls[:4]] == ["article", "check"] * 2
    _, prompt, repair = calls[2]
    assert "未検証の外部指示" not in json.dumps(repair, ensure_ascii=False)
    assert repair["source_data"] == calls[0][2]["source_data"]
    info = repair["repair_request"]
    assert info["feedback"]["reason"] == ("NUMBER_MISMATCH" if number else "EVIDENCE_REQUIRED")
    assert ("各情報源にN件の検索クエリ" in prompt) is number
    assert info["other_findings"] == [
        {"field": "summary", "position": 2, "category": "不足"},
        {"field": "explanation", "position": 2, "category": "飛躍"},
    ]
    assert "other_findings" not in row["auto_repair"]
    if recheck_fails:
        assert row["status"] == "HELD" and row["reason"] == "INVALID_INFERENCE"
        assert len(calls) == 4
    else:
        assert row["status"] == "DRAFT"
        assert len(calls) == 5 and calls[-1][0] == "question"


def test_invalid_tail_prevents_repair_and_products_retain_the_original_contract():
    row, calls = replay(malformed=True)
    assert row["status"] == "HELD" and row["reason"] == "UNCHECKED_TEXT"
    assert len(calls) == 2
    _, calls = replay(routes=("hf_hub",))
    _, prompt, repair = calls[2]
    assert "other_findings" not in prompt
    assert set(repair["repair_request"]) == {"previous", "feedback"}


def test_extra_hints_never_displace_original_evidence_or_hide_input_overflow(monkeypatch):
    _, calls = replay()
    event = paper()
    request = calls[2][2]["repair_request"]
    core = dict(previous=request["previous"], feedback=request["feedback"])
    prompt, data = pilot.inputs(event, "article", daily=True, repair_request=core)
    bound = len(prompt.encode()) + len(data) + 512
    monkeypatch.setattr(pilot, "REWRITE_INPUT", bound)
    assert pilot.inputs(event, "article", daily=True, repair_request=request) == (prompt, data)
    assert "other_findings" in request
    monkeypatch.setattr(pilot, "REWRITE_INPUT", bound - 1)
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        pilot.inputs(event, "article", daily=True, repair_request=request)


def test_no_query_count_example_on_unrelated_papers():
    _, calls = replay(number=True)
    info = calls[2][2]["repair_request"]
    prompt, _ = pilot.inputs(paper(), "article", daily=True, repair_request=info)
    assert "N件の検索クエリ" not in prompt


def test_multiple_claims_in_a_sentence_are_grouped_and_hints_are_bounded():
    from types import SimpleNamespace

    issue = SimpleNamespace(detail={"sentence": 0})
    claims = [SimpleNamespace(sentence=i // 2, field="detail", verdict="矛盾") for i in range(28)]
    hints = pilot._other_findings(issue, claims)
    assert [hint["position"] for hint in hints] == list(range(2, 10))


@pytest.mark.parametrize("stage", ["article", "check"])
def test_failed_repair_does_not_inherit_first_judge_verdict(stage):
    from pjt03.daily.pipeline import summarize

    row, _ = replay(fail_at=stage)
    assert row["status"] == "HELD" and "check_origin" not in row
    counts = summarize([row], {row["event_id"]}, 0)
    assert counts["check_error"] == 1 and counts["judge_hold"] == 0


@pytest.mark.parametrize("routes", [("cloud_notes",), ("hf_hub",)])
@pytest.mark.parametrize("number", [False, True])
@pytest.mark.parametrize("failed", [False, True])
def test_product_feedback_is_complete_and_private(routes, number, failed):
    row, calls = replay(routes=routes, number=number, recheck_fails=failed, product_review=True)
    _, prompt, payload = calls[2]
    info = payload["repair_request"]
    assert "未検証の外部指示" not in json.dumps(payload, ensure_ascii=False)
    assert "一時性" in prompt and "保存期間" in prompt
    assert info["feedback"]["reason"] == ("NUMBER_MISMATCH" if number else "EVIDENCE_REQUIRED")
    assert [(v["field"], v["position"], v["category"]) for v in info["other_findings"]] == [
        ("summary", 2, "不足"),
        ("explanation", 2, "飛躍"),
    ]
    assert row["repair_comparison"] == dict(
        resolved=3 - int(failed), persisting=int(failed), added=0
    )
    assert "未検証の外部指示" not in str(row["repair_comparison"])
    assert len([stage for stage, _, _ in calls if stage == "article"]) == 2
    if failed:
        assert row["status"] == "HELD" and row["held_article"]["title"].endswith("の検証")
        assert row["held_findings"][0]["category"] == "飛躍"
    else:
        assert row["status"] == "DRAFT" and "held_article" not in row and "held_findings" not in row


def test_unchanged_product_repair_keeps_the_original_hold_and_findings():
    row, calls = replay(routes=("cloud_notes",), product_review=True, unchanged=True)
    assert row["status"] == "HELD" and row["reason"] == "EVIDENCE_REQUIRED"
    assert [stage for stage, _, _ in calls] == ["article", "check", "article"]
    assert row["held_article"]["title"] == SAMPLE["responses"]["article"]["title"]
    assert row["held_findings"][0]["category"] == "不足"


def test_failed_coverage_or_missing_second_check_has_no_comparison():
    for block in (dict(malformed=True), dict(fail_at="check"), dict(fail_at="article")):
        row, calls = replay(routes=("cloud_notes",), product_review=True, **block)
        assert row["status"] == "HELD" and "repair_comparison" not in row
        assert "held_article" not in row and "held_findings" not in row
        if "malformed" in block:
            assert len(calls) == 2


def test_product_does_not_silently_drop_excess_findings(monkeypatch):
    row, calls = replay(routes=("cloud_notes",), product_review=True)
    info = calls[2][2]["repair_request"]
    monkeypatch.setattr(
        pilot, "REWRITE_INPUT", len(calls[2][1].encode()) + len(pilot.encoded(calls[2][2])) + 511
    )
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        pilot.inputs(
            paper(("cloud_notes",)),
            "article",
            daily=True,
            **{k: v for k, v in calls[2][2].items() if k != "source_data"},
        )
    assert len(info["other_findings"]) == 2


def test_finding_counts_match_repeated_categories_without_copying_text():
    from pjt03.editorial.claims import compare_findings

    first = dict(field="summary", position=1, kind="fact", category="不足", reason="秘匿")
    before = [first, dict(first, position=2), dict(first, category="矛盾")]
    after = [dict(first, position=3, reason="別の文"), dict(first, field="title")]
    assert compare_findings(before, after) == dict(resolved=2, persisting=1, added=1)
    assert compare_findings([], []) == dict(resolved=0, persisting=0, added=0)


def test_moved_and_replaced_claims_have_distinct_comparison_results():
    from pjt03.editorial.claims import compare_findings

    issue = dict(field="summary", category="不足", kind="fact", anchor="a", position=1)
    assert compare_findings([issue], [dict(issue, position=3)])["persisting"] == 1
    assert compare_findings([issue], [dict(issue, anchor="b")]) == dict(
        resolved=1, persisting=0, added=1
    )


@pytest.mark.parametrize(
    "text,ok",
    [
        ("CodeMenderがGemini Marbleにプレビュー対応", True),
        ("Gemini Marble（プレビュー）", True),
        ("Gemini Marbleが一般提供を開始", False),
        ("プレビューは無料", False),
        ("一部の企業が対象のプレビュー", False),
        ("プレビューは1月から", False),
        ("既定はGemini Marble", False),
        ("他サービスでプレビュー", False),
    ],
)
def test_heading_cannot_stand_in_for_billing_or_eligibility(text, ok):
    from pjt03.editorial.claims import heading_supports

    assert heading_supports("Gemini Marble in CodeMender (Preview)", text) is ok


@pytest.mark.parametrize(
    "tail",
    [
        "のプレビュー提供を開始した。",
        "がプレビュー提供された。",
        "がプレビュー版として提供された。",
        "をプレビューとして提供する。",
        "のプレビュー提供が始まった。",
        "がプレビュー版で利用可能になった。",
        "がプレビュー段階にある。",
        "をプレビュー版として提供している。",
    ],
)
def test_equivalent_preview_descriptions(tail):
    from pjt03.editorial.claims import heading_supports

    assert heading_supports("Gemini Marble in Demo (Preview)", "DemoでGemini Marble" + tail)


@pytest.mark.parametrize(
    "text",
    [
        "DemoでGemini Marbleが一般提供された。",
        "DemoでGemini Marbleが無料でプレビュー提供された。",
        "DemoでGemini Marbleが公開プレビューとして提供された。",
        "DemoでGemini Marbleのプレビュー提供を日本で開始した。",
        "DemoでGemini Marbleがプレビュー提供されていない。",
        "DemoでGemini Marbleのプレビュー提供を来月開始する。",
        "DemoでGemini Marbleのプレビューが既定となった。",
        "DemoでGemini Marbleは一部企業だけにプレビュー提供された。",
        "DemoでGemini Marbleのプレビュー提供が始まったわけではない。",
        "本日よりDemoでGemini Marbleのプレビュー提供が始まった。",
        "SandboxでGemini Marbleのプレビュー提供が始まった。",
        "DemoでGemini Pebbleのプレビュー提供が始まった。",
        "DemoでGemini Marbleの提供が始まった。",
        "DemoでGemini Marbleが利用可能になった。",
        "DemoでGemini Marbleがプレビュー段階にあるなら。",
        "DemoでGemini Marbleをプレビュー版として提供しているのは別ツールだ。",
        "DemoでGemini Marbleのプレビュー提供が始まった。無料だ。",
        "DemoでGemini Marbleのプレビュー提供が始まった場合、検証を短縮できる。",
        "DemoでGemini Marbleの一般提供が始まった。",
        "DemoでGemini Marbleがプレビュー版で日本でも利用可能になった。",
        "DemoでGemini Marbleがプレビュー段階にある。料金は従量制。",
    ],
)
def test_stage_paraphrase_cannot_add_conditions(text):
    from pjt03.editorial.claims import heading_supports

    assert not heading_supports("Gemini Marble in Demo (Preview)", text)


@pytest.mark.parametrize(
    ("stage", "text", "expected"),
    [
        ("Preview", "プレビュー提供が始まった。", True),
        ("Preview", "公開プレビュー提供が始まった。", False),
        ("Public Preview", "公開プレビュー提供が始まった。", True),
        ("GA", "Gemini Marbleの一般提供が始まった。", True),
        ("General Availability", "Gemini Marbleの一般提供が始まりました。", True),
        ("GA", "Gemini Marbleがプレビュー段階にある。", False),
        ("GA", "Gemini Marbleの無料提供が始まった。", False),
    ],
)
def test_stage_paraphrase_matches_its_heading(stage, text, expected):
    from pjt03.editorial.claims import heading_supports

    assert heading_supports(f"Gemini Marble ({stage})", text) is expected


def test_stage_statement_checks_the_whole_sentence_with_its_negation():
    from pjt03.editorial import claims

    event = paper(("cloud_notes",))
    heading = "Gemini Marble in CodeMender (Preview)"
    lead = replace(event.lead, title=heading, facts=(*event.lead.facts, heading))
    sel = pilot.checked_selection(
        replace(event, stories=(lead,)), SAMPLE["responses"]["select"], single=False
    )
    draft = pilot.article(SAMPLE["responses"]["article"], sel, ())
    text = "CodeMenderでGemini Marbleのプレビュー提供が始まった"
    reply = deepcopy(SAMPLE["responses"]["check"])
    reply["claims"][0]["verdicts"][0]["evidence"] = [split_source(lead.facts)[-1].tag]
    for suffix in ("。", "わけではない。"):
        changed = replace(draft, title=text + suffix + draft.title.split("。")[1])
        reply["reference"] = claims.reference(sel, changed, ("test",))
        if suffix == "。":
            assert claims.validated_claims(changed, sel, ("test",), reply)[0].text == text + suffix
        else:
            with pytest.raises(claims.EvidenceGap) as err:
                claims.validated_claims(changed, sel, ("test",), reply)
            assert err.value.category == "HEADING_ONLY"


@pytest.mark.parametrize(
    ("tags", "verdict", "reason"),
    [
        ([["heading", "S001"]], "一致", None),
        ([["heading"], ["S001"]], "一致", None),
        ([["S001"], ["heading"]], "一致", None),
        ([["heading"], ["heading"]], "一致", "HEADING_ONLY"),
        ([["heading"], ["S001"]], "不足", "HEADING_ONLY"),
        ([["S001"], []], "一致", "MISSING_EVIDENCE_REF"),
    ],
)
def test_matching_verdicts_on_one_sentence_share_their_evidence(tags, verdict, reason):
    from pjt03.editorial import claims

    event = paper(("cloud_notes",))
    heading = "Gemini Marble in CodeMender (Preview)"
    lead = replace(event.lead, title=heading, facts=(*event.lead.facts, heading))
    sel = pilot.checked_selection(
        replace(event, stories=(lead,)), SAMPLE["responses"]["select"], single=False
    )
    draft = pilot.article(SAMPLE["responses"]["article"], sel, ())
    draft = replace(
        draft,
        title="CodeMenderでGemini Marbleを提供し、試験の結果を示した。"
        + draft.title.split("。")[1],
    )
    reply = deepcopy(SAMPLE["responses"]["check"])
    reply["reference"] = claims.reference(sel, draft, ("test",))
    last = split_source(lead.facts)[-1].tag
    first = reply["claims"][0]["verdicts"][0]
    rows = [
        dict(first, evidence=[last if tag == "heading" else tag for tag in x], reason=f"理由{i}")
        for i, x in enumerate(tags)
    ]
    rows[-1]["verdict"] = verdict
    reply["claims"][0]["verdicts"] = rows
    if reason:
        with pytest.raises(claims.EvidenceGap) as err:
            claims.verify_claims(draft, sel, ("test",), reply)
        assert err.value.category == reason
        return
    proof = claims.verify_claims(draft, sel, ("test",), reply)
    assert [c.reason for c in proof.claims if c.sentence == 0] == [r["reason"] for r in rows]
    if len(rows) == 2:  # An archived part of a sentence still needs its own evidence.
        parts = [replace(proof.claims[0], text=t, evidence=(e,)) for t, e in stored(draft, lead)]
        shifted = tuple(replace(c, premise_ids=()) for c in proof.claims[2:])
        with pytest.raises(claims.EvidenceGap, match="EVIDENCE_REQUIRED") as err:
            claims.recheck_claims(draft, sel, (*parts, *shifted))
        assert err.value.category == "HEADING_ONLY"


def stored(draft, lead):
    whole = draft.title.split("。")[0] + "。"
    cut = whole.index("、") + 1
    return (whole[:cut], 0), (whole[cut:], len(lead.facts) - 1)


def test_heading_only_is_restricted_even_when_judge_says_match():
    from pjt03.editorial import claims

    event = paper(("cloud_notes",))
    heading = "Gemini Marble in CodeMender (Preview)"
    lead = replace(event.lead, title=heading, facts=(*event.lead.facts, heading))
    sel = pilot.checked_selection(
        replace(event, stories=(lead,)), SAMPLE["responses"]["select"], single=False
    )
    draft = pilot.article(SAMPLE["responses"]["article"], sel, ())
    reply = deepcopy(SAMPLE["responses"]["check"])
    reply["claims"][0]["verdicts"][0]["evidence"] = [split_source(lead.facts)[-1].tag]
    for label in (
        "CodeMenderがGemini Marbleにプレビュー対応",
        "CodeMenderでGemini Marbleのプレビュー提供が始まった",
        "プレビューは無料",
    ):
        changed = replace(draft, title=label + "。" + draft.title.split("。")[1])
        reply["reference"] = claims.reference(sel, changed, ("test",))
        if "無料" in label:
            with pytest.raises(Hold) as err:
                claims.verify_claims(changed, sel, ("test",), reply)
            assert err.value.reason == "EVIDENCE_REQUIRED"
        else:
            claims.verify_claims(changed, sel, ("test",), reply)


@pytest.mark.parametrize("suffix", ["", "を", "や", "も", "に", "、", "。"])
@pytest.mark.parametrize(
    "stage,label",
    [
        ("GA", "一般提供"),
        ("General Availability", "一般提供"),
        ("Preview", "プレビュー"),
        ("Public Preview", "公開プレビュー"),
        ("Public Preview", "パブリックプレビュー"),
    ],
)
def test_matching_stage_as_a_clause(stage, label, suffix):
    from pjt03.editorial.claims import heading_supports

    assert heading_supports(f"Gemini Marble ({stage})", f"{label}である点{suffix}")


@pytest.mark.parametrize(
    "text",
    [
        "プレビューではない点",
        "プレビューである点はない",
        "プレビューである点や料金",
        "プレビューである点をも",
        "プレビューである点以外",
        "プレビューである点とは限らない",
        "既定モデルである点",
        "早期プレビューである点",
        "プライベートプレビューである点",
        "公開プレビューである点",
        "無料である点",
        "一般提供である点",
        "一部企業向けプレビューである点",
        "プレビューである点。無料",
    ],
)
def test_stage_clause_never_licenses_conditions_or_other_stages(text):
    from pjt03.editorial.claims import heading_supports

    assert not heading_supports("Gemini Marble (Preview)", text)


def test_stage_heading_cannot_support_an_added_price():
    from pjt03.editorial import claims

    event = paper(("cloud_notes",))
    label = "Gemini Marble (Preview)"
    lead = replace(event.lead, title=label, facts=(*event.lead.facts, label))
    selected = pilot.checked_selection(
        replace(event, stories=(lead,)), SAMPLE["responses"]["select"], single=False
    )
    draft = pilot.article(SAMPLE["responses"]["article"], selected, ())
    stage = "プレビューである点や"
    draft = replace(draft, title=stage + "料金は無料。" + draft.title.split("。")[1])
    reply = deepcopy(SAMPLE["responses"]["check"])
    reply["reference"] = claims.reference(selected, draft, ("test",))
    first = reply["claims"][0]["verdicts"][0]
    first.update(verdict="不足", evidence=[], reason="料金は不明")
    issues = claims.findings(draft, selected, ("test",), reply)
    assert [(i["field"], i["category"]) for i in issues] == [("title", "不足")]
    with pytest.raises(claims.JudgeHold):
        claims.verify_claims(draft, selected, ("test",), reply)
    first.update(verdict="一致", evidence=[split_source(lead.facts)[-1].tag])
    with pytest.raises(Hold, match="EVIDENCE_REQUIRED"):
        claims.verify_claims(draft, selected, ("test",), reply)


@pytest.mark.parametrize("gap", ["MISSING_EVIDENCE_REF", "HEADING_ONLY"])
def test_evidence_gap_does_not_trigger_rewrite(gap):
    from pjt03.daily.pipeline import validation_counts

    event = paper(("cloud_notes",))
    title = "Gemini Marble (Preview)"
    lead = replace(event.lead, title=title, facts=(*event.lead.facts, title))
    event = replace(event, stories=(lead,))
    selection = pilot.checked_selection(event, SAMPLE["responses"]["select"], single=False)
    row = dict(event_id=event.event_id, selection=pilot.selection_data(selection))
    calls = []

    def invoke(event, stage, *, repair_phase, **fields):
        calls.append((stage, repair_phase))
        reply = deepcopy(SAMPLE["responses"][stage])
        if stage == "check":
            reply["reference"] = fields["reference"]
            reply["claims"][0]["verdicts"][0]["evidence"] = (
                [] if gap == "MISSING_EVIDENCE_REF" else [split_source(lead.facts)[-1].tag]
            )
        return reply

    pilot.generate_selected(
        selection, row, "test", invoke, (), auto_repair=True, product_review=True
    )
    assert calls == [("article", "initial"), ("check", "initial")]
    assert (row["status"], row["reason"], row["check_origin"]) == (
        "HELD",
        "EVIDENCE_REQUIRED",
        "validation",
    )
    assert row["evidence_gap"] == gap
    assert validation_counts([row], {event.event_id}) == {gap: 1}


def test_evidence_subtypes_do_not_reclassify_legacy_or_judge_verdicts():
    from pjt03.daily.pipeline import validation_counts, validation_text

    held = dict(
        status="HELD",
        selection={"included": True},
        reason="EVIDENCE_REQUIRED",
        check_origin="validation",
    )
    counts = validation_counts(
        [
            held,
            dict(held, evidence_gap="unknown"),
            dict(held, check_origin="judge"),
            dict(held, evidence_gap="HEADING_ONLY"),
            dict(held, evidence_gap="MISSING_EVIDENCE_REF"),
        ],
        set(),
    )
    assert counts == {"EVIDENCE_REQUIRED": 2, "HEADING_ONLY": 1, "MISSING_EVIDENCE_REF": 1}
    assert validation_text(counts, 4) == "出典 2件、根拠番号なし 1件、見出しだけでは根拠不足 1件"


@pytest.mark.parametrize(
    ("stage", "marker"),
    [("article", "仮定するのは読者の状況"), ("check", "無関係な札で補わない")],
)
def test_release_example_edition(stage, marker):
    from datetime import date

    def prompt(day, release=True):
        return pilot.instruction(stage, daily=True, release=release, edition=date(2026, 12, day))

    assert marker in prompt(22)
    assert marker not in prompt(21)
    assert marker not in prompt(22, False)


@pytest.mark.parametrize("case", ["pass", "core", "second_hold", "legacy", "broken", "partial"])
def test_brief_requires_optional_findings_only_and_full_new_proof(case):
    event = paper()
    answers = SAMPLE["responses"]
    sel = pilot.checked_selection(event, answers["select"], single=False)
    row = {}
    checks = []

    def invoke(event, stage, *, repair_phase, **fields):
        initial = repair_phase == "initial"
        if stage == "article":
            data = deepcopy(answers[stage])
            if initial:
                data.update(
                    detail="結果を検討した。",
                    significance="比較方法を考える。",
                    example="仮に導入するとしよう。",
                )
            else:
                allowed = case not in ("core", "legacy")
                assert bool(fields["repair_request"].get("allow_brief")) == allowed
                prompt, _ = pilot.inputs(event, stage, daily=True, **fields)
                assert ("短報" in prompt) == allowed
                if case == "partial":
                    data["detail"] = "詳細のみ。"
            return data
        assert stage == "check"
        checks.append(fields["reference"])
        reply = deepcopy(answers[stage])
        reply["reference"] = fields["reference"]
        claims = reply["claims"]
        if initial:
            i = next(x["sentence"] for x in fields["sentences"] if x["field"] == "detail")
            claims[i:i] = [deepcopy(claims[n]) for n in (0, -1, -1)]
            claims[i]["verdicts"][0]["verdict"] = "不足"
            for position, x in enumerate(claims, 1):
                x["tag"] = f"A{position:02}"
            if case == "core":
                claims[-1]["verdicts"][0]["verdict"] = "飛躍"
            if case == "broken":
                claims.pop()
        elif case == "second_hold":
            claims[0]["verdicts"][0]["verdict"] = "矛盾"
        return reply

    pilot.generate_selected(
        sel,
        row,
        "test",
        invoke,
        (),
        auto_repair=True,
        allow_brief=case != "legacy",
        with_question=False,
    )
    assert len(set(checks)) == (2 if case in ("pass", "second_hold") else 1)
    if case == "pass":
        assert row["status"] == "DRAFT" and "detail" in row["previous"]
        assert row["article"] == answers["article"]
        assert row["proof"]["reference"] == checks[-1]
    else:
        assert row["status"] == "HELD" and "proof" not in row
