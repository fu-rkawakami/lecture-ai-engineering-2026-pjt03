"""December's schedule is closed: no scheduled early event may read, write or send."""

import json
import socket
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from botocore.client import BaseClient
from test_delivery_watch import CTX
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_operations import mock_services, wake

from pjt03.common.clock import JST, FixtureClock
from pjt03.common.config import OperationsLedger
from pjt03.daily import early
from pjt03.operations import runtime, watch, worker

SLOTS = ((0, 0), (7, 0), (7, 5), (7, 10), (7, 15), (7, 18), (16, 0), (16, 15), (18, 0), (18, 15))


@pytest.fixture
def sealed(monkeypatch):
    """Registered, live and far from any deadline, so only the closed entry can stop it."""
    for name, value in dict(
        ACCOUNT_ID="000000000000",
        TABLE=OperationsLedger.table,
        PURPOSE="early",
        LIVE_ENABLED="true",
        CHECK_ONLY="false",
        UNTIL="2028-01-01T00:00:00+09:00",
    ).items():
        monkeypatch.setenv(name, value)

    touches = []

    def touched(*args, **kwargs):
        touches.append(args)
        pytest.fail("closed schedule touched a service")

    clock = FixtureClock(early.FIRST_RUN)
    for module in (worker, watch):
        monkeypatch.setattr(module, "Clock", lambda: clock)

    def seal():
        for module in (worker, watch, runtime):
            monkeypatch.setattr(module, "client", touched)
        # Without a secret's ARN this would fail before reaching any client.
        monkeypatch.setattr(runtime, "credential", touched)
        for name in ("execute", "tick", "publish", "expire", "expire_news"):
            monkeypatch.setattr(worker, name, touched)
        monkeypatch.setattr(BaseClient, "_make_api_call", touched)
        monkeypatch.setattr(socket.socket, "connect", touched)

    yield SimpleNamespace(clock=clock, seal=seal)
    # Also catch a touch whose failure the caller swallowed.
    assert not touches


@pytest.mark.parametrize(
    ("first", "days"),
    [("2026-12-01", 31), ("2027-01-01", 31), ("2027-02-01", 28)],
    ids=["december", "january", "february"],
)
def test_no_scheduled_time_touches_anything(sealed, capsys, first, days):
    sealed.seal()
    day = datetime.fromisoformat(first).replace(tzinfo=JST)
    for offset in range(days):
        for hour, minute in SLOTS:
            at = day + timedelta(days=offset, hours=hour, minutes=minute)
            sealed.clock.at = at
            event = dict(scheduled_at=at.isoformat())
            assert worker.job(event, None) == {"state": "DISABLED"}
            assert worker.morning(event, None) == {"state": "DISABLED"}
            capsys.readouterr()
            # A reason outside the watch's quiet list would raise and alarm every day.
            assert watch.handler(event, CTX)["reason"] == "OUTSIDE_WINDOW"
            assert json.loads(capsys.readouterr().out)["reason"] == "OUTSIDE_WINDOW"


@pytest.mark.parametrize(
    "event", [{}, {"action": "supplement_garden"}, {"action": "review_garden_modes"}]
)
def test_other_events_cannot_reopen_the_entry(sealed, event):
    sealed.seal()
    assert worker.job(event, None) == {"state": "DISABLED"}
    assert worker.morning(event, None) == {"state": "DISABLED"}
    assert watch.handler(event, CTX)["reason"] == "OUTSIDE_WINDOW"


def test_closed_entry_leaves_a_ready_ledger_unchanged(isolated, monkeypatch):
    store, clock = isolated
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    opened = []

    def client(service):
        opened.append(service)
        return store.client

    for module in (worker, watch):
        monkeypatch.setattr(module, "Clock", lambda: clock)
        monkeypatch.setattr(module, "client", client)
    monkeypatch.setenv("ACCOUNT_ID", "000000000000")
    event = dict(scheduled_at=clock.now().isoformat())

    def rows():
        return store.client.scan(TableName=store.table)["Items"]

    before = rows()
    assert worker.job(event, None) == {"state": "DISABLED"}
    assert watch.handler(event, CTX)["reason"] == "OUTSIDE_WINDOW"
    assert not opened and not calls and rows() == before
    # The same ledger still runs through execute, the path manual runs use.
    assert wake(isolated) == "DONE"
    assert calls and rows() != before
