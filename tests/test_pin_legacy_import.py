"""Stage 3b-2: pin() legacy issue import into CURRENT.legacy_issues and post-pin read checks."""

from copy import deepcopy
from datetime import datetime, timedelta

import pytest
from manual_case import RUN, begin, current, pin
from test_approval_target import (
    DUE_DAY,
    NEXT_DAY,
    A,
    B,
    decide,
    desk,
    move,
    news,
    prepare,
    publish,
)
from test_early_operations import isolated as isolated
from test_ledger_keys import writes
from test_ledger_pin import change, table
from test_manual_visibility import _build_release_article
from test_operations import dispatch
from test_operations import env as env

from pjt03.adapters.dynamo import pack, unpack
from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily import read_model, reapproval, recovery, revision
from pjt03.daily.approval import (
    _supplement_hash,
    article_seal,
    proof_binding,
    question_approval,
)
from pjt03.daily.desk import minute
from pjt03.daily.publication import _snapshot_digest, _version_token
from pjt03.daily.read_model import (
    MAX_ITEM_BYTES,
    ddb_item_size,
    is_legacy_article_id,
    read_pk,
    source_stop_sk,
    validate_legacy_issues,
)
from pjt03.operations import feed_rules, manual, releases, shared_run
from pjt03.operations.owner_window import CURRENT
from pjt03.reader.contract import ApiError

NOW = datetime(2027, 1, 20, 12, tzinfo=JST)
SIM = "SIM#" + RUN + "#"
C = "c" * 64


def _raw_put(base, pk: str, sk: str, row: dict) -> None:
    base.client.put_item(TableName=base.table, Item=pack(dict(row, pk=pk, sk=sk)))


def _raw_get(base, pk: str, sk: str) -> dict:
    resp = base.client.get_item(TableName=base.table, Key=base.key(pk, sk), ConsistentRead=True)
    return unpack(resp["Item"]) if "Item" in resp else {}


def _all_read_items(base) -> list[dict]:
    rows = [unpack(r) for r in base.client.scan(TableName=base.table)["Items"]]
    return [r for r in rows if r["pk"].startswith("READ#")]


def _add_article(isolated, eid: str, *, due=NEXT_DAY, with_question: bool = False) -> None:
    store = desk(isolated).store
    setup = store.get("SETUP", "READY")
    row = _build_release_article(
        eid,
        grant=setup["grant"],
        plan=setup["discovery_plan"],
        with_question=with_question,
        state="READY",
        title=f"架空記事 {eid[:6]}",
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


def _feed_payload(until="2027-02-28") -> dict:
    return dict(
        action="add",
        confirmed=True,
        feed="https://example.org/rss-legacy.xml",
        prefix="https://example.org/legacy/",
        issuer="Example Legacy",
        product="LegacyModel",
        hub_org="",
        interval=3600,
        basis="https://example.org/terms",
        draft_basis="https://example.org/terms",
        until=until,
    )


def _prepare_published_unpinned(isolated, monkeypatch, *, with_question: bool = False):
    prepare(isolated, monkeypatch, pinned=False, with_question=with_question)
    decide(isolated, "approve_both" if with_question else "approve", A)
    decide(isolated, "approve_both" if with_question else "approve", B)
    publish(isolated)


def test_pin_imports_legacy_issues_into_current_only_with_no_read_model_writes(
    isolated, monkeypatch
):
    """pin() writes CURRENT.legacy_issues (non-body) across days with zero READ#* writes."""
    prepare(isolated, monkeypatch, pinned=False, with_question=False)
    # Give A a question object that is NOT approved initially (so approve_question can schedule it).
    store = desk(isolated).store
    a_draft = store.get("NEWS", A)
    a_draft["item"]["question"] = _build_release_article(
        A, grant=a_draft["grant"], plan=store.get("SETUP", "READY")["discovery_plan"]
    )["item"]["question"]
    a_draft["proof_binding"] = proof_binding(a_draft)
    store.commit(a_draft)

    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    day1_issue = publish(isolated)
    assert day1_issue["ids"] == [A, B]

    # Withdraw B before pin, and schedule+activate an additional question on A on NEXT_DAY alongside C.
    decide(isolated, "hide", B)
    decide(isolated, "approve_question", A)
    _add_article(isolated, C, due=NEXT_DAY, with_question=False)
    decide(isolated, "approve", C)
    move(isolated, 7, 5, NEXT_DAY)
    day2_issue = desk(isolated).publish()
    assert day2_issue["ids"] == [C]
    assert day2_issue["question_updates"] == [A]

    a_before = news(isolated, A)
    b_before = news(isolated, B)
    c_before = news(isolated, C)
    base, clock = isolated
    manual.switch(base, clock, "owner", RUN, enabled=False)
    monkeypatch.setenv("EDITORIAL_LEDGER_ID", RUN)
    before = table(base)
    marker = before[CURRENT]

    sent = writes(
        base.client, lambda: shared_run.pin(base, clock, "owner", RUN, marker["revision"])
    )
    assert [(kind, row["pk"], cond) for kind, row, cond, _ in sent] == [
        ("Put", CURRENT[0], "#rev = :rev"),
        ("ConditionCheck", SIM + "OWNER_SETUP", "#rev = :rev"),
        ("ConditionCheck", SIM + "SETUP", "#rev = :rev"),
        ("ConditionCheck", "SETUP", "#rev = :rev"),
        ("ConditionCheck", "DAILY#SETUP", "attribute_not_exists(pk)"),
    ]
    assert _all_read_items(base) == []

    after = table(base)
    pinned_marker = after.pop(CURRENT)
    assert after == {k: v for k, v in before.items() if k != CURRENT}
    legacy = pinned_marker["legacy_issues"]
    assert set(legacy) == {str(DUE_DAY), str(NEXT_DAY)}
    assert legacy[str(DUE_DAY)] == dict(
        at=day1_issue["at"],
        grant=day1_issue["grant"],
        entries=[
            dict(
                id=A,
                rank=1,
                first_revision=a_before["published_revision"],
                seal=a_before["seal"],
                withdrawn=False,
                question_revision=a_before["question_approval"]["activated_revision"],
                question_digest=a_before["question_approval"]["digest"],
            ),
            dict(
                id=B,
                rank=2,
                first_revision=b_before["published_revision"],
                seal=b_before["seal"],
                withdrawn=True,
            ),
        ],
    )
    assert legacy[str(NEXT_DAY)] == dict(
        at=day2_issue["at"],
        grant=day2_issue["grant"],
        entries=[
            dict(
                id=C,
                rank=1,
                first_revision=c_before["published_revision"],
                seal=c_before["seal"],
                withdrawn=False,
            ),
        ],
    )
    # Non-body guarantee: no article text or private fields inside legacy_issues.
    for forbidden in ("summary", "explanation", "evidence", "facts", "why", "question_text"):
        assert forbidden not in str(legacy)

    manual.switch(base, clock, "owner", RUN, enabled=True)
    listed = dispatch(isolated, "v1/news")
    assert [i["entry_id"] for i in listed["items"]] == [C, A]
    detail_a = dispatch(isolated, f"v1/news/{A}")
    assert detail_a["article"]["entry_id"] == A and detail_a["question"] is not None
    detail_c = dispatch(isolated, f"v1/news/{C}")
    assert detail_c["article"]["entry_id"] == C
    with pytest.raises(ApiError) as denied_b:
        dispatch(isolated, f"v1/news/{B}")
    assert denied_b.value.status == 404


def test_pin_omits_legacy_issues_when_zero_legacy_issues(isolated, monkeypatch):
    isolated[1].at = NOW
    run = begin(isolated, monkeypatch)
    pin(isolated, monkeypatch, run)
    marker = isolated[0].get(*CURRENT)
    assert marker["ledger_id"] == RUN
    assert "legacy_issues" not in marker


def test_pin_allows_releases_revoke_hidden_article_with_empty_facts(isolated, monkeypatch):
    _prepare_published_unpinned(isolated, monkeypatch, with_question=False)
    a_before = news(isolated, A)
    releases.revoke(desk(isolated), A, a_before["revision"])
    revoked = news(isolated, A)
    assert revoked["state"] == "HIDDEN"
    assert revoked["evidence"]["facts"] == []
    assert revoked["evidence"]["original_title"] == "利用許可撤回"

    pin(isolated, monkeypatch, current(isolated))
    legacy = isolated[0].get(*CURRENT)["legacy_issues"]
    entries = {e["id"]: e for e in legacy[str(DUE_DAY)]["entries"]}
    assert entries[A]["withdrawn"] is True
    assert entries[A]["first_revision"] == revoked["published_revision"]
    assert entries[B]["withdrawn"] is False

    listed = dispatch(isolated, "v1/news")
    assert [i["entry_id"] for i in listed["items"]] == [B]
    with pytest.raises(ApiError) as denied:
        dispatch(isolated, f"v1/news/{A}")
    assert denied.value.status == 404


def test_pin_allows_minimal_unpublished_stub_and_archived_row_without_listed(isolated, monkeypatch):
    isolated[1].at = NOW
    run = begin(isolated, monkeypatch)
    store = shared_run.session(run)[0]
    store.commit(dict(pk="NEWS", sk="stub-only", grant=run.permit.grant))
    store.commit(
        dict(pk="NEWS", sk="arch-only", grant=run.permit.grant, state="PUBLISHED", archived_at=1)
    )
    pin(isolated, monkeypatch, current(isolated))
    marker = isolated[0].get(*CURRENT)
    assert marker["ledger_id"] == RUN
    assert "legacy_issues" not in marker


@pytest.mark.parametrize(
    "case",
    [
        "published_unactivated",
        "published_damaged_qa",
        "hidden_unactivated_qa",
        "hidden_damaged_qa",
        "ready_stray_qa",
    ],
)
def test_pin_fail_closed_on_unactivated_or_damaged_question_approval(isolated, monkeypatch, case):
    prepare(isolated, monkeypatch, pinned=False, with_question=False)
    base, clock = isolated
    store = desk(isolated).store
    a_draft = store.get("NEWS", A)
    a_draft["item"]["question"] = _build_release_article(
        A, grant=a_draft["grant"], plan=store.get("SETUP", "READY")["discovery_plan"]
    )["item"]["question"]
    a_draft["proof_binding"] = proof_binding(a_draft)
    store.commit(a_draft)

    if case == "ready_stray_qa":
        raw_a = _raw_get(base, SIM + "NEWS", A)
        raw_a["question_approval"] = dict(
            approved_at=1, scheduled_for=str(NEXT_DAY), activated_revision=None, digest="0" * 64
        )
        _raw_put(base, SIM + "NEWS", A, raw_a)
    else:
        decide(isolated, "approve", A)
        publish(isolated)
        decide(isolated, "approve_question", A)
        if case == "published_damaged_qa":
            raw_a = _raw_get(base, SIM + "NEWS", A)
            raw_a["question_approval"]["activated_revision"] = raw_a["revision"]
            raw_a["question_approval"]["digest"] = "0" * 64
            _raw_put(base, SIM + "NEWS", A, raw_a)
        elif case == "hidden_unactivated_qa":
            decide(isolated, "hide", A)
        elif case == "hidden_damaged_qa":
            move(isolated, 7, 5, NEXT_DAY)
            desk(isolated).publish()
            decide(isolated, "hide", A)
            raw_a = _raw_get(base, SIM + "NEWS", A)
            raw_a["question_approval"]["digest"] = "0" * 64
            _raw_put(base, SIM + "NEWS", A, raw_a)

    manual.switch(base, clock, "owner", RUN, enabled=False)
    monkeypatch.setenv("EDITORIAL_LEDGER_ID", RUN)
    before = table(base)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        shared_run.pin(base, clock, "owner", RUN, before[CURRENT]["revision"])
    assert table(base) == before


@pytest.mark.parametrize(
    "case",
    ["non_iso_day", "wrong_grant", "bad_entries_duplicate", "bad_integrity_mismatch", "bad_at"],
)
def test_pin_fail_closed_on_legacy_issue_anomalies(isolated, monkeypatch, case):
    _prepare_published_unpinned(isolated, monkeypatch, with_question=False)
    base, clock = isolated
    day = str(DUE_DAY)
    issue = _raw_get(base, SIM + "ISSUE", day)

    if case == "non_iso_day":
        base.client.delete_item(TableName=base.table, Key=base.key(SIM + "ISSUE", day))
        _raw_put(base, SIM + "ISSUE", "2026-99-99", dict(issue, sk="2026-99-99"))
    elif case == "wrong_grant":
        _raw_put(base, SIM + "ISSUE", day, dict(issue, grant="other-grant"))
    elif case == "bad_entries_duplicate":
        _raw_put(base, SIM + "ISSUE", day, dict(issue, ids=[A, A], seals=[issue["seals"][0]] * 2))
    elif case == "bad_integrity_mismatch":
        tampered = deepcopy(issue)
        tampered["publication_snapshot"]["digest"] = "0" * 64
        _raw_put(base, SIM + "ISSUE", day, tampered)
    elif case == "bad_at":
        bad = {k: v for k, v in issue.items() if k != "at"}
        _raw_put(base, SIM + "ISSUE", day, bad)

    manual.switch(base, clock, "owner", RUN, enabled=False)
    monkeypatch.setenv("EDITORIAL_LEDGER_ID", RUN)
    before = table(base)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        shared_run.pin(base, clock, "owner", RUN, before[CURRENT]["revision"])
    assert table(base) == before


@pytest.mark.parametrize(
    "case",
    [
        "missing_ttl_deleted",
        "physically_expired",
        "missing_expires_at",
        "unknown_state",
        "bad_revision",
        "seal_tampered_published",
        "rank_mismatch_published",
        "hidden_grant_mismatch",
        "hidden_listed_mismatch",
        "hidden_rank_mismatch",
        "hidden_seal_mismatch",
        "archived_in_issue",
    ],
)
def test_pin_fail_closed_on_legacy_news_anomalies(isolated, monkeypatch, case):
    _prepare_published_unpinned(isolated, monkeypatch, with_question=False)
    base, clock = isolated
    if case.startswith("hidden_"):
        decide(isolated, "hide", A)

    raw_a = _raw_get(base, SIM + "NEWS", A)
    if case == "missing_ttl_deleted":
        base.client.delete_item(TableName=base.table, Key=base.key(SIM + "NEWS", A))
    elif case == "physically_expired":
        _raw_put(base, SIM + "NEWS", A, dict(raw_a, expires_at=int(clock.now().timestamp())))
    elif case == "missing_expires_at":
        _raw_put(base, SIM + "NEWS", A, {k: v for k, v in raw_a.items() if k != "expires_at"})
    elif case == "unknown_state":
        _raw_put(base, SIM + "NEWS", A, dict(raw_a, state=""))
    elif case == "bad_revision":
        _raw_put(base, SIM + "NEWS", A, dict(raw_a, published_revision=raw_a["revision"] + 1))
    elif case == "seal_tampered_published":
        bad = deepcopy(raw_a)
        bad["item"]["summary"] += "改ざん"
        _raw_put(base, SIM + "NEWS", A, bad)
    elif case == "rank_mismatch_published":
        _raw_put(base, SIM + "NEWS", A, dict(raw_a, rank=2))
    elif case == "hidden_grant_mismatch":
        _raw_put(base, SIM + "NEWS", A, dict(raw_a, grant="other-grant"))
    elif case == "hidden_listed_mismatch":
        _raw_put(base, SIM + "NEWS", A, dict(raw_a, listed=str(NEXT_DAY)))
    elif case == "hidden_rank_mismatch":
        _raw_put(base, SIM + "NEWS", A, dict(raw_a, rank=2))
    elif case == "hidden_seal_mismatch":
        _raw_put(base, SIM + "NEWS", A, dict(raw_a, seal="0" * 64))
    elif case == "archived_in_issue":
        _raw_put(base, SIM + "NEWS", A, dict(raw_a, archived_at=1))

    manual.switch(base, clock, "owner", RUN, enabled=False)
    monkeypatch.setenv("EDITORIAL_LEDGER_ID", RUN)
    before = table(base)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        shared_run.pin(base, clock, "owner", RUN, before[CURRENT]["revision"])
    assert table(base) == before


@pytest.mark.parametrize(
    "case",
    [
        "orphan_published_no_listed",
        "orphan_listed_published",
        "orphan_listed_hidden",
        "orphan_archived_with_listed",
    ],
)
def test_pin_fail_closed_on_orphan_published_or_listed_news(isolated, monkeypatch, case):
    prepare(isolated, monkeypatch, pinned=False, with_question=False)
    base, clock = isolated
    raw_a = _raw_get(base, SIM + "NEWS", A)
    if case == "orphan_published_no_listed":
        _raw_put(base, SIM + "NEWS", A, dict(raw_a, state="PUBLISHED"))
    elif case == "orphan_listed_published":
        _raw_put(base, SIM + "NEWS", A, dict(raw_a, state="PUBLISHED", listed=str(DUE_DAY)))
    elif case == "orphan_listed_hidden":
        _raw_put(base, SIM + "NEWS", A, dict(raw_a, state="HIDDEN", listed=str(DUE_DAY)))
    elif case == "orphan_archived_with_listed":
        _raw_put(
            base,
            SIM + "NEWS",
            A,
            dict(raw_a, state="PUBLISHED", archived_at=1, listed=str(DUE_DAY)),
        )

    manual.switch(base, clock, "owner", RUN, enabled=False)
    monkeypatch.setenv("EDITORIAL_LEDGER_ID", RUN)
    before = table(base)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        shared_run.pin(base, clock, "owner", RUN, before[CURRENT]["revision"])
    assert table(base) == before


def test_pin_fail_closed_on_current_over_390kb_and_exact_boundary(isolated, monkeypatch):
    _prepare_published_unpinned(isolated, monkeypatch, with_question=False)
    base, clock = isolated
    manual.switch(base, clock, "owner", RUN, enabled=False)
    monkeypatch.setenv("EDITORIAL_LEDGER_ID", RUN)

    before = table(base)
    marker = before[CURRENT]
    legacy = read_model.build_legacy_issues(
        list(base.query(SIM + "ISSUE", "")),
        list(base.query(SIM + "NEWS", "")),
        expected_grant=base.get(SIM + "OWNER_SETUP", "READY")["grant"],
        real_now=clock.now(),
    )
    exact_size = ddb_item_size(
        pack(dict(marker, ledger_id=RUN, legacy_issues=legacy, revision=marker["revision"] + 1))
    )
    assert exact_size < MAX_ITEM_BYTES

    # 1 byte over limit -> pin() refuses cleanly and leaves table untouched.
    monkeypatch.setattr(shared_run, "MAX_ITEM_BYTES", exact_size - 1)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        shared_run.pin(base, clock, "owner", RUN, marker["revision"])
    assert table(base) == before

    # Exact boundary (size == MAX_ITEM_BYTES) -> pin() succeeds.
    monkeypatch.setattr(shared_run, "MAX_ITEM_BYTES", exact_size)
    shared_run.pin(base, clock, "owner", RUN, marker["revision"])
    pinned = base.get(*CURRENT)
    assert pinned["ledger_id"] == RUN
    assert pinned["legacy_issues"] == legacy


def test_current_legacy_issues_preserved_across_post_pin_updates_and_refresh_guards(
    isolated, monkeypatch
):
    _prepare_published_unpinned(isolated, monkeypatch, with_question=False)
    base, clock = isolated
    pin(isolated, monkeypatch, current(isolated))
    expected_legacy = deepcopy(base.get(*CURRENT)["legacy_issues"])
    assert expected_legacy

    # 1. sync_manual_setup (add & remove feed rule) preserves legacy_issues, and Run.refresh() accepts it.
    stale_run = current(isolated)
    _, sim, _ = shared_run.session(stale_run)
    rule_id = feed_rules.manage(current(isolated), sim, _feed_payload())
    assert base.get(*CURRENT)["legacy_issues"] == expected_legacy
    stale_run.refresh()
    assert stale_run.marker["legacy_issues"] == expected_legacy

    feed_rules.manage(current(isolated), sim, {"action": "remove", "id": rule_id})
    assert base.get(*CURRENT)["legacy_issues"] == expected_legacy

    # 2. shared_run.move, shared_run.advance, and manual.switch preserve legacy_issues.
    shared_run.move(current(isolated), minute(DUE_DAY, 18))
    assert base.get(*CURRENT)["legacy_issues"] == expected_legacy
    shared_run.advance(current(isolated), NEXT_DAY)
    assert base.get(*CURRENT)["legacy_issues"] == expected_legacy
    manual.switch(base, clock, "owner", RUN, enabled=False)
    assert base.get(*CURRENT)["legacy_issues"] == expected_legacy
    manual.switch(base, clock, "owner", RUN, enabled=True)
    assert base.get(*CURRENT)["legacy_issues"] == expected_legacy

    # 3. Run.refresh() rejects any tampering or removal of CURRENT.legacy_issues.
    held_run = current(isolated)
    tampered_legacy = deepcopy(expected_legacy)
    tampered_legacy[str(DUE_DAY)]["entries"][0]["withdrawn"] = True
    change(base, *CURRENT, legacy_issues=tampered_legacy)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        held_run.refresh()
    assert held_run.marker["legacy_issues"] == expected_legacy

    # Also reject removing legacy_issues completely.
    raw_cur = base.get(*CURRENT)
    raw_cur.pop("legacy_issues")
    raw_cur["revision"] += 1
    _raw_put(base, CURRENT[0], CURRENT[1], raw_cur)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        held_run.refresh()


@pytest.mark.parametrize(
    "case",
    [
        "not_dict",
        "empty_dict",
        "bad_day",
        "wrong_grant",
        "extra_key",
        "non_bool_withdrawn",
        "bad_rank",
        "duplicate_id",
        "partial_question_keys",
        "question_rev_le_first",
        "forbidden_private_key",
    ],
)
def test_post_pin_read_rejects_corrupted_legacy_issues_in_current(isolated, monkeypatch, case):
    _prepare_published_unpinned(isolated, monkeypatch, with_question=False)
    base, _ = isolated
    pin(isolated, monkeypatch, current(isolated))
    cur = base.get(*CURRENT)
    legacy = deepcopy(cur["legacy_issues"])
    day = str(DUE_DAY)

    if case == "not_dict":
        bad = "corrupted"
    elif case == "empty_dict":
        bad = {}
    elif case == "bad_day":
        bad = {"2026-99-99": legacy[day]}
    elif case == "wrong_grant":
        legacy[day]["grant"] = "other-grant"
        bad = legacy
    elif case == "extra_key":
        legacy[day]["extra"] = 1
        bad = legacy
    elif case == "non_bool_withdrawn":
        legacy[day]["entries"][0]["withdrawn"] = 1
        bad = legacy
    elif case == "bad_rank":
        legacy[day]["entries"][0]["rank"] = 2
        bad = legacy
    elif case == "duplicate_id":
        legacy[day]["entries"][1]["id"] = A
        bad = legacy
    elif case == "partial_question_keys":
        legacy[day]["entries"][0]["question_revision"] = 99
        bad = legacy
    elif case == "question_rev_le_first":
        first = legacy[day]["entries"][0]["first_revision"]
        legacy[day]["entries"][0]["question_revision"] = first
        legacy[day]["entries"][0]["question_digest"] = "0" * 64
        bad = legacy
    elif case == "forbidden_private_key":
        legacy[day]["entries"][0]["evidence"] = "leaked"
        bad = legacy

    change(base, *CURRENT, legacy_issues=bad)
    d = desk(isolated)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        d.listing()
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        d.publication(A)
    with pytest.raises(ApiError) as list_err:
        dispatch(isolated, "v1/news")
    assert list_err.value.status == 404
    with pytest.raises(ApiError) as detail_err:
        dispatch(isolated, f"v1/news/{A}")
    assert detail_err.value.status == 404


@pytest.mark.parametrize(
    "case",
    [
        "resurrect_withdrawn",
        "tamper_seal_and_issue",
        "tamper_first_revision",
        "tamper_rank",
        "tamper_question_digest",
        "delete_question_approval",
        "tamper_legacy_issue_at",
        "delete_legacy_issue",
        "forged_prepin_question_on_legacy",
    ],
)
def test_post_pin_read_rejects_resurrected_withdrawn_or_tampered_legacy_article_and_issue(
    isolated, monkeypatch, case
):
    prepare(isolated, monkeypatch, pinned=False, with_question=False)
    base, _ = isolated
    store = desk(isolated).store
    # Give A a question object so we can activate it pre-pin for question tamper tests.
    a_draft = store.get("NEWS", A)
    q_template = _build_release_article(
        A, grant=a_draft["grant"], plan=store.get("SETUP", "READY")["discovery_plan"]
    )["item"]["question"]
    a_draft["item"]["question"] = q_template
    a_draft["proof_binding"] = proof_binding(a_draft)
    store.commit(a_draft)

    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    publish(isolated)

    if case == "resurrect_withdrawn":
        decide(isolated, "hide", B)
    elif case in ("tamper_question_digest", "delete_question_approval"):
        decide(isolated, "approve_question", A)
        move(isolated, 7, 5, NEXT_DAY)
        desk(isolated).publish()

    pin(isolated, monkeypatch, current(isolated))
    day = str(DUE_DAY)
    target_id = B if case == "resurrect_withdrawn" else A

    if case == "resurrect_withdrawn":
        raw_b = _raw_get(base, SIM + "NEWS", B)
        raw_b["state"] = "PUBLISHED"
        raw_b.pop("hidden_at", None)
        _raw_put(base, SIM + "NEWS", B, raw_b)
    elif case == "tamper_seal_and_issue":
        # Forge BOTH NEWS seal AND ISSUE seals + snapshot so _reader_approved would pass alone!
        raw_a = _raw_get(base, SIM + "NEWS", A)
        raw_a["item"]["summary"] += "改ざん後"
        raw_a["seal"] = article_seal(raw_a)
        _raw_put(base, SIM + "NEWS", A, raw_a)
        raw_issue = _raw_get(base, SIM + "ISSUE", day)
        raw_issue["seals"][0] = raw_a["seal"]
        grant = raw_issue["grant"]
        tokens = [
            _version_token(grant, day, eid, s)
            for eid, s in zip(raw_issue["ids"], raw_issue["seals"], strict=True)
        ]
        snap = {k: v for k, v in raw_issue["publication_snapshot"].items() if k != "digest"}
        snap["expected"] = tokens
        snap["approved"] = sorted(tokens)
        snap["digest"] = _snapshot_digest(grant, day, raw_issue["cutoff"], snap)
        raw_issue["publication_snapshot"] = snap
        _raw_put(base, SIM + "ISSUE", day, raw_issue)
    elif case == "tamper_first_revision":
        raw_a = _raw_get(base, SIM + "NEWS", A)
        raw_a["published_revision"] += 1
        raw_a["revision"] += 1
        _raw_put(base, SIM + "NEWS", A, raw_a)
    elif case == "tamper_rank":
        # Swap rank on A and B together with ISSUE ids/seals so _reader_approved would pass alone.
        raw_a = _raw_get(base, SIM + "NEWS", A)
        raw_b = _raw_get(base, SIM + "NEWS", B)
        raw_a["rank"], raw_b["rank"] = 2, 1
        _raw_put(base, SIM + "NEWS", A, raw_a)
        _raw_put(base, SIM + "NEWS", B, raw_b)
        raw_issue = _raw_get(base, SIM + "ISSUE", day)
        raw_issue["ids"] = [B, A]
        raw_issue["seals"] = [raw_b["seal"], raw_a["seal"]]
        grant = raw_issue["grant"]
        tokens = [
            _version_token(grant, day, eid, s)
            for eid, s in zip(raw_issue["ids"], raw_issue["seals"], strict=True)
        ]
        snap = {k: v for k, v in raw_issue["publication_snapshot"].items() if k != "digest"}
        snap["expected"] = tokens
        snap["approved"] = sorted(tokens)
        snap["digest"] = _snapshot_digest(grant, day, raw_issue["cutoff"], snap)
        raw_issue["publication_snapshot"] = snap
        _raw_put(base, SIM + "ISSUE", day, raw_issue)
    elif case == "tamper_question_digest":
        raw_a = _raw_get(base, SIM + "NEWS", A)
        raw_a["question_approval"]["digest"] = "0" * 64
        _raw_put(base, SIM + "NEWS", A, raw_a)
    elif case == "delete_question_approval":
        raw_a = _raw_get(base, SIM + "NEWS", A)
        raw_a.pop("question_approval", None)
        _raw_put(base, SIM + "NEWS", A, raw_a)
    elif case == "tamper_legacy_issue_at":
        raw_issue = _raw_get(base, SIM + "ISSUE", day)
        raw_issue["at"] += 1
        _raw_put(base, SIM + "ISSUE", day, raw_issue)
    elif case == "delete_legacy_issue":
        base.client.delete_item(TableName=base.table, Key=base.key(SIM + "ISSUE", day))
    elif case == "forged_prepin_question_on_legacy":
        # Forge a pre-pin-style activated question_approval (no target) onto a legacy row without one.
        raw_a = _raw_get(base, SIM + "NEWS", A)
        raw_a["revision"] += 1
        raw_a["question_approval"] = question_approval(
            raw_a,
            millis(NOW),
            day,
            activated_revision=raw_a["revision"],
        )
        _raw_put(base, SIM + "NEWS", A, raw_a)

    d = desk(isolated)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        d.listing()
    with pytest.raises(Hold):
        d.publication(target_id)
    with pytest.raises(ApiError) as list_err:
        dispatch(isolated, "v1/news")
    assert list_err.value.status == 404
    with pytest.raises(ApiError) as detail_err:
        dispatch(isolated, f"v1/news/{target_id}")
    assert detail_err.value.status == 404


def test_post_pin_article_and_source_stops_hide_only_stopped_legacy_article(isolated, monkeypatch):
    _prepare_published_unpinned(isolated, monkeypatch, with_question=False)
    base, clock = isolated
    # Attach a feed rule to B before pinning so we can test SOURCE# STOP on a legacy article too.
    run = current(isolated)
    _, sim, _ = shared_run.session(run)
    rule_id = feed_rules.manage(run, sim, _feed_payload())
    raw_b = _raw_get(base, SIM + "NEWS", B)
    raw_b["release"]["rights"]["rule_id"] = rule_id
    raw_b["seal"] = article_seal(raw_b)
    setup = desk(isolated).store.get("SETUP", "READY")
    setup["release_grants"][raw_b["release"]["rights"]["approval"]] = digest(
        encoded(raw_b["release"]["rights"])
    )
    desk(isolated).store.commit(setup)
    _raw_put(base, SIM + "NEWS", B, raw_b)
    # Keep ISSUE seals + snapshot consistent with updated B seal before pin.
    day = str(DUE_DAY)
    raw_issue = _raw_get(base, SIM + "ISSUE", day)
    raw_issue["seals"][1] = raw_b["seal"]
    grant = raw_issue["grant"]
    tokens = [
        _version_token(grant, day, eid, s)
        for eid, s in zip(raw_issue["ids"], raw_issue["seals"], strict=True)
    ]
    snap = {k: v for k, v in raw_issue["publication_snapshot"].items() if k != "digest"}
    snap["expected"] = tokens
    snap["approved"] = sorted(tokens)
    snap["digest"] = _snapshot_digest(grant, day, raw_issue["cutoff"], snap)
    raw_issue["publication_snapshot"] = snap
    _raw_put(base, SIM + "ISSUE", day, raw_issue)

    pin(isolated, monkeypatch, current(isolated))
    assert [i["entry_id"] for i in dispatch(isolated, "v1/news")["items"]] == [A, B]

    # Revoke B's feed rule post-pin -> SOURCE# STOP hides B while legacy article A stays visible.
    _, sim2, _ = shared_run.session(current(isolated))
    feed_rules.manage(current(isolated), sim2, {"action": "remove", "id": rule_id})
    assert _raw_get(base, read_pk(RUN, "STOP"), source_stop_sk(rule_id))
    assert [i["entry_id"] for i in dispatch(isolated, "v1/news")["items"]] == [A]
    with pytest.raises(ApiError) as b_err:
        dispatch(isolated, f"v1/news/{B}")
    assert b_err.value.status == 404

    # Withdraw A post-pin -> ARTICLE# STOP hides A cleanly.
    decide(isolated, "hide", A)
    assert dispatch(isolated, "v1/news")["items"] == []
    with pytest.raises(ApiError) as a_err:
        dispatch(isolated, f"v1/news/{A}")
    assert a_err.value.status == 404


def test_post_pin_forged_target_question_on_legacy_article_is_rejected(isolated, monkeypatch):
    """Even a question_approval forged with the pinned target onto a legacy article is rejected."""
    prepare(isolated, monkeypatch, pinned=False, with_question=False)
    base, _ = isolated
    store = desk(isolated).store
    a_draft = store.get("NEWS", A)
    a_draft["item"]["question"] = _build_release_article(
        A, grant=a_draft["grant"], plan=store.get("SETUP", "READY")["discovery_plan"]
    )["item"]["question"]
    a_draft["proof_binding"] = proof_binding(a_draft)
    store.commit(a_draft)

    decide(isolated, "approve", A)
    publish(isolated)
    pin(isolated, monkeypatch, current(isolated))
    assert (
        "question_revision" not in base.get(*CURRENT)["legacy_issues"][str(DUE_DAY)]["entries"][0]
    )

    # Post-pin approve_question on a pre-pin legacy article is rejected by is_legacy_article_id.
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        decide(isolated, "approve_question", A)

    # Even if someone tampers a target-bearing activated question_approval onto the legacy row,
    # legacy_article_matches rejects it fail-closed on both listing() and publication().
    d = desk(isolated)
    raw_a = _raw_get(base, SIM + "NEWS", A)
    raw_a["revision"] += 1
    app = dict(
        target=d.target,
        first=str(NEXT_DAY),
        last=str(NEXT_DAY),
        at=millis(NOW),
        until=millis(NOW + timedelta(days=10)),
    )
    raw_a["question_approval"] = question_approval(
        raw_a,
        millis(NOW),
        str(NEXT_DAY),
        activated_revision=raw_a["revision"],
        approval=app,
    )
    _raw_put(base, SIM + "NEWS", A, raw_a)

    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        desk(isolated).listing()
    with pytest.raises(Hold, match="UNAVAILABLE"):
        desk(isolated).publication(A)
    with pytest.raises(ApiError) as list_err:
        dispatch(isolated, "v1/news")
    assert list_err.value.status == 404
    with pytest.raises(ApiError) as detail_err:
        dispatch(isolated, f"v1/news/{A}")
    assert detail_err.value.status == 404


def test_validate_legacy_issues_rejects_cross_day_duplicate_id():
    day1 = dict(
        at=1,
        grant="g",
        entries=[dict(id=A, rank=1, first_revision=1, seal="s1", withdrawn=False)],
    )
    day2 = dict(
        at=2,
        grant="g",
        entries=[dict(id=A, rank=1, first_revision=1, seal="s1", withdrawn=False)],
    )
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        validate_legacy_issues({"2026-12-19": day1, "2026-12-20": day2}, expected_grant="g")


def test_pin_rejects_preexisting_legacy_issues_and_incomplete_empty_issue(isolated, monkeypatch):
    isolated[1].at = NOW
    run = begin(isolated, monkeypatch)
    base, clock = isolated
    manual.switch(base, clock, "owner", RUN, enabled=False)
    monkeypatch.setenv("EDITORIAL_LEDGER_ID", RUN)

    # 1. Incomplete empty ISSUE (missing pending/partial -> read_issue UNKNOWN) blocks pin.
    day = str(NOW.date())
    _raw_put(
        base,
        SIM + "ISSUE",
        day,
        dict(sk=day, at=millis(NOW), grant=run.permit.grant, ids=[], seals=[]),
    )
    before = table(base)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        shared_run.pin(base, clock, "owner", RUN, before[CURRENT]["revision"])
    assert table(base) == before
    base.client.delete_item(TableName=base.table, Key=base.key(SIM + "ISSUE", day))

    # 2. Pre-existing legacy_issues on unpinned CURRENT blocks pin.
    change(base, *CURRENT, legacy_issues={})
    before2 = table(base)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        shared_run.pin(base, clock, "owner", RUN, before2[CURRENT]["revision"])
    assert table(base) == before2


def test_legacy_matches_rejects_bool_smuggling():
    legacy = dict(
        at=1,
        grant="g",
        entries=[dict(id=A, rank=1, first_revision=1, seal="s1", withdrawn=False)],
    )
    issue = dict(sk="2026-12-19", at=True, grant="g", ids=[A], seals=["s1"])
    assert read_model.legacy_issue_matches(legacy, issue) is False
    row_rank_bool = dict(sk=A, grant="g", rank=True, published_revision=1, revision=1, seal="s1")
    assert read_model.legacy_article_matches(legacy, row_rank_bool) is False
    row_rev_bool = dict(sk=A, grant="g", rank=1, published_revision=True, revision=1, seal="s1")
    assert read_model.legacy_article_matches(legacy, row_rev_bool) is False
    row_rank_mismatch = dict(sk=A, grant="g", rank=2, published_revision=1, revision=1, seal="s1")
    assert read_model.legacy_article_matches(legacy, row_rank_mismatch) is False


def _attach_valid_supplement(row: dict) -> dict:
    """Attach a cryptographically valid supplement keeping published_revision unchanged."""
    body = dict(
        detail="偽の詳説です。",
        significance="偽の意義です。",
        example="偽の具体例です。",
    )
    approver = digest(encoded("owner"))
    approved_at = millis(NOW)
    out = deepcopy(row)
    out["supplement"] = dict(
        body=body,
        approved_at=approved_at,
        approver=approver,
        digest=_supplement_hash(out, body, approved_at, approver),
    )
    return out


def test_pin_refuses_prepin_article_with_supplement(isolated, monkeypatch):
    """M-1 (pre-pin): pin() refuses fail-closed when any legacy article carries a supplement."""
    _prepare_published_unpinned(isolated, monkeypatch, with_question=False)
    base, clock = isolated
    raw_a = _raw_get(base, SIM + "NEWS", A)
    _raw_put(base, SIM + "NEWS", A, _attach_valid_supplement(raw_a))

    manual.switch(base, clock, "owner", RUN, enabled=False)
    monkeypatch.setenv("EDITORIAL_LEDGER_ID", RUN)
    before = table(base)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        shared_run.pin(base, clock, "owner", RUN, before[CURRENT]["revision"])
    assert table(base) == before


def test_post_pin_read_rejects_supplement_added_to_legacy_article(isolated, monkeypatch):
    """M-1 (post-pin): a valid-hash supplement grafted onto a legacy article is rejected."""
    _prepare_published_unpinned(isolated, monkeypatch, with_question=False)
    base, _ = isolated
    pin(isolated, monkeypatch, current(isolated))

    raw_a = _raw_get(base, SIM + "NEWS", A)
    grafted = _attach_valid_supplement(raw_a)
    # Keep published_revision identical so _reader_approved passes and only supplement guard fires.
    assert grafted["published_revision"] == raw_a["published_revision"]
    _raw_put(base, SIM + "NEWS", A, grafted)

    d = desk(isolated)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        d.listing()
    with pytest.raises(Hold, match="UNAVAILABLE"):
        d.publication(A)
    with pytest.raises(ApiError) as list_err:
        dispatch(isolated, "v1/news")
    assert list_err.value.status == 404
    with pytest.raises(ApiError) as detail_err:
        dispatch(isolated, f"v1/news/{A}")
    assert detail_err.value.status == 404


@pytest.mark.parametrize("bad_listed", [[], {}])
@pytest.mark.parametrize("target_kind", ["legacy", "new"])
def test_malformed_listed_on_new_or_legacy_article_does_not_break_listing_detail_or_admin(
    isolated, monkeypatch, bad_listed, target_kind
):
    """M-2: listed=[]/{} hides only the broken row; listing returns others, detail=404, admin=OK."""
    _prepare_published_unpinned(isolated, monkeypatch, with_question=False)
    base, _ = isolated
    pin(isolated, monkeypatch, current(isolated))

    if target_kind == "new":
        _add_article(isolated, C, due=NEXT_DAY, with_question=False)
        decide(isolated, "approve", C)
        move(isolated, 7, 5, NEXT_DAY)
        desk(isolated).publish()
        corrupt_id, expected_visible = C, [A, B]
        c_rev = _raw_get(base, SIM + "NEWS", C)["published_revision"]
        news_pk = read_pk(RUN, "NEWS")
        body_sk = read_model.read_news_sk(C, c_rev, question=False)
        raw = _raw_get(base, news_pk, body_sk)
        raw["listed"] = bad_listed
        _raw_put(base, news_pk, body_sk, raw)
    else:
        corrupt_id, expected_visible = A, [B]
        raw = _raw_get(base, SIM + "NEWS", corrupt_id)
        raw["listed"] = bad_listed
        _raw_put(base, SIM + "NEWS", corrupt_id, raw)

    # Listing succeeds without TypeError and returns healthy articles only.
    listed = dispatch(isolated, "v1/news")
    assert sorted(i["entry_id"] for i in listed["items"]) == sorted(expected_visible)
    # Detail returns 404 (not 400/TypeError).
    with pytest.raises(ApiError) as detail_err:
        dispatch(isolated, f"v1/news/{corrupt_id}")
    assert detail_err.value.status == 404
    # Admin desk succeeds normally without crashing in reader.listing().
    admin_view = dispatch(isolated, "admin/desk")
    assert "articles" in admin_view and "insights" in admin_view


@pytest.mark.parametrize("bad_item", ["not-a-dict", []])
def test_non_dict_item_on_legacy_article_with_question_does_not_raise_attribute_error(
    isolated, monkeypatch, bad_item
):
    """M-2: non-dict item on a legacy article with question never leaks AttributeError."""
    prepare(isolated, monkeypatch, pinned=False, with_question=False)
    base, clock = isolated
    store = desk(isolated).store
    a_draft = store.get("NEWS", A)
    a_draft["item"]["question"] = _build_release_article(
        A, grant=a_draft["grant"], plan=store.get("SETUP", "READY")["discovery_plan"]
    )["item"]["question"]
    a_draft["proof_binding"] = proof_binding(a_draft)
    store.commit(a_draft)

    decide(isolated, "approve", A)
    decide(isolated, "approve", B)
    publish(isolated)
    decide(isolated, "approve_question", A)
    move(isolated, 7, 5, NEXT_DAY)
    desk(isolated).publish()
    pin(isolated, monkeypatch, current(isolated))

    raw_a = _raw_get(base, SIM + "NEWS", A)
    broken_a = dict(raw_a, item=bad_item)
    legacy_day_rec = base.get(*CURRENT)["legacy_issues"][str(DUE_DAY)]
    # Direct unit checks: neither legacy_article_matches nor build_legacy_issues leaks AttributeError.
    assert read_model.legacy_article_matches(legacy_day_rec, broken_a) is False
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        read_model.build_legacy_issues(
            list(base.query(SIM + "ISSUE", "")),
            [broken_a, _raw_get(base, SIM + "NEWS", B)],
            expected_grant=raw_a["grant"],
            real_now=clock.now(),
        )

    _raw_put(base, SIM + "NEWS", A, broken_a)
    listed = dispatch(isolated, "v1/news")
    assert [i["entry_id"] for i in listed["items"]] == [B]
    with pytest.raises(ApiError) as detail_err:
        dispatch(isolated, f"v1/news/{A}")
    assert detail_err.value.status == 404


def test_legacy_issue_matches_rejects_tampered_publication_snapshot(isolated, monkeypatch):
    """Optional #4: tampering only publication_snapshot fails legacy_issue_matches and read paths."""
    _prepare_published_unpinned(isolated, monkeypatch, with_question=False)
    base, _ = isolated
    pin(isolated, monkeypatch, current(isolated))
    day = str(DUE_DAY)
    legacy_rec = base.get(*CURRENT)["legacy_issues"][day]

    raw_issue = _raw_get(base, SIM + "ISSUE", day)
    tampered = deepcopy(raw_issue)
    tampered["publication_snapshot"]["digest"] = "0" * 64
    assert read_model.legacy_issue_matches(legacy_rec, tampered) is False

    _raw_put(base, SIM + "ISSUE", day, tampered)
    d = desk(isolated)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        d.listing()
    with pytest.raises(Hold, match="UNAVAILABLE"):
        d.publication(A)
    with pytest.raises(ApiError) as list_err:
        dispatch(isolated, "v1/news")
    assert list_err.value.status == 404
    with pytest.raises(ApiError) as detail_err:
        dispatch(isolated, f"v1/news/{A}")
    assert detail_err.value.status == 404


@pytest.mark.parametrize("withdrawn_before_pin", [True, False])
def test_legacy_article_id_cannot_be_reused_after_ttl_expiry_and_post_pin_hide_still_works(
    isolated, monkeypatch, withdrawn_before_pin
):
    """Optional #2: legacy IDs (including withdrawn) cannot be re-enqueued/approved/published/read."""
    _prepare_published_unpinned(isolated, monkeypatch, with_question=False)
    base, _ = isolated
    if withdrawn_before_pin:
        decide(isolated, "hide", A)
    pin(isolated, monkeypatch, current(isolated))

    d = desk(isolated)
    assert is_legacy_article_id(d.store, A) is True
    assert is_legacy_article_id(d.store, B) is True
    assert is_legacy_article_id(d.store, C) is False

    # Simulate 30-day TTL expiration deleting A's old NEWS row (and no STOP exists for pre-pin hide).
    base.client.delete_item(TableName=base.table, Key=base.key(SIM + "NEWS", A))
    assert not _raw_get(base, SIM + "NEWS", A)

    # 1. Desk.enqueue refuses re-enqueuing legacy article ID A.
    from types import SimpleNamespace

    fake_event = SimpleNamespace(
        event_id=A,
        lead=SimpleNamespace(
            source=SimpleNamespace(source_id="arxiv"),
            url="https://arxiv.org/abs/2612.00001",
            announcement=SimpleNamespace(day=NEXT_DAY),
        ),
    )
    fake_record = dict(status="DRAFT", event_id=A, article={}, selection={})
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        d.enqueue(NEXT_DAY, fake_event, fake_record)

    # 2. Seed a fresh READY draft for legacy ID A on NEXT_DAY -> decide(approve), revision.edit,
    #    and reapproval.propose all reject/ignore it.
    _add_article(isolated, A, due=NEXT_DAY, with_question=False)
    _add_article(isolated, C, due=NEXT_DAY, with_question=False)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        decide(isolated, "approve", A)
    raw_ready_a = _raw_get(base, SIM + "NEWS", A)
    # Remove release to exercise revision.edit's is_legacy_article_id guard directly.
    paper_a = {k: v for k, v in raw_ready_a.items() if k != "release"}
    _raw_put(base, SIM + "NEWS", A, paper_a)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        revision.edit(desk(isolated), A, paper_a["revision"], "article", {}, "架空")
    _raw_put(base, SIM + "NEWS", A, raw_ready_a)

    # 3. Even if an APPROVED draft for legacy ID A is forced into DynamoDB alongside C,
    #    reapproval.propose returns None, publish() skips A (publishes only C), and direct _commit
    #    refuses Hold("PURPOSE_DENIED").
    decide(isolated, "approve", C)
    d_now = desk(isolated)
    real_now = d_now.store.run.clock.now()
    forced_a = _raw_get(base, SIM + "NEWS", A)
    forced_a["state"] = "APPROVED"
    forced_a["approved_at"] = millis(minute(NEXT_DAY - timedelta(days=1), 20))
    forced_a["approval"] = dict(
        target=d_now.target,
        first=str(NEXT_DAY),
        last=str(NEXT_DAY),
        at=millis(real_now),
        until=millis(real_now + timedelta(days=10)),
    )
    forced_a["seal"] = article_seal(forced_a)
    _raw_put(base, SIM + "NEWS", A, forced_a)
    assert reapproval.propose(desk(isolated), forced_a, desk(isolated).now()) is None

    move(isolated, 7, 5, NEXT_DAY)
    next_issue = desk(isolated).publish()
    assert next_issue["ids"] == [C]
    assert desk(isolated).store.get("NEWS", A)["state"] == "APPROVED"

    # Direct _commit with legacy ID A -> Hold("PURPOSE_DENIED").
    d_commit = desk(isolated)
    fake_issue = dict(
        next_issue,
        pk="ISSUE",
        sk=str(NEXT_DAY),
        ids=[A],
        seals=[forced_a["seal"]],
        _recheck_at=10**18,
    )
    fake_news = dict(forced_a, pk="NEWS", state="PUBLISHED", listed=str(NEXT_DAY), rank=1)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        d_commit._commit(fake_issue, fake_news)

    # 4. Read side: even if A is forced into a valid NEXT_DAY ISSUE + NEWS (different day than DUE_DAY),
    #    both Desk.listing() and Desk.publication(A) reject fail-closed!
    raw_next = _raw_get(base, SIM + "ISSUE", str(NEXT_DAY))
    pub_a = deepcopy(forced_a)
    pub_a.update(
        state="PUBLISHED",
        listed=str(NEXT_DAY),
        rank=2,
        published_revision=pub_a["revision"] + 1,
        revision=pub_a["revision"] + 1,
    )
    _raw_put(base, SIM + "NEWS", A, pub_a)
    raw_next["ids"] = [C, A]
    raw_next["seals"] = [raw_next["seals"][0], pub_a["seal"]]
    grant = raw_next["grant"]
    tokens = [
        _version_token(grant, str(NEXT_DAY), eid, s)
        for eid, s in zip(raw_next["ids"], raw_next["seals"], strict=True)
    ]
    snap = {k: v for k, v in raw_next["publication_snapshot"].items() if k != "digest"}
    snap["expected"] = tokens
    snap["approved"] = sorted(tokens)
    snap["approved_at_cutoff"] = len(tokens)
    snap["publishable_at_release"] = len(tokens)
    snap["digest"] = _snapshot_digest(grant, str(NEXT_DAY), raw_next["cutoff"], snap)
    raw_next["publication_snapshot"] = snap
    _raw_put(base, SIM + "ISSUE", str(NEXT_DAY), raw_next)

    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        desk(isolated).listing()
    with pytest.raises(Hold, match="UNAVAILABLE"):
        desk(isolated).publication(A)
    with pytest.raises(ApiError) as list_err:
        dispatch(isolated, "v1/news")
    assert list_err.value.status == 404
    with pytest.raises(ApiError) as detail_err:
        dispatch(isolated, f"v1/news/{A}")
    assert detail_err.value.status == 404

    # 5. Post-pin withdrawal of existing PUBLISHED legacy article B is NEVER blocked!
    decide(isolated, "hide", B)
    assert news(isolated, B)["state"] == "HIDDEN"


def test_post_pin_revoke_and_recovery_hide_still_work_on_published_legacy_articles(
    isolated, monkeypatch
):
    """Optional #2: releases.revoke and recovery.resolve(hide) stay unblocked on legacy articles."""
    _prepare_published_unpinned(isolated, monkeypatch, with_question=False)
    pin(isolated, monkeypatch, current(isolated))

    a_row = news(isolated, A)
    releases.revoke(desk(isolated), A, a_row["revision"])
    assert news(isolated, A)["state"] == "HIDDEN"

    b_row = news(isolated, B)
    d_rec = desk(isolated)
    recovery.resolve(
        d_rec.store,
        d_rec.now(),
        dict(action="hide", id=B, revision=b_row["revision"], evidence="e" * 64),
    )
    assert news(isolated, B)["state"] == "HIDDEN"
