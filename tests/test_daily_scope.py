"""Local controls and operator recovery. No live policy, payment or source."""

import json
import sys
from datetime import timedelta

import pytest
from test_daily_export import CANDIDATE_END, START, grant
from test_daily_export import inbox as inbox
from test_daily_guards import EVENING, initialized
from test_daily_guards import job as job
from test_daily_harvest import PAPER, issue, item

from pjt03.adapters import models
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.common.clock import millis
from pjt03.daily.__main__ import main
from pjt03.daily.inbox import PK, carry_forward
from pjt03.daily.jobs import tick
from pjt03.daily.policy import read_permit
from pjt03.daily.recovery import resolve
from pjt03.daily.scope import exclusions, renew, setup, source_event
from pjt03.editorial.selection import Hold

A = "https://arxiv.org/abs/2612.00002"
B = "https://arxiv.org/abs/2612.00003"
RECORDS = dict(development=[dict(canonical_url=A + "v1")], comparison=[dict(canonical_url=B)])
EVIDENCE = "c" * 64


def test_manifest_bound_to_source_records(tmp_path, monkeypatch):
    src = tmp_path / "records.json"
    src.write_text(json.dumps(RECORDS))
    dst = tmp_path / "manifest.json"
    monkeypatch.setattr(
        sys, "argv", ["daily", "exclusions", "candidate", "--records", str(src), "--out", str(dst)]
    )
    assert main()["count"] == 2 and dst.stat().st_mode & 0o777 == 0o600
    data = json.loads(dst.read_text())
    assert source_event(A + "v2") in data["excluded_event_ids"]
    with pytest.raises(FileExistsError):
        main()
    with pytest.raises(Hold):
        exclusions(RECORDS, "daily")
    with pytest.raises(Hold):
        source_event("https://arxiv.org.example/abs/2612.00002")
    with pytest.raises(Hold, match="EXCLUSION_MISMATCH"):
        setup(grant(tmp_path), RECORDS, START)


def test_expiry_renew_and_source_release(tmp_path, inbox):
    permit = grant(tmp_path)

    def policy(hours, extended):
        data = json.loads(permit.path.read_bytes())
        data.update(
            expires_at=(CANDIDATE_END + timedelta(hours=hours)).isoformat(),
            excluded_event_ids=exclusions(RECORDS, "candidate")["excluded_event_ids"],
            extended=extended,
        )
        permit.path.write_text(json.dumps(data))
        return read_permit(permit.path, "candidate")

    with pytest.raises(Hold, match="EXPORT_WINDOW_REQUIRED"):
        setup(policy(24, False), RECORDS, START)
    first = policy(25, False)
    inbox.commit(setup(first, RECORDS, START))
    carry_forward(inbox, dict(active=True, next_allowed_at=123))
    new = policy(25 + 7 * 24, True)
    now = CANDIDATE_END + timedelta(hours=8)
    with pytest.raises(Hold, match="UNSAFE_WINDOW"):
        renew(inbox, first.grant, new, RECORDS, CANDIDATE_END)
    assert renew(inbox, first.grant, new, RECORDS, now)["state"] == "RENEWED"
    assert inbox.get(PK, "STATE")["blocked"]
    receipt = dict(action="resume", target="source", revision=1, evidence=EVIDENCE)
    resolve(inbox, now, receipt)
    assert inbox.get(PK, "STATE")["next_allowed_at"] == 123
    with pytest.raises(Hold):
        resolve(inbox, now, receipt)
    assert inbox.get("SETUP", "READY")["accepted_grants"] == [first.grant]


@pytest.mark.parametrize("action", ["charged", "no_charge"])
def test_confirm_unknown_once(job, action):
    args, calls, responses, _ = job
    store, clock, _ = args
    initialized(args)
    responses.append(models.WireReply(503, {}))
    tick(*args)
    day = "2027-02-08"
    (row,) = store.query("PROBE#" + day, "TRY#")
    receipt = dict(
        action=action, evidence=EVIDENCE, day=day, attempt=row["sk"], revision=row["revision"]
    )
    if action == "charged":
        receipt.update(usage=dict(inputs=100, visible=10, thinking=0, cache_read=0, cache_write=0))
    with pytest.raises(Hold):
        resolve(store, clock.now(), receipt)
    clock.advance(900)
    resolved = resolve(store, clock.now(), receipt)
    assert store.get("RESOLUTION", resolved["reference"])["action"] == action
    with pytest.raises(Hold):
        resolve(store, clock.now(), receipt)
    total = store.get("PROBE_DAY#2027-02-07", "TOTAL")
    assert total["reserved_micro_usd"] == 0
    assert bool(total["spent_micro_usd"]) == (action == "charged")
    assert calls == ["feed", "model"]


def test_resolve_legacy_article_uses_its_original_reservation(job, monkeypatch):
    from pjt03.editorial.paper_pilot import DAILY_LIMITS, LIMITS
    from pjt03.run_control import costs
    from pjt03.run_control.costs import NEON, Budget

    args = job[0]
    store, clock, _ = args
    initialized(args)
    day = (clock.now() + timedelta(days=1)).date()
    assert DAILY_LIMITS["article"] == (8192, 8192)
    old = Budget(store, 160_000, *LIMITS["article"])
    with monkeypatch.context() as previous:
        previous.setitem(costs.ROUTES, "article", NEON)
        previous.setitem(costs._APPROVED_ROUTES, "article", (NEON,))
        ticket = old.reserve(
            day, clock.now(), "a" * 64, "article", "b" * 64, simulated=False, budget_purpose="daily"
        )
    old.settle(ticket, clock.now(), "UNKNOWN")
    row = store.get(ticket.pk, ticket.sk)
    assert row["reserved_micro_usd"] == 55_296
    clock.advance(900)
    resolve(
        store,
        clock.now(),
        dict(
            action="charged",
            evidence=EVIDENCE,
            day=day.isoformat(),
            attempt=ticket.sk,
            revision=row["revision"],
            usage=dict(inputs=100, visible=4000, thinking=0, cache_read=0, cache_write=0),
        ),
    )
    total = store.get("PROBE_DAY#" + row["cost_day"], "TOTAL")
    assert total["reserved_micro_usd"] == 0
    actual = NEON.micros(100, 4000)
    assert total["spent_micro_usd"] == actual
    assert store.get(ticket.pk, ticket.sk)["overrun_micro_usd"] == actual - 55_296 > 0


def test_budget_restarts_only_at_midnight(job):
    args, attempts, replies, _ = job
    store, clock, _ = args
    initialized(args)
    store.commit(
        dict(
            pk="PROBE_DAY#2027-02-07",
            sk="TOTAL",
            spent_micro_usd=159999,
            reserved_micro_usd=0,
            limit_micro_usd=160000,
        )
    )
    result = tick(*args)
    assert result["state"] == "WAITING" and result["retry_at"] == millis(
        EVENING + timedelta(hours=6)
    )
    clock.advance(900)
    assert tick(*args)["state"] == "WAITING" and attempts == ["feed"]
    clock.at = EVENING + timedelta(hours=6)
    replies.append(models.WireReply(200, {}))
    assert tick(*args)["state"] == "DONE"
    assert attempts == ["feed", "model"]
    assert store.get("PROBE_DAY#2027-02-08", "TOTAL")["spent_micro_usd"] > 0
    assert len(list(store.query("REVIEW", ""))) == 1


def test_revised_event_excluded_before_send(job, monkeypatch):
    args, calls, _, attrs = job
    store, clock, permit = args
    attrs.update(excluded_event_ids=[source_event("https://arxiv.org/abs/" + PAPER + "v1")])
    permit.path.write_text(json.dumps(attrs))
    permit = read_permit(permit.path, "daily")
    initialized((store, clock, permit))
    monkeypatch.setattr(
        HttpsFeed,
        "get",
        lambda *a: issue(item(EVENING, version=2, announce_type="replace"), at=EVENING),
    )
    result = tick(store, clock, permit)
    assert result["skipped"] == 1 and not calls
    assert not list(store.query("PROBE#2027-02-08", "TRY#"))


def test_missing_key_and_resume_provider(job, monkeypatch):
    args, calls, replies, _ = job
    store, clock, permit = args
    initialized(args)
    binding = store.get("SETUP", "READY")
    binding["until"] = permit.until
    store.commit(binding)
    monkeypatch.delenv("PJT03_OPENAI_KEY")
    assert tick(*args)["reason"] == "MISSING_KEY"
    assert calls == ["feed"]
    monkeypatch.setenv("PJT03_OPENAI_KEY", "fictional")
    replies.append(models.WireReply(402, {}))
    clock.advance(900)
    assert tick(*args)["state"] == "PARTIAL"
    row = store.get("PROBE_STOP", "openai")
    receipt = dict(action="resume", target="openai", revision=row["revision"], evidence=EVIDENCE)
    resolve(store, clock.now(), receipt)
    assert not store.get("PROBE_STOP", "openai")["stopped"] and calls == ["feed", "model"]


def test_cli_initialization_status_export_and_repeat_revoke(tmp_path, monkeypatch):
    from moto import mock_aws

    from pjt03.adapters.dynamo import test_client as fixture_client
    from pjt03.common.clock import FixtureClock
    from pjt03.common.config import DailyLedger
    from pjt03.daily import __main__ as cli

    permit = grant(tmp_path)
    records = tmp_path / "records.json"
    records.write_text(json.dumps(RECORDS))
    prior = tmp_path / "prior.json"
    prior.write_text(json.dumps(dict(blocked=False, active=False, next_allowed_at=0, retry_at=0)))
    data = json.loads(permit.path.read_text())
    data.update(excluded_event_ids=exclusions(RECORDS, "candidate")["excluded_event_ids"])
    permit.path.write_text(json.dumps(data))
    out = tmp_path / "candidates.json"
    clock = FixtureClock(START)

    def invoke(command, *args):
        flags = [] if command == "revoke" else ["--policy", str(permit.path)]
        monkeypatch.setattr(sys, "argv", ["daily", command, "candidate", *flags, *map(str, args)])
        return main()

    with mock_aws():
        client = fixture_client()
        monkeypatch.setattr(cli, "test_client", lambda _: client)
        monkeypatch.setattr(DailyLedger, "fetch_enabled", False)
        monkeypatch.setattr(cli, "Clock", lambda: clock)
        monkeypatch.setattr(
            HttpsFeed, "get", lambda *a: issue(item(START, paper="2612.99999"), at=START)
        )
        assert invoke("init", "--records", records, "--prior", prior)["count"] == 2
        assert invoke("tick")["state"] == "COLLECTED"
        clock.advance(30)
        assert invoke("status")["coverage"]["slots"][0]["state"] == "OK"
        assert not invoke("export", "--out", out)["complete"]
        assert len(json.loads(out.read_text())["candidates"]) == 1
        expire = cli.expire

        def check_revoked_before_purge(store, now, *, revoke):
            assert revoke and store.get("SETUP", "READY")["revoked"] is True
            return expire(store, now, revoke=revoke)

        monkeypatch.setattr(cli, "expire", check_revoked_before_purge)
        assert invoke("revoke", "--confirm-delete")["removed_or_redacted"] == 1
        assert invoke("revoke", "--confirm-delete")["removed_or_redacted"] == 0
        with pytest.raises(Hold):
            invoke("tick")


@pytest.mark.parametrize(
    "edition,forecast,maximum", [("legacy", 163920, 1_206_272), ("six", 124489, 1_102_592)]
)
def test_low_ceiling_stops_before_selecting_149(job, monkeypatch, edition, forecast, maximum):
    monkeypatch.setattr("pjt03.daily.policy.NEW_ARTICLE_FORMAT", edition)
    args, calls, _, attrs = job
    store, clock, permit = args
    permit.path.write_text(json.dumps(dict(attrs, limit_micro_usd=110_000)))
    args = store, clock, read_permit(permit.path, "daily")
    initialized(args)
    monkeypatch.setattr(
        HttpsFeed,
        "get",
        lambda *a: issue(
            *(item(EVENING, paper=f"2702.{100 + n:05d}") for n in range(149)), at=EVENING
        ),
    )
    state = tick(*args)
    assert state["forecast_micro_usd"] == forecast and state["max_micro_usd"] == maximum
    assert state["reason"] == "BUDGET_BLOCKED" and calls == []


def test_local_transaction_rejects_revoked_grant(request, monkeypatch):
    from uuid import uuid4

    from pjt03.adapters.dynamo import Conflict, Store, create_fixture_table
    from pjt03.adapters.dynamo import test_client as fixture_client
    from pjt03.common.config import LOCAL_ENDPOINT, DailyLedger

    if not request.config.getoption("--dynamodb-local"):
        pytest.skip("requires DynamoDB Local")
    monkeypatch.setattr(DailyLedger, "fetch_enabled", False)
    client = fixture_client(LOCAL_ENDPOINT)
    store = Store(client, DailyLedger(), test_id=uuid4())
    create_fixture_table(client, store.table)
    try:
        config = dict(pk="SETUP", sk="READY", purpose="daily", grant=EVIDENCE)
        store.commit(config)
        store.commit(dict(pk="NEWS", sk="allowed"), active_grant=EVIDENCE)
        config.update(revoked=True)
        store.commit(config)
        with pytest.raises(Conflict):
            store.commit(dict(pk="NEWS", sk="blocked"), active_grant=EVIDENCE)
        assert store.get("NEWS", "allowed") and not store.get("NEWS", "blocked")
    finally:
        client.delete_table(TableName=store.table)
        client.close()
