"""Real operator routes, synthetic evidence and provider responses only."""

import json

import pytest
from test_early_discovery import request_draft, services
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, wake
from test_operations import env as env
from test_operator_quality import desk, save

from pjt03.adapters import models
from pjt03.common.config import Hold
from pjt03.daily import early


def change_title(monkeypatch, *, fail=False):
    decode = models.decode_reply

    def revised(route, reply):
        text, usage = decode(route, reply)
        content = json.loads(text)
        if "summary" in content:
            content["title"] += "の検討"
        if fail and "claims" in content:
            content["claims"][0]["verdict"] = "不足"
        return json.dumps(content, ensure_ascii=False), usage

    monkeypatch.setattr(models, "decode_reply", revised)


@pytest.mark.parametrize("mode", ["pass", "hold", "unchanged", "expired"])
def test_return_rejected_paper(isolated, monkeypatch, mode):
    store, clock = isolated
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    (first,) = desk(isolated)["articles"]
    save(isolated, first, "reject", human="error")
    (before,) = desk(isolated)["articles"]
    assert before["returnable"] and before["state"] == "REJECTED"
    assert before["edition"] == 1
    with pytest.raises(Hold):
        save(isolated, first, "rewrite", human="unknown")
    for reason, confirmed in [("", True), ("文" * 301, True), ("確認", False)]:
        with pytest.raises(Hold):
            call(
                isolated,
                "admin/decision",
                dict(
                    id=before["id"],
                    version=before["version"],
                    action="rewrite",
                    reason=reason,
                    confirmed=confirmed,
                ),
            )
    if mode == "expired":
        clock.at = early.START.replace(day=17, hour=6, minute=30)
        with pytest.raises(Hold):
            save(isolated, before, "rewrite", human="unknown")
        return
    save(isolated, before, "rewrite", human="unknown")
    queued = desk(isolated)["articles"][0]
    assert queued["state"] == "REWRITE" and not queued["returnable"]
    with pytest.raises(Hold):
        save(isolated, queued, "approve", human="unknown")
    if mode != "unchanged":
        change_title(monkeypatch, fail=mode == "hold")
    sent = []
    send = models.send_once

    def capture(route, prompt, data, *args, **kwargs):
        sent.append(json.loads(data))
        return send(route, prompt, data, *args, **kwargs)

    monkeypatch.setattr(models, "send_once", capture)
    clock.advance(900)
    wake(isolated)
    clock.advance(900)
    wake(isolated)
    assert sent[0]["revision_request"]["feedback"] == "内容を確認"
    assert all("revision_request" not in r for r in sent[1:])
    (item,) = desk(isolated)["articles"]
    assert not item["returnable"]
    assert "rewrite_note" not in store.get("NEWS", item["id"])
    assert calls.count("select") == 1 and calls.count("article") == 2
    assert len(store.get("PROBE#" + item["date"], "DRAFTS")["events"]) == 1
    assert not call(isolated, "v1/news")["items"]
    if mode != "pass":
        assert item["state"] == ("HELD" if mode == "hold" else "REJECTED")
        assert item["judge"] == ("hold" if mode == "hold" else "pass")
        assert calls.count("question") == 1
        return
    assert item["state"] == "READY" and item["edition"] == 2
    assert item["history"][-1]["edition"] == 2
    assert item["previous"]["title"] == first["title"]
    assert calls.count("check") == calls.count("question") == 2
    save(isolated, item, "approve_both")
    quality = desk(isolated)["insights"]["quality"]
    assert quality["paired"]["fixed"] == 1 and quality["before"]["fn"] == 1
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "PUBLISHED"
    detail = call(isolated, "v1/news/" + item["id"])
    assert "previous" not in detail and "rewrite_note" not in detail


def test_official_return_uses_saved_facts(isolated, monkeypatch):
    _, clock = isolated
    calls, get, search = services(isolated, monkeypatch)
    assert wake(isolated) == "WAITING"
    request_draft(isolated, call(isolated, "admin/discovery"), feed="")
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    article = next(r for r in desk(isolated)["articles"] if r.get("release_granted"))
    save(isolated, article, "rewrite", human="error")
    change_title(monkeypatch)
    clock.advance(900)
    wake(isolated)
    updated = next(r for r in desk(isolated)["articles"] if r.get("release_granted"))
    assert (updated["state"], updated.get("issue")) == ("READY", "")
    assert updated["edition"] == 2 and updated["history"][0]["human"] == "error"
    assert (get.call_count, search.call_count) == (4, 2)
    assert calls.count("article") == 3 and calls.count("select") == 2


def test_unchanged_does_not_destroy_original_proof(isolated, monkeypatch):
    _, clock = isolated
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    first = desk(isolated)["articles"][0]
    save(isolated, first, "rewrite", human="unknown")
    clock.advance(900)
    wake(isolated)
    kept = desk(isolated)["articles"][0]
    assert kept["edition"] == 1 and kept["state"] == "READY" and not kept["returnable"]
    assert kept["issue"] == "UNCHANGED" and kept["judge"] == "pass"
    save(isolated, kept, "approve_both")
