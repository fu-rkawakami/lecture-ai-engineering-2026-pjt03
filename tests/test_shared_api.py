"""Shared daily HTTP routes on a frozen date, with a separate real clock and ledger."""

import json
from datetime import date, datetime, timedelta
from unittest.mock import Mock

import pytest
from manual_case import RUN, begin, current, inputs
from test_early_harvest import ir
from test_early_operations import _eight_papers
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, wake
from test_operations import env as env
from test_operations_inspection import inspect, submit
from test_operator_quality import save

from pjt03.common.clock import JST
from pjt03.daily.approval import proof_binding
from pjt03.daily.desk import Desk, minute
from pjt03.daily.revision import FIELDS
from pjt03.editorial.selection import Hold
from pjt03.operations import console, runtime, shared_run
from pjt03.operations.owner_window import CURRENT
from pjt03.reader.contract import ApiError

REAL_CREDENTIAL = runtime.credential

DAY = date(2026, 12, 18)
READY = ("SETUP", "READY")


def test_only_rehearsal_routes_and_frozen_time(isolated, monkeypatch):
    store, clock = isolated
    clock.at += timedelta(days=8)
    store.commit(
        dict(pk="STATS", sk="old", views=42),
        dict(pk="NEWS", sk="old", grant=store.get("SETUP", "READY")["grant"]),
        dict(pk="MONITOR", sk=str(DAY), state="OK"),
    )
    begin(isolated, monkeypatch, day=DAY)
    marker = store.get(*CURRENT)
    flags = dict(
        manual_day="2026-12-18",
        manual_now="2026-12-18T00:00:00+09:00",
        shared_daily=True,
        private_features=True,
        early=True,
    )
    session = dict(role="operator", run_id=RUN, paused=False, **flags)
    assert call(isolated, "v1/session") == session
    desk = call(isolated, "admin/desk")
    assert flags.items() <= desk.items()
    assert not desk["articles"] and not desk["reviews"] and desk["control"] is None
    assert desk["metrics"]["budget_status"] is None
    assert desk["settings_snapshot"] == dict(limit_micro_usd=3_500_000, enabled=True)
    assert desk["metrics"]["views"] == 0 and desk["metrics"]["last_monitor"] == "本日未確認"
    assert desk["inspection"]["day"] == desk["insights"]["days"][-1]["day"] == flags["manual_day"]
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
    assert call(isolated, "v1/session") == session
    assert store.get(*CURRENT) == marker


@pytest.fixture
def draft(isolated, monkeypatch):
    # Reuse a fictional daily draft as input. The identically keyed original stays untouched.
    base, clock = isolated
    clock.at = minute(DAY - timedelta(days=1), 16)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    (row,) = base.query("NEWS", "")
    original = base.get("NEWS", row["sk"])
    night = base.get("NIGHT", row["due"])
    clock.at += timedelta(days=7)
    scoped, _, permit = shared_run.session(begin(isolated, monkeypatch, day=DAY))
    for record in (row, night):
        record.update(grant=permit.grant, revision=0)
    row["proof_binding"] = proof_binding(row)
    scoped.commit(row, night)
    calls.clear()
    (item,) = call(isolated, "admin/desk")["articles"]
    assert item["freshness_hours"] == 72  # Legacy row under a newer frozen policy.
    yield item
    assert not calls and base.get("NEWS", item["id"]) == original
    assert not list(base.query("DECISION#" + item["id"], ""))
    assert not list(base.query("OP", "")) and not list(base.query("STATS", ""))


def test_costs_count_the_real_day_and_read_only_this_run(isolated, monkeypatch):
    base, clock = isolated
    normal = call(isolated, "admin/desk")
    assert "settings_snapshot" not in normal and normal["control"] is not None
    clock.at += timedelta(days=8)
    for day, spent in ((DAY, 900), (clock.now().astimezone(JST).date(), 15)):
        base.commit(
            dict(pk=f"PROBE_DAY#{day}", sk="TOTAL", spent_micro_usd=spent, reserved_micro_usd=3)
        )
    begin(isolated, monkeypatch, day=DAY)
    seen = set()

    def check_keys(params, model, **kwargs):
        seen.add(model.name)
        if model.name == "Query":
            assert params["ExpressionAttributeValues"][":pk"]["S"].startswith(f"SIM#{RUN}#")
            return
        assert model.name == "GetItem"
        pk, sk = (params["Key"][key]["S"] for key in ("pk", "sk"))
        assert pk.startswith((f"SIM#{RUN}#", "PROBE_DAY#")) or (pk, sk) == CURRENT

    events = base.client.meta.events
    events.register("before-parameter-build.dynamodb.*", check_keys)
    try:
        costs = call(isolated, "admin/costs")
        desk = call(isolated, "admin/desk")
    finally:
        events.unregister("before-parameter-build.dynamodb.*", check_keys)
    assert seen == {"GetItem", "Query"}
    assert costs["day"] == str(clock.now().astimezone(JST).date())
    assert costs["total"]["today"] == 15 and costs["total"]["reserved"] == 3
    assert desk["metrics"]["spent_micro_usd"] == 15 and desk["manual_day"] == str(DAY)


def test_shared_discovery_is_read_only(isolated, monkeypatch):
    isolated[1].at += timedelta(days=8)
    begin(isolated, monkeypatch, day=DAY)
    assert call(isolated, "admin/desk")["discovery_enabled"]
    board = call(isolated, "admin/discovery")
    assert board["day"] == "2026-12-18" and board["freshness_hours"] == 168
    assert not board["can_draft"] and not board["can_register"] and not board["next_at"]
    assert "rules_until" not in board and "draft_until" not in board
    with pytest.raises(ApiError):
        call(isolated, "admin/discovery/primary", {})


def test_shared_inspection_stays_with_the_run(isolated, draft):
    run = current(isolated)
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
    assert not list(isolated[0].query("INSPECTION", ""))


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
    run = current(isolated)
    shared_run.move(run, minute(run.day, 7))
    run = current(isolated)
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
    with pytest.raises(ApiError):  # The monitor watches the daily service only.
        call(isolated, "probe/news", user="probe")
    run.clock.advance(900)
    with pytest.raises(ApiError) as expired:
        call(isolated, path, body)
    assert expired.value.code == "OPERATION_EXPIRED"
    assert call(isolated, "v1/session")["manual_now"] == "2026-12-18T07:00:00+09:00"


@pytest.mark.parametrize("action,state", [("approve", "APPROVED"), ("reject", "REJECTED")])
def test_manual_reviewer_reason_is_private_and_bound_to_version(isolated, draft, action, state):
    assert save(isolated, draft, action)["ok"]
    run = current(isolated)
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
    run = begin(isolated, monkeypatch, day=DAY)
    shared_run.move(run, minute(run.day, 16))
    run = current(isolated)
    target = run.day + timedelta(days=1)
    store, sim, permit = shared_run.session(run)
    calls = _eight_papers((store, sim), monkeypatch)
    assert shared_run.execute(run, inputs=inputs(run))["state"] == "WAITING"
    shared_run.move(run, minute(run.day, 18, 3))
    run = current(isolated)
    store, sim, permit = shared_run.session(run)
    assert shared_run.execute(run, inputs=inputs(run))["state"] == "PARTIAL"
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
    assert shared_run.advance(current(isolated), target)["state"] == "PUBLISHED"
    assert not calls
    desk = Desk(*shared_run.session(current(isolated)))
    issue = desk.store.get("ISSUE", str(target))
    assert issue["carry"] == 0
    assert set(issue["ids"]) == {item["id"] for item in items}
    assert desk.publish() == issue
    page = call(isolated, "v1/news")
    assert page["today_count"] == len(page["items"]) == len(items)
    assert not base.get("ISSUE", str(target))


def test_shared_full_review_queue_commits_in_one_issue(isolated, draft):
    run = current(isolated)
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
    desk = Desk(*shared_run.session(current(isolated)))
    issue = desk.publish()
    assert len(set(issue["ids"])) == 20
    assert desk.publish() == issue
    assert call(isolated, "v1/news")["today_count"] == 20


@pytest.mark.parametrize(
    "at,limit,expected",
    [
        ("2026-12-25T23:59:59+09:00", 4_000_000, 4_000_000),
        ("2026-12-26T00:00:00+09:00", 4_000_000, 3_500_000),
        ("2027-01-14T23:59:59+09:00", 4_000_000, 3_500_000),
        ("2027-01-15T00:00:00+09:00", 4_000_000, 4_000_000),
        ("2026-12-28T12:00:00+09:00", 3_000_000, 3_000_000),
    ],
)
def test_settings_snapshot_follows_the_real_day(at, limit, expected):
    binding = dict(limit=limit, revision=7, source="ignored")
    at = datetime.fromisoformat(at)
    assert console.settings_snapshot(binding, at) == dict(limit_micro_usd=expected, enabled=True)
    for stop in ("paused", "revoked"):
        assert not console.settings_snapshot(dict(binding, **{stop: True}), at)["enabled"]


def test_shared_desk_single_server_clock_read(isolated, monkeypatch):
    _, clock = isolated
    clock.at = datetime(2026, 12, 25, 23, 59, 59, tzinfo=JST)
    scoped, virtual, _ = shared_run.session(begin(isolated, monkeypatch, day=DAY))
    binding = dict(scoped.get("SETUP", "READY"), limit=4_000_000)
    monkeypatch.setattr(
        scoped, "get", lambda *key, get=scoped.get: binding if key == READY else get(*key)
    )
    # The limit would change at midnight if the clock were read twice.
    server = Mock()
    server.now.side_effect = [clock.at, clock.at + timedelta(seconds=1)]
    desk = console.dashboard(scoped, virtual, shared_start=DAY, server_clock=server)
    assert server.now.call_count == 1
    assert desk["server_now"] == "2026-12-25T23:59:59+09:00"
    assert desk["settings_snapshot"]["limit_micro_usd"] == 4_000_000


@pytest.mark.parametrize("change", ["limit", "paused", "revoked", "deleted", "deleted_before"])
def test_shared_desk_rejects_changes_between_entry_and_exit_checks(isolated, monkeypatch, change):
    isolated[1].at += timedelta(days=8)
    run = begin(isolated, monkeypatch, day=DAY)
    dashboard, calls = console.dashboard, []

    def edit():
        calls.append(change)
        if change.startswith("deleted"):
            run.base.client.delete_item(
                TableName=run.base.table,
                Key={"pk": {"S": run.base.partition("SETUP")}, "sk": {"S": "READY"}},
            )
        else:
            value = 3_000_000 if change == "limit" else True
            run.base.commit(dict(run.base.get(*READY), **{change: value}))

    def during(*args, **kwargs):
        result = dashboard(*args, **kwargs)
        edit()
        return result

    if change == "deleted_before":
        edit()
    else:
        monkeypatch.setattr(console, "dashboard", during)
    with pytest.raises((ApiError, Hold)):
        call(isolated, "admin/desk")
    assert calls == [change]


def test_recheck_waits_during_retry_blocked_with_real_credential(isolated, draft, monkeypatch):
    from pjt03.common.clock import millis
    from pjt03.operations import runtime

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
    run = current(isolated)
    shared_run.move(run, minute(run.day, 0, 3))
    run = current(isolated)
    store, sim, _ = shared_run.session(run)
    retry_at = millis(isolated[1].now()) + 3_600_000
    store.commit(dict(pk="PROBE_STOP", sk="dev_openai", stopped=False, retry_at=retry_at))
    # Keep runtime.credential as the real implementation; forbid any secret/network access.
    monkeypatch.setattr(runtime, "credential", REAL_CREDENTIAL)
    monkeypatch.setattr(runtime, "client", lambda *a, **k: pytest.fail("unexpected AWS call"))
    sent = []

    def fake_send(route, body):
        sent.append(route)
        from pjt03.adapters.models import WireReply

        return WireReply(200, {})

    shared_run.execute(run, inputs=inputs(run, send=fake_send))
    row = store.get("NEWS", draft["id"])
    assert row["state"] == "RECHECK"
    assert row["issue"] == "RETRY_BLOCKED"
    assert row["retry_at"] >= retry_at
    assert not sent
    assert not list(store.query("PROBE#" + row["due"], "TRY#"))
    # Move past cooldown (without setting stopped=True) and confirm recheck succeeds.
    from pjt03.adapters import models
    from pjt03.editorial.selection import ROOT

    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    checked = []

    def fake_check(route, instruction, data, max_outputs, *, api_key, stage=None, **kw):
        assert api_key == "isolated-transport"
        checked.append(stage)
        payload = json.loads(data)
        reply = dict(sample["responses"]["check"], reference=payload["reference"])
        return models.WireReply(200, dict(text=json.dumps(reply, ensure_ascii=False)))

    monkeypatch.setattr(models, "send_once", fake_check)
    isolated[1].advance(3601)
    shared_run.move(run, minute(run.day, 1, 18))
    run = current(isolated)
    store, sim, _ = shared_run.session(run)
    shared_run.execute(run, inputs=inputs(run))
    assert store.get("NEWS", draft["id"])["state"] == "READY"
    assert checked == ["check"]
    # A real stop (stopped=True) must still hold immediately rather than wait.
    desk_item = call(isolated, "admin/desk")["articles"][0]
    changes2 = {key: desk_item[key] for key in FIELDS}
    changes2["title"] += "の再確認"
    call(
        isolated,
        "admin/edit",
        dict(
            id=desk_item["id"],
            version=desk_item["version"],
            kind="article",
            reason="再確認",
            changes=changes2,
            review={"seconds": 15, "human": "error"},
        ),
    )
    checked.clear()
    stop_row = store.get("PROBE_STOP", "dev_openai")
    store.commit(dict(stop_row, stopped=True, retry_at=0))
    shared_run.move(run, minute(run.day, 1, 33))
    run = current(isolated)
    shared_run.execute(run, inputs=inputs(run, send=fake_send))
    held = store.get("NEWS", draft["id"])
    assert held["state"] == "HELD"
    assert held["issue"] == "ROUTE_BLOCKED"
    assert not sent and not checked


def test_recheck_retries_after_cooldown_and_night_draft_waits(isolated, monkeypatch):
    from pjt03.common.clock import millis
    from pjt03.operations import runtime

    base, clock = isolated
    clock.at = datetime(2027, 1, 20, 12, tzinfo=JST)
    run = begin(isolated, monkeypatch, day=date(2027, 1, 20))
    shared_run.move(run, minute(run.day, 18, 3))
    run = current(isolated)
    store, sim, _ = shared_run.session(run)
    retry_at = millis(clock.now()) + 3_600_000
    store.commit(dict(pk="PROBE_STOP", sk="dev_openai", stopped=False, retry_at=retry_at))
    real_credential = runtime.credential
    calls = mock_services((store, sim), monkeypatch, lambda at, **kw: ir(at=at, **kw))
    monkeypatch.setattr(runtime, "credential", real_credential)
    res = shared_run.execute(run, inputs=inputs(run))
    assert res["state"] == "WAITING"
    night = store.get("NIGHT", str(run.day + timedelta(days=1)))
    assert night["state"] == "WAITING" and night["reason"] == "RETRY_BLOCKED"
    assert not [c for c in calls if c != "rss"]
    assert not list(store.query("REVIEW", ""))
    # Move real time past cooldown and verify night run completes.
    from pjt03.adapters import models
    from pjt03.editorial.selection import ROOT
    from pjt03.run_control.costs import ROUTES

    sample = json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_text())[0]
    sent_stages = []

    def fake_send(route, instruction, data, max_outputs, *, api_key, stage=None, **kw):
        assert api_key == "isolated-transport"
        payload = json.loads(data)
        stage = stage or (
            next(k for k in ("select", "check") if ROUTES[k] == route)
            if route in (ROUTES["select"], ROUTES["check"])
            else ("article" if "selection" in payload else "question")
        )
        sent_stages.append(stage)
        result = sample["responses"][stage]
        if stage == "select" and "topics" not in payload:
            result = {
                k: v for k, v in result.items() if k not in ("related", "topic", "nearest_topic")
            }
        if stage == "check":
            result = dict(result, reference=payload["reference"])
        return models.WireReply(200, dict(text=json.dumps(result, ensure_ascii=False)))

    monkeypatch.setattr(models, "send_once", fake_send)
    clock.advance(3601)
    shared_run.move(run, minute(run.day, 19, 18))
    run = current(isolated)
    store, sim, _ = shared_run.session(run)
    res2 = shared_run.execute(run, inputs=inputs(run))
    assert res2["state"] in ("DONE", "PARTIAL")
    assert "select" in sent_stages and "article" in sent_stages and "check" in sent_stages


@pytest.mark.parametrize("stage", ["post_reserve_guard", "before_send"])
def test_post_reserve_retry_blocked_cancel_holds_immediately(isolated, draft, monkeypatch, stage):
    from pjt03.adapters import models
    from pjt03.common.clock import millis
    from pjt03.operations import shared_io
    from pjt03.run_control.costs import Budget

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
    run = current(isolated)
    shared_run.move(run, minute(run.day, 0, 3))
    run = current(isolated)
    store, sim, _ = shared_run.session(run)
    retry_at = millis(isolated[1].now()) + 3_600_000
    store.commit(dict(pk="PROBE_STOP", sk="dev_openai", stopped=False, retry_at=0))
    monkeypatch.setattr(runtime, "credential", REAL_CREDENTIAL)
    monkeypatch.setattr(runtime, "client", lambda *a, **k: pytest.fail("unexpected AWS call"))
    real_send_once = models.send_once
    orig_reserve = Budget.reserve
    sent = []

    def set_cooldown():
        stop = store.get("PROBE_STOP", "dev_openai")
        store.commit(dict(stop, retry_at=retry_at))

    if stage == "post_reserve_guard":

        def reserve_then_cooldown(self, *args, **kwargs):
            ticket = orig_reserve(self, *args, **kwargs)
            set_cooldown()
            return ticket

        monkeypatch.setattr(Budget, "reserve", reserve_then_cooldown)
        monkeypatch.setattr(models, "send_once", real_send_once)
    else:

        def cooldown_before_send(route, *args, **kwargs):
            set_cooldown()
            return shared_io.rehearsal.get().send(route, {})

        monkeypatch.setattr(models, "send_once", cooldown_before_send)

    shared_run.execute(run, inputs=inputs(run, send=lambda r, p: sent.append(r)))
    row = store.get("NEWS", draft["id"])
    assert not sent
    assert row["state"] == "HELD"
    assert row["issue"] == "RETRY_BLOCKED"
    total = store.get("PROBE_DAY#" + str(run.clock.now().astimezone(JST).date()), "TOTAL")
    assert total["spent_micro_usd"] == 0 and total["reserved_micro_usd"] == 0
    (attempt_row,) = list(store.query("PROBE#" + row["due"], "TRY#"))
    assert attempt_row["status"] == "SETTLED" and attempt_row["outcome"] == "CANCELLED"
    (run_row,) = list(store.query("PROBE#" + row["due"], "RUN#"))
    assert run_row["status"] == "STOPPED"
