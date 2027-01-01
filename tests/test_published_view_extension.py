"""Offline tests for Issue #97: read-only access to published editions via PUBLISHED_VIEW_V1."""

import copy
from datetime import date, datetime, timedelta

import pytest
from test_early_operations import isolated as isolated
from test_operations import call
from test_operations import env as env

from pjt03.adapters.dynamo import pack
from pjt03.common.clock import JST, millis, utc
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.common.rehearsal import rehearsal
from pjt03.daily.approval import article_seal
from pjt03.daily.desk import Desk, minute
from pjt03.daily.policy import (
    OWNER_EXTENSION_POLICY,
    OWNER_EXTENSION_STOP,
    OWNER_POLICY,
    OWNER_STOP,
)
from pjt03.daily.publication import prepare_issue
from pjt03.daily.retention import redact_evidence
from pjt03.operations import feed_rules, manual, shared_io, shared_run, worker
from pjt03.operations.owner_window import Window, extend_session, prepare
from pjt03.operations.published_view import (
    PUBLISHED_VIEW_ISSUE_CUTOFF,
    PUBLISHED_VIEW_KEY,
    PUBLISHED_VIEW_POLICY,
    active_published_view,
    issue_digest,
    record_seal,
)
from pjt03.operations.releases import allowed as release_allowed
from pjt03.reader.contract import ApiError

RUN_ID = "c" * 32
DUE_DAY = manual.START + timedelta(days=1)


def _sample_question() -> dict:
    return dict(
        situation="新しいモデルを社内で使うとき、精度だけでなく費用の上限を確認する場面です。",
        choices=[
            "評価指標の推移を先に確認する",
            "費用と停止条件を先に確認する",
            "通知文面の体裁を先に確認する",
        ],
        reasons=[
            "想定外の出力増加で予算超過するため",
            "公開日時の表記が揃わないため",
            "見出しの文字数が長くなるため",
        ],
        answer=[1, 0],
        rationale="停止条件を先に確認して安全に試す判断が適切です。",
        conditions=[
            "評価指標の推移が安定していること",
            "社内試験の予算上限が定まっていること",
            "通知文面の形式が統一されていること",
        ],
    )


def _make_extension_permit(store: Window, *, expires_at: str | None = None) -> dict:
    setup = store.get("SETUP", "READY")
    return dict(
        policy_id=OWNER_EXTENSION_POLICY,
        purpose="early",
        scope="owner_window_session",
        owner=digest(encoded("owner")),
        run_id=store.run_id,
        base_grant=setup["grant"],
        base_expires_at=OWNER_STOP.isoformat(),
        expires_at=OWNER_EXTENSION_STOP.isoformat() if expires_at is None else expires_at,
        issued_at=(OWNER_STOP - timedelta(days=3)).isoformat(),
    )


def _migrate_five_rows(store: Window, ext) -> None:
    prefix = f"SIM#{store.run_id}#"
    migrated_base_setup = store.get("SETUP", "READY")
    migrated_base_setup["expires_at"] = ext.expires_at
    new_rules = digest(encoded(shared_run._rules(migrated_base_setup)))
    for pk, sk, extra in (
        (store.partition("SETUP"), "READY", {}),
        (store.partition("CONTROL"), "PERMISSION", {}),
        (prefix + "SETUP", "READY", {}),
        (prefix + "CONTROL", "PERMISSION", {}),
        (store.partition("SETUP"), "OWNER_RUN", {"rules": new_rules}),
    ):
        item = store.client.get_item(
            TableName=store.table, Key=pack(dict(pk=pk, sk=sk)), ConsistentRead=True
        )["Item"]
        item["expires_at"] = {"N": str(ext.expires_at)}
        for k, v in extra.items():
            item[k] = {"S": v}
        store.client.put_item(TableName=store.table, Item=item)


def _put_raw(store: Window, pk: str, sk: str, data: dict) -> None:
    store.client.put_item(TableName=store.table, Item=pack(dict(data, pk=pk, sk=sk)))


def _update_rules_hash(store: Window) -> None:
    setup = store.get("SETUP", "READY")
    new_rules = digest(encoded(shared_run._rules(setup)))
    marker_item = store.client.get_item(
        TableName=store.table,
        Key=pack(dict(pk=store.partition("SETUP"), sk="OWNER_RUN")),
        ConsistentRead=True,
    )["Item"]
    marker_item["rules"] = {"S": new_rules}
    store.client.put_item(TableName=store.table, Item=marker_item)


def _build_release_article(
    event_id: str,
    *,
    grant: str,
    plan: dict,
    rule_id: str | None = None,
    rights_until: int | None = None,
    with_question: bool = True,
    state: str = "APPROVED",
    title: str = "テスト製品の機能更新",
    source_version: str = "v1",
) -> dict:
    approval_fp = digest(encoded(["approval", event_id]))
    pub_at = millis(minute(DUE_DAY - timedelta(days=1), 12))
    approved_at = millis(minute(DUE_DAY - timedelta(days=1), 20))
    rights = dict(
        approval=approval_fp,
        source_kind="official",
        source_date=(DUE_DAY - timedelta(days=1)).isoformat(),
        event=event_id,
        plan=digest(encoded(plan)),
        grant=grant,
        day=DUE_DAY.isoformat(),
        basis="https://example.org/terms",
        review_until=millis(minute(DUE_DAY, 7, 15)) // 1000,
        until=millis(OWNER_STOP) if rights_until is None else rights_until,
        routes=["official"],
        announcement_key=digest(encoded(["ann", event_id])),
    )
    if rule_id is not None:
        rights["rule_id"] = rule_id
    item = dict(
        id=event_id,
        title=title,
        summary="公式発表の要点をまとめた短い概要です。",
        explanation="講義で扱う評価と運用の考え方につながる概念を説明します。",
        focus="比較の前提と停止条件を確認しましょう。",
        discussion="導入前にどの指標で停止を判断しますか。",
        url=f"https://example.org/news/{event_id[:8]}",
        source="Example Official",
        primary=1,
        related=[],
        topic="evaluation",
        relation="評価手法の運用適用",
        strength=2,
        why="講義の評価章に直接関係するため",
        question=_sample_question() if with_question else None,
    )
    evidence = dict(
        facts=["公式ページが新機能を公開した。"],
        original_title="Example Official Release",
        claims=[dict(text=item["summary"], support=[0])],
        reference="https://example.org/terms",
        source_version=source_version,
    )
    row = dict(
        pk="NEWS",
        sk=event_id,
        release=dict(rights=rights, version=source_version),
        item=item,
        selection=dict(
            primary=1,
            related=[],
            topic="evaluation",
            relation="評価手法の運用適用",
            strength=2,
            reason="講義の評価章に直接関係するため",
            deadline=None,
        ),
        description_hash="",
        evidence=evidence,
        judge_profile="",
        state=state,
        grant=grant,
        review_until=rights["review_until"],
        published_at=pub_at,
        deadline=None,
        due=DUE_DAY.isoformat(),
        ready_at=pub_at,
        with_question=with_question,
    )
    if state == "APPROVED":
        row["approved_at"] = approved_at
        row["seal"] = article_seal(row)
    return row


def _setup_published_window(
    isolated,
    monkeypatch,
    *,
    articles: list[tuple[str, dict]] | None = None,
    rule_until: str = "2026-12-31",
    with_rule: bool = True,
    redact_indices: tuple[int, ...] | None = None,
    ext_end: datetime = OWNER_EXTENSION_STOP,
):
    """Prepare a Window with extended session + 5-row migration + published release articles."""
    base, clock = isolated
    clock.at = datetime(2026, 12, 29, 10, 0, tzinfo=JST)
    monkeypatch.setenv("OWNER_WINDOW_ID", RUN_ID)
    store = Window(base)
    data = dict(
        base.get("CONTROL", "PERMISSION")["data"],
        policy_id=OWNER_POLICY,
        expires_at=OWNER_STOP.isoformat(),
        limit_micro_usd=3_500_000,
        google_paid=False,
    )
    routes = dict(
        routes=["durability"],
        metadata=True,
        policy_id="test",
        until=millis(OWNER_STOP),
        min_interval_s=3600,
        search_bounds_verified=False,
    )
    prepare(store, clock, "owner", permit_data=data, routes=routes, bulletins=[])
    clock.at += timedelta(seconds=1)
    shared_run.start(store, clock, "owner")

    setup = store.get("SETUP", "READY")
    plan = setup["discovery_plan"]
    grant = setup["grant"]
    rule_id = None
    if with_rule:
        rule = dict(
            feed="https://example.org/rss.xml",
            prefix="https://example.org/news/",
            issuer="Example Official",
            product="ExampleModel",
            hub_org="",
            interval=3600,
            basis="https://example.org/terms",
            draft_basis="https://example.org/terms",
            until=rule_until,
            grant=grant,
            plan=digest(encoded(plan)),
            registered_at=millis(clock.now()),
        )
        rule_id = feed_rules._key(rule)
        setup["feed_rules"] = {rule_id: rule}

    specs = articles or [("a" * 64, dict(with_question=True))]
    rows = []
    release_grants = {}
    primary_approvals = list(setup.get("primary_approvals", []))
    for eid, opts in specs:
        r = _build_release_article(
            eid,
            grant=grant,
            plan=plan,
            rule_id=opts.get("rule_id", rule_id),
            rights_until=opts.get("rights_until"),
            with_question=opts.get("with_question", True),
            state=opts.get("state", "APPROVED"),
            title=opts.get("title", "テスト製品の機能更新"),
            source_version=opts.get("source_version", "v1"),
        )
        fp = r["release"]["rights"]["approval"]
        release_grants[fp] = digest(encoded(r["release"]["rights"]))
        primary_approvals.append(fp)
        rows.append(r)

    setup["release_grants"] = release_grants
    setup["primary_approvals"] = primary_approvals
    store.commit(setup)
    # Mirror SETUP/READY into SIM#<run_id>#SETUP/READY so Scoped sees identical binding.
    sim_setup = dict(setup, pk=f"SIM#{store.run_id}#SETUP", sk="READY")
    sim_setup["revision"] = 1
    _put_raw(store, f"SIM#{store.run_id}#SETUP", "READY", sim_setup)
    _update_rules_hash(store)

    # Publish via prepare_issue and persist under Scoped with real ISSUE timestamp < OWNER_STOP.
    pub_now = minute(DUE_DAY, 7, 1)
    approved_rows = [dict(r, revision=1) for r in rows if r["state"] == "APPROVED"]
    night = dict(pk="NIGHT", sk=DUE_DAY.isoformat(), grant=grant, state="DONE")
    issue, published = prepare_issue(approved_rows, night, pub_now, grant, limit=None)
    issue.pop("_recheck_at", None)
    # Store ISSUE.at as a real UTC instant before OWNER_STOP so allowed(binding, rights, issue_at) holds.
    issue["at"] = millis(datetime(2026, 12, 29, 12, 0, tzinfo=JST))
    published_by_id = {r["sk"]: r for r in published}

    clock.at = datetime(2026, 12, 29, 20, 0, tzinfo=JST)
    ext = extend_session(
        store,
        clock,
        "owner",
        extension_permit=_make_extension_permit(store, expires_at=ext_end.isoformat()),
    )
    _migrate_five_rows(store, ext)

    final_rows = []
    for idx, orig in enumerate(rows):
        row = published_by_id.get(orig["sk"], dict(orig, revision=1))
        if redact_indices is None or idx in redact_indices:
            if row["state"] == "PUBLISHED":
                old_seal = row["seal"]
                redact_evidence(row)
                assert article_seal(row) == old_seal
        final_rows.append(row)

    prefix = f"SIM#{store.run_id}#"
    persisted_rows = []
    for row in final_rows:
        rev = row["published_revision"] if row["state"] == "PUBLISHED" else row.get("revision", 1)
        saved = dict(row, revision=rev, expires_at=ext.expires_at)
        _put_raw(store, prefix + "NEWS", saved["sk"], saved)
        persisted_rows.append(saved)
    saved_issue = dict(issue, revision=1, expires_at=ext.expires_at)
    _put_raw(store, prefix + "ISSUE", saved_issue["sk"], saved_issue)

    return dict(
        base=base,
        store=store,
        clock=clock,
        ext=ext,
        rows=persisted_rows,
        issue=saved_issue,
        grant=grant,
        rule_id=rule_id,
    )


def _make_pv_entry(row: dict, issue: dict, *, source_cap_ms: int | None = None) -> dict:
    return dict(
        event=row["sk"],
        listed=row["listed"],
        article_seal=row["seal"],
        published_revision=row["published_revision"],
        source_version=row["evidence"]["source_version"],
        rights_hash=digest(encoded(row["release"]["rights"])),
        issue_hash=issue_digest(issue),
        source_basis="https://example.org/terms",
        license="official-terms-verified",
        terms_hash=digest(encoded(["terms-check", row["sk"]])),
        source_cap_ms=millis(OWNER_EXTENSION_STOP) if source_cap_ms is None else source_cap_ms,
    )


def _make_pv_record(
    ctx: dict,
    entries: list[dict],
    *,
    revision: int = 1,
    revoked: bool = False,
    issued_at_ms: int | None = None,
    until_ms: int | None = None,
    expires_at: int | None = None,
    override: dict | None = None,
    recompute_seal: bool = True,
) -> dict:
    ext = ctx["ext"]
    target_until = ext.until_ms if until_ms is None else until_ms
    rec = dict(
        pk="CONTROL",
        sk="PUBLISHED_VIEW_V1",
        revision=revision,
        revoked=revoked,
        policy_id=PUBLISHED_VIEW_POLICY,
        owner=ext.owner,
        run_id=ext.run_id,
        base_grant=ext.base_grant,
        extension_grant=ext.extension_grant,
        issued_at_ms=ext.activated_at_ms + 1000 if issued_at_ms is None else issued_at_ms,
        old_until_ms=millis(OWNER_STOP),
        until_ms=target_until,
        entries=sorted(entries, key=lambda e: e["event"]),
        expires_at=target_until // 1000 if expires_at is None else expires_at,
    )
    if override:
        rec.update(override)
    if recompute_seal:
        rec["seal"] = record_seal(rec)
    return rec


def _write_pv(store: Window, rec: dict) -> None:
    _put_raw(
        store,
        store.partition(PUBLISHED_VIEW_KEY[0]),
        PUBLISHED_VIEW_KEY[1],
        dict(rec, pk=store.partition(PUBLISHED_VIEW_KEY[0])),
    )


def _set_raw_news(ctx: dict, row: dict) -> None:
    _put_raw(ctx["store"], f"SIM#{ctx['store'].run_id}#NEWS", row["sk"], row)


def _set_raw_issue(ctx: dict, issue: dict) -> None:
    _put_raw(ctx["store"], f"SIM#{ctx['store'].run_id}#ISSUE", issue["sk"], issue)


def _set_virtual_now(store: Window, at: datetime) -> None:
    marker_item = store.client.get_item(
        TableName=store.table,
        Key=pack(dict(pk=store.partition("SETUP"), sk="OWNER_RUN")),
        ConsistentRead=True,
    )["Item"]
    marker_item["day"] = {"S": at.date().isoformat()}
    marker_item["manual_now"] = {"S": at.isoformat()}
    store.client.put_item(TableName=store.table, Item=marker_item)


def test_time_boundaries_old_and_extended_stop(isolated, monkeypatch):
    ctx = _setup_published_window(isolated, monkeypatch)
    store, clock = ctx["store"], ctx["clock"]
    row, issue = ctx["rows"][0], ctx["issue"]
    eid = row["sk"]

    # Move virtual clock to publication day morning so listing/detail show the edition.
    _set_virtual_now(store, minute(DUE_DAY, 7, 5))

    # 1. Before OWNER_STOP (-1ms): visible even without PUBLISHED_VIEW_V1 (legacy path only).
    clock.at = OWNER_STOP - timedelta(milliseconds=1)
    before_list = call(isolated, "v1/news")
    before_detail = call(isolated, f"v1/news/{eid}")
    assert len(before_list["items"]) == 1
    assert before_detail["article"]["entry_id"] == eid
    # Even a tampered PUBLISHED_VIEW_V1 does not affect reads before OWNER_STOP.
    bad_pv = _make_pv_record(ctx, [_make_pv_entry(row, issue)], recompute_seal=False)
    bad_pv["seal"] = "0" * 64
    _write_pv(store, bad_pv)
    assert len(call(isolated, "v1/news")["items"]) == 1

    # 2. At OWNER_STOP exactly without valid PUBLISHED_VIEW_V1 -> denied (empty list, 404 detail, empty admin).
    clock.at = OWNER_STOP
    assert call(isolated, "v1/news")["items"] == []
    with pytest.raises(ApiError):
        call(isolated, f"v1/news/{eid}")
    assert call(isolated, "admin/desk")["articles"] == []

    # 3. With valid PUBLISHED_VIEW_V1 -> readable at old_until_ms, +1ms, and until_ms - 1ms.
    pv = _make_pv_record(ctx, [_make_pv_entry(row, issue)])
    _write_pv(store, pv)
    for ts in (
        OWNER_STOP,
        OWNER_STOP + timedelta(milliseconds=1),
        OWNER_EXTENSION_STOP - timedelta(milliseconds=1),
    ):
        clock.at = ts
        lst = call(isolated, "v1/news")
        det = call(isolated, f"v1/news/{eid}")
        adm = call(isolated, "admin/desk")["articles"]
        assert lst["total"] == 1
        assert lst["items"][0]["entry_id"] == eid
        assert lst["items"][0]["entry_version"] == before_list["items"][0]["entry_version"]
        assert lst["items"][0]["date"] == before_list["items"][0]["date"]
        assert det["article"] == before_detail["article"]
        assert det["sources"] == before_detail["sources"]
        assert det["kind"] == "read_only"
        assert "operation" not in det
        quiz = _sample_question()
        assert set(det["question"]["challenge"]["choices"]) == set(quiz["choices"])
        for hidden in (quiz["rationale"], *quiz["conditions"], row["item"]["explanation"]):
            assert hidden not in str([lst, det])
        assert len(adm) == 1
        assert adm[0]["id"] == eid

    # 4. At until_ms exactly (exclusive end) -> rejected!
    clock.at = OWNER_EXTENSION_STOP
    with pytest.raises(ApiError):
        call(isolated, "v1/news")
    with pytest.raises(ApiError):
        call(isolated, f"v1/news/{eid}")
    with pytest.raises(ApiError):
        call(isolated, "admin/desk")

    # 5. After until_ms (+1ms) -> rejected!
    clock.at = OWNER_EXTENSION_STOP + timedelta(milliseconds=1)
    with pytest.raises(ApiError):
        call(isolated, "v1/news")
    with pytest.raises(ApiError):
        call(isolated, f"v1/news/{eid}")


def test_source_cap_ms_and_retention_until_boundaries(isolated, monkeypatch):
    cap_end = datetime(2027, 1, 5, 12, 0, tzinfo=JST)
    ret_sec = int(datetime(2027, 1, 4, 12, 0, tzinfo=JST).timestamp())
    ctx = _setup_published_window(
        isolated,
        monkeypatch,
        articles=[
            ("1" * 64, dict(with_question=False, title="ソース上限記事")),
            ("2" * 64, dict(with_question=False, title="保存上限記事")),
        ],
    )
    store, clock = ctx["store"], ctx["clock"]
    row_cap, row_ret = ctx["rows"]
    row_ret["retention_until"] = ret_sec
    row_ret["expires_at"] = ctx["ext"].expires_at
    _set_raw_news(ctx, row_ret)

    pv = _make_pv_record(
        ctx,
        [
            _make_pv_entry(row_cap, ctx["issue"], source_cap_ms=millis(cap_end)),
            _make_pv_entry(row_ret, ctx["issue"]),
        ],
    )
    _write_pv(store, pv)
    _set_virtual_now(store, minute(DUE_DAY, 7, 5))

    # retention_until (integer seconds) boundary.
    ret_dt = datetime.fromtimestamp(ret_sec, JST)
    clock.at = ret_dt - timedelta(milliseconds=1)
    assert {i["entry_id"] for i in call(isolated, "v1/news")["items"]} == {
        row_cap["sk"],
        row_ret["sk"],
    }
    assert call(isolated, f"v1/news/{row_ret['sk']}")["kind"] == "article"

    clock.at = ret_dt
    assert [i["entry_id"] for i in call(isolated, "v1/news")["items"]] == [row_cap["sk"]]
    with pytest.raises(ApiError):
        call(isolated, f"v1/news/{row_ret['sk']}")
    clock.at = ret_dt + timedelta(milliseconds=1)
    with pytest.raises(ApiError):
        call(isolated, f"v1/news/{row_ret['sk']}")

    # source_cap_ms boundary.
    clock.at = cap_end - timedelta(milliseconds=1)
    assert [i["entry_id"] for i in call(isolated, "v1/news")["items"]] == [row_cap["sk"]]
    clock.at = cap_end
    assert call(isolated, "v1/news")["items"] == []
    with pytest.raises(ApiError):
        call(isolated, f"v1/news/{row_cap['sk']}")
    clock.at = cap_end + timedelta(milliseconds=1)
    assert call(isolated, "v1/news")["items"] == []


def test_mixed_issue_and_redacted_evidence_enforced(isolated, monkeypatch):
    ctx = _setup_published_window(
        isolated,
        monkeypatch,
        articles=[
            ("a" * 64, dict(with_question=False, title="許可済み")),
            ("b" * 64, dict(with_question=False, title="非対象")),
        ],
        redact_indices=(0,),
    )
    store, clock, issue = ctx["store"], ctx["clock"], ctx["issue"]
    allowed_row, other_row = ctx["rows"]
    original_hash = issue_digest(issue)

    # Authorize ONLY allowed_row (mixed issue). ISSUE stays untouched.
    _write_pv(store, _make_pv_record(ctx, [_make_pv_entry(allowed_row, issue)]))
    _set_virtual_now(store, minute(DUE_DAY, 7, 5))
    clock.at = datetime(2027, 1, 2, 12, 0, tzinfo=JST)
    assert (
        issue_digest(
            shared_run.session(manual.current(store, clock, "owner"))[0].get("ISSUE", issue["sk"])
        )
        == original_hash
    )

    assert [i["entry_id"] for i in call(isolated, "v1/news")["items"]] == [allowed_row["sk"]]
    assert call(isolated, f"v1/news/{allowed_row['sk']}")["kind"] == "article"
    with pytest.raises(ApiError):
        call(isolated, f"v1/news/{other_row['sk']}")
    assert [a["id"] for a in call(isolated, "admin/desk")["articles"]] == [allowed_row["sk"]]

    # If unredacted facts remain on an article, PUBLISHED_VIEW_V1 MUST reject it.
    _write_pv(store, _make_pv_record(ctx, [_make_pv_entry(other_row, issue)]))
    assert call(isolated, "v1/news")["items"] == []
    with pytest.raises(ApiError):
        call(isolated, f"v1/news/{other_row['sk']}")


def test_revocation_and_schema_tampering_rejected_immediately(isolated, monkeypatch):
    ctx = _setup_published_window(isolated, monkeypatch)
    store, clock, row, issue = ctx["store"], ctx["clock"], ctx["rows"][0], ctx["issue"]
    _set_virtual_now(store, minute(DUE_DAY, 7, 5))
    clock.at = datetime(2027, 1, 2, 12, 0, tzinfo=JST)

    base_entry = _make_pv_entry(row, issue)
    valid = _make_pv_record(ctx, [base_entry])
    _write_pv(store, valid)
    assert len(call(isolated, "v1/news")["items"]) == 1

    # Immediate revocation (revision=2, revoked=True, recomputed seal) takes effect without TTL wait.
    revoked_rec = _make_pv_record(ctx, [base_entry], revision=2, revoked=True)
    _write_pv(store, revoked_rec)
    assert call(isolated, "v1/news")["items"] == []
    with pytest.raises(ApiError):
        call(isolated, f"v1/news/{row['sk']}")

    # Physical-prefixed pk seal must be rejected!
    phys_seal_rec = copy.deepcopy(valid)
    phys_seal_rec["seal"] = digest(
        encoded(
            {
                **{k: v for k, v in phys_seal_rec.items() if k != "seal"},
                "pk": store.partition("CONTROL"),
            }
        )
    )
    _write_pv(store, phys_seal_rec)
    assert call(isolated, "v1/news")["items"] == []

    bad_records = [
        _make_pv_record(ctx, [base_entry], override={"extra": 1}),
        {k: v for k, v in valid.items() if k != "policy_id"},
        _make_pv_record(ctx, [base_entry], override={"revoked": 0}),
        _make_pv_record(ctx, [base_entry], override={"revision": True}),
        _make_pv_record(ctx, [base_entry], override={"policy_id": "wrong"}),
        _make_pv_record(ctx, [base_entry], override={"owner": digest(encoded("other"))}),
        _make_pv_record(ctx, [base_entry], override={"run_id": "d" * 32}),
        _make_pv_record(ctx, [base_entry], override={"base_grant": "0" * 64}),
        _make_pv_record(ctx, [base_entry], override={"extension_grant": "0" * 64}),
        _make_pv_record(ctx, [base_entry], issued_at_ms=ctx["ext"].activated_at_ms - 1),
        _make_pv_record(ctx, [base_entry], issued_at_ms=millis(PUBLISHED_VIEW_ISSUE_CUTOFF)),
        _make_pv_record(ctx, [base_entry], issued_at_ms=millis(PUBLISHED_VIEW_ISSUE_CUTOFF) + 1),
        _make_pv_record(ctx, [base_entry], issued_at_ms=millis(OWNER_STOP)),
        _make_pv_record(ctx, [base_entry], expires_at=(ctx["ext"].until_ms // 1000) - 1),
        _make_pv_record(ctx, [base_entry], override={"entries": []}),
        _make_pv_record(
            ctx,
            [base_entry, {**base_entry, "event": row["sk"]}],
        ),
        _make_pv_record(ctx, [{**base_entry, "published_revision": True}]),
        _make_pv_record(ctx, [{**base_entry, "source_cap_ms": str(ctx["ext"].until_ms)}]),
        _make_pv_record(ctx, [{**base_entry, "source_cap_ms": millis(OWNER_STOP)}]),
        _make_pv_record(ctx, [{**base_entry, "article_seal": "0" * 64}]),
        _make_pv_record(ctx, [{**base_entry, "published_revision": row["published_revision"] + 1}]),
        _make_pv_record(ctx, [{**base_entry, "source_version": "v2"}]),
        _make_pv_record(ctx, [{**base_entry, "rights_hash": "0" * 64}]),
        _make_pv_record(ctx, [{**base_entry, "issue_hash": "0" * 64}]),
        _make_pv_record(ctx, [{**base_entry, "listed": "2026-12-20"}]),
    ]
    for rec in bad_records:
        _write_pv(store, rec)
        scoped, _, _ = shared_run.session(manual.current(store, clock, "owner"))
        assert active_published_view(scoped) is None or call(isolated, "v1/news")["items"] == []

    # Unsorted entries (>1 event with reversed order) must be rejected.
    unsorted = copy.deepcopy(valid)
    unsorted["entries"] = [
        {**base_entry, "event": "f" * 64},
        {**base_entry, "event": "1" * 64},
    ]
    unsorted["seal"] = record_seal(unsorted)
    _write_pv(store, unsorted)
    scoped, _, _ = shared_run.session(manual.current(store, clock, "owner"))
    assert active_published_view(scoped) is None

    # 21 entries must be rejected.
    too_many = copy.deepcopy(valid)
    too_many["entries"] = [{**base_entry, "event": f"{i:064x}"} for i in range(21)]
    too_many["seal"] = record_seal(too_many)
    _write_pv(store, too_many)
    assert active_published_view(scoped) is None

    # issued_at_ms == cutoff - 1ms MUST be accepted (strict < 2026-12-31 18:00 JST).
    cutoff_minus_one = _make_pv_record(
        ctx, [base_entry], issued_at_ms=millis(PUBLISHED_VIEW_ISSUE_CUTOFF) - 1
    )
    _write_pv(store, cutoff_minus_one)
    assert active_published_view(scoped) is not None
    assert len(call(isolated, "v1/news")["items"]) == 1

    # App path Window.commit MUST reject writing PUBLISHED_VIEW_V1.
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        store.commit(valid)


def test_residual_source_fields_and_invalid_retired_hash_rejected(isolated, monkeypatch):
    ctx = _setup_published_window(isolated, monkeypatch)
    store, clock, row, issue = ctx["store"], ctx["clock"], ctx["rows"][0], ctx["issue"]
    _set_virtual_now(store, minute(DUE_DAY, 7, 5))
    clock.at = datetime(2027, 1, 2, 12, 0, tzinfo=JST)
    base_row = copy.deepcopy(row)
    base_row["expires_at"] = ctx["ext"].expires_at

    mutations = [
        lambda r: r["evidence"].pop("facts"),
        lambda r: r["evidence"].update(facts=None),
        lambda r: r["evidence"].update(facts=""),
        lambda r: r["evidence"].update(facts=["残存"]),
        lambda r: r["evidence"].update(original_title="残存原題"),
        lambda r: r.pop("retired_hash"),
        lambda r: r.update(retired_hash="not-hex"),
        lambda r: r.update(retired_hash="0" * 64),
        lambda r: r.update(lead_facts_binding="f" * 64),
        lambda r: r.update(discovery_source_ids=["arxiv"]),
        lambda r: r.update(rewrite_note="残存"),
        lambda r: r.update(previous={"summary": "old"}),
    ]
    for mutate in mutations:
        mutated = copy.deepcopy(base_row)
        mutate(mutated)
        _set_raw_news(ctx, mutated)
        _write_pv(store, _make_pv_record(ctx, [_make_pv_entry(mutated, issue)]))
        assert call(isolated, "v1/news")["items"] == []
        with pytest.raises(ApiError):
            call(isolated, f"v1/news/{mutated['sk']}")

    # Restore valid redacted row -> readable again.
    _set_raw_news(ctx, base_row)
    _write_pv(store, _make_pv_record(ctx, [_make_pv_entry(base_row, issue)]))
    assert len(call(isolated, "v1/news")["items"]) == 1


def test_old_permit_paper_row_hidden_after_owner_stop(isolated, monkeypatch):
    ctx = _setup_published_window(isolated, monkeypatch, with_rule=False)
    store, clock, row = ctx["store"], ctx["clock"], ctx["rows"][0]
    paper = copy.deepcopy(row)
    paper["sk"] = "e" * 64
    paper["item"]["id"] = paper["sk"]
    paper.pop("release", None)
    paper["seal"] = article_seal(paper)
    paper["expires_at"] = ctx["ext"].expires_at
    _set_raw_news(ctx, paper)

    _set_virtual_now(store, minute(DUE_DAY, 7, 5))
    clock.at = OWNER_STOP - timedelta(milliseconds=1)
    assert paper["sk"] in {i["entry_id"] for i in call(isolated, "v1/news")["items"]}
    assert call(isolated, f"v1/news/{paper['sk']}")["article"]["entry_id"] == paper["sk"]

    clock.at = OWNER_STOP
    assert paper["sk"] not in {i["entry_id"] for i in call(isolated, "v1/news")["items"]}
    with pytest.raises(ApiError):
        call(isolated, f"v1/news/{paper['sk']}")
    assert paper["sk"] not in {a["id"] for a in call(isolated, "admin/desk")["articles"]}


def test_original_source_cap_before_owner_stop_rejected(isolated, monkeypatch):
    ctx = _setup_published_window(isolated, monkeypatch, rule_until="2026-12-30")
    store, clock, row, issue = ctx["store"], ctx["clock"], ctx["rows"][0], ctx["issue"]
    _set_virtual_now(store, minute(DUE_DAY, 7, 5))
    clock.at = datetime(2027, 1, 2, 12, 0, tzinfo=JST)
    _write_pv(store, _make_pv_record(ctx, [_make_pv_entry(row, issue)]))

    # Rule ended on 2026-12-30 (before OWNER_STOP): MUST NOT extend.
    assert call(isolated, "v1/news")["items"] == []


def test_source_stop_exclusion_and_issue_tamper_rejected(isolated, monkeypatch):
    ctx2 = _setup_published_window(isolated, monkeypatch, rule_until="2026-12-31")
    store2, clock2, row2, issue2 = ctx2["store"], ctx2["clock"], ctx2["rows"][0], ctx2["issue"]
    _set_virtual_now(store2, minute(DUE_DAY, 7, 5))
    clock2.at = datetime(2027, 1, 2, 12, 0, tzinfo=JST)
    _write_pv(store2, _make_pv_record(ctx2, [_make_pv_entry(row2, issue2)]))
    assert len(call(isolated, "v1/news")["items"]) == 1

    # Tampered ISSUE snapshot fails integrity check -> rejected.
    bad_issue = copy.deepcopy(issue2)
    bad_issue["publication_snapshot"]["approved_at_cutoff"] += 1
    _set_raw_issue(ctx2, bad_issue)
    assert call(isolated, "v1/news")["items"] == []
    _set_raw_issue(ctx2, issue2)
    assert len(call(isolated, "v1/news")["items"]) == 1

    # Deleting release_grant from SETUP/READY immediately denies access.
    sim_setup_item = store2.client.get_item(
        TableName=store2.table,
        Key=pack(dict(pk=f"SIM#{store2.run_id}#SETUP", sk="READY")),
        ConsistentRead=True,
    )["Item"]
    orig_sim_setup = copy.deepcopy(sim_setup_item)
    sim_setup_item["release_grants"] = {"M": {}}
    store2.client.put_item(TableName=store2.table, Item=sim_setup_item)
    assert call(isolated, "v1/news")["items"] == []
    store2.client.put_item(TableName=store2.table, Item=orig_sim_setup)

    # paused / revoked / primary_approvals / feed_rules removal immediately deny access on re-read.
    for mutate_key, mutate_val in (
        ("paused", {"BOOL": True}),
        ("revoked", {"BOOL": True}),
        ("primary_approvals", {"L": []}),
        ("feed_rules", {"M": {}}),
    ):
        tampered = copy.deepcopy(orig_sim_setup)
        tampered[mutate_key] = mutate_val
        store2.client.put_item(TableName=store2.table, Item=tampered)
        if mutate_key in ("paused", "revoked"):
            with pytest.raises((ApiError, Hold)):
                call(isolated, "v1/news")
        else:
            assert call(isolated, "v1/news")["items"] == []
            with pytest.raises(ApiError):
                call(isolated, f"v1/news/{row2['sk']}")
    store2.client.put_item(TableName=store2.table, Item=orig_sim_setup)

    # Excluded event ID in permit denies access.
    scoped2, sim2, permit2 = shared_run.session(manual.current(store2, clock2, "owner"))
    from dataclasses import replace

    excluded_desk = Desk(scoped2, sim2, replace(permit2, excluded=frozenset({row2["sk"]})))
    assert not excluded_desk._usable(row2, published_view=True)

    # OWNER_SUB mismatch denies access.
    monkeypatch.setenv("OWNER_SUB", "someone-else")
    with pytest.raises(ApiError):
        call(isolated, "v1/news")
    monkeypatch.setenv("OWNER_SUB", "owner")


def test_writes_approvals_republish_and_answers_refused_after_old_stop(isolated, monkeypatch):
    ctx = _setup_published_window(isolated, monkeypatch)
    store, clock, row, issue = ctx["store"], ctx["clock"], ctx["rows"][0], ctx["issue"]
    _set_virtual_now(store, minute(DUE_DAY, 7, 5))

    # Issue an OP receipt just BEFORE OWNER_STOP while exercise is still valid.
    clock.at = OWNER_STOP - timedelta(seconds=30)
    det_before = call(isolated, f"v1/news/{row['sk']}")
    assert det_before["kind"] == "exercise"
    op = det_before["operation"]
    question = det_before["question"]

    interest = f"v1/news/{row['sk']}/interest"
    version = det_before["article"]["entry_version"]
    assert call(isolated, interest, dict(entry_version=version, interested=True))["interested"]
    assert call(isolated, "admin/desk")["interests"]["articles"][0]["count"] == 1
    for pk in ("OP", "STATS"):
        (saved,) = ctx["base"].query(store.prefix + pk, "INTEREST#")
        assert saved["expires_at"] == int(OWNER_STOP.timestamp())

    # After OWNER_STOP with PUBLISHED_VIEW_V1: GET returns read_only with NO operation issued.
    _write_pv(store, _make_pv_record(ctx, [_make_pv_entry(row, issue)]))
    clock.at = OWNER_STOP + timedelta(seconds=5)
    det_after = call(isolated, f"v1/news/{row['sk']}")
    assert det_after["kind"] == "read_only"
    assert "operation" not in det_after

    assert not call(isolated, "admin/desk")["interests"]["articles"]
    for body in (None, dict(entry_version=version, interested=True)):
        with pytest.raises(ApiError) as denied:
            call(isolated, interest, body, query="" if body else "entry_version=" + version)
        assert denied.value.status == 404

    # Answering via Desk.answer or POST /api/v1/practice/{id}/answers MUST be refused.
    scoped, sim, permit = shared_run.session(manual.current(store, clock, "owner"))
    desk = Desk(scoped, sim, permit)
    with pytest.raises(Hold, match="UNAVAILABLE"):
        desk.answer(row["sk"], row["published_revision"], 1, 0)
    with pytest.raises(ApiError) as ans_exc:
        call(
            isolated,
            f"v1/practice/{question['question_id']}/answers",
            dict(
                entry_id=row["sk"],
                entry_version=det_before["article"]["entry_version"],
                question_version=question["question_version"],
                operation_id=op["operation_id"],
                choice=0,
                reason=0,
            ),
        )
    assert ans_exc.value.status == 404
    assert ans_exc.value.code == "UNAVAILABLE"

    # Admin editorial write actions (approve, approve_question, rewrite) are refused via Desk._usable(published_view=False).
    # Note: hide remains available for withdrawing an article after OWNER_STOP.
    assert not desk._usable(row)
    assert desk._usable(row, published_view=True)
    with pytest.raises(Hold, match="INVALID_ACTION|PERMISSION_CHANGED"):
        desk.decide(row["sk"], row["revision"], "rewrite", "note", confirmed=True)
    with pytest.raises(Hold, match="WINDOW_CLOSED|PERMISSION_CHANGED"):
        desk.decide(
            row["sk"],
            row["revision"],
            "approve",
            "ok",
            confirmed=True,
            confirmed_article_format="legacy",
        )
    with pytest.raises(Hold, match="WINDOW_CLOSED|PERMISSION_CHANGED"):
        desk.decide(row["sk"], row["revision"], "approve_question", "ok", confirmed=True)


def test_unpublished_rejected_and_scheduled_paths_unchanged(isolated, monkeypatch):
    ctx = _setup_published_window(
        isolated,
        monkeypatch,
        articles=[
            ("a" * 64, dict(with_question=False, state="READY")),
            ("b" * 64, dict(with_question=False, state="READY")),
            ("c" * 64, dict(with_question=False, state="REJECTED")),
        ],
    )
    base, store, clock = ctx["base"], ctx["store"], ctx["clock"]
    _set_virtual_now(store, minute(DUE_DAY, 7, 5))
    clock.at = datetime(2027, 1, 2, 12, 0, tzinfo=JST)
    ctx["rows"][1]["state"] = "APPROVED"
    entries = []
    for r in ctx["rows"]:
        r["listed"] = DUE_DAY.isoformat()
        r["published_revision"] = 1
        r["seal"] = article_seal(r)
        _set_raw_news(ctx, r)
        entries.append(_make_pv_entry(r, ctx["issue"]))
    _write_pv(store, _make_pv_record(ctx, entries))
    assert call(isolated, "v1/news")["items"] == []
    assert call(isolated, "admin/desk")["articles"] == []

    # releases.allowed stays strict, send_deadline stays capped at permit.until, scheduled worker stays EXPIRED.
    setup = store.get("SETUP", "READY")
    assert not release_allowed(setup, ctx["rows"][0]["release"]["rights"], clock.at)
    scoped, sim, _ = shared_run.session(manual.current(store, clock, "owner"))
    with shared_io.isolated(scoped, sim, None):
        assert rehearsal.get().send_deadline() == utc(OWNER_STOP)
    monkeypatch.setenv("LIVE_ENABLED", "false")
    assert worker.execute(base, clock, {}, lane="job")["state"] == "EXPIRED"
    monkeypatch.setenv("PURPOSE", "daily")
    assert (
        worker.execute(
            type(base)(base.client, OperationsLedger("daily")), clock, {}, lane="morning"
        )["state"]
        == "EXPIRED"
    )


def test_b1_non_window_publish_still_raises_on_damaged_fresh_approved_row(isolated, monkeypatch):
    base, clock = isolated
    day = date.fromisoformat("2026-12-20")
    pub_at = minute(day, 7, 1)
    clock.at = pub_at
    from pjt03.operations import runtime as rt

    setup = base.get("SETUP", "READY")
    permit = rt.active(base, pub_at)
    damaged = _build_release_article(
        "d" * 64,
        grant=setup["grant"],
        plan={},
        with_question=False,
        state="APPROVED",
    )
    damaged.pop("release")
    damaged["due"] = day.isoformat()
    damaged["published_at"] = millis(pub_at - timedelta(hours=1))
    damaged["approved_at"] = millis(pub_at - timedelta(minutes=30))
    damaged["seal"] = article_seal(damaged)
    damaged["evidence"].pop("facts")
    base.commit(damaged)

    desk = Desk(base, clock, permit)
    with pytest.raises(KeyError, match="facts"):
        desk.publish()
    assert not base.get("ISSUE", day.isoformat())


def test_s1_crossing_old_stop_mid_request_blocks_op_and_answer(isolated, monkeypatch):
    ctx = _setup_published_window(isolated, monkeypatch)
    store, clock, row, issue = ctx["store"], ctx["clock"], ctx["rows"][0], ctx["issue"]
    _set_virtual_now(store, minute(DUE_DAY, 7, 5))
    _write_pv(store, _make_pv_record(ctx, [_make_pv_entry(row, issue)]))

    # Issue a valid OP receipt before OWNER_STOP.
    clock.at = OWNER_STOP - timedelta(seconds=30)
    det_before = call(isolated, f"v1/news/{row['sk']}")
    op = det_before["operation"]
    question = det_before["question"]
    op_sk = digest(encoded(["owner", op["operation_id"]]))
    scoped_pre, _, _ = shared_run.session(manual.current(store, clock, "owner"))
    op_count_before = len(list(scoped_pre.query("OP", "")))

    # Advance wall clock to OWNER_STOP right after is_published_view_only returns False.
    orig_check = Desk.is_published_view_only

    def flip_clock_after_check(self, id):
        res = orig_check(self, id)
        if not res:
            clock.at = OWNER_STOP
        return res

    monkeypatch.setattr(Desk, "is_published_view_only", flip_clock_after_check)

    # GET must fail with 404 UNAVAILABLE and issue NO new OP.
    clock.at = OWNER_STOP - timedelta(milliseconds=1)
    with pytest.raises(ApiError) as get_exc:
        call(isolated, f"v1/news/{row['sk']}")
    assert get_exc.value.status == 404
    assert get_exc.value.code == "UNAVAILABLE"
    assert len(list(scoped_pre.query("OP", ""))) == op_count_before

    # POST answer must fail with 404 UNAVAILABLE and leave OP.used unset.
    clock.at = OWNER_STOP - timedelta(milliseconds=1)
    with pytest.raises(ApiError) as post_exc:
        call(
            isolated,
            f"v1/practice/{question['question_id']}/answers",
            dict(
                entry_id=row["sk"],
                entry_version=det_before["article"]["entry_version"],
                question_version=question["question_version"],
                operation_id=op["operation_id"],
                choice=0,
                reason=0,
            ),
        )
    assert post_exc.value.status == 404
    assert post_exc.value.code == "UNAVAILABLE"
    assert not scoped_pre.get("OP", op_sk).get("used")


def test_s2_bulletin_record_grant_and_rights_until_checks(isolated, monkeypatch):
    from pjt03.operations import bulletin_updates, record_updates

    ctx = _setup_published_window(isolated, monkeypatch, with_rule=False)
    store, clock, row, issue = ctx["store"], ctx["clock"], ctx["rows"][0], ctx["issue"]
    _set_virtual_now(store, minute(DUE_DAY, 7, 5))
    clock.at = datetime(2027, 1, 2, 12, 0, tzinfo=JST)
    prefix = f"SIM#{store.run_id}#"
    sim_setup = store.client.get_item(
        TableName=store.table, Key=pack(dict(pk=prefix + "SETUP", sk="READY")), ConsistentRead=True
    )["Item"]
    from pjt03.adapters.dynamo import unpack

    binding = unpack(sim_setup)
    binding["pk"] = "SETUP"
    orig_binding = copy.deepcopy(binding)
    orig_row = copy.deepcopy(row)

    def _apply(new_binding: dict, new_row: dict) -> None:
        _put_raw(store, prefix + "SETUP", "READY", dict(new_binding, pk=prefix + "SETUP"))
        _set_raw_news(ctx, new_row)
        _write_pv(store, _make_pv_record(ctx, [_make_pv_entry(new_row, issue)]))

    def _rebuild_issue(new_row: dict, base_issue: dict) -> dict:
        from pjt03.daily.publication import _snapshot_digest, _version_token

        rebuilt = copy.deepcopy(base_issue)
        rebuilt["seals"] = [new_row["seal"]]
        tok = _version_token(rebuilt["grant"], rebuilt["sk"], new_row["sk"], new_row["seal"])
        snap = dict(rebuilt["publication_snapshot"])
        snap.pop("digest", None)
        snap["expected"] = [tok]
        snap["approved"] = [tok]
        snap["digest"] = _snapshot_digest(rebuilt["grant"], rebuilt["sk"], rebuilt["cutoff"], snap)
        rebuilt["publication_snapshot"] = snap
        return rebuilt

    # 1. rights["until"] == OWNER_STOP - 1ms -> rejected even with valid PUBLISHED_VIEW_V1.
    b_short = copy.deepcopy(orig_binding)
    r_short = copy.deepcopy(orig_row)
    r_short["release"]["rights"]["until"] = millis(OWNER_STOP) - 1
    r_short["seal"] = article_seal(r_short)
    fp = r_short["release"]["rights"]["approval"]
    b_short["release_grants"][fp] = digest(encoded(r_short["release"]["rights"]))
    issue_short = _rebuild_issue(r_short, issue)
    _set_raw_issue(ctx, issue_short)
    _put_raw(store, prefix + "SETUP", "READY", dict(b_short, pk=prefix + "SETUP"))
    _set_raw_news(ctx, r_short)
    _write_pv(store, _make_pv_record(ctx, [_make_pv_entry(r_short, issue_short)]))
    assert call(isolated, "v1/news")["items"] == []
    _set_raw_issue(ctx, issue)

    # 2. bulletin grant: allowed when rule.until == OWNER_STOP, rejected when OWNER_STOP - 1ms.
    b_bul = copy.deepcopy(orig_binding)
    b_bul["bulletin_grants"] = {}
    b_key = bulletin_updates.register(
        b_bul,
        "gcp",
        datetime(2026, 12, 16, 10, 0, tzinfo=JST),
        checked=True,
        owner_approved=True,
    )
    r_bul = copy.deepcopy(orig_row)
    r_bul["due"] = "2026-12-25"
    r_bul["release"]["rights"]["day"] = "2026-12-25"
    r_bul["release"]["rights"]["bulletin"] = "gcp"
    r_bul["release"]["rights"]["bulletin_key"] = b_key
    r_bul["release"]["rights"]["version"] = r_bul["evidence"]["source_version"]
    r_bul["seal"] = article_seal(r_bul)
    b_bul["release_grants"][fp] = digest(encoded(r_bul["release"]["rights"]))
    issue_bul = _rebuild_issue(r_bul, issue)
    _set_raw_issue(ctx, issue_bul)
    _put_raw(store, prefix + "SETUP", "READY", dict(b_bul, pk=prefix + "SETUP"))
    _set_raw_news(ctx, r_bul)
    _write_pv(store, _make_pv_record(ctx, [_make_pv_entry(r_bul, issue_bul)]))
    scoped_bul, sim_bul, permit_bul = shared_run.session(manual.current(store, clock, "owner"))
    from pjt03.operations.published_view import allowed_published_view

    desk_bul = Desk(scoped_bul, sim_bul, permit_bul)
    assert allowed_published_view(
        desk_bul,
        scoped_bul.get("NEWS", r_bul["sk"]),
        scoped_bul.get("SETUP", "READY"),
        clock.now(),
        at=sim_bul.now(),
    )
    # A read-only extension must never revive an expired official page.
    from pjt03.operations import fulltext

    b_doc = copy.deepcopy(b_bul)
    r_doc = copy.deepcopy(r_bul)
    rights = r_doc["release"]["rights"]
    url = "https://docs.cloud.google.com/vertex-ai/generative-ai/docs/fixture"
    fulltext.register(
        b_doc,
        "gcp",
        rights["event"],
        "b" * 64,
        url,
        minute(DUE_DAY - timedelta(days=1), 10),
        basis="fixture",
        checked=True,
        owner_approved=True,
        fetch_until=millis(OWNER_STOP),
        ai_until=millis(OWNER_STOP),
        store_until=millis(OWNER_STOP),
        publish_until=millis(OWNER_STOP) - 1,
    )
    fulltext.bind(b_doc, rights)
    rights["fulltext"] = dict(original="b" * 64, url=url, first=1)
    base = fulltext.original(rights)
    b_doc["release_grants"][fp] = digest(encoded(base))
    b_doc["release_grants"][fulltext._key(base)] = digest(encoded(rights))
    r_doc["seal"] = article_seal(r_doc)
    issue_doc = _rebuild_issue(r_doc, issue)
    _set_raw_issue(ctx, issue_doc)
    _set_raw_news(ctx, r_doc)
    _write_pv(store, _make_pv_record(ctx, [_make_pv_entry(r_doc, issue_doc)]))
    assert desk_bul._usable(r_doc, b_doc, at=sim_bul.now()) is False
    assert fulltext.permitted(b_doc, rights, sim_bul.now())
    assert not desk_bul._usable(r_doc, b_doc, at=sim_bul.now(), published_view=True)
    _set_raw_issue(ctx, issue_bul)
    _set_raw_news(ctx, r_bul)
    _write_pv(store, _make_pv_record(ctx, [_make_pv_entry(r_bul, issue_bul)]))
    # Shorten bulletin rule.until by 1ms -> rejected.
    b_bul_short = copy.deepcopy(b_bul)
    b_bul_short["bulletin_grants"]["gcp"]["rule"]["until"] = millis(OWNER_STOP) - 1
    _put_raw(store, prefix + "SETUP", "READY", dict(b_bul_short, pk=prefix + "SETUP"))
    assert not allowed_published_view(
        desk_bul,
        scoped_bul.get("NEWS", r_bul["sk"]),
        scoped_bul.get("SETUP", "READY"),
        clock.now(),
        at=sim_bul.now(),
    )
    _set_raw_issue(ctx, issue)

    # 3. record_grant: allowed when valid, rejected when until == OWNER_STOP - 1ms or revoked.
    b_rec = copy.deepcopy(orig_binding)
    b_rec["discovery_plan"]["routes"] = ["durability"]
    rg_key, rg_rule = record_updates.new_model_grant(
        b_rec,
        issued_at=millis(datetime(2026, 12, 16, 10, 0, tzinfo=JST)),
        until=millis(OWNER_STOP),
        terms_and_robots_checked=True,
        release_day_verified=True,
        owner_approved=True,
    )
    b_rec["record_grants"] = {rg_key: rg_rule}
    r_rec = copy.deepcopy(orig_row)
    r_rec["release"]["rights"]["plan"] = digest(encoded(b_rec["discovery_plan"]))
    r_rec["release"]["rights"]["record_grant"] = rg_key
    r_rec["release"]["rights"]["version"] = r_rec["evidence"]["source_version"]
    r_rec["seal"] = article_seal(r_rec)
    b_rec["release_grants"][fp] = digest(encoded(r_rec["release"]["rights"]))
    issue_rec = _rebuild_issue(r_rec, issue)
    _set_raw_issue(ctx, issue_rec)
    _put_raw(store, prefix + "SETUP", "READY", dict(b_rec, pk=prefix + "SETUP"))
    _set_raw_news(ctx, r_rec)
    _write_pv(store, _make_pv_record(ctx, [_make_pv_entry(r_rec, issue_rec)]))
    scoped_rec, sim_rec, permit_rec = shared_run.session(manual.current(store, clock, "owner"))
    desk_rec = Desk(scoped_rec, sim_rec, permit_rec)
    assert allowed_published_view(
        desk_rec,
        scoped_rec.get("NEWS", r_rec["sk"]),
        scoped_rec.get("SETUP", "READY"),
        clock.now(),
        at=sim_rec.now(),
    )
    for mutate_rg in (
        lambda g: g.update(until=millis(OWNER_STOP) - 1),
        lambda g: g.update(revoked=True),
    ):
        b_bad = copy.deepcopy(b_rec)
        mutate_rg(b_bad["record_grants"][rg_key])
        _put_raw(store, prefix + "SETUP", "READY", dict(b_bad, pk=prefix + "SETUP"))
        assert not allowed_published_view(
            desk_rec,
            scoped_rec.get("NEWS", r_rec["sk"]),
            scoped_rec.get("SETUP", "READY"),
            clock.now(),
            at=sim_rec.now(),
        )
    _set_raw_issue(ctx, issue)
    _apply(orig_binding, orig_row)
