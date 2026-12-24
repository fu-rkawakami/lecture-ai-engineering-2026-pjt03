"""Fictional examples test execution paths only, never live completion rates."""

import json
from dataclasses import asdict, replace
from datetime import date

import pytest

from pjt03.common.config import Hold
from pjt03.editorial.bulletin_policy import Treatment, article_output, format_for, targets
from pjt03.editorial.paper_pilot import inputs
from scripts.compare_bulletins import compare_selected, judge_once
from scripts.editorial_controls import controls

EDITION = date(2026, 12, 24)


def example():
    _, _, sel, draft = next(
        c for c in controls() if not c[1] and c[2].event.lead.announcement.product == "風待案内"
    )
    return replace(sel, event=replace(sel.event, routes=("bulletin",))), draft


@pytest.mark.parametrize(
    "body,kind",
    [
        ("短い。", "brief"),
        ("A" * 900, "brief"),
        ("A" * 260 + ". B.", "standard"),
        (("A" * 180 + ". ") * 5, "extended"),
    ],
)
def test_format(body, kind):
    assert format_for(("Publisher. " * 100, body)) == kind


@pytest.mark.parametrize(
    "ref,quote",
    [(0, "a" * 8), (False, "a" * 9), (8, "a" * 10), (1, "介入"), (1, "不正な根拠を追加しました")],
)
def test_untraceable_basis(ref, quote):
    s, d = example()
    with pytest.raises(Hold, match="INVALID_BASIS"):
        article_output(
            {"basis": [dict(ref=ref, quote=quote)], "draft": asdict(d)},
            Treatment(basis=True),
            s.event,
            None,
        )


def test_other_routes_unchanged():
    _, _, sel, _ = controls()[0]
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        inputs(
            sel.event,
            "article",
            daily=True,
            early=True,
            edition=EDITION,
            treatment=Treatment(adaptive=True),
        )
    assert inputs(sel.event, "article") == inputs(sel.event, "article", treatment=None)
    for reason, field in [("NUMBER_MISMATCH", "explanation"), ("CONTRADICTION", "summary")]:
        assert not targets({"feedback": dict(reason=reason, field=field)})


def reply(data, reject=False):
    claims = []
    for part in data["sentences"]:
        i = part["sentence"]
        fact = part["field"] in {"title", "summary"}
        claims.append(
            dict(
                sentence=i,
                end=None,
                kind="fact" if fact else "inference",
                evidence=[1 if i == 2 else 0] if fact else [],
                premise_ids=[] if fact else [1, 2],
                verdict="一致" if fact else "飛躍" if reject and i == 3 else "妥当",
                reason="固定応答による検査。",
            )
        )
    return dict(reference=data["reference"], claims=claims)


def test_paired_initial_independent_judge_and_full_recheck():
    s, d = example()
    seen = {}

    def send(label, request):
        assert label not in seen
        seen[label] = request
        prompt, wire = request
        data = json.loads(wire)
        if label.endswith("_article"):
            draft = asdict(d)
            if "repair" in label:
                draft["explanation"] = "人員を増やした影響も考えられる。"
                draft["discussion"] = "どの記録を比べますか？"
            if label.startswith(("basis", "partial")):
                return dict(basis=[dict(ref=1, quote=s.event.lead.facts[1])], draft=draft)
            return draft
        assert "basis" not in data and "draft" not in data
        return reply(data, reject=label == "basis_check")

    stats = compare_selected(s, "fictional", (), EDITION, send)
    assert stats["basis"]["initial"] == "INVALID_INFERENCE"
    assert stats["basis"]["outside_edits"] == 1
    assert stats["partial"]["outside_edits"] == 0
    assert stats["partial"]["final"] == "REVIEW_REQUIRED"
    assert stats["judge"]["reason"] == "REVIEW_REQUIRED"
    assert "partial_article" not in seen and "partial_check" not in seen
    assert "同じ形式で全文" not in seen["partial_repair_article"][0]
    assert seen["partial_repair_check"][1] == seen["judge_check"][1]
    assert seen["partial_repair_check"][0] != seen["judge_check"][0]
    assert len(json.loads(seen["judge_check"][1])["sentences"]) == 6
    assert d.summary not in str(stats)


def test_invalid_judge_is_not_a_detected_error():
    s, d = example()
    res = judge_once(s, d, "grant", EDITION, lambda *_: {}, "control", True)
    assert res["invalid"]


def test_synthetic_revision_blinds_the_judge_and_reuses_the_finding():
    from scripts.compare_bulletins import compare_revision
    from scripts.editorial_controls import revision_examples

    rows = list(revision_examples())
    assert len(rows) == 6
    _, original, _ = next(
        (k, d, s)
        for k, wrong, s, d in controls()
        if not wrong and s.event.lead.announcement.product == "風待案内"
    )
    s, d = next(x for x in rows if x[0].event.lead.announcement.product == "風待案内")
    seen = []

    def send(name, pair):
        seen.append(name)
        data = json.loads(pair[1])
        if name == "basis_check":
            assert original.explanation not in str(data)
            assert d.explanation in str(data)
            return reply(data, reject=True)
        if name.endswith("_article"):
            fields = (
                asdict(original)
                if name.startswith("basis")
                else {"explanation": original.explanation}
            )
            return dict(basis=[dict(ref=1, quote=s.event.lead.facts[1])], draft=fields)
        return reply(data)

    result = compare_revision(s, d, "fictional", (), EDITION, send)
    assert seen == [
        "basis_check",
        "basis_repair_article",
        "basis_repair_check",
        "partial_repair_article",
        "partial_repair_check",
    ]
    assert all(m["final"] == "REVIEW_REQUIRED" for m in result.values())
    assert result["partial"]["outside_edits"] == 0


@pytest.mark.parametrize("size", [259, 260, 900])
def test_replay_distinguishes_short_sources_and_single_paragraphs(size):
    sel, draft = example()
    lead = replace(sel.event.lead, facts=("発表", "A" * size))
    event = replace(sel.event, stories=(lead,))
    policy = Treatment(adaptive=True, basis=True, split_detail=True)
    context = dict(daily=True, early=True, edition=EDITION, treatment=policy)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        inputs(event, "article", **context)
    for fields in ({}, {"repair_request": {"previous": asdict(draft), "feedback": {}}}):
        guide, wire = inputs(event, "article", **context, detail_premises=True, **fields)
        assert ("60〜90字" in guide and "200〜300字" in guide) == (size >= 260)
        assert ("速報。" in guide) == (size < 260)
        assert "split_detail" not in wire.decode() and "detail_premises" not in wire.decode()
        assert "見出し以外は合計250" not in guide
    routine, _ = inputs(event, "article", **dict(context, treatment=Treatment(adaptive=True)))
    assert "速報。" in routine and "200〜300字" not in routine


@pytest.mark.parametrize(
    "detail",
    ["略称。", "同じ文字数ですよ。", "短い。        ", "新機能を提供した。　新機能を提供した。"],
)
def test_replay_holds_short_or_duplicated_detail_even_after_repair(detail):
    sel, _ = example()
    lead = replace(sel.event.lead, facts=("発表", "A" * 300 + ". B."))
    event = replace(sel.event, stories=(lead,))
    policy = Treatment(adaptive=True, basis=True, split_detail=True)
    raw = dict(summary="新機能を提供した。", detail=detail)
    response = dict(basis=[dict(ref=1, quote="A" * 10)], draft=raw)
    for repair in (None, {"previous": raw}):
        with pytest.raises(Hold, match="DETAIL_NOT_DISTINCT"):
            article_output(response, policy, event, repair)
        assert article_output(response, replace(policy, split_detail=False), event, repair) == raw
    raw["detail"] = "設定画面で対象の期間を指定し、その期間の処理履歴を一覧で確認できる。"
    assert article_output(response, policy, event, None) == raw
    del raw["detail"]
    assert article_output(response, policy, event, None) == raw


def test_replay_checks_claims_supported_by_detail_after_generation(monkeypatch):
    from scripts import replay_sample

    sel, original = example()
    lead = replace(sel.event.lead, facts=(*sel.event.lead.facts, "架空の検証用資料。" * 30))
    event = replace(sel.event, stories=(lead,))
    sel = replace(sel, event=event)
    monkeypatch.setattr(replay_sample, "checked_selection", lambda *_: sel)
    monkeypatch.setattr(replay_sample, "priority", lambda *_: (1,))
    draft = dict(
        asdict(original),
        summary="導入後に回答時間が短縮した。",
        detail="同じ時期に担当者も増えたため、サービスだけでどれほど時間を短縮できたかは分かっていない。",
        example="仮に別部署でも試すなら、担当者の数をそろえる。",
        significance="人員の違いも考慮する必要がある。",
    )
    calls = []

    def send(stage, phase, prompt, wire):
        calls.append((stage, phase))
        data = json.loads(wire)
        if stage == "article":
            assert "200〜300字" in prompt and "summary または detail" in prompt
            return dict(basis=[dict(ref=1, quote=lead.facts[1])], draft=draft)
        assert "detail のみ" in prompt
        result = reply(data)
        for part, claim in zip(data["sentences"], result["claims"], strict=True):
            if part["field"] == "detail":
                assert part["sentence"] == 2
                claim.update(kind="fact", evidence=[1], premise_ids=[], verdict="一致")
            elif claim["kind"] == "inference":
                claim["premise_ids"] = [2]
        return result

    status, body = replay_sample.draft_trial(event, {}, "trial", (), send, EDITION, None)
    assert status == "REVIEW_REQUIRED"
    assert body["article"] == draft
    assert calls == [("article", "initial"), ("check", "initial")]
