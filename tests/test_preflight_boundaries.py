"""Additional expected behavior for the next pilot. Use only with the project's socket guard."""

import json
from datetime import timedelta

from test_daily_cycle import EVENING, MORNING
from test_daily_guards import job as job
from test_daily_harvest import issue, item

from pjt03.adapters import models
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.daily.jobs import tick
from pjt03.editorial.selection import Hold


def initialized(args):
    store, _, permit = args
    store.commit(dict(pk="SETUP", sk="READY", purpose="daily", grant=permit.grant))


def test_wait_for_long_retry_after(job):
    args, calls, replies, _ = job
    initialized(args)
    replies.extend(
        [models.WireReply(429, {}, "rate_limit_exceeded", "1801"), models.WireReply(402, {})]
    )
    assert tick(*args)["state"] == "WAITING"
    args[1].advance(900)
    second = tick(*args)
    assert calls == ["feed", "model"]
    assert second["state"] == "WAITING", second
    args[1].advance(1800)
    tick(*args)
    assert calls == ["feed", "model", "model"]


def test_recheck_policy_after_download(job, monkeypatch):
    args, calls, replies, attrs = job
    store, clock, permit = args
    initialized(args)

    def download(*a, **kw):
        attrs["retain_abstract"] = False
        permit.path.write_text(json.dumps(attrs))
        return issue(item(EVENING), at=EVENING)

    monkeypatch.setattr(HttpsFeed, "get", download)
    try:
        tick(*args)
    except Hold:
        pass
    assert not calls
    assert not any(
        "facts" in entry for page in store.query("INBOX#cs.CL", "ITEM#") for entry in page["items"]
    )


def test_uninitialized_table_cannot_start(job):
    args, calls, replies, _ = job
    assert not args[0].get("SETUP", "READY")
    try:
        tick(*args)
    except Hold:
        pass
    assert not calls


def test_missing_morning_detected(job):
    args, calls, _, _ = job
    initialized(args)
    args[1].at = MORNING + timedelta(minutes=15)
    assert tick(*args)["state"] == "CHECK_REQUIRED"
    assert not calls
