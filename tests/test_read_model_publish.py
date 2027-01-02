"""Stage 3b-1: READ#ISSUE/NEWS/#Q publish writes, 4-condition pre-check, and real-clock expire."""

from datetime import timedelta

import pytest
from manual_case import RUN, current
from test_approval_target import NEXT_DAY, A, B, decide, desk, move, prepare, publish
from test_article_stop import all_read_items, raw_item
from test_early_operations import isolated as isolated
from test_manual_visibility import DUE_DAY, END, NOW, _build_release_article, _sample_question
from test_operations import env as env
from test_operations import start, wake
from test_source_stop import _feed_payload

from pjt03.adapters.dynamo import Conflict, pack, unpack
from pjt03.common.clock import millis, slot_id
from pjt03.common.config import Hold, digest, encoded
from pjt03.common.rehearsal import RETENTION
from pjt03.daily import read_model, retention
from pjt03.daily.approval import APPROVAL_REVISION, article_seal, proof_binding
from pjt03.daily.desk import minute
from pjt03.daily.read_model import (
    MAX_ITEM_BYTES,
    MAX_TX_BYTES,
    MAX_TX_OPS,
    article_stop_row,
    check_tx_limits,
    ddb_item_size,
    read_news_sk,
    read_pk,
    real_now_ms,
)
from pjt03.operations import api, feed_rules, shared_run
from pjt03.operations.shared_io import Inputs

PRIVATE_KEYS = frozenset(
    {
        "evidence",
        "facts",
        "why",
        "operator_log",
        "previous",
        "rewrite_note",
        "proof_binding",
        "lead_facts_binding",
        "discovery_source_ids",
        "retired_hash",
        "sim_expires",
    }
)


def _spy_transact(client, monkeypatch):
    calls = []
    orig = client.transact_write_items

    def wrapped(**kwargs):
        calls.append(kwargs["TransactItems"])
        return orig(**kwargs)

    monkeypatch.setattr(client, "transact_write_items", wrapped)
    return calls


def _tx_keys(tx):
    keys = []
    for entry in tx:
        op = (
            entry.get("Put")
            or entry.get("ConditionCheck")
            or entry.get("Delete")
            or entry.get("Update")
        )
        assert op is not None
        item = unpack(op["Item"]) if "Item" in op else unpack(op["Key"])
        keys.append((next(iter(entry)), item["pk"], item["sk"]))
    return keys


def _seed_paper_draft(
    store, ident, *, grant, due=DUE_DAY, state="READY", target=None, with_question=False
):
    row = _build_release_article(
        ident,
        grant=grant,
        plan={"policy_id": "unused"},
        state="READY",
        with_question=with_question,
        title=f"記事 {ident[:8]}",
    )
    row = {k: v for k, v in row.items() if k != "release"}
    row["due"] = due.isoformat()
    row["review_until"] = millis(minute(due, 7, 15)) // 1000
    row["published_at"] = millis(minute(due - timedelta(days=1), 12))
    row["retention_until"] = int((NOW + RETENTION).timestamp())
    row["revision"] = 1
    if state == "APPROVED":
        row["state"] = "APPROVED"
        row["approved_at"] = millis(minute(due - timedelta(days=1), 20))
        row["approval"] = dict(
            target=target,
            first=due.isoformat(),
            last=due.isoformat(),
            at=millis(NOW),
            until=millis(END),
        )
        row["seal"] = article_seal(row)
    else:
        row["proof_binding"] = proof_binding(row)
    saved = dict(row, pk=store.partition("NEWS"), expires_at=row["retention_until"])
    store.client.put_item(TableName=store.table, Item=pack(saved))
    return row


def test_publish_writes_read_issue_and_read_news_in_2n_2q_6_single_tx(isolated, monkeypatch):
    # Case 1: N=0, Q=0 -> 6 ops (including setup_revision even with zero articles).
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, clock = isolated
    move(isolated, 7, 5, DUE_DAY)
    tx0 = _spy_transact(base.client, monkeypatch)
    issue0 = desk(isolated).publish()
    assert issue0["ids"] == []
    assert len(tx0) == 1
    assert len(tx0[0]) == 6  # 2*0 + 2*0 + 6
    keys0 = _tx_keys(tx0[0])
    assert len({(pk, sk) for _, pk, sk in keys0}) == 6
    # Verify setup_revision ConditionCheck is always present on SIM#<RUN>#SETUP/READY.
    setup_checks = [
        e["ConditionCheck"]
        for e in tx0[0]
        if "ConditionCheck" in e
        and unpack(e["ConditionCheck"]["Key"]) == {"pk": f"SIM#{RUN}#SETUP", "sk": "READY"}
    ]
    assert len(setup_checks) == 1
    assert "#setup_rev = :setup_rev" in setup_checks[0]["ConditionExpression"]
    # Zero STOP ConditionChecks in publish tx.
    assert not any(pk.endswith("#STOP") for _, pk, _ in keys0)
    # READ#ISSUE/DUE_DAY persisted without TTL or body fields.
    ri0 = raw_item(base, read_pk(RUN, "ISSUE"), str(DUE_DAY))
    assert ri0["revision"] == 1
    assert ri0["ids"] == []
    assert ri0["seals"] == []
    assert ri0["first_revisions"] == []
    assert ri0["at"] == issue0["at"]
    assert "expires_at" not in ri0 and "retention_until" not in ri0 and "sim_expires" not in ri0
    assert not (PRIVATE_KEYS & ri0.keys())


def test_publish_n1_n2_and_question_row_q1_immutability_and_no_private_fields(
    isolated, monkeypatch
):
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, clock = isolated
    d = desk(isolated)
    # Give A an unapproved question so we can schedule it for NEXT_DAY after DUE_DAY publish.
    a_row = d.store.get("NEWS", A)
    a_row["item"]["question"] = _sample_question()
    a_row["proof_binding"] = proof_binding(a_row)
    d.store.client.put_item(
        TableName=d.store.table,
        Item=pack(dict(a_row, pk=d.store.partition("NEWS"), expires_at=a_row["retention_until"])),
    )

    # Approve A (without question) and B -> N=2, Q=0 -> 2*2 + 6 = 10 ops!
    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    move(isolated, 7, 5, DUE_DAY)
    tx_d1 = _spy_transact(base.client, monkeypatch)
    issue1 = desk(isolated).publish()
    assert set(issue1["ids"]) == {A, B}
    assert len(tx_d1) == 1
    assert len(tx_d1[0]) == 10  # 2*2 + 2*0 + 6
    keys_d1 = _tx_keys(tx_d1[0])
    assert len({(pk, sk) for _, pk, sk in keys_d1}) == 10
    assert not any(pk.endswith("#STOP") for _, pk, _ in keys_d1)

    issue_pk = read_pk(RUN, "ISSUE")
    news_pk = read_pk(RUN, "NEWS")
    ri1 = raw_item(base, issue_pk, str(DUE_DAY))
    assert ri1["revision"] == 1
    assert ri1["ids"] == issue1["ids"]
    assert ri1["seals"] == issue1["seals"]
    assert ri1["at"] == issue1["at"]
    assert len(ri1["first_revisions"]) == 2
    assert "question_updates" not in ri1
    assert "expires_at" not in ri1 and "retention_until" not in ri1 and "sim_expires" not in ri1

    # Verify READ#NEWS body rows for A and B: no private keys, no sim_expires, exact real expiry.
    a_edit = desk(isolated).store.get("NEWS", A)
    b_edit = desk(isolated).store.get("NEWS", B)
    for edit_row in (a_edit, b_edit):
        sk = read_news_sk(edit_row["sk"], edit_row["published_revision"])
        rn = raw_item(base, news_pk, sk)
        assert rn["revision"] == 1
        assert rn["id"] == edit_row["sk"]
        assert rn["first_revision"] == edit_row["published_revision"]
        assert rn["listed"] == str(DUE_DAY)
        assert rn["rank"] == edit_row["rank"]
        assert rn["seal"] == edit_row["seal"]
        assert type(rn["expires_at"]) is int
        assert rn["expires_at"] == rn["retention_until"]
        assert "sim_expires" not in rn
        assert not (PRIVATE_KEYS & rn.keys())
        assert not (PRIVATE_KEYS & rn["item"].keys())
        # Shortest real deadline <= END // 1000 (release end) and <= NOW + 30d.
        assert rn["expires_at"] <= int(END.timestamp())

    # Schedule A's question for NEXT_DAY (during 07:00-07:15 window), and seed 1 new approved draft C for NEXT_DAY.
    decide(isolated, "approve_question", A)
    c_id = "c" * 64
    d_prep = desk(isolated)
    _seed_paper_draft(
        d_prep.store,
        c_id,
        grant=d_prep.permit.grant,
        due=NEXT_DAY,
        state="READY",
        target=d_prep.target,
    )
    move(isolated, 6, 0, NEXT_DAY)
    decide(isolated, "approve", c_id)

    # Publish NEXT_DAY: N=1 (C), Q=1 (A's question) -> 2*1 + 2*1 + 6 = 10 ops!
    move(isolated, 7, 5, NEXT_DAY)
    ri1_before = raw_item(base, issue_pk, str(DUE_DAY))
    a_rn_sk = read_news_sk(A, a_edit["published_revision"])
    a_rn_before = raw_item(base, news_pk, a_rn_sk)

    tx_d2 = _spy_transact(base.client, monkeypatch)
    issue2 = desk(isolated).publish()
    assert issue2["ids"] == [c_id]
    assert issue2["question_updates"] == [A]
    assert len(tx_d2) == 1
    assert len(tx_d2[0]) == 10  # 2*1 + 2*1 + 6
    keys_d2 = _tx_keys(tx_d2[0])
    assert len({(pk, sk) for _, pk, sk in keys_d2}) == 10
    assert not any(pk.endswith("#STOP") for _, pk, _ in keys_d2)

    # Day 1 READ#ISSUE and Day 1 READ#NEWS remain 100% immutable!
    assert raw_item(base, issue_pk, str(DUE_DAY)) == ri1_before
    assert raw_item(base, news_pk, a_rn_sk) == a_rn_before

    # Day 2 READ#ISSUE has question_updates; READ#NEWS#Q exists with exact schema and no private fields.
    ri2 = raw_item(base, issue_pk, str(NEXT_DAY))
    a_after = desk(isolated).store.get("NEWS", A)
    assert ri2["question_updates"] == [
        dict(
            id=A,
            first_revision=a_edit["published_revision"],
            activated_revision=a_after["question_approval"]["activated_revision"],
        )
    ]
    q_sk = read_news_sk(A, a_edit["published_revision"], question=True)
    rq = raw_item(base, news_pk, q_sk)
    assert rq["revision"] == 1
    assert rq["id"] == A
    assert rq["first_revision"] == a_edit["published_revision"]
    assert rq["activated_revision"] == a_after["question_approval"]["activated_revision"]
    assert rq["activated_revision"] > rq["first_revision"]
    assert rq["scheduled_for"] == str(NEXT_DAY)
    assert rq["question_digest"] == a_after["question_approval"]["digest"]
    assert rq["question"] == a_after["item"]["question"]
    assert rq["expires_at"] == rq["retention_until"]
    assert "sim_expires" not in rq
    assert not (PRIVATE_KEYS & rq.keys())
    assert not (PRIVATE_KEYS & rq["question"].keys())
    # C (paper) has empty source_digests and no private keys.
    c_after = desk(isolated).store.get("NEWS", c_id)
    rc = raw_item(base, news_pk, read_news_sk(c_id, c_after["published_revision"]))
    assert rc["source_digests"] == []
    assert not (PRIVATE_KEYS & rc.keys()) and not (PRIVATE_KEYS & rc["item"].keys())


def test_publish_fails_conflict_when_setup_revision_changes_on_non_release_issue(
    isolated, monkeypatch
):
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    move(isolated, 7, 5, DUE_DAY)
    d = desk(isolated)
    orig_transact = base.client.transact_write_items
    bumped = False

    def bump_setup_before_tx(**kwargs):
        nonlocal bumped
        if not bumped:
            bumped = True
            setup = d.store.get("SETUP", "READY")
            d.store.commit(setup)
        return orig_transact(**kwargs)

    monkeypatch.setattr(base.client, "transact_write_items", bump_setup_before_tx)
    with pytest.raises(Conflict):
        d.publish()
    assert bumped is True
    assert not raw_item(base, read_pk(RUN, "ISSUE"), str(DUE_DAY))


def test_approval_precheck_47_allowed_48_rejected_with_storage_limit_and_http_409(
    isolated, monkeypatch
):
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    d = desk(isolated)
    # Remove default A/B rows so we have an exact count of 48 paper drafts for DUE_DAY.
    for ident in (A, B):
        d.store.client.delete_item(
            TableName=d.store.table, Key=pack({"pk": d.store.partition("NEWS"), "sk": ident})
        )
    # Seed 46 already-approved paper drafts + 2 READY drafts (47th and 48th).
    for i in range(46):
        _seed_paper_draft(
            d.store,
            f"{i:064x}",
            grant=d.permit.grant,
            due=DUE_DAY,
            state="APPROVED",
            target=d.target,
        )
    id_47 = f"{46:064x}"
    id_48 = f"{47:064x}"
    _seed_paper_draft(d.store, id_47, grant=d.permit.grant, due=DUE_DAY, state="READY")
    _seed_paper_draft(d.store, id_48, grant=d.permit.grant, due=DUE_DAY, state="READY")
    # Seed APPROVAL_REVISION at revision=46.
    d.store.client.put_item(
        TableName=d.store.table,
        Item=pack(
            dict(pk=d.store.partition(APPROVAL_REVISION[0]), sk=APPROVAL_REVISION[1], revision=46)
        ),
    )

    # 47th approval: 2*47 + 6 = 100 ops -> SUCCEEDS!
    d47 = desk(isolated)
    d47.decide(id_47, 1, "approve", "47件目承認", confirmed=True, confirmed_article_format="legacy")
    assert d47.store.get("NEWS", id_47)["state"] == "APPROVED"
    assert d47.store.get(*APPROVAL_REVISION)["revision"] == 47

    # 48th approval: 2*48 + 6 = 102 ops > 100 -> rejected with Hold("STORAGE_LIMIT")!
    d48 = desk(isolated)
    before_48 = raw_item(base, d48.store.partition("NEWS"), id_48)
    with pytest.raises(Hold, match="STORAGE_LIMIT"):
        d48.decide(
            id_48, 1, "approve", "48件目超過", confirmed=True, confirmed_article_format="legacy"
        )
    # Non-destructive: row 48 and APPROVAL_REVISION are completely untouched.
    assert raw_item(base, d48.store.partition("NEWS"), id_48) == before_48
    assert d48.store.get(*APPROVAL_REVISION)["revision"] == 47

    # HTTP contract (Plan A): api.handle maps Hold("STORAGE_LIMIT") to HTTP 409 CHECK_REQUIRED.
    def raise_limit(*a, **kw):
        raise Hold("STORAGE_LIMIT")

    monkeypatch.setenv("LOGIN", "https://auth.example.org")
    monkeypatch.setattr(api, "dispatch", raise_limit)
    monkeypatch.setattr(api, "client", lambda _: base.client)
    monkeypatch.setattr(api, "ledger", lambda: base.settings)
    http_resp = api.handle(
        {"requestContext": {"http": {"method": "POST"}}, "rawPath": "/api/admin/decision"},
        operator=True,
    )
    assert http_resp["statusCode"] == 409
    assert '"CHECK_REQUIRED"' in http_resp["body"]

    # Reject and hide are NOT blocked even when at 47 approved (100 ops).
    d48.decide(id_48, 1, "reject", "上限到達時の却下", confirmed=True)
    assert d48.store.get("NEWS", id_48)["state"] == "REJECTED"
    d48.decide(id_47, d48.store.get("NEWS", id_47)["revision"], "hide", "取り下げ", confirmed=True)
    assert d48.store.get("NEWS", id_47)["state"] == "HIDDEN"


def test_approval_precheck_reads_approval_revision_before_found_and_blocks_concurrent_race(
    isolated, monkeypatch
):
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    d = desk(isolated)
    for ident in (A, B):
        d.store.client.delete_item(
            TableName=d.store.table, Key=pack({"pk": d.store.partition("NEWS"), "sk": ident})
        )
    for i in range(46):
        _seed_paper_draft(
            d.store,
            f"{i:064x}",
            grant=d.permit.grant,
            due=DUE_DAY,
            state="APPROVED",
            target=d.target,
        )
    id_47 = f"{46:064x}"
    id_48 = f"{47:064x}"
    _seed_paper_draft(d.store, id_47, grant=d.permit.grant, due=DUE_DAY, state="READY")
    _seed_paper_draft(d.store, id_48, grant=d.permit.grant, due=DUE_DAY, state="READY")
    d.store.client.put_item(
        TableName=d.store.table,
        Item=pack(
            dict(pk=d.store.partition(APPROVAL_REVISION[0]), sk=APPROVAL_REVISION[1], revision=46)
        ),
    )

    # 1. Verify read order: APPROVAL_REVISION get_item happens strictly BEFORE NEWS query (found).
    events = []
    orig_get = base.client.get_item
    orig_query = base.client.query
    orig_tx = base.client.transact_write_items

    def spy_get(**kwargs):
        key = unpack(kwargs["Key"])
        if key["sk"] == APPROVAL_REVISION[1]:
            events.append("read_approval_rev")
        return orig_get(**kwargs)

    def spy_query(**kwargs):
        pk = kwargs["ExpressionAttributeValues"][":pk"]["S"]
        if pk.endswith("#NEWS"):
            events.append("query_news")
        return orig_query(**kwargs)

    # 2. Simulate concurrent approval: while Op2 is committing id_48 (after passing pre-check at 46),
    # Op1 commits id_47 first -> Op2 MUST fail with Conflict (never slipping to 48!).
    raced = False

    def race_tx(**kwargs):
        nonlocal raced
        if not raced:
            raced = True
            d_other = desk(isolated)
            d_other.decide(
                id_47, 1, "approve", "先行47件目", confirmed=True, confirmed_article_format="legacy"
            )
        return orig_tx(**kwargs)

    monkeypatch.setattr(base.client, "get_item", spy_get)
    monkeypatch.setattr(base.client, "query", spy_query)
    monkeypatch.setattr(base.client, "transact_write_items", race_tx)

    d_op2 = desk(isolated)
    with pytest.raises(Conflict):
        d_op2.decide(
            id_48, 1, "approve", "並行48件目", confirmed=True, confirmed_article_format="legacy"
        )
    assert raced is True
    assert events.index("read_approval_rev") < events.index("query_news")
    assert d_op2.store.get("NEWS", id_47)["state"] == "APPROVED"
    assert d_op2.store.get("NEWS", id_48)["state"] == "READY"
    assert d_op2.store.get(*APPROVAL_REVISION)["revision"] == 47

    # Retrying Op2 now sees 47 approved and rejects with Hold("STORAGE_LIMIT").
    monkeypatch.setattr(base.client, "transact_write_items", orig_tx)
    with pytest.raises(Hold, match="STORAGE_LIMIT"):
        desk(isolated).decide(
            id_48, 1, "approve", "再試行48件目", confirmed=True, confirmed_article_format="legacy"
        )


def test_tx_limits_unit_and_end_to_end_item_total_and_duplicate_checks(isolated, monkeypatch):
    # Unit checks for check_tx_limits & ddb_item_size.
    def make_put(idx, payload_len=10):
        item = pack(dict(pk="P", sk=f"K#{idx}", body="x" * payload_len))
        return {"Put": {"TableName": "t", "Item": item}}

    # Op count boundary: 100 OK, 101 -> STORAGE_LIMIT.
    check_tx_limits([make_put(i) for i in range(MAX_TX_OPS)])
    with pytest.raises(Hold, match="STORAGE_LIMIT"):
        check_tx_limits([make_put(i) for i in range(MAX_TX_OPS + 1)])

    # Duplicate physical key -> STORAGE_LIMIT (never silently dropped).
    with pytest.raises(Hold, match="STORAGE_LIMIT"):
        check_tx_limits([make_put(1), make_put(1)])

    # Single item boundary: < 390,000 OK, >= 390,000 -> STORAGE_LIMIT.
    base_put = make_put(0, 0)
    overhead = ddb_item_size(base_put["Put"]["Item"])
    ok_put = make_put(0, MAX_ITEM_BYTES - overhead - 1)
    assert ddb_item_size(ok_put["Put"]["Item"]) == MAX_ITEM_BYTES - 1
    check_tx_limits([ok_put])
    bad_put = make_put(0, MAX_ITEM_BYTES - overhead)
    assert ddb_item_size(bad_put["Put"]["Item"]) == MAX_ITEM_BYTES
    with pytest.raises(Hold, match="STORAGE_LIMIT"):
        check_tx_limits([bad_put])

    # Total transaction size boundary: <= 3,400,000 OK, > 3,400,000 -> STORAGE_LIMIT.
    assert MAX_TX_BYTES == 3_400_000
    chunk = make_put(0, 300_000)
    chunk_size = ddb_item_size(chunk["Put"]["Item"])
    assert chunk_size * 11 <= MAX_TX_BYTES
    check_tx_limits([make_put(i, 300_000) for i in range(11)])
    assert chunk_size * 12 > MAX_TX_BYTES
    with pytest.raises(Hold, match="STORAGE_LIMIT"):
        check_tx_limits([make_put(i, 300_000) for i in range(12)])

    # End-to-end: oversized single item rejected at decide() AND publish() without splitting.
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    monkeypatch.setattr(read_model, "MAX_ITEM_BYTES", 500)
    # Use a tiny custom check_tx_limits wrapper so default arg reads updated threshold.
    orig_check = read_model.check_tx_limits
    monkeypatch.setattr(
        read_model,
        "check_tx_limits",
        lambda actions, **kw: orig_check(
            actions, max_item_bytes=read_model.MAX_ITEM_BYTES, max_tx_bytes=read_model.MAX_TX_BYTES
        ),
    )
    from pjt03.daily import desk as desk_mod

    monkeypatch.setattr(desk_mod, "check_tx_limits", read_model.check_tx_limits)
    with pytest.raises(Hold, match="STORAGE_LIMIT"):
        decide(isolated, "approve", A)

    # Now restore threshold to approve A and B, then lower MAX_TX_BYTES before publish()
    # to confirm publish rejects the ENTIRE issue without splitting!
    monkeypatch.setattr(read_model, "MAX_ITEM_BYTES", MAX_ITEM_BYTES)
    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    move(isolated, 7, 5, DUE_DAY)
    monkeypatch.setattr(read_model, "MAX_TX_BYTES", 2_000)
    with pytest.raises(Hold, match="STORAGE_LIMIT"):
        desk(isolated).publish()
    assert not desk(isolated).store.get("ISSUE", str(DUE_DAY))
    assert not raw_item(base, read_pk(RUN, "ISSUE"), str(DUE_DAY))
    assert desk(isolated).store.get("NEWS", A)["state"] == "APPROVED"
    assert desk(isolated).store.get("NEWS", B)["state"] == "APPROVED"


def test_scoped_read_news_real_ttl_no_sim_expires_and_validation_hardening(isolated, monkeypatch):
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, clock = isolated
    d = desk(isolated)
    store = d.store
    news_pk = read_pk(RUN, "NEWS")
    issue_pk = read_pk(RUN, "ISSUE")
    end_sec = int((NOW + timedelta(days=5)).timestamp())
    valid_sk = read_news_sk(A, 2)

    valid_rn = dict(
        pk=news_pk,
        sk=valid_sk,
        id=A,
        first_revision=2,
        listed=str(DUE_DAY),
        rank=1,
        grant=d.permit.grant,
        target=store.target,
        seal="a" * 64,
        source_digests=[],
        item=dict(id=A, title="見出し", summary="要約"),
        expires_at=end_sec,
        retention_until=end_sec,
    )

    # Invalid READ#NEWS rows rejected with PURPOSE_DENIED.
    bad_news = [
        dict(valid_rn, revision=1),
        dict(valid_rn, expires_at=int(NOW.timestamp()), retention_until=int(NOW.timestamp())),
        dict(
            valid_rn,
            expires_at=int((NOW + RETENTION + timedelta(seconds=1)).timestamp()),
            retention_until=int((NOW + RETENTION + timedelta(seconds=1)).timestamp()),
        ),
        dict(valid_rn, retention_until=end_sec - 1),
        dict(valid_rn, sim_expires=end_sec),
        dict(valid_rn, evidence={"facts": ["leak"]}),
        dict(valid_rn, item=dict(id=A, why="private reason")),
        dict(valid_rn, item=dict(id=A, extra={"nested": {"evidence": ["leak"]}})),
        dict(valid_rn, item=dict(id=A, blocks=[{"facts": ["nested list leak"]}])),
        dict(valid_rn, target=dict(store.target, nested={"evidence": ["leak"]})),
        dict(
            pk=news_pk,
            sk=read_news_sk(A, 2, question=True),
            id=A,
            first_revision=2,
            listed=str(DUE_DAY),
            grant=d.permit.grant,
            target=store.target,
            seal="a" * 64,
            activated_revision=3,
            scheduled_for=str(NEXT_DAY),
            question_digest="b" * 64,
            source_digests=[],
            question=dict(prompt="設問", meta={"why": "nested question leak"}),
            expires_at=end_sec,
            retention_until=end_sec,
        ),
        dict(valid_rn, sk=f"{A}#0"),
        dict(valid_rn, sk=f"{A}#2#EXTRA"),
        dict(valid_rn, source_digests=["not-hex"]),
    ]
    for bad in bad_news:
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            store.commit(bad)

    # Invalid READ#ISSUE rows rejected with PURPOSE_DENIED.
    valid_ri = dict(
        pk=issue_pk,
        sk=str(DUE_DAY),
        at=millis(NOW),
        cutoff=millis(NOW),
        grant=d.permit.grant,
        target=store.target,
        ids=[A],
        seals=["a" * 64],
        first_revisions=[2],
        pending=0,
        candidates=1,
        stale=0,
        carry=0,
        partial=False,
        publication_snapshot=dict(version=2),
    )
    bad_issues = [
        dict(valid_ri, revision=1),
        dict(valid_ri, sk="not-a-date"),
        dict(valid_ri, expires_at=end_sec),
        dict(valid_ri, retention_until=end_sec),
        dict(valid_ri, item={"title": "no body"}),
        dict(valid_ri, evidence={"facts": []}),
        dict(valid_ri, publication_snapshot=dict(version=2, nested={"operator_log": []})),
        dict(valid_ri, ids=[A, A], seals=["a" * 64, "b" * 64], first_revisions=[2, 2]),
        dict(valid_ri, first_revisions=[2, 3]),
    ]
    for bad in bad_issues:
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            store.commit(bad)

    # Commit valid READ#NEWS: physical expires_at == retention_until, NO sim_expires!
    store.commit(dict(valid_rn))
    raw = raw_item(base, news_pk, valid_sk)
    assert raw["expires_at"] == end_sec
    assert raw["retention_until"] == end_sec
    assert "sim_expires" not in raw
    assert store.get(news_pk, valid_sk)["expires_at"] == end_sec

    # Advance real clock past end_sec -> Scoped._logical hides immediately AND forbids overwrite!
    clock.at = NOW + timedelta(days=5, seconds=1)
    assert not store.get(news_pk, valid_sk)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        store.commit(
            dict(
                valid_rn,
                expires_at=int((clock.now() + timedelta(days=5)).timestamp()),
                retention_until=int((clock.now() + timedelta(days=5)).timestamp()),
            )
        )


def test_retention_expire_deletes_only_real_clock_expired_read_news_never_issue_or_stop(
    isolated, monkeypatch
):
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, clock = isolated
    d = desk(isolated)
    # Give A a short release end (NOW + 5d); replace B with a paper draft (30d retention).
    a_row = d.store.get("NEWS", A)
    short_end = NOW + timedelta(days=5)
    a_row["release"]["rights"]["until"] = millis(short_end)
    setup = d.store.get("SETUP", "READY")
    setup["release_grants"][a_row["release"]["rights"]["approval"]] = digest(
        encoded(a_row["release"]["rights"])
    )
    d.store.commit(setup)
    a_row["proof_binding"] = proof_binding(a_row)
    d.store.client.put_item(
        TableName=d.store.table,
        Item=pack(dict(a_row, pk=d.store.partition("NEWS"), expires_at=a_row["retention_until"])),
    )
    d.store.client.delete_item(
        TableName=d.store.table, Key=pack({"pk": d.store.partition("NEWS"), "sk": B})
    )
    _seed_paper_draft(d.store, B, grant=d.permit.grant, due=DUE_DAY, state="READY")

    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    publish(isolated)

    d_pub = desk(isolated)
    a_sk = read_news_sk(A, d_pub.store.get("NEWS", A)["published_revision"])
    b_sk = read_news_sk(B, d_pub.store.get("NEWS", B)["published_revision"])
    news_pk = read_pk(RUN, "NEWS")
    issue_pk = read_pk(RUN, "ISSUE")
    stop_pk_val = read_pk(RUN, "STOP")
    # Also write an immutable STOP row.
    stop_sk = f"ARTICLE#{'9' * 64}"
    d_pub.store.commit(article_stop_row(d_pub.store, "9" * 64, real_now_ms(d_pub.store, NOW)))

    assert raw_item(base, news_pk, a_sk)["expires_at"] == int(short_end.timestamp())
    assert raw_item(base, news_pk, b_sk)["expires_at"] > int(short_end.timestamp())

    # 1. Business clock far ahead (+60 days) while real clock is NOW + 1d -> NOTHING deleted!
    clock.at = NOW + timedelta(days=1)
    retention.expire(desk(isolated).store, minute(DUE_DAY + timedelta(days=60), 7), revoke=False)
    assert raw_item(base, news_pk, a_sk)
    assert raw_item(base, news_pk, b_sk)
    assert raw_item(base, issue_pk, str(DUE_DAY))
    assert raw_item(base, stop_pk_val, stop_sk)

    # 2. Real clock past A's expiry (NOW + 6d) -> A's READ#NEWS physically deleted; B, ISSUE, STOP stay!
    clock.at = NOW + timedelta(days=6)
    retention.expire(desk(isolated).store, minute(DUE_DAY, 7), revoke=False)
    assert not raw_item(base, news_pk, a_sk)
    assert raw_item(base, news_pk, b_sk)
    assert raw_item(base, issue_pk, str(DUE_DAY))
    assert raw_item(base, stop_pk_val, stop_sk)

    # 3. revoke=True deletes remaining READ#NEWS (B), but NEVER deletes READ#ISSUE or READ#STOP!
    retention.expire(desk(isolated).store, minute(DUE_DAY, 7), revoke=True)
    assert not raw_item(base, news_pk, b_sk)
    assert raw_item(base, issue_pk, str(DUE_DAY))
    assert raw_item(base, stop_pk_val, stop_sk)


def test_approval_precheck_counts_scheduled_question_q_in_100_op_boundary(isolated, monkeypatch):
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    d = desk(isolated)
    a_row = d.store.get("NEWS", A)
    a_row["item"]["question"] = _sample_question()
    a_row["proof_binding"] = proof_binding(a_row)
    d.store.client.put_item(
        TableName=d.store.table,
        Item=pack(dict(a_row, pk=d.store.partition("NEWS"), expires_at=a_row["retention_until"])),
    )
    decide(isolated, "approve", A)
    publish(isolated)
    # Schedule A's question for NEXT_DAY (Q=1).
    decide(isolated, "approve_question", A)

    # Move to NEXT_DAY 06:00 and seed 45 approved + 2 READY drafts for NEXT_DAY.
    move(isolated, 6, 0, NEXT_DAY)
    d2 = desk(isolated)
    d2.store.client.delete_item(
        TableName=d2.store.table, Key=pack({"pk": d2.store.partition("NEWS"), "sk": B})
    )
    for i in range(45):
        _seed_paper_draft(
            d2.store,
            f"{i:064x}",
            grant=d2.permit.grant,
            due=NEXT_DAY,
            state="APPROVED",
            target=d2.target,
        )
    id_46 = f"{45:064x}"
    id_47 = f"{46:064x}"
    _seed_paper_draft(d2.store, id_46, grant=d2.permit.grant, due=NEXT_DAY, state="READY")
    _seed_paper_draft(d2.store, id_47, grant=d2.permit.grant, due=NEXT_DAY, state="READY")

    # 46th article + Q=1 -> 2*46 + 2*1 + 6 = 100 ops -> SUCCEEDS!
    d2.decide(
        id_46, 1, "approve", "46件+Q1=100操作", confirmed=True, confirmed_article_format="legacy"
    )
    assert d2.store.get("NEWS", id_46)["state"] == "APPROVED"

    # 47th article + Q=1 -> 2*47 + 2*1 + 6 = 102 ops > 100 -> Hold("STORAGE_LIMIT")!
    with pytest.raises(Hold, match="STORAGE_LIMIT"):
        desk(isolated).decide(
            id_47,
            1,
            "approve",
            "47件+Q1=102操作超過",
            confirmed=True,
            confirmed_article_format="legacy",
        )
    assert desk(isolated).store.get("NEWS", id_47)["state"] == "READY"


def test_approval_precheck_excludes_unknown_damaged_rows_and_commit_filters_non_news(
    isolated, monkeypatch
):
    """Lead checks: _check_approval_limits honors _known(cur), and _commit filters non-NEWS rows."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    d = desk(isolated)
    # Seed damaged rows where _known(cur) is False (missing grant / missing state + malformed
    # release that would raise TypeError inside readable() if _known(cur) were bypassed),
    # plus an unknown-state paper row that prepare_issue must ignore safely.
    damaged_no_grant = dict(
        pk=d.store.partition("NEWS"),
        sk="d" * 64,
        state="APPROVED",
        due=DUE_DAY.isoformat(),
        release="not-a-dict",
        revision=1,
        expires_at=int((NOW + RETENTION).timestamp()),
        retention_until=int((NOW + RETENTION).timestamp()),
    )
    damaged_no_state = dict(
        pk=d.store.partition("NEWS"),
        sk="e" * 64,
        state="",
        grant=d.permit.grant,
        due=DUE_DAY.isoformat(),
        release="not-a-dict",
        revision=1,
        expires_at=int((NOW + RETENTION).timestamp()),
        retention_until=int((NOW + RETENTION).timestamp()),
    )
    damaged_unknown_state = dict(
        pk=d.store.partition("NEWS"),
        sk="f" * 64,
        state="UNKNOWN_STATE",
        grant=d.permit.grant,
        due=DUE_DAY.isoformat(),
        published_at=millis(minute(DUE_DAY - timedelta(days=1), 12)),
        revision=1,
        expires_at=int((NOW + RETENTION).timestamp()),
        retention_until=int((NOW + RETENTION).timestamp()),
    )
    for raw_bad in (damaged_no_grant, damaged_no_state, damaged_unknown_state):
        base.client.put_item(TableName=d.store.table, Item=pack(raw_bad))

    # Approving unrelated normal article A succeeds cleanly without crashing on damaged rows.
    decide(isolated, "approve", A)
    assert desk(isolated).store.get("NEWS", A)["state"] == "APPROVED"

    # Direct _commit with an extra non-NEWS row alongside ISSUE + NEWS ignores the non-NEWS row
    # when building READ#ISSUE / READ#NEWS rows (never treats it as a question attachment).
    move(isolated, 7, 5, DUE_DAY)
    d2 = desk(isolated)
    a_row = d2.store.get("NEWS", A)
    night = d2.store.get("NIGHT", DUE_DAY.isoformat())
    issue_row, changes = d2.select([a_row], night, d2.now(), d2.publication_limit(DUE_DAY))
    extra_marker = dict(pk="NIGHT", sk=A, approval=a_row["approval"], received=0)
    assert d2._commit(issue_row, *changes, extra_marker) is True
    ri = raw_item(base, read_pk(RUN, "ISSUE"), str(DUE_DAY))
    assert ri["ids"] == [A]
    assert "question_updates" not in ri


@pytest.mark.parametrize("clamp_source", ["inputs_retention_until", "inputs_until", "bound_end"])
def test_read_news_body_and_question_clamp_to_news_physical_end_under_inputs_and_bound_end(
    isolated, monkeypatch, clamp_source
):
    """M-1: READ#NEWS body and #Q clamp to NEWS physical expiry under Inputs and bound_end."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    d = desk(isolated)
    # Give A an unapproved question so Day 1 writes body and Day 2 writes #Q.
    a_row = d.store.get("NEWS", A)
    a_row["item"]["question"] = _sample_question()
    a_row["proof_binding"] = proof_binding(a_row)
    d.store.client.put_item(
        TableName=d.store.table,
        Item=pack(dict(a_row, pk=d.store.partition("NEWS"), expires_at=a_row["retention_until"])),
    )
    decide(isolated, "approve", A)

    # Day 1 publish (body row): clamp to short_end (NOW + 3d, strictly shorter than END and 30d).
    short_end = NOW + timedelta(days=3)
    move(isolated, 7, 0, DUE_DAY)
    if clamp_source == "inputs_retention_until":
        inputs = Inputs(
            as_of=minute(DUE_DAY, 7),
            until=NOW + timedelta(days=20),
            retention_until=short_end,
        )
        res1 = shared_run.execute(current(isolated), inputs=inputs)
        assert res1["state"] == "PUBLISHED"
    elif clamp_source == "inputs_until":
        inputs = Inputs(as_of=minute(DUE_DAY, 7), until=short_end)
        res1 = shared_run.execute(current(isolated), inputs=inputs)
        assert res1["state"] == "PUBLISHED"
    else:
        d_pub = desk(isolated)
        d_pub.store.bound_end(A, int(short_end.timestamp()))
        d_pub.publish()

    news_pk = read_pk(RUN, "NEWS")
    raw_news_1 = raw_item(base, d.store.partition("NEWS"), A)
    body_sk = read_news_sk(A, raw_news_1["published_revision"])
    raw_body = raw_item(base, news_pk, body_sk)
    assert raw_news_1["expires_at"] == int(short_end.timestamp())
    assert raw_body["expires_at"] == raw_news_1["expires_at"]
    assert raw_body["retention_until"] == raw_news_1["expires_at"]

    # Day 2 publish (#Q row):
    # First verify M4-2: attempting to clamp SIM#NEWS shorter than existing READ#NEWS body
    # (short_end_q < short_end) is rejected with Hold("PERMISSION_CHANGED") so SIM#NEWS never
    # expires earlier than the immutable READ#NEWS body!
    decide(isolated, "approve_question", A)
    short_end_q = NOW + timedelta(days=2)
    move(isolated, 7, 0, NEXT_DAY)
    if clamp_source == "inputs_retention_until":
        inputs_shorter = Inputs(
            as_of=minute(NEXT_DAY, 7),
            until=NOW + timedelta(days=20),
            retention_until=short_end_q,
        )
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            shared_run.execute(current(isolated), inputs=inputs_shorter)
    elif clamp_source == "inputs_until":
        inputs_shorter = Inputs(as_of=minute(NEXT_DAY, 7), until=short_end_q)
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            shared_run.execute(current(isolated), inputs=inputs_shorter)
    else:
        d_bad = desk(isolated)
        d_bad.store.bound_end(A, int(short_end_q.timestamp()))
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            d_bad.publish()
    assert not raw_item(
        base, news_pk, read_news_sk(A, raw_news_1["published_revision"], question=True)
    )

    # Publishing Day 2 (#Q row) at the same real-clock end (short_end) on the next slot succeeds and clamps #Q cleanly.
    move(isolated, 7, 5, NEXT_DAY)
    if clamp_source == "inputs_retention_until":
        inputs2 = Inputs(
            as_of=minute(NEXT_DAY, 7, 5),
            until=NOW + timedelta(days=20),
            retention_until=short_end,
        )
        res2 = shared_run.execute(current(isolated), inputs=inputs2)
        assert res2["state"] == "NO_PUBLICATION"
    elif clamp_source == "inputs_until":
        inputs2 = Inputs(as_of=minute(NEXT_DAY, 7, 5), until=short_end)
        res2 = shared_run.execute(current(isolated), inputs=inputs2)
        assert res2["state"] == "NO_PUBLICATION"
    else:
        d_pub2 = desk(isolated)
        d_pub2.store.bound_end(A, int(short_end.timestamp()))
        d_pub2.publish()

    raw_news_2 = raw_item(base, d.store.partition("NEWS"), A)
    q_sk = read_news_sk(A, raw_news_1["published_revision"], question=True)
    raw_q = raw_item(base, news_pk, q_sk)
    assert raw_news_2["expires_at"] == int(short_end.timestamp())
    assert raw_q["expires_at"] == raw_news_2["expires_at"]
    assert raw_q["retention_until"] == raw_news_2["expires_at"]


def test_read_news_clamp_order_independent_plan_matches_commit_and_rejects_expired(
    isolated, monkeypatch
):
    """M-1 edge cases: READ#NEWS before NEWS in tx, plan_commit == commit, clamped-expired Hold."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    d = desk(isolated)
    store = d.store
    news_pk = read_pk(RUN, "NEWS")
    long_end = int((NOW + timedelta(days=10)).timestamp())
    short_end = int((NOW + timedelta(days=2)).timestamp())
    a_row = store.get("NEWS", A)
    a_row["retention_until"] = short_end
    rn_sk = read_news_sk(A, 2)
    rn_row = dict(
        pk=news_pk,
        sk=rn_sk,
        id=A,
        first_revision=2,
        listed=str(DUE_DAY),
        rank=1,
        grant=d.permit.grant,
        target=store.target,
        seal="a" * 64,
        source_digests=[],
        item=dict(id=A, title="見出し", summary="要約"),
        expires_at=long_end,
        retention_until=long_end,
    )

    # Order-independent: READ#NEWS placed BEFORE NEWS in the same tx!
    planned = store.plan_commit(dict(rn_row), dict(a_row))
    planned_rn = next(
        unpack(a["Put"]["Item"])
        for a in planned
        if "Put" in a and a["Put"]["Item"]["pk"]["S"] == news_pk
    )
    assert planned_rn["expires_at"] == short_end
    assert planned_rn["retention_until"] == short_end

    store.commit(rn_row, a_row)
    committed_rn = raw_item(base, news_pk, rn_sk)
    assert committed_rn["expires_at"] == short_end
    assert committed_rn["retention_until"] == short_end
    assert rn_row["expires_at"] == short_end
    assert rn_row["retention_until"] == short_end

    # Standalone READ#NEWS commit (without NEWS in the same tx) still clamps to Inputs limit!
    from pjt03.operations import shared_io

    solo_limit = NOW + timedelta(days=1)
    rn_solo = {
        k: v
        for k, v in dict(
            rn_row,
            sk=read_news_sk(B, 3),
            id=B,
            first_revision=3,
            expires_at=long_end,
            retention_until=long_end,
        ).items()
        if k != "revision"
    }
    with shared_io.isolated(store, d.clock, Inputs(as_of=d.clock.now(), until=solo_limit)):
        store.commit(rn_solo)
    assert raw_item(base, news_pk, read_news_sk(B, 3))["expires_at"] == int(solo_limit.timestamp())

    # Clamped expiry <= real now -> BOTH plan_commit and commit reject with Hold("PERMISSION_CHANGED").
    rn_row_b = {
        k: v
        for k, v in dict(
            rn_row, sk=read_news_sk(B, 2), id=B, expires_at=long_end, retention_until=long_end
        ).items()
        if k != "revision"
    }
    store.bound_end(B, int(NOW.timestamp()))
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        store.plan_commit(dict(rn_row_b))
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        store.commit(dict(rn_row_b))
    assert not raw_item(base, news_pk, read_news_sk(B, 2))


def test_expired_read_news_purge_conflict_retries_and_deletes_on_advance(isolated, monkeypatch):
    """Merge point (s3a2_r3 + s3b1): expired READ#NEWS _purge Conflict uses Store.get & retries cleanly."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, clock = isolated
    # Add an unrelated feed rule we can revoke during 07:00 expire() of an expired READ#NEWS row.
    run = current(isolated)
    _, sim_add, _ = shared_run.session(run)
    rule_key = feed_rules.manage(run, sim_add, _feed_payload())
    # Publish A on DUE_DAY with a short 2-day release expiry.
    d = desk(isolated)
    a_row = d.store.get("NEWS", A)
    short_end = NOW + timedelta(days=2)
    a_row["release"]["rights"]["until"] = millis(short_end)
    setup = d.store.get("SETUP", "READY")
    setup["release_grants"][a_row["release"]["rights"]["approval"]] = digest(
        encoded(a_row["release"]["rights"])
    )
    d.store.commit(setup)
    a_row["proof_binding"] = proof_binding(a_row)
    d.store.client.put_item(
        TableName=d.store.table,
        Item=pack(dict(a_row, pk=d.store.partition("NEWS"), expires_at=a_row["retention_until"])),
    )
    decide(isolated, "approve", A)
    publish(isolated)
    a_sk = read_news_sk(A, desk(isolated).store.get("NEWS", A)["published_revision"])
    news_pk = read_pk(RUN, "NEWS")
    assert raw_item(base, news_pk, a_sk)

    # Advance real clock past A's READ#NEWS expiry (so Scoped.get hides it, only Store.get sees it).
    clock.at = NOW + timedelta(days=3)
    assert not desk(isolated).store.get(news_pk, a_sk)
    assert raw_item(base, news_pk, a_sk)

    # Interrupt right before transact_write_items on Delete of expired READ#NEWS during advance(NEXT_DAY).
    orig_tx = base.client.transact_write_items
    fired = False

    def race_read_news_delete(**kwargs):
        nonlocal fired
        items = kwargs.get("TransactItems", [])
        is_rn_del = any(
            "Delete" in entry
            and entry["Delete"]["Key"]["pk"]["S"] == news_pk
            and entry["Delete"]["Key"]["sk"]["S"] == a_sk
            for entry in items
        )
        if is_rn_del and not fired:
            fired = True
            fresh = current(isolated)
            _, sim_inner, _ = shared_run.session(fresh)
            feed_rules.manage(fresh, sim_inner, {"action": "remove", "id": rule_key})
        return orig_tx(**kwargs)

    monkeypatch.setattr(base.client, "transact_write_items", race_read_news_delete)
    res = shared_run.advance(current(isolated), NEXT_DAY)
    assert fired is True
    assert res["state"] == "NO_PUBLICATION"
    # Expired READ#NEWS row was genuinely physically deleted on retry (not skipped by Scoped.get)!
    assert not raw_item(base, news_pk, a_sk)
    assert current(isolated).day == NEXT_DAY
    assert (
        shared_run.session(current(isolated))[0].get("SCHEDULED", slot_id(minute(NEXT_DAY, 7)))[
            "state"
        ]
        == "NO_PUBLICATION"
    )


def test_unpinned_manual_never_writes_read_model(isolated, monkeypatch):
    prepare(isolated, monkeypatch, pinned=False, with_question=False)
    decide(isolated, "approve", A)
    publish(isolated)
    assert all_read_items(isolated[0]) == []


def test_plain_daily_never_writes_read_model(env):
    start(env)
    env[1].at = minute(DUE_DAY, 7, 5)
    wake(env)
    assert all_read_items(env[0]) == []


def test_forbidden_private_key_check_recurses_into_tuples():
    """s3b1_r3 optional #1 & s3b2 optional #5: _has_forbidden_private_key handles tuples & Mapping."""
    from types import MappingProxyType

    from pjt03.daily.read_model import (
        _has_forbidden_private_key,
        validate_issue_row,
        validate_legacy_issues,
        validate_read_news_row,
    )

    assert _has_forbidden_private_key(MappingProxyType({"evidence": ["secret"]})) is True
    assert _has_forbidden_private_key({"nested": (MappingProxyType({"facts": ["x"]}),)}) is True
    assert _has_forbidden_private_key(MappingProxyType({"title": "ok"})) is False

    end_sec = int((NOW + timedelta(days=5)).timestamp())
    rn_row = dict(
        pk=read_pk(RUN, "NEWS"),
        sk=read_news_sk(A, 2),
        id=A,
        first_revision=2,
        listed=str(DUE_DAY),
        rank=1,
        grant="g",
        target=dict(ledger=RUN, run=RUN, readers="owner"),
        seal="a" * 64,
        source_digests=[],
        item=dict(id=A, title="見出し", nested=({"evidence": ["secret"]},)),
        expires_at=end_sec,
        retention_until=end_sec,
    )
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        validate_read_news_row(rn_row, NOW, max_retention=RETENTION)

    rn_proxy = dict(
        rn_row, item=dict(id=A, title="見出し", nested=MappingProxyType({"why": "secret"}))
    )
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        validate_read_news_row(rn_proxy, NOW, max_retention=RETENTION)

    ri_row = dict(
        pk=read_pk(RUN, "ISSUE"),
        sk=str(DUE_DAY),
        at=millis(NOW),
        cutoff=millis(NOW),
        grant="g",
        target=dict(ledger=RUN, run=RUN, readers="owner"),
        ids=[A],
        seals=["a" * 64],
        first_revisions=[2],
        pending=0,
        candidates=1,
        stale=0,
        carry=0,
        partial=False,
        publication_snapshot=dict(nested=({"facts": ["secret"]},)),
    )
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        validate_issue_row(ri_row)

    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        validate_legacy_issues(
            {
                str(DUE_DAY): dict(
                    at=1,
                    grant="g",
                    entries=[MappingProxyType({"evidence": "secret"})],
                )
            },
            expected_grant="g",
        )


def test_standalone_read_news_commit_clamps_to_cached_news_end(isolated, monkeypatch):
    """s3b1_r3 optional #2: standalone READ#NEWS commit clamps to Scoped._ends[('NEWS', id)]."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    d = desk(isolated)
    store = d.store
    news_pk = read_pk(RUN, "NEWS")
    short_end = int((NOW + timedelta(days=2)).timestamp())
    long_end = int((NOW + timedelta(days=10)).timestamp())

    # Save NEWS with a short physical expiry, then read it through a fresh Scoped store so
    # ('NEWS', A) is populated in store._ends with short_end.
    raw_a = raw_item(base, store.partition("NEWS"), A)
    base.client.put_item(
        TableName=base.table,
        Item=pack(dict(raw_a, expires_at=short_end, retention_until=short_end)),
    )
    fresh_store = desk(isolated).store
    assert fresh_store.get("NEWS", A)["sk"] == A
    assert fresh_store._ends[("NEWS", A)] == short_end

    # Commit ONLY READ#NEWS (no NEWS row in this transaction, no Inputs limit, no bound_end).
    rn_sk = read_news_sk(A, 2)
    rn_row = dict(
        pk=news_pk,
        sk=rn_sk,
        id=A,
        first_revision=2,
        listed=str(DUE_DAY),
        rank=1,
        grant=d.permit.grant,
        target=fresh_store.target,
        seal="a" * 64,
        source_digests=[],
        item=dict(id=A, title="見出し", summary="要約"),
        expires_at=long_end,
        retention_until=long_end,
    )
    planned = fresh_store.plan_commit(dict(rn_row))
    planned_rn = next(
        unpack(a["Put"]["Item"])
        for a in planned
        if "Put" in a and a["Put"]["Item"]["pk"]["S"] == news_pk
    )
    assert planned_rn["expires_at"] == short_end
    assert planned_rn["retention_until"] == short_end

    fresh_store.commit(rn_row)
    committed = raw_item(base, news_pk, rn_sk)
    assert committed["expires_at"] == short_end
    assert committed["retention_until"] == short_end
    assert rn_row["expires_at"] == short_end
    assert rn_row["retention_until"] == short_end
