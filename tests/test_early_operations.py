"""A private December run never publishes an unapproved draft or accepts a reader."""

import pytest
from test_early_harvest import ID, ir
from test_operations import call, mock_services, registration, wake
from test_operations import env as env

from pjt03.adapters.dynamo import Store
from pjt03.common.config import OperationsLedger
from pjt03.daily import early
from pjt03.daily.export import early_development
from pjt03.daily.scope import exclusions
from pjt03.editorial.selection import Hold
from pjt03.operations import runtime
from pjt03.reader.contract import ApiError
from pjt03.run_control.costs import PROVIDER_LIMITS, ROUTES, Budget, Usage


@pytest.fixture
def isolated(env, monkeypatch):
    base, clock = env
    settings = OperationsLedger("early")
    for k, v in dict(TABLE=settings.table, PURPOSE="early", UNTIL=early.STOP.isoformat()).items():
        monkeypatch.setenv(k, v)
    c = base.client
    assert base.table == settings.table
    clock.at = early.START.replace(hour=16, minute=0)
    store = Store(c, settings)
    data = registration()
    records = {"development": data["exclusions"]["development"]}
    data["exclusions"] = records
    data["permit"].update(
        purpose="early",
        source=early.SOURCE_ID,
        policy_id=early.POLICY_ID,
        expires_at=early.STOP.isoformat(),
        limit_micro_usd=4_000_000,
        excluded_event_ids=exclusions(records, "early")["excluded_event_ids"],
    )
    runtime.install(store, clock.at, data)
    assert wake((store, clock)) == "DISABLED"
    runtime.toggle(store, clock.at, dict(enabled=True, revision=1))
    yield store, clock
    assert not base.get("SETUP", "READY")


@pytest.mark.parametrize("approve", [True, False])
def test_private_cycle(isolated, monkeypatch, approve):
    store, clock = isolated
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert call(isolated, "v1/session") == dict(role="operator", private_features=True)
    with pytest.raises(ApiError):
        call(isolated, "v1/session", user="reader")
    clock.at = clock.at.replace(hour=15, minute=45)
    with pytest.raises(ValueError):
        wake(isolated)
    clock.advance(900)
    assert wake(isolated) == "DONE"
    assert wake(isolated) == "DUPLICATE"
    assert calls == ["rss", "select", "article", "check", "question"]
    assert early_development(store) == [dict(canonical_url="https://arxiv.org/abs/" + ID)]
    (draft,) = call(isolated, "admin/desk")["articles"]
    if approve:
        call(
            isolated,
            "admin/decision",
            dict(
                id=draft["id"],
                version=draft["version"],
                action="approve_both",
                confirmed=True,
                reason="照合済み",
            ),
        )
    else:
        clock.at = early.START.replace(day=17, hour=6, minute=45, second=1)
        with pytest.raises(Hold, match="WINDOW_CLOSED"):
            call(
                isolated,
                "admin/decision",
                dict(
                    id=draft["id"],
                    version=draft["version"],
                    action="approve",
                    confirmed=True,
                    reason="期限後",
                ),
            )
    assert not call(isolated, "v1/news")["items"]
    clock.at = early.START.replace(day=17, hour=7)
    wake(isolated)
    with pytest.raises(ApiError):
        call(isolated, "v1/news", user="reader")
    assert len(call(isolated, "v1/news")["items"]) == int(approve)
    clock.advance(900)
    assert wake(isolated) == "OK"
    assert not call(isolated, "admin/desk")["articles"][0]["facts"]
    clock.at = early.LAST.replace(hour=16, minute=0)
    wake(isolated)
    clock.at = early.STOP
    with pytest.raises(ApiError):
        call(isolated, "v1/news")
    assert wake(isolated) == "EXPIRED"
    assert len(calls) == 5


@pytest.mark.parametrize("stage,outputs", [("article", 65_536), ("check", 160_000)])
def test_provider_limit(isolated, stage, outputs):
    store, clock = isolated
    b = Budget(store, 4_000_000, 8192, outputs)
    route = ROUTES[stage]
    # Two calls fit the shared budget but exceed this provider's daily cap.
    assert PROVIDER_LIMITS[route.provider] < 2 * route.micros(8192, outputs) <= b.limit_micro_usd

    def request(event):
        return b.reserve(clock.at.date(), clock.at, event, stage, "x", simulated=False)

    t = request("a")
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        request("b")
    b.settle(t, clock.at, "DONE", usage=Usage(8192, outputs, 0, 0, 0))
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        request("b")
    clock.advance(86400)
    request("b")


def test_shorter_ttl_and_unresolved_reservation(isolated):
    store, clock = isolated
    store.commit(dict(pk="REVIEW", sk="temporary", expires_at=123))
    assert store.get("REVIEW", "temporary")["expires_at"] == 123
    b = Budget(store, 4_000_000, 8192, 65_536)

    def request(event):
        return b.reserve(clock.at.date(), clock.at, event, "article", "x", simulated=False)

    b.settle(request("a"), clock.at, "CANCELLED")
    b.settle(request("b"), clock.at, "UNKNOWN")
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        request("c")


def test_afternoon_day_rollover_and_replay(isolated, monkeypatch):
    _, clock = isolated
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    for hour, minute, second, day in [(15, 59, 59, "2026-12-16"), (16, 0, 0, "2026-12-17")]:
        clock.at = early.START.replace(hour=hour, minute=minute, second=second)
        desk = call(isolated, "admin/desk")
        assert desk["inspection"]["day"] == desk["insights"]["days"][-1]["day"] == day
        if second:
            with pytest.raises(ValueError):
                wake(isolated)
            assert not calls
    for hour, minute in [(16, 0), (16, 15), (17, 0), (18, 3)]:
        clock.at = early.START.replace(hour=hour, minute=minute)
        assert wake(isolated) == "DONE"
    assert calls == ["rss", "select", "article", "check", "question"]


def test_early_schedule_slots():
    day = early.START.replace(day=17)
    for hour in range(24):
        for minute in range(60):
            expected = (
                (hour in (16, 17) and minute in (0, 15, 30, 45))
                or ((hour < 7 or hour >= 18) and minute in (3, 18, 33, 48))
                or (hour == 7 and minute in (0, 5, 10, 15))
            )
            assert early.scheduled(day.replace(hour=hour, minute=minute)) == expected
    assert not early.scheduled(early.START.replace(hour=7))
    assert not early.scheduled(early.STOP.replace(minute=3))


def test_same_table_separate_grants_and_scoped_purge(isolated, monkeypatch):
    from pjt03.daily.desk import decision_key
    from pjt03.daily.retention import expire

    old, clock = isolated
    daily = Store(old.client, OperationsLedger())
    assert daily.table == old.table
    for db in (old, daily):
        db.commit(dict(**decision_key(db, "same", 1), reason="private"))
        db.commit(dict(pk="NEWS", sk="same", scope=db.settings.purpose))
    assert [item["scope"] for item in daily.query("NEWS", "")] == ["daily"]
    monkeypatch.setattr(daily.client, "scan", lambda **kw: pytest.fail("daily must not scan"))
    assert expire(daily, clock.now(), revoke=True) == 2
    assert not daily.get("NEWS", "same") and "reason" not in daily.get("DECISION", "same#V#1")
    assert old.get("NEWS", "same")["scope"] == "early"
    assert old.get("DECISION#same", "V#1")["reason"] == "private"


@pytest.mark.parametrize("arrives_at", [17, 18, None])
def test_empty_feed_waits_then_settles_once(isolated, monkeypatch, arrives_at):
    store, clock = isolated

    def item(at, **fields):
        return ir(at=at, **fields) if at.hour == arrives_at else ""

    calls = mock_services(isolated, monkeypatch, item)
    pk = "INBOX#cs.IR"
    assert wake(isolated) == "WAITING"
    first = store.get(pk, "TRY#2026-12-16#1")
    assert first["feed_counts"]["received"] == 0 and first["reason"] == "EMPTY_UNCONFIRMED"
    assert not list(store.query(pk, "ITEM#"))
    assert wake(isolated) == "DUPLICATE" and calls == ["rss"]

    for minute in (15, 30, 45):
        clock.at = early.START.replace(hour=16, minute=minute)
        assert wake(isolated) == "WAITING"
        assert calls == ["rss"]
    clock.at = early.START.replace(hour=17)
    assert wake(isolated) == ("DONE" if arrives_at == 17 else "WAITING")
    assert store.get(pk, "TRY#2026-12-16#2")["feed_counts"]["received"] == int(arrives_at == 17)
    for minute in (15, 30, 45):
        clock.at = early.START.replace(hour=17, minute=minute)
        assert wake(isolated) == ("DONE" if arrives_at == 17 else "WAITING")
        assert calls.count("rss") == 2
    for minute in (3, 18):
        clock.at = early.START.replace(hour=18, minute=minute)
        assert wake(isolated) == "DONE"
    assert store.get(pk, "RUN#2026-12-16")["count"] == int(bool(arrives_at))
    assert calls == ["rss"] * (2 if arrives_at == 17 else 3) + (
        ["select", "article", "check", "question"] if arrives_at else []
    )


def test_early_costs_exclude_normal_ledger_and_preserve_legacy_totals(isolated):
    store, clock = isolated
    day = clock.now().date().isoformat()
    normal = Store(store.client, OperationsLedger())
    for db, value in [(normal, 99), (store, 12)]:
        db.commit(
            dict(pk="PROBE_DAY#" + day, sk="TOTAL", spent_micro_usd=value, reserved_micro_usd=4)
        )
    result = call(isolated, "admin/costs")
    assert result["incomplete"]
    assert result["total"] == dict(
        today=12, reserved=4, month=12, month_reserved=4, ceiling=4_000_000
    )
    assert result["providers"]["openai"]["ceiling"] == 3_000_000
    assert result["providers"]["google"]["ceiling"] == 1_000_000
    assert result["providers"]["google"]["today"] == result["providers"]["openai"]["today"] == 0
