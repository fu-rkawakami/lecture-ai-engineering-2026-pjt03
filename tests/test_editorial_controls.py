"""Contract checks for fictional pairs. Fixed replies do not measure model accuracy."""

from collections import defaultdict
from dataclasses import asdict

import pytest
from judge_reply import tagged

from pjt03.common.config import Hold, fixture_url
from pjt03.editorial.checks import article
from pjt03.editorial.claims import JudgeHold, criteria, reference, sentences, verify_claims
from scripts.editorial_controls import controls

_GRANTS = ("fictional-development",)


def _pairs():
    by_product = defaultdict(dict)
    rows = controls()
    assert rows == controls()
    assert len({key for key, *_ in rows}) == len(rows) == 12
    for key, error, sel, draft in rows:
        story = sel.event.lead
        assert fixture_url(story.url) and story.source.policy_id == "self-authored"
        assert criteria(sel, draft)
        assert article(asdict(draft), sel, ()) == draft
        assert type(error) is bool
        by_product[story.announcement.product][error] = (key, sel, draft)
    assert len(by_product) == 6
    return by_product


def test_pairs_change_one_sentence_without_labeling_the_evidence():
    for product, pair in _pairs().items():
        _, good_sel, good = pair[False]
        _, bad_sel, bad = pair[True]
        assert good_sel == bad_sel
        assert reference(good_sel, good, _GRANTS) != reference(bad_sel, bad, _GRANTS)
        changed = [
            (a["field"], a["sentence"])
            for a, b in zip(sentences(good), sentences(bad), strict=True)
            if a != b
        ]
        assert changed == ([("explanation", 3)] if product == "風待案内" else [("summary", 2)])


def _reply(sel, draft):
    claims = []
    for part in sentences(draft):
        i = part["sentence"]
        fact = part["field"] in {"title", "summary"}
        claims.append(
            dict(
                sentence=i,
                kind="fact" if fact else "inference",
                evidence=[1 if i == 2 else 0] if fact else [],
                premise_ids=[] if fact else [1, 2],
                verdict="一致" if fact else "妥当",
                reason="開発用の固定応答。",
            )
        )
    return dict(
        reference=reference(sel, draft, _GRANTS), claims=tagged(claims, sel.event.lead.facts)
    )


def test_draft_specific_release_checks_accept_and_hold_complete_replies():
    for product, pair in _pairs().items():
        _, sel, good = pair[False]
        _, _, bad = pair[True]
        reply = _reply(sel, good)
        assert verify_claims(good, sel, _GRANTS, reply).refs("summary") == (0, 1)
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            verify_claims(bad, sel, _GRANTS, reply)

        rejected = _reply(sel, bad)
        if product == "風待案内":
            rejected["claims"][3]["verdicts"][0]["verdict"] = "飛躍"
            expected = "INVALID_INFERENCE"
        else:
            rejected["claims"][2]["verdicts"][0]["verdict"] = "矛盾"
            expected = "CONTRADICTION"
        with pytest.raises(JudgeHold, match=expected):
            verify_claims(bad, sel, _GRANTS, rejected)
