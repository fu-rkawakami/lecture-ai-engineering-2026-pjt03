"""Approval and audit never imply one another, even when the model is wrong."""

import json

import pytest
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, wake
from test_operations import env as env

from pjt03.adapters import models
from pjt03.daily import early
from pjt03.daily.revision import FIELDS
from pjt03.editorial.selection import Hold
from pjt03.reader.contract import ApiError


def desk(env):
    return call(env, "admin/desk")


def save(env, item, action, human="correct", seconds=12):
    return call(
        env,
        "admin/decision",
        dict(
            id=item["id"],
            version=item["version"],
            action=action,
            confirmed=True,
            **(
                {"confirmed_article_format": "legacy"}
                if action in ("approve", "approve_both")
                else {}
            ),
            reason="内容を確認",
            review=dict(seconds=seconds, human=human),
        ),
    )


@pytest.mark.parametrize("score", [True, False])
def test_hold_evidence_is_private_and_temporary(isolated, monkeypatch, score):
    store, clock = isolated
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    send = models.send_once

    def mismatch(route, instruction, data, *args, **kwargs):
        reply = send(route, instruction, data, *args, **kwargs)
        if "reference" in json.loads(data):
            result = json.loads(reply.body["text"])
            result["claims"][0]["verdicts"][0]["verdict"] = "矛盾"
            reply.body["text"] = json.dumps(result)
        return reply

    monkeypatch.setattr(models, "send_once", mismatch)
    assert wake(isolated) == "DONE"
    (item,) = desk(isolated)["articles"]
    assert item["state"] == "AUDIT" and item["judge"] == "hold" and item["facts"]
    with pytest.raises(ApiError):
        call(isolated, "admin/desk", user="reader")
    with pytest.raises(Hold):
        save(isolated, item, "approve")
    with pytest.raises(ValueError):
        save(isolated, item, "assess", "unknown")
    if score:
        save(isolated, item, "assess")
        with pytest.raises(Hold):
            save(isolated, item, "assess")
        assert "sample" not in store.get("QA_HOLD", item["id"])
        assert desk(isolated)["insights"]["quality"]["fp"] == 1
    assert not store.get("NEWS", item["id"])
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "NO_PUBLICATION"
    assert not call(isolated, "v1/news")["items"]
    clock.advance(900)
    assert wake(isolated) == "OK"
    assert not store.get("QA_HOLD", item["id"])
    assert not desk(isolated)["articles"]


def test_measure_and_publish(isolated, monkeypatch):
    _, clock = isolated
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    (item,) = desk(isolated)["articles"]
    assert item["judge"] == "pass"
    for seconds in (-1, 7201, True, "5"):
        with pytest.raises(ValueError):
            save(isolated, item, "approve", seconds=seconds)
    with pytest.raises(ValueError):
        save(isolated, item, "approve", human="maybe")
    save(isolated, item, "approve_both")
    with pytest.raises(Hold):
        save(isolated, item, "approve_both")
    result = desk(isolated)
    quality = result["insights"]["quality"]
    assert quality["tn"] == quality["before"]["tn"] == 1
    assert quality["seconds"] == 12
    assert next(iter(quality["profiles"].values()))["tn"] == 1
    today = result["insights"]["days"][-1]
    assert today["approved_questions"] == today["related"] == 1
    assert today["cost"] > 0
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "PUBLISHED"
    detail = call(isolated, "v1/news/" + item["id"])
    for k in ("operator_log", "history", "judge_profile", "human", "insights"):
        assert k not in json.dumps(detail)


def test_discussion_edit_revokes_approval_and_requires_fresh_review(isolated, monkeypatch):
    store, clock = isolated
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    (item,) = desk(isolated)["articles"]
    save(isolated, item, "approve_both")
    (approved,) = desk(isolated)["articles"]
    changes = {k: approved[k] for k in FIELDS}
    changes["discussion"] = "別の999件を使うなら何を確かめますか？"
    call(
        isolated,
        "admin/edit",
        dict(
            id=item["id"],
            version=approved["version"],
            kind="article",
            changes=changes,
            reason="問いを変更",
            review={"seconds": 5, "human": "unknown"},
        ),
    )
    pending = store.get("NEWS", item["id"])
    assert pending["state"] == "RECHECK" and not pending["with_question"]
    assert not {"approved_at", "seal", "proof_binding"} & pending.keys()
    clock.advance(900)
    before = calls[:]
    assert wake(isolated) == "READY"
    assert calls == before + ["check"]
    (revised,) = desk(isolated)["articles"]
    assert revised["discussion"] == changes["discussion"]
    assert revised["reference"] != item["reference"] and revised["state"] == "READY"
    with pytest.raises(Hold):
        save(isolated, approved, "approve")
    save(isolated, revised, "approve")


def test_edit_records_only_field_names(isolated, monkeypatch):
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    (item,) = desk(isolated)["articles"]
    changes = {key: item[key] for key in FIELDS}
    changes["title"] += "の検討"
    call(
        isolated,
        "admin/edit",
        dict(
            id=item["id"],
            version=item["version"],
            kind="article",
            reason="事実確認",
            changes=changes,
            review={"seconds": 29, "human": "error"},
        ),
    )
    result = desk(isolated)
    (updated,) = result["articles"]
    assert updated["state"] == "RECHECK" and updated["judge"] == "unknown"
    (history,) = updated["history"]
    assert history["fields"] == ["title"] and history["human"] == "error"
    assert item["title"] not in json.dumps(history, ensure_ascii=False)
    assert result["insights"]["quality"]["fn"] == 1
    isolated[1].advance(900)
    assert wake(isolated) == "READY"
    (revised,) = desk(isolated)["articles"]
    assert revised["version"] > updated["version"]
    save(isolated, revised, "approve", seconds=9)
    quality = desk(isolated)["insights"]["quality"]
    assert quality["seconds"] == 38 and quality["measured"] == 2
    assert quality["paired"] == dict(count=1, fixed=1, introduced=0, persistent=0)


@pytest.mark.parametrize("verdict", ["一致", "不足"])
def test_missing_reference_is_not_by_itself_a_negative_verdict(isolated, monkeypatch, verdict):
    store, _ = isolated
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    send = models.send_once

    def missing_refs(route, instruction, data, *args, **kwargs):
        reply = send(route, instruction, data, *args, **kwargs)
        if "reference" in json.loads(data):
            result = json.loads(reply.body["text"])
            result["claims"][0]["verdicts"][0].update(verdict=verdict, evidence=[])
            reply.body["text"] = json.dumps(result)
        return reply

    monkeypatch.setattr(models, "send_once", missing_refs)
    assert wake(isolated) == "DONE"
    assert not list(store.query("NEWS", ""))
    assert len(list(store.query("QA_HOLD", ""))) == int(verdict == "不足")
    expected = "judge" if verdict == "不足" else "validation"
    (review,) = store.query("REVIEW", "")
    assert review["reason"] == "EVIDENCE_REQUIRED"
    assert review["check_origin"] == expected
    assert desk(isolated)["reviews"][0]["check_origin"] == expected
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        save(isolated, dict(id="f" * 64, version=1), "assess")
    review.update(state="DRAFT", reason="REVIEW_REQUIRED")
    store.commit(review)
    result = desk(isolated)
    assert result["reviews"] == [] and result["review_count"] == 0


@pytest.mark.parametrize("elapsed,expected", [(0, 4), (450, 1)])
def test_early_checks_up_to_four_revisions_without_approving(
    isolated, monkeypatch, elapsed, expected
):
    from copy import deepcopy
    from datetime import date

    from pjt03.common.config import digest, encoded
    from pjt03.daily.desk import Desk
    from pjt03.daily.revision import recheck
    from pjt03.operations.runtime import active

    store, clock = isolated
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    (item,) = desk(isolated)["articles"]
    changes = {key: item[key] for key in FIELDS}
    changes["title"] += "の検討"
    call(
        isolated,
        "admin/edit",
        dict(
            id=item["id"],
            version=item["version"],
            kind="article",
            reason="根拠の確認",
            changes=changes,
        ),
    )
    original = store.get("NEWS", item["id"])
    for i in range(4):
        row = deepcopy(original)
        row.pop("revision")
        base = f"https://arxiv.org/abs/2612.8040{i}"
        row["sk"] = row["item"]["id"] = digest(encoded(("source", base)))
        row["item"]["url"] = base + "v1"
        row["evidence"]["source_version"] = base.split("/")[-1] + "v1"
        store.commit(row)
    send = models.send_once

    def timed(*args, **kwargs):
        result = send(*args, **kwargs)
        clock.advance(elapsed)
        return result

    monkeypatch.setattr(models, "send_once", timed)
    calls.clear()
    queue = Desk(store, clock, active(store, clock.now()))
    assert recheck(queue, date.fromisoformat(original["due"])) == {"state": "READY"}
    assert calls == ["check"] * expected
    rows = queue.rows()
    assert sum(row["state"] == "READY" for row in rows) == expected
    assert sum(row["state"] == "RECHECK" for row in rows) == 5 - expected
    assert all(not row.get("approved_at") and not row.get("seal") for row in rows)
