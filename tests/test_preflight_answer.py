"""An operator can recover a finished draft when an optional question is interrupted."""

import json

import pytest
from test_daily_cycle import EVENING
from test_daily_guards import initialized
from test_daily_guards import job as job
from test_daily_harvest import issue, item

from pjt03.adapters import models
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.daily.desk import Desk
from pjt03.daily.jobs import tick
from pjt03.editorial.selection import ROOT, Hold
from pjt03.run_control.costs import ROUTES, Usage


@pytest.mark.parametrize("mode", ["timeout", "withdraw", "banned", "cutoff"])
def test_interrupted_question_and_revoke(job, monkeypatch, mode):
    from datetime import timedelta

    from pjt03.daily.policy import read_permit
    from pjt03.daily.retention import expire

    # This interruption is only possible in the legacy quiz workflow.
    monkeypatch.setattr("pjt03.daily.policy.NEW_ARTICLE_FORMAT", "legacy")
    args, _, _, attrs = job
    store, clock, permit = args
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    attrs.update(limit_micro_usd=1_000_000)
    if mode == "banned":
        attrs["banned"] = [sample["responses"]["article"]["title"][:6]]
    permit.path.write_text(json.dumps(attrs))
    permit = read_permit(permit.path, "daily")
    args = store, clock, permit
    initialized(args)
    monkeypatch.setenv("PJT03_GEMINI_KEY", "fictional")
    monkeypatch.setattr(
        HttpsFeed,
        "get",
        lambda *a: issue(
            item(EVENING, title=sample["title"], abstract=" ".join(sample["facts"])), at=EVENING
        ),
    )
    stages = []

    def send(route, instruction, data, max_outputs, *, api_key, legacy_selection=False):
        payload = json.loads(data)
        stage = (
            "select"
            if route == ROUTES["select"]
            else "check"
            if route == ROUTES["check"]
            else "article"
            if "selection" in payload
            else "question"
        )
        stages.append(stage)
        reply = sample["responses"][stage]
        if stage == "check":
            reply = dict(reply, reference=payload["reference"])
            if mode == "timeout":
                clock.advance(600)
            if mode == "cutoff":
                clock.advance(1)
        if stage == "select" and mode == "withdraw":
            binding = store.get("SETUP", "READY")
            binding["revoked"] = True
            store.commit(binding)
            expire(store, clock.now(), revoke=True)
        return models.WireReply(200, reply)

    monkeypatch.setattr(models, "send_once", send)
    monkeypatch.setattr(
        models, "decode_reply", lambda _, r: (json.dumps(r.body), Usage(200, 100, 0, 0, 0))
    )
    if mode == "cutoff":
        monkeypatch.delenv("PJT03_OPENAI_KEY")
        assert tick(*args)["reason"] == "MISSING_KEY"
        monkeypatch.setenv("PJT03_OPENAI_KEY", "fixture")
        clock.at = EVENING + timedelta(hours=12, minutes=44, seconds=59)
    if mode == "withdraw":
        with pytest.raises(Hold):
            tick(*args)
        assert stages == ["select"] and not list(store.query("CACHE", ""))
        assert not list(store.query("NEWS", "")) and not list(store.query("REVIEW", ""))
        assert store.get("PROBE_DAY#2027-02-07", "TOTAL")["reserved_micro_usd"] == 0
        assert expire(store, clock.now(), revoke=True) == 0
        return
    result = tick(*args)
    desk = Desk(*args)
    if mode == "banned":
        assert not desk.admin() and desk.reviews()[0]["state"] == "HELD"
        assert result["state"] == "DONE"
        return
    assert result["state"] == "WAITING" and stages == ["select", "article", "check"]
    assert len(desk.admin()) == 1 and desk.admin()[0]["question"] is None
    if mode == "timeout":
        clock.advance(300)
        assert tick(*args)["state"] == "DONE" and len(stages) == 3
