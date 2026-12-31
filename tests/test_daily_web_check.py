"""A scheduled DB publication does not prove Web delivery. Only use fictional items."""

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_daily_cycle import MORNING
from test_daily_desk import night, queue
from test_daily_guards import job as job

from pjt03.daily import web_check
from pjt03.daily.desk import Desk
from pjt03.daily.export import operations_input
from pjt03.daily.jobs import tick
from pjt03.evaluation.metrics import operations

DAY = MORNING.date().isoformat()


@pytest.fixture
def morning(job, local_reader):
    args, calls, _, _ = job
    desk = Desk(*args)
    desk.store.commit(dict(pk="SETUP", sk="READY", purpose="daily", grant=desk.permit.grant))
    queue(desk, "accepted")
    night(desk)
    desk.decide(
        "accepted", 1, "approve_both", "確認済み", confirmed=True, confirmed_article_format="legacy"
    )
    desk.clock.at = MORNING
    yield desk, local_reader(desk)
    assert not calls


def wake(desk, minutes):
    desk.clock.at = MORNING + timedelta(minutes=minutes)
    return tick(desk.store, desk.clock, desk.permit)


def report(desk):
    raw = operations_input(desk.store, desk.permit, desk.now())["operations"]
    return raw["days"][DAY], operations(raw)


def test_scheduler_verifies_once_then_monitors_without_browser(morning, monkeypatch, capsys):
    from pjt03.daily import __main__ as cli

    desk, paths = morning
    wakes = iter((5, 10, 15))

    def sleep(_):
        desk.clock.at = MORNING + timedelta(minutes=next(wakes))

    monkeypatch.setattr(cli, "time", SimpleNamespace(sleep=sleep))
    with pytest.raises(StopIteration):
        cli.schedule(desk.store, desk.clock, desk.permit)
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [row["state"] for row in rows] == ["PUBLISHED"] * 3 + ["OK"]
    assert paths.count("/") == 2
    assert desk.store.get("ISSUE", DAY)["revision"] == 1
    assert "accepted" not in repr(rows)


def offline(*args, **kwargs):
    raise ConnectionRefusedError("must not be logged")


def test_down_at_seven_recheck_only_web_after_restart(morning, monkeypatch):
    desk, paths = morning
    with monkeypatch.context() as patch:
        patch.setattr(web_check, "HTTPConnection", offline)
        assert wake(desk, 0)["reason"] == "WEB_UNREACHABLE"
        assert wake(desk, 5)["state"] == "CHECK_REQUIRED"
    assert not paths
    issue = desk.store.get("ISSUE", DAY)
    assert issue["ids"] == ["accepted"]
    day, metrics = report(desk)
    assert day["completed_at"] is None and day["listed_at"] == MORNING.isoformat()
    assert metrics["delivered"]["n"] == metrics["release_days"]["n"] == 0
    restored = Desk(desk.store, desk.clock, desk.permit)
    assert wake(restored, 10)["state"] == "PUBLISHED"
    assert desk.store.get("ISSUE", DAY) == issue
    assert desk.store.get("WEB_CHECK", DAY)["attempts"] == 3
    assert wake(restored, 15)["state"] == "OK"
    day, metrics = report(desk)
    assert day["completed_at"] == (MORNING + timedelta(minutes=10)).isoformat()
    assert day["web_attempts"] == 3 and day["last_web_failure"] == "WEB_UNREACHABLE"
    assert metrics["success"]["n"] == metrics["delivered"]["n"] == 1


@pytest.mark.parametrize(
    "prefix,reason",
    [
        ("/", "INDEX_MISMATCH"),
        ("/?", "SEARCH_MISMATCH"),
        ("/news/", "DETAIL_MISMATCH"),
    ],
)
def test_mismatch_cannot_be_rewritten_as_success_after_deadline(
    morning, monkeypatch, prefix, reason
):
    desk, _ = morning
    original = web_check._matches
    with monkeypatch.context() as patch:

        def stale(path, html):
            return original(path, html + "different" if path.startswith(prefix) else html)

        patch.setattr(web_check, "_matches", stale)
        for slot in (0, 5, 10):
            assert wake(desk, slot)["reason"] == reason
    assert wake(desk, 15)["state"] == "CHECK_REQUIRED"
    assert wake(desk, 20)["reason"] == reason
    day, metrics = report(desk)
    assert day["published"] == 1 and day["web_confirmed"] is False
    assert metrics["delivered"]["d"] == 1 and not metrics["delivered"]["n"]
    assert not metrics["success"]["n"] and not metrics["release_days"]["n"]


def test_monitor_detects_outage_after_verified_delivery(morning, monkeypatch):
    desk, _ = morning
    assert wake(desk, 0)["state"] == "PUBLISHED"
    monkeypatch.setattr(web_check, "HTTPConnection", offline)
    assert wake(desk, 15)["reason"] == "WEB_UNREACHABLE"
    _, metrics = report(desk)
    assert metrics["delivered"]["n"] == 1 and metrics["success"]["n"] == 0
    assert metrics["internal_days"] == 1


def test_late_manual_monitor_cannot_reconstruct_the_scheduled_check(morning):
    desk, paths = morning
    assert wake(desk, 0)["state"] == "PUBLISHED"
    paths.clear()
    assert wake(desk, 120)["reason"] == "MONITOR_LATE"
    assert not paths
    _, metrics = report(desk)
    assert metrics["delivered"]["n"] == 1 and metrics["success"]["n"] == 0
    assert metrics["internal_days"] == 1


def test_db_only_exports_cannot_prove_delivery(morning):
    desk, _ = morning
    assert wake(desk, 0)["state"] == "PUBLISHED"
    assert wake(desk, 15)["state"] == "OK"
    raw = operations_input(desk.store, desk.permit, desk.now())["operations"]
    del raw["days"][DAY]["web_confirmed"]
    metrics = operations(raw)
    assert metrics["delivered"]["n"] == metrics["release_days"]["n"] == 0
    assert metrics["success"]["n"] == 0 and metrics["costs"]["per_delivery"] is None


def test_unapproved_holds_are_successful_empty_issues(morning):
    desk, paths = morning
    desk.decide("accepted", 2, "hide", "掲載前に取り下げ")
    queue(desk, "waiting")
    assert wake(desk, 0)["state"] == "NO_PUBLICATION"
    assert wake(desk, 15)["state"] == "OK"
    assert all(not path.startswith("/news/") for path in paths)
    _, metrics = report(desk)
    assert metrics["success"]["n"] == 1 and metrics["delivered"]["n"] == 0


def test_check_returning_after_deadline_is_late(morning, monkeypatch):
    desk, _ = morning
    original = web_check.verify

    def slow(*args):
        reason = original(*args)
        desk.clock.advance(301)
        return reason

    monkeypatch.setattr(web_check, "verify", slow)
    assert wake(desk, 10)["reason"] == "WEB_LATE"
    assert not report(desk)[0]["web_confirmed"]


def test_evidence_does_not_cover_another_version(morning):
    desk, _ = morning
    assert wake(desk, 0)["state"] == "PUBLISHED"
    issue = desk.store.get("ISSUE", DAY)
    issue["seals"] = ["different"]
    desk.store.commit(issue)
    assert not report(desk)[0]["web_confirmed"]
    assert wake(desk, 5)["reason"] == "ISSUE_CHANGED"


@pytest.mark.parametrize("suffix", ["/", "/news", "/news/accepted"])
def test_next_reader_failure_blocks_delivery_and_recovers_without_republication(
    morning, monkeypatch, suffix
):
    desk, _ = morning
    get = web_check._reader_get
    with monkeypatch.context() as patch:
        patch.setattr(
            web_check,
            "_reader_get",
            lambda path, media: b"{}" if path.endswith(suffix) else get(path, media),
        )
        assert wake(desk, 0)["reason"] == "READER_MISMATCH"
    assert wake(desk, 5)["state"] == "PUBLISHED"
    assert wake(desk, 15)["state"] == "OK"
    assert desk.store.get("ISSUE", DAY)["revision"] == 1


def test_withdrawal_does_not_certify_a_different_edition(morning):
    desk, _ = morning
    assert wake(desk, 0)["state"] == "PUBLISHED"
    desk.decide("accepted", desk.detail("accepted")["version"], "hide", "訂正のため取り下げ")
    assert not desk.listing()[0]
    # A withdrawal has its own reason. It is not an outage and must not be republished.
    assert wake(desk, 15)["reason"] == "ISSUE_CHANGED"
    assert desk.store.get("WEB_CHECK", DAY)["state"] == "OK"
    assert desk.store.get("ISSUE", DAY)["revision"] == 1
    assert not desk.listing()[0]
