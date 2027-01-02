"""A private December run never publishes an unapproved draft or accepts a reader."""

import json
from datetime import date, timedelta

import pytest
from test_early_harvest import ID, ir, issue
from test_operations import ROOT, call, mock_services, registration, wake
from test_operations import env as env

from pjt03.adapters import models
from pjt03.adapters.dynamo import Store
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.common.config import OperationsLedger
from pjt03.daily import early
from pjt03.daily.calls import Calls, Pause
from pjt03.daily.desk import Desk
from pjt03.daily.export import early_development
from pjt03.daily.policy import Permit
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
                confirmed_article_format="legacy",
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
                    confirmed_article_format="legacy",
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
    clock.at = early.STOP
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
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
        return b.reserve(
            clock.at.date(), clock.at, event, stage, "x", simulated=False, budget_purpose="daily"
        )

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
        return b.reserve(
            clock.at.date(),
            clock.at,
            event,
            "article",
            "x",
            simulated=False,
            budget_purpose="daily",
        )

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
    # Slots carry no dates. December's schedule is closed in the worker's entry point.
    assert early.scheduled(early.STOP.replace(month=3, minute=3))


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
    assert normal.partition("PROBE_DAY#" + day) == store.partition("PROBE_DAY#" + day)
    store.commit(dict(pk="PROBE_DAY#" + day, sk="TOTAL", spent_micro_usd=12, reserved_micro_usd=4))
    assert normal.get("PROBE_DAY#" + day, "TOTAL")["spent_micro_usd"] == 12
    result = call(isolated, "admin/costs")
    assert result["incomplete"]
    assert result["total"] == dict(
        today=12, reserved=4, month=12, month_reserved=4, ceiling=4_000_000
    )
    assert result["providers"]["openai"]["ceiling"] == 3_000_000
    assert result["providers"]["google"]["ceiling"] == 1_000_000
    assert result["providers"]["google"]["today"] == result["providers"]["openai"]["today"] == 0


def test_owner_editions_keep_five_slots_from_their_last_policy_on(isolated):
    store, clock = isolated
    owner = Desk(store, clock, runtime.active(store, clock.at))
    normal = Store(store.client, OperationsLedger("daily"))
    formal = Desk(normal, clock, Permit("daily", "fixture", owner.permit.until, frozenset()))
    for edition in (*(date(2026, 12, d) for d in range(22, 29)), date(2027, 2, 3)):
        assert owner.issue_limit(edition) == (5 if edition >= date(2026, 12, 23) else 3)
        assert formal.issue_limit(edition) == 3


def _eight_papers(isolated, monkeypatch, *, legacy=True):
    _, clock = isolated
    calls = mock_services(isolated, monkeypatch, legacy=legacy)
    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]

    def feed(self, source, headers):
        # Saturday's feed still carries Friday's issue.
        at = clock.at - timedelta(days=max(0, clock.at.weekday() - 4))
        return issue(
            *(
                ir(
                    paper=f"2612.9000{i}",
                    at=at,
                    title=sample["title"] + f" Study {i}",
                    abstract=" ".join(sample["facts"]),
                )
                for i in range(1, 9)
            ),
            at=at,
        )

    monkeypatch.setattr(HttpsFeed, "get", feed)
    return calls


@pytest.mark.parametrize("day,approved", [(23, 6), (27, 4)])
def test_owner_five_slots_with_individual_approvals(isolated, monkeypatch, day, approved):
    store, clock = isolated
    if day == 23:
        # A carried draft competes with the new shortlist for the same five slots.
        clock.at = early.START.replace(day=21, hour=16)
        mock_services(isolated, monkeypatch, lambda at, **kw: ir("2612.99999", at=at, **kw))
        assert wake(isolated) == "DONE"
        clock.at = clock.at.replace(day=22, hour=7)
        wake(isolated)
        clock.advance(900)
        wake(isolated)
    clock.at = early.START.replace(day=day - 1, hour=16)
    calls = _eight_papers(isolated, monkeypatch)
    assert wake(isolated) == "DONE"
    rows = call(isolated, "admin/desk")["articles"]
    new = [r for r in rows if not r["carried"]]
    assert len(new) == calls.count("article") == calls.count("question") == 5
    assert all(r["state"] == "READY" for r in rows)

    def approve(row):
        call(
            isolated,
            "admin/decision",
            dict(
                id=row["id"],
                version=row["version"],
                action="approve",
                confirmed=True,
                confirmed_article_format="legacy",
                reason="確認",
            ),
        )

    clock.at = clock.at.replace(day=day, hour=6, minute=45)
    for row in rows[:approved]:
        approve(row)
    if day == 27:
        clock.advance(1)
        with pytest.raises(Hold, match="WINDOW_CLOSED"):
            approve(rows[-1])
    assert not call(isolated, "v1/news")["items"]
    clock.at = clock.at.replace(hour=7, minute=0, second=0)
    assert wake(isolated) == "PUBLISHED"
    issue = store.get("ISSUE", clock.at.date().isoformat())
    assert issue["carry"] == max(0, approved - 5)
    assert set(issue["ids"]) == {r["id"] for r in new[:approved]}
    assert len(call(isolated, "v1/news")["items"]) == min(approved, 5)
    clock.advance(900)
    assert wake(isolated) == "OK"


@pytest.mark.parametrize(
    "used,first_n,attempts,ready",
    [(0, 0, 3, 3), (0, 3, 6, 3), (0, 4, 6, 2), (3, 1, 3, 2), (6, 0, 0, 0)],
)
def test_issue_refills_only_until_three_ready_or_six_started(
    isolated, monkeypatch, used, first_n, attempts, ready
):
    store, clock = isolated
    due = (clock.at.date() + timedelta(days=1)).isoformat()
    key = "PROBE#" + due
    calls = _eight_papers(isolated, monkeypatch)

    if first_n:
        dec = models.decode_reply
        rejected = 0

        def reject(route, reply):
            nonlocal rejected
            text, usage = dec(route, reply)
            ob = json.loads(text)
            if "claims" in ob and rejected < first_n:
                ob["claims"][0]["verdicts"][0]["verdict"] = "不足"
                rejected += 1
            return json.dumps(ob, ensure_ascii=False), usage

        monkeypatch.setattr(models, "decode_reply", reject)

    store.commit(dict(pk=key, sk="DRAFTS", events=[str(i) * 64 for i in range(used)]))
    if used == 3:
        # Pause between the first article and its check. Its ID is in both
        # the ledger and the next eligible batch, so two other slots remain.
        invoke = Calls.__call__

        def stop_before_check(self, event, stage, **fields):
            if stage == "check":
                raise Pause("TIME_SLICE")
            return invoke(self, event, stage, **fields)

        with monkeypatch.context() as patch:
            patch.setattr(Calls, "__call__", stop_before_check)
            assert wake(isolated) == "WAITING"
        assert len(store.get(key, "DRAFTS")["events"]) == 4
        clock.at += timedelta(minutes=15)
    wake(isolated)
    wake(isolated)

    night = store.get("NIGHT", due)
    capacity = 6 - used
    target = min(3, capacity)
    assert (
        night["max_micro_usd"]
        == 8 * 1792 + capacity * (73728 + 65536 + 86016 + 65536) + target * 34560
    )
    rows = call(isolated, "admin/desk")["articles"]
    reviews = list(store.query("REVIEW", ""))

    assert calls.count("select") == 8
    # The synthetic repair returns the identical draft. Preserve its initial verdict.
    assert calls.count("article") == attempts + first_n
    assert calls.count("check") == attempts
    assert calls.count("question") == ready
    assert sum(r["state"] == "READY" for r in rows) == ready
    assert sum(r["state"] == "AUDIT" for r in rows) == first_n
    assert not any(r["state"] in {"APPROVED", "PUBLISHED"} for r in rows)
    assert (
        sum(r["state"] == "DEFERRED" and r["reason"] == "DRAFT_LIMIT" for r in reviews)
        == 8 - attempts
    )
    assert len(store.get(key, "DRAFTS")["events"]) == used + attempts <= 6
    assert not call(isolated, "v1/news")["items"]


@pytest.mark.parametrize("day,limit,last", [(21, 3, 6), (22, 5, 6), (24, 5, 8)])
def test_reject_after_done_fills_from_deferred_until_exhausted(
    isolated, monkeypatch, day, limit, last
):
    _, clock = isolated
    clock.at = early.START.replace(day=day, hour=16)
    if last == 8:
        monkeypatch.setattr("pjt03.daily.followup.INLINE_SPARES_BYTES", 1)
    calls = _eight_papers(isolated, monkeypatch)

    assert wake(isolated) == "DONE"
    rows = call(isolated, "admin/desk")["articles"]
    ready = [r for r in rows if r["state"] == "READY"]
    seen = {r["id"] for r in ready}
    assert calls.count("select") == 8
    assert calls.count("article") == calls.count("check") == calls.count("question") == limit
    assert len(ready) == len(seen) == limit

    for used in range(limit, last + 1):
        attempts = min(used + 1, last)
        new_count = attempts - used
        ready_count = limit - 1 + new_count
        row = ready[0]
        call(
            isolated,
            "admin/decision",
            dict(
                id=row["id"],
                version=row["version"],
                action="reject",
                reason="誤りあり",
                confirmed=False,
            ),
        )
        clock.advance(900)
        assert wake(isolated) == "DONE"

        rows = call(isolated, "admin/desk")["articles"]
        ready = [r for r in rows if r["state"] == "READY"]
        ready_ids = {r["id"] for r in ready}
        assert calls.count("select") == 8
        assert calls.count("article") == calls.count("check") == calls.count("question") == attempts
        assert row["id"] not in ready_ids
        rejected = next(r for r in rows if r["id"] == row["id"])
        assert rejected["returnable"] == (ready_count < limit)
        assert len(ready) == ready_count
        assert len(ready_ids - seen) == new_count
        seen |= ready_ids

    assert len(seen) == last
    # A rejected item can re-enter only after the last replacement is exhausted.
    call(
        isolated,
        "admin/decision",
        dict(
            id=rejected["id"],
            version=rejected["version"],
            action="rewrite",
            confirmed=True,
            reason="出典を再確認",
        ),
    )
    assert sum(r["state"] == "REWRITE" for r in call(isolated, "admin/desk")["articles"]) == 1


@pytest.mark.parametrize(
    "decision", ["approve_both", "expire", "reject", "after_cutoff", "missed", "revoked"]
)
def test_one_more_morning_only(isolated, monkeypatch, decision):
    store, clock = isolated
    clock.at = early.START.replace(day=21, hour=16, minute=0)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"

    def view():
        return call(isolated, "admin/desk")["articles"][0]

    def decide(action):
        d = view()
        return call(
            isolated,
            "admin/decision",
            dict(
                id=d["id"],
                version=d["version"],
                action=action,
                confirmed=True,
                **(
                    {"confirmed_article_format": "legacy"}
                    if action in ("approve", "approve_both")
                    else {}
                ),
                reason="原稿確認済み",
            ),
        )

    assert view()["approval_last"] == "2026-12-23"
    if decision == "revoked":
        from pjt03.daily.retention import expire

        binding = store.get("SETUP", "READY")
        binding["revoked"] = True
        store.commit(binding)
        assert expire(store, clock.at.replace(day=22, hour=7, minute=15))
        (row,) = store.query("NEWS", "")
        assert not row["evidence"]["facts"] and row["expired"]
        return
    if decision == "after_cutoff":
        clock.at = clock.at.replace(day=22, hour=6, minute=46)
        decide("approve")
    if decision == "reject":
        decide("reject")
    clock.at = clock.at.replace(day=22, hour=7, minute=0)
    wake(isolated)
    assert not call(isolated, "v1/news")["items"]
    clock.advance(900)
    wake(isolated)
    if decision == "reject":
        assert not view()["facts"] and not view().get("expired")
        return
    if decision == "after_cutoff":
        assert not view()["facts"]
        clock.at = clock.at.replace(day=23, hour=7, minute=0)
        wake(isolated)
        assert call(isolated, "v1/news")["items"][0]["date"] == "2026-12-23"
        days = call(isolated, "admin/desk")["insights"]["days"]
        assert [(d["visible"], d["published"]) for d in days[-2:]] == [(0, 0), (1, 1)]
        return
    assert view()["carried"] and view()["facts"]
    assert view()["approval_day"] == "2026-12-23"
    assert view()["freshness_hours"] == 72
    clock.at = clock.at.replace(day=23, hour=6, minute=45)
    if decision == "expire":
        clock.advance(1)
        assert view()["approval_closed"] and "freshness_hours" not in view()
        with pytest.raises(Hold, match="WINDOW_CLOSED"):
            decide("approve")
    else:
        decide("approve" if decision == "missed" else decision)
        assert not view()["facts"]
    clock.at = clock.at.replace(hour=7, minute=0, second=0)
    if decision == "missed":
        clock.at = clock.at.replace(day=24)
        wake(isolated)
        assert not call(isolated, "v1/news")["items"]
        return
    wake(isolated)
    assert len(call(isolated, "v1/news")["items"]) == int(decision != "expire")
    clock.advance(900)
    wake(isolated)
    assert not view()["facts"]
    assert bool(view().get("expired")) == (decision == "expire")
    assert calls == ["rss", "select", "article", "check", "question"]


def test_extra_day_requires_full_permission_and_freshness():
    day = early.LAST.date() - timedelta(days=1)
    stop = int(early.STOP.timestamp() * 1000)
    limit = early.carry_limit(day, "early", stop)
    assert limit
    assert not early.carry_limit(day, "daily", stop)
    assert not early.carry_limit(early.LAST.date(), "early", stop)
    assert not early.carry_limit(day, "early", limit * 1000)
    row = dict(
        due=day.isoformat(),
        state="READY",
        evidence=dict(facts=["根拠"]),
        review_until=limit - 86400,
        carry_until=limit,
        published_at=limit * 1000 - early.MAX_AGE,
    )
    assert early.carry_deadline(row) == limit
    assert not early.carry_deadline(dict(row, retired_hash="removed"))
    assert not early.carry_deadline(dict(row, expired=True))
    assert not early.carry_deadline(dict(row, state="HELD"))
    assert not early.carry_deadline(dict(row, published_at=row["published_at"] - 1))
    assert not early.carry_deadline(dict(row, deadline=limit * 1000))
    rights = dict(until=limit * 1000 + 1, carry_until=limit)
    row["release"] = dict(rights=rights)
    assert early.carry_deadline(row) == limit
    rights["until"] -= 1
    assert not early.carry_deadline(row)


@pytest.mark.parametrize(("day", "cap", "question"), [(18, 8192, 2560), (21, 16384, 8192)])
def test_initial_and_repair_ceiling_by_delivery_day(isolated, monkeypatch, day, cap, question):
    store, clock = isolated
    clock.at = clock.at.replace(day=day)
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    edition = (clock.at.date() + timedelta(days=1)).isoformat()
    assert wake(isolated) == "DONE", store.get("NIGHT", edition).get("reason")
    amounts = {r["stage"]: r["reserved_micro_usd"] for r in store.query("PROBE#" + edition, "TRY#")}
    assert amounts["article"] == ROUTES["article"].micros(8192, cap)
    assert amounts["question"] == ROUTES["question"].micros(10240, question)
    repair = ROUTES["article"].micros(16384, cap) + amounts["check"]
    assert store.get("NIGHT", edition)["max_micro_usd"] == sum(amounts.values()) + repair


@pytest.mark.parametrize("revoked", [True, False], ids=["withdrawal", "expiry"])
def test_early_cleanup_without_reason_scan(isolated, monkeypatch, revoked):
    from pjt03.operations.worker import execute

    store, clock = isolated
    store.commit(
        dict(pk="DECISION#legacy", sk="V#1", reason="remove"),
        dict(pk="DECISION#legacy", sk="V#2", action="approve"),
    )
    if revoked:
        binding = store.get("SETUP", "READY")
        binding["revoked"] = True
        store.commit(binding)
        clock.at = early.STOP - timedelta(seconds=1)
    else:
        clock.at = early.STOP
    original = store.client.scan
    projections = []

    def audit(**kwargs):
        assert "reason" not in str(kwargs)
        assert kwargs["Select"] == "SPECIFIC_ATTRIBUTES"
        names = kwargs["ExpressionAttributeNames"]
        fields = [part.strip() for part in kwargs["ProjectionExpression"].split(",")]
        assert {names.get(field, field) for field in fields} == {"pk", "sk", "revision"}
        response = original(**kwargs, Limit=1)
        projections.extend(set(item) for item in response["Items"])
        return response

    monkeypatch.setattr(store.client, "scan", audit)
    monkeypatch.setenv("LIVE_ENABLED", "false")
    for removed in (1, 0):
        projections.clear()
        assert execute(store, clock, {}, lane="job") == {"state": "EXPIRED", "removed": removed}
        assert projections == [{"pk", "sk", "revision"}] * 2
    assert "reason" not in store.get("DECISION#legacy", "V#1")
    assert store.get("DECISION#legacy", "V#2")["revision"] == 1


@pytest.mark.parametrize("day,limit,amount", [(21, 1536, 1792), (22, 4096, 3277)])
def test_selection_reserves_matching_limit_and_accepts_complete_answer(
    isolated, monkeypatch, day, limit, amount
):
    store, clock = isolated
    clock.at = clock.at.replace(day=day)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    send, decode = models.send_once, models.decode_reply

    def capture(route, prompt, data, cap, **kwargs):
        if route == ROUTES["select"]:
            assert cap == limit and route.effort == "high"
            assert "early" not in json.loads(data)
        return send(route, prompt, data, cap, **kwargs)

    def at_cap(route, reply):
        text, usage = decode(route, reply)
        if route == ROUTES["select"]:
            usage = Usage(500, 150, limit - 150, 0, 0)
        return text, usage

    monkeypatch.setattr(models, "send_once", capture)
    monkeypatch.setattr(models, "decode_reply", at_cap)
    assert wake(isolated) == "DONE"
    assert calls.count("select") == 1 and "article" in calls
    (ticket,) = [
        r for r in store.query(f"PROBE#2026-12-{day + 1}", "TRY#") if r["stage"] == "select"
    ]
    assert ticket["reserved_micro_usd"] == amount
    assert ticket["max_output"] == limit
    assert ticket["actual_micro_usd"] == ROUTES["select"].micros(500, limit)


@pytest.mark.parametrize("failed,expected", [(2, 5), (6, 2), (8, 0)])
def test_budgeted_night_uses_next_candidates_without_repeating_holds(
    isolated, monkeypatch, failed, expected
):
    store, clock = isolated
    clock.at = early.START.replace(day=24, hour=16)
    calls = _eight_papers(isolated, monkeypatch)
    decode = models.decode_reply
    checked = 0

    def reject(route, reply):
        nonlocal checked
        text, usage = decode(route, reply)
        ob = json.loads(text)
        if "claims" in ob and checked < failed:
            ob["claims"][0]["verdicts"][0]["verdict"] = "不足"
            checked += 1
        return json.dumps(ob, ensure_ascii=False), usage

    monkeypatch.setattr(models, "decode_reply", reject)
    assert wake(isolated) == "DONE"
    clock.advance(900)
    assert wake(isolated) == "DONE"
    assert calls.count("select") == 8
    assert calls.count("check") == min(8, failed + 5)
    assert len(set(store.get("PROBE#2026-12-25", "DRAFTS")["events"])) == failed + expected
    assert store.get("NIGHT", "2026-12-25")["initial_supply"]["papers"] == expected
    assert not call(isolated, "v1/news")["items"]


def test_spare_with_changed_evidence_is_skipped_before_any_generation(isolated, monkeypatch):
    store, clock = isolated
    clock.at = early.START.replace(day=24, hour=16)
    monkeypatch.setattr("pjt03.daily.followup.INLINE_SPARES_BYTES", 1)
    calls = _eight_papers(isolated, monkeypatch)
    assert wake(isolated) == "DONE"
    batch = store.get("CACHE", "SPARES#2026-12-25")
    first, second, _ = batch["entries"]
    snapshot = store.get("CACHE", first["ref"])
    snapshot["entry"]["evidence"]["original_title"] += " altered"
    store.commit(snapshot)
    row = call(isolated, "admin/desk")["articles"][0]
    call(
        isolated,
        "admin/decision",
        dict(
            id=row["id"],
            version=row["version"],
            action="reject",
            reason="誤りあり",
            confirmed=False,
        ),
    )
    clock.advance(900)
    assert wake(isolated) == "DONE"
    assert calls.count("select") == 8 and calls.count("article") == 6
    assert not store.get("NEWS", first["sk"])
    assert store.get("NEWS", second["sk"])["state"] == "READY"


def test_budget_stop_before_seventh_article_preserves_earlier_checks(isolated, monkeypatch):
    store, clock = isolated
    clock.at = early.START.replace(day=24, hour=16)
    calls = _eight_papers(isolated, monkeypatch)
    decode = models.decode_reply
    invoke = Calls.__call__
    seen = set()

    def reject(route, reply):
        text, usage = decode(route, reply)
        ob = json.loads(text)
        if "claims" in ob and len(seen) <= 6:
            ob["claims"][0]["verdicts"][0]["verdict"] = "不足"
        return json.dumps(ob, ensure_ascii=False), usage

    def stop(self, event, stage, **fields):
        if stage == "article":
            seen.add(event.event_id)
            if len(seen) == 7:
                raise Pause("BUDGET_BLOCKED")
        return invoke(self, event, stage, **fields)

    monkeypatch.setattr(models, "decode_reply", reject)
    with monkeypatch.context() as patch:
        patch.setattr(Calls, "__call__", stop)
        assert wake(isolated) == "WAITING"
    assert calls.count("check") == 6
    assert store.get("NIGHT", "2026-12-25")["reason"] == "BUDGET_BLOCKED"
    clock.advance(900)
    assert wake(isolated) == "DONE"
    assert calls.count("select") == 8
    assert calls.count("check") == 8
    assert store.get("NIGHT", "2026-12-25")["initial_supply"]["papers"] == 2


def test_validation_summary_on_dashboard(isolated, monkeypatch):
    from pjt03.daily.pipeline import FIELDS

    store, clock = isolated
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "NO_PUBLICATION"
    clock.advance(900)
    assert wake(isolated) == "OK"
    day = clock.at.date().isoformat()
    night = store.get("NIGHT", day)
    assert night["validation_counts"] == {}
    night.update(
        state="PARTIAL",
        validation_counts={"UNCHECKED_TEXT": 1},
        reason="DISCOVERY_PARTIAL",
        pipeline={**dict.fromkeys(FIELDS, 0), "validation_hold": 1},
    )
    store.commit(night)
    days = call(isolated, "admin/desk")["insights"]["days"]
    assert next(d for d in days if d["day"] == day)["validation_summary"] == "照合範囲 1件"
    for invalid in (None, {"=secret": 1}, {"NUMBER_MISMATCH": 2}):
        night = store.get("NIGHT", day)
        night["validation_counts"] = invalid
        store.commit(night)
        days = call(isolated, "admin/desk")["insights"]["days"]
        assert "=secret" not in str(days)
        assert "validation_summary" not in next(d for d in days if d["day"] == day)


@pytest.mark.parametrize(
    "run_day, reason, label",
    [
        (21, "INVALID_OUTPUT", "応答形式 1件"),
        (22, "ARTICLE_OUTPUT_LIMIT", "生成の出力上限 1件"),
    ],
)
def test_partial_article_at_cap_settled_and_reported_once(
    isolated, monkeypatch, run_day, reason, label
):
    store, clock = isolated
    clock.at = clock.at.replace(day=run_day)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    original = models.decode_reply

    def decode(route, reply):
        if calls[-1] == "article":
            return '{"title":"unfinished', Usage(100, 84, 16300, 0, 0)
        return original(route, reply)

    monkeypatch.setattr(models, "decode_reply", decode)
    assert wake(isolated) == "DONE"
    day = f"2026-12-{run_day + 1}"
    night = store.get("NIGHT", day)
    assert night["generation_counts"] == {reason: 1}
    (attempt,) = [r for r in store.query("PROBE#" + day, "TRY#") if r["stage"] == "article"]
    assert attempt["max_output"] == 16384 and attempt["status"] == "SETTLED"
    days = call(isolated, "admin/desk")["insights"]["days"]
    assert next(d for d in days if d["day"] == day)["generation_summary"] == label
    wake(isolated)
    assert calls.count("article") == 1 and not list(store.query("NEWS", ""))


@pytest.mark.parametrize(
    "index,refs,category",
    [
        (5, [], "MISSING_PREMISE"),
        (6, ["A03", "A06"], "INFERENCE_REFERENCE"),
    ],
)
def test_premise_in_review_and_dashboard(isolated, monkeypatch, index, refs, category):
    from pjt03.daily.pipeline import premise_summary

    store, clock = isolated
    clock.at = clock.at.replace(day=22)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    send = models.send_once

    def missing(*args, **kwargs):
        reply = send(*args, **kwargs)
        if calls[-1] == "check":
            body = json.loads(reply.body["text"])
            body["claims"][index]["verdicts"][0].update(evidence=refs, reason="記録禁止の照合理由")
            reply.body["text"] = json.dumps(body)
        return reply

    monkeypatch.setattr(models, "send_once", missing)
    assert wake(isolated) == "DONE"
    (record,) = store.query("REVIEW", "")
    assert record["reason"] == "PREMISE_REQUIRED" and record["check_origin"] == "validation"
    diag = record["premise_check"]
    assert set(diag) == {"field", "category"} and diag["category"] == category
    label = premise_summary(record["reason"], record["check_origin"], diag)
    assert label
    desk = call(isolated, "admin/desk")
    (review,) = desk["reviews"]
    assert review["premise_summary"] == label
    day = next(r for r in desk["insights"]["days"] if r["day"] == "2026-12-23")
    assert day["validation_summary"] == label + " 1件"
    assert "記録禁止の照合理由" not in str([record, desk])
    assert calls.count("check") == 1 and not list(store.query("NEWS", ""))


@pytest.mark.parametrize("run_day,visible", [(21, 0), (22, 0), (22, 1563)])
def test_paper_check_budget_and_diagnostic(isolated, monkeypatch, run_day, visible):
    store, clock = isolated
    clock.at = clock.at.replace(day=run_day)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    cap = 4096 if run_day == 21 else 8192
    original = models.decode_reply

    def decode(route, reply):
        if calls[-1] == "check":
            assert route.effort == "high"
            return ('{"claims":"unfinished' if visible else None), Usage(
                100, visible, cap - visible, 0, 0
            )
        return original(route, reply)

    monkeypatch.setattr(models, "decode_reply", decode)
    assert wake(isolated) == "DONE"
    day = f"2026-12-{run_day + 1}"
    night = store.get("NIGHT", day)
    code = "CHECK_OUTPUT_LIMIT" if cap == 8192 else "INVALID_OUTPUT"
    label = "照合の出力上限 1件" if cap == 8192 else "応答形式 1件"
    assert night["check_error_counts"] == {code: 1}
    assert night["pipeline"]["check_error"] == 1
    assert night["pipeline"]["judge_hold"] == night["pipeline"]["validation_hold"] == 0
    (ticket,) = [r for r in store.query("PROBE#" + day, "TRY#") if r["stage"] == "check"]
    assert ticket["max_output"] == cap and ticket["status"] == "SETTLED"
    assert ticket["reserved_micro_usd"] == ROUTES["check"].micros(12288, cap)
    assert ticket["actual_micro_usd"] == ROUTES["check"].micros(100, cap)
    days = call(isolated, "admin/desk")["insights"]["days"]
    assert next(d for d in days if d["day"] == day)["check_error_summary"] == label
    wake(isolated)
    assert calls.count("check") == 1 and not list(store.query("NEWS", ""))


def test_paper_check_complete_at_exact_limit(isolated, monkeypatch):
    store, clock = isolated
    clock.at = clock.at.replace(day=22)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    original = models.decode_reply

    def decode(route, reply):
        text, usage = original(route, reply)
        return (text, Usage(100, 1500, 6692, 0, 0)) if calls[-1] == "check" else (text, usage)

    monkeypatch.setattr(models, "decode_reply", decode)
    assert wake(isolated) == "DONE"
    night = store.get("NIGHT", "2026-12-23")
    assert night["check_error_counts"] == {} and night["pipeline"]["passed"] == 1


@pytest.mark.parametrize("stage", ["select", "article", "check"])
def test_resume_preserves_limit_without_resending(isolated, monkeypatch, stage):
    from pjt03.daily import jobs

    store, clock = isolated
    clock.at = clock.at.replace(day=22)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    original = models.decode_reply
    edit = jobs.edit_events

    def decode(route, reply):
        if calls[-1] == stage:
            return None, Usage(
                100, 0, {"select": 4096, "check": 8192, "article": 16384}[stage], 0, 0
            )
        return original(route, reply)

    def pause(*args, **kwargs):
        edit(*args, **kwargs)
        raise jobs.Pause("TIME_SLICE")

    monkeypatch.setattr(models, "decode_reply", decode)
    monkeypatch.setattr(jobs, "edit_events", pause)
    assert wake(isolated) == "WAITING"
    monkeypatch.setattr(jobs, "edit_events", edit)
    clock.at += timedelta(minutes=15)
    assert wake(isolated) == "DONE"
    assert calls.count(stage) == 1
    (r,) = store.query("REVIEW", "")
    assert r["reason"] == stage.upper() + "_OUTPUT_LIMIT"
    night = store.get("NIGHT", "2026-12-23")
    assert night["check_error_counts"] == ({"CHECK_OUTPUT_LIMIT": 1} if stage == "check" else {})
    assert night["generation_counts"] == ({"ARTICLE_OUTPUT_LIMIT": 1} if stage == "article" else {})
    assert night["pipeline"]["selection_hold"] == int(stage == "select")
    assert night["pipeline"]["check_error"] == int(stage == "check")
    assert night["pipeline"]["generation_hold"] == int(stage == "article")


def test_incomplete_reasons_do_not_expose_raw_labels():
    from pjt03.daily.pipeline import check_error_counts, check_error_text

    row = dict(event_id="x", status="HELD", selection={"test": True}, reason="sensitive")
    assert check_error_counts([row], {"x"}) == {"OTHER": 1}
    assert check_error_text({"sensitive": 1}, 1) is None
    assert check_error_text({"CHECK_OUTPUT_LIMIT": 1}, 2) is None
    assert check_error_text(None, 0) is None


def test_diagnostic_exception_cannot_prevent_settlement(isolated, monkeypatch):
    from pjt03.daily import calls as gateway

    store, clock = isolated
    clock.at = clock.at.replace(day=22)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    original = models.decode_reply
    parse = gateway.parse_response
    seen = []

    def decode(route, reply):
        if calls[-1] == "check":
            return None, Usage(100, 0, 8192, 0, 0)
        return original(route, reply)

    def flaky(text, stage):
        if stage == "check":
            seen.append(stage)
            if len(seen) == 1:
                raise RuntimeError("diagnostic failure")
        return parse(text, stage)

    monkeypatch.setattr(models, "decode_reply", decode)
    monkeypatch.setattr(gateway, "parse_response", flaky)
    assert wake(isolated) == "DONE"
    assert len(seen) == 2
    (ticket,) = [r for r in store.query("PROBE#2026-12-23", "TRY#") if r["stage"] == "check"]
    assert ticket["status"] == "SETTLED" and ticket["actual_micro_usd"] > 0
    assert not list(store.query("NEWS", ""))
    assert store.get("NIGHT", "2026-12-23")["check_error_counts"] == {"INVALID_OUTPUT": 1}


@pytest.mark.parametrize("retry,approve", [(True, True), (False, False)])
def test_web_check_recovery_and_zero_publication(isolated, monkeypatch, retry, approve):
    from pjt03.operations import probe

    store, clock = isolated
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    (draft,) = call(isolated, "admin/desk")["articles"]
    if approve:
        call(
            isolated,
            "admin/decision",
            dict(
                id=draft["id"],
                version=draft["version"],
                action="approve",
                reason="照合済み",
                confirmed=True,
                confirmed_article_format="legacy",
                review=dict(seconds=23, human="correct"),
            ),
        )
    clock.at = early.START.replace(day=17, hour=7)
    day = clock.at.date().isoformat()
    if retry:
        with monkeypatch.context() as m:
            m.setattr(probe, "verify_remote", lambda *_: "WEB_UNREACHABLE")
            assert wake(isolated) == "CHECK_REQUIRED"
        issue = store.get("ISSUE", day)
        assert issue and store.get("WEB_CHECK", day)["state"] == "CHECK_REQUIRED"
        clock.advance(300)
    assert wake(isolated) == ("PUBLISHED" if approve else "NO_PUBLICATION")
    if retry:
        assert store.get("ISSUE", day) == issue
    check = store.get("WEB_CHECK", day)
    assert check["state"] == "OK" and check["attempts"] == 1 + retry
    if retry:
        assert check["last_failure"] == "WEB_UNREACHABLE"
    clock.at = clock.at.replace(minute=15)
    assert wake(isolated) == "OK"
    assert store.get("MONITOR", day)["state"] == "OK"
    assert len(calls) == 5


def test_legacy_press_records_are_rejected_and_ignored(isolated, monkeypatch):
    from datetime import date
    from unittest.mock import Mock

    from test_discovery_pipeline import CURVE, DATA, RELEASE

    from pjt03.common.clock import millis
    from pjt03.common.config import digest, encoded
    from pjt03.daily import followup
    from pjt03.daily.desk import minute
    from pjt03.daily.harvest import HarvestError
    from pjt03.operations import discovery, releases, shared_run, worker

    store, clock = isolated
    day = date(2026, 12, 24)
    clock.at = minute(date(2026, 12, 23), 12)
    binding = store.get("SETUP", "READY")
    discovery.configure(
        binding,
        dict(
            routes=["durability"],
            metadata=True,
            search_bounds_verified=False,
            policy_id="test",
            min_interval_s=300,
            until=millis(early.STOP),
        ),
    )
    eid, fp, basis = "a" * 64, "b" * 64, "c" * 64
    rights = dict(
        press="openai",
        approval=fp,
        basis=basis,
        event=eid,
        day=str(day),
        grant=binding["grant"],
        plan=digest(encoded(binding["discovery_plan"])),
        review_until=millis(minute(day, 7, 15)) // 1000,
        until=millis(early.STOP),
        version="v1",
        routes=["press"],
        source_kind="official",
        source_date="2026-12-23",
    )
    binding.setdefault("primary_approvals", []).append(fp)
    binding["press_grants"] = {fp: basis}
    binding["release_grants"] = {fp: digest(encoded(rights))}
    row = dict(
        pk="NEWS",
        sk=eid,
        state="READY",
        due=str(day),
        review_until=rights["review_until"],
        evidence=dict(source_version="v1", facts=["fictional fact"]),
        release=dict(rights=rights, version="v1"),
    )
    marker = dict(pk="PRESS", sk=str(day), state="PENDING", grant=binding["grant"])
    store.commit(binding, row, marker)
    desk = Desk(store, clock, runtime.active(store, clock.now()))
    assert releases.allowed(binding, rights, clock.now()) is False
    assert desk._usable(row, binding, at=clock.now()) is False
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        followup._source(desk, day, row)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        releases.revoke(desk, eid, 1)
    with pytest.raises(ValueError):
        worker.execute(*isolated, {"action": "prepare_press", "edition": str(day)}, lane="job")
    assert "press_grants" not in shared_run.rules(binding)
    old = encoded(dict(DATA, data_through="2026-12-23", releases=[dict(RELEASE, day="2026-11-01")]))
    monkeypatch.setattr(
        discovery, "safe_get", Mock(side_effect=lambda url, *a, **k: {CURVE: old}[url])
    )
    clock.at = minute(date(2026, 12, 23), 16)
    with pytest.raises(HarvestError, match="INVALID_FEED"):
        discovery.discover(desk, day, Mock(side_effect=HarvestError("INVALID_FEED")))
    board = store.get(discovery.BOARD, str(day))
    assert board["refresh_papers"] is True and "paper_failure" not in board
