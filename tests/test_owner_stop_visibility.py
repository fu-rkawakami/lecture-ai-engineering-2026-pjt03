"""Published editions in an owner window close at OWNER_STOP, whatever the session length."""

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


def _set_raw_news(ctx: dict, row: dict) -> None:
    _put_raw(ctx["store"], f"SIM#{ctx['store'].run_id}#NEWS", row["sk"], row)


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
    store, clock, row = ctx["store"], ctx["clock"], ctx["rows"][0]
    eid = row["sk"]
    # Move virtual clock to publication day morning so listing/detail show the edition.
    _set_virtual_now(store, minute(DUE_DAY, 7, 5))

    clock.at = OWNER_STOP - timedelta(milliseconds=1)
    listed = call(isolated, "v1/news")
    detail = call(isolated, f"v1/news/{eid}")
    assert [i["entry_id"] for i in listed["items"]] == [eid]
    assert detail["article"]["entry_id"] == eid
    quiz = _sample_question()
    assert set(detail["question"]["challenge"]["choices"]) == set(quiz["choices"])
    for hidden in (quiz["rationale"], *quiz["conditions"], row["item"]["explanation"]):
        assert hidden not in str([listed, detail])
    assert [a["id"] for a in call(isolated, "admin/desk")["articles"]] == [eid]

    # A leftover record of the withdrawn viewing extension opens nothing.
    _put_raw(
        store,
        store.partition("CONTROL"),
        "PUBLISHED_VIEW_V1",
        dict(revision=1, revoked=False, until_ms=ctx["ext"].until_ms, entries=[dict(event=eid)]),
    )
    for at in (
        OWNER_STOP,
        OWNER_STOP + timedelta(milliseconds=1),
        OWNER_EXTENSION_STOP - timedelta(milliseconds=1),
    ):
        clock.at = at
        assert call(isolated, "v1/news")["items"] == []
        with pytest.raises(ApiError) as denied:
            call(isolated, f"v1/news/{eid}")
        assert denied.value.status == 404
        assert call(isolated, "admin/desk")["articles"] == []

    for at in (OWNER_EXTENSION_STOP, OWNER_EXTENSION_STOP + timedelta(milliseconds=1)):
        clock.at = at
        for path in ("v1/news", f"v1/news/{eid}", "admin/desk"):
            with pytest.raises(ApiError):
                call(isolated, path)


def test_retention_until_boundary(isolated, monkeypatch):
    ctx = _setup_published_window(
        isolated,
        monkeypatch,
        articles=[
            ("1" * 64, dict(with_question=False, title="通常の記事")),
            ("2" * 64, dict(with_question=False, title="保存上限記事")),
        ],
    )
    store, clock = ctx["store"], ctx["clock"]
    kept, short = ctx["rows"]
    end = datetime(2026, 12, 30, 12, 0, tzinfo=JST)
    short["retention_until"] = int(end.timestamp())
    _set_raw_news(ctx, short)
    _set_virtual_now(store, minute(DUE_DAY, 7, 5))

    clock.at = end - timedelta(milliseconds=1)
    assert {i["entry_id"] for i in call(isolated, "v1/news")["items"]} == {kept["sk"], short["sk"]}
    assert call(isolated, f"v1/news/{short['sk']}")["kind"] == "article"
    for at in (end, end + timedelta(milliseconds=1)):
        clock.at = at
        assert [i["entry_id"] for i in call(isolated, "v1/news")["items"]] == [kept["sk"]]
        with pytest.raises(ApiError):
            call(isolated, f"v1/news/{short['sk']}")


@pytest.mark.parametrize("now", [OWNER_STOP - timedelta(hours=1), OWNER_STOP])
def test_damaged_published_row_is_hidden_without_breaking_the_list(isolated, monkeypatch, now):
    ctx = _setup_published_window(
        isolated,
        monkeypatch,
        articles=[("a" * 64, dict(with_question=False)), ("b" * 64, dict(with_question=False))],
    )
    store, clock = ctx["store"], ctx["clock"]
    good, bad = ctx["rows"]
    _set_virtual_now(store, minute(DUE_DAY, 7, 5))
    clock.at = now
    visible = [good["sk"]] if now < OWNER_STOP else []
    for damage in (
        lambda r: r["evidence"].pop("facts"),
        lambda r: r["evidence"].update(facts=["残存"]),
        lambda r: r.pop("retired_hash"),
        lambda r: r.update(retired_hash="0" * 64),
    ):
        row = copy.deepcopy(bad)
        damage(row)
        _set_raw_news(ctx, row)
        assert [i["entry_id"] for i in call(isolated, "v1/news")["items"]] == visible
        with pytest.raises(ApiError) as denied:
            call(isolated, f"v1/news/{row['sk']}")
        assert denied.value.status == 404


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
    _set_virtual_now(ctx["store"], minute(DUE_DAY, 7, 5))
    ctx["clock"].at = datetime(2026, 12, 30, 23, 59, tzinfo=JST)
    assert len(call(isolated, "v1/news")["items"]) == 1
    # The rule ended on 2026-12-30, before the session's own stop.
    ctx["clock"].at = datetime(2026, 12, 31, 0, 0, tzinfo=JST)
    assert call(isolated, "v1/news")["items"] == []


def test_source_stop_rejected_immediately(isolated, monkeypatch):
    ctx2 = _setup_published_window(isolated, monkeypatch, rule_until="2026-12-31")
    store2, clock2, row2 = ctx2["store"], ctx2["clock"], ctx2["rows"][0]
    _set_virtual_now(store2, minute(DUE_DAY, 7, 5))
    clock2.at = OWNER_STOP - timedelta(hours=1)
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

    # OWNER_SUB mismatch denies access.
    monkeypatch.setenv("OWNER_SUB", "someone-else")
    with pytest.raises(ApiError):
        call(isolated, "v1/news")
    monkeypatch.setenv("OWNER_SUB", "owner")


def test_writes_approvals_republish_and_answers_refused_after_old_stop(isolated, monkeypatch):
    ctx = _setup_published_window(isolated, monkeypatch)
    store, clock, row = ctx["store"], ctx["clock"], ctx["rows"][0]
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

    # After OWNER_STOP the article is gone, and no new operation is issued.
    clock.at = OWNER_STOP + timedelta(seconds=5)
    with pytest.raises(ApiError) as hidden:
        call(isolated, f"v1/news/{row['sk']}")
    assert hidden.value.status == 404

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

    # Admin editorial write actions (approve, approve_question, rewrite) are refused via Desk._usable.
    # Note: hide remains available for withdrawing an article after OWNER_STOP.
    assert not desk._usable(row)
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
    for r in ctx["rows"]:
        r["listed"] = DUE_DAY.isoformat()
        r["published_revision"] = 1
        r["seal"] = article_seal(r)
        _set_raw_news(ctx, r)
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
    store, clock, row = ctx["store"], ctx["clock"], ctx["rows"][0]
    _set_virtual_now(store, minute(DUE_DAY, 7, 5))

    # Issue a valid OP receipt before OWNER_STOP.
    clock.at = OWNER_STOP - timedelta(seconds=30)
    det_before = call(isolated, f"v1/news/{row['sk']}")
    op = det_before["operation"]
    question = det_before["question"]
    op_sk = digest(encoded(["owner", op["operation_id"]]))
    scoped_pre, _, _ = shared_run.session(manual.current(store, clock, "owner"))
    op_count_before = len(list(scoped_pre.query("OP", "")))

    # The request starts while the article is live. The wall clock reaches OWNER_STOP
    # before the article is read.
    original = Desk.detail

    def cross(self, id):
        clock.at = OWNER_STOP
        return original(self, id)

    monkeypatch.setattr(Desk, "detail", cross)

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
