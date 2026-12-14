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
    assert fees == dict(select=440, article=19500, check=11200, question=25500)
    base = 12 * fees["select"] + 2 * (fees["article"] + fees["check"])
    assert base + 2 * fees["question"] == 117680
    assert base + 2 * HYDROGEN.micros(*EXAMPLE_TOKENS["question"]) == 92180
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


def test_four_drafts_even_across_restarts(budget):
    b = replace(budget, limit_micro_usd=100_000)
    for k in ["a", "b", "c", "d"]:
        ticket = b.reserve(DAY, NOW, k, "article", "v1")
        if k == "b":
            b.settle(ticket, NOW, "DONE", usage=USAGE)
    with pytest.raises(Hold, match="DRAFT_LIMIT"):
        replace(b).reserve(DAY, NOW, "e", "article", "v1")
    b.reserve(DAY, NOW, "b", "article", "v2")
    assert b.totals(DAY) == (360, 24000)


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
