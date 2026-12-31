"""The real daily queue, publication slots and viewer, using only fictional stories."""

from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from moto import mock_aws
from test_daily_pages import sample

from pjt03.common.clock import JST, FixtureClock, millis
from pjt03.common.config import LOCAL_ENDPOINT
from pjt03.daily.demo import build, demo_store
from pjt03.daily.desk import Desk
from pjt03.daily.policy import Permit
from pjt03.editorial.selection import Hold

MORNING = datetime(2027, 2, 8, 7, tzinfo=JST)
CUTOFF = MORNING - timedelta(minutes=15)
DAY = MORNING.date()


@pytest.fixture
def desk():
    with mock_aws():
        store = demo_store()
        try:
            permit = Permit("demo", "demo-grant", millis(MORNING + timedelta(days=3)), frozenset())
            yield Desk(store, FixtureClock(CUTOFF - timedelta(seconds=1)), permit)
        finally:
            store.client.close()


def night(desk, day=DAY, state="DONE"):
    desk.store.commit(dict(pk="NIGHT", sk=day.isoformat(), state=state, grant=desk.permit.grant))


def queue(
    desk,
    key,
    *,
    age=24,
    strength="強",
    body=None,
    claim_text=None,
    deadline=None,
    source_ids=None,
    url=None,
    question_issue=None,
):
    item = sample()
    lead = SimpleNamespace(
        title=item["original_title"],
        source=SimpleNamespace(source_id="fixture"),
        announcement=SimpleNamespace(issuer=item["source"]),
        published_at=millis(MORNING - timedelta(hours=age)),
        facts=item["facts"],
        url=url or "https://example.org/" + key,
        version="sample-v1",
    )
    record = dict(
        status="DRAFT",
        event_id=key,
        article={k: item[k] for k in ("title", "summary", "explanation", "focus", "discussion")},
        selection=dict(
            primary=4,
            related=[5],
            topic="K04",
            relation="更新" if deadline else "実践",
            strength=strength,
            reason=item["why"],
            deadline=millis(deadline) if deadline else None,
        ),
        proof=dict(reference="authored", claims=item["claims"]),
        question=item["question"],
    )
    if question_issue:
        record.pop("question")
        record["question_issue"] = question_issue
    if claim_text:
        record["proof"]["claims"][0]["text"] = claim_text
    record["article"].update(body or {})
    event = SimpleNamespace(event_id=key, lead=lead)
    assert desk.enqueue(DAY, event, record, source_ids=source_ids)
    assert not desk.enqueue(DAY, event, record, source_ids=source_ids)


def _check_demo(store):
    desk, results = build(store)
    assert [x["published"] for x in results] == [3, 1]
    assert all(x["replayed_without_duplicate"] for x in results)
    first, second = [x["day"] for x in results]
    restored = Desk(store, desk.clock, desk.permit)
    issue = restored.publish()
    assert issue == store.get("ISSUE", second) and issue["revision"] == 1
    rows, _ = restored.listing()
    assert [i["date"] for i in rows] == [second, first, first, first]
    assert [i["id"] for i in rows] == issue["ids"] + store.get("ISSUE", first)["ids"]
    assert len({i["id"] for i in rows}) == 4
    for row in rows:
        length = sum(len(row[key]) for key in ("summary", "detail", "example", "significance"))
        assert 450 <= length <= 600, (row["url"], length)
    assert restored.listing(since=first, through=first)[0] == rows[1:]
    first_day = rows[1]
    assert first_day["question"] and first_day["related"]
    assert restored.listing(first_day["title"], str(first_day["related"][0]), first, first)[0] == [
        first_day
    ]
    assert restored.listing(first_day["summary"], str(first_day["primary"]), first, second)[0] == [
        first_day
    ]
    assert restored.listing(first_day["title"], since=second)[0] == []
    assert restored.detail(first_day["id"]) == first_day
    assert "facts" not in first_day
    return restored, first_day


def test_reboot_replay_past_search_answer_and_withdrawal(desk):
    restored, item = _check_demo(desk.store)
    key, version = item["id"], item["version"]
    choice, reason = item["question"]["answer"]
    returned, result = restored.answer(key, version, choice, reason)
    assert returned == item
    assert (result.choice, result.reason) == (choice, reason)
    assert result.grade.correct
    assert not restored.answer(key, version, (choice + 1) % 3, reason)[1].grade.correct
    with pytest.raises(Hold):
        restored.answer(key, version, 3, reason)
    with pytest.raises(Hold):
        restored.answer(key, version - 1, choice, reason)
    with pytest.raises(Hold):
        restored.decide(key, version - 1, "hide", "別の版")
    restored.decide(key, version, "hide", "訂正のため")
    with pytest.raises(Hold):
        restored.detail(key)
    with pytest.raises(Hold):
        restored.answer(key, version, choice, reason)
    assert restored.listing(item["title"])[0] == []
    assert len(restored.listing()[0]) == 3
    assert desk.store.get("DECISION#" + key, f"V#{version}")["reason"] == "訂正のため"


def test_local_reboot_replay_and_search(request):
    if not request.config.getoption("--dynamodb-local"):
        pytest.skip("requires DynamoDB Local")
    store = demo_store(LOCAL_ENDPOINT)
    try:
        _check_demo(store)
    finally:
        store.client.delete_table(TableName=store.table)
        store.client.close()


def test_cutoff_with_delayed_recovery_and_question_approval(desk):
    night(desk)
    for key in ("before", "exact", "late"):
        queue(desk, key)
    desk.decide(
        "before", 1, "approve", "記事のみ", confirmed=True, confirmed_article_format="legacy"
    )
    desk.clock.at = CUTOFF
    desk.decide(
        "exact", 1, "approve_both", "設問も確認", confirmed=True, confirmed_article_format="legacy"
    )
    desk.clock.advance(1)
    desk.decide("late", 1, "approve", "締切後", confirmed=True, confirmed_article_format="legacy")
    with pytest.raises(Hold, match="TOO_EARLY"):
        desk.publish()
    desk.clock.at = MORNING + timedelta(minutes=5)
    issue = desk.publish()
    assert issue["ids"] == ["before", "exact"] and issue["pending"] == 1
    assert desk.detail("before")["question"] is None
    assert desk.detail("exact")["question"]
    with pytest.raises(Hold):
        desk.answer("before", 3, 0, 1)
    desk.clock.advance(300)
    assert desk.publish() == issue
    night(desk, DAY + timedelta(days=1))
    desk.clock.at = MORNING + timedelta(days=1)
    assert desk.publish()["ids"] == ["late"]


def test_rank_three_slots_and_carry_to_next_issue(desk):
    night(desk)
    for key, age in (("middle", 20), ("old", 24), ("new", 15), ("weak", 14)):
        queue(desk, key, age=age, strength="中" if key == "weak" else "強")
        desk.decide(
            key, 1, "approve", "確認済み", confirmed=True, confirmed_article_format="legacy"
        )
    desk.clock.at = MORNING
    issue = desk.publish()
    assert issue["ids"] == ["new", "middle", "old"] and issue["carry"] == 1
    night(desk, DAY + timedelta(days=1))
    desk.clock.advance(86400)
    assert desk.publish()["ids"] == ["weak"]
    assert [x["id"] for x in desk.listing()[0]] == ["weak", "new", "middle", "old"]


def test_freshness_at_publication_and_seal_before_and_after(desk):
    night(desk)
    for key, age in (("edge", 72), ("stale", 72 + 1 / 3600), ("changed", 17)):
        queue(desk, key, age=age)
        desk.decide(
            key, 1, "approve_both", "確認済み", confirmed=True, confirmed_article_format="legacy"
        )
    row = desk.store.get("NEWS", "changed")
    row["item"]["title"] = "承認後に書き換え"
    desk.store.commit(row)
    desk.clock.at = MORNING
    issue = desk.publish()
    assert issue["ids"] == ["edge"] and issue["stale"] == 1
    row = desk.store.get("NEWS", "edge")
    row["evidence"]["facts"] = ["公開後に根拠を変更"]
    desk.store.commit(row)
    assert desk.listing()[0] == []
    with pytest.raises(Hold):
        desk.detail("edge")


def test_changed_grant_and_expiration_block_publication_and_reading(desk):
    night(desk)
    queue(desk, "article")
    desk.decide(
        "article", 1, "approve_both", "確認済み", confirmed=True, confirmed_article_format="legacy"
    )
    desk.clock.at = MORNING
    desk.publish()
    version = desk.detail("article")["version"]
    replaced = Desk(desk.store, desk.clock, replace(desk.permit, grant="new-grant"))
    assert not replaced.admin() and not replaced.listing()[0]
    with pytest.raises(Hold):
        replaced.publish()
    with pytest.raises(Hold):
        replaced.answer("article", version, 0, 1)
    desk.clock.advance(3 * 86400)
    for fn in (desk.listing, desk.publish, desk.admin, lambda: desk.detail("article")):
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            fn()


def test_no_news_is_distinct_from_pending_and_failed_even_without_visible_records(desk):
    assert "更新待ち" in desk.listing()[1]
    day = DAY
    for state, expected in (("DONE", "新着なし"), ("FAILED", "未完了"), ("DONE", "見送り")):
        if expected == "見送り":
            queue(desk, "pending", age=13)
        night(desk, day, state)
        desk.clock.at = datetime(day.year, day.month, day.day, 7, tzinfo=JST)
        issue = desk.publish()
        assert issue["ids"] == [] and issue["partial"] == (state == "FAILED")
        assert expected in desk.listing()[1]
        day += timedelta(days=1)


def test_partial_failure_and_pending_review_preserve_previous_issue(desk):
    night(desk)
    queue(desk, "past", age=16)
    desk.decide("past", 1, "approve", "確認済み", confirmed=True, confirmed_article_format="legacy")
    desk.clock.at = MORNING
    assert desk.publish()["ids"] == ["past"]
    queue(desk, "pending", age=15)
    queue(desk, "rejected")
    desk.decide("rejected", 1, "reject", "根拠不足")
    with pytest.raises(Hold):
        desk.decide(
            "rejected", 2, "approve", "却下済み", confirmed=True, confirmed_article_format="legacy"
        )
    night(desk, DAY + timedelta(days=1), "FAILED")
    desk.clock.advance(86400)
    issue = desk.publish()
    assert issue["pending"] == 1 and issue["partial"] and not issue["ids"]
    archive, status = desk.listing()
    assert [i["id"] for i in archive] == ["past"] and "新着なし" not in status


def test_flagged_claim_needs_operator_acknowledgement(desk):
    from pjt03.daily.pages import admin

    queue(desk, "flag", claim_text="どの条件でも旧方式を上回る。")
    view = desk.admin()[0]
    assert "比較条件" in admin([view], "token")
    with pytest.raises(Hold):
        desk.decide("flag", view["version"], "approve", "未確認")
    desk.decide(
        "flag",
        view["version"],
        "approve",
        "出典と比較条件を確認",
        confirmed=True,
        confirmed_article_format="legacy",
    )
    assert desk.admin()[0]["state"] == "APPROVED"


@pytest.mark.parametrize("delay", [0, 5, 10])
@pytest.mark.parametrize("offset, first", [(0, True), (5, False)])
def test_rank_uses_scheduled_morning_on_first_success(desk, delay, offset, first):
    night(desk)
    for key, age in zip("abcd", [15, 16, 17, 18], strict=True):
        due = MORNING + timedelta(days=7, minutes=offset) if key == "d" else None
        queue(desk, key, age=age, deadline=due)
        desk.decide(
            key, 1, "approve", "確認済み", confirmed=True, confirmed_article_format="legacy"
        )
    desk.clock.at = MORNING + timedelta(minutes=delay)
    expected = ["d", "a", "b"] if first else ["a", "b", "c"]
    assert desk.publish()["ids"] == expected
    # Once committed, the issue must replay without another selection.
    desk.clock.advance(60)
    assert desk.publish()["ids"] == expected


def test_late_wake_rechecks_actual_expiry(desk):
    night(desk)
    queue(desk, "expired", deadline=MORNING + timedelta(minutes=5))
    desk.decide(
        "expired", 1, "approve", "確認済み", confirmed=True, confirmed_article_format="legacy"
    )
    desk.clock.at = MORNING + timedelta(minutes=5)
    issue = desk.publish()
    assert issue["ids"] == [] and issue["stale"] == 1


@pytest.mark.parametrize("delay_at", ["query", "prepare"])
def test_expiry_during_publication_reselects_without_leaking_stale_writes(
    desk, monkeypatch, delay_at
):
    from pjt03.daily import desk as module

    night(desk)
    for key, age in [("soon", 12), ("old", 72), ("a", 15), ("b", 16), ("c", 17)]:
        deadline = MORNING + timedelta(seconds=1) if key == "soon" else None
        queue(desk, key, age=age, deadline=deadline)
        desk.decide(
            key, 1, "approve", "確認済み", confirmed=True, confirmed_article_format="legacy"
        )
    desk.clock.at = MORNING
    original_query = desk.store.query
    prepare = module.prepare_issue

    def delayed_query(pk, prefix):
        yield from original_query(pk, prefix)
        if pk == "NEWS":
            desk.clock.advance(2)

    def delayed_prepare(*args, **kwargs):
        result = prepare(*args, **kwargs)
        if desk.now() == MORNING:
            desk.clock.advance(2)
        return result

    if delay_at == "query":
        monkeypatch.setattr(desk.store, "query", delayed_query)
    else:
        monkeypatch.setattr(module, "prepare_issue", delayed_prepare)
    issue = desk.publish()
    assert issue["ids"] == ["a", "b", "c"]
    assert (issue["stale"], issue["carry"], issue["at"]) == (2, 0, millis(MORNING) + 2000)
    for key in ("soon", "old"):
        assert desk.store.get("NEWS", key)["state"] == "APPROVED"
    assert desk.publish() == issue


@pytest.mark.parametrize(
    ("expire_fourth", "expire_pending", "counts"),
    [(True, False, (0, 1, 1)), (False, True, (1, 0, 1)), (True, True, (0, 0, 2))],
)
def test_unselected_and_pending_expire_before_issue_commit(
    desk, monkeypatch, expire_fourth, expire_pending, counts
):
    from pjt03.daily import desk as module

    night(desk)
    for key in "abc":
        queue(desk, key)
        desk.decide(
            key, 1, "approve", "確認済み", confirmed=True, confirmed_article_format="legacy"
        )
    queue(
        desk,
        "fourth",
        strength="中",
        deadline=MORNING + timedelta(seconds=1) if expire_fourth else None,
    )
    desk.decide(
        "fourth", 1, "approve", "確認済み", confirmed=True, confirmed_article_format="legacy"
    )
    queue(desk, "pending", age=72 if expire_pending else 24)
    desk.clock.at = MORNING
    prepare = module.prepare_issue

    def delayed(*args, **kwargs):
        result = prepare(*args, **kwargs)
        if desk.now() == MORNING:
            assert (result[0]["carry"], result[0]["pending"]) == (1, 1)
            desk.clock.advance(2)
        return result

    monkeypatch.setattr(module, "prepare_issue", delayed)
    issue = desk.publish()
    assert issue["ids"] == ["a", "b", "c"]
    assert (issue["carry"], issue["pending"], issue["stale"]) == counts
    assert issue["at"] == millis(MORNING) + 2000
    assert not any(key.startswith("_") for key in desk.store.get("ISSUE", DAY.isoformat()))


def test_archive_preserves_daily_history_but_blocks_direct_access_and_actions(desk):
    restored, item = _check_demo(desk.store)
    key = item["id"]
    row = restored.store.get("NEWS", key)
    issue = restored.store.get("ISSUE", row["due"])
    row["archived_at"] = millis(restored.now())
    restored.store.commit(row)
    assert restored.store.get("NEWS", key)["state"] == "PUBLISHED"
    assert restored.store.get("ISSUE", row["due"]) == issue
    assert key not in {r["id"] for r in restored.admin()}
    assert key not in {r["id"] for r in restored.listing()[0]}
    with pytest.raises(Hold):
        restored.detail(key)
    with pytest.raises(Hold):
        restored.answer(key, item["version"], 0, 0)
    with pytest.raises(Hold):
        restored.decide(key, row["revision"], "hide", "退避後の操作")


def test_archived_pending_item_cannot_be_approved_or_edited(desk):
    from pjt03.daily.revision import edit

    queue(desk, "archived")
    row = desk.store.get("NEWS", "archived")
    row["archived_at"] = millis(desk.now())
    desk.store.commit(row)
    assert not desk.admin()
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        desk.decide(
            "archived",
            row["revision"],
            "approve",
            "退避済み",
            confirmed=True,
            confirmed_article_format="legacy",
        )
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        edit(desk, "archived", row["revision"], "replace", {}, "退避済み")


def test_admin_article_provenance_fields_and_reader_no_leak(desk):
    night(desk)
    queue(desk, "new_item", source_ids=["arxiv", "web_search.ja"])
    queue(desk, "http_item", url="http://example.org/insecure")
    stored = desk.store.get("NEWS", "new_item")
    assert stored["discovery_source_ids"] == ["arxiv", "web_search.ja"]
    assert "lead_facts_binding" in stored
    assert "discovery_source_ids" not in stored["item"]
    assert "discovery_source_ids" not in stored["evidence"]
    assert "lead_facts_binding" not in stored["item"]
    assert "lead_facts_binding" not in stored["evidence"]
    assert "discovery_source_ids" not in desk.store.get("NEWS", "http_item")

    views = {v["id"]: v for v in desk.admin()}
    new_view = views["new_item"]
    assert new_view["discovery_source_ids"] == ["arxiv", "web_search.ja"]
    assert new_view["evidence_sources"] == [
        {
            "display_name": new_view["source"],
            "url": new_view["url"],
            "fact_indices": list(range(len(new_view["facts"]))),
        }
    ]
    http_view = views["http_item"]
    assert http_view["discovery_source_ids"] is None
    assert http_view["evidence_sources"] == [
        {
            "display_name": http_view["source"],
            "url": None,
            "fact_indices": list(range(len(http_view["facts"]))),
        }
    ]

    desk.decide(
        "new_item",
        new_view["version"],
        "approve",
        "確認済み",
        confirmed=True,
        confirmed_article_format="legacy",
    )
    desk.clock.at = MORNING
    desk.publish()
    for reader_view in (desk.detail("new_item"), *desk.listing()[0]):
        assert "discovery_source_ids" not in reader_view
        assert "evidence_sources" not in reader_view
        assert "lead_facts_binding" not in reader_view


def test_legacy_and_modified_article_provenance_defaults_to_none(desk):
    queue(desk, "legacy")
    row = desk.store.get("NEWS", "legacy")
    row.pop("lead_facts_binding")
    desk.store.commit(row)

    queue(desk, "stale_facts", source_ids=["arxiv"])
    row = desk.store.get("NEWS", "stale_facts")
    row["evidence"]["facts"] = ["差し替えた根拠"]
    desk.store.commit(row)

    queue(desk, "stale_url", source_ids=["arxiv"])
    row = desk.store.get("NEWS", "stale_url")
    row["item"]["url"] = "https://example.org/changed"
    desk.store.commit(row)

    queue(desk, "bad_ids", source_ids=["arxiv"])
    row = desk.store.get("NEWS", "bad_ids")
    row["discovery_source_ids"] = "not-a-list"
    desk.store.commit(row)

    views = {v["id"]: v for v in desk.admin()}
    assert views["legacy"]["discovery_source_ids"] is None
    assert views["legacy"]["evidence_sources"] is None
    assert views["stale_facts"]["discovery_source_ids"] == ["arxiv"]
    assert views["stale_facts"]["evidence_sources"] is None
    assert views["stale_url"]["discovery_source_ids"] == ["arxiv"]
    assert views["stale_url"]["evidence_sources"] is None
    assert views["bad_ids"]["discovery_source_ids"] is None
    assert views["bad_ids"]["evidence_sources"] is not None


def test_expired_article_redacts_provenance_fields(desk, monkeypatch):
    from pjt03.daily.retention import redact_evidence

    queue(desk, "exp_flag", source_ids=["arxiv"])
    row = desk.store.get("NEWS", "exp_flag")
    row["expired"] = True
    desk.store.commit(row)

    queue(desk, "redacted", source_ids=["arxiv"])
    row = desk.store.get("NEWS", "redacted")
    redact_evidence(row)
    assert "lead_facts_binding" not in row and "discovery_source_ids" not in row
    desk.store.commit(row)

    views = {v["id"]: v for v in desk.admin()}
    for key in ("exp_flag", "redacted"):
        assert views[key]["discovery_source_ids"] is None
        assert views[key]["evidence_sources"] is None

    queue(desk, "window_end", source_ids=["arxiv"])
    row = desk.store.get("NEWS", "window_end")
    row["review_until"] = millis(desk.now()) // 1000 + 1
    desk.store.commit(row)
    desk.store.commit(dict(pk="SETUP", sk="READY", grant=desk.permit.grant, purpose="daily"))
    monkeypatch.setattr(desk, "permit", replace(desk.permit, purpose="daily"))
    monkeypatch.setattr(Permit, "check", lambda self, *args, **kwargs: None)
    before = {v["id"]: v for v in desk.admin()}["window_end"]
    assert before["discovery_source_ids"] == ["arxiv"]
    assert before["evidence_sources"] == [
        {
            "display_name": before["source"],
            "url": before["url"],
            "fact_indices": list(range(len(before["facts"]))),
        }
    ]
    desk.clock.advance(1)
    after = {v["id"]: v for v in desk.admin()}["window_end"]
    assert after["facts"] == []
    assert after["original_title"] == "審査期限終了"
    assert after["discovery_source_ids"] is None
    assert after["evidence_sources"] is None
