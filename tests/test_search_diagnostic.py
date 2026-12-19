"""Offline owner diagnostic. Old reservations and candidate boards remain untouched."""

from unittest.mock import Mock

import pytest
from test_discovery_pipeline import reply
from test_early_operations import isolated as isolated
from test_operations import env as env

from pjt03.adapters.models import WireReply
from pjt03.common.clock import millis
from pjt03.daily import early
from pjt03.discovery.search import QUERIES, search_body
from pjt03.operations import discovery, runtime
from pjt03.operations.search_diagnostic import PK, QUERY, SK, diagnose

TOTAL = "PROBE_DAY#2026-12-19"
OLD = 88_264


@pytest.fixture
def probe(isolated, monkeypatch):
    store, clock = isolated
    clock.at = early.START.replace(day=19, hour=18, minute=30)
    setup = store.get("SETUP", "READY")
    discovery.configure(
        setup,
        dict(
            routes=["web_search"],
            metadata=True,
            search_bounds_verified=True,
            policy_id="early-example",
            min_interval_s=300,
            until=millis(early.STOP),
        ),
    )
    store.commit(
        setup,
        dict(
            pk=TOTAL,
            sk="TOTAL",
            providers={"openai": dict(reserved=OLD, spent=0)},
            reserved_micro_usd=OLD,
            spent_micro_usd=0,
            limit_micro_usd=4_000_000,
        ),
        *(dict(pk=PK, sk="TRY#WEB#" + lang, status="UNKNOWN") for lang in QUERIES),
    )
    key = Mock(return_value="fake-key")
    send = Mock(return_value=WireReply(200, reply()))
    monkeypatch.setattr(runtime, "credential", key)
    monkeypatch.setattr(discovery, "send_search", send)
    return store, clock, key, send


def run(store, clock):
    return diagnose(store, clock, runtime.active(store, clock.now()))


def test_diagnostic_once(probe):
    store, clock, key, send = probe
    old = list(store.query(PK, "TRY#"))
    from pjt03.operations.worker import execute

    with pytest.raises(ValueError):
        execute(store, clock, {"action": "diagnose_search", "query": "other"}, lane="job")
    result = execute(store, clock, {"action": "diagnose_search"}, lane="job")
    assert result["state"] == "DONE" and result["citations"] == 2
    assert result["search_actions"] == 1 and result["actual_micro_usd"] == 10020
    assert run(store, clock) == dict(state="ALREADY_CLAIMED")
    key.assert_called_once_with("search")
    send.assert_called_once_with(search_body(QUERY), "fake-key")
    assert QUERY not in QUERIES.values()
    assert [r for r in store.query(PK, "TRY#") if r["sk"] != SK] == old
    assert not list(store.query("DISCOVERY#2026-12-20#web_search", ""))
    assert not list(store.query(discovery.BOARD, ""))
    assert store.get(TOTAL, "TOTAL")["providers"]["openai"] == dict(reserved=OLD, spent=10020)
    row = store.get(PK, SK)
    assert row["reserved_micro_usd"] == 117204
    for text in ("Do not store", "fake-key", "https://", QUERY):
        assert text not in repr((result, row))


def test_unknown_is_not_replayed(probe):
    store, clock, _, send = probe
    send.side_effect = TimeoutError("private")
    assert run(store, clock) == dict(
        state="HELD", reason="OUTCOME_UNKNOWN", diagnostics={"transport": "TIMEOUT"}
    )
    assert run(store, clock) == dict(state="ALREADY_CLAIMED")
    assert store.get(TOTAL, "TOTAL")["providers"]["openai"]["reserved"] == OLD + 117204
    send.assert_called_once()


def test_old_reservations_count_against_openai_cap(probe):
    store, clock, key, send = probe
    total = store.get(TOTAL, "TOTAL")
    total["spent_micro_usd"] = total["providers"]["openai"]["spent"] = 3_000_000 - OLD - 117203
    store.commit(total)
    assert run(store, clock)["reason"] == "BUDGET_BLOCKED"
    key.assert_not_called()
    send.assert_not_called()


def test_date_and_cutoff_rechecked_at_send(probe):
    store, clock, key, send = probe
    clock.at = clock.at.replace(day=20)
    assert run(store, clock)["reason"] == "WINDOW_CLOSED"
    key.assert_not_called()
    clock.at = clock.at.replace(day=19, hour=23, minute=59)

    def expire(provider):
        clock.advance(60)
        return "fake-key"

    key.side_effect = expire
    assert run(store, clock)["reason"] == "WINDOW_CLOSED"
    assert store.get(TOTAL, "TOTAL")["reserved_micro_usd"] == OLD
    send.assert_not_called()
