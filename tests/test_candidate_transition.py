"""T01/T05/T11. Rehearse the operator commands and scheduled worker entirely in Moto."""

import json
from datetime import timedelta
from types import SimpleNamespace

import boto3
import pytest
from test_course_candidate import START
from test_course_candidate import handoff as handoff
from test_daily_harvest import issue, item
from test_report import _create_course_table, _mock_account_id
from test_report import _isolate_env as _isolate_env

from pjt03.adapters import models
from pjt03.adapters.dynamo import Store
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, FixtureClock
from pjt03.common.config import Hold, OperationsLedger, encoded
from pjt03.daily.scope import exclusions
from pjt03.entrypoints import candidate, candidate_admin, cleanup_materials, report
from pjt03.evaluation.sampling import sample_order


@pytest.fixture
def transition(handoff, tmp_path, monkeypatch):
    old, new, _, permit, _ = handoff
    account = _mock_account_id()
    clock = FixtureClock(candidate_admin.EARLIEST)
    monkeypatch.setattr(candidate_admin, "Clock", lambda: clock)
    monkeypatch.setattr(candidate, "Clock", lambda: clock)
    monkeypatch.setenv("AWS_REGION", candidate.REGION)
    monkeypatch.setenv("COURSE_ACCOUNT", account)
    monkeypatch.setenv("FETCH_ENABLED", "false")
    monkeypatch.delenv("CANDIDATE_GRANT", raising=False)
    monkeypatch.setattr(models, "send_once", lambda *a, **k: pytest.fail("model call"))
    context = SimpleNamespace(
        invoked_function_arn=f"arn:aws:lambda:{candidate.REGION}:{account}:function:{new.table}"
    )
    settings = OperationsLedger("early")
    _create_course_table(settings.table)
    Store(old.client, settings).commit(
        dict(pk="SETUP", sk="READY", purpose="early"),
        dict(pk="INBOX#cs.IR", sk="RUN#2026-12-16", status="DONE", paper_ids=["2612.00010"]),
    )
    manifest = str(tmp_path / "manifest.json")
    used = tmp_path / "used.json"
    used.write_bytes(
        encoded(
            dict(
                development=[dict(canonical_url="https://arxiv.org/abs/2611.12345")],
                seen=[dict(canonical_url="https://arxiv.org/abs/2612.00011")],
            )
        )
    )
    bundle = tmp_path / "records.json"
    report.generate_course_report(
        manifest_path=manifest,
        account_id=account,
        comparison_records=str(used),
        output_path=str(bundle),
        clock=clock,
    )
    records = json.loads(bundle.read_bytes())
    assert len(records["compare"]["groups"]) == 6
    assert {row["canonical_url"].split("/")[-1] for row in records["comparison"]} == {
        f"2612.{n:05d}" for n in range(12, 18)
    }
    assert len(records["development"]) == 2

    def admin(action, *args):
        policy = [] if action == "stop" else ["--policy", str(permit.path)]
        return candidate_admin.main(["--account-id", account, action, *policy, *args])

    init = ("init", "--manifest", manifest, "--records", str(bundle))
    scheduler = boto3.client("scheduler", region_name=candidate.REGION)
    scheduler.create_schedule_group(Name=cleanup_materials.SCHEDULE_GROUP)
    schedule = dict(
        GroupName=cleanup_materials.SCHEDULE_GROUP,
        Name=cleanup_materials.SCHEDULE_NAME,
        ScheduleExpression="cron(0,15,30,45 * * * ? *)",
        State="ENABLED",
        FlexibleTimeWindow={"Mode": "OFF"},
        Target=dict(
            Arn=f"arn:aws:lambda:us-east-1:{account}:function:fixture",
            RoleArn=f"arn:aws:iam::{account}:role/fixture",
        ),
    )
    scheduler.create_schedule(**schedule, EndDate=CANDIDATE_START + timedelta(days=1))
    with pytest.raises(cleanup_materials._OpError, match="SCHEDULE_NOT_STOPPED"):
        admin(*init)
    scheduler.update_schedule(**schedule, EndDate=CANDIDATE_START - timedelta(seconds=1))
    scheduler.close()
    # The permit created before importing cs.IR still matches the old bundle only.
    with pytest.raises(Hold, match="EXCLUSION_MISMATCH"):
        admin(*init)
    assert not new.get("SETUP", "READY")
    policy = json.loads(permit.path.read_bytes())
    policy["excluded_event_ids"] = exclusions(records, "candidate")["excluded_event_ids"]
    permit.path.write_bytes(encoded(policy))
    setup = admin(*init)
    assert setup["state"] == "INITIALIZED" and setup["count"] == 8

    def run(when):
        clock.at = when
        return candidate.handler({}, context)

    return run, admin, records, setup["grant"]


def test_disabled_unpermitted_and_revoked_worker(transition, monkeypatch):
    run, admin, _, grant = transition
    monkeypatch.setattr(HttpsFeed, "get", lambda *a: pytest.fail("unexpected RSS fetch"))
    assert run(START)["state"] == "DISABLED"
    monkeypatch.setenv("FETCH_ENABLED", "true")
    assert run(START)["reason"] == "PURPOSE_DENIED"
    monkeypatch.setenv("CANDIDATE_GRANT", grant)
    assert admin("stop") == {"state": "REVOKED"}
    assert run(START)["reason"] == "PERMISSION_CHANGED"


def test_schedule_with_missing_day_and_delayed_final_issue(transition, monkeypatch, tmp_path):
    run, admin, records, grant = transition
    monkeypatch.setenv("FETCH_ENABLED", "true")
    monkeypatch.setenv("CANDIDATE_GRANT", grant)
    calls = []

    def fixture_feed(*args):
        now = candidate.Clock().now()
        calls.append(now)
        if now == START:
            return issue(
                *(
                    item(now, paper=paper, version=2)
                    for paper in ("2611.12345", "2612.00010", "2612.00012")
                ),
                item(CANDIDATE_START - timedelta(seconds=1), paper="2612.77777"),
                item(CANDIDATE_START, paper="2612.88888"),
                at=now,
            )
        if now >= CANDIDATE_END:
            return issue(
                item(CANDIDATE_END - timedelta(seconds=1), paper="2701.88888"),
                item(CANDIDATE_END, paper="2701.99999"),
                at=now,
            )
        return issue(at=now)

    monkeypatch.setattr(HttpsFeed, "get", fixture_feed)
    for i in range(28):
        day = CANDIDATE_START + timedelta(days=i)
        assert run(day)["state"] == "IDLE"
        if i != 10:
            assert run(day + timedelta(hours=18))["state"] == "DONE"
    out = tmp_path / "candidates.json"

    def progress_only(expected):
        progress = admin("status")
        assert progress["coverage"]["slots"][-1]["state"] == expected
        assert "arxiv.org" not in json.dumps(progress)
        with pytest.raises(Hold, match="EXPORT_TOO_EARLY"):
            admin("export", "--out", str(out))
        assert not out.exists()

    progress_only("FUTURE")
    assert run(CANDIDATE_END + timedelta(minutes=45))["state"] == "DONE"
    assert run(candidate.CLOSE - timedelta(milliseconds=1))["state"] == "IDLE"
    progress_only("OK")
    assert run(candidate.CLOSE)["state"] == "IDLE"
    assert len(calls) == 28
    assert admin("export", "--out", str(out)) == {"candidates": 2, "complete": False}
    result = json.loads(out.read_bytes())
    assert result["excluded_count"] == 3
    assert [s["state"] for s in result["coverage"]["slots"]] == (
        ["OK"] + ["ZERO"] * 9 + ["MISSING"] + ["ZERO"] * 17 + ["OK"]
    )
    assert {r["version_id"] for r in result["candidates"]} == {"2612.88888v1", "2701.88888v1"}
    assert all(r["model_used"] is False for r in result["candidates"])
    ordered = sample_order(
        dict(result, compare=records["compare"], development=records["development"])
    )
    assert ordered["coverage"] == result["coverage"] and len(ordered["rows"]) == 2
