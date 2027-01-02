"""The permanent manual run: permission, one fixed row, stop, resume and starting over."""

from datetime import UTC, date, datetime, timedelta

import pytest
from manual_case import ROUTES, RUN, begin, current, inputs, permission
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import call, dispatch, mock_services
from test_operations import env as env
from test_operator_quality import save
from test_six_articles import approval, script

from pjt03.adapters.dynamo import Conflict, pack
from pjt03.common.clock import JST
from pjt03.common.config import Hold
from pjt03.daily.desk import minute
from pjt03.operations import console, manual, runtime, shared_io, shared_run
from pjt03.operations.owner_window import CURRENT, Window, prepare
from pjt03.reader.contract import ApiError
from pjt03.run_control.allocations import breakdown
from pjt03.run_control.costs import SOL, Budget, Usage

NEXT = "c" * 32
PATHS = ("admin/desk", "admin/costs", "admin/discovery", "v1/news", "v1/news/" + "a" * 64)
AMOUNT = SOL.micros(8192, 16384)


@pytest.fixture
def started(isolated, monkeypatch):
    isolated[1].at = datetime(2027, 1, 12, 10, tzinfo=JST)
    return begin(isolated, monkeypatch)


def refused(env, path, code, **kwargs):
    with pytest.raises(ApiError) as exc:
        call(env, path, **kwargs)
    assert (exc.value.status, exc.value.code) == (409, code)


def watch(client, seen):
    def record(params, model, **kwargs):
        key = params.get("Key") or {}
        seen.append((model.name, *(key[k]["S"] for k in ("pk", "sk") if k in key)))

    client.meta.events.register("before-parameter-build.dynamodb.*", record)


def stop(run):
    return manual.switch(run.base, run.clock, "owner", run.marker["run_id"], enabled=False)


def reserve(budget, run, event, *, day=date(2027, 1, 13)):
    return budget.reserve(
        day,
        shared_run.session(run)[1].now(),
        event,
        "article",
        event,
        route=SOL,
        simulated=False,
        budget_purpose="manual",
        repair_phase="initial",
    )


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("month, day", [(1, 5), (2, 10), (3, 18)])
def test_collect_approve_publish_and_answer_on_any_date(isolated, monkeypatch, month, day, legacy):
    base, clock = isolated
    clock.at = datetime(2027, month, day, 15, tzinfo=JST)
    run = begin(isolated, monkeypatch)
    today = run.day
    assert today == date(2027, month, day)
    shared_run.move(run, minute(today, 18, 3))
    run = current(isolated)
    store, sim, _ = shared_run.session(run)
    calls = mock_services(
        (store, sim), monkeypatch, lambda at, **kw: ir(at=at, **kw), legacy=legacy
    )
    if not legacy:
        script(monkeypatch, calls)
    assert shared_run.execute(run, inputs=inputs(run))["state"] in ("DONE", "PARTIAL")
    assert [c for c in calls if c != "rss"] == ["select", "article", "check"] + legacy * [
        "question"
    ]
    (draft,) = call(isolated, "admin/desk")["articles"]
    assert draft["state"] == "READY" and draft.get("article_format") == (None if legacy else "six")
    assert not call(isolated, "v1/news")["items"]
    if legacy:
        assert save(isolated, draft, "approve_both")["ok"]
    else:
        assert call(isolated, "admin/decision", approval(draft))["ok"]
    target = today + timedelta(days=1)
    assert shared_run.advance(run, target)["state"] == "PUBLISHED"
    assert [i["entry_id"] for i in call(isolated, "v1/news")["items"]] == [draft["id"]]
    detail = call(isolated, "v1/news/" + draft["id"])
    if legacy:
        answer = dict(
            entry_id=draft["id"],
            entry_version=detail["article"]["entry_version"],
            question_version=detail["question"]["question_version"],
            operation_id=detail["operation"]["operation_id"],
            choice=0,
            reason=1,
        )
        path = "v1/practice/" + detail["question"]["question_id"] + "/answers"
        assert not call(isolated, path, answer)["already_counted"]
    else:  # The current format is only read. It has no quiz to answer.
        assert detail["body"] == dict(detail=draft["detail"])
        assert not {"question", "operation"}.intersection(detail)
    total = base.get("PROBE_DAY#" + str(today), "TOTAL")
    assert total["spent_micro_usd"] > 0 == total["reserved_micro_usd"]
    assert not list(base.query("NEWS", ""))


def test_stop_resume_stop_and_start_over(isolated, started, monkeypatch):
    base, clock = isolated
    run = started
    flags = dict(
        manual_day="2027-01-12",
        manual_now="2027-01-12T00:00:00+09:00",
        shared_daily=True,
        early=True,
        private_features=True,
    )
    assert call(isolated, "v1/session") == dict(role="operator", run_id=RUN, paused=False, **flags)
    assert call(isolated, "admin/desk")["articles"] == []
    for _ in range(2):
        assert "paused" in stop(run)
        assert "paused" in stop(run)  # Repeating it changes nothing.
        seen = []
        watch(base.client, seen)
        assert call(isolated, "v1/session", run="") == dict(
            role="operator", run_id=RUN, paused=True, **flags
        )
        prefix = "SIM#" + RUN + "#OWNER_"
        assert set(seen) == {
            ("GetItem", *CURRENT),
            ("GetItem", prefix + "SETUP", "READY"),
            ("GetItem", prefix + "CONTROL", "PERMISSION"),
        }
        for path in PATHS:
            with pytest.raises(Hold, match="PERMISSION_CHANGED"):
                call(isolated, path)
            refused(isolated, path, "RUN_CHANGED", run="0" * 32)
        for act in (
            lambda: shared_run.execute(run, inputs=inputs(run)),
            lambda: shared_run.move(run, minute(run.day, 16)),
            lambda: shared_run.advance(run, run.day + timedelta(days=1)),
        ):
            with pytest.raises(Hold, match="PERMISSION_CHANGED"):
                act()
        manual.switch(run.base, clock, "owner", RUN, enabled=True)
        assert call(isolated, "v1/session")["paused"] is False
        assert call(isolated, "admin/desk")["articles"] == []
    shared_run.session(run)[0].commit(dict(pk="NEWS", sk="old", grant=run.permit.grant))

    marker = base.get(*CURRENT)
    for other, revision in zip("def", (None, 0, marker["revision"]), strict=True):
        with pytest.raises(ApiError):  # Wrong revision, or not stopped yet.
            begin(isolated, monkeypatch, run_id=other * 32, replace=revision)
        assert base.get(*CURRENT) == marker
    stop(run)
    new = begin(isolated, monkeypatch, run_id=NEXT, replace=marker["revision"])
    assert new.marker["run_id"] == NEXT and new.marker["revision"] == marker["revision"] + 1
    assert not list(shared_run.session(new)[0].query("NEWS", ""))
    refused(isolated, "admin/desk", "RUN_CHANGED", run=RUN)
    assert call(isolated, "v1/session", run=RUN)["run_id"] == NEXT
    assert call(isolated, "admin/desk")["articles"] == []
    with pytest.raises(ApiError, match="RUN_CHANGED"):
        manual.switch(new.base, clock, "owner", RUN, enabled=True)
    with pytest.raises(ApiError, match="RUN_CHANGED"):
        run.check()
    with pytest.raises(Hold, match="INVALID_PERMISSION"):  # A run is never prepared twice.
        begin(isolated, monkeypatch, run_id=RUN, replace=new.marker["revision"])


def test_old_run_resumed_during_start_over_wins(isolated, started, monkeypatch):
    base, clock = isolated
    stop(started)
    win = Window(base, NEXT)
    prepare(win, clock, "owner", permit_data=permission(base), routes=ROUTES, bulletins=[])
    original = win.commit

    def resume_first(*rows, **conditions):
        manual.switch(started.base, clock, "owner", RUN, enabled=True)
        original(*rows, **conditions)

    monkeypatch.setattr(win, "commit", resume_first)
    with pytest.raises(Conflict):
        shared_run.start(win, clock, "owner", replace=started.marker["revision"])
    assert current(isolated).marker["run_id"] == RUN


def test_requests_name_the_current_run(isolated, started, monkeypatch):
    for path in PATHS:
        refused(isolated, path, "RUN_CHANGED", run=NEXT)
    for path in ("admin/decision", "admin/edit", "admin/inspection", "v1/practice/x/answers"):
        refused(isolated, path, "RUN_CHANGED", body={}, run=NEXT)
    from pjt03.operations import shared_api

    with pytest.raises(ApiError, match="RUN_CHANGED"):
        shared_api.route(*isolated, "owner", True, "GET", "/api/admin/desk", {}, {})
    with pytest.raises(ApiError) as other:
        call(isolated, "v1/session", user="other")
    assert other.value.status == 403

    # The run is replaced while the desk is being put together.
    original = console.dashboard

    def replace_run(*args, **kwargs):
        result = original(*args, **kwargs)
        stop(started)
        begin(isolated, monkeypatch, run_id=NEXT, replace=started.marker["revision"])
        return result

    monkeypatch.setattr(console, "dashboard", replace_run)
    refused(isolated, "admin/desk", "RUN_CHANGED")


def test_without_a_run_only_the_session_answers(isolated, monkeypatch):
    monkeypatch.setenv("MANUAL_ENABLED", "true")
    assert call(isolated, "v1/session") == dict(role="operator", run_id=None)
    for path in PATHS:
        refused(isolated, path, "RUN_CHANGED")
        refused(isolated, path, "RUN_CHANGED", run=RUN)
    with pytest.raises(ApiError) as other:
        call(isolated, "v1/session", user="reader")
    assert other.value.status == 403


def test_earlier_runs_are_never_read(isolated, monkeypatch):
    """December's markers stay in the table. Nothing looks at them again."""
    base, clock = isolated
    monkeypatch.setenv("MANUAL_ENABLED", "true")
    old = "d" * 32
    for pk, sk in (
        ("SETUP", "OWNER_RUN"),
        ("SIM#" + old + "#OWNER_SETUP", "OWNER_RUN"),
        ("SIM#" + old + "#OWNER_SETUP", "READY"),
        ("SIM#" + old + "#OWNER_CONTROL", "PERMISSION"),
    ):
        row = dict(pk=pk, sk=sk, run_id=old, grant="g", shared_daily=True, revision=1)
        base.client.put_item(TableName=base.table, Item=pack(row))
    seen = []
    watch(base.client, seen)
    assert call(isolated, "v1/session")["run_id"] is None
    refused(isolated, "admin/desk", "RUN_CHANGED", run=old)
    assert manual.current(*isolated, "owner") is None
    run = begin(isolated, monkeypatch)
    assert run.marker["revision"] == 1
    assert not any(old in str(key) or key[1:] == ("SETUP", "OWNER_RUN") for key in seen)


@pytest.mark.parametrize("value", [None, "", "1", "True", "TRUE", "yes", "false", "true "])
def test_switched_off_reads_writes_and_sends_nothing(isolated, started, monkeypatch, value):
    base, clock = isolated
    if value is None:
        monkeypatch.delenv("MANUAL_ENABLED")
    else:
        monkeypatch.setenv("MANUAL_ENABLED", value)
    seen = []
    watch(base.client, seen)
    for path, user in [(p, "owner") for p in ("v1/session", *PATHS)] + [("probe/news", "probe")]:
        with pytest.raises(ApiError) as exc:
            dispatch(isolated, path, user=user)
        assert exc.value.status == 403
    with pytest.raises(ApiError):
        dispatch(isolated, "admin/decision", {})
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        Window(base, RUN)
    assert not seen
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        current(isolated)


def test_permission_has_no_end_and_a_fixed_ceiling(isolated, started, monkeypatch):
    base, clock = isolated
    win = started.base
    assert started.permit.until is None and "expires_at" not in win.get("CONTROL", "PERMISSION")
    for changes in (
        dict(limit_micro_usd=3_500_001),
        dict(google_paid=True),
        dict(policy_id="owner-manual-2026-v1"),
        dict(expires_at="2027-01-11T00:00:00+09:00"),
    ):
        with pytest.raises(Hold, match="PERMISSION"):
            runtime.permit_for(win, permission(base, **changes))
    with pytest.raises(Hold):
        runtime.permit_for(base, win.get("CONTROL", "PERMISSION")["data"])
    for run_id in (None, "*", "B" * 32, "b" * 31):
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            Window(base, run_id)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        win.get("NEWS", "x")
    web = dict(ROUTES, routes=["web_search"], search_bounds_verified=True)
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        prepare(
            Window(base, NEXT),
            clock,
            "owner",
            permit_data=permission(base),
            routes=web,
            bulletins=[],
        )
    assert not Window(base, NEXT).get("SETUP", "READY")


def spend(base, day, spent):
    """A prior total of the real day, from this run or any other development work."""
    row = base.get("PROBE_DAY#" + day, "TOTAL") or dict(pk="PROBE_DAY#" + day, sk="TOTAL")
    line = {"openai": dict(spent=spent, reserved=0)}
    base.commit(
        dict(
            row,
            limit_micro_usd=3_500_000,
            spent_micro_usd=spent,
            reserved_micro_usd=0,
            providers=line,
            allocation={"development": line},
        )
    )


@pytest.mark.parametrize(
    "at, cap",
    [
        (datetime(2027, 1, 14, 0, tzinfo=JST), 3_500_000),
        (datetime(2027, 1, 14, 23, 59, 59, tzinfo=JST), 3_500_000),
        (datetime(2027, 1, 14, 15, tzinfo=UTC), 3_000_000),
        (datetime(2027, 1, 15, 12, tzinfo=JST), 3_000_000),
    ],
)
def test_the_whole_day_is_available_to_the_micro_dollar(isolated, started, at, cap):
    base, clock = isolated
    clock.at = at
    day = at.astimezone(JST).date().isoformat()
    store, sim, permit = shared_run.session(started)
    budget = Budget(store, permit.limit, 8192, 16384)
    costs = call(isolated, "admin/costs")
    assert costs["day"] == day
    assert costs["allocation"]["openai"]["manual_available"] == cap
    assert costs["allocation"]["openai"]["development_limit"] == cap * 20 // 100
    with shared_io.isolated(store, sim, inputs(started)):
        spend(base, day, cap - AMOUNT + 1)
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            reserve(budget, started, "1" * 64)
        spend(base, day, cap - AMOUNT)
        ticket = reserve(budget, started, "1" * 64)
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            reserve(budget, started, "2" * 64)
    total = base.get("PROBE_DAY#" + day, "TOTAL")
    assert total["reserved_micro_usd"] + total["spent_micro_usd"] == cap
    clock.at = at + timedelta(days=1)  # An answer after midnight belongs to the day it was sent.
    with shared_io.isolated(store, sim, inputs(started)):
        budget.settle(ticket, sim.now(), "DONE", usage=Usage(300, 150, 5, 0, 0))
    total = base.get("PROBE_DAY#" + day, "TOTAL")
    assert total["spent_micro_usd"] == cap - AMOUNT + SOL.micros(300, 155)
    assert not base.get("PROBE_DAY#" + clock.at.astimezone(JST).date().isoformat(), "TOTAL")


def test_midnight_during_a_reservation_saves_nothing(isolated, started, monkeypatch):
    base, clock = isolated
    clock.at = datetime(2027, 1, 14, 23, 59, 59, tzinfo=JST)
    store, sim, permit = shared_run.session(started)
    original = store.check_openai_stops

    def midnight(at):
        clock.at = datetime(2027, 1, 15, tzinfo=JST)
        original(at)

    with shared_io.isolated(store, sim, inputs(started)):
        store.get("PROBE_STOP", "openai")
        read = store.get

        def late(pk, sk):
            if sk == "TOTAL":
                clock.at = datetime(2027, 1, 15, tzinfo=JST)
            return read(pk, sk)

        monkeypatch.setattr(store, "get", late)
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            reserve(Budget(store, permit.limit, 8192, 16384), started, "3" * 64)
    for day in ("2027-01-14", "2027-01-15"):
        assert not base.get("PROBE_DAY#" + day, "TOTAL")


def test_starting_over_keeps_the_day_total(isolated, started, monkeypatch):
    from pjt03.daily.recovery import resolve
    from pjt03.operations import manual
    from pjt03.run_control.policy import LEASE_MS

    base, clock = isolated
    store, sim, permit = shared_run.session(started)
    with shared_io.isolated(store, sim, inputs(started)):
        ticket = reserve(Budget(store, permit.limit, 8192, 16384), started, "4" * 64)
        Budget(store, permit.limit, 8192, 16384).settle(
            ticket, sim.now(), "UNKNOWN", reason="TIMEOUT"
        )
    used = base.get("PROBE_DAY#2027-01-12", "TOTAL")
    assert used["reserved_micro_usd"] == AMOUNT and "expires_at" not in used
    stop(started)
    # 1. While UNKNOWN (active PROBE_PENDING) remains, restart is refused and reservation stays.
    with pytest.raises(ApiError) as exc:
        begin(isolated, monkeypatch, run_id=NEXT, replace=started.marker["revision"])
    assert exc.value.status == 409
    assert base.get("PROBE_DAY#2027-01-12", "TOTAL")["reserved_micro_usd"] == AMOUNT
    # 2. Settle as charged with explicit evidence, then restart and verify totals carry over.
    manual.switch(started.base, started.clock, "owner", started.marker["run_id"], enabled=True)
    active = current(isolated)
    store, sim, _ = shared_run.session(active)
    clock.advance(LEASE_MS / 1000)
    shared_run.move(active, sim.now() + timedelta(milliseconds=LEASE_MS))
    active = current(isolated)
    store, sim, _ = shared_run.session(active)
    attempt = store.get(ticket.pk, ticket.sk)
    actual = SOL.micros(300, 100)
    with shared_io.isolated(store, sim, None):
        resolve(
            store,
            sim.now(),
            dict(
                action="charged",
                day="2027-01-13",
                attempt=ticket.sk,
                revision=attempt["revision"],
                evidence="e" * 64,
                usage=dict(inputs=300, visible=100, thinking=0, cache_read=0, cache_write=0),
            ),
        )
    settled = base.get("PROBE_DAY#2027-01-12", "TOTAL")
    assert settled["spent_micro_usd"] == actual and settled["reserved_micro_usd"] == 0
    stop(active)
    run = begin(isolated, monkeypatch, run_id="e" * 32, replace=active.marker["revision"])
    costs = call(isolated, "admin/costs")
    assert costs["total"]["today"] == actual and costs["total"]["reserved"] == 0
    assert costs["allocation"]["openai"]["manual"] == dict(spent=actual, reserved=0)
    assert costs["allocation"]["openai"]["development"] == dict(spent=0, reserved=0)
    assert costs["allocation"]["openai"]["manual_available"] == 3_500_000 - actual
    assert costs["allocation"]["openai"]["development_available"] == 700_000
    store, sim, permit = shared_run.session(run)
    with shared_io.isolated(store, sim, inputs(run)):
        reserve(Budget(store, permit.limit, 8192, 16384), run, "5" * 64)
    combined = base.get("PROBE_DAY#2027-01-12", "TOTAL")
    assert combined["spent_micro_usd"] == actual and combined["reserved_micro_usd"] == AMOUNT


def test_other_development_work_keeps_its_small_share():
    for day, limit in (("2026-12-27", 700_000), ("2027-01-12", 700_000), ("2027-01-15", 600_000)):
        shares = breakdown({}, 3_500_000, day=day)["openai"]
        assert shares["development_limit"] == limit
        assert shares["development_available"] == limit
