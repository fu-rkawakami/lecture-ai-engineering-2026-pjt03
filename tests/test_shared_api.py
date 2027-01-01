"""Shared daily HTTP routes on a frozen date, with a separate real clock and ledger."""

import json
from datetime import datetime, timedelta

import pytest
from test_early_harvest import ir
from test_early_operations import _eight_papers
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, wake
from test_operations import env as env
from test_operations_inspection import inspect, submit
from test_operator_quality import save

from pjt03.common.clock import JST, millis
from pjt03.common.rehearsal import rehearsal
from pjt03.daily.approval import proof_binding
from pjt03.daily.desk import Desk, minute
from pjt03.daily.policy import OWNER_POLICY, OWNER_STOP
from pjt03.daily.revision import FIELDS
from pjt03.editorial.selection import Hold
from pjt03.operations import console, discovery, manual, shared_io, shared_run
from pjt03.operations.owner_window import Window, prepare
from pjt03.reader.contract import ApiError


def test_only_rehearsal_routes_and_frozen_time(isolated):
    store, clock = isolated
    clock.at += timedelta(days=8)
    store.commit(
        dict(pk="STATS", sk="old", views=42),
        dict(pk="NEWS", sk="old", grant=store.get("SETUP", "READY")["grant"]),
        dict(pk="MONITOR", sk="2026-12-18", state="OK"),
    )
    shared_run.start(*isolated, "owner")
    marker = store.get(*manual.KEY)
    flags = dict(
        manual_day="2026-12-18",
        manual_now="2026-12-18T00:00:00+09:00",
        shared_daily=True,
        private_features=True,
        early=True,
    )
    assert call(isolated, "v1/session") == dict(role="operator", **flags)
    desk = call(isolated, "admin/desk")
    assert flags.items() <= desk.items()
    assert not desk["articles"] and not desk["reviews"] and desk["control"] is None
    assert desk["metrics"]["budget_status"] is None
    assert set(desk["settings_snapshot"]) == {"until", "limit_micro_usd", "enabled", "live"}
    assert desk["settings_snapshot"]["enabled"] is True
    assert desk["settings_snapshot"]["live"] is True
    assert desk["metrics"]["views"] == 0 and desk["metrics"]["last_monitor"] == "本日未確認"
    assert desk["inspection"]["day"] == desk["insights"]["days"][-1]["day"] == flags["manual_day"]
    assert call(isolated, "admin/costs")["day"] == flags["manual_day"]
    assert not call(isolated, "v1/news")["items"]
    with pytest.raises(ApiError):
        call(isolated, "v1/session", user="reader")
    with pytest.raises(ApiError):
        call(isolated, "admin/desk", query="day=2026-12-24")
    for path in (
        "admin/early-report",
        "admin/products/desk",
        "admin/report",
        "admin/pilot/desk",
        "v1/trial",
    ):
        with pytest.raises(ApiError):
            call(isolated, path)
    for path in (
        "admin/setup",
        "admin/control",
        "admin/products/decision",
        "admin/discovery/primary",
        "admin/discovery/rules",
        "admin/resolve",
        "admin/trial",
        "v1/trial/responses",
    ):
        with pytest.raises(ApiError):
            call(isolated, path, {})
    clock.advance(86400)
    assert call(isolated, "v1/session") == dict(role="operator", **flags)
    assert store.get(*manual.KEY) == marker


@pytest.fixture
def draft(isolated, monkeypatch):
    # Reuse a fictional daily draft as input. The identically keyed original stays untouched.
    base, clock = isolated
    clock.at = minute(manual.START - timedelta(days=1), 16)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    (row,) = base.query("NEWS", "")
    original = base.get("NEWS", row["sk"])
    night = base.get("NIGHT", row["due"])
    row.pop("revision")
    night.pop("revision")
    clock.at += timedelta(days=7)
    shared_run.start(*isolated, "owner")
    run = manual.current(*isolated, "owner")
    scoped, _, _ = shared_run.session(run)
    scoped.commit(row, night)
    calls.clear()
    (item,) = call(isolated, "admin/desk")["articles"]
    assert item["freshness_hours"] == 72  # Legacy row under a newer frozen policy.
    yield item
    assert not calls and base.get("NEWS", item["id"]) == original
    assert not list(base.query("DECISION#" + item["id"], ""))
    assert not list(base.query("OP", "")) and not list(base.query("STATS", ""))


def test_costs_read_only_simulated_ledger(isolated):
    base, clock = isolated
    clock.at += timedelta(days=8)
    day = str(manual.START)
    total = dict(pk="PROBE_DAY#" + day, sk="TOTAL", spent_micro_usd=15, reserved_micro_usd=3)
    base.commit(dict(total, spent_micro_usd=900))
    shared_run.start(*isolated, "owner")
    run = manual.current(*isolated, "owner")
    scoped, _, _ = shared_run.session(run)
    scoped.commit(total)
    prefix = "SIM#" + run.marker["run_id"] + "#"

    def check_keys(params, model, **kwargs):
        if model.name == "Query":
            assert params["ExpressionAttributeValues"][":pk"]["S"].startswith(prefix)
            return
        assert model.name == "GetItem"
        pk, sk = (params["Key"][key]["S"] for key in ("pk", "sk"))
        assert pk.startswith(prefix) or (pk, sk) in (
            manual.KEY,
            ("SETUP", "READY"),
            ("CONTROL", "PERMISSION"),
        )

    events = base.client.meta.events
    events.register("before-parameter-build.dynamodb.*", check_keys)
    try:
        costs = call(isolated, "admin/costs")
        assert costs["total"]["today"] == costs["total"]["month"] == 15
        assert costs["total"]["reserved"] == 3
        assert call(isolated, "admin/desk")["metrics"]["spent_micro_usd"] == 15
    finally:
        events.unregister("before-parameter-build.dynamodb.*", check_keys)


def test_shared_discovery_is_read_only(isolated):
    store, clock = isolated
    clock.at += timedelta(days=8)
    binding = store.get("SETUP", "READY")
    discovery.configure(
        binding,
        dict(
            routes=["durability"],
            policy_id="example-v1",
            until=binding["until"],
            min_interval_s=300,
            metadata=True,
            search_bounds_verified=False,
        ),
    )
    store.commit(binding)
    shared_run.start(*isolated, "owner")
    assert call(isolated, "admin/desk")["discovery_enabled"]
    board = call(isolated, "admin/discovery")
    assert board["day"] == "2026-12-18" and board["freshness_hours"] == 168
    assert not board["can_draft"] and not board["can_register"] and not board["next_at"]
    assert "rules_until" not in board and "draft_until" not in board
    with pytest.raises(ApiError):
        call(isolated, "admin/discovery/primary", {})


def test_shared_inspection_stays_with_the_run(isolated, draft):
    run = manual.current(*isolated, "owner")
    store, _, permit = shared_run.session(run)
    store.commit(
        dict(
            pk="REVIEW",
            sk="b" * 64,
            grant=permit.grant,
            state="EXCLUDED",
            reason="NOT_RELEVANT",
            day=str(run.day),
            title="sample",
            version="2612.90002v1",
            selection=dict(strength="該当なし", proximity="低", reason="講義との接点が弱い"),
        )
    )
    view = inspect(isolated)
    assert view["status"] == "pending"
    submit(isolated, view)
    assert inspect(isolated)["status"] == "done"
    assert not list(run.base.query("INSPECTION", ""))


def test_shared_rewrite_stays_in_queue(isolated, draft):
    assert save(isolated, draft, "rewrite", human="error")["ok"]
    (item,) = call(isolated, "admin/desk")["articles"]
    assert item["state"] == "REWRITE" and not item["returnable"]
    assert not call(isolated, "v1/news")["items"]


def test_shared_edit_requests_recheck_without_sending(isolated, draft):
    changes = {key: draft[key] for key in FIELDS}
    changes["title"] += "の検討"
    call(
        isolated,
        "admin/edit",
        dict(
            id=draft["id"],
            version=draft["version"],
            kind="article",
            reason="事実確認",
            changes=changes,
            review={"seconds": 29, "human": "error"},
        ),
    )
    desk = call(isolated, "admin/desk")
    assert desk["articles"][0]["state"] == "RECHECK"
    assert desk["insights"]["quality"]["seconds"] == 29


def test_shared_approval_morning_and_answer_receipts(isolated, draft):
    before = call(isolated, "admin/desk")
    before_day = before["insights"]["days"][-1]
    assert before_day["day"] == "2026-12-18"
    assert before_day["pending"] == 1 and before_day["reviewed"] == 0
    assert before["metrics"]["budget_status"] is None
    assert save(isolated, draft, "approve_both")["ok"]
    approved_day = call(isolated, "admin/desk")["insights"]["days"][-1]
    assert approved_day["day"] == "2026-12-18"
    assert approved_day["pending"] == 0 and approved_day["reviewed"] == 1
    with pytest.raises(Hold):
        save(isolated, draft, "approve_both")
    assert not call(isolated, "v1/news")["items"]
    run = manual.current(*isolated, "owner")
    shared_run.move(run, minute(run.day, 7))
    run = manual.current(*isolated, "owner")
    issue = Desk(*shared_run.session(run)).publish()
    page = call(isolated, "v1/news")
    assert page["issue_day"] == "2026-12-18" and page["today_count"] == 1
    key = draft["id"]
    detail = call(isolated, "v1/news/" + key)
    assert not {"facts", "history", "operator_log"}.intersection(detail)
    operation = detail["operation"]
    assert datetime.fromisoformat(operation["operation_expires_at"]) == run.clock.now() + timedelta(
        minutes=15
    )
    path = "v1/practice/" + detail["question"]["question_id"] + "/answers"
    body = dict(
        entry_id=key,
        entry_version=detail["article"]["entry_version"],
        question_version=detail["question"]["question_version"],
        operation_id=operation["operation_id"],
        choice=0,
        reason=1,
    )
    assert not call(isolated, path, body)["already_counted"]
    assert call(isolated, path, body)["already_counted"]
    desk = call(isolated, "admin/desk")
    metrics = desk["metrics"]
    assert metrics["answers"] == metrics["views"] == metrics["published"] == 1
    day = desk["insights"]["days"][-1]
    assert day["day"] == "2026-12-18"
    assert day["approved_questions"] == 1
    assert day["approved_at_cutoff"] == 1
    assert day["publishable_at_release"] == 1
    assert day["publication_limit"] is None
    assert day["publication_integrity"] == "OK"
    assert day["published"] == 1
    assert desk["manual_now"] == "2026-12-18T07:00:00+09:00"
    assert datetime.fromisoformat(desk["server_now"]) == run.clock.now()
    assert datetime.fromisoformat(desk["server_now"]) != datetime.fromisoformat(desk["manual_now"])
    assert metrics["budget_status"] is None
    assert issue["seals"]
    serialized = json.dumps(desk, ensure_ascii=False)
    assert "publication_snapshot" not in serialized
    assert all(
        seal not in serialized
        for seal in issue["seals"] + issue["publication_snapshot"]["approved"]
    )
    assert not {"seal", "seals", "proof_binding"}.intersection(desk)
    assert not {"seal", "seals", "proof_binding"}.intersection(day)
    assert all(
        not {"seal", "seals", "proof_binding"}.intersection(article) for article in desk["articles"]
    )
    assert call(isolated, "probe/news", user="probe")["items"] == []
    run.clock.advance(900)
    with pytest.raises(ApiError) as expired:
        call(isolated, path, body)
    assert expired.value.code == "OPERATION_EXPIRED"
    assert call(isolated, "v1/session")["manual_now"] == "2026-12-18T07:00:00+09:00"


@pytest.mark.parametrize("action,state", [("approve", "APPROVED"), ("reject", "REJECTED")])
def test_manual_reviewer_reason_is_private_and_bound_to_version(isolated, draft, action, state):
    assert save(isolated, draft, action)["ok"]
    run = manual.current(*isolated, "owner")
    store, _, _ = shared_run.session(run)
    decision = store.get("DECISION#" + draft["id"], "V#" + str(draft["version"]))
    assert decision["action"] == action and decision["reason"] == "内容を確認"
    assert store.get("NEWS", draft["id"])["state"] == state
    assert not call(isolated, "v1/news")["items"]
    with pytest.raises(Hold):
        save(isolated, draft, "reject" if action == "approve" else "approve")


def test_shared_publishes_all_eligible_without_slot_or_reserve_hints(isolated, monkeypatch):
    base, clock = isolated
    clock.at += timedelta(days=8)
    shared_run.start(*isolated, "owner")
    run = manual.current(*isolated, "owner")
    shared_run.move(run, minute(run.day, 16))
    run = manual.current(*isolated, "owner")
    target = run.day + timedelta(days=1)
    store, sim, permit = shared_run.session(run)
    calls = _eight_papers((store, sim), monkeypatch)
    assert shared_run.execute(run)["state"] == "DONE"
    items = call(isolated, "admin/desk")["articles"]
    assert len(items) > 5
    assert all(i["date"] == "2026-12-19" and i["freshness_hours"] == 168 for i in items)
    assert Desk(store, sim, permit).review_limit(target) == 20
    assert save(isolated, items[0], "approve_both")["ok"]
    assert all(
        "reserve_suggestion" not in r and "slots" not in r
        for r in call(isolated, "admin/desk")["articles"]
    )
    for item in items[1:]:
        assert save(isolated, item, "approve")["ok"]
    calls.clear()
    assert manual.advance(*isolated, "owner", target)["state"] == "PUBLISHED"
    assert not calls
    current = manual.current(*isolated, "owner")
    desk = Desk(*shared_run.session(current))
    issue = desk.store.get("ISSUE", str(target))
    assert issue["carry"] == 0
    assert set(issue["ids"]) == {item["id"] for item in items}
    assert desk.publish() == issue
    page = call(isolated, "v1/news")
    assert page["today_count"] == len(page["items"]) == len(items)
    assert not base.get("ISSUE", str(target))


def test_shared_full_review_queue_commits_in_one_issue(isolated, draft):
    run = manual.current(*isolated, "owner")
    store, _, _ = shared_run.session(run)
    template = store.get("NEWS", draft["id"])
    template.pop("revision")
    copies = []
    for n in range(1, 20):
        key = f"{n:064x}"
        row = dict(template, sk=key, item=dict(template["item"], id=key))
        row["proof_binding"] = proof_binding(row)
        copies.append(row)
    store.commit(*copies)
    desk = Desk(*shared_run.session(run))
    for item in desk.admin():
        desk.decide(
            item["id"],
            item["version"],
            "approve",
            "ok",
            confirmed=True,
            confirmed_article_format="legacy",
        )
    shared_run.move(run, minute(run.day, 7))
    desk = Desk(*shared_run.session(manual.current(*isolated, "owner")))
    issue = desk.publish()
    assert len(set(issue["ids"])) == 20
    assert desk.publish() == issue
    assert call(isolated, "v1/news")["today_count"] == 20


@pytest.mark.parametrize(
    "at_iso,limit,expected_limit",
    [
        ("2026-12-25T23:59:59+09:00", 4_000_000, 4_000_000),
        ("2026-12-26T00:00:00+09:00", 4_000_000, 3_500_000),
        ("2026-12-28T12:00:00+09:00", 4_000_000, 3_500_000),
        ("2027-01-14T23:59:59+09:00", 4_000_000, 3_500_000),
        ("2027-01-15T00:00:00+09:00", 4_000_000, 4_000_000),
        ("2026-12-28T12:00:00+09:00", 3_000_000, 3_000_000),
    ],
)
def test_settings_snapshot_limit_boundaries_and_keys(monkeypatch, at_iso, limit, expected_limit):
    monkeypatch.setenv("LIVE_ENABLED", "true")
    until = datetime(2027, 2, 1, 0, 0, 0, 123000, JST)
    binding = dict(until=millis(until), limit=limit, revision=7, source="ignored")
    snap = console.settings_snapshot(binding, datetime.fromisoformat(at_iso))
    assert set(snap) == {"until", "limit_micro_usd", "enabled", "live"}
    assert snap["until"] == until.isoformat()
    assert snap["limit_micro_usd"] == expected_limit
    assert snap["enabled"] is True
    assert snap["live"] is True


@pytest.mark.parametrize(
    "at_iso,extra,expected_enabled",
    [
        ("2026-12-27T06:59:59+09:00", {}, True),
        ("2026-12-27T07:00:00+09:00", {}, False),
        ("2026-12-27T07:00:01+09:00", {}, False),
        ("2026-12-27T06:59:59+09:00", {"paused": True}, False),
        ("2026-12-27T06:59:59+09:00", {"revoked": True}, False),
    ],
)
def test_settings_snapshot_enabled_and_live(monkeypatch, at_iso, extra, expected_enabled):
    until = datetime(2026, 12, 27, 7, 0, 0, tzinfo=JST)
    binding = dict(until=millis(until), limit=4_000_000, **extra)
    for raw_live, expected_live in [("true", True), ("false", False), (None, False)]:
        if raw_live is None:
            monkeypatch.delenv("LIVE_ENABLED", raising=False)
        else:
            monkeypatch.setenv("LIVE_ENABLED", raw_live)
        snap = console.settings_snapshot(binding, datetime.fromisoformat(at_iso))
        assert snap["enabled"] is expected_enabled
        assert snap["live"] is expected_live


def test_settings_snapshot_virtual_vs_real_mismatch_and_isolation(isolated, monkeypatch):
    # Pure function: both directions of virtual/real mismatch around until.
    until = datetime(2026, 12, 20, 12, 0, 0, tzinfo=JST)
    binding = dict(until=millis(until), limit=4_000_000)
    monkeypatch.setenv("LIVE_ENABLED", "true")
    # virtual (12/18) < until (12/20) <= real (12/28) -> False
    assert console.settings_snapshot(binding, datetime(2026, 12, 28, 0, 0, tzinfo=JST)) == dict(
        until=until.isoformat(),
        limit_micro_usd=3_500_000,
        enabled=False,
        live=True,
    )
    # real (12/19) < until (12/20) <= virtual (12/22) -> True
    assert console.settings_snapshot(binding, datetime(2026, 12, 19, 0, 0, tzinfo=JST)) == dict(
        until=until.isoformat(),
        limit_micro_usd=4_000_000,
        enabled=True,
        live=True,
    )

    # Inside isolated() with real clock at 2026-12-26, settings_snapshot must evaluate
    # strictly at the explicit `at` and restore the exact same rehearsal context.
    _, clock = isolated
    clock.at = datetime(2026, 12, 26, 9, 0, tzinfo=JST)
    shared_run.start(*isolated, "owner")
    run = manual.current(*isolated, "owner")
    scoped, virtual, _ = shared_run.session(run)
    assert virtual.now().date().isoformat() == "2026-12-18"
    with shared_io.isolated(scoped, virtual, None):
        before_io = rehearsal.get()
        assert before_io is not None
        snap_before = console.settings_snapshot(
            dict(until=millis(datetime(2026, 12, 28, 0, 0, tzinfo=JST)), limit=4_000_000),
            datetime(2026, 12, 25, 23, 59, 59, tzinfo=JST),
        )
        assert snap_before["limit_micro_usd"] == 4_000_000
        assert snap_before["enabled"] is True
        assert rehearsal.get() is before_io

        snap = console.settings_snapshot(
            dict(until=millis(datetime(2026, 12, 28, 0, 0, tzinfo=JST)), limit=4_000_000),
            datetime(2026, 12, 26, 9, 0, tzinfo=JST),
        )
        assert snap["limit_micro_usd"] == 3_500_000
        assert snap["enabled"] is True
        assert rehearsal.get() is before_io


def test_shared_desk_real_date_limit_and_read_only_keys(isolated):
    base, clock = isolated
    # Normal mode must omit settings_snapshot and keep control.
    normal = call(isolated, "admin/desk")
    assert "settings_snapshot" not in normal and normal["control"] is not None

    clock.at = datetime(2026, 12, 25, 23, 30, tzinfo=JST)
    shared_run.start(*isolated, "owner")
    before = call(isolated, "admin/desk")
    assert before["control"] is None
    assert before["metrics"]["budget_status"] is None
    assert before["manual_day"] == "2026-12-18"
    assert before["settings_snapshot"]["limit_micro_usd"] == 4_000_000
    assert call(isolated, "admin/costs")["total"]["ceiling"] == 4_000_000

    clock.at = datetime(2026, 12, 26, 0, 0, tzinfo=JST)
    run = manual.current(*isolated, "owner")
    prefix = "SIM#" + run.marker["run_id"] + "#"

    seen = []

    def check_ops(params, model, **kwargs):
        assert model.name in ("GetItem", "Query")
        seen.append(model.name)
        if model.name == "Query":
            assert params["ExpressionAttributeValues"][":pk"]["S"].startswith(prefix)
            return
        pk, sk = (params["Key"][key]["S"] for key in ("pk", "sk"))
        assert pk.startswith(prefix) or (pk, sk) in (
            manual.KEY,
            ("SETUP", "READY"),
            ("CONTROL", "PERMISSION"),
        )

    events = base.client.meta.events
    events.register("before-parameter-build.dynamodb.*", check_ops)
    try:
        after = call(isolated, "admin/desk")
    finally:
        events.unregister("before-parameter-build.dynamodb.*", check_ops)
    assert seen and "GetItem" in seen
    assert after["control"] is None
    assert after["metrics"]["budget_status"] is None
    assert set(after["settings_snapshot"]) == {"until", "limit_micro_usd", "enabled", "live"}
    assert after["settings_snapshot"]["limit_micro_usd"] == 3_500_000
    assert after["settings_snapshot"]["enabled"] is True
    costs = call(isolated, "admin/costs")
    assert costs["day"] == "2026-12-18"
    # Inside isolated(), effective_limit() uses review_date() (real clock date 2026-12-26),
    # while costs["day"] remains the virtual day (2026-12-18) for non-Window runs.
    assert costs["total"]["ceiling"] == 3_500_000


def test_shared_desk_single_server_clock_read(isolated, monkeypatch):
    _, clock = isolated
    # Start near the 2026-12-25 -> 2026-12-26 JST boundary and right before binding until.
    clock.at = datetime(2026, 12, 25, 23, 59, 59, tzinfo=JST)
    shared_run.start(*isolated, "owner")
    run = manual.current(*isolated, "owner")
    scoped, virtual, _ = shared_run.session(run)

    class AdvancingClock:
        def __init__(self, first, second):
            self.values = [first, second]
            self.reads = 0

        def now(self):
            idx = min(self.reads, len(self.values) - 1)
            self.reads += 1
            return self.values[idx]

    # Case 1: crosses 2026-12-25 -> 2026-12-26 if read twice.
    boundary_clock = AdvancingClock(
        datetime(2026, 12, 25, 23, 59, 59, tzinfo=JST),
        datetime(2026, 12, 26, 0, 0, 0, tzinfo=JST),
    )
    desk = console.dashboard(
        scoped, virtual, shared_start=manual.START, server_clock=boundary_clock
    )
    assert boundary_clock.reads == 1
    assert desk["server_now"] == "2026-12-25T23:59:59+09:00"
    assert desk["settings_snapshot"]["limit_micro_usd"] == 4_000_000

    # Case 2: crosses until if read twice.
    binding = scoped.get("SETUP", "READY")
    until_dt = datetime.fromtimestamp(binding["until"] / 1000, JST)
    until_clock = AdvancingClock(until_dt - timedelta(seconds=1), until_dt)
    desk2 = console.dashboard(scoped, virtual, shared_start=manual.START, server_clock=until_clock)
    assert until_clock.reads == 1
    assert desk2["server_now"] == (until_dt - timedelta(seconds=1)).isoformat()
    assert desk2["settings_snapshot"]["enabled"] is True


def test_window_desk_settings_snapshot_isolated_from_normal_ledger(isolated, monkeypatch):
    base, clock = isolated
    clock.at = datetime(2026, 12, 27, 10, 0, 0, tzinfo=JST)
    monkeypatch.setenv("OWNER_WINDOW_ID", "b" * 32)
    win = Window(base)
    data = dict(
        base.get("CONTROL", "PERMISSION")["data"],
        policy_id=OWNER_POLICY,
        expires_at=OWNER_STOP.isoformat(),
        limit_micro_usd=3_500_000,
        google_paid=False,
    )
    routes = dict(
        routes=["durability"],
        metadata=True,
        policy_id="test",
        until=millis(OWNER_STOP),
        min_interval_s=3600,
        search_bounds_verified=False,
    )
    prepare(win, clock, "owner", permit_data=data, routes=routes, bulletins=["gcp"])
    clock.at += timedelta(seconds=1)
    shared_run.start(win, clock, "owner")
    run = manual.current(win, clock, "owner")
    prefix = "SIM#" + run.marker["run_id"] + "#"

    seen = []

    def check_no_normal_ledger(params, model, **kwargs):
        assert model.name in ("GetItem", "Query")
        seen.append(model.name)
        if model.name == "GetItem":
            pk = params["Key"]["pk"]["S"]
            assert pk.startswith(prefix)
        elif model.name == "Query":
            assert params["ExpressionAttributeValues"][":pk"]["S"].startswith(prefix)

    events = base.client.meta.events
    events.register("before-parameter-build.dynamodb.*", check_no_normal_ledger)
    try:
        win_desk = call(isolated, "admin/desk")
    finally:
        events.unregister("before-parameter-build.dynamodb.*", check_no_normal_ledger)
    assert seen and "GetItem" in seen

    assert win_desk["session_until"] == OWNER_STOP.isoformat()
    win_snap = win_desk["settings_snapshot"]
    assert win_desk["control"] is None
    assert set(win_snap) == {"until", "limit_micro_usd", "enabled", "live"}
    assert win_snap["until"] == OWNER_STOP.isoformat()
    assert win_snap["limit_micro_usd"] == 3_500_000
    assert win_snap["enabled"] is True
    assert win_snap["live"] is True
    assert call(isolated, "admin/costs")["day"] == "2026-12-27"

    # Non-Window with identical binding and real timestamp matches settings_snapshot.
    non_win_snap = console.settings_snapshot(
        dict(until=millis(OWNER_STOP), limit=3_500_000),
        datetime.fromisoformat(win_desk["server_now"]),
    )
    assert win_snap == non_win_snap


@pytest.mark.parametrize(
    "mutation", ["until", "limit", "paused", "revoked", "delete_base", "delete_scoped"]
)
def test_shared_desk_rejects_changes_between_entry_and_exit_checks(isolated, monkeypatch, mutation):
    base, clock = isolated
    clock.at = datetime(2026, 12, 26, 9, 0, tzinfo=JST)
    shared_run.start(*isolated, "owner")
    run = manual.current(*isolated, "owner")
    scoped, _, _ = shared_run.session(run)
    orig_dashboard = console.dashboard

    if mutation == "delete_scoped":
        # Missing SETUP/READY in Scoped must fail before returning 200.
        base.client.delete_item(
            TableName=base.table,
            Key={"pk": {"S": scoped.partition("SETUP")}, "sk": {"S": "READY"}},
        )
        assert scoped.get("SETUP", "READY") == {}
        with pytest.raises((ApiError, Hold)):
            call(isolated, "admin/desk")
        return

    mutated = False

    def mutate_mid_request(*args, **kwargs):
        nonlocal mutated
        result = orig_dashboard(*args, **kwargs)
        row = base.get("SETUP", "READY")
        if mutation == "delete_base":
            base.client.delete_item(
                TableName=base.table,
                Key={"pk": {"S": "SETUP"}, "sk": {"S": "READY"}},
            )
            mutated = True
            return result
        if mutation == "until":
            row["until"] -= 60_000
        elif mutation == "limit":
            row["limit"] = 3_000_000
        elif mutation == "paused":
            row["paused"] = True
        elif mutation == "revoked":
            row["revoked"] = True
        base.commit(row)
        mutated = True
        return result

    monkeypatch.setattr(console, "dashboard", mutate_mid_request)
    with pytest.raises((ApiError, Hold)):
        call(isolated, "admin/desk")
    assert mutated is True
