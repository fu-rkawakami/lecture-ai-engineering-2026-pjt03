"""T01, T05, T11. Course-shaped tables in Moto only. Dates, RSS and policies are synthetic."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from botocore.exceptions import ReadTimeoutError
from moto import mock_aws
from test_daily_harvest import issue, item
from test_report import (
    _commit_done_slot,
    _course_store,
    _create_course_table,
    _make_item,
    _write_manifest,
)

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.collection.report import build_observation_report
from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, OBSERVE_START, FixtureClock, millis
from pjt03.common.config import ConfigError, Hold, encoded
from pjt03.daily.export import candidate_input
from pjt03.daily.inbox import PK
from pjt03.daily.policy import read_permit
from pjt03.daily.recovery import resolve
from pjt03.daily.scope import exclusions, renew
from pjt03.editorial.paper_pilot import TERMS
from pjt03.entrypoints import candidate as app
from pjt03.entrypoints.candidate_admin import EARLIEST, initialize
from pjt03.evaluation.observed import comparison_bundle

START = CANDIDATE_START.replace(hour=18)


@pytest.fixture
def handoff(tmp_path):
    with mock_aws():
        _create_course_table()
        old = _course_store()
        new = Store(old.client, app.SETTINGS)
        old.client.create_table(
            TableName=new.table,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[dict(AttributeName=k, AttributeType="S") for k in ("pk", "sk")],
            KeySchema=[
                dict(AttributeName="pk", KeyType="HASH"),
                dict(AttributeName="sk", KeyType="RANGE"),
            ],
        )
        source, _ = _write_manifest(tmp_path / "manifest.json")
        for n in range(8):
            at = OBSERVE_START + timedelta(days=n, hours=18)
            _commit_done_slot(
                old, source.source_id, at, [_make_item(f"2612.{10 + n:05d}", "Fictional", at)]
            )
        old.commit(
            dict(
                pk="SRC#" + source.source_id,
                sk="STATE",
                blocked=False,
                next_allowed_at=millis(START),
            )
        )
        status = build_observation_report(old, source, OBSERVE_START, EARLIEST, probe_wait=0)
        used = dict(development=[dict(canonical_url="https://arxiv.org/abs/2611.12345")], seen=[])
        records = comparison_bundle(old, source, status, used, EARLIEST)
        path = tmp_path / "permit.json"
        path.write_bytes(
            encoded(
                dict(
                    purpose="candidate",
                    policy_id="fixture",
                    basis=TERMS,
                    source="arxiv_cs_cl",
                    fetch=True,
                    metadata=True,
                    extended=False,
                    expires_at=(CANDIDATE_END + timedelta(days=2)).isoformat(),
                    excluded_event_ids=exclusions(records, "candidate")["excluded_event_ids"],
                )
            )
        )
        yield old, new, source, read_permit(path, "candidate"), records


def test_handoff_through_close(handoff, monkeypatch):
    old, new, source, permit, records = handoff
    assert initialize(*handoff, EARLIEST)["count"] == 7
    assert new.get(PK, "STATE")["next_allowed_at"] == millis(START)
    with pytest.raises(Conflict):
        initialize(*handoff, EARLIEST)
    assert len(records["compare"]["groups"]) == 6
    used = records["comparison"][0]["canonical_url"].split("/")[-1]
    requests = []
    clock = FixtureClock(START)

    def get(*args):
        now = clock.now()
        at = now - timedelta(minutes=1)
        requests.append(at)
        return issue(
            item(at, paper=used, version=2),
            item(at, paper="2611.12345", version=2),
            item(at, paper=f"2612.{300 + len(requests):05d}"),
            at=now,
        )

    monkeypatch.setattr(HttpsFeed, "get", get)
    for t in [START + timedelta(days=i) for i in range(28)] + [CANDIDATE_END]:
        clock.at = t
        assert app.collect_once(new, permit.grant, clock)["received"] == 3
        clock.advance(900)
        assert app.collect_once(new, permit.grant, clock)["state"] == "DONE"
    data = candidate_input(new, permit, clock.now())
    assert len(requests) == 29 and data["coverage"]["complete"]
    assert data["excluded_count"] == 2 and len(data["candidates"]) == 29
    assert all("facts" not in r for p in new.query(PK, "ITEM#") for r in p["items"])
    assert not new.get("SRC#" + source.source_id, "STATE")
    assert not old.get(PK, "STATE")
    clock.at = app.CLOSE
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        app.collect_once(new, permit.grant, clock)


def test_handoff_denies_early_unsealed_and_unfinished(handoff):
    old, new, source, permit, records = handoff
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        initialize(*handoff, EARLIEST - timedelta(milliseconds=1))
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        initialize(old, new, source, permit, {}, EARLIEST)
    original = records["comparison"]
    records["comparison"] = []
    with pytest.raises(Hold, match="EXCLUSION_MISMATCH"):
        initialize(*handoff, EARLIEST)
    records["comparison"] = original
    row = old.get("SRC#" + source.source_id, "STATE")
    for flag in (dict(blocked=True), dict(blocked=False, active_slot="still-running")):
        row.update(flag)
        old.commit(row)
        with pytest.raises(Hold, match="SOURCE_NOT_READY"):
            initialize(*handoff, EARLIEST)
    assert not new.get("SETUP", "READY")


def test_network_rule_error_blocks_before_another_attempt(handoff, monkeypatch):
    _, new, _, permit, _ = handoff
    initialize(*handoff, EARLIEST)

    def denied(*args):
        raise ConfigError("NON_PUBLIC")

    monkeypatch.setattr(HttpsFeed, "get", denied)
    with pytest.raises(Hold, match="FETCH_CONFIG_ERROR"):
        app.collect_once(new, permit.grant, FixtureClock(START))
    state = new.get(PK, "STATE")
    assert state["blocked"] and not state["active"]
    receipt = dict(action="resume", target="source", revision=state["revision"], evidence="c" * 64)
    later = START + timedelta(minutes=15)
    for bad in (dict(receipt, target="openai"), dict(receipt, revision=0)):
        with pytest.raises(Hold):
            resolve(new, later, bad, course_grant=permit.grant)
    with pytest.raises(Hold, match="UNSAFE_WINDOW"):
        resolve(new, START, receipt, course_grant=permit.grant)
    assert resolve(new, later, receipt, course_grant=permit.grant)["state"] == "RESOLVED"
    assert not new.get(PK, "STATE")["blocked"]
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        renew(new, permit.grant, permit, handoff[-1], later)


@pytest.mark.parametrize(
    ("when", "reason"),
    [
        (2, "TEMPORARY_FAILURE"),
        (3, "STORE_UNAVAILABLE"),
        (4, "STORE_UNAVAILABLE"),
        ("cutoff", "WINDOW_CLOSED"),
    ],
)
def test_permission_read_failure_does_not_stop_following_days(handoff, monkeypatch, when, reason):
    _, new, _, permit, _ = handoff
    initialize(*handoff, EARLIEST)
    clock = FixtureClock(START)
    calls = []
    real = app.active
    checks = 0

    def flaky(*args):
        nonlocal checks
        checks += 1
        if checks == when:
            raise ReadTimeoutError(endpoint_url="https://fixture.invalid")
        return real(*args)

    def get(*args):
        t = clock.now()
        calls.append(t)
        if when == "cutoff" and len(calls) == 1:
            clock.at = START + timedelta(hours=6)
        return issue(item(t), at=t)

    monkeypatch.setattr(HttpsFeed, "get", get)
    monkeypatch.setattr(app, "active", flaky)
    with pytest.raises(Hold, match=reason):
        app.collect_once(new, permit.grant, clock)
    assert not new.get(PK, "STATE").get("blocked") and not list(new.query(PK, "ITEM#"))
    assert len(calls) == (0 if when == 2 else 1)
    clock.at = START + timedelta(minutes=15)
    if when == 2:
        assert app.collect_once(new, permit.grant, clock)["state"] == "DONE"
    else:
        with pytest.raises(Hold):
            app.collect_once(new, permit.grant, clock)
    assert len(calls) == 1
    clock.at = START + timedelta(days=1)
    assert app.collect_once(new, permit.grant, clock)["state"] == "DONE"


@pytest.mark.parametrize("failure", ["page", "final", "committed", "outage", "receipt"])
def test_database_write_failure_after_response(handoff, monkeypatch, failure):
    _, new, _, permit, _ = handoff
    initialize(*handoff, EARLIEST)
    clock = FixtureClock(START)
    calls = []

    def get(*args):
        at = clock.now()
        calls.append(at)
        return issue(item(at), at=at)

    monkeypatch.setattr(HttpsFeed, "get", get)
    original = new.commit
    dropped = False

    def intercept(*rows, **kwargs):
        nonlocal dropped
        page = any(r["sk"].startswith("ITEM#") for r in rows)
        final = rows[0].get("status") == "DONE"
        receipt = any(r.get("status") == "RECEIVED" for r in rows)
        if (
            (
                not dropped
                and (
                    failure in ("page", "outage")
                    and page
                    or failure in ("final", "committed")
                    and final
                    or failure == "receipt"
                    and receipt
                )
            )
            or dropped
            and failure == "outage"
        ):
            dropped = True
            if failure == "committed":
                original(*rows, **kwargs)
            raise ReadTimeoutError(endpoint_url="https://fixture.invalid")
        original(*rows, **kwargs)

    monkeypatch.setattr(new, "commit", intercept)
    if failure == "committed":
        assert app.collect_once(new, permit.grant, clock)["state"] == "DONE"
    else:
        with pytest.raises((ReadTimeoutError, Hold)):
            app.collect_once(new, permit.grant, clock)
    assert dropped
    monkeypatch.setattr(new, "commit", original)
    clock.advance(900)
    if failure == "committed":
        assert app.collect_once(new, permit.grant, clock)["state"] == "DONE"
    else:
        with pytest.raises(Hold):
            app.collect_once(new, permit.grant, clock)
        assert candidate_input(new, permit, clock.now())["candidates"] == []
    assert len(calls) == 1
    if failure == "receipt":
        assert new.get(PK, "STATE")["blocked_reason"] == "OUTCOME_UNKNOWN"
        return
    clock.at = START + timedelta(days=1)
    assert app.collect_once(new, permit.grant, clock)["state"] == "DONE"
    assert len(calls) == 2


def test_stop_while_fetching_never_writes_metadata(handoff, monkeypatch):
    _, new, _, permit, _ = handoff
    initialize(*handoff, EARLIEST)

    def revoke(*args):
        new.commit(dict(new.get("SETUP", "READY"), revoked=True))
        return issue(item(START), at=START)

    monkeypatch.setattr(HttpsFeed, "get", revoke)
    clock = FixtureClock(START)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        app.collect_once(new, "0" * 64, clock)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        app.collect_once(new, permit.grant, clock)
    assert not list(new.query(PK, "ITEM#"))


def test_disabled_early_or_untrusted_event_has_no_client(monkeypatch, capsys):
    monkeypatch.setattr(app.boto3, "client", lambda *a, **k: pytest.fail("No AWS"))
    monkeypatch.setenv("COURSE_ACCOUNT", "0" * 12)
    monkeypatch.setenv("AWS_REGION", app.REGION)
    monkeypatch.setenv("FETCH_ENABLED", "false")
    monkeypatch.setattr(app, "Clock", lambda: FixtureClock(EARLIEST))
    context = SimpleNamespace(
        invoked_function_arn=f"arn:aws:lambda:us-east-1:{'0' * 12}:function:{app.SETTINGS.table}"
    )
    assert app.handler({}, context)["state"] == "DISABLED"
    monkeypatch.setenv("FETCH_ENABLED", "true")
    assert app.handler({}, context)["state"] == "IDLE"
    assert app.handler({"override": "private"}, context)["reason"] == "PURPOSE_DENIED"
    assert "private" not in capsys.readouterr().out
