"""Focused regression tests for #171 (post-pin editor IAM & legacy ID reuse) and #172 (underflow).

Covers:
1. #171 cross-audit L-3: post-pin ``manual_job`` (``editor``) happy path stays strictly inside
   PR #197 / #207 ``editor`` IAM bounds (``READ#<id>#owner#STOP`` ``GetItem`` only; no
   ``READ#...#ISSUE`` / ``NEWS`` access; no ``MANUAL#SETUP`` writes; writes only to
   ``PROBE_DAY#YYYY-MM-DD`` and allowed ``SIM#<id>#*`` partitions).
2. #171 Stage 3b-2 L-3:
   - Paired control test for ``reapproval.propose`` proving identical approved row returns a valid
     offer when NOT a legacy ID and returns ``None`` when matched to a legacy ID.
   - Nightly intake (``jobs._night``) and refill (``followup.follow_up``) skip/reject candidates
     whose IDs match ``CURRENT.legacy_issues`` before any selection/generation/republication.
3. #172 r2 optional finding 1:
   - ``costs.Budget.settle`` and ``discovery.search.Search._settle`` reservation-balance underflow
     guard for both (a) total ``reserved_micro_usd`` short alone and (b) per-provider
     ``providers[name]["reserved"]`` short alone -> ``Hold("BUDGET_BLOCKED")`` with zero DynamoDB
     writes.

Runs entirely on in-memory moto stores (no DynamoDB Local on port 8000, 100% fictional data).
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from manual_case import RUN, current, pin
from test_approval_target import DUE_DAY, NEXT_DAY, A, B, decide, desk, move, prepare, publish
from test_early_operations import isolated as isolated
from test_ledger_pin import table
from test_manual_job import (
    TOKEN,
    FakeContext,
    _mock_secret,
    _prepare_run,
    _script_six_transport,
    _seed_send_row,
)
from test_operations import env as env
from test_pin_legacy_import import C, _add_article

from pjt03.adapters.dynamo import unpack
from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold, digest
from pjt03.daily import early, followup, jobs, reapproval
from pjt03.daily.desk import minute
from pjt03.daily.read_model import is_legacy_article_id, read_pk
from pjt03.discovery.search import QUERIES, Search, SearchPolicy
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.operations import discovery, manual_job, shared_io, shared_run
from pjt03.operations.owner_window import CURRENT
from pjt03.run_control.costs import LUNA, Budget, Usage
from pjt03.run_control.model_policy import Decision

_PROBE_DAY_RE = re.compile(r"^PROBE_DAY#\d{4}-\d{2}-\d{2}$")
_EDITOR_WRITE_SUFFIXES = (
    "NIGHT",
    "PROBE_PENDING",
    "PROBE_STOP",
    "CACHE",
    "NEWS",
    "REVIEW",
    "QA_HOLD",
    "DISCOVERY_BOARD",
)
_USAGE_SMALL = Usage(inputs=100, visible=50, thinking=50, cache_read=0, cache_write=0)


@contextmanager
def _capture_ddb_calls(client):
    """Record every DynamoDB operation and touched partition key emitted by boto3."""
    ops: list[tuple[str, str, str]] = []

    def on_params(params, model, **kwargs):
        op = model.name
        if op == "GetItem":
            key = unpack(params["Key"])
            ops.append(("GetItem", key["pk"], key["sk"]))
        elif op == "Query":
            vals = unpack(params.get("ExpressionAttributeValues", {}))
            ops.append(("Query", vals.get(":pk", ""), vals.get(":prefix", "")))
        elif op == "TransactWriteItems":
            for item in params["TransactItems"]:
                ((kind, part),) = item.items()
                row = unpack(part.get("Key") or part["Item"])
                ops.append((f"Transact:{kind}", row["pk"], row["sk"]))
        else:
            key = unpack(params.get("Key") or params.get("Item") or {})
            ops.append((op, key.get("pk", ""), key.get("sk", "")))

    uid = "capture-ddb-calls-171-172"
    client.meta.events.register_first("provide-client-params.dynamodb.*", on_params, unique_id=uid)
    try:
        yield ops
    finally:
        client.meta.events.unregister("provide-client-params.dynamodb.*", unique_id=uid)


def _is_editor_write_pk(pk: str, run_id: str) -> bool:
    if _PROBE_DAY_RE.fullmatch(pk):
        return True
    prefix = f"SIM#{run_id}#"
    if not pk.startswith(prefix):
        return False
    suffix = pk.removeprefix(prefix)
    return suffix in _EDITOR_WRITE_SUFFIXES or suffix.startswith("PROBE#")


# ---------------------------------------------------------------------------
# 1. #171 Cross-audit L-3: post-pin editor happy path & IAM scope regression
# ---------------------------------------------------------------------------


def test_post_pin_editor_happy_path_stays_within_iam_bounds(isolated, monkeypatch):
    base, clock = isolated
    run = _prepare_run(isolated, monkeypatch)
    # Pin ledger (sets EDITORIAL_LEDGER_ID=RUN and runs shared_run.pin).
    pinned_run = pin(isolated, monkeypatch, run)
    assert pinned_run.target == dict(ledger=RUN, run=RUN, readers="owner")

    # Seed MANUAL#SETUP/SEND aligned with post-pin marker & owner_setup revisions.
    _seed_send_row(base, pinned_run)
    sm = _mock_secret(monkeypatch)
    calls, sent = _script_six_transport(isolated, monkeypatch, pinned_run)

    with _capture_ddb_calls(base.client) as ops:
        res = manual_job.execute(base, clock, {"token": TOKEN}, FakeContext())

    assert res["state"] in ("DONE", "PARTIAL")
    assert set(res) == {"state", "reason"}
    assert [c for c in calls if c != "rss"] == ["select", "article", "check"]
    assert len(sent) == 3
    sm.get_secret_value.assert_called_once()

    store, _, _ = shared_run.session(current(isolated))
    (draft,) = store.query("NEWS", "")
    assert draft["state"] == "READY"
    cost_day = str(clock.now().astimezone(JST).date())
    total = store.get("PROBE_DAY#" + cost_day, "TOTAL")
    assert total["spent_micro_usd"] > 0 and total["reserved_micro_usd"] == 0

    # Verify every single DynamoDB call stays strictly inside PR #197 / #207 editor IAM policy.
    sim_prefix = f"SIM#{RUN}#"
    owner_stop_pk = read_pk(RUN, "STOP")
    owner_issue_pk = read_pk(RUN, "ISSUE")
    owner_news_pk = read_pk(RUN, "NEWS")

    assert ops, "expected DynamoDB calls during manual_job.execute"
    stop_gets = [entry for entry in ops if entry[0] == "GetItem" and entry[1] == owner_stop_pk]
    assert stop_gets, "expected at least one GetItem to READ#<id>#owner#STOP on pinned ledger"

    for op, pk, _sk in ops:
        # Editor must never access READ#...#ISSUE or READ#...#NEWS by any action.
        assert pk not in (owner_issue_pk, owner_news_pk), f"forbidden read-model access: {op} {pk}"
        if op == "GetItem":
            assert (
                pk == "MANUAL#SETUP"
                or pk.startswith(sim_prefix)
                or _PROBE_DAY_RE.fullmatch(pk)
                or pk == owner_stop_pk
            ), f"unexpected GetItem pk: {pk}"
        elif op == "Query":
            assert pk.startswith(sim_prefix), f"unexpected Query pk: {pk}"
        elif op == "Transact:ConditionCheck":
            assert pk == "MANUAL#SETUP" or pk.startswith(sim_prefix), (
                f"unexpected ConditionCheck pk: {pk}"
            )
        elif op in ("Transact:Put", "PutItem"):
            assert pk != "MANUAL#SETUP", "editor must never write MANUAL#SETUP"
            assert not pk.startswith("READ#"), f"editor must never write READ#*: {pk}"
            assert _is_editor_write_pk(pk, RUN), f"disallowed editor write pk: {pk}"
        else:
            pytest.fail(f"unexpected DynamoDB operation for editor role: {op} {pk}")


# ---------------------------------------------------------------------------
# 2. #171 Stage 3b-2 L-3: legacy article ID reuse prevention (effective tests)
# ---------------------------------------------------------------------------


def test_reapproval_propose_paired_control_blocks_legacy_article_id(isolated, monkeypatch):
    """Identical approved row returns a valid Offer when non-legacy and None when legacy."""
    prepare(isolated, monkeypatch, pinned=False, with_question=False)
    # Publish B on DUE_DAY so pin() imports B into CURRENT.legacy_issues.
    decide(isolated, "approve", B)
    day1_issue = publish(isolated)
    assert day1_issue["ids"] == [B]

    # Add and approve C for NEXT_DAY BEFORE pinning (so C is eligible for TARGET_CHANGED reapproval).
    _add_article(isolated, C, due=NEXT_DAY, with_question=False)
    decide(isolated, "approve", C)

    # Pin the ledger and advance to NEXT_DAY before the 06:45 cutoff.
    pin(isolated, monkeypatch, current(isolated))
    move(isolated, 6, 15, NEXT_DAY)
    p_desk = desk(isolated)
    p_store = p_desk.store
    row_c = p_store.get("NEWS", C)
    now = p_desk.now()

    # Control: C is NOT in CURRENT.legacy_issues -> propose() returns a valid Offer.
    assert is_legacy_article_id(p_store, B) is True
    assert is_legacy_article_id(p_store, C) is False
    offer = reapproval.propose(p_desk, row_c, now)
    assert offer is not None and offer.view["reason"] == reapproval.TARGET_CHANGED

    # Treatment: ONLY change the legacy_issues entry's ID to C in CURRENT (valid legacy_issues
    # structure, keeping row_c, DECISION logs, seal, operator_log, clock, and SETUP 100% identical).
    base, _ = isolated
    orig_marker = deepcopy(p_store.run.marker)
    legacy_with_c = deepcopy(orig_marker["legacy_issues"])
    legacy_with_c[str(DUE_DAY)]["entries"][0]["id"] = C
    updated_marker = dict(orig_marker, legacy_issues=legacy_with_c)
    base.commit(updated_marker)
    p_store.run.marker = base.get(*CURRENT)
    assert is_legacy_article_id(p_store, C) is True
    assert reapproval.propose(p_desk, row_c, now) is None
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        p_desk.decide(
            C,
            row_c["revision"],
            "approve",
            "旧号ID再承認試行",
            confirmed=True,
            confirmed_article_format="legacy",
            reapproval_confirmation=offer.view["confirmation"],
        )


def test_jobs_night_and_followup_refill_skip_legacy_article_ids(isolated, monkeypatch):
    """Both jobs._night and followup._refill exclude legacy IDs before generation/republication."""
    prepare(isolated, monkeypatch, pinned=False, with_question=False)
    # Publish A on DUE_DAY so pin() records A in CURRENT.legacy_issues.
    decide(isolated, "approve", A)
    assert publish(isolated)["ids"] == [A]

    # Pin the ledger; A is now recorded in CURRENT.legacy_issues.
    pin(isolated, monkeypatch, current(isolated))
    # Delete NEWS/A from storage directly so ONLY the legacy_article_days guard protects A!
    p_desk = desk(isolated)
    p_store = p_desk.store
    p_store.client.delete_item(TableName=p_store.table, Key=p_store.key("NEWS", A))
    assert not p_store.get("NEWS", A)
    assert is_legacy_article_id(p_store, A) is True

    # --- Part A: jobs._night skips legacy ID A while passing fresh ID C to edit_events ---
    move(isolated, 18, 10, DUE_DAY)
    p_desk = desk(isolated)
    p_store = p_desk.store
    due = NEXT_DAY
    pub_at = millis(minute(due, 7) - timedelta(hours=6))

    def make_event(eid: str, paper: str) -> Event:
        story = Story(
            url=f"https://arxiv.org/abs/{paper}v1",
            title=f"Fictional paper {paper}",
            published_at=pub_at,
            version=f"{paper}v1",
            facts=(f"Fictional fact for {paper}.",),
            announcement=Announcement("arXiv", paper, DUE_DAY, f"{paper}v1", ""),
            source=SimpleNamespace(source_id="arxiv_cs_ir"),
            description_hash=digest(f"fact-{paper}".encode()),
        )
        return Event(eid, (story,))

    ev_legacy = make_event(A, "2701.10001")
    ev_fresh = make_event(C, "2701.10002")

    class _FakeHarvest(list):
        held = 0
        source_failure = ""

    harvest = _FakeHarvest([ev_legacy, ev_fresh])
    seen_in_selection: list[str] = []

    monkeypatch.setattr(discovery, "discover", lambda d, day, papers: harvest)
    monkeypatch.setattr(discovery, "collect_releases", lambda d, day, evs: ([], {}, {}))
    monkeypatch.setattr(discovery, "finish_batch", lambda *a, **kw: 0)

    def spy_edit_events(events, *args, **kwargs):
        seen_in_selection.extend(e.event_id for e in events)
        return []

    monkeypatch.setattr(jobs, "edit_events", spy_edit_events)
    with shared_io.isolated(p_store, p_desk.clock, None):
        night = jobs._night(p_desk, due)
    assert night["state"] in ("DONE", "PARTIAL")
    assert seen_in_selection == [C]
    assert A not in seen_in_selection

    # Direct Desk.enqueue for legacy ID A also fails closed with PURPOSE_DENIED.
    dummy_record = dict(
        event_id=A,
        status="DRAFT",
        selection=dict(
            primary=1,
            related=[],
            topic="K04",
            relation="基礎",
            strength="中",
            reason="架空",
            deadline=None,
        ),
        article=dict(title="t", summary="s", explanation="e", focus="f", discussion="d"),
        proof=dict(claims=[], reference="ref"),
    )
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        p_desk.enqueue(due, ev_legacy, dummy_record)

    # --- Part B: followup._refill skips legacy ID A in SPARES and generates only fresh ID C ---
    rejected_eid = "d" * 64
    _add_article(isolated, rejected_eid, due=due, with_question=False)
    decide(isolated, "reject", rejected_eid)

    def spare_entry(eid: str, paper: str) -> dict:
        return dict(
            sk=eid,
            due=str(due),
            grant=p_desk.permit.grant,
            review_until=millis(minute(due, 7, 15)) // 1000,
            selection=dict(
                primary=1,
                related=[],
                topic="K04",
                relation="基礎",
                strength="中",
                reason="架空の理由",
                deadline=None,
            ),
            published_at=pub_at,
            description_hash=digest(f"fact-{paper}".encode()),
            item={"url": f"https://arxiv.org/abs/{paper}v1"},
            evidence=dict(
                facts=[f"Fictional fact for {paper}."],
                original_title=f"Fictional paper {paper}",
                source_version=f"{paper}v1",
            ),
        )

    p_store.commit(
        dict(
            pk="CACHE",
            sk=f"SPARES#{due}",
            entries=[spare_entry(A, "2701.10001"), spare_entry(C, "2701.10002")],
            grant=p_desk.permit.grant,
            expires_at=millis(minute(due, 6, 45)) // 1000,
        )
    )

    generated_ids: list[str] = []

    def spy_generate(d, day, row, *, rewrite):
        generated_ids.append(row["sk"])
        draft = dict(
            event_id=row["sk"],
            status="DRAFT",
            reason="",
            selection=row["selection"],
            article=dict(
                title="補充記事",
                summary="架空の要約",
                explanation="架空の解説",
                focus="架空の着眼点",
                discussion="架空の問い",
            ),
            proof=dict(claims=[], reference="ref"),
        )
        return draft, ev_fresh

    monkeypatch.setattr(followup, "_generate", spy_generate)
    refill_desk = desk(isolated)
    with shared_io.isolated(refill_desk.store, refill_desk.clock, None):
        res = followup.follow_up(refill_desk, due)
    assert res == {"state": "DONE"}
    assert generated_ids == [C]
    assert not p_store.get("NEWS", A)
    assert p_store.get("NEWS", C)["state"] == "READY"
    assert p_store.get("CACHE", f"SPARES#{due}")["entries"] == []


# ---------------------------------------------------------------------------
# 3. #172 r2 optional finding 1: reservation-balance underflow guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("shortage_target", ["total_only", "provider_only"])
@pytest.mark.parametrize("outcome", ["DONE", "CANCELLED"])
def test_costs_settle_underflow_blocks_with_zero_writes(isolated, shortage_target, outcome):
    store, _ = isolated
    at = datetime(2027, 1, 15, 10, 0, tzinfo=JST)
    day = at.date()
    cost_day = day.isoformat()
    budget = Budget(store, 4_000_000, 1000, 200)
    amount = LUNA.micros(1000, 200)
    assert amount == 200

    ticket = budget.reserve(
        day, at, "ev-underflow", "select", "h1", simulated=False, budget_purpose="daily"
    )
    total = store.get("PROBE_DAY#" + cost_day, "TOTAL")
    assert total["reserved_micro_usd"] == amount
    assert total["providers"]["openai"]["reserved"] == amount
    assert total["allocation"]["daily"]["openai"]["reserved"] == amount

    # Corrupt ONLY one of the two counters by 1 micro-USD while leaving the other intact.
    if shortage_target == "total_only":
        total["reserved_micro_usd"] = amount - 1
    else:
        total["providers"]["openai"]["reserved"] = amount - 1
    store.commit(total)

    snapshot_before = table(store)
    with _capture_ddb_calls(store.client) as ops:
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            budget.settle(
                ticket,
                at,
                outcome,
                usage=_USAGE_SMALL if outcome == "DONE" else None,
            )

    write_ops = [entry for entry in ops if entry[0] not in ("GetItem", "Query")]
    assert write_ops == [], f"unexpected writes on underflow: {write_ops}"
    assert table(store) == snapshot_before


@pytest.mark.parametrize("shortage_target", ["total_only", "provider_only"])
@pytest.mark.parametrize("outcome", ["DONE", "CANCELLED"])
def test_search_settle_underflow_blocks_with_zero_writes(isolated, shortage_target, outcome):
    store, clock = isolated
    clock.at = early.START.replace(day=26, hour=16, minute=0)
    setup = store.get("SETUP", "READY")
    discovery.configure(
        setup,
        dict(
            routes=["web_search"],
            metadata=True,
            search_bounds_verified=True,
            policy_id="test",
            min_interval_s=300,
            until=millis(early.STOP),
        ),
    )
    store.commit(setup)

    search = Search(
        store,
        clock,
        early.LAST.date(),
        setup["grant"],
        4_000_000,
        Mock(),
        SearchPolicy(131072, setup["until"], True),
        send=Mock(),
    )
    row, _ = search._reserve("TRY#WEB#ja", QUERIES["ja"], budget_purpose="daily")
    amount = row["reserved_micro_usd"]
    cost_day = row["cost_day"]
    total = store.get("PROBE_DAY#" + cost_day, "TOTAL")
    assert total["reserved_micro_usd"] == amount
    assert total["providers"]["openai"]["reserved"] == amount
    assert total["allocation"]["daily"]["openai"]["reserved"] == amount

    # Corrupt ONLY one of the two counters by 1 micro-USD while leaving the other intact.
    if shortage_target == "total_only":
        total["reserved_micro_usd"] = amount - 1
    else:
        total["providers"]["openai"]["reserved"] = amount - 1
    store.commit(total)

    snapshot_before = table(store)
    decision = Decision("DONE", "") if outcome == "DONE" else Decision("CANCELLED", "MISSING_KEY")
    with _capture_ddb_calls(store.client) as ops:
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            search._settle(
                deepcopy(row),
                decision,
                usage=_USAGE_SMALL if outcome == "DONE" else None,
                count=1 if outcome == "DONE" else 0,
            )

    write_ops = [entry for entry in ops if entry[0] not in ("GetItem", "Query")]
    assert write_ops == [], f"unexpected writes on underflow: {write_ops}"
    assert table(store) == snapshot_before
