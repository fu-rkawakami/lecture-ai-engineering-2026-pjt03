from dataclasses import replace
from datetime import datetime

import pytest

from pjt03.adapters.feed_http import Reply
from pjt03.common.clock import JST


@pytest.mark.parametrize("change", ["code_rev", "source_hash", "config_hash", "dependency_hash"])
@pytest.mark.parametrize("waiting", [True, False], ids=["waiting", "ready"])
def test_expired_pre_request_slot_does_not_block_new_revision(make_run, xml, change, waiting):
    r = make_run(
        *([Reply(503)] if waiting else []),
        Reply(200, xml),
        at=datetime(2026, 12, 29, tzinfo=JST),
        hours=(0, 6, 12, 18),
    )
    if not waiting:
        r.collector.remaining_s = lambda: 130
    old = r.tick()
    assert old.status == ("WAITING" if waiting else "READY")
    r.collector.remaining_s = None
    if change == "source_hash":
        r.source = replace(r.source, reviewed_on="2026-12-20")
    else:
        setattr(r.collector, change, "new")
    assert r.tick(900).reason == "REVISION_MISMATCH"
    latest = r.tick(21600 - 900)
    assert latest.status == "DONE" and latest.slot_id != old.slot_id
    assert r.record(old.slot_id)["status"] == "MISSED"
    assert r.record(old.slot_id)["attempt_no"] == int(waiting)
    assert len(r.transport.requests) == 1 + int(waiting)
    assert not r.state().get("active_slot")


@pytest.mark.parametrize("stage", ["CALLING", "STAGED"])
def test_partial_input_needs_review_even_after_expiry(make_run, monkeypatch, stage):
    from pjt03.adapters.dynamo import Conflict
    from pjt03.collection import persistence
    from pjt03.run_control import job

    r = make_run()

    def stop(*args):
        raise RuntimeError()

    with monkeypatch.context() as m:
        if stage == "CALLING":
            m.setattr(r.transport, "get", stop)
        else:
            m.setattr(persistence, "_write_one", stop)
        with pytest.raises(RuntimeError):
            r.tick()
    slot = r.state()["active_slot"]
    r.collector.code_rev = "new"
    assert r.tick(1).reason == "LEASE_BUSY"

    def close(evidence):
        return job.close_expired(
            r.store, r.clock, "fixture", slot, reason="RECOVERY_UNAVAILABLE", evidence_id=evidence
        )

    with pytest.raises(Conflict):
        close("review-01")
    assert r.tick(86400).reason == "REVISION_MISMATCH"
    assert r.record(slot)["status"] == stage
    with pytest.raises(ValueError):
        close(" ")
    assert close("review-01")
    assert not close("review-01")
    assert "active_slot" not in r.state()
    assert r.record(slot)["closed_from"] == stage and r.record(slot)["evidence_id"] == "review-01"
    assert r.store.get("SRC#fixture", "GAP#" + slot)["status"] == "OPEN"
    trial = r.store.get("JOB#fixture#" + slot, "TRY#1")
    assert trial["status"] == ("UNKNOWN" if stage == "CALLING" else "SETTLED")
    assert len(r.transport.requests) == int(stage == "STAGED")


def test_redacted_diagnostics(make_run, monkeypatch, caplog):
    import json

    from pjt03.entrypoints.collect import dispatch

    r = make_run()

    def fail(*args):
        raise RuntimeError("DO_NOT_SHOW_THIS")

    monkeypatch.setattr(r.transport, "get", fail)
    out = dispatch({"scheduled_at": r.clock.now().isoformat()}, r.collector, (r.source,))
    assert out["results"][0]["reason"] == "UNEXPECTED"
    item = json.loads(caplog.records[-1].getMessage())
    assert set(item) == {"reason", "error_type", "module", "function", "line"}
    assert item["module"] == "pjt03.collection.collector" and item["function"] == "_process"
    assert item["error_type"] == "RuntimeError" and item["line"] > 0
    assert "DO_NOT_SHOW_THIS" not in caplog.text and caplog.records[-1].exc_info is None


def test_concurrent_claims_have_one_winner(make_run, request, monkeypatch):
    """Issue the same two conditional transactions after both have read the state."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    if not request.config.getoption("--dynamodb-local"):
        pytest.skip("requires DynamoDB Local conditional transactions")
    r = make_run()
    start = r.clock.now()
    barrier = Barrier(2)
    commit = r.store.commit

    def concurrent(*rows, guard=None):
        if guard is None and rows[0]["sk"].startswith("RUN#"):
            barrier.wait(timeout=10)
        return commit(*rows, guard=guard)

    monkeypatch.setattr(r.store, "commit", concurrent)
    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(r.collector.collect, r.source, start) for _ in range(2)]
        results = [f.result(timeout=15) for f in futures]
    assert sorted(s.reason for s in results) == ["OK", "STORE_CONFLICT"]
    assert len(r.transport.requests) == 1
    assert r.record(results[0].slot_id)["attempt_no"] == 1
