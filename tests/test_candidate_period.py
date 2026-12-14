"""T11 rehearsal with 28 fictional daily issues and one closing issue. No external services."""

from datetime import timedelta

import pytest
from test_daily_export import CANDIDATE_END, START, grant
from test_daily_export import inbox as inbox
from test_daily_harvest import issue, item

from pjt03.adapters import models
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.common.clock import FixtureClock
from pjt03.daily.export import candidate_input
from pjt03.daily.jobs import tick


@pytest.mark.parametrize("miss", [None, 10])
def test_candidate_period(tmp_path, inbox, monkeypatch, miss):
    permit = grant(tmp_path)
    inbox.commit(dict(pk="SETUP", sk="READY", purpose="candidate", grant=permit.grant))
    clock = FixtureClock(START)
    reads = []

    def feed(*args, **kwargs):
        t = clock.now()
        reads.append(t)
        paper = t.strftime("%y%m") + f".{len(reads) + 100:05d}"
        return issue(item(t - timedelta(minutes=1), paper=paper), at=t)

    monkeypatch.setattr(HttpsFeed, "get", feed)
    monkeypatch.setattr(models, "send_once", lambda *a, **k: pytest.fail("unexpected model call"))
    dates = [START + timedelta(days=n) for n in range(28)] + [CANDIDATE_END]
    for n, t in enumerate(dates):
        if n == miss:
            continue
        clock.at = t
        tick(inbox, clock, permit)
        clock.advance(900)
        tick(inbox, clock, permit)
    export = candidate_input(inbox, permit, clock.now())
    assert len(reads) == len(export["candidates"]) == 29 - int(miss is not None)
    assert all("facts" not in r for p in inbox.query("INBOX#cs.CL", "ITEM#") for r in p["items"])
    report = export["coverage"]
    assert report["complete"] is (miss is None)
    assert len(report["slots"]) == 29
    assert [n for n, d in enumerate(report["slots"]) if d["state"] == "MISSING"] == (
        [] if miss is None else [10]
    )
