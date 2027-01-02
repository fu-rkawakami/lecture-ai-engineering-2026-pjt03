"""Stage 3a-2: manual pinned ledger material revocation (4-way atomic sync & SOURCE# STOP)."""

from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from manual_case import RUN, begin, current, pin
from test_approval_target import NEXT_DAY, A, B, decide, desk, move, prepare, publish
from test_article_stop import EVIDENCE, OTHER_LEDGER, all_read_items, raw_item
from test_early_operations import isolated as isolated
from test_manual_job import TOKEN, _seed_send_row
from test_manual_visibility import DUE_DAY, END, NOW, _build_release_article, _sample_question
from test_operations import call, registration
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict, Store, pack, unpack
from pjt03.common.clock import JST, millis, slot_id
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.common.rehearsal import RETENTION
from pjt03.daily import early, followup, jobs, reapproval
from pjt03.daily.approval import article_seal, proof_binding
from pjt03.daily.desk import Desk, minute
from pjt03.daily.read_model import (
    any_source_stopped,
    article_stop_row,
    is_source_stopped,
    read_pk,
    source_digests_for_rights,
    source_stop_row,
    source_stop_sk,
)
from pjt03.daily.recovery import resolve
from pjt03.discovery import cloud_notes as cloud
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.operations import (
    bulletin_updates,
    cloud_updates,
    discovery,
    feed_rules,
    fulltext,
    manual,
    manual_job,
    record_updates,
    releases,
    shared_io,
    shared_run,
)
from pjt03.operations.owner_window import CURRENT, Window
from pjt03.reader.contract import ApiError
from pjt03.reader.daily import entry_version

REAL_NOW = datetime(2027, 2, 1, 14, 30, tzinfo=JST)
FEED_URL = "https://example.org/releases/rss.xml"
FEED_PREFIX = "https://example.org/releases/"
BASIS_URL = "https://example.org/terms"
FULLTEXT_EVENT = "c" * 64
FULLTEXT_VERSION = "d" * 64
FULLTEXT_URL = "https://developers.cloudflare.com/changelog/post/2026-12-20-workers-ai/"


def _feed_payload(*, feed=FEED_URL, prefix=FEED_PREFIX, until="2027-02-28", **extra):
    return dict(
        action="add",
        confirmed=True,
        feed=feed,
        prefix=prefix,
        issuer="Example Labs",
        product="SampleModel",
        hub_org="",
        interval=3600,
        basis=BASIS_URL,
        draft_basis=BASIS_URL,
        until=until,
        **extra,
    )


def _cloud_feed_payload(*, until="2027-02-28"):
    return dict(
        action="add",
        confirmed=True,
        feed=cloud.FEED,
        prefix="https://docs.cloud.google.com/gemini-enterprise-agent-platform/",
        issuer=cloud.ISSUER,
        product="Gemini",
        hub_org="",
        interval=3600,
        basis=cloud.BASIS,
        draft_basis=cloud.DRAFT_BASIS,
        until=until,
    )


def _spy_transact(client, monkeypatch):
    calls = []
    orig = client.transact_write_items

    def wrapped(**kwargs):
        calls.append(kwargs["TransactItems"])
        return orig(**kwargs)

    monkeypatch.setattr(client, "transact_write_items", wrapped)
    return calls


def _put_scoped_row(store, row):
    saved = dict(row, pk=store.partition(row["pk"]))
    if "retention_until" in row:
        saved["expires_at"] = row["retention_until"]
    store.client.put_item(TableName=store.table, Item=pack(saved))


def _seed_release_news(
    store,
    event_id,
    *,
    grant,
    plan,
    target,
    state="APPROVED",
    rights_extra=None,
    due=DUE_DAY,
    with_question=False,
    issue_day=None,
    rank=1,
):
    row = _build_release_article(
        event_id,
        grant=grant,
        plan=plan,
        state="READY",
        with_question=with_question,
    )
    row["due"] = due.isoformat()
    row["review_until"] = millis(minute(due, 7, 15)) // 1000
    row["published_at"] = millis(minute(due - timedelta(days=1), 12))
    row["retention_until"] = int((NOW + RETENTION).timestamp())
    row["release"]["rights"]["day"] = due.isoformat()
    row["release"]["rights"]["review_until"] = row["review_until"]
    if rights_extra:
        row["release"]["rights"].update(rights_extra)
    rights = row["release"]["rights"]
    setup = store.get("SETUP", "READY")
    setup.setdefault("release_grants", {})[rights["approval"]] = digest(encoded(rights))
    setup.setdefault("primary_approvals", []).append(rights["approval"])
    store.commit(setup)
    if state in ("APPROVED", "PUBLISHED"):
        row["state"] = state
        row["approved_at"] = millis(minute(due - timedelta(days=1), 20))
        row["approval"] = dict(
            target=target,
            first=due.isoformat(),
            last=due.isoformat(),
            at=millis(NOW),
            until=millis(END),
        )
        if state == "PUBLISHED":
            day_str = (issue_day or due).isoformat()
            row["listed"] = day_str
            row["published_revision"] = 1
            row["rank"] = rank
        row["seal"] = article_seal(row)
    else:
        row["proof_binding"] = proof_binding(row)
    row["revision"] = 1
    _put_scoped_row(store, row)
    return row


def _assert_3way_synced(isolated, *, expect_paused=False):
    base, clock = isolated
    run = manual.current(base, clock, "owner", stopped=True)
    owner_setup = run.base.get("SETUP", "READY")
    scoped_setup = run.base.get(run.base.prefix + "SETUP", "READY")
    scoped_setup = dict(until=None) | scoped_setup
    assert ("paused" in owner_setup) is expect_paused
    assert "paused" not in scoped_setup
    assert manual.rules(owner_setup) == manual.rules(dict(scoped_setup, pk="SETUP"))
    assert run.marker["rules"] == digest(encoded(manual.rules(owner_setup)))
    return run, owner_setup, scoped_setup


def test_feed_rule_revoke_is_4way_atomic_and_blocks_all_reads_and_forward_ops(
    isolated, monkeypatch
):
    base, clock = isolated
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    clock.at = REAL_NOW
    run = current(isolated)
    store, sim, permit = shared_run.session(run)

    # 1. Add feed rule via manage(add): 3-way sync, no STOP.
    rule_key = feed_rules.manage(run, sim, _feed_payload())
    assert len(rule_key) == 64
    run, owner_setup, scoped_setup = _assert_3way_synced(isolated, expect_paused=False)
    assert rule_key in owner_setup["feed_rules"]
    assert rule_key in scoped_setup["feed_rules"]
    assert all_read_items(base) == []

    # 2. Publish one release article A bound to rule_key + one normal article B in same issue.
    store, sim, permit = shared_run.session(run)
    # Remove default A row and replace with release row bound to rule_key (with unapproved question).
    store.client.delete_item(
        TableName=store.table, Key=pack({"pk": store.partition("NEWS"), "sk": A})
    )
    a_seeded = _seed_release_news(
        store,
        A,
        grant=permit.grant,
        plan=owner_setup["discovery_plan"],
        target=run.target,
        state="APPROVED",
        rights_extra={"rule_id": rule_key},
        due=DUE_DAY,
        with_question=False,
    )
    a_seeded["item"]["question"] = _sample_question()
    a_seeded["seal"] = article_seal(a_seeded)
    _put_scoped_row(store, a_seeded)
    decide(isolated, "approve", B)
    publish(isolated)

    # Confirm both A and B are visible and A's question is schedulable before revocation.
    d_before = desk(isolated)
    items_before, _ = d_before.listing()
    assert {i["id"] for i in items_before} == {A, B}
    a_view, _ = d_before.publication(A)
    assert a_view["id"] == A
    a_entry_version = entry_version(a_view)
    assert d_before._question_day(d_before.store.get("NEWS", A), d_before.now()) is not None

    # 3. Revoke feed rule while advancing real clock to REAL_NOW + 5m (distinct from business clock).
    revoke_real_at = REAL_NOW + timedelta(minutes=5)
    clock.at = revoke_real_at
    run = current(isolated)
    _, sim_rev, _ = shared_run.session(run)
    tx_calls = _spy_transact(base.client, monkeypatch)
    revoked_id = feed_rules.manage(run, sim_rev, {"action": "remove", "id": rule_key})
    assert revoked_id == rule_key

    # Verify single 4-way atomic transaction with 4 distinct physical keys and no duplicates.
    assert len(tx_calls) == 1
    tx = tx_calls[0]
    assert len(tx) == 4
    phys_keys = []
    for entry in tx:
        op = entry.get("Put") or entry.get("ConditionCheck")
        assert op is not None
        item = unpack(op["Item"]) if "Item" in op else unpack(op["Key"])
        phys_keys.append((item["pk"], item["sk"]))
    assert len(phys_keys) == len(set(phys_keys)) == 4
    expected_stop_pk = read_pk(RUN, "STOP")
    assert set(phys_keys) == {
        CURRENT,
        (f"SIM#{RUN}#OWNER_SETUP", "READY"),
        (f"SIM#{RUN}#SETUP", "READY"),
        (expected_stop_pk, source_stop_sk(rule_key)),
    }

    # Verify raw STOP item: strictly 4 attributes, real clock ms (not business clock), zero TTL.
    stop_item = raw_item(base, expected_stop_pk, source_stop_sk(rule_key))
    assert set(stop_item) == {"pk", "sk", "revision", "stopped_at"}
    assert stop_item["revision"] == 1
    assert stop_item["stopped_at"] == millis(revoke_real_at)
    assert stop_item["stopped_at"] != millis(sim_rev.now())
    assert "expires_at" not in stop_item and "retention_until" not in stop_item

    # Verify 3-way sync after revoke.
    _, owner_after, scoped_after = _assert_3way_synced(isolated, expect_paused=False)
    assert rule_key not in owner_after.get("feed_rules", {})
    assert rule_key not in scoped_after.get("feed_rules", {})

    # 4. Immediate read blocking across reader API, listing, publication, admin, and interest.
    d_after = desk(isolated)
    assert is_source_stopped(d_after.store, rule_key)
    items_after, _ = d_after.listing()
    assert [i["id"] for i in items_after] == [B]
    with pytest.raises(Hold, match="UNAVAILABLE"):
        d_after.publication(A)
    assert A not in {i["id"] for i in d_after.admin()}

    # Reader HTTP endpoints hide A and keep B.
    assert [i["entry_id"] for i in call(isolated, "v1/news")["items"]] == [B]
    with pytest.raises(ApiError) as exc_detail:
        call(isolated, f"v1/news/{A}")
    assert exc_detail.value.status == 404
    with pytest.raises(ApiError) as exc_interest:
        call(
            isolated,
            f"v1/news/{A}/interest",
            {"entry_version": a_entry_version, "interested": True},
        )
    assert exc_interest.value.status == 404

    # 5. Even if SETUP still had rule_key (tamper), STOP alone blocks reads and forward ops!
    raw_scoped = raw_item(base, f"SIM#{RUN}#SETUP", "READY")
    raw_scoped["feed_rules"] = {rule_key: owner_setup["feed_rules"][rule_key]}
    base.client.put_item(TableName=base.table, Item=pack(raw_scoped))

    d_tampered = desk(isolated)
    # Spy on get_item to confirm ConsistentRead=True for STOP lookup.
    get_calls = []
    orig_get = base.client.get_item

    def spy_get(**kwargs):
        get_calls.append(kwargs)
        return orig_get(**kwargs)

    monkeypatch.setattr(base.client, "get_item", spy_get)
    assert [i["id"] for i in d_tampered.listing()[0]] == [B]
    stop_gets = [
        c
        for c in get_calls
        if unpack(c["Key"]) == {"pk": expected_stop_pk, "sk": source_stop_sk(rule_key)}
    ]
    assert stop_gets and all(c.get("ConsistentRead") is True for c in stop_gets)

    with pytest.raises(Hold, match="UNAVAILABLE"):
        d_tampered.publication(A)
    assert A not in {i["id"] for i in d_tampered.admin()}
    assert d_tampered._question_day(d_tampered.store.get("NEWS", A), d_tampered.now()) is None

    # Forward ops on A blocked: approve_question, enqueue, reapproval.propose, followup._refill.
    a_row = d_tampered.store.get("NEWS", A)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        d_tampered.decide(A, a_row["revision"], "approve_question", "設問承認")
    c_new_id = "9" * 64
    dummy_rel_event = SimpleNamespace(
        event_id=c_new_id,
        lead=SimpleNamespace(source=SimpleNamespace(source_id="official")),
    )
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        d_tampered.enqueue(
            DUE_DAY,
            dummy_rel_event,
            {"status": "DRAFT", "event_id": c_new_id},
            release=a_row["release"],
        )
    reapproval_checked = []
    monkeypatch.setattr(
        reapproval, "_for_another_target", lambda *a, **kw: reapproval_checked.append(1) or True
    )
    assert reapproval.propose(d_tampered, dict(a_row, state="APPROVED"), d_tampered.now()) is None
    assert reapproval_checked == []

    # followup._refill skips source-stopped spare row with 0 AI calls.
    c_id = "8" * 64
    spares_key = f"SPARES#{DUE_DAY}"
    d_tampered.store.commit(
        dict(
            pk="CACHE",
            sk=spares_key,
            grant=d_tampered.permit.grant,
            expires_at=millis(minute(DUE_DAY, 23, 59)) // 1000,
            entries=[dict(sk=c_id, due=str(DUE_DAY), release=a_row["release"])],
        )
    )
    ai_calls = []
    monkeypatch.setattr(followup, "_generate", lambda *a, **kw: ai_calls.append((a, kw)))
    rejected_marker = dict(a_row, sk="7" * 64, state="REJECTED")
    assert followup._refill(d_tampered, DUE_DAY, [rejected_marker]) is None
    assert ai_calls == []
    assert d_tampered.store.get("CACHE", spares_key)["entries"] == []

    # ReleaseCalls.validate rejects stopped source even when allowed() passes.
    dummy_approval = SimpleNamespace(fingerprint=a_row["release"]["rights"]["approval"])
    dummy_journal = SimpleNamespace(
        runs=SimpleNamespace(store=d_tampered.store),
        permit=d_tampered.permit,
        editorial_inputs=lambda *a, **kw: None,
    )
    rc = releases.ReleaseCalls(
        d_tampered, DUE_DAY, dummy_journal, dummy_approval, a_row["release"]["rights"]
    )
    dummy_event = SimpleNamespace(event_id=A)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        rc.validate(dummy_event, d_tampered.now())

    # 6. Check order: absent STOP never bypasses missing permissions (bad seal on READ#NEWS fails).
    from pjt03.daily.read_model import read_news_sk

    b_row = d_tampered.store.get("NEWS", B)
    news_pk = read_pk(RUN, "NEWS")
    b_read_sk = read_news_sk(B, b_row["published_revision"], question=False)
    b_read_orig = raw_item(base, news_pk, b_read_sk)
    base.client.put_item(TableName=base.table, Item=pack(dict(b_read_orig, seal="0" * 64)))
    with pytest.raises(Hold, match="UNAVAILABLE"):
        d_tampered.publication(B)
    # Restore READ#NEWS/B.
    base.client.put_item(TableName=base.table, Item=pack(b_read_orig))

    # 7. Malformed digest in rights fails closed.
    assert source_digests_for_rights({"rule_id": "not-hex"}) is None
    assert any_source_stopped(d_tampered.store, {"rule_id": "not-hex"}, is_rights=True) is True
    assert any_source_stopped(d_tampered.store, {"bulletin": "gcp"}, is_rights=True) is True
    assert any_source_stopped(d_tampered.store, {"record_grant": 123}, is_rights=True) is True
    assert any_source_stopped(d_tampered.store, {"document": None}, is_rights=True) is True
    assert any_source_stopped(d_tampered.store, {"garden_grant": "short"}, is_rights=True) is True

    # 8. Takedowns (hide, reject, recovery.resolve) are NOT blocked by SOURCE# STOP!
    # Put a READY release row D bound to stopped rule_key and reject it.
    d_id = "7" * 64
    d_row = _seed_release_news(
        d_tampered.store,
        d_id,
        grant=d_tampered.permit.grant,
        plan=owner_setup["discovery_plan"],
        target=d_tampered.target,
        state="READY",
        rights_extra={"rule_id": rule_key},
        due=DUE_DAY,
    )
    d_tampered.decide(d_id, d_row["revision"], "reject", "素材取消後の却下", confirmed=True)
    assert d_tampered.store.get("NEWS", d_id)["state"] == "REJECTED"

    # Hide published A via Desk.decide -> succeeds and also writes ARTICLE#A STOP!
    d_tampered.decide(A, a_row["revision"], "hide", "素材取消後の取り下げ", confirmed=True)
    assert d_tampered.store.get("NEWS", A)["state"] == "HIDDEN"

    # Emergency hide via recovery.resolve on another published release row E bound to stopped rule_key.
    e_id = "6" * 64
    e_row = _seed_release_news(
        d_tampered.store,
        e_id,
        grant=d_tampered.permit.grant,
        plan=owner_setup["discovery_plan"],
        target=d_tampered.target,
        state="PUBLISHED",
        rights_extra={"rule_id": rule_key},
        due=DUE_DAY,
        rank=3,
    )
    resolve(
        d_tampered.store,
        d_tampered.now(),
        dict(action="hide", id=e_id, revision=e_row["revision"], evidence=EVIDENCE),
    )
    assert d_tampered.store.get("NEWS", e_id)["state"] == "HIDDEN"


def test_all_five_source_grant_types_add_revoke_and_no_resurrection(isolated, monkeypatch):
    base, clock = isolated
    clock.at = REAL_NOW
    run = begin(isolated, monkeypatch, day=date(2026, 12, 24), bulletins=())
    run = pin(isolated, monkeypatch, run)
    manual.switch(base, clock, "owner", RUN, enabled=True)
    run = current(isolated)
    _, sim, _ = shared_run.session(run)
    stop_partition = read_pk(RUN, "STOP")

    # --- 1. feed_rules: add -> revoke -> shorten/new succeeds; stopped key rejected ---
    cloud_key = feed_rules.manage(run, sim, _cloud_feed_payload(until="2027-02-28"))
    _assert_3way_synced(isolated)
    run = current(isolated)

    # --- 5. garden_grant: add_garden -> revoke_garden -> resurrection rejected ---
    garden_key = cloud_updates.add_garden(run, cloud_key)
    assert len(garden_key) == 64
    run, owner_s, scoped_s = _assert_3way_synced(isolated)
    assert owner_s["garden_grant"] == scoped_s["garden_grant"]

    revoked_garden = cloud_updates.revoke_garden(run)
    assert revoked_garden == garden_key
    run, owner_s, scoped_s = _assert_3way_synced(isolated)
    assert "garden_grant" not in owner_s and "garden_grant" not in scoped_s
    g_stop = raw_item(base, stop_partition, source_stop_sk(garden_key))
    assert set(g_stop) == {"pk", "sk", "revision", "stopped_at"}
    assert g_stop["stopped_at"] == millis(REAL_NOW)

    # Resurrecting garden_grant on the SAME cloud_key produces identical digest -> rejected!
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        cloud_updates.add_garden(run, cloud_key)

    # Now revoke the cloud feed rule and re-register with a shorter until -> new rule_key & new garden_key!
    feed_rules.manage(run, sim, {"action": "remove", "id": cloud_key})
    assert raw_item(base, stop_partition, source_stop_sk(cloud_key))["revision"] == 1
    run = current(isolated)
    clock.at = REAL_NOW + timedelta(seconds=10)
    _, sim2, _ = shared_run.session(run)
    new_cloud_key = feed_rules.manage(run, sim2, _cloud_feed_payload(until="2027-02-15"))
    assert new_cloud_key != cloud_key
    run = current(isolated)
    new_garden_key = cloud_updates.add_garden(run, new_cloud_key)
    assert new_garden_key != garden_key

    # Pre-populated STOP blocks feed_rules.manage(add) with identical rule_key (no resurrection).
    run = current(isolated)
    owner_now = run.check()
    _, sim_dup, _ = shared_run.session(run)
    dup_payload = _feed_payload(until="2027-02-20")
    predicted_rule = dict(
        **{k: dup_payload[k] for k in feed_rules._fields(dup_payload).split()},
        reviewed=sim_dup.now().astimezone(JST).date().isoformat(),
        registered_at=millis(sim_dup.now().astimezone(JST)),
        grant=run.permit.grant,
        plan=digest(encoded(owner_now["discovery_plan"])),
        revision=owner_now["revision"],
    )
    predicted_key = feed_rules._key(predicted_rule)
    run.base.commit(source_stop_row(run, predicted_key, millis(clock.now()), pk=stop_partition))
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        feed_rules.manage(run, sim_dup, dup_payload)

    # --- 2. bulletin_grants: add -> revoke -> same-time resurrection rejected -> later-time succeeds ---
    run = current(isolated)
    b_clock = SimpleNamespace(now=lambda: REAL_NOW)
    b_key = bulletin_updates.add(run, b_clock, "workers", checked=True, owner_approved=True)
    run, owner_s, scoped_s = _assert_3way_synced(isolated)
    assert owner_s["bulletin_grants"]["workers"]["key"] == b_key
    assert scoped_s["bulletin_grants"]["workers"]["key"] == b_key

    assert bulletin_updates.revoke(run, "workers", key=b_key) == b_key
    run, owner_s, scoped_s = _assert_3way_synced(isolated)
    assert "workers" not in owner_s.get("bulletin_grants", {})
    assert raw_item(base, stop_partition, source_stop_sk(b_key))["revision"] == 1

    # Same timestamp -> same key -> resurrection rejected!
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        bulletin_updates.add(run, b_clock, "workers", checked=True, owner_approved=True)

    # Later timestamp -> new key -> succeeds!
    b_clock_later = SimpleNamespace(now=lambda: REAL_NOW + timedelta(seconds=1))
    b_key2 = bulletin_updates.add(run, b_clock_later, "workers", checked=True, owner_approved=True)
    assert b_key2 != b_key
    _assert_3way_synced(isolated)

    # --- 3. record_grants: add_model_grant -> revoke (deletes key, empty falsy) -> resurrection rejected ---
    run = current(isolated)
    t_issued = millis(REAL_NOW)
    t_until = millis(REAL_NOW + timedelta(days=10))
    r_key = record_updates.add_model_grant(
        run,
        issued_at=t_issued,
        until=t_until,
        terms_and_robots_checked=True,
        release_day_verified=True,
        owner_approved=True,
    )
    run, owner_s, scoped_s = _assert_3way_synced(isolated)
    assert r_key in owner_s["record_grants"] and r_key in scoped_s["record_grants"]

    assert record_updates.revoke(run, r_key) == r_key
    run, owner_s, scoped_s = _assert_3way_synced(isolated)
    # Key must be DELETED (not marked revoked=True) so bool(record_grants) is False for manual_job.py:128.
    assert r_key not in owner_s.get("record_grants", {})
    assert not owner_s.get("record_grants")
    assert not scoped_s.get("record_grants")
    assert raw_item(base, stop_partition, source_stop_sk(r_key))["revision"] == 1

    # Same issued_at + until -> same grant_id -> resurrection rejected!
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        record_updates.add_model_grant(
            run,
            issued_at=t_issued,
            until=t_until,
            terms_and_robots_checked=True,
            release_day_verified=True,
            owner_approved=True,
        )

    # Shortening = new issued_at + shorter until -> new key -> succeeds!
    r_key2 = record_updates.add_model_grant(
        run,
        issued_at=t_issued + 1000,
        until=millis(REAL_NOW + timedelta(days=5)),
        terms_and_robots_checked=True,
        release_day_verified=True,
        owner_approved=True,
    )
    assert r_key2 != r_key
    _assert_3way_synced(isolated)

    # --- 4. fulltext_grants: add -> revoke -> same-time resurrection rejected -> shorter succeeds ---
    run = current(isolated)
    ft_end = millis(REAL_NOW + timedelta(days=10))
    f_clock = SimpleNamespace(now=lambda: REAL_NOW)
    f_key = fulltext.add(
        run,
        f_clock,
        "workers",
        FULLTEXT_EVENT,
        FULLTEXT_VERSION,
        FULLTEXT_URL,
        basis=bulletin_updates.BASIS["workers"],
        fetch_until=ft_end,
        store_until=ft_end,
        ai_until=ft_end,
        publish_until=ft_end,
        checked=True,
        owner_approved=True,
    )
    run, owner_s, scoped_s = _assert_3way_synced(isolated)
    assert owner_s["fulltext_grants"][FULLTEXT_EVENT]["key"] == f_key
    assert scoped_s["fulltext_grants"][FULLTEXT_EVENT]["key"] == f_key

    assert fulltext.revoke(run, FULLTEXT_EVENT, key=f_key) == f_key
    run, owner_s, scoped_s = _assert_3way_synced(isolated)
    assert FULLTEXT_EVENT not in owner_s.get("fulltext_grants", {})
    assert raw_item(base, stop_partition, source_stop_sk(f_key))["revision"] == 1

    # Same timestamp & deadlines -> identical key -> resurrection rejected!
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        fulltext.add(
            run,
            f_clock,
            "workers",
            FULLTEXT_EVENT,
            FULLTEXT_VERSION,
            FULLTEXT_URL,
            basis=bulletin_updates.BASIS["workers"],
            fetch_until=ft_end,
            store_until=ft_end,
            ai_until=ft_end,
            publish_until=ft_end,
            checked=True,
            owner_approved=True,
        )

    # Shortened deadlines -> new key -> succeeds!
    ft_shorter = millis(REAL_NOW + timedelta(days=3))
    f_key2 = fulltext.add(
        run,
        f_clock,
        "workers",
        FULLTEXT_EVENT,
        FULLTEXT_VERSION,
        FULLTEXT_URL,
        basis=bulletin_updates.BASIS["workers"],
        fetch_until=ft_shorter,
        store_until=ft_shorter,
        ai_until=ft_shorter,
        publish_until=ft_shorter,
        checked=True,
        owner_approved=True,
    )
    assert f_key2 != f_key
    _assert_3way_synced(isolated)

    # Multi-grant check: article with BOTH active b_key2 and stopped f_key (or vice versa) is blocked!
    store, _, _ = shared_run.session(current(isolated))
    assert (
        any_source_stopped(
            store,
            {"bulletin": "workers", "bulletin_key": b_key2, "document": f_key},
            is_rights=True,
        )
        is True
    )
    assert (
        any_source_stopped(
            store,
            {"bulletin": "workers", "bulletin_key": b_key, "document": f_key2},
            is_rights=True,
        )
        is True
    )
    assert (
        any_source_stopped(
            store,
            {"bulletin": "workers", "bulletin_key": b_key2, "document": f_key2},
            is_rights=True,
        )
        is False
    )
    assert (
        any_source_stopped(
            store, {"rule_id": new_cloud_key, "garden_grant": garden_key}, is_rights=True
        )
        is True
    )
    assert (
        any_source_stopped(
            store, {"rule_id": cloud_key, "garden_grant": new_garden_key}, is_rights=True
        )
        is True
    )
    assert (
        any_source_stopped(
            store, {"rule_id": new_cloud_key, "garden_grant": new_garden_key}, is_rights=True
        )
        is False
    )


def test_existing_source_stop_uses_expect_without_overwriting_stopped_at(isolated, monkeypatch):
    base, clock = isolated
    clock.at = REAL_NOW
    run = begin(isolated, monkeypatch, day=date(2026, 12, 24), bulletins=())
    run = pin(isolated, monkeypatch, run)
    manual.switch(base, clock, "owner", RUN, enabled=True)
    stop_partition = read_pk(RUN, "STOP")

    run = current(isolated)
    _, sim, _ = shared_run.session(run)
    rule_key = feed_rules.manage(run, sim, _cloud_feed_payload())
    run = current(isolated)
    garden_key = cloud_updates.add_garden(run, rule_key)
    run = current(isolated)
    b_key = bulletin_updates.add(
        run, SimpleNamespace(now=lambda: REAL_NOW), "workers", checked=True, owner_approved=True
    )
    run = current(isolated)
    r_key = record_updates.add_model_grant(
        run,
        issued_at=millis(REAL_NOW),
        until=millis(REAL_NOW + timedelta(days=10)),
        terms_and_robots_checked=True,
        release_day_verified=True,
        owner_approved=True,
    )
    run = current(isolated)
    ft_end = millis(REAL_NOW + timedelta(days=10))
    f_key = fulltext.add(
        run,
        SimpleNamespace(now=lambda: REAL_NOW),
        "workers",
        FULLTEXT_EVENT,
        FULLTEXT_VERSION,
        FULLTEXT_URL,
        basis=bulletin_updates.BASIS["workers"],
        fetch_until=ft_end,
        store_until=ft_end,
        ai_until=ft_end,
        publish_until=ft_end,
        checked=True,
        owner_approved=True,
    )

    # Pre-populate STOP rows at earlier timestamp T0.
    t0 = millis(REAL_NOW - timedelta(hours=2))
    run = current(isolated)
    for k in (garden_key, rule_key, b_key, r_key, f_key):
        run.base.commit(source_stop_row(run, k, t0, pk=stop_partition))

    # Advance real clock to T1 > T0; revoke all 5 and verify ConditionCheck (no Put) + stopped_at == T0.
    clock.at = REAL_NOW + timedelta(hours=3)
    actions = [
        (garden_key, lambda r: cloud_updates.revoke_garden(r)),
        (
            rule_key,
            lambda r: feed_rules.manage(
                r, shared_run.session(r)[1], {"action": "remove", "id": rule_key}
            ),
        ),
        (b_key, lambda r: bulletin_updates.revoke(r, "workers")),
        (r_key, lambda r: record_updates.revoke(r, r_key)),
        (f_key, lambda r: fulltext.revoke(r, FULLTEXT_EVENT)),
    ]
    for digest_val, fn in actions:
        tx_calls = _spy_transact(base.client, monkeypatch)
        r = current(isolated)
        assert fn(r) == digest_val
        assert len(tx_calls) == 1
        tx = tx_calls[0]
        stop_puts = [
            e for e in tx if "Put" in e and unpack(e["Put"]["Item"])["pk"] == stop_partition
        ]
        stop_checks = [
            e
            for e in tx
            if "ConditionCheck" in e
            and unpack(e["ConditionCheck"]["Key"])
            == {"pk": stop_partition, "sk": source_stop_sk(digest_val)}
        ]
        assert stop_puts == []
        assert len(stop_checks) == 1
        assert stop_checks[0]["ConditionCheck"]["ConditionExpression"] == "#rev = :rev"
        row = raw_item(base, stop_partition, source_stop_sk(digest_val))
        assert row["revision"] == 1
        assert row["stopped_at"] == t0


def test_paused_manual_run_allows_all_revokes_and_preserves_paused_and_resumes(
    isolated, monkeypatch
):
    base, clock = isolated
    clock.at = REAL_NOW
    run = begin(isolated, monkeypatch, day=date(2026, 12, 24), bulletins=())
    run = pin(isolated, monkeypatch, run)
    manual.switch(base, clock, "owner", RUN, enabled=True)

    # Register all 5 grant types while running.
    run = current(isolated)
    _, sim, _ = shared_run.session(run)
    rule_key = feed_rules.manage(run, sim, _cloud_feed_payload())
    run = current(isolated)
    garden_key = cloud_updates.add_garden(run, rule_key)
    run = current(isolated)
    b_key = bulletin_updates.add(
        run, SimpleNamespace(now=lambda: REAL_NOW), "workers", checked=True, owner_approved=True
    )
    run = current(isolated)
    r_key = record_updates.add_model_grant(
        run,
        issued_at=millis(REAL_NOW),
        until=millis(REAL_NOW + timedelta(days=10)),
        terms_and_robots_checked=True,
        release_day_verified=True,
        owner_approved=True,
    )
    run = current(isolated)
    ft_end = millis(REAL_NOW + timedelta(days=10))
    f_key = fulltext.add(
        run,
        SimpleNamespace(now=lambda: REAL_NOW),
        "workers",
        FULLTEXT_EVENT,
        FULLTEXT_VERSION,
        FULLTEXT_URL,
        basis=bulletin_updates.BASIS["workers"],
        fetch_until=ft_end,
        store_until=ft_end,
        ai_until=ft_end,
        publish_until=ft_end,
        checked=True,
        owner_approved=True,
    )

    # Pause the manual run.
    manual.switch(base, clock, "owner", RUN, enabled=False)
    paused_run = manual.current(base, clock, "owner", stopped=True)
    assert "paused" in paused_run.check(stopped=True)

    # All add operations are rejected while paused.
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        feed_rules.manage(paused_run, sim, _feed_payload())
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        bulletin_updates.add(
            paused_run,
            SimpleNamespace(now=lambda: REAL_NOW),
            "gcp",
            checked=True,
            owner_approved=True,
        )
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        record_updates.add_model_grant(
            paused_run,
            issued_at=millis(REAL_NOW) + 5000,
            until=millis(REAL_NOW + timedelta(days=5)),
            terms_and_robots_checked=True,
            release_day_verified=True,
            owner_approved=True,
        )
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        fulltext.add(
            paused_run,
            SimpleNamespace(now=lambda: REAL_NOW),
            "gcp",
            "1" * 64,
            FULLTEXT_VERSION,
            "https://docs.cloud.google.com/gemini/platform/release-notes",
            basis=bulletin_updates.BASIS["gcp"],
            fetch_until=ft_end,
            store_until=ft_end,
            ai_until=ft_end,
            publish_until=ft_end,
            checked=True,
            owner_approved=True,
        )
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        cloud_updates.add_garden(paused_run, rule_key)

    # All 5 revoke operations SUCCEED while paused, write STOP, and preserve `paused=True`!
    stop_partition = read_pk(RUN, "STOP")
    for expected_key, op in [
        (garden_key, lambda r: cloud_updates.revoke_garden(r)),
        (rule_key, lambda r: feed_rules.manage(r, sim, {"action": "remove", "id": rule_key})),
        (b_key, lambda r: bulletin_updates.revoke(r, "workers")),
        (r_key, lambda r: record_updates.revoke(r, r_key)),
        (f_key, lambda r: fulltext.revoke(r, FULLTEXT_EVENT)),
    ]:
        pr = manual.current(base, clock, "owner", stopped=True)
        assert op(pr) == expected_key
        _, owner_s, _ = _assert_3way_synced(isolated, expect_paused=True)
        assert owner_s["paused"] is True
        assert raw_item(base, stop_partition, source_stop_sk(expected_key))["revision"] == 1

    # Resume works cleanly with zero mismatch!
    manual.switch(base, clock, "owner", RUN, enabled=True)
    resumed = current(isolated)
    store, _, _ = shared_run.session(resumed)
    for k in (garden_key, rule_key, b_key, r_key, f_key):
        assert is_source_stopped(store, k)


def test_in_flight_send_token_invalidated_by_source_revoke(isolated, monkeypatch):
    base, clock = isolated
    clock.at = REAL_NOW
    run = begin(isolated, monkeypatch, day=date(2026, 12, 24), bulletins=("workers",))
    run = pin(isolated, monkeypatch, run)
    manual.switch(base, clock, "owner", RUN, enabled=True)
    run = current(isolated)
    _seed_send_row(base, run, token=TOKEN)

    # Valid before revocation.
    row, _ = manual_job._verify_send_row(base, TOKEN, clock.now(), run)
    assert row["run_id"] == RUN

    # Revoke bulletin grant -> bumps both CURRENT.revision and OWNER_SETUP.revision.
    bulletin_updates.revoke(run, "workers")
    refreshed = current(isolated)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        manual_job._verify_send_row(base, TOKEN, clock.now(), refreshed)


def _setup_feed_rule_conflict_case(
    isolated, monkeypatch, *, target_day=DUE_DAY, move_to_morning=True
):
    """Prepare a pinned manual run with A bound to a real feed rule and B as a normal article."""
    base, clock = isolated
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    clock.at = REAL_NOW
    run = current(isolated)
    _, sim, _ = shared_run.session(run)
    rule_key = feed_rules.manage(run, sim, _feed_payload())
    run = current(isolated)
    store, sim, permit = shared_run.session(run)
    owner_setup = run.check()

    store.client.delete_item(
        TableName=store.table, Key=pack({"pk": store.partition("NEWS"), "sk": A})
    )
    _seed_release_news(
        store,
        A,
        grant=permit.grant,
        plan=owner_setup["discovery_plan"],
        target=run.target,
        state="APPROVED",
        rights_extra={"rule_id": rule_key},
        due=target_day,
    )
    if target_day == DUE_DAY:
        decide(isolated, "approve", B)
    else:
        store.client.delete_item(
            TableName=store.table, Key=pack({"pk": store.partition("NEWS"), "sk": B})
        )
        _seed_release_news(
            store,
            B,
            grant=permit.grant,
            plan=owner_setup["discovery_plan"],
            target=run.target,
            state="APPROVED",
            due=target_day,
        )
    if move_to_morning:
        move(isolated, 7, 5, target_day)
    return rule_key


def _install_real_revoke_race(isolated, monkeypatch, rule_key, interrupt_at, *, target_day=DUE_DAY):
    """Trigger a real `feed_rules.manage(remove)` at the chosen point during ISSUE publish."""
    base, _ = isolated
    state = {"fired": False}

    def do_revoke():
        fresh = current(isolated)
        _, sim, _ = shared_run.session(fresh)
        feed_rules.manage(fresh, sim, {"action": "remove", "id": rule_key})

    if interrupt_at == "before_commit":
        orig_commit = Desk._commit

        def raced_commit(self, *rows, **kw):
            if not state["fired"] and rows and rows[0]["pk"] == "ISSUE":
                state["fired"] = True
                do_revoke()
            return orig_commit(self, *rows, **kw)

        monkeypatch.setattr(Desk, "_commit", raced_commit)
    elif interrupt_at == "before_extra_checks":
        orig_extra = shared_run.Scoped._extra_checks
        orig_commit = Desk._commit
        in_issue = {"active": False}

        def track_issue(self, *rows, **kw):
            flag = bool(rows and rows[0]["pk"] == "ISSUE")
            prev = in_issue["active"]
            in_issue["active"] = flag
            try:
                return orig_commit(self, *rows, **kw)
            finally:
                in_issue["active"] = prev

        def raced_extra(self):
            if in_issue["active"] and not state["fired"]:
                state["fired"] = True
                do_revoke()
            return orig_extra(self)

        monkeypatch.setattr(Desk, "_commit", track_issue)
        monkeypatch.setattr(shared_run.Scoped, "_extra_checks", raced_extra)
    elif interrupt_at == "before_transact":
        orig_tx = base.client.transact_write_items

        def raced_tx(**kwargs):
            items = kwargs.get("TransactItems", [])
            is_issue_tx = any(
                "Put" in entry
                and entry["Put"]["Item"]["pk"]["S"].endswith("#ISSUE")
                and entry["Put"]["Item"]["sk"]["S"] == target_day.isoformat()
                for entry in items
            )
            if is_issue_tx and not state["fired"]:
                state["fired"] = True
                do_revoke()
            return orig_tx(**kwargs)

        monkeypatch.setattr(base.client, "transact_write_items", raced_tx)
    else:
        raise AssertionError(f"unknown interrupt_at={interrupt_at}")
    return state


@pytest.mark.parametrize(
    "interrupt_at", ["before_commit", "before_extra_checks", "before_transact"]
)
def test_publish_skips_source_stopped_article_and_retries_on_concurrent_source_stop(
    isolated, monkeypatch, interrupt_at
):
    rule_key = _setup_feed_rule_conflict_case(isolated, monkeypatch, move_to_morning=True)
    d = desk(isolated)
    store, sim, permit = d.store, d.clock, d.permit

    # Real feed_rules.manage(remove) updates OWNER_SETUP + Scoped SETUP + CURRENT.rules + STOP.
    # jobs.tick refreshes CURRENT (rules+revision only) and retries once to publish B cleanly.
    race = _install_real_revoke_race(isolated, monkeypatch, rule_key, interrupt_at)
    with shared_io.isolated(store, sim, None):
        result = jobs.tick(store, sim, permit)
    assert race["fired"] is True
    assert result["state"] == "PUBLISHED"
    assert result["published"] == 1
    assert store.get("ISSUE", DUE_DAY.isoformat())["ids"] == [B]
    assert store.get("NEWS", B)["state"] == "PUBLISHED"
    assert store.get("NEWS", A)["state"] == "APPROVED"

    # Direct _commit on non-ISSUE protected release row raises Hold("PERMISSION_CHANGED"),
    # while direct _commit on ISSUE raises Conflict.
    if interrupt_at == "before_commit":
        d2 = desk(isolated)
        a_latest = d2.store.get("NEWS", A)
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            d2._commit(a_latest)
        night = d2.store.get("NIGHT", DUE_DAY.isoformat())
        bad_issue, bad_changes = d2.select(
            [a_latest], night, d2.now(), d2.publication_limit(DUE_DAY)
        )
        with pytest.raises(Conflict):
            d2._commit(bad_issue, *bad_changes)


@pytest.mark.parametrize(
    "interrupt_at", ["before_commit", "before_extra_checks", "before_transact"]
)
def test_advance_retries_and_finishes_on_concurrent_feed_rule_remove(
    isolated, monkeypatch, interrupt_at
):
    """End-to-end shared_run.advance survives concurrent feed_rules.manage(remove) without 409/RUNNING leak."""
    rule_key = _setup_feed_rule_conflict_case(
        isolated, monkeypatch, target_day=NEXT_DAY, move_to_morning=False
    )
    run = current(isolated)
    assert run.day == DUE_DAY

    race = _install_real_revoke_race(
        isolated, monkeypatch, rule_key, interrupt_at, target_day=NEXT_DAY
    )
    result = shared_run.advance(run, NEXT_DAY)
    assert race["fired"] is True
    assert result["state"] == "PUBLISHED"

    refreshed = current(isolated)
    assert refreshed.day == NEXT_DAY
    store, _, _ = shared_run.session(refreshed)
    assert store.get("ISSUE", NEXT_DAY.isoformat())["ids"] == [B]
    assert store.get("NEWS", B)["state"] == "PUBLISHED"
    assert store.get("NEWS", A)["state"] == "APPROVED"
    # Scheduled 07:00 slot must be finalized as PUBLISHED, never stuck in RUNNING.
    slot = store.get("SCHEDULED", slot_id(minute(NEXT_DAY, 7)))
    assert slot["state"] == "PUBLISHED"
    # Advancing the next day still works cleanly.
    following = NEXT_DAY + timedelta(days=1)
    assert shared_run.advance(current(isolated), following)["state"] == "NO_PUBLICATION"


def test_run_check_race_between_current_and_setup_recovers_on_advance(isolated, monkeypatch):
    """R-1a: real revoke between Run.check()'s CURRENT read and OWNER_SETUP read yields UNAVAILABLE and retries."""
    base, clock = isolated
    rule_key = _setup_feed_rule_conflict_case(
        isolated, monkeypatch, target_day=NEXT_DAY, move_to_morning=False
    )

    # Part A: Direct Run.check() unit checks for CURRENT -> SETUP race.
    run_unit = current(isolated)
    orig_win_get = Window.get

    # Add a throwaway rule so we can revoke it cleanly between CURRENT and SETUP reads.
    _, sim_u, _ = shared_run.session(current(isolated))
    throwaway_key = feed_rules.manage(
        current(isolated),
        sim_u,
        _feed_payload(
            feed="https://example.org/r1a-unit/rss.xml", prefix="https://example.org/r1a-unit/"
        ),
    )
    run_unit = current(isolated)
    fired_unit = False

    def race_win_get_unit(self, pk, sk):
        nonlocal fired_unit
        if self is run_unit.base and (pk, sk) == ("SETUP", "READY") and not fired_unit:
            fired_unit = True
            fresh = current(isolated)
            _, sim_inner, _ = shared_run.session(fresh)
            feed_rules.manage(fresh, sim_inner, {"action": "remove", "id": throwaway_key})
        return orig_win_get(self, pk, sk)

    monkeypatch.setattr(Window, "get", race_win_get_unit)
    with pytest.raises(ApiError) as exc_info:
        run_unit.check()
    assert fired_unit is True
    assert exc_info.value.code == "UNAVAILABLE"
    monkeypatch.setattr(Window, "get", orig_win_get)
    # Subsequent refresh() succeeds cleanly.
    run_unit.refresh()

    # Part B: Revoke + pause between CURRENT and SETUP -> check() yields UNAVAILABLE, then refresh() rejects with PERMISSION_CHANGED!
    _, sim_u2, _ = shared_run.session(current(isolated))
    throwaway_key2 = feed_rules.manage(
        current(isolated),
        sim_u2,
        _feed_payload(
            feed="https://example.org/r1a-pause/rss.xml", prefix="https://example.org/r1a-pause/"
        ),
    )
    run_pause = current(isolated)
    snap_pause = dict(run_pause.marker)
    fired_pause = False

    def race_win_get_pause(self, pk, sk):
        nonlocal fired_pause
        if self is run_pause.base and (pk, sk) == ("SETUP", "READY") and not fired_pause:
            fired_pause = True
            fresh = current(isolated)
            _, sim_inner, _ = shared_run.session(fresh)
            feed_rules.manage(fresh, sim_inner, {"action": "remove", "id": throwaway_key2})
            manual.switch(base, clock, "owner", RUN, enabled=False)
        return orig_win_get(self, pk, sk)

    monkeypatch.setattr(Window, "get", race_win_get_pause)
    with pytest.raises(ApiError) as exc_info2:
        run_pause.check()
    assert fired_pause is True
    assert exc_info2.value.code == "UNAVAILABLE"
    monkeypatch.setattr(Window, "get", orig_win_get)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        run_pause.refresh()
    assert run_pause.marker == snap_pause
    manual.switch(base, clock, "owner", RUN, enabled=True)

    # Part C: run_id switched between CURRENT and SETUP -> check() yields RUN_CHANGED (never retried).
    run_sw = current(isolated)
    orig_cur = base.get(*CURRENT)
    fired_sw = False

    def race_win_get_switch(self, pk, sk):
        nonlocal fired_sw
        if self is run_sw.base and (pk, sk) == ("SETUP", "READY") and not fired_sw:
            fired_sw = True
            base.client.put_item(
                TableName=base.table,
                Item=pack(dict(orig_cur, run_id="1" * 32, revision=orig_cur["revision"] + 1)),
            )
            return {}
        return orig_win_get(self, pk, sk)

    monkeypatch.setattr(Window, "get", race_win_get_switch)
    with pytest.raises(ApiError) as exc_info3:
        run_sw.check()
    assert fired_sw is True
    assert exc_info3.value.code == "RUN_CHANGED"
    monkeypatch.setattr(Window, "get", orig_win_get)
    base.client.put_item(TableName=base.table, Item=pack(orig_cur))

    # Part D: End-to-end shared_run.advance with real revoke between CURRENT and SETUP inside Desk._commit.
    run = current(isolated)
    orig_commit = Desk._commit
    in_issue = {"active": False}
    fired_adv = False

    def track_issue(self, *rows, **kw):
        flag = bool(rows and rows[0]["pk"] == "ISSUE")
        prev = in_issue["active"]
        in_issue["active"] = flag
        try:
            return orig_commit(self, *rows, **kw)
        finally:
            in_issue["active"] = prev

    def race_win_get_adv(self, pk, sk):
        nonlocal fired_adv
        if (
            in_issue["active"]
            and self is run.base
            and (pk, sk) == ("SETUP", "READY")
            and not fired_adv
        ):
            fired_adv = True
            fresh = current(isolated)
            _, sim_inner, _ = shared_run.session(fresh)
            feed_rules.manage(fresh, sim_inner, {"action": "remove", "id": rule_key})
        return orig_win_get(self, pk, sk)

    monkeypatch.setattr(Desk, "_commit", track_issue)
    monkeypatch.setattr(Window, "get", race_win_get_adv)
    result = shared_run.advance(run, NEXT_DAY)
    assert fired_adv is True
    assert result["state"] == "PUBLISHED"
    refreshed = current(isolated)
    assert refreshed.day == NEXT_DAY
    store, _, _ = shared_run.session(refreshed)
    assert store.get("ISSUE", NEXT_DAY.isoformat())["ids"] == [B]
    assert store.get("NEWS", B)["state"] == "PUBLISHED"
    assert store.get("NEWS", A)["state"] == "APPROVED"
    assert store.get("SCHEDULED", slot_id(minute(NEXT_DAY, 7)))["state"] == "PUBLISHED"


@pytest.mark.parametrize(
    "interrupt_at", ["before_extra_checks", "before_transact", "clear_news_conflict"]
)
def test_morning_expire_conflict_and_unavailable_retries_on_advance(
    isolated, monkeypatch, interrupt_at
):
    """R-1b: real revoke racing with 07:00 expire() (_purge or _clear_news) recovers via run.refresh()."""
    base, clock = isolated
    rule_key = _setup_feed_rule_conflict_case(
        isolated, monkeypatch, target_day=NEXT_DAY, move_to_morning=False
    )
    run = current(isolated)
    store_seed, _, permit = shared_run.session(run)
    stale_id = "8" * 64
    if interrupt_at == "clear_news_conflict":
        # Seed a past-due READY draft whose review_until <= NEXT_DAY 07:00 so _clear_news commits it.
        owner_setup = run.check()
        stale_row = _build_release_article(
            stale_id,
            grant=permit.grant,
            plan=owner_setup["discovery_plan"],
            state="READY",
            title="期限切れ未処理稿",
        )
        stale_row = {k: v for k, v in stale_row.items() if k != "release"}
        stale_row["due"] = DUE_DAY.isoformat()
        stale_row["review_until"] = millis(minute(DUE_DAY, 7, 15)) // 1000
        stale_row["published_at"] = millis(minute(DUE_DAY - timedelta(days=1), 12))
        stale_row["retention_until"] = int((REAL_NOW + RETENTION).timestamp())
        stale_row["revision"] = 1
        stale_row["proof_binding"] = proof_binding(stale_row)
        store_seed.client.put_item(
            TableName=store_seed.table,
            Item=pack(
                dict(
                    stale_row,
                    pk=store_seed.partition("NEWS"),
                    expires_at=stale_row["retention_until"],
                )
            ),
        )
        assert store_seed.get("NEWS", stale_id)["evidence"]["facts"]
    else:
        # Seed an expired CACHE row so 07:00 expire() performs a real Scoped.erase(Delete) write.
        store_seed.commit(
            dict(pk="CACHE", sk="expired-r1b", expires_at=millis(minute(DUE_DAY, 12)) // 1000)
        )
        assert store_seed.get("CACHE", "expired-r1b")

    run = current(isolated)
    fired = False

    def do_revoke():
        fresh = current(isolated)
        _, sim_inner, _ = shared_run.session(fresh)
        feed_rules.manage(fresh, sim_inner, {"action": "remove", "id": rule_key})

    if interrupt_at == "before_extra_checks":
        orig_erase = shared_run.Scoped.erase
        orig_extra = shared_run.Scoped._extra_checks
        in_erase = {"active": False}

        def track_erase(self, kind, request):
            prev = in_erase["active"]
            in_erase["active"] = True
            try:
                return orig_erase(self, kind, request)
            finally:
                in_erase["active"] = prev

        def raced_extra(self):
            nonlocal fired
            if in_erase["active"] and not fired:
                fired = True
                do_revoke()
            return orig_extra(self)

        monkeypatch.setattr(shared_run.Scoped, "erase", track_erase)
        monkeypatch.setattr(shared_run.Scoped, "_extra_checks", raced_extra)
    elif interrupt_at == "before_transact":
        orig_tx = base.client.transact_write_items

        def raced_tx(**kwargs):
            nonlocal fired
            items = kwargs.get("TransactItems", [])
            is_cache_delete = any(
                "Delete" in entry and entry["Delete"]["Key"]["sk"]["S"] == "expired-r1b"
                for entry in items
            )
            if is_cache_delete and not fired:
                fired = True
                do_revoke()
            return orig_tx(**kwargs)

        monkeypatch.setattr(base.client, "transact_write_items", raced_tx)
    else:
        orig_tx = base.client.transact_write_items

        def raced_clear_news_tx(**kwargs):
            nonlocal fired
            items = kwargs.get("TransactItems", [])
            is_stale_put = any(
                "Put" in entry
                and entry["Put"]["Item"]["pk"]["S"].endswith("#NEWS")
                and entry["Put"]["Item"]["sk"]["S"] == stale_id
                for entry in items
            )
            if is_stale_put and not fired:
                fired = True
                do_revoke()
            return orig_tx(**kwargs)

        monkeypatch.setattr(base.client, "transact_write_items", raced_clear_news_tx)

    result = shared_run.advance(run, NEXT_DAY)
    assert fired is True
    assert result["state"] == "PUBLISHED"
    refreshed = current(isolated)
    assert refreshed.day == NEXT_DAY
    store_after, _, _ = shared_run.session(refreshed)
    if interrupt_at == "clear_news_conflict":
        stale_after = store_after.get("NEWS", stale_id)
        assert stale_after["state"] == "REJECTED"
        assert stale_after["evidence"]["facts"] == []
    else:
        assert not store_after.get("CACHE", "expired-r1b")
    assert store_after.get("ISSUE", NEXT_DAY.isoformat())["ids"] == [B]
    assert store_after.get("NEWS", B)["state"] == "PUBLISHED"
    assert store_after.get("NEWS", A)["state"] == "APPROVED"
    assert store_after.get("SCHEDULED", slot_id(minute(NEXT_DAY, 7)))["state"] == "PUBLISHED"


@pytest.mark.parametrize(
    "interrupt_at",
    [
        "check_delivery_unavailable",
        "check_delivery_conflict",
        "finish_unavailable",
        "finish_conflict",
    ],
)
def test_post_publish_revoke_during_web_check_or_scheduled_finish_leaves_no_running_slot(
    isolated, monkeypatch, interrupt_at
):
    """O-2: real revoke after ISSUE publish (during check_delivery or SCHEDULED finish) leaves no RUNNING slot."""
    from pjt03.operations import worker

    base, clock = isolated
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    clock.at = REAL_NOW
    run = current(isolated)
    _, sim_add, _ = shared_run.session(run)
    # Unrelated active feed rule so revoking it after B's publish still leaves B published & WEB_CHECK OK.
    rule_key = feed_rules.manage(run, sim_add, _feed_payload())
    run = current(isolated)
    store_seed, _, permit = shared_run.session(run)
    owner_setup = run.check()
    for ident in (A, B):
        store_seed.client.delete_item(
            TableName=store_seed.table, Key=pack({"pk": store_seed.partition("NEWS"), "sk": ident})
        )
    _seed_release_news(
        store_seed,
        B,
        grant=permit.grant,
        plan=owner_setup["discovery_plan"],
        target=run.target,
        state="APPROVED",
        due=NEXT_DAY,
    )

    run = current(isolated)
    fired = False

    def do_revoke():
        fresh = current(isolated)
        _, sim_inner, _ = shared_run.session(fresh)
        feed_rules.manage(fresh, sim_inner, {"action": "remove", "id": rule_key})

    if interrupt_at == "check_delivery_unavailable":
        orig_cd = jobs.check_delivery

        def raced_cd(d, issue):
            nonlocal fired
            if not fired:
                fired = True
                do_revoke()
            return orig_cd(d, issue)

        monkeypatch.setattr(jobs, "check_delivery", raced_cd)
    elif interrupt_at == "check_delivery_conflict":
        orig_tx = base.client.transact_write_items

        def raced_cd_tx(**kwargs):
            nonlocal fired
            items = kwargs.get("TransactItems", [])
            is_web_check = any(
                "Put" in entry and entry["Put"]["Item"]["pk"]["S"].endswith("#WEB_CHECK")
                for entry in items
            )
            if is_web_check and not fired:
                fired = True
                do_revoke()
            return orig_tx(**kwargs)

        monkeypatch.setattr(base.client, "transact_write_items", raced_cd_tx)
    elif interrupt_at == "finish_unavailable":
        orig_finish = worker._finish_scheduled

        def raced_finish(store, row):
            nonlocal fired
            if not fired:
                fired = True
                do_revoke()
            return orig_finish(store, row)

        monkeypatch.setattr(worker, "_finish_scheduled", raced_finish)
    elif interrupt_at == "finish_conflict":
        orig_tx = base.client.transact_write_items

        def raced_finish_tx(**kwargs):
            nonlocal fired
            items = kwargs.get("TransactItems", [])
            is_sched_finish = any(
                "Put" in entry
                and entry["Put"]["Item"]["pk"]["S"].endswith("#SCHEDULED")
                and "finished" in entry["Put"]["Item"]
                for entry in items
            )
            if is_sched_finish and not fired:
                fired = True
                do_revoke()
            return orig_tx(**kwargs)

        monkeypatch.setattr(base.client, "transact_write_items", raced_finish_tx)

    result = shared_run.advance(run, NEXT_DAY)
    assert fired is True
    assert result["state"] == "PUBLISHED"
    refreshed = current(isolated)
    assert refreshed.day == NEXT_DAY
    store_after, _, _ = shared_run.session(refreshed)
    assert store_after.get("ISSUE", NEXT_DAY.isoformat())["ids"] == [B]
    assert store_after.get("WEB_CHECK", NEXT_DAY.isoformat())["state"] == "OK"
    assert store_after.get("SCHEDULED", slot_id(minute(NEXT_DAY, 7)))["state"] == "PUBLISHED"
    following = NEXT_DAY + timedelta(days=1)
    assert shared_run.advance(current(isolated), following)["state"] == "NO_PUBLICATION"


def test_run_refresh_rejects_non_rule_changes_paused_and_revoked(isolated, monkeypatch):
    base, clock = isolated
    rule_key = _setup_feed_rule_conflict_case(isolated, monkeypatch, move_to_morning=True)

    # 1. Positive case: real feed_rules.manage(remove) changes only rules + revision -> refresh succeeds.
    run = current(isolated)
    before_rev = run.marker["revision"]
    _, sim_rev, _ = shared_run.session(current(isolated))
    feed_rules.manage(current(isolated), sim_rev, {"action": "remove", "id": rule_key})
    refreshed_setup = run.refresh()
    assert refreshed_setup["grant"] == run.permit.grant
    assert run.marker["revision"] == before_rev + 1

    # 2. Any field change outside {rules, revision} MUST be rejected without mutating run.marker.
    def _overwrite_current(row):
        base.client.put_item(TableName=base.table, Item=pack(row))

    original_current = base.get(*CURRENT)
    bad_mutations = [
        (
            "run_id",
            dict(original_current, run_id="1" * 32, revision=original_current["revision"] + 1),
            "RUN_CHANGED",
        ),
        (
            "ledger_id",
            dict(
                original_current, ledger_id=OTHER_LEDGER, revision=original_current["revision"] + 1
            ),
            "UNAVAILABLE",
        ),
        (
            "grant",
            dict(original_current, grant="other-grant", revision=original_current["revision"] + 1),
            "UNAVAILABLE",
        ),
        (
            "owner",
            dict(original_current, owner="0" * 64, revision=original_current["revision"] + 1),
            "UNAVAILABLE",
        ),
        (
            "day",
            dict(
                original_current,
                day=(DUE_DAY + timedelta(days=1)).isoformat(),
                revision=original_current["revision"] + 1,
            ),
            "UNAVAILABLE",
        ),
        (
            "manual_now",
            dict(
                original_current,
                manual_now=minute(DUE_DAY, 7, 10).isoformat(),
                revision=original_current["revision"] + 1,
            ),
            "UNAVAILABLE",
        ),
        (
            "extra_key",
            dict(original_current, paused=True, revision=original_current["revision"] + 1),
            "UNAVAILABLE",
        ),
        (
            "lower_rev",
            dict(original_current, revision=original_current["revision"] - 1),
            "UNAVAILABLE",
        ),
        ("same_rev_diff_rules", dict(original_current, rules="0" * 64), "UNAVAILABLE"),
        (
            "blank_rules",
            dict(original_current, rules="   ", revision=original_current["revision"] + 1),
            "UNAVAILABLE",
        ),
    ]
    for label, mutated, expected_code in bad_mutations:
        snap = dict(run.marker)
        _overwrite_current(mutated)
        with pytest.raises(ApiError) as exc_info:
            run.refresh()
        assert exc_info.value.code == expected_code, label
        assert run.marker == snap, label
    _overwrite_current(original_current)

    # 3. Paused run: even when CURRENT.rules + revision changed concurrently before pause,
    #    refresh() MUST reject with Hold("PERMISSION_CHANGED") AND roll back run.marker.
    _, sim_add0, _ = shared_run.session(current(isolated))
    rule_key_paused = feed_rules.manage(
        current(isolated),
        sim_add0,
        _feed_payload(
            feed="https://example.org/releases0/rss.xml", prefix="https://example.org/releases0/"
        ),
    )
    run_paused = current(isolated)
    snap_paused = dict(run_paused.marker)
    _, sim_rm0, _ = shared_run.session(current(isolated))
    feed_rules.manage(current(isolated), sim_rm0, {"action": "remove", "id": rule_key_paused})
    manual.switch(base, clock, "owner", RUN, enabled=False)
    assert base.get(*CURRENT)["revision"] == snap_paused["revision"] + 1
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        run_paused.refresh()
    assert run_paused.marker == snap_paused

    # Re-enable, add a second feed rule, then concurrently revoke it AND pause right before
    # _extra_checks during jobs.tick -> triggers ApiError("UNAVAILABLE") -> jobs.tick calls
    # run.refresh() -> refresh() MUST reject paused run with Hold("PERMISSION_CHANGED")!
    manual.switch(base, clock, "owner", RUN, enabled=True)
    _, sim_add, _ = shared_run.session(current(isolated))
    rule_key_2 = feed_rules.manage(
        current(isolated),
        sim_add,
        _feed_payload(
            feed="https://example.org/releases2/rss.xml", prefix="https://example.org/releases2/"
        ),
    )
    d = desk(isolated)
    store, sim, permit = d.store, d.clock, d.permit
    orig_extra = shared_run.Scoped._extra_checks
    paused_once = False

    def revoke_and_pause_mid_publish(self):
        nonlocal paused_once
        if not paused_once:
            paused_once = True
            fresh = current(isolated)
            _, sim_inner, _ = shared_run.session(fresh)
            feed_rules.manage(fresh, sim_inner, {"action": "remove", "id": rule_key_2})
            manual.switch(base, clock, "owner", RUN, enabled=False)
        return orig_extra(self)

    monkeypatch.setattr(shared_run.Scoped, "_extra_checks", revoke_and_pause_mid_publish)
    with shared_io.isolated(store, sim, None):
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            jobs.tick(store, sim, permit)
    assert paused_once is True
    assert not store.get("ISSUE", DUE_DAY.isoformat())
    assert "paused" in manual.current(base, clock, "owner", stopped=True).check(stopped=True)
    monkeypatch.setattr(shared_run.Scoped, "_extra_checks", orig_extra)

    # 4. Non-UNAVAILABLE ApiError (RUN_CHANGED) from publish is NOT retried by jobs.tick.
    manual.switch(base, clock, "owner", RUN, enabled=True)
    d3 = desk(isolated)
    calls = []

    def fail_run_changed(self):
        calls.append(1)
        raise ApiError(409, "RUN_CHANGED")

    monkeypatch.setattr(Desk, "publish", fail_run_changed)
    with shared_io.isolated(d3.store, d3.clock, None):
        with pytest.raises(ApiError) as exc_info:
            jobs.tick(d3.store, d3.clock, d3.permit)
    assert exc_info.value.code == "RUN_CHANGED"
    assert calls == [1]

    # 5. Revoked OWNER_SETUP: refresh() rejects with Hold("PERMISSION_CHANGED") and restores marker.
    run_rev = current(isolated)
    snap_rev = dict(run_rev.marker)
    owner_setup = run_rev.check()
    run_rev.base.commit(dict(owner_setup, revoked=True))
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        run_rev.refresh()
    assert run_rev.marker == snap_rev


def test_env_ledger_id_with_unpinned_current_blocks_run_and_scoped_read(isolated, monkeypatch):
    """O-1: EDITORIAL_LEDGER_ID set while CURRENT is unpinned fails closed across current/Run/Scoped."""
    base, clock = isolated
    clock.at = REAL_NOW
    begin(isolated, monkeypatch, day=date(2026, 12, 24), bulletins=("workers",))
    manual.switch(base, clock, "owner", RUN, enabled=True)
    unpinned_marker = base.get(*CURRENT)
    assert "ledger_id" not in unpinned_marker

    # Set EDITORIAL_LEDGER_ID without pinning CURRENT.
    monkeypatch.setenv("EDITORIAL_LEDGER_ID", RUN)
    with pytest.raises(ApiError) as exc_info:
        manual.current(base, clock, "owner")
    assert exc_info.value.code == "UNAVAILABLE"

    # Even constructing Window + Run directly fails closed on target, Scoped.partition, and sync_manual_setup.
    win = Window(base, RUN)
    mismatched_run = manual.Run(win, clock, unpinned_marker)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        _ = mismatched_run.target
    scoped = shared_run.Scoped(mismatched_run)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        scoped.partition(read_pk(RUN, "STOP"))
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        shared_run.sync_manual_setup(mismatched_run, lambda b: None, stop_digest="a" * 64)
    assert all_read_items(base) == []


def test_window_partition_commit_erase_and_raw_window_sync_hardening(isolated, monkeypatch):
    base, clock = isolated
    clock.at = REAL_NOW
    run = begin(isolated, monkeypatch, day=date(2026, 12, 24), bulletins=("workers",))
    run = pin(isolated, monkeypatch, run)
    manual.switch(base, clock, "owner", RUN, enabled=True)
    win = Window(base, RUN)
    stop_partition = read_pk(RUN, "STOP")
    valid_sk = source_stop_sk("a" * 64)

    # Window.commit rejects malformed STOP rows (extra attr, TTL, non-zero rev, bad sk) and non-STOP READ#.
    for bad_row in (
        dict(pk=stop_partition, sk=valid_sk, stopped_at=millis(REAL_NOW), expires_at=1234567890),
        dict(
            pk=stop_partition, sk=valid_sk, stopped_at=millis(REAL_NOW), retention_until=1234567890
        ),
        dict(pk=stop_partition, sk=valid_sk, stopped_at=millis(REAL_NOW), reason="extra"),
        dict(pk=stop_partition, sk=valid_sk, stopped_at=millis(REAL_NOW), revision=1),
        dict(pk=stop_partition, sk="SOURCE#bad", stopped_at=millis(REAL_NOW)),
        dict(pk=read_pk(RUN, "ISSUE"), sk="2027-01-01"),
        dict(pk=f"READ#{OTHER_LEDGER}#owner#STOP", sk=valid_sk, stopped_at=millis(REAL_NOW)),
    ):
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            win.commit(bad_row)

    # Window.erase rejects all READ# keys.
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        win.erase(
            "Delete", {"TableName": win.table, "Key": pack({"pk": stop_partition, "sk": valid_sk})}
        )

    # Passing raw Window directly to sync_manual_setup / manage / revokers fails closed.
    _, sim, _ = shared_run.session(current(isolated))
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        shared_run.sync_manual_setup(win, lambda b: b)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        feed_rules.manage(win, sim, {"action": "remove", "id": "a" * 64})
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        bulletin_updates.revoke(win, "workers")
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        record_updates.revoke(win, "a" * 64)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        fulltext.revoke(win, FULLTEXT_EVENT)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        cloud_updates.revoke_garden(win)


def test_unpinned_manual_does_not_write_stop(isolated, monkeypatch):
    base, clock = isolated
    clock.at = REAL_NOW
    # Unpinned manual run: 3-way sync, NO STOP written.
    run = begin(isolated, monkeypatch, day=date(2026, 12, 24), bulletins=("workers",))
    manual.switch(base, clock, "owner", RUN, enabled=True)
    run = current(isolated)
    _, sim, _ = shared_run.session(run)
    rule_key = feed_rules.manage(run, sim, _cloud_feed_payload())
    run = current(isolated)
    cloud_updates.add_garden(run, rule_key)
    run = current(isolated)
    cloud_updates.revoke_garden(run)
    run = current(isolated)
    _, sim2, _ = shared_run.session(run)
    feed_rules.manage(run, sim2, {"action": "remove", "id": rule_key})
    run = current(isolated)
    bulletin_updates.revoke(run, "workers")
    _assert_3way_synced(isolated, expect_paused=False)
    assert all_read_items(base) == []


def test_plain_early_store_does_not_write_stop(env, monkeypatch):
    plain_daily, clock = env
    early_now = datetime(2026, 12, 20, 12, tzinfo=JST)
    clock.at = early_now
    monkeypatch.delenv("MANUAL_ENABLED", raising=False)
    monkeypatch.delenv("EDITORIAL_LEDGER_ID", raising=False)
    monkeypatch.setenv("LIVE_ENABLED", "true")
    monkeypatch.setenv("PURPOSE", "early")
    monkeypatch.setenv("UNTIL", early.STOP.isoformat())
    plain_store = Store(plain_daily.client, OperationsLedger("early"))
    from pjt03.daily.scope import exclusions as _exclusions
    from pjt03.operations import runtime as _runtime

    reg = registration()
    reg["exclusions"] = {"development": reg["exclusions"]["development"]}
    reg["permit"].update(
        policy_id=early.POLICY_ID,
        purpose="early",
        source=early.SOURCE_ID,
        expires_at=early.STOP.isoformat(),
        excluded_event_ids=_exclusions(reg["exclusions"], "early")["excluded_event_ids"],
    )

    _runtime.install(plain_store, clock.now(), reg)
    _runtime.toggle(plain_store, clock.now(), dict(revision=1, enabled=True))
    binding = plain_store.get("SETUP", "READY")
    discovery.configure(
        binding,
        dict(
            routes=["durability"],
            policy_id="plain-early",
            until=binding["until"],
            min_interval_s=3600,
            metadata=True,
            search_bounds_verified=False,
        ),
    )
    plain_store.commit(binding)

    p_clock = SimpleNamespace(now=lambda: clock.now())
    pb_key = bulletin_updates.add(
        plain_store, p_clock, "workers", checked=True, owner_approved=True
    )
    assert plain_store.get("SETUP", "READY")["bulletin_grants"]["workers"]["key"] == pb_key
    assert bulletin_updates.revoke(plain_store, "workers") == pb_key
    assert "workers" not in plain_store.get("SETUP", "READY").get("bulletin_grants", {})

    pr_key = record_updates.add_model_grant(
        plain_store,
        issued_at=millis(clock.now()),
        until=plain_store.get("SETUP", "READY")["until"],
        terms_and_robots_checked=True,
        release_day_verified=True,
        owner_approved=True,
    )
    assert record_updates.revoke(plain_store, pr_key) == pr_key
    assert not plain_store.get("SETUP", "READY").get("record_grants")

    ft_end = plain_store.get("SETUP", "READY")["until"]
    pf_key = fulltext.add(
        plain_store,
        p_clock,
        "workers",
        FULLTEXT_EVENT,
        FULLTEXT_VERSION,
        FULLTEXT_URL,
        basis=bulletin_updates.BASIS["workers"],
        fetch_until=ft_end,
        store_until=ft_end,
        ai_until=ft_end,
        publish_until=ft_end,
        checked=True,
        owner_approved=True,
    )
    assert fulltext.revoke(plain_store, FULLTEXT_EVENT) == pf_key
    assert FULLTEXT_EVENT not in plain_store.get("SETUP", "READY").get("fulltext_grants", {})

    p_rule_until = (
        datetime.fromtimestamp(ft_end / 1000, JST).date() - timedelta(days=1)
    ).isoformat()
    feed_rules.manage(plain_store, p_clock, _cloud_feed_payload(until=p_rule_until))
    p_rule_key = next(iter(plain_store.get("SETUP", "READY")["feed_rules"]))
    pg_key = cloud_updates.add_garden(plain_store, p_rule_key)
    assert cloud_updates.revoke_garden(plain_store) == pg_key
    feed_rules.manage(plain_store, p_clock, {"action": "remove", "id": p_rule_key})
    assert all_read_items(plain_store) == []


def test_night_skips_article_stopped_event_without_ai_call(isolated, monkeypatch):
    """Catch removal of is_article_stopped in jobs._night before AI selection/drafting."""
    base, clock = isolated
    clock.at = REAL_NOW
    day = date(2026, 12, 24)
    run = begin(isolated, monkeypatch, day=day, bulletins=())
    run = pin(isolated, monkeypatch, run)
    manual.switch(base, clock, "owner", RUN, enabled=True)
    run = current(isolated)
    # Move business clock to evening collection window for next day's issue.
    shared_run.move(run, minute(day, 19, 0))
    run = current(isolated)
    store, sim, permit = shared_run.session(run)
    due_day = day + timedelta(days=1)

    stopped_eid = "5" * 64
    store.commit(article_stop_row(store, stopped_eid, millis(clock.now())))
    assert not store.get("NEWS", stopped_eid)
    assert not store.get("REVIEW", stopped_eid)

    # Synthetic event within intake age whose ID is in STOP.
    from pjt03.daily.harvest import Harvest, _source
    from pjt03.daily.window import collection_window

    w = collection_window(sim.now(), permit.purpose, False)
    src = _source(sim.now(), w.start, w.end, permit.purpose)
    pub_ms = millis(minute(day, 18, 0))
    story = Story(
        "https://arxiv.org/abs/2612.99999",
        "Stopped Paper",
        pub_ms,
        "2612.99999v1",
        ("Stopped paper synthetic fact.",),
        Announcement("arXiv", "2612.99999", day, "2612.99999v1", ""),
        src,
        "1" * 64,
    )
    stopped_event = Event(stopped_eid, (story,))

    ai_calls = []

    def fail_ai(*a, **kw):
        ai_calls.append((a, kw))
        raise AssertionError("AI must not be called for stopped event")

    monkeypatch.setattr(jobs.Calls, "__call__", fail_ai)
    monkeypatch.setattr(jobs, "collect", lambda *a, **kw: Harvest((stopped_event,), 0))
    monkeypatch.setattr(discovery, "discover", lambda *a, **kw: Harvest((stopped_event,), 0))
    monkeypatch.setattr(discovery, "collect_releases", lambda *a, **kw: ([], {}, {}))
    monkeypatch.setattr(discovery, "finish_batch", lambda *a, **kw: 0)
    d = Desk(store, sim, permit)
    with shared_io.isolated(store, sim, None):
        result = jobs._night(d, due_day)
    assert ai_calls == []
    assert result["state"] in ("DONE", "PARTIAL")
    night_row = store.get("NIGHT", due_day.isoformat())
    assert night_row["received"] == 1
    assert night_row["skipped"] == 1
    assert night_row["max_micro_usd"] == 0
    assert not store.get("NEWS", stopped_eid)
    assert not store.get("REVIEW", stopped_eid)


def test_collectors_and_call_validators_reject_stopped_sources(isolated, monkeypatch):
    """Defense-in-depth: collectors and Call.validate reject SOURCE# STOP even if SETUP retains rule."""
    base, clock = isolated
    clock.at = REAL_NOW
    day = date(2026, 12, 24)
    run = begin(isolated, monkeypatch, day=day, bulletins=())
    run = pin(isolated, monkeypatch, run)
    manual.switch(base, clock, "owner", RUN, enabled=True)
    stop_partition = read_pk(RUN, "STOP")

    # Add feed rule, garden, bulletin, record, and fulltext grants.
    run = current(isolated)
    _, sim, _ = shared_run.session(run)
    cloud_key = feed_rules.manage(run, sim, _cloud_feed_payload())
    run = current(isolated)
    garden_key = cloud_updates.add_garden(run, cloud_key)
    run = current(isolated)
    b_key = bulletin_updates.add(
        run, SimpleNamespace(now=lambda: REAL_NOW), "workers", checked=True, owner_approved=True
    )
    run = current(isolated)
    r_key = record_updates.add_model_grant(
        run,
        issued_at=millis(REAL_NOW),
        until=millis(REAL_NOW + timedelta(days=10)),
        terms_and_robots_checked=True,
        release_day_verified=True,
        owner_approved=True,
    )
    run = current(isolated)
    ft_end = millis(REAL_NOW + timedelta(days=10))
    f_key = fulltext.add(
        run,
        SimpleNamespace(now=lambda: REAL_NOW),
        "workers",
        FULLTEXT_EVENT,
        FULLTEXT_VERSION,
        FULLTEXT_URL,
        basis=bulletin_updates.BASIS["workers"],
        fetch_until=ft_end,
        store_until=ft_end,
        ai_until=ft_end,
        publish_until=ft_end,
        checked=True,
        owner_approved=True,
    )

    # Write STOP directly while keeping SETUP grants intact (simulating defense-in-depth).
    run = current(isolated)
    for k in (cloud_key, garden_key, b_key, r_key, f_key):
        run.base.commit(source_stop_row(run, k, millis(clock.now()), pk=stop_partition))

    shared_run.move(run, minute(day, 19, 0))
    run = current(isolated)
    store, sim, permit = shared_run.session(run)
    d = Desk(store, sim, permit)
    due_day = day + timedelta(days=1)
    binding = store.get("SETUP", "READY")
    plan_digest = digest(encoded(binding["discovery_plan"]))

    # 1. feed_rules._read rejects stopped rule_key before reserve_endpoint.
    fake_journal = SimpleNamespace(
        runs=SimpleNamespace(store=store, clock=sim, check=lambda: store.get("SETUP", "READY")),
        reserve_endpoint=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not reserve")),
    )
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        feed_rules._read(fake_journal, binding, cloud_key, binding["feed_rules"][cloud_key])

    # 2. cloud_updates.collect sees stopped cloud_key -> returns ([], {}) without fetching.
    c_journal = SimpleNamespace(
        permit=permit,
        runs=SimpleNamespace(store=store, day=due_day, grant=permit.grant),
        reserve_endpoint=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not reserve")),
    )
    assert cloud_updates.collect(d, due_day, c_journal) == ([], {})

    # 3. NoteCalls.validate and bulletin_updates.collect reject stopped bulletin_key even when scopes()/allowed() pass.
    story_ev = SimpleNamespace(
        event_id=FULLTEXT_EVENT,
        lead=SimpleNamespace(
            version=FULLTEXT_VERSION,
            url=FULLTEXT_URL,
            facts=("fact",),
            description_hash=digest(encoded(("fact",))),
            source=SimpleNamespace(permitted=lambda *a: True),
        ),
    )
    # Build matching rights registered in release_grants + primary_approvals.
    from pjt03.discovery.primary import evidence_hash

    story_ev.lead.description_hash = evidence_hash(story_ev.lead.facts)
    approval_fp = digest(encoded(["note-test", FULLTEXT_EVENT]))
    b_rights = dict(
        approval=approval_fp,
        bulletin="workers",
        bulletin_key=b_key,
        grant=permit.grant,
        plan=plan_digest,
        event=FULLTEXT_EVENT,
        day=due_day.isoformat(),
        version=FULLTEXT_VERSION,
        review_until=millis(minute(due_day, 7, 15)) // 1000,
        until=millis(REAL_NOW + timedelta(days=5)),
    )
    binding["release_grants"] = {approval_fp: digest(encoded(b_rights))}
    binding["primary_approvals"] = [approval_fp]
    # Make bulletin_grants issued before cutoff so scopes() returns it!
    binding["bulletin_grants"]["workers"]["rule"]["issued"] = millis(
        minute(day - timedelta(days=2), 0)
    )
    binding["bulletin_grants"]["workers"]["key"] = bulletin_updates._key(
        binding, binding["bulletin_grants"]["workers"]["rule"]
    )
    b_key_active = binding["bulletin_grants"]["workers"]["key"]
    b_rights["bulletin_key"] = b_key_active
    binding["release_grants"][approval_fp] = digest(encoded(b_rights))
    store.commit(binding)
    run.base.commit(source_stop_row(run, b_key_active, millis(clock.now()), pk=stop_partition))

    assert "workers" in bulletin_updates.scopes(store.get("SETUP", "READY"), due_day)
    b_journal = SimpleNamespace(
        permit=permit,
        runs=SimpleNamespace(store=store, day=due_day, grant=permit.grant),
        reserve_endpoint=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not reserve")),
    )
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        bulletin_updates.collect(d, due_day, b_journal, [])

    assert releases.allowed(store.get("SETUP", "READY"), b_rights, sim.now()) is True
    nc = cloud_updates.NoteCalls(d, due_day, b_rights, story_ev)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        nc.validate(story_ev, sim.now())

    # 5. fulltext._live rejects stopped document key even when permitted() passes.
    ft_binding = store.get("SETUP", "READY")
    ft_rule = ft_binding["fulltext_grants"][FULLTEXT_EVENT]
    ft_rule["issued"] = millis(minute(day - timedelta(days=2), 0))
    ft_rule["key"] = digest(encoded({k: v for k, v in ft_rule.items() if k != "key"}))
    f_key_active = ft_rule["key"]
    ft_rights = dict(b_rights, document=f_key_active)
    ft_binding["release_grants"][approval_fp] = digest(encoded(ft_rights))
    store.commit(ft_binding)
    run.base.commit(source_stop_row(run, f_key_active, millis(clock.now()), pk=stop_partition))
    assert fulltext.permitted(store.get("SETUP", "READY"), ft_rights, sim.now()) is True
    ft_sender = SimpleNamespace(desk=d, rights=ft_rights, guard=lambda ev: sim.now())
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        fulltext._live(ft_sender, story_ev)

    # 6. RecordCalls.validate rejects stopped record_grant even when allowed() passes.
    rec_binding = store.get("SETUP", "READY")
    rec_rights = dict(
        approval=approval_fp,
        record_grant=r_key,
        grant=permit.grant,
        plan=plan_digest,
        event=FULLTEXT_EVENT,
        day=due_day.isoformat(),
        ref="ref-1",
        version=FULLTEXT_VERSION,
        routes=["durability"],
        review_until=millis(minute(due_day, 7, 15)) // 1000,
        until=millis(REAL_NOW + timedelta(days=5)),
    )
    rec_binding["release_grants"][approval_fp] = digest(encoded(rec_rights))
    store.commit(rec_binding)
    assert releases.allowed(store.get("SETUP", "READY"), rec_rights, sim.now()) is True
    rc = record_updates.RecordCalls(d, due_day, story_ev, rec_rights)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        rc.validate(story_ev, sim.now())
