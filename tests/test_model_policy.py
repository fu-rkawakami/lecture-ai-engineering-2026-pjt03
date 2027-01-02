"""Focused Moto synthetic tests for probe costs, route pinning, and failure policy."""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from pjt03.common.clock import JST, UTC, millis
from pjt03.editorial.selection import Hold
from pjt03.run_control.costs import HELIUM, HYDROGEN, NOVA_LITE, ROUTES, Budget, Route, Usage
from pjt03.run_control.model_policy import Decision, classify_failure

NOW = datetime(2026, 12, 1, 18, 0, tzinfo=JST)
DAY = NOW.date() + timedelta(days=1)
BEDROCK_USAGE = Usage(100, 50, 0, 0, 0)
SIM_USAGE = Usage(20, 10, 10, 0, 0)


@pytest.fixture
def budget(make_run):
    return Budget(make_run(purpose="dev").store, 10_000, 1000, 200)


@pytest.mark.parametrize(
    ("code", "outcome"),
    [
        ("invalid_request_error", "UNKNOWN"),
        ("unsupported_parameter", "UNKNOWN"),
        ("billing_disabled", "STOPPED"),
        ("invalid_api_key", "STOPPED"),
        ("", "UNKNOWN"),
    ],
)
def test_http_400_diagnostics_keep_reservation_policy(budget, code, outcome):
    decision = classify_failure("openai", 400, code, "", NOW)
    assert decision.outcome == outcome and decision.retry_at == 0
    t = budget.reserve(
        DAY, NOW, "fixture", "select", "digest", simulated=False, budget_purpose="dev"
    )
    settlement = budget.settle(
        t,
        NOW,
        decision.outcome,
        reason=decision.reason,
        stop_route=decision.stop,
        bad_request={"category": code, "parameter": "private", "message": "never-store"},
    )
    row = budget.store.get(t.pk, t.sk)
    assert row["http_400"]["parameter"] == "UNKNOWN" and "never-store" not in str(row)
    assert (settlement is None) == (outcome == "UNKNOWN")
    if outcome == "UNKNOWN":
        assert row["status"] == "UNKNOWN" and row["reserved_micro_usd"] > 0
        with pytest.raises(Hold):
            budget.reserve(
                DAY, NOW, "fixture", "select", "digest", simulated=False, budget_purpose="dev"
            )


def test_nova_lite_pricing_and_usage():
    assert NOVA_LITE == Route("bedrock", "amazon.nova-lite-v1:0", "none", 60, 240)
    assert NOVA_LITE.micros(1000, 1000) == 300
    assert NOVA_LITE.micros(1, 1) == 1
    assert NOVA_LITE.usage(inputs=10, outputs=5, thinking=0, cache_read=0, cache_write=0) == Usage(
        10, 5, 0, 0, 0
    )
    for bad in (
        dict(thinking=1),
        dict(thinking=None),
        dict(cache_read=1),
        dict(cache_write=1),
        dict(inputs=True),
        dict(outputs=-1),
    ):
        with pytest.raises(Hold, match="USAGE_UNKNOWN"):
            NOVA_LITE.usage(
                **(dict(inputs=10, outputs=5, thinking=0, cache_read=0, cache_write=0) | bad)
            )


def test_route_pinning_and_stage_overrides(budget):
    assert budget.reserve(
        DAY, NOW, "e1", "article", "h1", route=NOVA_LITE, simulated=False, budget_purpose="dev"
    )
    assert budget.reserve(
        DAY, NOW, "e2", "question", "h2", route=HYDROGEN, simulated=False, budget_purpose="dev"
    )
    assert budget.reserve(DAY, NOW, "e3", "article", "h3", route=NOVA_LITE, simulated=True)
    assert budget.reserve(
        DAY, NOW, "e4", "check", "h4", route=ROUTES["check"], simulated=False, budget_purpose="dev"
    )

    for stage, bad_route, sim in [
        ("select", NOVA_LITE, True),
        ("select", NOVA_LITE, False),
        ("check", NOVA_LITE, False),
        ("question", NOVA_LITE, False),
        ("select", HELIUM, False),
        ("select", HYDROGEN, False),
        ("select", ROUTES["check"], False),
        ("check", ROUTES["select"], False),
        ("article", ROUTES["select"], False),
        ("article", Route("bedrock", "amazon.nova-lite-v1:0", "low", 60, 240), False),
        ("article", Route("bedrock", "amazon.nova-lite-v1:0", "none", 59, 240), False),
        ("article", Route("bedrock", "amazon.nova-lite-v1:0", "none", True, 240), False),
        ("select", Route("openai", "gpt-4o", "low", 100, 500), False),
    ]:
        with pytest.raises(Hold, match="ROUTE_DENIED"):
            budget.reserve(
                DAY,
                NOW,
                "bad",
                stage,
                "h",
                route=bad_route,
                simulated=sim,
                **({} if sim else dict(budget_purpose="dev")),
            )

    for kwargs in [dict(limit_micro_usd=0), dict(limit_micro_usd=None), dict(limit_micro_usd=107)]:
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            replace(budget, **kwargs).reserve(
                DAY,
                NOW,
                "lim",
                "article",
                "h",
                route=NOVA_LITE,
                simulated=False,
                budget_purpose="dev",
            )


def test_partition_probe_vs_fixture_and_real_charges(budget):
    t_sim = budget.reserve(DAY, NOW, "same", "select", "h1")
    t_probe = budget.reserve(
        DAY, NOW, "same", "article", "h1", route=NOVA_LITE, simulated=False, budget_purpose="dev"
    )
    assert budget.settle(t_sim, NOW, "DONE", usage=SIM_USAGE) == 12
    assert budget.settle(t_probe, NOW, "DONE", usage=BEDROCK_USAGE) == 18

    assert budget.totals(DAY, simulated=True) == (12, 0)
    assert budget.totals(DAY, simulated=False) == (18, 0)
    assert budget.totals(DAY) == (12, 0)
    assert budget.store.get("DAY#2026-12-01", "TOTAL")["spent_micro_usd"] == 12
    assert budget.store.get("PROBE_DAY#2026-12-01", "TOTAL")["spent_micro_usd"] == 18
    assert budget.completed(DAY, "same", "select", "h1", simulated=True)["simulated"] is True
    assert budget.completed(DAY, "same", "article", "h1", simulated=False)["simulated"] is False

    # Same-day limit check cannot be bypassed across Budget instances on probe ledger.
    with pytest.raises(Hold, match="BUDGET_BLOCKED"):
        replace(budget, limit_micro_usd=5000).reserve(
            DAY,
            NOW,
            "other",
            "article",
            "h2",
            route=NOVA_LITE,
            simulated=False,
            budget_purpose="dev",
        )


@pytest.mark.parametrize(
    ("provider", "status", "code", "retry_after", "expected"),
    [
        ("openai", 402, "", "", Decision("STOPPED", "BILLING_BLOCKED", 0, True)),
        (
            "openai",
            429,
            "insufficient_quota",
            "60",
            Decision("STOPPED", "BILLING_BLOCKED", 0, True),
        ),
        (
            "google",
            429,
            "api_key_spend_limit_exceeded",
            "",
            Decision("STOPPED", "BILLING_BLOCKED", 0, True),
        ),
        (
            "bedrock",
            402,
            "ServiceQuotaExceededException",
            "",
            Decision("STOPPED", "BILLING_BLOCKED", 0, True),
        ),
        ("openai", 401, "invalid_api_key", "", Decision("STOPPED", "AUTH_BLOCKED", 0, True)),
        ("google", 400, "API_KEY_INVALID", "", Decision("STOPPED", "AUTH_BLOCKED", 0, True)),
        (
            "bedrock",
            403,
            "AccessDeniedException",
            "",
            Decision("STOPPED", "AUTH_BLOCKED", 0, True),
        ),
        (
            "bedrock",
            400,
            "ExpiredTokenException",
            "",
            Decision("STOPPED", "AUTH_BLOCKED", 0, True),
        ),
        (
            "google",
            429,
            "RESOURCE_EXHAUSTED",
            "30",
            Decision("UNKNOWN", "OUTCOME_UNKNOWN", 0, False),
        ),
        ("openai", 429, "", "30", Decision("UNKNOWN", "OUTCOME_UNKNOWN", 0, False)),
        (
            "openai",
            429,
            "ThrottlingException",
            "30",
            Decision("UNKNOWN", "OUTCOME_UNKNOWN", 0, False),
        ),
        ("openai", 408, "timeout", "", Decision("UNKNOWN", "OUTCOME_UNKNOWN", 0, False)),
        (
            "bedrock",
            503,
            "ServiceUnavailableException",
            "10",
            Decision("UNKNOWN", "OUTCOME_UNKNOWN", 0, False),
        ),
        ("google", 400, "INVALID_ARGUMENT", "", Decision("UNKNOWN", "OUTCOME_UNKNOWN", 0, False)),
        (
            "openai",
            429,
            "rate_limit_exceeded",
            "not-a-date",
            Decision("UNKNOWN", "OUTCOME_UNKNOWN", 0, False),
        ),
        ("other", 429, "rate_limit_exceeded", "", Decision("UNKNOWN", "OUTCOME_UNKNOWN", 0, False)),
        (
            "openai",
            True,
            "rate_limit_exceeded",
            "",
            Decision("UNKNOWN", "OUTCOME_UNKNOWN", 0, False),
        ),
    ],
)
def test_classify_failure_matrix(provider, status, code, retry_after, expected):
    decision = classify_failure(provider, status, code, retry_after, NOW)
    assert decision == expected
    assert "raw" not in decision.reason and (not code or code not in decision.reason)


def test_classify_failure_retry_after_15m_boundaries():
    d1 = classify_failure("openai", 429, "rate_limit_exceeded", "", NOW)
    assert d1 == Decision(
        "TEMPORARY_FAILURE", "TEMPORARY_FAILURE", millis(NOW + timedelta(minutes=15))
    )

    d2 = classify_failure("bedrock", 429, "ThrottlingException", "900", NOW)
    assert d2 == Decision(
        "TEMPORARY_FAILURE", "TEMPORARY_FAILURE", millis(NOW + timedelta(minutes=15))
    )

    d3 = classify_failure("bedrock", 429, "ThrottlingException", "901", NOW)
    assert d3 == Decision(
        "TEMPORARY_FAILURE", "TEMPORARY_FAILURE", millis(NOW + timedelta(minutes=30))
    )

    http_date = (NOW + timedelta(minutes=16)).astimezone(UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")
    d4 = classify_failure("google", 429, "RATE_LIMIT_EXCEEDED", http_date, NOW)
    assert d4 == Decision(
        "TEMPORARY_FAILURE", "TEMPORARY_FAILURE", millis(NOW + timedelta(minutes=30))
    )


def test_probe_retries_route_isolation_and_stop(budget):
    at = NOW
    for n in (1, 2, 3):
        ticket = budget.reserve(
            DAY,
            at,
            "retry-ev",
            "article",
            "h1",
            route=NOVA_LITE,
            simulated=False,
            budget_purpose="dev",
        )
        assert ticket.number == n
        dec = classify_failure("bedrock", 429, "ThrottlingException", "901", at)
        assert not dec.stop and dec.outcome == "TEMPORARY_FAILURE"
        budget.settle(
            ticket, at, dec.outcome, retry_at=dec.retry_at, stop_route=dec.stop, reason=dec.reason
        )
        with pytest.raises(Hold, match="RETRY_BLOCKED"):
            budget.reserve(
                DAY,
                at + timedelta(minutes=30) - timedelta(milliseconds=1),
                "retry-ev",
                "article",
                "h1",
                route=NOVA_LITE,
                simulated=False,
                budget_purpose="dev",
            )
        at += timedelta(minutes=30)

    with pytest.raises(Hold, match="RETRY_BLOCKED"):
        budget.reserve(
            DAY,
            at,
            "retry-ev",
            "article",
            "h1",
            route=NOVA_LITE,
            simulated=False,
            budget_purpose="dev",
        )

    # Temporary failure does not stop fresh requests; explicit billing stop locks provider only.
    t_fresh = budget.reserve(
        DAY, at, "fresh-ev", "article", "h2", route=NOVA_LITE, simulated=False, budget_purpose="dev"
    )
    stop_dec = classify_failure("bedrock", 402, "ServiceQuotaExceededException", "", at)
    assert (
        budget.settle(
            t_fresh, at, stop_dec.outcome, stop_route=stop_dec.stop, reason=stop_dec.reason
        )
        == 0
    )

    with pytest.raises(Hold, match="BILLING_BLOCKED"):
        budget.reserve(
            DAY,
            at,
            "another-ev",
            "article",
            "h3",
            route=NOVA_LITE,
            simulated=False,
            budget_purpose="dev",
        )

    # Unrelated providers and simulated traffic remain unlocked.
    t_openai = budget.reserve(
        DAY,
        at,
        "another-ev",
        "select",
        "h3",
        route=ROUTES["select"],
        simulated=False,
        budget_purpose="dev",
    )
    t_google = budget.reserve(
        DAY, at, "another-ev", "article", "h3", route=HELIUM, simulated=False, budget_purpose="dev"
    )
    t_sim = budget.reserve(DAY, at, "another-ev", "select", "h3", simulated=True)
    assert t_openai.number == t_google.number == t_sim.number == 1

    # Stopping OpenAI on select blocks OpenAI check too, but not Google or simulated OpenAI.
    auth_dec = classify_failure("openai", 401, "invalid_api_key", "", at)
    budget.settle(t_openai, at, auth_dec.outcome, stop_route=auth_dec.stop, reason=auth_dec.reason)
    with pytest.raises(Hold, match="AUTH_BLOCKED"):
        budget.reserve(
            DAY,
            at,
            "check-ev",
            "check",
            "h4",
            route=ROUTES["check"],
            simulated=False,
            budget_purpose="dev",
        )
    assert budget.reserve(DAY, at, "sim-check", "check", "h4", simulated=True).number == 1


def test_atomic_concurrent_stop_guards_reserve_across_midnight(budget, monkeypatch):
    t1 = budget.reserve(
        DAY, NOW, "first", "article", "h1", route=NOVA_LITE, simulated=False, budget_purpose="dev"
    )
    after_midnight = NOW + timedelta(hours=7)
    commit = budget.store.commit

    def interleave(*rows):
        monkeypatch.setattr(budget.store, "commit", commit)
        budget.settle(t1, after_midnight, "STOPPED", stop_route=True, reason="AUTH_BLOCKED")
        commit(*rows)

    monkeypatch.setattr(budget.store, "commit", interleave)
    with pytest.raises(Hold, match="RESERVATION_CONFLICT"):
        budget.reserve(
            DAY,
            after_midnight,
            "second",
            "article",
            "h2",
            route=NOVA_LITE,
            simulated=False,
            budget_purpose="dev",
        )
    with pytest.raises(Hold, match="AUTH_BLOCKED"):
        budget.reserve(
            DAY,
            after_midnight,
            "second",
            "article",
            "h2",
            route=NOVA_LITE,
            simulated=False,
            budget_purpose="dev",
        )
    assert budget.totals(DAY, simulated=False) == (0, 0)


def test_unknown_holds_reservation_and_usage_unknown_on_bedrock_thinking(budget):
    t = budget.reserve(
        DAY, NOW, "ambig", "article", "h1", route=HELIUM, simulated=False, budget_purpose="dev"
    )
    dec = classify_failure("google", 429, "RESOURCE_EXHAUSTED", "10", NOW)
    assert budget.settle(t, NOW, dec.outcome, reason=dec.reason) is None
    assert budget.totals(DAY, simulated=False) == (0, 3000)
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        budget.reserve(
            DAY, NOW, "ambig", "article", "h2", route=HELIUM, simulated=False, budget_purpose="dev"
        )
    assert budget.settle(t, NOW, "STOPPED", stop_route=True, reason="BILLING_BLOCKED") == 0
    assert budget.totals(DAY, simulated=False) == (0, 0)

    t_nova = budget.reserve(
        DAY, NOW, "nova-u", "article", "h1", route=NOVA_LITE, simulated=False, budget_purpose="dev"
    )
    with pytest.raises(Hold, match="USAGE_UNKNOWN"):
        budget.settle(t_nova, NOW, "DONE", usage=Usage(10, 5, 1, 0, 0))
    with pytest.raises(Hold, match="INVALID_OUTCOME"):
        budget.settle(t_nova, NOW, "DONE", stop_route=True, usage=BEDROCK_USAGE)
    assert budget.totals(DAY, simulated=False) == (0, 108)
