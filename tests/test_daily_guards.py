"""Boundary checks for the scheduled calls. All endpoints replaced with fixtures."""

import json
from datetime import timedelta

import pytest
from moto import mock_aws
from test_daily_cycle import EVENING, MORNING
from test_daily_harvest import issue, item

from pjt03.adapters import models
from pjt03.adapters.dynamo import Store, create_fixture_table
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.common.clock import FixtureClock
from pjt03.common.config import DailyLedger, digest
from pjt03.daily.jobs import tick
from pjt03.daily.policy import read_permit
from pjt03.editorial.checks import evidence_quantities, quantities
from pjt03.editorial.paper_pilot import TERMS
from pjt03.editorial.selection import LECTURE_BYTES, LECTURES, TOPIC_BYTES, TOPIC_HASH, Hold
from pjt03.run_control.costs import Usage


def test_lecture_map_and_bilingual_units():
    assert set(LECTURES) == {str(i) for i in range(1, 14)}
    assert all(v.strip() for v in LECTURES.values())
    assert TOPIC_HASH == digest(TOPIC_BYTES + b"\x00" + LECTURE_BYTES)
    assert quantities("3 days") == quantities("３日") != quantities("3時間")
    assert quantities("3 percentage points") == quantities("3ポイント") != quantities("3%")
    assert quantities("第4回で90時間", measured_only=True) == {("90", "時間")}
    assert quantities("3 days") != quantities("3")
    assert quantities("3 hours") == quantities("３時間")


@pytest.mark.parametrize(
    "unit",
    [
        "ポイント",
        "パーセントポイント",
        "％ポイント",
        "パーセント  ポイント",
        "%pt",
        "% pts",
        "% points",
        " percent points",
    ],
)
def test_rates_and_point_differences_are_distinct(unit):
    for measured in (False, True):
        change = quantities(f"４.５{unit}上昇", measured_only=measured)
        rate = quantities("４.５パーセント上昇", measured_only=measured)
        assert change == quantities("4.5 percentage points") == {("4.5", "ポイント")}
        assert rate == quantities("4.5 percent") == {("4.5", "%")}
        assert change != rate


def test_explicit_item_counts_only_enrich_cited_evidence():
    assert quantities("質問600件") <= evidence_quantities("600 Japanese policy questions")
    assert quantities("依頼300件") <= evidence_quantities("300 short Japanese requests")
    assert quantities("300件") - quantities("300 requests")
    for evidence in (
        "300",
        "300 ms",
        "300 people",
        "1.300 questions",
        "300 requesters",
        "300 requests per second",
        "300 requests/s",
        "300 questions a day",
        "300 requests an hour",
        "300 requests hourly",
        "300 questions daily",
        "300 requests per user",
        "300 requests every minute",
    ):
        assert quantities("300件") - evidence_quantities(evidence)
    assert quantities("300人") - evidence_quantities("300 requests")


@pytest.fixture
def job(tmp_path, monkeypatch):
    path = tmp_path / "permission.json"
    attrs = dict(
        policy_id="test",
        purpose="daily",
        source="arxiv_cs_cl",
        basis=TERMS,
        expires_at=(MORNING + timedelta(days=1)).isoformat(),
        fetch=True,
        metadata=True,
        excluded_event_ids=[],
        retain_abstract=True,
        openai_paid=True,
        google_paid=True,
        local_web=True,
        limit_micro_usd=160_000,
    )
    path.write_text(json.dumps(attrs))
    monkeypatch.setattr(DailyLedger, "fetch_enabled", False)
    monkeypatch.setenv("PJT03_OPENAI_KEY", "fixture")
    attempts = []
    responses = []

    def fake(*args, **kwargs):
        attempts.append("model")
        return responses.pop(0)

    def get(*args, **kwargs):
        attempts.append("feed")
        return issue(item(EVENING), at=EVENING)

    monkeypatch.setattr(HttpsFeed, "get", get)
    monkeypatch.setattr(models, "send_once", fake)
    monkeypatch.setattr(
        models,
        "decode_reply",
        lambda route, reply: (json.dumps(reply.body), Usage(200, 100, 0, 0, 0)),
    )
    with mock_aws():
        store = Store(fixture_client(), DailyLedger())
        create_fixture_table(store.client, store.table)
        yield (store, FixtureClock(EVENING), read_permit(path, "daily")), attempts, responses, attrs


@pytest.mark.parametrize(
    "status,code,expected",
    [
        (429, "api_key_spend_limit_exceeded", "BILLING_BLOCKED"),
        (402, "", "BILLING_BLOCKED"),
        (403, "", "AUTH_BLOCKED"),
        (503, "", "OUTCOME_UNKNOWN"),
    ],
)
def test_no_unconfirmed_replay_and_no_normal_zero(job, status, code, expected, local_reader):
    from pjt03.daily.desk import Desk

    initialized(job[0])
    args, attempts, responses, _ = job
    store, clock, _ = args
    local_reader(Desk(*args))
    responses.append(models.WireReply(status, {}, code))
    assert tick(*args)["state"] == "PARTIAL"
    (review,) = store.query("REVIEW", "")
    assert review["reason"] == expected
    clock.advance(900)
    tick(*args)
    clock.at = MORNING
    assert tick(*args)["partial"]
    clock.advance(900)
    assert tick(*args)["state"] == "CHECK_REQUIRED"
    assert not list(store.query("INBOX#cs.CL", "ITEM#"))
    assert attempts == ["feed", "model"]
    total = store.get("PROBE_DAY#2027-02-07", "TOTAL")
    assert bool(total["reserved_micro_usd"]) == (expected == "OUTCOME_UNKNOWN")


def initialized(args):
    store, _, permit = args
    store.commit(dict(pk="SETUP", sk="READY", purpose="daily", grant=permit.grant))


def test_wait_then_resume_without_reharvest(job):
    initialized(job[0])
    args, attempts, responses, _ = job
    responses.extend(
        [models.WireReply(429, {}, "rate_limit_exceeded", "60"), models.WireReply(402, {})]
    )
    assert tick(*args)["state"] == "WAITING"
    args[1].advance(900)
    assert tick(*args)["state"] == "PARTIAL"
    assert attempts == ["feed", "model", "model"]


def test_block_before_fetch_and_model(job):
    args, attempts, _, attrs = job
    store, clock, permit = args
    initialized(args)
    attrs["openai_paid"] = False
    permit.path.write_text(json.dumps(attrs))
    with pytest.raises(Hold):
        tick(*args)
    assert not attempts
    attrs.update(openai_paid=True, limit_micro_usd=1)
    permit.path.write_text(json.dumps(attrs))
    updated = read_permit(permit.path, "daily")
    binding = store.get("SETUP", "READY")
    binding.update(grant=updated.grant)
    store.commit(binding)
    stopped = tick(store, clock, updated)
    assert stopped["state"] == "WAITING" and stopped["reason"] == "BUDGET_BLOCKED"
    assert attempts == ["feed"]
    assert not list(store.query("REVIEW", ""))


def test_scheduler_uses_japan_time_and_separates_morning():
    from pjt03.daily.__main__ import scheduled

    assert scheduled(EVENING, "candidate")
    assert scheduled(EVENING + timedelta(minutes=15), "daily")
    assert not scheduled(EVENING + timedelta(minutes=1), "daily")
    assert not scheduled(MORNING, "candidate")
    assert [x for x in range(60) if scheduled(MORNING + timedelta(minutes=x), "daily")] == [
        0,
        5,
        10,
        15,
    ]


def test_summary_pairs_replay_only_number_coverage():
    """One-off CLI generations. No inference, and no semantic score from word overlap."""
    from pjt03.editorial.selection import ROOT

    pairs = json.loads((ROOT / "tests/fixtures/editorial/summary-pairs.json").read_text())
    assert [row["id"] for row in pairs] == list("ABCD")
    for row in pairs:
        basis = evidence_quantities(" ".join(row["facts"]))
        for which in ("baseline", "revision"):
            missing = quantities(row[which]) - basis
            # English number words are not accepted as digits without proof.
            assert missing == ({("2", "")} if row["id"] == "D" else set())
