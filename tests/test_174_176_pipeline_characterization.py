"""Characterization and regression tests pinning pre-#174..#176 pipeline behavior.

Covers normal, error, and boundary behaviors across:
1. #174 Collection & candidate finalization input rules
   (``inbox.py``, ``window.py``, ``harvest.py``, ``scope.py``, ``early.py``)
2. #175 Nightly selection, refill, and recheck partial-failure resume & idempotency
   (``jobs.py``, ``followup.py``, ``revision.py``)
3. #176 Review queue limits, 06:45 JST approval cutoff, publication caps, carryover,
   7-day freshness, and reapproval conditions
   (``desk.py``, ``publication.py``, ``reapproval.py``, ``early.py``)

Runs entirely on in-memory moto stores (no DynamoDB Local on port 8000).
"""

from copy import deepcopy
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from manual_case import RUN, begin, pin
from test_daily_harvest import issue, item
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_manual_visibility import _build_release_article
from test_operations import env as env
from test_operations import mock_services, start, wake

from pjt03.adapters.dynamo import Store
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, JST, millis
from pjt03.common.config import DailyLedger, Hold, digest, encoded
from pjt03.common.rehearsal import rehearsal
from pjt03.daily import early, followup, jobs, reapproval, revision, scope
from pjt03.daily.approval import article_seal, bind_draft, is_approved, proof_binding
from pjt03.daily.calls import Pause
from pjt03.daily.desk import Desk, approval_cutoff, minute, occupied
from pjt03.daily.harvest import DAILY_START, EXTENDED_END, HarvestError, fetch
from pjt03.daily.inbox import PK, candidate_metadata, collect, pk_for
from pjt03.daily.publication import in_issue, prepare_issue, publication_metrics
from pjt03.daily.read_model import article_stop_write
from pjt03.daily.window import collection_window
from pjt03.editorial.claims import JudgeHold
from pjt03.operations import runtime, shared_run
from pjt03.run_control.policy import LEASE_MS

GRANT = "a" * 64


def _make_approved_row(
    eid: str,
    *,
    due: date,
    published_at: int,
    approved_at: int,
    grant: str = GRANT,
    strength: str = "中",
    freshness_version: str | None = None,
    carry_until: int | None = None,
    deadline: int | None = None,
    state: str = "APPROVED",
    approval: dict | None = None,
    release: dict | None = None,
    revision_no: int | None = 2,
) -> dict:
    item_data = dict(
        id=eid,
        title=f"記事 {eid[:6]}",
        summary="架空の要約文です。",
        explanation="架空の解説文です。",
        focus="架空の着眼点です。",
        discussion="架空の議論の問いです。",
        url=f"https://arxiv.org/abs/2702.{int(eid[:4], 16) % 90000 + 10000:05d}v1",
        source="arXiv",
        primary=1,
        related=[],
        relation="基礎",
        strength=strength,
        why="架空の理由",
        question=None,
    )
    review_until = millis(minute(due, 7, 15)) // 1000
    row = dict(
        pk="NEWS",
        sk=eid,
        item=item_data,
        evidence=dict(
            facts=["Fictional fact one."],
            original_title="Fictional paper title",
            source_version="2702.10001v1",
            claims=[],
            reference="ref",
        ),
        state=state,
        grant=grant,
        due=due.isoformat(),
        published_at=published_at,
        review_until=review_until,
        ready_at=approved_at - 1000,
        approved_at=approved_at,
        with_question=False,
    )
    if revision_no is not None:
        row["revision"] = revision_no
    if freshness_version is not None:
        row["freshness_version"] = freshness_version
    if carry_until is not None:
        row["carry_until"] = carry_until
    if deadline is not None:
        row["deadline"] = deadline
    if approval is not None:
        row["approval"] = approval
    if release is not None:
        row["release"] = release
    bind_draft(row)
    if state == "APPROVED":
        row["seal"] = article_seal(row)
    else:
        row["proof_binding"] = proof_binding(row)
    return row


# ---------------------------------------------------------------------------
# 1. #174 Collection & candidate finalization input rules
# ---------------------------------------------------------------------------


def test_collection_window_boundaries_across_purposes():
    # Early: opens 16:00 JST, overnight resume_only until 06:45 JST, closed at 06:45 JST.
    w_early = collection_window(datetime(2026, 12, 16, 16, 0, tzinfo=JST), "early", False)
    assert (w_early.day, w_early.resume_only) == ("2026-12-16", False)
    assert w_early.start == early.START
    assert w_early.end == datetime(2026, 12, 17, 0, 0, tzinfo=JST)
    assert w_early.expires_ms == millis(datetime(2026, 12, 17, 6, 45, tzinfo=JST))

    w_early_overnight = collection_window(
        datetime(2026, 12, 17, 6, 44, 59, tzinfo=JST), "early", False
    )
    assert (w_early_overnight.day, w_early_overnight.resume_only) == ("2026-12-16", True)

    for closed_at in (
        datetime(2026, 12, 16, 15, 59, 59, tzinfo=JST),
        datetime(2026, 12, 17, 6, 45, 0, tzinfo=JST),
    ):
        with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
            collection_window(closed_at, "early", False)

    # Daily: opens 18:00 JST on DAILY_START, overnight resume_only until 07:15 JST.
    w_daily = collection_window(DAILY_START.replace(hour=18), "daily", False)
    assert (w_daily.day, w_daily.resume_only) == (DAILY_START.date().isoformat(), False)
    assert w_daily.expires_ms == millis(DAILY_START + timedelta(days=1, hours=7, minutes=15))

    w_daily_overnight = collection_window(
        DAILY_START + timedelta(days=1, hours=7, minutes=14, seconds=59), "daily", False
    )
    assert (w_daily_overnight.day, w_daily_overnight.resume_only) == (
        DAILY_START.date().isoformat(),
        True,
    )
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        collection_window(DAILY_START + timedelta(days=1, hours=7, minutes=15), "daily", False)

    # Candidate: regular 18:00..23:59, overnight closed, closing hour [end, end + 1h) opens CLOSE#.
    w_cand = collection_window(CANDIDATE_START.replace(hour=18), "candidate", False)
    assert (w_cand.day, w_cand.resume_only, w_cand.expires_ms) == (
        CANDIDATE_START.date().isoformat(),
        False,
        None,
    )
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        collection_window(CANDIDATE_START + timedelta(days=1, hours=1), "candidate", False)

    for extended, end in ((False, CANDIDATE_END), (True, EXTENDED_END)):
        w_close = collection_window(end, "candidate", extended)
        assert w_close.day == "CLOSE#" + end.date().isoformat()
        assert w_close.end == end and w_close.resume_only is False
        assert w_close.deadline_ms == millis(end + timedelta(hours=1))
        with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
            collection_window(end + timedelta(hours=1), "candidate", extended)

    # Invalid purpose / extended / naive datetime -> PURPOSE_DENIED (block=True).
    for args in (
        (DAILY_START.replace(hour=18), "invalid", False),
        (DAILY_START.replace(hour=18), "daily", True),
        (CANDIDATE_START.replace(hour=18), "candidate", 1),
        (datetime(2027, 2, 7, 18, 0), "daily", False),
    ):
        with pytest.raises(HarvestError, match="PURPOSE_DENIED") as exc:
            collection_window(*args)
        assert exc.value.block is True


def test_freshness_age_cutover_exclusions_and_harvest_dedup_boundaries(monkeypatch):
    # 1) Freshness age cutover at WEEK_FIRST (2026-12-24): 72h -> 168h, discovery_start margin.
    before_week = early.WEEK_FIRST - timedelta(days=1)
    assert early.freshness_hours(before_week) == 72
    assert early.intake_age(before_week) == early.MAX_AGE == 72 * 3600_000
    assert early.discovery_start(before_week) == before_week - timedelta(days=3)
    assert early.discovery_start(before_week, timezone_margin=True) == before_week - timedelta(
        days=4
    )

    assert early.freshness_hours(early.WEEK_FIRST) == 168
    assert early.intake_age(early.WEEK_FIRST) == 168 * 3600_000
    assert early.discovery_start(early.WEEK_FIRST) == early.WEEK_FIRST - timedelta(days=7)
    assert early.discovery_start(early.WEEK_FIRST, timezone_margin=True) == (
        early.WEEK_FIRST - timedelta(days=8)
    )

    # Active rehearsal policy_day overrides raw virtual day for freshness_hours / intake_age.
    token = rehearsal.set(SimpleNamespace(policy_day=early.WEEK_FIRST))
    try:
        assert early.intake_age(before_week) == 168 * 3600_000
    finally:
        rehearsal.reset(token)

    # 2) scope.source_event normalization & rejection + scope.exclusions required keys.
    eid_unver = scope.source_event("https://arxiv.org/abs/2612.00001")
    assert scope.source_event("https://arxiv.org/abs/2612.00001v2") == eid_unver
    for bad_url in (
        "http://arxiv.org/abs/2612.00001",
        "https://arxiv.org/abs/2612.00001?foo=1",
        "https://arxiv.org/abs/2612.00001#sec",
        "https://example.org/abs/2612.00001",
    ):
        with pytest.raises(Hold, match="INVALID_SOURCE_URL"):
            scope.source_event(bad_url)

    dev_rec = [{"canonical_url": "https://arxiv.org/abs/2612.00001v1"}]
    assert scope.exclusions({"development": dev_rec}, "early")["excluded_event_ids"] == [eid_unver]
    for bad_recs, purpose in (
        ({"development": []}, "early"),
        ({"development": dev_rec, "extra": dev_rec}, "early"),
        ({"development": dev_rec}, "candidate"),
        ({"development": dev_rec, "comparison": dev_rec, "evaluation": dev_rec}, "daily"),
    ):
        with pytest.raises(Hold, match="MISSING_EXCLUSIONS"):
            scope.exclusions(bad_recs, purpose)

    # 3) harvest.fetch: dedup, conflicting duplicate drops both, early sibling veto, version sort.
    replies = []
    monkeypatch.setattr(HttpsFeed, "get", lambda self, source, headers: replies.pop(0))

    # Daily: identical dup collapses, conflicting same version dropped (held=2), v2 before v1.
    at_daily = DAILY_START + timedelta(days=1)
    dup_v1 = item(DAILY_START, paper="2702.10001", version=1, abstract="Valid fact one.")
    ver_v2 = item(
        DAILY_START + timedelta(hours=1), paper="2702.10001", version=2, abstract="Updated fact."
    )
    conflict_a = item(DAILY_START, paper="2702.10002", version=1, title="Title A")
    conflict_b = item(DAILY_START, paper="2702.10002", version=1, title="Title B")
    replies.append(issue(dup_v1, dup_v1, ver_v2, conflict_a, conflict_b, at=at_daily))
    got = fetch(at_daily, start=DAILY_START, end=at_daily, purpose="daily")
    assert got.held == 2 and len(got) == 1
    assert [s.version for s in got[0].stories] == ["2702.10001v2", "2702.10001v1"]

    # Early: sibling with cs.CL vetoes earlier valid cs.IR copy of the SAME paper.
    at_early = early.START.replace(hour=16, minute=0)
    end_early = early.START + timedelta(days=1)
    good = ir("2612.90010", at=early.START, categories=("cs.IR",))
    vetoed_first = ir("2612.90011", at=early.START, categories=("cs.IR",))
    vetoed_second = ir("2612.90011", at=early.START, categories=("cs.IR", "cs.CL"))
    non_new = ir("2612.90012", at=early.START, announce_type="replace")
    replies.append(issue(good, vetoed_first, vetoed_second, non_new, at=at_early))
    got_early = fetch(at_early, start=early.START, end=end_early, purpose="early")
    assert [e.lead.version for e in got_early] == ["2612.90010v1"]
    assert got_early.feed_counts["received"] == 4
    assert got_early.feed_counts["cs_cl"] == 1
    assert got_early.feed_counts["not_new"] == 1
    assert got_early.feed_counts["accepted"] == 1
    assert got_early.feed_counts["duplicate_or_vetoed"] == 1

    # Wholly held feed raises INVALID_FEED.
    replies.append(issue(conflict_a, conflict_b, at=at_daily))
    with pytest.raises(HarvestError, match="INVALID_FEED"):
        fetch(at_daily, start=DAILY_START, end=at_daily, purpose="daily")


def test_inbox_collect_snapshot_resume_lease_and_candidate_metadata(env, monkeypatch):
    store, _ = env
    start(env)
    grant = store.get("SETUP", "READY")["grant"]
    at = DAILY_START.replace(hour=18)
    get_calls = 0

    def fake_get(self, source, headers):
        nonlocal get_calls
        get_calls += 1
        return issue(item(DAILY_START, paper="2702.20001"), at=at)

    monkeypatch.setattr(HttpsFeed, "get", fake_get)

    # First collect fetches once and commits DONE snapshot.
    ev1 = collect(store, at, purpose="daily", grant=grant)
    assert get_calls == 1 and len(ev1) == 1

    # Overnight resume_only before 07:15 resumes from snapshot with ZERO network calls.
    overnight = DAILY_START + timedelta(days=1, hours=2)
    ev2 = collect(store, overnight, purpose="daily", grant=grant)
    assert get_calls == 1 and [e.event_id for e in ev2] == [e.event_id for e in ev1]

    # Resume with mismatched grant fails closed with PURPOSE_DENIED.
    with pytest.raises(HarvestError, match="PURPOSE_DENIED"):
        collect(store, overnight, purpose="daily", grant="f" * 64)

    # Tampered snapshot_hash fails closed with RECOVERY_UNAVAILABLE.
    run_row = store.get(pk_for("daily"), "RUN#" + DAILY_START.date().isoformat())
    orig_hash = run_row["snapshot_hash"]
    store.commit(dict(run_row, snapshot_hash="0" * 64))
    with pytest.raises(HarvestError, match="RECOVERY_UNAVAILABLE"):
        collect(store, overnight, purpose="daily", grant=grant)
    store.commit(dict(store.get(pk_for("daily"), run_row["sk"]), snapshot_hash=orig_hash))

    # Overnight resume_only with NO DONE run raises WINDOW_CLOSED.
    next_overnight = DAILY_START + timedelta(days=2, hours=2)
    with pytest.raises(HarvestError, match="WINDOW_CLOSED"):
        collect(store, next_overnight, purpose="daily", grant=grant)

    # Active CALLING lease: busy before lease_until -> LEASE_BUSY; expired -> OUTCOME_UNKNOWN & blocks STATE.
    day2 = (DAILY_START + timedelta(days=1)).date().isoformat()
    at2 = DAILY_START + timedelta(days=1, hours=18)
    lease_until = millis(at2) + LEASE_MS
    state = store.get(pk_for("daily"), "STATE")
    store.commit(
        dict(state, active="RUN#" + day2, lease_until=lease_until),
        dict(
            pk=pk_for("daily"),
            sk="RUN#" + day2,
            day=day2,
            purpose="daily",
            grant=grant,
            status="CALLING",
            attempt_no=1,
            attempt_key=f"TRY#{day2}#1",
            lease_until=lease_until,
        ),
        dict(pk=pk_for("daily"), sk=f"TRY#{day2}#1", started_at=millis(at2), status="RESERVED"),
    )
    with pytest.raises(HarvestError, match="LEASE_BUSY"):
        collect(store, at2 + timedelta(seconds=1), purpose="daily", grant=grant)
    with pytest.raises(HarvestError, match="OUTCOME_UNKNOWN") as exc:
        collect(store, at2 + timedelta(milliseconds=LEASE_MS + 1), purpose="daily", grant=grant)
    assert exc.value.block is True
    assert store.get(pk_for("daily"), "STATE")["blocked"] is True
    # Subsequent wake while blocked refuses immediately with stored blocked_reason.
    with pytest.raises(HarvestError, match="OUTCOME_UNKNOWN"):
        collect(store, at2 + timedelta(minutes=10), purpose="daily", grant=grant)

    # candidate_metadata reads only DONE runs in accepted_grants and deduplicates by version.
    cand_settings = DailyLedger("candidate")
    cand_store = Store.__new__(Store)
    cand_store.client = store.client
    cand_store.settings = cand_settings
    cand_store.table = store.table
    cand_grant_old = "b" * 64
    cand_grant_new = "c" * 64
    cand_store.commit(
        dict(
            pk="SETUP",
            sk="READY",
            grant=cand_grant_new,
            purpose="candidate",
            accepted_grants=[cand_grant_old],
        )
    )
    row_a = dict(
        event_id="1" * 64,
        title="Paper A",
        url="https://arxiv.org/abs/2701.00001v1",
        version="2701.00001v1",
        published_at=millis(CANDIDATE_START),
        description_hash="h1",
        fetched_at=millis(CANDIDATE_START),
    )
    row_b = dict(row_a, event_id="2" * 64, title="Paper B", version="2701.00002v1")
    for day_str, g, items in (
        ("2027-01-10", cand_grant_old, [row_a]),
        ("2027-01-11", cand_grant_new, [row_a, row_b]),
        ("2027-01-12", "d" * 64, [dict(row_a, version="2701.99999v1")]),
    ):
        cand_store.commit(
            dict(
                pk=PK,
                sk="RUN#" + day_str,
                day=day_str,
                purpose="candidate",
                grant=g,
                status="DONE",
                snapshot_hash=digest(encoded(items)),
                held=0,
            ),
            dict(pk=PK, sk=f"ITEM#{day_str}#00000000", grant=g, items=items),
        )
    meta = candidate_metadata(cand_store, cand_grant_new)
    assert [m["version"] for m in meta] == ["2701.00001v1", "2701.00002v1"]


# ---------------------------------------------------------------------------
# 2. #175 Nightly selection, refill, and recheck partial-failure resume
# ---------------------------------------------------------------------------


def test_jobs_retryable_and_permit_active_boundaries(env):
    # retryable(): only prior day + TECHNICAL reason may retry; same day or non-technical cannot.
    assert jobs.retryable(None, "2027-02-08") is True
    assert jobs.retryable({}, "2027-02-08") is True
    for reason in ("TEMPORARY_FAILURE", "BUDGET_BLOCKED", "OUTCOME_UNKNOWN", "RETRY_BLOCKED"):
        assert jobs.retryable({"day": "2027-02-07", "reason": reason}, "2027-02-08") is True
        assert jobs.retryable({"day": "2027-02-08", "reason": reason}, "2027-02-08") is False
    for non_tech in ("EXCLUDED", "INVALID_OUTPUT", "DRAFT_LIMIT", ""):
        assert jobs.retryable({"day": "2027-02-07", "reason": non_tech}, "2027-02-08") is False

    # _permit_active fails closed when SETUP/READY is revoked or paused.
    store, clock = env
    start(env)
    permit = runtime.active(store, clock.now())
    jobs._permit_active(store, permit, clock)

    setup = store.get("SETUP", "READY")
    store.commit(dict(setup, paused=True))
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        jobs._permit_active(store, permit, clock)

    setup = store.get("SETUP", "READY")
    setup.pop("paused", None)
    setup["revoked"] = True
    store.commit(setup)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        jobs._permit_active(store, permit, clock)


def test_followup_spares_refill_pause_resume_skip_and_idempotency(isolated, monkeypatch):
    store, clock = isolated
    # Use a day on/after SUPPLY_EDITION so save_spares stores all deferred candidates.
    clock.at = datetime(2026, 12, 25, 16, 0, tzinfo=JST)
    due = date(2026, 12, 26)
    permit = runtime.active(store, clock.now())
    desk = Desk(store, clock, permit)

    # Seed 4 deferred candidates + 1 already-started event; force external SPARE# splitting.
    monkeypatch.setattr(followup, "INLINE_SPARES_BYTES", 10)
    base_pub = millis(datetime(2026, 12, 25, 9, 0, tzinfo=JST))
    eids = [f"{i:064x}" for i in range(1, 6)]
    eligible = {}
    rows = []
    for rank, eid in enumerate(eids, 1):
        story = SimpleNamespace(
            published_at=base_pub,
            description_hash=digest(f"fact-{rank}".encode()),
            url=f"https://arxiv.org/abs/2612.{90000 + rank:05d}v1",
            facts=(f"Fictional fact {rank}.",),
            title=f"Paper {rank}",
            version=f"2612.{90000 + rank:05d}v1",
        )
        eligible[eid] = SimpleNamespace(lead=story)
        rows.append(
            dict(
                event_id=eid,
                status="DEFERRED",
                rank=rank,
                selection=dict(
                    primary=1,
                    related=[],
                    topic="K04",
                    relation="基礎",
                    strength="中",
                    reason="架空の理由",
                    deadline=None,
                ),
            )
        )
    # Mark eids[0] as already started in PROBE#<due>/DRAFTS -> excluded from SPARES.
    store.commit(dict(pk="PROBE#" + due.isoformat(), sk="DRAFTS", events=[eids[0]]))
    followup.save_spares(desk, due, rows, eligible, {})
    batch = store.get("CACHE", f"SPARES#{due}")
    assert [e["sk"] for e in batch["entries"]] == eids[1:]
    assert all("ref" in e for e in batch["entries"])

    # save_spares is idempotent once SPARES#<due> exists.
    followup.save_spares(desk, due, rows[:2], eligible, {})
    assert [e["sk"] for e in store.get("CACHE", f"SPARES#{due}")["entries"]] == eids[1:]

    # Set NIGHT=DONE and create one REJECTED row so _refill is eligible to run.
    store.commit(dict(pk="NIGHT", sk=due.isoformat(), grant=permit.grant, state="DONE"))
    rejected_eid = "9" * 64
    rej_row = _make_approved_row(
        rejected_eid,
        due=due,
        published_at=base_pub,
        approved_at=millis(clock.now()),
        grant=permit.grant,
        state="REJECTED",
        revision_no=None,
    )
    store.commit(rej_row)

    # eids[1]: already exists in NEWS -> skipped.
    existing_news = _make_approved_row(
        eids[1],
        due=due,
        published_at=base_pub,
        approved_at=millis(clock.now()),
        grant=permit.grant,
        state="READY",
        revision_no=None,
    )
    store.commit(existing_news)
    # eids[2]: article-stopped -> skipped (and verify stop_rows on pinned ledger in reapproval test).
    monkeypatch.setattr(followup, "is_article_stopped", lambda s, i: i == eids[2])
    # eids[3]: external SPARE# entry tampered -> skipped.
    tampered_ref = batch["entries"][2]["ref"]
    snap = store.get("CACHE", tampered_ref)
    snap["entry"] = dict(snap["entry"], due="2099-01-01")
    store.commit(snap)

    # eids[4]: valid! First attempt raises Pause -> re-queued at index 0 with 15-min retry_at.
    generated = []

    def fake_generate(d, day, row, *, rewrite):
        generated.append(row["sk"])
        if len(generated) == 1:
            raise Pause("TEMPORARY_FAILURE", 0)
        story = SimpleNamespace(
            published_at=row["published_at"],
            description_hash=row["description_hash"],
            url=row["item"]["url"],
            facts=tuple(row["evidence"]["facts"]),
            title=row["evidence"]["original_title"],
            version=row["evidence"]["source_version"],
            announcement=SimpleNamespace(issuer="arXiv", product="arXiv"),
            source=SimpleNamespace(source_id="arxiv_cs_ir"),
        )
        ev = SimpleNamespace(event_id=row["sk"], lead=story)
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
        return draft, ev

    monkeypatch.setattr(followup, "_generate", fake_generate)

    # 1st follow_up: skips eids[1..3], hits Pause on eids[4], persists WAITING + retry_at.
    assert followup.follow_up(desk, due) == {"state": "WAITING"}
    assert generated == [eids[4]]
    paused_batch = store.get("CACHE", f"SPARES#{due}")
    assert [e["sk"] for e in paused_batch["entries"]] == [eids[4]]
    assert paused_batch["retry_at"] == millis(clock.now()) + 900_000

    # Before retry_at: follow_up returns None without re-invoking _generate.
    clock.advance(899)
    assert followup.follow_up(desk, due) is None
    assert generated == [eids[4]]

    # At retry_at: resumes eids[4], enqueues into NEWS, drains SPARES#entries.
    clock.advance(1)
    assert followup.follow_up(desk, due) == {"state": "DONE"}
    assert generated == [eids[4], eids[4]]
    assert store.get("NEWS", eids[4])["state"] == "READY"
    assert store.get("CACHE", f"SPARES#{due}")["entries"] == []

    # Idempotent: subsequent follow_up does nothing (no duplicate generation).
    assert followup.follow_up(desk, due) is None
    assert len(generated) == 2


def test_revision_edit_and_recheck_pause_resume_tamper_and_batch_limit(isolated, monkeypatch):
    store, clock = isolated
    clock.at = early.START.replace(hour=16, minute=0)
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    permit = runtime.active(store, clock.now())
    desk = Desk(store, clock, permit)
    due = date(2026, 12, 17)
    (row,) = desk.rows()
    eid = row["sk"]
    fields = {k: row["item"][k] for k in revision.fields_for(row["item"])}

    # Unchanged edit raises UNCHANGED; stale version raises REVISION_MISMATCH.
    with pytest.raises(Hold, match="UNCHANGED"):
        revision.edit(desk, eid, row["revision"], "article", fields, "変更なし")
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        revision.edit(desk, eid, row["revision"] + 99, "article", fields, "旧版")

    # Valid edit moves READY -> RECHECK, clears proof_binding, sets review_version=version+1.
    edited = dict(fields, title=fields["title"] + "（改訂）")
    revision.edit(desk, eid, row["revision"], "article", edited, "表現修正")
    recheck_row = store.get("NEWS", eid)
    assert recheck_row["state"] == "RECHECK"
    assert recheck_row["review_version"] == row["revision"] + 1
    assert "proof_binding" not in recheck_row

    # 1) Pause during recheck sets retry_at = now + 15min and keeps RECHECK.
    def pause_call(self, event, stage, **kw):
        raise Pause("TEMPORARY_FAILURE", 0)

    monkeypatch.setattr(revision.Calls, "__call__", pause_call)
    assert revision.recheck(desk, due) is None
    paused = store.get("NEWS", eid)
    assert paused["state"] == "RECHECK" and paused["issue"] == "TEMPORARY_FAILURE"
    assert paused["retry_at"] == millis(clock.now()) + 900_000

    # Before retry_at: skipped without calling model.
    called = []
    monkeypatch.setattr(
        revision.Calls,
        "__call__",
        lambda self, event, stage, **kw: (
            called.append(stage),
            (_ for _ in ()).throw(
                JudgeHold(
                    "UNSUPPORTED_CLAIM",
                    {"field": "title", "sentence": 1},
                    {"kind": "fact", "verdict": "不足"},
                )
            ),
        )[1],
    )
    clock.advance(899)
    assert revision.recheck(desk, due) is None and not called

    # 2) At retry_at: JudgeHold transitions RECHECK -> HELD with judge_hold=True.
    clock.advance(1)
    assert revision.recheck(desk, due) == {"state": "HELD"}
    held = store.get("NEWS", eid)
    assert held["state"] == "HELD" and held["judge_hold"] is True and called == ["check"]

    # 3) At/after 06:45 JST, edit on a valid row is rejected with WINDOW_CLOSED.
    saved_time = clock.at
    clock.at = minute(due, 6, 45)
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        revision.edit(
            desk,
            eid,
            held["revision"],
            "article",
            dict(edited, title=edited["title"] + "締切後"),
            "締切後",
        )
    clock.at = saved_time

    # 4) Tampered item digest after edit_article triggers REVISION_MISMATCH -> HELD without model call.
    edited2 = dict(edited, title=edited["title"] + "2")
    revision.edit(desk, eid, held["revision"], "article", edited2, "再修正")
    tampered = store.get("NEWS", eid)
    tampered["item"] = dict(tampered["item"], title="改ざんタイトル")
    store.commit(tampered)
    called.clear()
    assert revision.recheck(desk, due) == {"state": "HELD"}
    assert store.get("NEWS", eid)["issue"] == "REVISION_MISMATCH" and not called

    # 5) Stopped article cannot be edited -> PURPOSE_DENIED.
    clock.at = minute(due, 6, 0)
    monkeypatch.setattr(revision, "is_article_stopped", lambda s, i: i == eid)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        revision.edit(desk, eid, store.get("NEWS", eid)["revision"], "article", edited2, "停止後")


# ---------------------------------------------------------------------------
# 3. #176 Review/publication limits, 06:45 cutoff, carryover, 7-day freshness, reapproval
# ---------------------------------------------------------------------------


def test_approval_cutoff_0645_jst_carry_and_7day_freshness_boundaries(isolated):
    store, clock = isolated
    due = date(2026, 12, 24)  # WEEK_FIRST & >= CARRY_FIRST
    next_day = due + timedelta(days=1)
    clock.at = minute(due, 6, 45)
    permit = runtime.active(store, clock.now())
    desk = Desk(store, clock, permit)

    # Row without carry: approval_cutoff == due 06:45:00 JST.
    pub_at = millis(minute(due, 7) - timedelta(hours=10))
    row_no_carry = _make_approved_row(
        "1" * 64,
        due=due,
        published_at=pub_at,
        approved_at=millis(clock.now()),
        grant=permit.grant,
        freshness_version=early.WEEK_VERSION,
        state="READY",
        revision_no=None,
    )
    row_no_carry_late = _make_approved_row(
        "2" * 64,
        due=due,
        published_at=pub_at,
        approved_at=millis(clock.now()),
        grant=permit.grant,
        freshness_version=early.WEEK_VERSION,
        state="READY",
        revision_no=None,
    )
    # Row WITH valid carry_until (= review_until + 86400).
    carry_sec = early.carry_limit(due, "early", permit.until)
    assert carry_sec == row_no_carry["review_until"] + 86400
    row_carry = _make_approved_row(
        "3" * 64,
        due=due,
        published_at=pub_at,
        approved_at=millis(clock.now()),
        grant=permit.grant,
        freshness_version=early.WEEK_VERSION,
        carry_until=carry_sec,
        state="READY",
        revision_no=None,
    )
    row_carry_late = _make_approved_row(
        "4" * 64,
        due=due,
        published_at=pub_at,
        approved_at=millis(clock.now()),
        grant=permit.grant,
        freshness_version=early.WEEK_VERSION,
        carry_until=carry_sec,
        state="READY",
        revision_no=None,
    )
    store.commit(row_no_carry, row_no_carry_late, row_carry, row_carry_late)

    assert approval_cutoff(row_no_carry) == minute(due, 6, 45)
    assert approval_cutoff(row_carry) == minute(next_day, 6, 45)

    # Exact 06:45:00 JST succeeds for row_no_carry.
    desk.decide(
        "1" * 64,
        1,
        "approve",
        "締切ちょうど",
        confirmed=True,
        confirmed_article_format="legacy",
    )
    assert store.get("NEWS", "1" * 64)["state"] == "APPROVED"

    # 06:45:01 JST fails WINDOW_CLOSED for row without carry, while row WITH carry shows carried=True.
    clock.at = minute(due, 6, 45) + timedelta(seconds=1)
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        desk.decide(
            "2" * 64,
            1,
            "approve",
            "1秒超過",
            confirmed=True,
            confirmed_article_format="legacy",
        )
    admin_by_id = {a["id"]: a for a in desk.admin()}
    assert admin_by_id["2" * 64]["approval_closed"] is True
    assert admin_by_id["3" * 64]["carried"] is True
    assert admin_by_id["3" * 64]["approval_day"] == next_day.isoformat()
    assert admin_by_id["3" * 64]["approval_closed"] is False

    # Carried row succeeds at exact next_day 06:45:00 JST and fails at 06:45:01 JST.
    clock.at = minute(next_day, 6, 45)
    desk.decide(
        "3" * 64,
        1,
        "approve",
        "繰越締切ちょうど",
        confirmed=True,
        confirmed_article_format="legacy",
    )
    assert store.get("NEWS", "3" * 64)["state"] == "APPROVED"

    clock.at = minute(next_day, 6, 45) + timedelta(seconds=1)
    with pytest.raises(Hold, match="WINDOW_CLOSED"):
        desk.decide(
            "4" * 64,
            1,
            "approve",
            "繰越1秒超過",
            confirmed=True,
            confirmed_article_format="legacy",
        )

    # 7-day (168h) freshness boundary: inclusive at published_at + 168h, stale at +1ms.
    # Also on due+1 without valid carry (or due+2), WEEK_VERSION falls back to MAX_AGE (72h).
    release_due = minute(due, 7)
    week_edge = _make_approved_row(
        "5" * 64,
        due=due,
        published_at=millis(release_due) - 168 * 3600_000,
        approved_at=millis(minute(due, 6, 45)),
        grant=permit.grant,
        freshness_version=early.WEEK_VERSION,
    )
    assert early.publication_age(week_edge, due) == 168 * 3600_000
    assert in_issue(week_edge, release_due, week_edge["approved_at"]) is True
    assert (
        in_issue(week_edge, release_due + timedelta(milliseconds=1), week_edge["approved_at"])
        is False
    )
    # Without valid READY carry_until (it is APPROVED), due+1 reverts to MAX_AGE (72h).
    assert early.publication_age(week_edge, next_day) == early.MAX_AGE
    assert in_issue(week_edge, minute(next_day, 7), week_edge["approved_at"]) is False

    # Carry invalidation when carry_until exceeds published_at + max_age or deadline <= carry_until.
    too_old = dict(row_carry, published_at=carry_sec * 1000 - 168 * 3600_000 - 1)
    assert early.carry_deadline(too_old) is None
    past_deadline = dict(row_carry, deadline=carry_sec * 1000)
    assert early.carry_deadline(past_deadline) is None


def test_review_and_publication_limits_daily_vs_early_vs_manual_and_carryover(
    isolated, monkeypatch
):
    base, clock = isolated
    # 1) Quota comparison: early (<12/23 -> 3, >=12/23 -> 5) vs manual (review=20, pub=None).
    clock.at = datetime(2026, 12, 22, 16, 0, tzinfo=JST)
    early_permit = runtime.active(base, clock.now())
    early_desk = Desk(base, clock, early_permit)
    assert early_desk.review_limit(date(2026, 12, 22)) == 3
    assert early_desk.publication_limit(date(2026, 12, 22)) == 3
    assert early_desk.review_limit(date(2026, 12, 23)) == 5
    assert early_desk.publication_limit(date(2026, 12, 23)) == 5

    clock.at = datetime(2027, 1, 15, 10, 0, tzinfo=JST)
    run = begin(isolated, monkeypatch, day=date(2027, 1, 15))
    w_store, w_sim, w_permit = shared_run.session(run)
    manual_desk = Desk(w_store, w_sim, w_permit)
    assert manual_desk.review_limit(date(2027, 1, 15)) == 20
    assert manual_desk.publication_limit(date(2027, 1, 15)) is None

    # 2) prepare_issue: 6 approved rows -> daily (limit=3) publishes top 3 & carries 3;
    #    manual (limit=None) publishes all 6 with carry=0; post-cutoff approval excluded.
    day1 = date(2027, 2, 10)
    day2 = day1 + timedelta(days=1)
    release1 = minute(day1, 7)
    cutoff1 = minute(day1, 6, 45)
    pub_fresh = millis(release1) - 10 * 3600_000
    night = dict(pk="NIGHT", sk=day1.isoformat(), grant=GRANT, state="DONE")

    rows = [
        _make_approved_row(
            f"{i:064x}",
            due=day1,
            published_at=pub_fresh - i * 1000,
            approved_at=millis(cutoff1),
            grant=GRANT,
            freshness_version=early.WEEK_VERSION,
        )
        for i in range(1, 7)
    ]
    # Add a 7th row approved 1ms AFTER cutoff (06:45:00.001) -> pending, not published.
    late_row = _make_approved_row(
        f"{7:064x}",
        due=day1,
        published_at=pub_fresh,
        approved_at=millis(cutoff1) + 1,
        grant=GRANT,
        freshness_version=early.WEEK_VERSION,
    )
    # Add an 8th row whose freshness is 168h today (will expire before tomorrow's 72h fallback) -> age_overflow.
    aging_row = _make_approved_row(
        f"{8:064x}",
        due=day1,
        published_at=millis(release1) - 100 * 3600_000,
        approved_at=millis(cutoff1),
        grant=GRANT,
        strength="弱",
        freshness_version=early.WEEK_VERSION,
    )

    all_rows = [*rows, late_row, aging_row]

    # Daily cap = 3
    daily_issue, daily_changes = prepare_issue(all_rows, night, release1, GRANT, limit=3)
    assert len(daily_issue["ids"]) == 3 and len(daily_changes) == 3
    assert daily_issue["pending"] == 1  # late_row
    assert daily_issue["carry"] == 3  # remaining 3 fresh rows
    assert daily_issue["age_overflow"] == 1  # aging_row
    snap_daily = daily_issue["publication_snapshot"]
    assert (snap_daily["version"], snap_daily["publication_limit"]) == (1, 3)
    assert publication_metrics(daily_issue)["publication_integrity"] == "OK"

    # Carryover to day2: remaining 3 fresh rows (plus late_row now before day2 cutoff) are published.
    published_ids = set(daily_issue["ids"])
    day2_candidates = [r for r in all_rows if r["sk"] not in published_ids]
    night2 = dict(pk="NIGHT", sk=day2.isoformat(), grant=GRANT, state="DONE")
    day2_issue, _ = prepare_issue(day2_candidates, night2, minute(day2, 7), GRANT, limit=3)
    assert len(day2_issue["ids"]) == 3
    assert aging_row["sk"] not in day2_issue["ids"] and day2_issue["stale"] == 1

    # Manual publish_all_approved (limit=None): publishes all 7 eligible rows (6 fresh + aging_row).
    manual_issue, manual_changes = prepare_issue(all_rows, night, release1, GRANT, limit=None)
    assert len(manual_issue["ids"]) == 7 and len(manual_changes) == 7
    assert manual_issue["carry"] == 0 and "age_overflow" not in manual_issue
    snap_man = manual_issue["publication_snapshot"]
    assert (snap_man["version"], snap_man["publication_limit"]) == (2, None)
    assert publication_metrics(manual_issue)["publication_integrity"] == "OK"


def test_occupied_excludes_rejected_and_hidden_only():
    day = "2027-02-10"
    rows = [
        dict(due=day, state="READY"),
        dict(due=day, state="APPROVED"),
        dict(due=day, state="RECHECK"),
        dict(due=day, state="REWRITE"),
        dict(due=day, state="HELD"),
        dict(due=day, state="PUBLISHED"),
        dict(due=day, state="REJECTED"),
        dict(due=day, state="HIDDEN"),
        dict(due="2027-02-09", state="READY"),
    ]
    assert occupied(rows, day) == 6


def test_reapproval_propose_and_decide_conditions(isolated, monkeypatch):
    base, clock = isolated
    due = date(2027, 1, 15)
    clock.at = datetime(2027, 1, 15, 6, 0, tzinfo=JST)
    eid = "a" * 64
    built = []

    def setup_row(setup):
        row = _build_release_article(
            eid, grant=setup["grant"], plan=setup["discovery_plan"], state="READY"
        )
        row["due"] = due.isoformat()
        row["review_until"] = millis(minute(due, 7, 15)) // 1000
        row["release"]["rights"]["day"] = due.isoformat()
        row["release"]["rights"]["review_until"] = row["review_until"]
        row["release"]["rights"]["until"] = millis(clock.at + timedelta(days=30))
        row["published_at"] = millis(minute(due, 7) - timedelta(hours=10))
        row["proof_binding"] = proof_binding(row)
        built.append(row)

    # 1) Start UNPINNED run, approve row (no target in approval), verify propose() is None unpinned.
    run = begin(isolated, monkeypatch, day=due, setup=setup_row)
    store, sim, permit = shared_run.session(run)
    setup = store.get("SETUP", "READY")
    rights = built[0]["release"]["rights"]
    setup.update(
        primary_approvals=[rights["approval"]],
        release_grants={rights["approval"]: digest(encoded(rights))},
    )
    store.commit(setup, built[0])
    sim.at = minute(due, 6, 0)
    unpinned_desk = Desk(store, sim, permit)
    assert unpinned_desk.target is None
    unpinned_desk.decide(
        eid, 1, "approve", "初回承認", confirmed=True, confirmed_article_format="legacy"
    )
    approved_row = store.get("NEWS", eid)
    assert approved_row["state"] == "APPROVED" and is_approved(approved_row)
    assert reapproval.propose(unpinned_desk, approved_row, sim.now()) is None

    # 2) Pin the ledger: now desk.target is set -> propose() offers TARGET_CHANGED reapproval!
    pinned_run = pin(isolated, monkeypatch, run)
    p_store, p_sim, p_permit = shared_run.session(pinned_run)
    p_sim.at = minute(due, 6, 10)
    p_desk = Desk(p_store, p_sim, p_permit)
    assert p_desk.target == dict(ledger=RUN, run=RUN, readers="owner")

    row = p_store.get("NEWS", eid)
    offer = reapproval.propose(p_desk, row, p_sim.now())
    assert offer is not None and offer.view["reason"] == reapproval.TARGET_CHANGED

    # Invalidation conditions: past 06:45 cutoff, missing facts, tampered log -> propose() is None.
    assert reapproval.propose(p_desk, row, minute(due, 6, 45) + timedelta(seconds=1)) is None
    no_facts = deepcopy(row)
    no_facts["evidence"]["facts"] = []
    assert reapproval.propose(p_desk, no_facts, p_sim.now()) is None
    bad_log = deepcopy(row)
    bad_log["operator_log"] = []
    assert reapproval.propose(p_desk, bad_log, p_sim.now()) is None

    # Wrong confirmation hash -> REVISION_MISMATCH; confirmed=False -> REVIEW_REQUIRED.
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        p_desk.decide(
            eid,
            row["revision"],
            "approve",
            "誤確認",
            confirmed=True,
            confirmed_article_format="legacy",
            reapproval_confirmation="0" * 64,
        )
    with pytest.raises(Hold, match="REVIEW_REQUIRED"):
        p_desk.decide(
            eid,
            row["revision"],
            "approve",
            "未確認",
            confirmed=False,
            confirmed_article_format="legacy",
            reapproval_confirmation=offer.view["confirmation"],
        )

    # Valid reapproval binds new target; subsequent propose() returns None (same target).
    p_desk.decide(
        eid,
        row["revision"],
        "approve",
        "再承認確認済み",
        confirmed=True,
        confirmed_article_format="legacy",
        reapproval_confirmation=offer.view["confirmation"],
    )
    reapproved = p_store.get("NEWS", eid)
    assert reapproved["approval"]["target"] == p_desk.target
    assert reapproval.propose(p_desk, reapproved, p_sim.now()) is None

    # Article-stopped row on pinned ledger is also refused by propose().
    stop_rows, _ = article_stop_write(p_store, eid, millis(clock.now()))
    assert stop_rows
    p_store.run.base.commit(*stop_rows)
    assert reapproval.propose(p_desk, row, p_sim.now()) is None
