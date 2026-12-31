"""Existing local web session when CLI withdrawal has committed but cleanup was interrupted."""

import pytest
from test_daily_desk import CUTOFF, MORNING, night, queue
from test_daily_guards import job as job
from test_preflight_boundaries import initialized

from pjt03.daily.desk import Desk
from pjt03.daily.retention import expire
from pjt03.editorial.selection import Hold


@pytest.mark.parametrize("action", ["admin", "listing", "detail", "answer", "approve"])
def test_stop_before_cleanup(job, action):
    args, calls, _, _ = job
    initialized(args)
    store, clock, permit = args
    desk = Desk(*args)
    clock.at = CUTOFF
    night(desk)
    queue(desk, "article")
    if action != "approve":
        desk.decide(
            "article",
            1,
            "approve_both",
            "事前確認",
            confirmed=True,
            confirmed_article_format="legacy",
        )
        clock.at = MORNING
        assert desk.publish()["ids"] == ["article"]
        version = desk.detail("article")["version"]
    binding = store.get("SETUP", "READY")
    binding["revoked"] = True
    store.commit(binding)
    try:
        with pytest.raises(Hold):
            if action == "approve":
                desk.decide(
                    "article",
                    1,
                    "approve_both",
                    "旧画面",
                    confirmed=True,
                    confirmed_article_format="legacy",
                )
            elif action == "answer":
                desk.answer("article", version, 0, 0)
            elif action == "detail":
                desk.detail("article")
            else:
                getattr(desk, action)()
    finally:
        expire(store, clock.now(), revoke=True)
        assert not store.get("NEWS", "article")
        assert not calls
