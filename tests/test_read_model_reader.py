"""Stage 4: pinned owner reader cutover to READ#ISSUE/READ#NEWS/READ#STOP (fail-closed)."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta

import pytest
from manual_case import RUN, current, pin
from test_approval_target import NEXT_DAY, A, B, decide, desk, move, news, prepare, publish
from test_article_stop import raw_item
from test_daily_cycle import MORNING
from test_early_operations import isolated as isolated
from test_interests import ONE
from test_manual_visibility import DUE_DAY, NOW, _build_release_article, _sample_question
from test_operations import call, dispatch, mock_services, start, wake
from test_operations import env as env
from test_read_model_publish import _seed_paper_draft
from test_source_stop import _feed_payload, _seed_release_news

from pjt03.adapters.dynamo import pack, unpack
from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.approval import proof_binding
from pjt03.daily.desk import Desk, minute
from pjt03.daily.read_model import (
    article_stop_row,
    article_stop_sk,
    read_news_sk,
    read_pk,
    real_now_ms,
    source_stop_sk,
)
from pjt03.operations import console, feed_rules, shared_run
from pjt03.reader.contract import ApiError

SIM_NEWS = f"SIM#{RUN}#NEWS"
SIM_ISSUE = f"SIM#{RUN}#ISSUE"
C = "c" * 64
D = "d" * 64


def _raw_put(base, pk: str, sk: str, row: dict) -> None:
    base.client.put_item(TableName=base.table, Item=pack(dict(row, pk=pk, sk=sk)))


def _raw_delete(base, pk: str, sk: str) -> None:
    base.client.delete_item(TableName=base.table, Key=pack({"pk": pk, "sk": sk}))


def _tx_ops(tx):
    result = []
    for entry in tx:
        kind = next(iter(entry))
        op = entry[kind]
        item = unpack(op["Item"]) if "Item" in op else unpack(op["Key"])
        result.append((kind, item["pk"], item["sk"], op.get("ConditionExpression", "")))
    return result


@contextmanager
def _block_sim_editorial_access(client, monkeypatch):
    """Simulate web IAM least privilege: forbid any read or write/check on SIM#*#NEWS/ISSUE."""
    blocked_pks = {SIM_NEWS, SIM_ISSUE}
    orig_get = client.get_item
    orig_query = client.query
    orig_tx = client.transact_write_items
    seen_txs = []

    def guarded_get(**kwargs):
        pk = kwargs["Key"]["pk"]["S"]
        assert pk not in blocked_pks, f"Forbidden GetItem on editorial partition {pk}"
        return orig_get(**kwargs)

    def guarded_query(**kwargs):
        pk = kwargs["ExpressionAttributeValues"][":pk"]["S"]
        assert pk not in blocked_pks, f"Forbidden Query on editorial partition {pk}"
        return orig_query(**kwargs)

    def guarded_tx(**kwargs):
        ops = _tx_ops(kwargs["TransactItems"])
        for kind, pk, sk, _ in ops:
            assert pk not in blocked_pks, f"Forbidden {kind} on editorial partition {pk}/{sk}"
        seen_txs.append(ops)
        return orig_tx(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(client, "get_item", guarded_get)
        patch.setattr(client, "query", guarded_query)
        patch.setattr(client, "transact_write_items", guarded_tx)
        yield seen_txs


def _add_release_draft(isolated, eid: str, *, due=NEXT_DAY, with_question: bool = False) -> None:
    store = desk(isolated).store
    setup = store.get("SETUP", "READY")
    row = _build_release_article(
        eid,
        grant=setup["grant"],
        plan=setup["discovery_plan"],
        with_question=with_question,
        state="READY",
        title=f"架空新号記事 {eid[:6]}",
    )
    row["due"] = str(due)
    row["published_at"] = millis(minute(due - timedelta(days=1), 12))
    row["ready_at"] = row["published_at"]
    row["review_until"] = millis(minute(due, 7, 15)) // 1000
    rights = row["release"]["rights"]
    rights["day"] = str(due)
    rights["source_date"] = str(due - timedelta(days=1))
    rights["review_until"] = row["review_until"]
    row["proof_binding"] = proof_binding(row)
    setup["primary_approvals"].append(rights["approval"])
    setup["release_grants"][rights["approval"]] = digest(encoded(rights))
    store.commit(setup, row)


def test_new_issue_zero_sim_news_or_issue_access_and_exact_condition_checks(isolated, monkeypatch):
    """Under web least-privilege blocker, all reader ops run with 0 SIM#NEWS/SIM#ISSUE accesses."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    # Add a feed rule and attach it to A so SOURCE#<digest> STOP guards are also exercised.
    run = current(isolated)
    store, sim, permit = shared_run.session(run)
    rule_key = feed_rules.manage(run, sim, _feed_payload())
    run = current(isolated)
    store, sim, permit = shared_run.session(run)
    owner_setup = run.base.get("SETUP", "READY")
    _raw_delete(base, SIM_NEWS, A)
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
    a_seeded["seal"] = article_seal_from(a_seeded)
    _raw_put(base, SIM_NEWS, A, dict(a_seeded, expires_at=a_seeded["retention_until"]))
    decide(isolated, "approve", B)
    publish(isolated)

    a_first_rev = news(isolated, A)["published_revision"]
    issue_pk = read_pk(RUN, "ISSUE")
    news_pk = read_pk(RUN, "NEWS")
    stop_pk = read_pk(RUN, "STOP")
    a_body_sk = read_news_sk(A, a_first_rev, question=False)
    a_q_sk = read_news_sk(A, a_first_rev, question=True)

    # 1. Day 1 (without #Q): list, detail, interest ON/OFF, issue_order -> ZERO SIM#NEWS/ISSUE calls!
    with _block_sim_editorial_access(base.client, monkeypatch) as seen_txs:
        listed = dispatch(isolated, "v1/news")
        assert [i["entry_id"] for i in listed["items"]] == [A, B]
        assert listed["status"] == "PUBLISHED"

        detail_a = dispatch(isolated, f"v1/news/{A}")
        assert detail_a["kind"] == "article"
        assert "question" not in detail_a
        ver1 = detail_a["article"]["entry_version"]

        # Verify exact ConditionCheck keys on detail write: STOP(ARTICLE#, SOURCE#), READ#NEWS(body, #Q absent), READ#ISSUE.
        assert len(seen_txs) == 1
        checks = {(pk, sk): cond for kind, pk, sk, cond in seen_txs[0] if kind == "ConditionCheck"}
        assert checks[(stop_pk, article_stop_sk(A))] == "attribute_not_exists(pk)"
        assert checks[(stop_pk, source_stop_sk(rule_key))] == "attribute_not_exists(pk)"
        assert checks[(news_pk, a_body_sk)] == "#rev = :rev"
        assert checks[(news_pk, a_q_sk)] == "attribute_not_exists(pk)"
        assert checks[(issue_pk, str(DUE_DAY))] == "#rev = :rev"

        # Interest GET, ON, idempotent ON, OFF under blocker.
        assert (
            dispatch(isolated, f"v1/news/{A}/interest", query=f"entry_version={ver1}")["interested"]
            is False
        )
        assert (
            dispatch(
                isolated, f"v1/news/{A}/interest", {"entry_version": ver1, "interested": True}
            )["interested"]
            is True
        )
        assert (
            dispatch(
                isolated, f"v1/news/{A}/interest", {"entry_version": ver1, "interested": True}
            )["interested"]
            is True
        )
        assert (
            dispatch(
                isolated, f"v1/news/{A}/interest", {"entry_version": ver1, "interested": False}
            )["interested"]
            is False
        )
        # issue_order also makes 0 SIM#NEWS/ISSUE calls.
        assert desk(isolated).issue_order() == {str(DUE_DAY): [A, B]}

    # 2. Schedule & publish #Q on NEXT_DAY (editorial path outside web blocker).
    decide(isolated, "approve_question", A)
    move(isolated, 7, 5, NEXT_DAY)
    day2 = desk(isolated).publish()
    assert day2["question_updates"] == [A]

    # 3. Day 2 (with active #Q): list, detail, answer, resend, interest ON/OFF -> ZERO SIM#NEWS/ISSUE!
    with _block_sim_editorial_access(base.client, monkeypatch) as seen_txs:
        listed2 = dispatch(isolated, "v1/news")
        item_a = next(i for i in listed2["items"] if i["entry_id"] == A)
        ver2 = item_a["entry_version"]
        assert ver2 != ver1

        detail_q = dispatch(isolated, f"v1/news/{A}")
        assert detail_q["kind"] == "exercise"
        assert detail_q["article"]["entry_version"] == ver2
        assert detail_q["question"] is not None
        assert detail_q["operation"] is not None

        # Verify #Q revision ConditionCheck and both READ#ISSUE checks (DUE_DAY and NEXT_DAY).
        detail_checks = {
            (pk, sk): cond for kind, pk, sk, cond in seen_txs[-1] if kind == "ConditionCheck"
        }
        assert detail_checks[(stop_pk, article_stop_sk(A))] == "attribute_not_exists(pk)"
        assert detail_checks[(stop_pk, source_stop_sk(rule_key))] == "attribute_not_exists(pk)"
        assert detail_checks[(news_pk, a_body_sk)] == "#rev = :rev"
        assert detail_checks[(news_pk, a_q_sk)] == "#rev = :rev"
        assert detail_checks[(issue_pk, str(DUE_DAY))] == "#rev = :rev"
        assert detail_checks[(issue_pk, str(NEXT_DAY))] == "#rev = :rev"

        # Answer and idempotent resend.
        q_path = f"v1/practice/{detail_q['question']['question_id']}/answers"
        sub = dict(
            entry_id=A,
            entry_version=ver2,
            question_version=detail_q["question"]["question_version"],
            operation_id=detail_q["operation"]["operation_id"],
            choice=0,
            reason=0,
        )
        first_ans = dispatch(isolated, q_path, sub)
        assert first_ans["already_counted"] is False
        second_ans = dispatch(isolated, q_path, sub)
        assert second_ans["already_counted"] is True

        # Interest ON & OFF with updated version.
        assert (
            dispatch(
                isolated, f"v1/news/{A}/interest", {"entry_version": ver2, "interested": True}
            )["interested"]
            is True
        )
        assert (
            dispatch(
                isolated, f"v1/news/{A}/interest", {"entry_version": ver2, "interested": False}
            )["interested"]
            is False
        )


def article_seal_from(row):
    from pjt03.daily.approval import article_seal

    return article_seal(row)


def test_pagination_and_cursor_continuation_after_withdrawal_uses_only_read_model(
    isolated, monkeypatch
):
    """Paging across >20 items continues seamlessly after cursor-anchor withdrawal with 0 SIM reads."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    d = desk(isolated)
    grant, target = d.permit.grant, d.target
    # Seed 23 additional approved paper drafts on DUE_DAY (total 25 with A and B).
    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    extra_ids = [f"{i:064x}" for i in range(1, 24)]
    for eid in extra_ids:
        _seed_paper_draft(d.store, eid, grant=grant, due=DUE_DAY, state="APPROVED", target=target)
    issue = publish(isolated)
    assert len(issue["ids"]) == 25
    full_order = issue["ids"]

    with _block_sim_editorial_access(base.client, monkeypatch):
        page1 = dispatch(isolated, "v1/news")
        assert len(page1["items"]) == 20
        assert [i["entry_id"] for i in page1["items"]] == full_order[:20]
        cursor = page1["next_cursor"]
        assert cursor is not None

        # Withdraw the 20th article (the cursor anchor itself!) via ARTICLE# STOP.
        anchor_id = full_order[19]
        d_stop = desk(isolated)
        d_stop.store.commit(
            article_stop_row(d_stop.store, anchor_id, real_now_ms(d_stop.store, NOW))
        )

        # Page 2 must resume from READ#ISSUE order without touching SIM#NEWS/SIM#ISSUE.
        page2 = dispatch(isolated, "v1/news", query=f"cursor={cursor}")
        assert [i["entry_id"] for i in page2["items"]] == full_order[20:]
        assert page2["next_cursor"] is None


def test_admin_desk_within_admin_iam_and_overtaken_catches_question_publish(isolated, monkeypatch):
    """admin/desk uses only GetItem/Query on READ#ISSUE/NEWS, GetItem on STOP, and detects #Q race."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    d = desk(isolated)
    a_row = d.store.get("NEWS", A)
    a_row["item"]["question"] = _sample_question()
    a_row["proof_binding"] = proof_binding(a_row)
    _raw_put(base, SIM_NEWS, A, dict(a_row, expires_at=a_row["retention_until"]))
    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    publish(isolated)

    # Record an interest on A so interests.summary is populated.
    ver_a = dispatch(isolated, f"v1/news/{A}")["article"]["entry_version"]
    assert dispatch(
        isolated, f"v1/news/{A}/interest", {"entry_version": ver_a, "interested": True}
    )["interested"]

    # Audit every DynamoDB call made by admin/desk against READ#* partitions.
    read_ops = []
    orig_get = base.client.get_item
    orig_query = base.client.query
    orig_tx = base.client.transact_write_items
    orig_put = base.client.put_item
    orig_del = base.client.delete_item
    orig_upd = base.client.update_item

    def spy_get(**kwargs):
        pk = kwargs["Key"]["pk"]["S"]
        if pk.startswith("READ#"):
            read_ops.append(("GetItem", pk))
        return orig_get(**kwargs)

    def spy_query(**kwargs):
        pk = kwargs["ExpressionAttributeValues"][":pk"]["S"]
        if pk.startswith("READ#"):
            read_ops.append(("Query", pk))
        return orig_query(**kwargs)

    def forbid_write(op_name):
        def wrapper(**kwargs):
            if op_name == "TransactWriteItems":
                for kind, pk, sk, _ in _tx_ops(kwargs["TransactItems"]):
                    assert not pk.startswith("READ#"), f"admin/desk must not {kind} {pk}/{sk}"
                return orig_tx(**kwargs)
            key_or_item = kwargs.get("Key") or kwargs.get("Item") or {}
            pk = key_or_item.get("pk", {}).get("S", "")
            assert not pk.startswith("READ#"), f"admin/desk must not {op_name} {pk}"
            return {"PutItem": orig_put, "DeleteItem": orig_del, "UpdateItem": orig_upd}[op_name](
                **kwargs
            )

        return wrapper

    with monkeypatch.context() as patch:
        patch.setattr(base.client, "get_item", spy_get)
        patch.setattr(base.client, "query", spy_query)
        patch.setattr(base.client, "transact_write_items", forbid_write("TransactWriteItems"))
        patch.setattr(base.client, "put_item", forbid_write("PutItem"))
        patch.setattr(base.client, "delete_item", forbid_write("DeleteItem"))
        patch.setattr(base.client, "update_item", forbid_write("UpdateItem"))
        board = dispatch(isolated, "admin/desk")

    assert board["metrics"]["published"] == 2
    assert len(board["interests"]["articles"]) == 1
    assert board["interests"]["articles"][0]["entry_id"] == A
    assert board["interests"]["articles"][0]["count"] == 1
    assert any(op == "Query" and pk.endswith("#ISSUE") for op, pk in read_ops)
    assert any(op == "Query" and pk.endswith("#NEWS") for op, pk in read_ops)
    assert any(op == "GetItem" and pk.endswith("#STOP") for op, pk in read_ops)

    # Schedule #Q and trigger publish BETWEEN console.insights() and reader.listing():
    # overtaken() must detect the newly activated #Q and re-read dashboard once.
    decide(isolated, "approve_question", A)
    move(isolated, 7, 5, NEXT_DAY)
    orig_insights = console.insights
    published_midway = False
    calls_count = 0

    def insights_then_publish(*args, **kwargs):
        nonlocal published_midway, calls_count
        calls_count += 1
        res = orig_insights(*args, **kwargs)
        if not published_midway:
            published_midway = True
            desk(isolated).publish()
        return res

    monkeypatch.setattr(console, "insights", insights_then_publish)
    board2 = dispatch(isolated, "admin/desk")
    assert calls_count == 2
    a_admin = next(i for i in board2["articles"] if i["id"] == A)
    assert a_admin["with_question"] is True and "question_scheduled_for" not in a_admin


@pytest.mark.parametrize(
    "mutation",
    [
        "delete_body",
        "wrong_grant",
        "wrong_target_ledger",
        "wrong_target_readers",
        "wrong_seal",
        "wrong_first_revision",
        "wrong_rank",
        "wrong_listed",
        "malformed_listed_list",
        "forbidden_key_top",
        "forbidden_key_sim_expires",
        "forbidden_key_in_item",
        "expired_real_clock",
        "mismatched_retention_until",
        "bad_source_digests",
        "malformed_item",
    ],
)
def test_no_fallback_to_sim_on_read_news_missing_corrupted_tampered_or_expired(
    isolated, monkeypatch, mutation
):
    """Any READ#NEWS body anomaly isolates only A and NEVER falls back to intact SIM#NEWS/A."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, clock = isolated
    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    publish(isolated)

    news_pk = read_pk(RUN, "NEWS")
    a_rev = news(isolated, A)["published_revision"]
    a_sk = read_news_sk(A, a_rev, question=False)
    raw = raw_item(base, news_pk, a_sk)

    if mutation == "delete_body":
        _raw_delete(base, news_pk, a_sk)
    else:
        bad = deepcopy(raw)
        if mutation == "wrong_grant":
            bad["grant"] = "0" * 64
        elif mutation == "wrong_target_ledger":
            bad["target"]["ledger"] = "f" * 32
        elif mutation == "wrong_target_readers":
            bad["target"]["readers"] = "reader"
        elif mutation == "wrong_seal":
            bad["seal"] = "0" * 64
        elif mutation == "wrong_first_revision":
            bad["first_revision"] = a_rev + 1
        elif mutation == "wrong_rank":
            bad["rank"] = 2
        elif mutation == "wrong_listed":
            bad["listed"] = str(NEXT_DAY)
        elif mutation == "malformed_listed_list":
            bad["listed"] = []
        elif mutation == "forbidden_key_top":
            bad["facts"] = ["leaked"]
        elif mutation == "forbidden_key_sim_expires":
            bad["sim_expires"] = bad["expires_at"]
        elif mutation == "forbidden_key_in_item":
            bad["item"]["why"] = "private"
        elif mutation == "expired_real_clock":
            past = int(clock.now().timestamp())
            bad["expires_at"] = past
            bad["retention_until"] = past
        elif mutation == "mismatched_retention_until":
            bad["retention_until"] = bad["expires_at"] + 60
        elif mutation == "bad_source_digests":
            bad["source_digests"] = ["not-a-hex64"]
        elif mutation == "malformed_item":
            bad["item"] = "not-a-dict"
        _raw_put(base, news_pk, a_sk, bad)

    # SIM#NEWS/A is still 100% intact and PUBLISHED — reader MUST NOT fall back to it!
    assert news(isolated, A)["state"] == "PUBLISHED"
    with _block_sim_editorial_access(base.client, monkeypatch):
        listed = dispatch(isolated, "v1/news")
        assert [i["entry_id"] for i in listed["items"]] == [B]
        assert listed["status"] == "PUBLISHED"
        with pytest.raises(ApiError) as err:
            dispatch(isolated, f"v1/news/{A}")
        assert err.value.status == 404
        with pytest.raises(Hold, match="UNAVAILABLE"):
            desk(isolated).publication(A)
        # B remains healthy.
        assert dispatch(isolated, f"v1/news/{B}")["article"]["entry_id"] == B


@pytest.mark.parametrize(
    "mutation",
    [
        "delete_issue",
        "wrong_grant",
        "wrong_target_ledger",
        "wrong_target_readers",
        "seals_mismatch",
        "first_revisions_mismatch",
        "tampered_snapshot",
        "forbidden_key_why",
        "forbidden_ttl_expires_at",
    ],
)
def test_no_fallback_to_sim_on_read_issue_missing_or_tampered(isolated, monkeypatch, mutation):
    """Missing/corrupted READ#ISSUE fails closed (FAILED, 0 visible, 404 detail) with no SIM fallback."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    publish(isolated)

    issue_pk = read_pk(RUN, "ISSUE")
    day = str(DUE_DAY)
    raw = raw_item(base, issue_pk, day)

    if mutation == "delete_issue":
        _raw_delete(base, issue_pk, day)
    else:
        bad = deepcopy(raw)
        if mutation == "wrong_grant":
            bad["grant"] = "0" * 64
        elif mutation == "wrong_target_ledger":
            bad["target"]["ledger"] = "f" * 32
        elif mutation == "wrong_target_readers":
            bad["target"]["readers"] = "reader"
        elif mutation == "seals_mismatch":
            bad["seals"] = ["0" * 64, bad["seals"][1]]
        elif mutation == "first_revisions_mismatch":
            bad["first_revisions"] = [bad["first_revisions"][0] + 1, *bad["first_revisions"][1:]]
        elif mutation == "tampered_snapshot":
            bad["publication_snapshot"]["digest"] = "0" * 64
        elif mutation == "forbidden_key_why":
            bad["why"] = "private"
        elif mutation == "forbidden_ttl_expires_at":
            bad["expires_at"] = int((NOW + timedelta(days=5)).timestamp())
        _raw_put(base, issue_pk, day, bad)

    # SIM#ISSUE is still intact — reader MUST NOT fall back to it!
    assert desk(isolated).store.get("ISSUE", day)["ids"] == [A, B]
    with _block_sim_editorial_access(base.client, monkeypatch):
        listed = dispatch(isolated, "v1/news")
        if mutation == "first_revisions_mismatch":
            # Same-length mismatch on A's first_revision only: A is hidden (404, no fallback), B stays visible.
            assert [i["entry_id"] for i in listed["items"]] == [B]
            assert listed["status"] == "PUBLISHED"
            with pytest.raises(ApiError) as err_a:
                dispatch(isolated, f"v1/news/{A}")
            assert err_a.value.status == 404
            assert dispatch(isolated, f"v1/news/{B}")["article"]["entry_id"] == B
        else:
            assert listed["items"] == []
            assert listed["status"] == "FAILED"
            for key in (A, B):
                with pytest.raises(ApiError) as err:
                    dispatch(isolated, f"v1/news/{key}")
                assert err.value.status == 404


def test_all_six_edition_states_on_read_model(isolated, monkeypatch):
    """Verify PENDING, PUBLISHED, PARTIAL, FAILED, WITHHELD, EMPTY from READ#ISSUE/NEWS/STOP."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    issue_pk = read_pk(RUN, "ISSUE")

    # 1. PENDING (before publish)
    with _block_sim_editorial_access(base.client, monkeypatch):
        assert dispatch(isolated, "v1/news")["status"] == "PENDING"

    # 2. EMPTY (publish with 0 approved, 0 pending, night=DONE -> partial=False)
    d = desk(isolated)
    d.decide(A, news(isolated, A)["revision"], "reject", "却下", confirmed=True)
    d.decide(B, news(isolated, B)["revision"], "reject", "却下", confirmed=True)
    publish(isolated)
    with _block_sim_editorial_access(base.client, monkeypatch):
        assert dispatch(isolated, "v1/news")["status"] == "EMPTY"

    # 3. WITHHELD (ids=[], pending=1, partial=False)
    ri_empty = raw_item(base, issue_pk, str(DUE_DAY))
    _raw_put(base, issue_pk, str(DUE_DAY), dict(ri_empty, pending=1))
    with _block_sim_editorial_access(base.client, monkeypatch):
        assert dispatch(isolated, "v1/news")["status"] == "WITHHELD"

    # 4. PUBLISHED -> PARTIAL -> FAILED -> WITHHELD on NEXT_DAY with article C.
    _add_release_draft(isolated, C, due=NEXT_DAY, with_question=False)
    decide(isolated, "approve", C)
    # Set night=DONE for NEXT_DAY so partial=False initially.
    d_next = desk(isolated)
    d_next.store.commit(dict(pk="NIGHT", sk=str(NEXT_DAY), grant=d_next.permit.grant, state="DONE"))
    move(isolated, 7, 5, NEXT_DAY)
    desk(isolated).publish()
    with _block_sim_editorial_access(base.client, monkeypatch):
        assert dispatch(isolated, "v1/news")["status"] == "PUBLISHED"

    # Set partial=True on READ#ISSUE/NEXT_DAY -> PARTIAL while C is visible, FAILED once C is stopped.
    ri_next = raw_item(base, issue_pk, str(NEXT_DAY))
    _raw_put(base, issue_pk, str(NEXT_DAY), dict(ri_next, partial=True))
    with _block_sim_editorial_access(base.client, monkeypatch):
        assert dispatch(isolated, "v1/news")["status"] == "PARTIAL"

    # Stop C -> FAILED when partial=True, WITHHELD when partial=False.
    d_stop = desk(isolated)
    d_stop.store.commit(article_stop_row(d_stop.store, C, real_now_ms(d_stop.store, NOW)))
    with _block_sim_editorial_access(base.client, monkeypatch):
        assert dispatch(isolated, "v1/news")["status"] == "FAILED"

    _raw_put(base, issue_pk, str(NEXT_DAY), dict(ri_next, partial=False))
    with _block_sim_editorial_access(base.client, monkeypatch):
        assert dispatch(isolated, "v1/news")["status"] == "WITHHELD"


@pytest.mark.parametrize(
    "case",
    [
        "delete_q",
        "expired_q",
        "mismatched_q_retention",
        "wrong_q_seal",
        "wrong_q_listed",
        "wrong_q_grant",
        "wrong_q_target",
        "wrong_q_activated_revision",
        "wrong_q_scheduled_for",
        "wrong_q_source_digests",
        "forbidden_key_in_q",
        "detached_q_no_issue_update",
        "duplicate_issue_question_updates",
    ],
)
def test_question_q_failure_modes_ignore_q_and_reject_stale_answers(isolated, monkeypatch, case):
    """Expired, missing, detached, or tampered #Q is never applied; stale answers get 409."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, clock = isolated
    d = desk(isolated)
    a_row = d.store.get("NEWS", A)
    a_row["item"]["question"] = _sample_question()
    a_row["proof_binding"] = proof_binding(a_row)
    _raw_put(base, SIM_NEWS, A, dict(a_row, expires_at=a_row["retention_until"]))
    decide(isolated, "approve", A)
    publish(isolated)
    decide(isolated, "approve_question", A)
    move(isolated, 7, 5, NEXT_DAY)
    desk(isolated).publish()

    # Open detail while #Q is healthy to capture a valid operation receipt.
    opened_q = dispatch(isolated, f"v1/news/{A}")
    assert opened_q["kind"] == "exercise"
    q_path = f"v1/practice/{opened_q['question']['question_id']}/answers"
    sub = dict(
        entry_id=A,
        entry_version=opened_q["article"]["entry_version"],
        question_version=opened_q["question"]["question_version"],
        operation_id=opened_q["operation"]["operation_id"],
        choice=0,
        reason=0,
    )

    issue_pk = read_pk(RUN, "ISSUE")
    news_pk = read_pk(RUN, "NEWS")
    a_first_rev = news(isolated, A)["published_revision"]
    q_sk = read_news_sk(A, a_first_rev, question=True)
    raw_q = raw_item(base, news_pk, q_sk)

    if case == "delete_q":
        _raw_delete(base, news_pk, q_sk)
    elif case == "detached_q_no_issue_update":
        ri2 = raw_item(base, issue_pk, str(NEXT_DAY))
        ri2.pop("question_updates", None)
        _raw_put(base, issue_pk, str(NEXT_DAY), ri2)
    elif case == "duplicate_issue_question_updates":
        day3 = str(NEXT_DAY + timedelta(days=1))
        ri2 = deepcopy(raw_item(base, issue_pk, str(NEXT_DAY)))
        ri3 = dict(ri2, sk=day3)
        # Re-sign publication_snapshot for day3 so day3 is itself a valid READ#ISSUE.
        from pjt03.daily.publication import _snapshot_digest

        snap = {k: v for k, v in ri3["publication_snapshot"].items() if k != "digest"}
        snap["digest"] = _snapshot_digest(ri3["grant"], day3, ri3["cutoff"], snap)
        ri3["publication_snapshot"] = snap
        _raw_put(base, issue_pk, day3, ri3)
    else:
        bad_q = deepcopy(raw_q)
        if case == "expired_q":
            past = int(clock.now().timestamp())
            bad_q["expires_at"] = past
            bad_q["retention_until"] = past
        elif case == "mismatched_q_retention":
            bad_q["retention_until"] = bad_q["expires_at"] + 60
        elif case == "wrong_q_seal":
            bad_q["seal"] = "0" * 64
        elif case == "wrong_q_listed":
            bad_q["listed"] = str(NEXT_DAY)
        elif case == "wrong_q_grant":
            bad_q["grant"] = "0" * 64
        elif case == "wrong_q_target":
            bad_q["target"]["ledger"] = "f" * 32
        elif case == "wrong_q_activated_revision":
            bad_q["activated_revision"] = raw_q["activated_revision"] + 1
        elif case == "wrong_q_scheduled_for":
            bad_q["scheduled_for"] = str(NEXT_DAY + timedelta(days=1))
        elif case == "wrong_q_source_digests":
            bad_q["source_digests"] = ["1" * 64]
        elif case == "forbidden_key_in_q":
            bad_q["question"]["facts"] = ["private"]
        _raw_put(base, news_pk, q_sk, bad_q)

        # Article body remains readable without the invalid/expired #Q, at first_revision.
    with _block_sim_editorial_access(base.client, monkeypatch) as seen_txs:
        item, backing = desk(isolated).publication(A)
        assert item["question"] is None
        assert item["version"] == a_first_rev
        assert backing.question is None

        # Listing succeeds with updated (non-question) version.
        listed = dispatch(isolated, "v1/news")
        assert [i["entry_id"] for i in listed["items"]] == [A]
        ver_body = listed["items"][0]["entry_version"]

        # M3: Detail AND interest succeed (200 OK, no 409 Conflict) and never return invalid #Q!
        det = dispatch(isolated, f"v1/news/{A}")
        assert det["kind"] == "article"
        assert "question" not in det
        assert det["article"]["entry_version"] == ver_body

        # Verify ConditionCheck on #Q: absent when deleted, physical revision match when remaining.
        detail_checks = {
            (pk, sk): cond for kind, pk, sk, cond in seen_txs[-1] if kind == "ConditionCheck"
        }
        expected_q_cond = "attribute_not_exists(pk)" if case == "delete_q" else "#rev = :rev"
        assert detail_checks[(news_pk, q_sk)] == expected_q_cond

        assert (
            dispatch(
                isolated, f"v1/news/{A}/interest", {"entry_version": ver_body, "interested": True}
            )["interested"]
            is True
        )
        assert (
            dispatch(
                isolated, f"v1/news/{A}/interest", {"entry_version": ver_body, "interested": False}
            )["interested"]
            is False
        )

        # Stale answer against the old #Q version is rejected with 409 STALE_QUESTION.
        with pytest.raises(ApiError) as ans_err:
            dispatch(isolated, q_path, sub)
        assert (ans_err.value.status, ans_err.value.code) == (409, "STALE_QUESTION")


@pytest.mark.parametrize(
    "race,endpoint",
    [
        (race, endpoint)
        for race in (
            "article_stop",
            "source_stop_direct",
            "source_stop_4way",
            "question_appears",
            "real_expiry",
        )
        for endpoint in ("detail", "answer", "interest")
        if not (race == "question_appears" and endpoint == "answer")
    ],
)
def test_concurrent_races_blocked_by_condition_check_and_still_open(
    isolated, monkeypatch, race, endpoint
):
    """Verify atomic blocking of ARTICLE# stop, SOURCE# stop, #Q appearance, and real-clock expiry."""

    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, clock = isolated
    run = current(isolated)
    store, sim, permit = shared_run.session(run)
    rule_key = feed_rules.manage(run, sim, _feed_payload())
    run = current(isolated)
    store, sim, permit = shared_run.session(run)
    owner_setup = run.base.get("SETUP", "READY")
    _raw_delete(base, SIM_NEWS, A)
    with_q = endpoint == "answer"
    a_seeded = _seed_release_news(
        store,
        A,
        grant=permit.grant,
        plan=owner_setup["discovery_plan"],
        target=run.target,
        state="APPROVED",
        rights_extra={"rule_id": rule_key},
        due=DUE_DAY,
        with_question=with_q,
    )
    a_seeded["item"]["question"] = _sample_question()
    a_seeded["seal"] = article_seal_from(a_seeded)
    _raw_put(base, SIM_NEWS, A, dict(a_seeded, expires_at=a_seeded["retention_until"]))
    publish(isolated)

    if race == "question_appears":
        decide(isolated, "approve_question", A)
        move(isolated, 7, 5, NEXT_DAY)

    # Prepare request inputs before installing the race hook.
    detail_before = dispatch(isolated, f"v1/news/{A}")
    entry_ver = detail_before["article"]["entry_version"]
    if endpoint == "answer":
        q_path = f"v1/practice/{detail_before['question']['question_id']}/answers"
        sub = dict(
            entry_id=A,
            entry_version=entry_ver,
            question_version=detail_before["question"]["question_version"],
            operation_id=detail_before["operation"]["operation_id"],
            choice=0,
            reason=0,
        )

    news_pk = read_pk(RUN, "NEWS")
    a_rev = news(isolated, A)["published_revision"]
    body_exp = raw_item(base, news_pk, read_news_sk(A, a_rev, question=False))["expires_at"]

    # Intercept right before transact_write_items (or before_send via Desk.publication for real_expiry).
    raced = False
    orig_tx = base.client.transact_write_items
    orig_pub = Desk.publication
    tx_sent_after_race = 0

    def trigger_race():
        nonlocal raced
        if raced:
            return
        raced = True
        if race == "article_stop":
            decide(isolated, "hide", A)
        elif race == "source_stop_direct":
            # Write ONLY SOURCE#<rule_key> STOP (without touching SETUP/CURRENT) to prove the
            # READ#STOP SOURCE# ConditionCheck itself blocks the transaction atomically.
            from pjt03.daily.read_model import source_stop_row

            d_stop = desk(isolated)
            d_stop.store.commit(
                source_stop_row(d_stop.store, rule_key, real_now_ms(d_stop.store, NOW))
            )
        elif race == "source_stop_4way":
            r = current(isolated)
            _, s, _ = shared_run.session(r)
            feed_rules.manage(r, s, {"action": "remove", "id": rule_key})
        elif race == "question_appears":
            desk(isolated).publish()
        elif race == "real_expiry":
            clock.at = clock.now().replace(microsecond=0) + timedelta(
                seconds=max(0, body_exp - int(clock.now().timestamp()))
            )

    def racing_tx(**kwargs):
        nonlocal tx_sent_after_race
        if race != "real_expiry":
            with monkeypatch.context() as p:
                p.setattr(base.client, "transact_write_items", orig_tx)
                trigger_race()
        if raced:
            tx_sent_after_race += 1
        return orig_tx(**kwargs)

    def pub_then_expire(self, key):
        res = orig_pub(self, key)
        if race == "real_expiry" and not raced:
            trigger_race()
        return res

    monkeypatch.setattr(base.client, "transact_write_items", racing_tx)
    if race == "real_expiry":
        monkeypatch.setattr(Desk, "publication", pub_then_expire)

    def call_endpoint():
        if endpoint == "detail":
            return dispatch(isolated, f"v1/news/{A}")
        if endpoint == "answer":
            return dispatch(isolated, q_path, sub)
        return dispatch(
            isolated, f"v1/news/{A}/interest", {"entry_version": entry_ver, "interested": True}
        )

    if race in ("article_stop", "source_stop_direct"):
        with pytest.raises(ApiError) as err:
            call_endpoint()
        assert err.value.status == 404
        assert raced
    elif race == "source_stop_4way":
        # 4-way sync updates CURRENT.rules + SETUP + SOURCE# STOP; in-flight retry sees 409,
        # and the next fresh request returns 404 UNAVAILABLE with zero OP/STATS written.
        with pytest.raises(ApiError) as err:
            call_endpoint()
        assert err.value.status in (404, 409)
        assert raced
        with pytest.raises(ApiError) as fresh_err:
            dispatch(isolated, f"v1/news/{A}")
        assert fresh_err.value.status == 404
    elif race == "real_expiry":
        with pytest.raises(ApiError) as err:
            call_endpoint()
        assert err.value.status == 404
        # Blocked by _still_open / before_send BEFORE sending TransactWriteItems!
        assert tx_sent_after_race == 0
    elif race == "question_appears":
        if endpoint == "detail":
            # ConditionCheck on #Q absent failed with Conflict -> retried and returned new exercise!
            res = call_endpoint()
            assert res["kind"] == "exercise"
            assert res["question"] is not None
            assert res["article"]["entry_version"] != entry_ver
        else:
            # Interest with stale pre-#Q entry_version fails with 409 CHECK_REQUIRED.
            with pytest.raises(ApiError) as err:
                call_endpoint()
            assert (err.value.status, err.value.code) == (409, "CHECK_REQUIRED")
            assert not list(desk(isolated).store.query("STATS", "INTEREST#"))


def test_mixed_legacy_and_new_issues_listing_detail_sort_cursor_guards_and_overlap(
    isolated, monkeypatch
):
    """Mixed CURRENT.legacy_issues (Day 1) + READ#ISSUE/NEWS (Day 2) merge cleanly & fail closed."""
    prepare(isolated, monkeypatch, pinned=False, with_question=False)
    base, _ = isolated
    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    publish(isolated)
    # Withdraw B pre-pin so Day 1 legacy has A (visible) and B (withdrawn=True).
    decide(isolated, "hide", B)

    # Pin ledger -> imports Day 1 into CURRENT.legacy_issues.
    pin(isolated, monkeypatch, current(isolated))

    # Publish Day 2 post-pin with new articles C and D (written to READ#ISSUE/READ#NEWS).
    _add_release_draft(isolated, C, due=NEXT_DAY, with_question=False)
    _add_release_draft(isolated, D, due=NEXT_DAY, with_question=False)
    d_next = desk(isolated)
    d_next.store.commit(dict(pk="NIGHT", sk=str(NEXT_DAY), grant=d_next.permit.grant, state="DONE"))
    decide(isolated, "approve", C)
    decide(isolated, "approve", D)
    move(isolated, 7, 5, NEXT_DAY)
    day2 = desk(isolated).publish()
    assert set(day2["ids"]) == {C, D}
    c_d_order = day2["ids"]

    # 1. Mixed listing: newest day first (Day 2 READ#NEWS, then Day 1 legacy), edition = PUBLISHED.
    listed = dispatch(isolated, "v1/news")
    assert [i["entry_id"] for i in listed["items"]] == [*c_d_order, A]
    assert listed["status"] == "PUBLISHED"

    # 2. Detail on post-pin new article C makes ZERO SIM#NEWS / SIM#ISSUE reads even when legacy exists!
    with _block_sim_editorial_access(base.client, monkeypatch):
        det_c = dispatch(isolated, f"v1/news/{C}")
        assert det_c["article"]["entry_id"] == C
        # issue_order combines Day 2 (READ#ISSUE) and Day 1 (CURRENT.legacy_issues) with 0 SIM reads!
        assert desk(isolated).issue_order() == {
            str(NEXT_DAY): c_d_order,
            str(DUE_DAY): [A, B],
        }

    # 3. Legacy article A detail & interest include BOTH SIM#NEWS revision AND READ#STOP ARTICLE# absent!
    tx_calls = []
    orig_tx = base.client.transact_write_items

    def spy_tx(**kwargs):
        tx_calls.append(_tx_ops(kwargs["TransactItems"]))
        return orig_tx(**kwargs)

    with monkeypatch.context() as p:
        p.setattr(base.client, "transact_write_items", spy_tx)
        det_a = dispatch(isolated, f"v1/news/{A}")
    assert det_a["article"]["entry_id"] == A
    legacy_checks = {
        (pk, sk): cond for kind, pk, sk, cond in tx_calls[-1] if kind == "ConditionCheck"
    }
    stop_pk = read_pk(RUN, "STOP")
    assert legacy_checks[(SIM_NEWS, A)] == "#rev = :rev"
    assert legacy_checks[(stop_pk, article_stop_sk(A))] == "attribute_not_exists(pk)"

    # 4. Duplicate day overlap (READ#ISSUE injected on legacy DUE_DAY) -> fail-closed!
    issue_pk = read_pk(RUN, "ISSUE")
    ri_day2 = raw_item(base, issue_pk, str(NEXT_DAY))
    _raw_put(base, issue_pk, str(DUE_DAY), dict(ri_day2, sk=str(DUE_DAY)))
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        desk(isolated).listing()
    for target_id in (A, C):
        with pytest.raises(ApiError) as err:
            dispatch(isolated, f"v1/news/{target_id}")
        assert err.value.status == 404
    _raw_delete(base, issue_pk, str(DUE_DAY))

    # 5. Legacy ID A smuggled into READ#NEWS -> fail-closed!
    news_pk = read_pk(RUN, "NEWS")
    c_rev = news(isolated, C)["published_revision"]
    c_body = raw_item(base, news_pk, read_news_sk(C, c_rev, question=False))
    smuggled_sk = read_news_sk(A, 1, question=False)
    _raw_put(base, news_pk, smuggled_sk, dict(c_body, sk=smuggled_sk, id=A))
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        desk(isolated).listing()
    with pytest.raises(ApiError) as err_a:
        dispatch(isolated, f"v1/news/{A}")
    assert err_a.value.status == 404
    _raw_delete(base, news_pk, smuggled_sk)

    # 6. Post-pin hide on legacy A hides A via ARTICLE# STOP while C and D remain visible!
    decide(isolated, "hide", A)
    listed_after = dispatch(isolated, "v1/news")
    assert [i["entry_id"] for i in listed_after["items"]] == c_d_order
    with pytest.raises(ApiError) as err_hidden:
        dispatch(isolated, f"v1/news/{A}")
    assert err_hidden.value.status == 404


def test_unpinned_manual_unchanged(isolated, monkeypatch):
    """Unpinned manual ledger never accesses READ#* partitions and works unchanged."""
    prepare(isolated, monkeypatch, pinned=False, with_question=True)
    base, _ = isolated
    decide(isolated, "approve_both", A)
    publish(isolated)

    orig_get = base.client.get_item
    orig_query = base.client.query

    def forbid_read_pk_get(**kwargs):
        pk = kwargs["Key"]["pk"]["S"]
        assert not pk.startswith("READ#"), f"Unpinned must not read {pk}"
        return orig_get(**kwargs)

    def forbid_read_pk_query(**kwargs):
        pk = kwargs["ExpressionAttributeValues"][":pk"]["S"]
        assert not pk.startswith("READ#"), f"Unpinned must not query {pk}"
        return orig_query(**kwargs)

    with monkeypatch.context() as p:
        p.setattr(base.client, "get_item", forbid_read_pk_get)
        p.setattr(base.client, "query", forbid_read_pk_query)
        assert [i["entry_id"] for i in dispatch(isolated, "v1/news")["items"]] == [A]
        det = dispatch(isolated, f"v1/news/{A}")
        assert det["kind"] == "exercise"
        assert dispatch(isolated, "admin/desk")["metrics"]["published"] == 1


def test_plain_daily_unchanged(env, monkeypatch):
    """Plain daily ledger never accesses READ#* partitions and works unchanged."""
    mock_services(env, monkeypatch)
    start(env)
    assert wake(env) == "DONE"
    (draft,) = call(env, "admin/desk")["articles"]
    call(
        env,
        "admin/decision",
        dict(
            id=draft["id"],
            version=draft["version"],
            action="approve_both",
            reason="承認",
            confirmed=True,
            confirmed_article_format="legacy",
        ),
    )
    env[1].at = MORNING
    assert wake(env) == "PUBLISHED"

    orig_get = env[0].client.get_item
    orig_query = env[0].client.query

    def forbid_read_pk_get(**kwargs):
        pk = kwargs["Key"]["pk"]["S"]
        assert not pk.startswith("READ#"), f"Daily must not read {pk}"
        return orig_get(**kwargs)

    def forbid_read_pk_query(**kwargs):
        pk = kwargs["ExpressionAttributeValues"][":pk"]["S"]
        assert not pk.startswith("READ#"), f"Daily must not query {pk}"
        return orig_query(**kwargs)

    with monkeypatch.context() as p:
        p.setattr(env[0].client, "get_item", forbid_read_pk_get)
        p.setattr(env[0].client, "query", forbid_read_pk_query)
        listed_daily = call(env, "v1/news", user=ONE)
        assert [i["entry_id"] for i in listed_daily["items"]] == [draft["id"]]
        det_daily = call(env, f"v1/news/{draft['id']}", user=ONE)
        assert det_daily["kind"] == "exercise"


@pytest.mark.parametrize(
    "case_name,mutate",
    [
        # Required text & enum fields missing / blank / wrong type
        ("missing_title", lambda it: it.pop("title")),
        ("blank_title", lambda it: it.update(title="")),
        ("int_title", lambda it: it.update(title=123)),
        ("missing_summary", lambda it: it.pop("summary")),
        ("blank_summary", lambda it: it.update(summary="   ")),
        ("missing_explanation", lambda it: it.pop("explanation")),
        ("blank_explanation", lambda it: it.update(explanation="")),
        ("missing_focus", lambda it: it.pop("focus")),
        ("blank_focus", lambda it: it.update(focus="")),
        ("missing_discussion", lambda it: it.pop("discussion")),
        ("blank_discussion", lambda it: it.update(discussion="")),
        ("missing_relation", lambda it: it.pop("relation")),
        ("blank_relation", lambda it: it.update(relation="")),
        ("missing_topic", lambda it: it.pop("topic")),
        ("blank_topic", lambda it: it.update(topic="")),
        ("missing_news_kind", lambda it: it.pop("news_kind")),
        ("bad_news_kind", lambda it: it.update(news_kind="blog")),
        ("bool_news_kind", lambda it: it.update(news_kind=True)),
        # Lecture fields
        ("missing_primary", lambda it: it.pop("primary")),
        ("bool_primary", lambda it: it.update(primary=True)),
        ("out_of_range_primary_0", lambda it: it.update(primary=0)),
        ("out_of_range_primary_14", lambda it: it.update(primary=14)),
        ("related_not_list", lambda it: it.update(related="1")),
        ("related_bool", lambda it: it.update(related=[True])),
        ("related_out_of_range", lambda it: it.update(related=[14])),
        ("related_duplicate", lambda it: it.update(related=[2, 2])),
        # Source & URL fields
        ("missing_source", lambda it: it.pop("source")),
        ("blank_source", lambda it: it.update(source="")),
        ("list_source", lambda it: it.update(source=[None])),
        ("missing_url", lambda it: it.pop("url")),
        ("http_url", lambda it: it.update(url="http://example.org/a")),
        ("blank_url", lambda it: it.update(url="")),
        ("bad_source_kind", lambda it: it.update(source_kind="unknown")),
        ("bad_source_date", lambda it: it.update(source_date="2027-02-31")),
        ("sources_empty", lambda it: it.update(sources=[])),
        ("sources_none_elem", lambda it: it.update(sources=[None])),
        ("sources_bad_url", lambda it: it.update(sources=[{"issuer": "X", "url": "http://x"}])),
        (
            "sources_extra_key",
            lambda it: it.update(sources=[{"issuer": "X", "url": "https://x.org", "extra": 1}]),
        ),
        # Question / identity / optional fields
        ("missing_question_key", lambda it: it.pop("question")),
        (
            "bad_question_empty_choices",
            lambda it: it.update(question=dict(_sample_question(), choices=[])),
        ),
        ("bad_announced", lambda it: it.update(announced="not-a-date")),
        ("partial_body_fields", lambda it: it.update(detail="詳細だけ")),
        (
            "overlong_body_detail",
            lambda it: it.update(detail="あ" * 301, significance="意義", example="例"),
        ),
        ("bad_article_format", lambda it: it.update(article_format="seven")),
        ("six_without_detail", lambda it: it.update(article_format="six")),
        ("bad_related_note_empty", lambda it: it.update(related_note="")),
        ("bad_related_note_long", lambda it: it.update(related_note="あ" * 101)),
        ("private_feature_flag", lambda it: it.update(private_feature=True)),
        ("bad_state", lambda it: it.update(state="READY")),
        ("bad_version", lambda it: it.update(version=999)),
    ],
)
def test_m2_item_field_corruptions_isolate_only_broken_article_without_crash(
    isolated, monkeypatch, case_name, mutate
):
    """M2: corrupting any READ#NEWS item key isolates only A; listing returns [B], detail=404."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    publish(isolated)

    news_pk = read_pk(RUN, "NEWS")
    a_sk = read_news_sk(A, news(isolated, A)["published_revision"], question=False)
    bad = deepcopy(raw_item(base, news_pk, a_sk))
    mutate(bad["item"])
    _raw_put(base, news_pk, a_sk, bad)

    with _block_sim_editorial_access(base.client, monkeypatch):
        listed = dispatch(isolated, "v1/news")
        assert [i["entry_id"] for i in listed["items"]] == [B], case_name
        with pytest.raises(ApiError) as err:
            dispatch(isolated, f"v1/news/{A}")
        assert (err.value.status, err.value.code) == (404, "UNAVAILABLE"), case_name
        assert dispatch(isolated, f"v1/news/{B}")["article"]["entry_id"] == B


@pytest.mark.parametrize(
    "case_name,mutate",
    [
        ("missing_situation", lambda q: q.pop("situation")),
        ("blank_situation", lambda q: q.update(situation="")),
        ("int_situation", lambda q: q.update(situation=1)),
        ("missing_choices", lambda q: q.pop("choices")),
        ("empty_choices", lambda q: q.update(choices=[])),
        ("short_choices", lambda q: q.update(choices=["a", "b"])),
        ("none_choice", lambda q: q.update(choices=[None, "b", "c"])),
        ("blank_choice", lambda q: q.update(choices=["", "b", "c"])),
        ("missing_reasons", lambda q: q.pop("reasons")),
        ("empty_reasons", lambda q: q.update(reasons=[])),
        ("none_reason", lambda q: q.update(reasons=["a", None, "c"])),
        ("missing_conditions", lambda q: q.pop("conditions")),
        ("short_conditions", lambda q: q.update(conditions=["a", "b"])),
        ("blank_condition", lambda q: q.update(conditions=["a", " ", "c"])),
        ("missing_answer", lambda q: q.pop("answer")),
        ("short_answer", lambda q: q.update(answer=[0])),
        ("out_of_range_answer", lambda q: q.update(answer=[0, 3])),
        ("bool_answer", lambda q: q.update(answer=[True, 0])),
        ("missing_rationale", lambda q: q.pop("rationale")),
        ("blank_rationale", lambda q: q.update(rationale="")),
        ("blank_topic", lambda q: q.update(topic="")),
        ("extra_unexpected_key", lambda q: q.update(unexpected_field="boom")),
    ],
)
def test_m2_question_field_corruptions_disable_only_question_without_crash(
    isolated, monkeypatch, case_name, mutate
):
    """M2+M3: corrupting any #Q.question key disables only #Q; list, detail, and interest succeed."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, _ = isolated
    d = desk(isolated)
    a_row = d.store.get("NEWS", A)
    a_row["item"]["question"] = _sample_question()
    a_row["proof_binding"] = proof_binding(a_row)
    _raw_put(base, SIM_NEWS, A, dict(a_row, expires_at=a_row["retention_until"]))
    decide(isolated, "approve", A)
    publish(isolated)
    decide(isolated, "approve_question", A)
    move(isolated, 7, 5, NEXT_DAY)
    desk(isolated).publish()

    news_pk = read_pk(RUN, "NEWS")
    a_first_rev = news(isolated, A)["published_revision"]
    q_sk = read_news_sk(A, a_first_rev, question=True)
    bad_q = deepcopy(raw_item(base, news_pk, q_sk))
    mutate(bad_q["question"])
    _raw_put(base, news_pk, q_sk, bad_q)

    with _block_sim_editorial_access(base.client, monkeypatch):
        listed = dispatch(isolated, "v1/news")
        assert [i["entry_id"] for i in listed["items"]] == [A], case_name
        det = dispatch(isolated, f"v1/news/{A}")
        assert det["kind"] == "article" and "question" not in det, case_name
        ver = det["article"]["entry_version"]
        assert (
            dispatch(isolated, f"v1/news/{A}/interest", {"entry_version": ver, "interested": True})[
                "interested"
            ]
            is True
        )


def test_m3_corrupted_physical_question_revision_fails_closed(isolated, monkeypatch):
    """M3+r3: physical #Q with invalid/missing revision isolates only A; list returns B, admin OK."""
    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, clock = isolated
    d = desk(isolated)
    a_row = d.store.get("NEWS", A)
    a_row["item"]["question"] = _sample_question()
    a_row["proof_binding"] = proof_binding(a_row)
    _raw_put(base, SIM_NEWS, A, dict(a_row, expires_at=a_row["retention_until"]))
    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    publish(isolated)
    decide(isolated, "approve_question", A)
    move(isolated, 7, 5, NEXT_DAY)
    desk(isolated).publish()

    news_pk = read_pk(RUN, "NEWS")
    a_first_rev = news(isolated, A)["published_revision"]
    q_sk = read_news_sk(A, a_first_rev, question=True)
    raw_q = raw_item(base, news_pk, q_sk)
    past = int(clock.now().timestamp())
    cases = [
        dict(raw_q, revision=0),
        dict(raw_q, revision="bad"),
        dict(raw_q, revision=True),
        {k: v for k, v in raw_q.items() if k != "revision"},
        # Also when the corrupted physical #Q is already expired (hidden by Scoped.query).
        dict(raw_q, revision=0, expires_at=past, retention_until=past),
    ]
    for bad_q in cases:
        _raw_put(base, news_pk, q_sk, bad_q)
        with _block_sim_editorial_access(base.client, monkeypatch):
            listed = dispatch(isolated, "v1/news")
            assert [i["entry_id"] for i in listed["items"]] == [B]
            with pytest.raises(ApiError) as err:
                dispatch(isolated, f"v1/news/{A}")
            assert err.value.status == 404
            det_b = dispatch(isolated, f"v1/news/{B}")
            assert det_b["article"]["entry_id"] == B
        board = dispatch(isolated, "admin/desk")
        assert board["metrics"]["published"] == 1


@pytest.mark.parametrize("path", ["decide", "revoke", "recovery"])
def test_m4_expiry_inversion_prevented_and_emergency_takedown_succeeds_after_sim_expiry(
    isolated, monkeypatch, path
):
    """M4: (1) short Inputs on Day 2 publish is rejected to prevent inversion;
    (2) even if SIM#NEWS expired/missing while READ#NEWS remains, all 3 takedowns write STOP."""
    from pjt03.daily import recovery
    from pjt03.operations import releases
    from pjt03.operations.shared_io import Inputs

    prepare(isolated, monkeypatch, pinned=True, with_question=False)
    base, clock = isolated
    d = desk(isolated)
    a_row = d.store.get("NEWS", A)
    a_row["item"]["question"] = _sample_question()
    a_row["proof_binding"] = proof_binding(a_row)
    _raw_put(base, SIM_NEWS, A, dict(a_row, expires_at=a_row["retention_until"]))
    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    publish(isolated)
    decide(isolated, "approve_question", A)

    # M4-2: Day 2 publish with Inputs(until=NOW+1h) < READ#NEWS body expiry MUST be rejected
    # (both via shared_run.execute and via direct Desk.publish under isolated Inputs)!
    from pjt03.operations import shared_io

    move(isolated, 7, 0, NEXT_DAY)
    short_inputs = Inputs(as_of=minute(NEXT_DAY, 7), until=NOW + timedelta(hours=1))
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        shared_run.execute(current(isolated), inputs=short_inputs)
    d_direct = desk(isolated)
    with shared_io.isolated(d_direct.store, d_direct.clock, short_inputs):
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            d_direct.publish()
    a_rev = news(isolated, A)["published_revision"]
    news_pk = read_pk(RUN, "NEWS")
    assert not raw_item(base, news_pk, read_news_sk(A, a_rev, question=True))
    # SIM#NEWS/A expiry was NOT shortened below READ#NEWS body expiry.
    body_end = raw_item(base, news_pk, read_news_sk(A, a_rev, question=False))["expires_at"]
    sim_end = raw_item(base, SIM_NEWS, A)["expires_at"]
    assert sim_end >= body_end

    # M4-1: Simulate SIM#NEWS/A having expired early while READ#NEWS/A#<rev> is still alive.
    expired_ts = int((NOW + timedelta(minutes=30)).timestamp())
    raw_sim_a = raw_item(base, SIM_NEWS, A)
    _raw_put(base, SIM_NEWS, A, dict(raw_sim_a, expires_at=expired_ts, retention_until=expired_ts))
    clock.at = NOW + timedelta(hours=1)
    assert desk(isolated).store.get("NEWS", A) == {}
    # Reader STILL sees A because READ#NEWS body has not expired yet!
    assert dispatch(isolated, f"v1/news/{A}")["article"]["entry_id"] == A

    # Emergency takedown via decide/revoke/recovery MUST succeed within admin IAM and write STOP!
    stop_pk = read_pk(RUN, "STOP")
    takedown_real_ms = millis(clock.now())
    d_take = desk(isolated)
    if path == "decide":
        d_take.decide(A, a_rev, "hide", "SIM失効後の緊急取り下げ", confirmed=True)
    elif path == "revoke":
        releases.revoke(d_take, A, a_rev)
    else:
        res_rec = recovery.resolve(
            d_take.store,
            d_take.now(),
            dict(action="hide", id=A, revision=a_rev, evidence="e" * 64),
        )
        assert res_rec["state"] == "RESOLVED"

    stop_row = raw_item(base, stop_pk, article_stop_sk(A))
    assert set(stop_row) == {"pk", "sk", "revision", "stopped_at"}
    assert stop_row["stopped_at"] == takedown_real_ms

    # Reader immediately loses access to A while B stays visible!
    with _block_sim_editorial_access(base.client, monkeypatch):
        assert [i["entry_id"] for i in dispatch(isolated, "v1/news")["items"]] == [B]
        with pytest.raises(ApiError) as err:
            dispatch(isolated, f"v1/news/{A}")
        assert err.value.status == 404

    # Re-invoking takedown after advancing clock preserves stopped_at via ConditionCheck!
    clock.at = NOW + timedelta(hours=2)
    d_again = desk(isolated)
    if path == "decide":
        d_again.decide(A, a_rev, "hide", "再実行確認", confirmed=True)
    elif path == "revoke":
        releases.revoke(d_again, A, a_rev)
    else:
        recovery.resolve(
            d_again.store,
            d_again.now(),
            dict(action="hide", id=A, revision=a_rev, evidence="f" * 64),
        )
    assert raw_item(base, stop_pk, article_stop_sk(A))["stopped_at"] == takedown_real_ms


def test_recommended_hardenings_source_digests_cap_future_ttl_and_legacy_collision_consistency(
    isolated, monkeypatch
):
    """Verify source_digests<=16 cap, read-time max_retention cap, and legacy collision across all paths."""
    from pjt03.common.rehearsal import RETENTION
    from pjt03.daily.read_model import (
        MAX_SOURCE_DIGESTS,
        ReadModelArticle,
        read_guards,
        validate_read_news_row,
    )

    prepare(isolated, monkeypatch, pinned=False, with_question=False)
    base, clock = isolated
    decide(isolated, "approve", A)
    publish(isolated)
    pin(isolated, monkeypatch, current(isolated))

    _add_release_draft(isolated, C, due=NEXT_DAY, with_question=False)
    decide(isolated, "approve", C)
    move(isolated, 7, 5, NEXT_DAY)
    desk(isolated).publish()

    news_pk = read_pk(RUN, "NEWS")
    issue_pk = read_pk(RUN, "ISSUE")
    c_rev = news(isolated, C)["published_revision"]
    c_sk = read_news_sk(C, c_rev, question=False)
    orig_body = raw_item(base, news_pk, c_sk)

    # 1. source_digests cap: 16 allowed, 17 rejected (write, read, and read_guards).
    digests_16 = [f"{i:064x}" for i in range(MAX_SOURCE_DIGESTS)]
    digests_17 = [f"{i:064x}" for i in range(MAX_SOURCE_DIGESTS + 1)]
    new_row_16 = {
        k: v for k, v in dict(orig_body, source_digests=digests_16).items() if k != "revision"
    }
    validate_read_news_row(new_row_16, clock.now(), max_retention=RETENTION)
    new_row_17 = dict(new_row_16, source_digests=digests_17)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        validate_read_news_row(new_row_17, clock.now(), max_retention=RETENTION)

    _raw_put(base, news_pk, c_sk, dict(orig_body, source_digests=digests_16))
    assert desk(isolated).publication(C)[0]["id"] == C
    _raw_put(base, news_pk, c_sk, dict(orig_body, source_digests=digests_17))
    with pytest.raises(Hold, match="UNAVAILABLE"):
        desk(isolated).publication(C)
    # Defense-in-depth in read_guards:
    fake_article = ReadModelArticle(
        issue_pk=issue_pk,
        news_pk=news_pk,
        stop_pk=read_pk(RUN, "STOP"),
        article_id=C,
        body=dict(orig_body, source_digests=digests_17),
        issue=raw_item(base, issue_pk, str(NEXT_DAY)),
    )
    with pytest.raises(Hold, match="STORAGE_LIMIT"):
        read_guards(desk(isolated).store, C, fake_article)

    # 2. Read-time far-future expiry cap (expires_at == retention_until > real_now + RETENTION rejected).
    far_future = int((clock.now() + RETENTION + timedelta(days=1)).timestamp())
    _raw_put(
        base, news_pk, c_sk, dict(orig_body, expires_at=far_future, retention_until=far_future)
    )
    with pytest.raises(Hold, match="UNAVAILABLE"):
        desk(isolated).publication(C)
    _raw_put(base, news_pk, c_sk, orig_body)

    # 3. Legacy ID A smuggled into NEXT_DAY READ#ISSUE.question_updates rejected across listing,
    #    publication(A), publication(C), AND issue_order() consistently!
    ri2 = raw_item(base, issue_pk, str(NEXT_DAY))
    _raw_put(
        base,
        issue_pk,
        str(NEXT_DAY),
        dict(ri2, question_updates=[dict(id=A, first_revision=1, activated_revision=2)]),
    )
    d_col = desk(isolated)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        d_col.listing()
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        d_col.issue_order()
    with pytest.raises(Hold, match="UNAVAILABLE"):
        d_col.publication(A)
    with pytest.raises(Hold, match="UNAVAILABLE"):
        d_col.publication(C)
