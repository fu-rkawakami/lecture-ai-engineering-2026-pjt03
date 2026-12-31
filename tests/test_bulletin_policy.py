"""Fictional examples test execution paths only, never live completion rates."""

import json
from dataclasses import asdict, replace
from datetime import date

import pytest

from pjt03.common.config import Hold
from pjt03.editorial.bulletin_policy import Treatment, article_output, format_for, targets
from pjt03.editorial.paper_pilot import inputs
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
