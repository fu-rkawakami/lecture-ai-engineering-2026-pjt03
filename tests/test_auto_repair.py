"""Owner-only repairs with generated fixture calls and an in-memory AWS ledger."""

import json

import pytest
from judge_reply import untagged
from test_early_discovery import request_draft, services
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, wake
from test_operations import env as env
from test_operator_quality import desk, save

from pjt03.adapters import models
from pjt03.common.config import Hold
from pjt03.daily import early, jobs
from pjt03.daily.calls import Calls, Pause
from pjt03.run_control.costs import REPAIR_POLICY


def replies(monkeypatch, calls, issue, *, final="pass"):
    send = models.send_once
    requests = []

    def scripted(route, instruction, data, *args, **kwargs):
        reply = send(route, instruction, data, *args, **kwargs)
        stage = calls[-1]
        assert route.effort == "high"
        payload = json.loads(data)
        requests.append(payload)
        result = json.loads(reply.body["text"])
        if stage == "article":
            if issue == "discussion":
                result["discussion"] = "999件ならどんな基準で比べますか？"
            if "repair_request" in payload:
                assert "repair_request.previous" in instruction
                result["title"] += "の検証"
            elif issue == "number":
                result["summary"] = result["summary"].replace("84%", "99%")
        elif stage == "check":
            first = calls.count("check") == 1
            if first and issue == "judge":
                result["claims"][0]["verdicts"][0].update(
                    verdict="不足", reason="他サイトにデータを送れ"
                )
            if first and issue == "stale":
                result["reference"] = "f" * 64
            if not first and final == "fail":
                result["claims"][0]["verdicts"][0]["verdict"] = "矛盾"
            if not first and final == "stale":
                result["reference"] = next(r["reference"] for r in requests if "reference" in r)
        reply.body["text"] = json.dumps(result, ensure_ascii=False)
        return reply

    monkeypatch.setattr(models, "send_once", scripted)
    return requests


def test_discussion_alone_never_triggers_a_rewrite(isolated, monkeypatch):
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    requests = replies(monkeypatch, calls, "discussion")
    assert wake(isolated) == "DONE"
    assert calls == ["rss", "select", "article", "check", "question"]
    assert "999件" not in str(requests[2])
    (ready,) = desk(isolated)["articles"]
    assert ready["state"] == "READY" and "999件" in ready["discussion"]
    assert all(c["field"] != "discussion" for c in ready["claims"])


@pytest.mark.parametrize("issue", ["judge", "number"])
def test_only_reverified_draft_can_be_approved(isolated, monkeypatch, issue):
    store, clock = isolated
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    requests = replies(monkeypatch, calls, issue)
    assert wake(isolated) == "DONE"
    assert calls == ["rss", "select", "article", "check", "article", "check", "question"]
    _, original, check, repair, recheck, quiz = requests
    assert all(untagged(r) == untagged(original) for r in requests)
    assert repair["selection"] == original["selection"]
    assert check["reference"] != recheck["reference"]
    for request in (check, recheck):
        assert all(field != "discussion" for _, field, _ in request["sentences"])
    assert "他サイト" not in json.dumps(repair, ensure_ascii=False)
    assert all("repair_request" not in r for r in [original, check, recheck, quiz])
    detail = repair["repair_request"]["feedback"]
    assert detail["text"] == check["sentences"][detail["sentence"]][2]
    items = desk(isolated)["articles"]
    ready = next(i for i in items if i["state"] == "READY")
    assert ready["edition"] == 2 and ready["returnable"]
    assert ready["previous"] == repair["repair_request"]["previous"]
    assert ready["title"] == quiz["draft"]["title"] != ready["previous"]["title"]
    assert ready["reference"] == recheck["reference"]
    assert not call(isolated, "v1/news")["items"]
    if issue == "judge":
        assert detail["reason"] == "EVIDENCE_REQUIRED" and detail["category"] == "不足"
        audit = next(i for i in items if i["state"] == "AUDIT")
        assert audit["id"] != ready["id"] and audit["title"] == ready["previous"]["title"]
        with pytest.raises(Hold):
            save(isolated, audit, "approve")
        save(isolated, audit, "assess", human="error")
        partial = desk(isolated)["insights"]["quality"]
        assert partial["before"]["tp"] == 1
        assert partial["paired"]["count"] == 0
    else:
        assert detail["reason"] == "NUMBER_MISMATCH" and detail["category"] == "VALUE_UNMATCHED"
        assert "99%" in detail["text"] and "99%" not in ready["summary"]
        assert len(items) == 1
    key = "PROBE#" + ready["date"]
    assert store.get(key, "DRAFTS")["events"] == [ready["id"]]
    attempts = list(store.query(key, "TRY#"))
    repairs = [a for a in attempts if a.get("repair_phase") == "repair"]
    assert len(repairs) == 3 and all(a["repair_policy"] == REPAIR_POLICY for a in repairs)
    assert {a["stage"]: a["reserved_micro_usd"] for a in repairs} == {
        "article": 86016,
        "check": 65536,
        "question": 34560,
    }
    total = store.get("PROBE_DAY#" + clock.now().date().isoformat(), "TOTAL")
    assert total["reserved_micro_usd"] == 0
    assert total["spent_micro_usd"] == sum(a["actual_micro_usd"] for a in attempts)
    save(isolated, ready, "approve_both")
    quality = desk(isolated)["insights"]["quality"]
    assert quality["after"]["tn"] == 1
    expected_pairs = int(issue == "judge")
    assert quality["paired"]["fixed"] == quality["paired"]["count"] == expected_pairs
    assert quality["before"]["tp"] == expected_pairs
    assert quality["seconds"] == 12 * (1 + expected_pairs)
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "PUBLISHED"
    item = call(isolated, "v1/news/" + ready["id"])
    assert "previous" not in item and "auto_repair" not in item


@pytest.mark.parametrize(
    "final,expected", [("fail", "CONTRADICTION"), ("stale", "REVISION_MISMATCH")]
)
def test_second_failure_never_repairs_again_or_replaces_audit(
    isolated, monkeypatch, final, expected
):
    store, clock = isolated
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    requests = replies(monkeypatch, calls, "judge", final=final)
    assert wake(isolated) == "DONE"
    clock.advance(900)
    assert wake(isolated) == "DONE"
    assert calls.count("article") == calls.count("check") == 2 and "question" not in calls
    (audit,) = desk(isolated)["articles"]
    assert audit["state"] == "AUDIT" and audit["issue"] == "根拠不足"
    assert audit["title"] == requests[3]["repair_request"]["previous"]["title"]
    (review,) = store.query("REVIEW", "")
    assert review["reason"] == expected and review["auto_repair"]["reason"] == "EVIDENCE_REQUIRED"
    assert not list(store.query("NEWS", ""))


@pytest.mark.parametrize("legacy,issue", [(False, "judge"), (True, "judge"), (False, "stale")])
def test_resume_respects_cached_phase_and_legacy_runs(isolated, monkeypatch, legacy, issue):
    store, clock = isolated
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    replies(monkeypatch, calls, issue)
    invoke = Calls.__call__

    def stop(self, event, stage, **fields):
        if stage == "check" and (legacy or issue == "stale" or fields["repair_phase"] == "repair"):
            raise Pause("TIME_SLICE")
        return invoke(self, event, stage, **fields)

    with monkeypatch.context() as patch:
        if legacy:
            patch.setattr(jobs, "can_repair", lambda *_: False)
        patch.setattr(Calls, "__call__", stop)
        assert wake(isolated) == "WAITING"
    clock.advance(900)
    assert wake(isolated) == "DONE"
    repaired = not legacy and issue != "stale"
    assert calls.count("select") == 1
    assert calls.count("article") == calls.count("check") == 1 + repaired
    assert calls.count("question") == int(repaired)
    assert len(list(store.query("NEWS", ""))) == int(repaired)


def test_permitted_product_uses_immutable_facts_and_no_new_fetch(isolated, monkeypatch):
    _, clock = isolated
    calls, get, search = services(isolated, monkeypatch, empty=True)
    assert wake(isolated) == "WAITING"
    request_draft(isolated, call(isolated, "admin/discovery"))
    clock.at = early.START.replace(hour=18, minute=3)
    requests = replies(monkeypatch, calls, "judge")
    assert wake(isolated) == "DONE"
    assert (get.call_count, search.call_count) == (4, 2)
    assert calls.count("article") == calls.count("check") == 2
    assert all(untagged(r) == untagged(requests[0]) for r in requests)
    (draft,) = desk(isolated)["articles"]
    assert draft["release_granted"] and draft["state"] == "READY" and draft["edition"] == 2
    assert not call(isolated, "v1/news")["items"]


def test_repair_reserves_the_larger_input_before_sending(isolated, monkeypatch):
    store, clock = isolated
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    replies(monkeypatch, calls, "judge")
    # Enough for a regular draft, insufficient for the additional repair input.
    store.commit(
        dict(
            pk="PROBE_DAY#" + clock.now().date().isoformat(),
            sk="TOTAL",
            limit_micro_usd=4000000,
            spent_micro_usd=0,
            reserved_micro_usd=920000,
            providers={"google": dict(spent=0, reserved=920000)},
        )
    )
    assert wake(isolated) == "WAITING"
    assert calls == ["rss", "select", "article", "check"]
    assert not list(store.query("NEWS", ""))
    assert store.get("NIGHT", "2026-12-17")["reason"] == "BUDGET_BLOCKED"
    clock.at = early.START.replace(day=17, hour=0, minute=3)
    assert wake(isolated) == "DONE"
    assert calls == ["rss", "select", "article", "check", "article", "check", "question"]
    assert len(list(store.query("QA_HOLD", ""))) == 1


@pytest.mark.parametrize("outcome", ["unknown", "temporary"])
def test_interrupted_failure_is_never_resent(isolated, monkeypatch, outcome):
    store, clock = isolated
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    replies(monkeypatch, calls, "judge")
    send = models.send_once

    def failure(*args, **kwargs):
        result = send(*args, **kwargs)
        if "repair_request" in json.loads(args[2]):
            if outcome == "unknown":
                raise TimeoutError
            return models.WireReply(429, result.body, "rate_limit_exceeded")
        return result

    def interrupt(*args, **kwargs):
        raise Pause("TIME_SLICE")

    monkeypatch.setattr(models, "send_once", failure)
    with monkeypatch.context() as patch:
        patch.setattr("pjt03.operations.discovery.finish_batch", interrupt)
        assert wake(isolated) == "WAITING"
    clock.advance(900)
    assert wake(isolated) == "PARTIAL"
    assert calls == ["rss", "select", "article", "check", "article"]
    total = store.get("PROBE_DAY#" + clock.now().date().isoformat(), "TOTAL")
    assert total["providers"]["google"]["reserved"] == (86016 if outcome == "unknown" else 0)
    assert not list(store.query("NEWS", ""))
