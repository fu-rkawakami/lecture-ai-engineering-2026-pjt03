"""Fees are simulated. The ledger is exercised through real conditional DynamoDB writes."""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import JST, millis
from pjt03.common.config import ConfigError
from pjt03.editorial.selection import Hold
from pjt03.run_control.costs import EXAMPLE_TOKENS, HYDROGEN, ROUTES, Budget, Usage

NOW = datetime(2026, 12, 1, 23, 59, tzinfo=JST)
DAY = NOW.date() + timedelta(days=1)
USAGE = Usage(20, 10, 10, 0, 0)


@pytest.fixture
def budget(make_run):
    return Budget(make_run(purpose="dev").store, 2000, 1000, 200)


def test_daily_estimates_and_reasoning():
    fees = {stage: route.micros(*EXAMPLE_TOKENS[stage]) for stage, route in ROUTES.items()}
    assert fees == dict(select=440, article=9750, check=11200, question=12750)
    base = 12 * fees["select"] + 2 * (fees["article"] + fees["check"])
    assert base + 2 * fees["question"] == 72680
    assert base + 2 * HYDROGEN.micros(*EXAMPLE_TOKENS["question"]) == 72680
    for stage in ROUTES:
        route = ROUTES[stage]
        usage = route.usage(
            inputs=20,
            outputs=20 if route.provider == "openai" else 10,
            thinking=10,
            cache_read=0,
            cache_write=0,
        )
        assert usage == USAGE
    assert ROUTES["select"].micros(1, 1) == 1


@pytest.mark.parametrize(
    "bad",
    [
        dict(thinking=11),
        dict(outputs=True),
        dict(inputs=-1),
        dict(cache_read=1),
        dict(cache_write=None),
    ],
)
def test_do_not_treat_missing_or_unpriced_tokens_as_zero(bad):
    with pytest.raises(Hold, match="USAGE_UNKNOWN"):
        ROUTES["select"].usage(
            **(dict(inputs=1, outputs=10, thinking=2, cache_read=0, cache_write=0) | bad)
        )


def test_scope_and_limits(budget, make_run):
    with pytest.raises(ConfigError):
        Budget(make_run().store, 1, 1, 1)
    for kwargs in [
        dict(limit_micro_usd=None),
        dict(max_outputs=False),
        dict(max_inputs=0),
        dict(limit_micro_usd=199),
    ]:
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            replace(budget, **kwargs).reserve(DAY, NOW, "one", "select", "input")
    assert budget.totals(DAY) == (0, 0)


def test_limit_at_equality_pending_unknown_and_midnight(budget):
    b = replace(budget, limit_micro_usd=200)
    ticket = b.reserve(DAY, NOW, "one", "select", "input")
    assert b.totals(DAY) == (0, 200)
    b.settle(ticket, NOW, "UNKNOWN")
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        b.reserve(DAY, NOW, "one", "select", "input")
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        b.reserve(DAY, NOW, "other", "select", "input")
    later = NOW + timedelta(minutes=2)
    assert b.settle(ticket, later, "DONE", usage=USAGE) == 12
    with pytest.raises(Hold, match="ALREADY_SETTLED"):
        b.settle(ticket, later, "DONE", usage=USAGE)
    b.reserve(DAY, later, "other", "select", "input")
    assert b.totals(DAY) == (12, 200)
    assert b.totals(NOW.date()) == (0, 0)
    assert b.store.get("DAY#2026-12-01", "TOTAL")["spent_micro_usd"] == 12
    assert b.store.get("DAY#2026-12-02", "TOTAL")["reserved_micro_usd"] == 200


def test_atomic_contention_without_duplicate_attempt(budget, monkeypatch):
    commit = budget.store.commit

    def interleave(*rows):
        monkeypatch.setattr(budget.store, "commit", commit)
        budget.reserve(DAY, NOW, "other", "select", "input")
        commit(*rows)

    monkeypatch.setattr(budget.store, "commit", interleave)
    with pytest.raises(Hold, match="RESERVATION_CONFLICT"):
        budget.reserve(DAY, NOW, "one", "select", "input")
    assert budget.totals(DAY) == (0, 200)
    assert len(list(budget.store.query("EDIT#" + DAY.isoformat(), "RUN#"))) == 1


def test_settlement_conflict_is_fail_closed(budget, monkeypatch):
    ticket = budget.reserve(DAY, NOW, "one", "select", "input")

    def conflict(*rows):
        raise Conflict

    monkeypatch.setattr(budget.store, "commit", conflict)
    with pytest.raises(Hold, match="RESERVATION_CONFLICT"):
        budget.settle(ticket, NOW, "DONE", usage=USAGE)
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        budget.reserve(DAY, NOW, "one", "select", "input")
    assert budget.totals(DAY) == (0, 200)


def test_retry_floor_and_ceiling(budget):
    at = NOW
    for number in [1, 2, 3]:
        ticket = budget.reserve(DAY, at, "one", "select", "input")
        assert ticket.number == number
        next_time = at + timedelta(minutes=20)
        budget.settle(ticket, at, "TEMPORARY_FAILURE", retry_at=millis(next_time))
        with pytest.raises(Hold, match="RETRY_BLOCKED"):
            budget.reserve(DAY, next_time - timedelta(milliseconds=1), "one", "select", "input")
        at = next_time
    with pytest.raises(Hold, match="RETRY_BLOCKED"):
        budget.reserve(DAY, at, "one", "select", "input")
    assert budget.totals(DAY) == (0, 0)


def test_six_drafts_even_across_restarts(budget):
    b = replace(budget, limit_micro_usd=100_000)
    for k in "abcdef":
        ticket = b.reserve(DAY, NOW, k, "article", "v1")
        if k == "b":
            b.settle(ticket, NOW, "DONE", usage=USAGE)
    with pytest.raises(Hold, match="DRAFT_LIMIT"):
        replace(b).reserve(DAY, NOW, "g", "article", "v1")
    b.reserve(DAY, NOW, "b", "article", "v2")
    assert b.totals(DAY) == (180, 18000)


def test_actual_overrun_is_not_truncated(budget):
    ticket = budget.reserve(DAY, NOW, "one", "select", "v1")
    assert budget.settle(ticket, NOW, "DONE", usage=Usage(20, 4000, 0, 0, 0)) == 2002
    assert budget.store.get(ticket.pk, ticket.sk)["overrun_micro_usd"] == 1802
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        budget.reserve(DAY, NOW, "other", "select", "v1")


@pytest.mark.parametrize("outcome", ["DONE", "CHARGED_FAILURE"])
def test_paid_overrun_stops_provider_even_with_room_to_spare(budget, outcome):
    b = replace(budget, limit_micro_usd=100_000)
    ticket = b.reserve(DAY, NOW, "one", "select", "v1", simulated=False)
    assert b.settle(ticket, NOW, outcome, usage=Usage(1000, 201, 0, 0, 0)) == 201
    assert b.totals(DAY, simulated=False) == (201, 0)
    assert b.store.get(ticket.pk, ticket.sk)["overrun_micro_usd"] == 1
    assert b.store.get(ticket.pk, "RUN#" + ticket.key)["status"] == "STOPPED"
    with pytest.raises(Hold, match="COST_OVERRUN"):
        b.reserve(
            DAY + timedelta(days=1),
            NOW + timedelta(days=1),
            "other",
            "check",
            "v2",
            simulated=False,
        )
    b.reserve(DAY, NOW, "other", "article", "v2", simulated=False)
    b.reserve(DAY, NOW, "one", "select", "v1")


def test_unresolved_even_with_different_prompt_and_late_fee(budget):
    ticket = budget.reserve(DAY, NOW, "one", "select", "v1")
    budget.settle(ticket, NOW, "UNKNOWN")
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        budget.reserve(DAY, NOW, "one", "select", "v2")
    assert budget.settle(ticket, NOW, "CHARGED_FAILURE", usage=USAGE) == 12
    with pytest.raises(Hold, match="RETRY_BLOCKED"):
        budget.reserve(DAY, NOW, "one", "select", "v1")
    budget.reserve(DAY, NOW, "one", "select", "v2")
    assert budget.totals(DAY) == (12, 200)


def test_helium_generation_rates_and_legacy_reporting(budget):
    from pjt03.operations.early_report import model_counts
    from pjt03.run_control.costs import HELIUM, NEON

    assert (HELIUM.model, HELIUM.effort) == ("gemini-helium", "high")
    assert HELIUM.micros(1_000_000, 0) == 1_500_000
    assert HELIUM.micros(0, 1_000_000) == 7_500_000
    assert HELIUM.micros(1, 1) == 9
    for stage in ("article", "question"):
        assert ROUTES[stage] == HELIUM
        with pytest.raises(Hold, match="ROUTE_DENIED"):
            budget.reserve(DAY, NOW, "old", stage, "h", route=NEON)
    rows = [
        dict(
            route=dict(model=route.model, effort=route.effort),
            status="SETTLED",
            actual_micro_usd=route.micros(1, 1),
        )
        for route in (NEON, HELIUM, HELIUM, replace(HELIUM, effort="low"))
    ]
    rows.append(dict(route=dict(model="private"), status="UNKNOWN"))
    rows.append(dict(route=dict(model=HELIUM.model), status="UNKNOWN"))
    assert model_counts(rows) == {
        "gemini-4-neon (low)": dict(calls=1, spent=18, pending=0),
        "gemini-helium (low)": dict(calls=1, spent=9, pending=0),
        "gemini-helium (不明)": dict(calls=1, spent=0, pending=1),
        "gemini-helium (high)": dict(calls=2, spent=18, pending=0),
        "UNKNOWN": dict(calls=1, spent=0, pending=1),
    }


@pytest.mark.parametrize(
    ("stage", "previous"),
    [
        ("select", "low"),
        ("check", "medium"),
        ("article", "low"),
        ("question", "low"),
    ],
)
def test_prior_effort_routes_denied(budget, stage, previous):
    assert ROUTES[stage].effort == "high"
    with pytest.raises(Hold, match="ROUTE_DENIED"):
        budget.reserve(
            DAY,
            NOW,
            "old",
            stage,
            "h",
            route=replace(ROUTES[stage], effort=previous),
        )
    budget = replace(budget, limit_micro_usd=10_000)
    old = replace(ROUTES[stage], effort=previous)
    with pytest.MonkeyPatch.context() as m:
        from pjt03.run_control import costs

        m.setitem(costs._APPROVED_ROUTES, stage, (old,))
        ticket = budget.reserve(DAY, NOW, "before", stage, "original", route=old)
    budget.settle(ticket, NOW, "UNKNOWN")
    actual = budget.settle(ticket, NOW, "CHARGED_FAILURE", usage=USAGE)
    assert actual == old.micros(USAGE.inputs, USAGE.outputs)


def test_exhausted_replay_and_article_checks_settled_cap(make_run):
    from dataclasses import asdict
    from datetime import date

    from pjt03.adapters.dynamo import pack
    from pjt03.common.config import OperationsLedger, digest, encoded
    from pjt03.run_control.costs import REPAIR_POLICY, Attempt, exhausted_article, exhausted_replay

    store = make_run(purpose="dev").store
    store.settings = OperationsLedger("early")
    day = date(2026, 12, 23)
    eid = "b" * 64
    pk = "PROBE#" + str(day)
    key = digest(encoded([eid, "article", None]))
    attempt_sk = Attempt(pk, key, 1).sk
    req_hash = "c" * 64
    store.commit(
        dict(pk="SETUP", sk="READY", fact_replay={eid: "a" * 64}),
        dict(
            pk=pk,
            sk="RUN#" + key,
            status="SETTLED",
            repair_policy=REPAIR_POLICY,
            attempt_no=1,
            request_hash=req_hash,
        ),
        dict(
            pk=pk,
            sk=attempt_sk,
            outcome="DONE",
            status="SETTLED",
            stage="article",
            event_id=eid,
            route=asdict(ROUTES["article"]),
            simulated=False,
            request_hash=req_hash,
            output_hash="",
            repair_phase="initial",
            max_output=16384,
            usage=dict(visible=152, thinking=16232),
        ),
    )
    assert exhausted_article(store, day, eid)
    assert not exhausted_replay(store, day, "other", "article")
    assert not exhausted_replay(store, date(2026, 12, 24), eid, "article")
    assert not exhausted_replay(store, day, eid, "question")
    store.commit(dict(pk="CACHE", sk=req_hash, value="cached"))
    assert not exhausted_article(store, day, eid)
    store.client.delete_item(TableName=store.table, Key=pack(dict(pk="CACHE", sk=req_hash)))
    store.commit(dict(pk="NEWS", sk=eid, state="READY"))
    assert not exhausted_article(store, day, eid)


def test_exhausted_check_requires_settled_reasoning_cap(make_run, monkeypatch):
    from dataclasses import asdict
    from datetime import date

    from pjt03.common.config import digest, encoded
    from pjt03.run_control.costs import REPAIR_POLICY, Attempt, editorial_route, exhausted_check

    store = make_run(purpose="dev").store
    day = date(2026, 12, 17)
    eid = "d" * 64
    pk = "PROBE#" + day.isoformat()
    key = digest(encoded([eid, "check", None]))
    route = editorial_route("check")
    attempt_sk = Attempt(pk, key, 1).sk
    req_hash = "e" * 64
    store.commit(
        dict(
            pk=pk,
            sk="RUN#" + key,
            status="SETTLED",
            repair_policy=REPAIR_POLICY,
            repair_phase="initial",
            route=asdict(route),
            attempt_no=1,
            request_hash=req_hash,
            max_output=8192,
        ),
        dict(
            pk=pk,
            sk=attempt_sk,
            event_id=eid,
            stage="check",
            outcome="DONE",
            status="SETTLED",
            output_hash="",
            request_hash=req_hash,
            usage=dict(visible=0, thinking=8192),
            max_output=8192,
            reserved_micro_usd=route.micros(12288, 8192),
        ),
    )
    assert exhausted_check(store, day, eid)
    read = store.get
    for change in (
        {"status": "UNKNOWN"},
        {"usage": dict(visible=1, thinking=8192)},
        {"max_output": 4096},
        {"output_hash": "nonempty"},
        {"reserved_micro_usd": 1},
    ):
        with monkeypatch.context() as bad:

            def altered(partition, key, change=change):
                row = read(partition, key)
                if (partition, key) == (pk, attempt_sk):
                    return dict(row, **change)
                return row

            bad.setattr(store, "get", altered)
            assert not exhausted_check(store, day, eid)
    store.commit(dict(pk="NEWS", sk=eid, state="READY"))
    assert not exhausted_check(store, day, eid)
