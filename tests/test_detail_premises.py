"""Scoped comparison of summary-only and verified-body premises on fictional drafts."""

from dataclasses import asdict, replace
from datetime import date

import pytest

from pjt03.common.config import Hold
from pjt03.editorial.bulletin_policy import Treatment
from pjt03.editorial.checks import read_article
from pjt03.editorial.claims import (
    PremiseGap,
    findings,
    reference,
    sentences,
    verify_claims,
)
from pjt03.editorial.paper_pilot import inputs
from scripts.editorial_controls import controls

GRANTS = ("development",)
CONTEXT = dict(daily=True, early=True, edition=date(2026, 12, 24))


def example(*, brief=False):
    _, _, sel, original = next(
        c for c in controls() if not c[1] and c[2].event.lead.announcement.product == "霧笛ノート"
    )
    draft = original
    if not brief:
        summary, detail = original.summary.split("。", 1)
        draft = read_article(
            dict(
                asdict(original),
                summary=summary + "。",
                detail=detail,
                significance="案内の際は契約種別を確認したい。",
                example="仮に申請するなら、利用資格を確かめよう。",
            )
        )
    claims = []
    for part in sentences(draft):
        i = part["sentence"]
        fact = part["field"] in {"title", "summary", "detail"}
        claims.append(
            dict(
                sentence=i,
                end=None,
                kind="fact" if fact else "inference",
                evidence=[int(i == 2)] if fact else [],
                premise_ids=[] if fact else [2],
                verdict="一致" if fact else "妥当",
                reason="架空例",
            )
        )
    return draft, sel, dict(reference=reference(sel, draft, GRANTS), claims=claims)


def test_detail_alone_supports_an_inference_and_preserves_the_source_number():
    draft, sel, reply = example()
    with pytest.raises(PremiseGap) as caught:
        verify_claims(draft, sel, GRANTS, reply)
    assert caught.value.detail["category"] == "NO_SUMMARY_REFERENCE"
    proof = verify_claims(draft, sel, GRANTS, reply, detail_premises=True)
    assert proof.refs("explanation") == (1,)
    assert findings(draft, sel, GRANTS, reply, detail_premises=True) == []
    assert proof.reference == reply["reference"]


@pytest.mark.parametrize("brief", [False, True])
@pytest.mark.parametrize("refs", [[1], [1, 2]])
def test_summary_and_mixed_premises_still_pass(brief, refs):
    draft, sel, reply = example(brief=brief)
    for c in reply["claims"][3:]:
        c["premise_ids"] = refs
    assert verify_claims(draft, sel, GRANTS, reply) == verify_claims(
        draft, sel, GRANTS, reply, detail_premises=True
    )


def test_brief_requires_summary_even_in_detail_mode():
    draft, sel, reply = example(brief=True)
    reply["claims"][-1]["premise_ids"] = [0]
    with pytest.raises(Hold) as caught:
        verify_claims(draft, sel, GRANTS, reply, detail_premises=True)
    assert caught.value.detail["category"] == "NO_BODY_REFERENCE"


@pytest.mark.parametrize("refs", [[], [0], [2, 2], [2, 3], [4], [5], [-1], [True]])
def test_invalid_or_title_only_premises_do_not_pass(refs):
    draft, sel, reply = example()
    reply["claims"][4]["premise_ids"] = refs
    with pytest.raises(Hold) as caught:
        verify_claims(draft, sel, GRANTS, reply, detail_premises=True)
    if refs == [0]:
        assert caught.value.detail["category"] == "NO_BODY_REFERENCE"


@pytest.mark.parametrize(
    ("patch", "reason"),
    [
        (dict(evidence=[]), "EVIDENCE_REQUIRED"),
        (dict(verdict="矛盾"), "CONTRADICTION"),
        (dict(verdict="不足"), "EVIDENCE_REQUIRED"),
    ],
)
def test_detail_must_be_verified(patch, reason):
    draft, sel, reply = example()
    reply["claims"][2].update(patch)
    with pytest.raises(Hold, match=reason):
        verify_claims(draft, sel, GRANTS, reply, detail_premises=True)


def test_detail_cannot_introduce_a_number_or_validate_a_changed_revision():
    draft, sel, reply = example()
    for field in ("detail", "significance"):
        changed = replace(draft, **{field: "利用には月額100ドルを要する。"})
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            verify_claims(changed, sel, GRANTS, reply, detail_premises=True)
        revised = dict(reply, reference=reference(sel, changed, GRANTS))
        with pytest.raises(Hold, match="NUMBER_MISMATCH"):
            verify_claims(changed, sel, GRANTS, revised, detail_premises=True)


@pytest.mark.parametrize("route", ["arxiv", "bulletin"])
def test_only_the_instruction_changes_for_the_same_check(route):
    draft, sel, reply = example()
    event = replace(sel.event, routes=(route,))
    fields = dict(reference=reply["reference"], sentences=sentences(draft))
    old, source = inputs(event, "check", **CONTEXT, **fields)
    new, same = inputs(event, "check", detail_premises=True, **CONTEXT, **fields)
    assert source == same
    assert "summary の事実を必ず含める" in old
    assert "detail だけでもよい" in new
    assert "summary の事実を必ず含める" not in new
    if route == "bulletin":
        assert "summary の指定は不要" in new
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        inputs(event, "select", detail_premises=True, **CONTEXT)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        inputs(event, "check", detail_premises=True, **fields)


def test_article_and_repair_prompts_do_not_require_repeating_a_detail_in_summary():
    draft, sel, _ = example()
    for route in ("arxiv", "bulletin"):
        policy = Treatment(adaptive=True, basis=True) if route == "bulletin" else None
        facts = ("架空製品", "First sentence. " + "Second clause. " * 22)
        event = replace(sel.event, routes=(route,), stories=(replace(sel.event.lead, facts=facts),))
        for extra in (
            {},
            {
                "repair_request": dict(
                    previous=asdict(draft), feedback={"reason": "PREMISE_REQUIRED"}
                )
            },
        ):
            prompt, data = inputs(
                event, "article", detail_premises=True, treatment=policy, **CONTEXT, **extra
            )
            assert "summary または detail" in prompt
            assert b"detail_premises" not in data
            if extra:
                assert "要約または詳細から導ける" in prompt


def test_comparison_cannot_change_selection_or_replay_past_editions():
    _, sel, _ = example()
    for stage, context in (
        ("select", CONTEXT),
        ("check", dict(CONTEXT, early=False)),
        ("check", dict(CONTEXT, edition=date(2026, 12, 23))),
    ):
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            inputs(sel.event, stage, detail_premises=True, **context)
