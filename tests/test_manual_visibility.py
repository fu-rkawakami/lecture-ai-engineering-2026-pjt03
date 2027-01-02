"""A published text closes at its own end, and the run goes on."""

import copy
from datetime import date, datetime, timedelta

import pytest
from manual_case import add_to_issue, begin, current
from test_early_operations import isolated as isolated
from test_operations import call
from test_operations import env as env

from pjt03.adapters.dynamo import pack
from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.approval import article_seal
from pjt03.daily.desk import Desk, minute
from pjt03.daily.retention import redact_evidence
from pjt03.operations import feed_rules, shared_run
from pjt03.reader.contract import ApiError

NOW = datetime(2027, 2, 1, 10, tzinfo=JST)
END = datetime(2027, 2, 20, 12, tzinfo=JST)  # When the rights to the sample text end.
DUE_DAY = date(2026, 12, 19)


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


def _put_raw(store, pk: str, sk: str, data: dict) -> None:
    store.client.put_item(TableName=store.table, Item=pack(dict(data, pk=pk, sk=sk)))


def _build_release_article(
    event_id: str,
    *,
    grant: str,
    plan: dict,
    with_question: bool = True,
    state: str = "APPROVED",
    title: str = "テスト製品の機能更新",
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
        until=millis(END),
        routes=["official"],
        announcement_key=digest(encoded(["ann", event_id])),
    )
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
        source_version="v1",
    )
    row = dict(
        pk="NEWS",
        sk=event_id,
        release=dict(rights=rights, version="v1"),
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


def _setup_published_window(isolated, monkeypatch, *, articles=None, rule_until="2027-02-28"):
    """Publish synthetic release articles in a manual run, with their rights and one feed rule."""
    base, clock = isolated
    clock.at = NOW
    rows = []

    def approve(setup):
        plan, grant = setup["discovery_plan"], setup["grant"]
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
            registered_at=millis(NOW),
        )
        rule_id = feed_rules._key(rule)
        for event_id, options in articles or [("a" * 64, {})]:
            row = _build_release_article(event_id, grant=grant, plan=plan, **options)
            row["release"]["rights"]["rule_id"] = rule_id
            row["seal"] = article_seal(row)
            rows.append(row)
        rights = [row["release"]["rights"] for row in rows]
        setup.update(
            feed_rules={rule_id: rule},
            release_grants={r["approval"]: digest(encoded(r)) for r in rights},
        )

    run = begin(isolated, monkeypatch, day=DUE_DAY, setup=approve)
    store, _, permit = shared_run.session(run)
    setup = store.get("SETUP", "READY")
    grants = {r["release"]["rights"]["approval"]: r["release"]["rights"] for r in rows}
    setup.update(
        primary_approvals=list(grants),
        release_grants={key: digest(encoded(r)) for key, r in grants.items()},
    )
    store.commit(setup)
    night = dict(pk="NIGHT", sk=str(DUE_DAY), grant=permit.grant, state="DONE")
    store.commit(night, *rows)
    shared_run.move(run, minute(DUE_DAY, 7, 5))
    store, sim, permit = shared_run.session(current(isolated))
    Desk(store, sim, permit).publish()
    ctx = dict(base=base, store=store, clock=clock, rows=[store.get("NEWS", r["sk"]) for r in rows])
    for row in ctx["rows"]:  # As the daily clean-up leaves it.
        seal = row["seal"]
        redact_evidence(row)
        assert article_seal(row) == seal
        _set_raw_news(ctx, row)
    return ctx


def _set_raw_news(ctx: dict, row: dict) -> None:
    end = int((END + timedelta(days=5)).timestamp())
    _put_raw(ctx["store"], ctx["store"].partition("NEWS"), row["sk"], dict(row, expires_at=end))


def test_text_closes_at_its_end_and_the_run_stays_open(isolated, monkeypatch):
    ctx = _setup_published_window(isolated, monkeypatch)
    _store, clock, row = ctx["store"], ctx["clock"], ctx["rows"][0]
    eid = row["sk"]

    clock.at = END - timedelta(milliseconds=1)
    listed = call(isolated, "v1/news")
    detail = call(isolated, f"v1/news/{eid}")
    assert [i["entry_id"] for i in listed["items"]] == [eid]
    assert detail["article"]["entry_id"] == eid
    quiz = _sample_question()
    assert set(detail["question"]["challenge"]["choices"]) == set(quiz["choices"])
    for hidden in (quiz["rationale"], *quiz["conditions"], row["item"]["explanation"]):
        assert hidden not in str([listed, detail])
    assert [a["id"] for a in call(isolated, "admin/desk")["articles"]] == [eid]

    for at in (END, END + timedelta(milliseconds=1), END + timedelta(days=60)):
        clock.at = at
        assert call(isolated, "v1/news")["items"] == []
        with pytest.raises(ApiError) as denied:
            call(isolated, f"v1/news/{eid}")
        assert denied.value.status == 404
        assert call(isolated, "admin/desk")["articles"] == []
    assert call(isolated, "v1/session")["paused"] is False


def test_retention_until_boundary(isolated, monkeypatch):
    ctx = _setup_published_window(
        isolated,
        monkeypatch,
        articles=[
            ("1" * 64, dict(with_question=False, title="通常の記事")),
            ("2" * 64, dict(with_question=False, title="保存上限記事")),
        ],
    )
    _store, clock = ctx["store"], ctx["clock"]
    kept, short = ctx["rows"]
    end = datetime(2027, 2, 10, 12, tzinfo=JST)
    short["retention_until"] = int(end.timestamp())
    _set_raw_news(ctx, short)

    clock.at = end - timedelta(milliseconds=1)
    assert {i["entry_id"] for i in call(isolated, "v1/news")["items"]} == {kept["sk"], short["sk"]}
    assert call(isolated, f"v1/news/{short['sk']}")["kind"] == "article"
    for at in (end, end + timedelta(milliseconds=1)):
        clock.at = at
        assert [i["entry_id"] for i in call(isolated, "v1/news")["items"]] == [kept["sk"]]
        with pytest.raises(ApiError):
            call(isolated, f"v1/news/{short['sk']}")


@pytest.mark.parametrize("now", [END - timedelta(hours=1), END])
def test_damaged_published_row_is_hidden_without_breaking_the_list(isolated, monkeypatch, now):
    ctx = _setup_published_window(
        isolated,
        monkeypatch,
        articles=[("a" * 64, dict(with_question=False)), ("b" * 64, dict(with_question=False))],
    )
    _store, clock = ctx["store"], ctx["clock"]
    good, bad = ctx["rows"]
    clock.at = now
    visible = [good["sk"]] if now < END else []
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


def test_paper_lasts_as_long_as_its_row(isolated, monkeypatch):
    ctx = _setup_published_window(isolated, monkeypatch)
    store, clock, row = ctx["store"], ctx["clock"], ctx["rows"][0]
    paper = copy.deepcopy(row)
    paper["sk"] = "e" * 64
    paper["item"]["id"] = paper["sk"]
    paper["rank"] = 2
    paper.pop("release", None)
    end = END + timedelta(days=5)  # No rights apply, only the end of the row.
    paper["retention_until"] = int(end.timestamp())
    paper["seal"] = article_seal(paper)
    _set_raw_news(ctx, paper)
    add_to_issue(store, paper)

    clock.at = end - timedelta(milliseconds=1)
    assert paper["sk"] in {i["entry_id"] for i in call(isolated, "v1/news")["items"]}
    assert call(isolated, f"v1/news/{paper['sk']}")["article"]["entry_id"] == paper["sk"]

    clock.at = end
    assert paper["sk"] not in {i["entry_id"] for i in call(isolated, "v1/news")["items"]}
    with pytest.raises(ApiError):
        call(isolated, f"v1/news/{paper['sk']}")
    assert paper["sk"] not in {a["id"] for a in call(isolated, "admin/desk")["articles"]}


def test_rule_end_before_the_rights_wins(isolated, monkeypatch):
    ctx = _setup_published_window(isolated, monkeypatch, rule_until="2027-02-10")
    ctx["clock"].at = datetime(2027, 2, 10, 23, 59, tzinfo=JST)
    assert len(call(isolated, "v1/news")["items"]) == 1
    ctx["clock"].at = datetime(2027, 2, 11, tzinfo=JST)
    assert call(isolated, "v1/news")["items"] == []


def test_source_stop_rejected_immediately(isolated, monkeypatch):
    ctx2 = _setup_published_window(isolated, monkeypatch)
    store2, clock2, row2 = ctx2["store"], ctx2["clock"], ctx2["rows"][0]
    clock2.at = END - timedelta(hours=1)
    assert len(call(isolated, "v1/news")["items"]) == 1

    # Deleting release_grant from SETUP/READY immediately denies access.
    sim_setup_item = store2.client.get_item(
        TableName=store2.table,
        Key=pack(dict(pk=store2.partition("SETUP"), sk="READY")),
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


def test_writes_and_answers_are_refused_after_the_end(isolated, monkeypatch):
    ctx = _setup_published_window(isolated, monkeypatch)
    store, clock, row = ctx["store"], ctx["clock"], ctx["rows"][0]

    # Issue an OP receipt just BEFORE END while exercise is still valid.
    clock.at = END - timedelta(seconds=30)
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
        assert saved["expires_at"] == int(END.timestamp())

    # After END the article is gone, and no new operation is issued.
    clock.at = END + timedelta(seconds=5)
    with pytest.raises(ApiError) as hidden:
        call(isolated, f"v1/news/{row['sk']}")
    assert hidden.value.status == 404

    assert not call(isolated, "admin/desk")["interests"]["articles"]
    for body in (None, dict(entry_version=version, interested=True)):
        with pytest.raises(ApiError) as denied:
            call(isolated, interest, body, query="" if body else "entry_version=" + version)
        assert denied.value.status == 404

    # Answering via Desk.answer or POST /api/v1/practice/{id}/answers MUST be refused.
    scoped, sim, permit = shared_run.session(current(isolated))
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
    # Note: hide remains available for withdrawing an article after END.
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


def test_scheduled_publish_still_raises_on_a_damaged_row(isolated, monkeypatch):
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


def test_end_reached_during_a_request_blocks_operation_and_answer(isolated, monkeypatch):
    ctx = _setup_published_window(isolated, monkeypatch)
    _store, clock, row = ctx["store"], ctx["clock"], ctx["rows"][0]

    # Issue a valid OP receipt before END.
    clock.at = END - timedelta(seconds=30)
    det_before = call(isolated, f"v1/news/{row['sk']}")
    op = det_before["operation"]
    question = det_before["question"]
    op_sk = digest(encoded(["owner", op["operation_id"]]))
    scoped_pre, _, _ = shared_run.session(current(isolated))
    (issued,) = scoped_pre.query("OP", "")
    assert issued["sk"] == op_sk and "used" not in issued

    def unchanged():
        # The receipt ends with its article, so it is read a moment before.
        clock.at = END - timedelta(milliseconds=1)
        assert list(scoped_pre.query("OP", "")) == [issued]
        clock.at = END
        assert not list(scoped_pre.query("OP", "")) and not scoped_pre.get("OP", op_sk)

    # The request starts while the article is live. The wall clock reaches END
    # before the article is read.
    original = Desk.publication  # Desk.detail reads through it too.

    def cross(self, id):
        clock.at = END
        return original(self, id)

    monkeypatch.setattr(Desk, "publication", cross)

    # GET must fail with 404 UNAVAILABLE and issue NO new OP.
    clock.at = END - timedelta(milliseconds=1)
    with pytest.raises(ApiError) as get_exc:
        call(isolated, f"v1/news/{row['sk']}")
    assert get_exc.value.status == 404
    assert get_exc.value.code == "UNAVAILABLE"
    unchanged()

    # POST answer must fail with 404 UNAVAILABLE and leave OP.used unset.
    clock.at = END - timedelta(milliseconds=1)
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
    unchanged()
