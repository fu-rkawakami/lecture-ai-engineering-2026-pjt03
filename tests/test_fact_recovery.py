"""Owner-initiated recovery of the December supplement, with no real model calls."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

import pytest
from test_early_operations import isolated as isolated
from test_fact_replay import invoke, recover, recovery, setup
from test_operations import env as env
from test_operations import mock_services

from pjt03.common.config import Hold
from pjt03.operations import fact_replay as replay
from pjt03.operations import worker
from pjt03.run_control.costs import Budget


class Interrupted(Exception):
    pass


def prepare(isolated, monkeypatch):
    desk, board, sources = setup(isolated)
    # Allow time for the full job timeout before the synthetic board expires.
    row = desk.store.get("DISCOVERY_BOARD", str(replay.DAY))
    row["expires_at"] += 1800
    desk.store.commit(row)
    (eid,) = replay.install(desk, board, sources[:1])
    return eid, mock_services(isolated, monkeypatch)


def interrupt_after_cache(isolated, monkeypatch, eid, last):
    store, _ = isolated
    commit = store.commit
    original = list(store.query("CACHE", ""))

    def interrupted(*rows, **kwargs):
        commit(*rows, **kwargs)
        if any(row["pk"] == "CACHE" and "text" in row for row in rows):
            if len(list(store.query("CACHE", ""))) == len(original) + last:
                raise Interrupted

    with monkeypatch.context() as context:
        context.setattr(store, "commit", interrupted)
        with pytest.raises(Interrupted):
            invoke(isolated, eid, "select_reviewed_facts" if last == 1 else "replay_reviewed_facts")


@pytest.mark.parametrize("selection", [True, False])
def test_restore_only_after_job_timeout(isolated, monkeypatch, selection):
    store, clock = isolated
    eid, calls = prepare(isolated, monkeypatch)
    if not selection:
        invoke(isolated, eid)
    interrupt_after_cache(isolated, monkeypatch, eid, 1 if selection else 3)
    job = store.get(replay.PK, replay.PREFIX + eid)
    assert job["state"] == ("SELECTING" if selection else "STARTED")
    assert invoke(isolated, eid)["state"] == "ALREADY_CLAIMED"
    assert invoke(isolated, eid, "replay_reviewed_facts")["state"] == "ALREADY_CLAIMED"
    attempts = list(store.query(replay.PROBE, "TRY#"))
    calls.clear()
    clock.advance(720)
    assert recover(isolated, eid, "restore")["state"] == "ALREADY_CLAIMED"
    clock.advance(60)
    assert recover(isolated, eid, "resume")["state"] == "ALREADY_CLAIMED"
    assert recover(isolated, eid, "restore")["state"] == ("SELECTED" if selection else "READY")
    assert list(store.query(replay.PROBE, "TRY#")) == attempts
    assert not calls


def test_cache_restore_does_not_buy_missing_quiz(isolated, monkeypatch):
    _, clock = isolated
    eid, calls = prepare(isolated, monkeypatch)
    invoke(isolated, eid)
    interrupt_after_cache(isolated, monkeypatch, eid, 2)
    clock.advance(780)
    assert recover(isolated, eid, "restore") == dict(state="STOPPED", reason="RESUME_REQUIRED")
    assert calls == ["select", "article", "check"]
    assert recover(isolated, eid, "resume")["state"] == "READY"
    assert calls == ["select", "article", "check", "question"]


@pytest.mark.parametrize("failure", ["unknown", "reserved", "expired", "simulated", "tampered"])
def test_unproven_selection_never_sends(isolated, monkeypatch, failure):
    store, clock = isolated
    eid, calls = prepare(isolated, monkeypatch)
    if failure in ("reserved", "unknown"):
        settle = Budget.settle

        def interrupted(self, ticket, now, *args, **kwargs):
            if failure == "unknown":
                settle(self, ticket, now, "UNKNOWN")
            raise Interrupted

        with monkeypatch.context() as context:
            context.setattr(Budget, "settle", interrupted)
            with pytest.raises(Interrupted):
                invoke(isolated, eid)
        clock.advance(780)
        with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
            recover(isolated, eid, "restore")
    else:
        interrupt_after_cache(isolated, monkeypatch, eid, 1)
        (attempt,) = store.query(replay.PROBE, "TRY#")
        cache = store.get("CACHE", attempt["request_hash"])
        if failure == "expired":
            cache["expires_at"] = int(clock.now().timestamp()) + 780
        elif failure == "tampered":
            cache["text"] += " "
        else:
            attempt["simulated"] = True
        store.commit(attempt, cache)
        clock.advance(780)
        assert recover(isolated, eid, "restore")["state"] == "STOPPED"
    assert recover(isolated, eid, "resume")["state"] == "ALREADY_CLAIMED"
    assert calls == ["select"]
    assert not store.get("NEWS", eid)


@pytest.mark.parametrize("selection", [True, False])
def test_expired_unsent_can_restart(isolated, monkeypatch, selection):
    store, clock = isolated
    eid, calls = prepare(isolated, monkeypatch)
    if not selection:
        invoke(isolated, eid)

    def interrupted(*args, **kwargs):
        raise Interrupted

    with monkeypatch.context() as context:
        context.setattr(Budget, "reserve", interrupted)
        with pytest.raises(Interrupted):
            invoke(isolated, eid, "select_reviewed_facts" if selection else "replay_reviewed_facts")
    assert len(list(store.query(replay.PROBE, "TRY#"))) == (0 if selection else 1)
    assert recover(isolated, eid, "resume")["state"] == "ALREADY_CLAIMED"
    clock.advance(780)
    assert recover(isolated, eid, "resume")["state"] == ("SELECTED" if selection else "READY")
    assert calls == (["select"] if selection else ["select", "article", "check", "question"])


def stop_selection(isolated, monkeypatch, eid):
    def blocked(*args, **kwargs):
        raise Hold("BUDGET_BLOCKED")

    with monkeypatch.context() as context:
        context.setattr(Budget, "reserve", blocked)
        assert invoke(isolated, eid) == dict(state="STOPPED", reason="BUDGET_BLOCKED")
    assert invoke(isolated, eid)["state"] == "ALREADY_CLAIMED"


def test_recovery_request_is_bound_to_edition_revision_operation_and_kind(isolated, monkeypatch):
    store, _ = isolated
    eid, calls = prepare(isolated, monkeypatch)
    stop_selection(isolated, monkeypatch, eid)
    payload = recovery(isolated, eid, "resume")
    for changes in (
        dict(edition="2026-12-24"),
        dict(recovery_kind="retry"),
        dict(target_revision=True),
        dict(operation_id=""),
    ):
        with pytest.raises(Hold, match="INVALID_PERMISSION"):
            worker.execute(*isolated, payload | changes, lane="job")
    for missing in payload:
        with pytest.raises(ValueError):
            worker.execute(
                *isolated, {k: v for k, v in payload.items() if k != missing}, lane="job"
            )
    for changes in (dict(target_revision=1), dict(recovery_kind="targeted")):
        assert (
            worker.execute(*isolated, payload | changes, lane="job")["state"] == "ALREADY_CLAIMED"
        )
    assert not calls

    # A second budget stop consumes the operation ID, even against a newer job revision.
    def blocked(*args, **kwargs):
        raise Hold("BUDGET_BLOCKED")

    with monkeypatch.context() as context:
        context.setattr(Budget, "reserve", blocked)
        assert worker.execute(*isolated, payload, lane="job")["state"] == "STOPPED"
    current = recovery(isolated, eid, "resume")
    stale_id = dict(current, operation_id=payload["operation_id"])
    assert worker.execute(*isolated, stale_id, lane="job")["state"] == "ALREADY_CLAIMED"
    assert worker.execute(*isolated, payload, lane="job")["state"] == "ALREADY_CLAIMED"
    assert not calls
    assert recover(isolated, eid, "resume")["state"] == "SELECTED"
    assert calls == ["select"]
    assert len(list(store.query("CACHE", "FACT_RECOVERY#"))) == 2


@pytest.mark.parametrize("same_id", [True, False])
def test_two_recoveries_racing_one_revision_reserve_once(isolated, monkeypatch, same_id):
    store, _ = isolated
    eid, calls = prepare(isolated, monkeypatch)
    stop_selection(isolated, monkeypatch, eid)
    first = recovery(isolated, eid, "resume")
    second = first if same_id else dict(first, operation_id="different-operation")
    commit = store.commit
    barrier = Barrier(2, timeout=10)
    lock = Lock()

    def concurrent(*rows, **kwargs):
        if any(row.get("state") == "SELECTING" for row in rows):
            barrier.wait()
        # Moto emulates one DynamoDB transaction at a time.
        with lock:
            commit(*rows, **kwargs)

    monkeypatch.setattr(store, "commit", concurrent)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(worker.execute, *isolated, op, lane="job") for op in (first, second)]
        assert sorted(r.result()["state"] for r in results) == ["ALREADY_CLAIMED", "SELECTED"]
    assert calls == ["select"]
    assert len(list(store.query("CACHE", "FACT_RECOVERY#"))) == 1
    assert len(list(store.query(replay.PROBE, "TRY#"))) == 1


def test_resume_checks_prior_paid_selection_before_new_reservation(isolated, monkeypatch):
    store, clock = isolated
    eid, calls = prepare(isolated, monkeypatch)
    assert invoke(isolated, eid)["state"] == "SELECTED"

    def interrupted(*args, **kwargs):
        raise Interrupted

    with monkeypatch.context() as context:
        context.setattr(Budget, "reserve", interrupted)
        with pytest.raises(Interrupted):
            invoke(isolated, eid, "replay_reviewed_facts")
    job = store.get(replay.PK, replay.PREFIX + eid)
    job["selection"]["reason"] = "別の選定理由"
    store.commit(job)
    clock.advance(780)
    assert recover(isolated, eid, "resume") == dict(state="STOPPED", reason="REVISION_MISMATCH")
    assert calls == ["select"]
    assert len(list(store.query(replay.PROBE, "TRY#"))) == 1


@pytest.mark.parametrize("stage", ["article", "check"])
def test_restore_settled_truncation_without_sending(isolated, monkeypatch, stage):
    from pjt03.adapters import models
    from pjt03.run_control.costs import Usage

    store, clock = isolated
    desk, board, sources = setup(isolated)
    row = store.get("DISCOVERY_BOARD", str(replay.DAY))
    row["expires_at"] += 1800
    store.commit(row)
    (eid,) = replay.install(desk, board, sources[:1], development=False)
    calls = mock_services(isolated, monkeypatch)
    invoke(isolated, eid)
    original, settle = models.decode_reply, Budget.settle
    cap = 16384 if stage == "article" else 8192

    def stop(self, *args, **kwargs):
        result = settle(self, *args, **kwargs)
        if calls[-1] == stage:
            raise Interrupted
        return result

    def truncated(*args):
        if calls[-1] == stage:
            return None, Usage(123, 0, cap, 0, 0)
        return original(*args)

    with monkeypatch.context() as m:
        m.setattr(models, "decode_reply", truncated)
        m.setattr(Budget, "settle", stop)
        with pytest.raises(Interrupted):
            invoke(isolated, eid, "replay_reviewed_facts")
    clock.advance(780)
    before = calls.copy()
    assert recover(isolated, eid, "restore") == dict(state="HELD", reason="INVALID_OUTPUT")
    assert calls == before
    assert not store.get("NEWS", eid)
    assert recover(isolated, eid, "extend_" + stage)["state"] == "READY"
    assert calls.count(stage) == 2


@pytest.mark.parametrize("denial", [False, True])
def test_known_quiz_failure_keeps_checked_article(isolated, monkeypatch, denial):
    from pjt03.adapters import models
    from pjt03.evaluation.replay_receipts import verified_funnel
    from pjt03.run_control.costs import Usage

    desk, board, sources = setup(isolated)
    (eid,) = replay.install(desk, board, sources[:1])
    calls = mock_services(isolated, monkeypatch)
    original, send = models.decode_reply, models.send_once

    def reply(*args, **kwargs):
        response = send(*args, **kwargs)
        if denial and calls[-1] == "question":
            return models.WireReply(402, {})
        return response

    def decode(*args):
        if args[1].status != 200:
            return None, None
        if calls[-1] == "question" and not denial:
            return None, Usage(500, 0, 8192, 0, 0)
        return original(*args)

    monkeypatch.setattr(models, "send_once", reply)
    monkeypatch.setattr(models, "decode_reply", decode)
    invoke(isolated, eid)
    assert invoke(isolated, eid, "replay_reviewed_facts")["state"] == "READY"
    row = desk.store.get("NEWS", eid)
    assert row["question_issue"] == ("BILLING_BLOCKED" if denial else "QUESTION_OUTPUT_LIMIT")
    assert not row["item"]["question"]
    assert verified_funnel(desk, desk.admin())["ready"] == 1
    assert calls == ["select", "article", "check", "question"]


@pytest.mark.parametrize("day", ["2026-12-22", "2026-12-23"])
def test_preflight_legacy_selection_before_generation(isolated, monkeypatch, day):
    from pjt03.adapters.dynamo import pack
    from pjt03.evaluation.replay_receipts import verified_funnel

    desk, board, sources = setup(isolated)
    (eid,) = replay.install(desk, board, sources[:1], development=False)
    calls = mock_services(isolated, monkeypatch)
    assert invoke(isolated, eid)["state"] == "SELECTED"
    store = desk.store
    (a,) = store.query(replay.PROBE, "TRY#")
    a.update(pk=store.partition(a["pk"]), development=True, cost_day=day)
    store.client.put_item(TableName=store.table, Item=pack(a))
    if day == "2026-12-23":
        with pytest.raises(Hold, match="RECOVERY_UNAVAILABLE"):
            invoke(isolated, eid, "replay_reviewed_facts")
        assert calls == ["select"]
        assert store.get("CACHE", replay.PREFIX + eid)["state"] == "SELECTED"
        return
    assert invoke(isolated, eid, "replay_reviewed_facts")["state"] == "READY"
    assert verified_funnel(desk, desk.admin(), split_selection=True)["ready"] == 1
