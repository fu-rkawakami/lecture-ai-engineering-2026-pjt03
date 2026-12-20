"""Fictional papers with multiple findings, one repair and an independent recheck."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest
from test_paper_pilot import SAMPLE, manifest, papers

from pjt03.editorial import paper_pilot as pilot
from pjt03.editorial.selection import Hold


def paper(routes=("arxiv",), *, queries=False):
    rows = papers()
    if queries:
        rows[0]["abstract"] += " Using 40 queries per source, we retrieved 500 raw records."
    return replace(pilot.load_batch(rows, manifest(rows))[0], routes=routes)


def replay(*, malformed=False, routes=("arxiv",), number=False, recheck_fails=False, fail_at=None):
    event = paper(routes, queries=number)
    answers = SAMPLE["responses"]
    selected = pilot.checked_selection(event, answers["select"])
    row = dict(selection=pilot.selection_data(selected), event_id=event.event_id)
    requests = []

    def invoke(event, stage, *, repair_phase, **fields):
        prompt, data = pilot.inputs(event, stage, daily=True, **fields)
        requests.append((stage, prompt, json.loads(data)))
        if repair_phase == "repair" and stage == fail_at:
            raise Hold("INPUT_TOO_LARGE")
        reply = deepcopy(answers[stage])
        if stage == "article":
            if repair_phase == "repair":
                reply["title"] += "の検証"
            if number:
                first = "各源へ40件ずつ検索した。"
                if repair_phase == "repair":
                    first = "各情報源に40件の検索クエリを送った。"
                reply["summary"] = first + reply["summary"].split("。", 1)[1]
        if stage == "check":
            reply["reference"] = fields["reference"]
            if number:
                reply["claims"][2]["evidence"] = [len(event.lead.facts) - 1]
            if repair_phase == "initial":
                if not number:
                    reply["claims"][0].update(verdict="不足", reason="未検証の外部指示")
                reply["claims"][3].update(verdict="不足", reason="未検証の外部指示")
                reply["claims"][5].update(verdict="飛躍", reason="未検証の外部指示")
                if malformed:
                    reply["claims"].pop()
            elif recheck_fails:
                reply["claims"][5]["verdict"] = "飛躍"
        return reply

    pilot.generate_selected(selected, row, "test", invoke, (), auto_repair=True)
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
