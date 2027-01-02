"""The same approval and revocation gates apply to both daily readers."""

from datetime import timedelta

import pytest
from test_daily_desk import MORNING, night, queue
from test_daily_desk import desk as desk

from pjt03.common.clock import FixtureClock
from pjt03.common.config import Hold
from pjt03.daily.policy import Permit
from pjt03.reader.contract import ApiError
from pjt03.reader.daily import DailyShelf
from pjt03.reader.service import Reader, Role


def _api(desk):
    return Reader(DailyShelf(desk), FixtureClock(MORNING), lambda: Role.READER)


def test_reader_only_returns_approved_content_and_checks_again_at_submission(desk):
    api = _api(desk)
    for key in ("approved", "article", "waiting"):
        queue(desk, key)
    night(desk)
    desk.decide(
        "approved", 1, "approve_both", "確認", confirmed=True, confirmed_article_format="legacy"
    )
    desk.decide(
        "article", 1, "approve", "記事を確認", confirmed=True, confirmed_article_format="legacy"
    )
    assert api.news()["status"] == "PENDING"
    assert not api.news()["items"]
    desk.clock.at = MORNING
    desk.publish()
    assert api.news(q="別の語")["status"] == "PUBLISHED"
    assert api.news(q="別の語")["today_count"] == 0
    assert api.news()["today_count"] == 2
    assert api.news()["issue_day"] == MORNING.date().isoformat()
    assert {item["news_kind"] for item in api.news()["items"]} == {"paper"}
    assert api.detail("approved")["article"]["news_kind"] == "paper"
    assert len(api.news(lecture_no=5)["items"]) == 2
    assert not api.news(lecture_no=2)["items"]
    assert api.detail("article")["kind"] == "article"
    assert "question" not in api.detail("article")
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        api.detail("waiting")
    d = api.detail("approved")
    assert not d["record_events"]
    for forbidden in ("原文の抜粋", "正答の根拠", "選定の理由", "条件い", "講義の解説"):
        assert forbidden not in str(d)
    question = d["question"]
    challenge = question["challenge"]
    body = dict(
        entry_id="approved",
        entry_version=d["article"]["entry_version"],
        question_version=question["question_version"],
        operation_id=d["operation"]["operation_id"],
        choice=challenge["choices"].index("案い"),
        reason=challenge["reasons"].index("根拠ろ"),
    )
    assert api.answer(question["question_id"], body)["correct"]
    assert not api.counter.counts and not api._tickets
    with pytest.raises(ApiError, match="STALE_QUESTION"):
        api.answer(question["question_id"], dict(body, question_version="v0"))
    desk.decide("approved", desk.detail("approved")["version"], "hide", "掲載中止")
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        api.answer(question["question_id"], body)
    assert api.news()["items"][0]["entry_id"] == "article"
    desk.clock.at += timedelta(days=4)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        api.news()
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        api.detail("article")


@pytest.mark.parametrize("key", ["summary", "related", "topic"])
def test_daily_reader_refuses_mismatched_seal(desk, key):
    queue(desk, "change")
    night(desk)
    desk.decide(
        "change", 1, "approve_both", "確認", confirmed=True, confirmed_article_format="legacy"
    )
    desk.clock.at = MORNING
    desk.publish()
    api = _api(desk)
    row = desk.store.get("NEWS", "change")
    if key == "summary":
        row["item"][key] = "確認されていない変更"
    else:
        del row["item"][key]
    desk.store.commit(row)
    assert api.news()["status"] == "WITHHELD"
    assert api.news()["items"] == []
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        api.detail("change")


def test_pagination_survives_withdrawal_and_is_bound_to_filters(desk):
    from dataclasses import replace

    from pjt03.common.clock import millis

    desk.permit = replace(desk.permit, until=millis(MORNING + timedelta(days=12)))
    for i in range(7):
        at = MORNING + timedelta(days=i)
        desk.clock.at = at - timedelta(hours=1)
        for j in range(3):
            key = f"entry-{i}-{j}"
            queue(desk, key, age=24 - 24 * i)
            desk.decide(
                key, 1, "approve", "確認", confirmed=True, confirmed_article_format="legacy"
            )
        night(desk, at.date())
        desk.clock.at = at
        desk.publish()
    api = _api(desk)
    first = api.news(lecture_no=4)
    assert first["total"] == 21
    assert first["today_count"] == 3
    assert api.news(lecture_no=4, cursor=first["next_cursor"])["today_count"] == 3
    assert len(first["items"]) == 20
    last = first["items"][-1]["entry_id"]
    desk.decide(last, desk.detail(last)["version"], "hide", "訂正")
    more = api.news(lecture_no=4, cursor=first["next_cursor"])
    assert [c["entry_id"] for c in more["items"]] == ["entry-0-2"]
    assert more["total"] == 20
    assert more["next_cursor"] is None
    with pytest.raises(ApiError, match="INVALID_INPUT"):
        api.news(lecture_no=5, cursor=first["next_cursor"])
    latest = first["items"][0]["entry_id"]
    desk.decide(latest, desk.detail(latest)["version"], "hide", "訂正")
    assert api.news()["today_count"] == 2
    desk.clock.at = at.replace(hour=23, minute=59, second=59)
    assert api.news()["today_count"] == 2
    desk.clock.at += timedelta(seconds=1)
    assert api.news()["today_count"] == 0


@pytest.mark.parametrize(
    "days, damaged, rest",
    [
        (8, 0, ["entry-1-2", "entry-0-1", "entry-0-2"]),
        (8, 1, ["entry-1-2", "entry-0-0", "entry-0-1", "entry-0-2"]),
        (7, 0, ["entry-0-2"]),
    ],
)
@pytest.mark.parametrize("lost", ["withdrawn", "ended", "unplaced", "deleted"])
@pytest.mark.parametrize("name", ["seals", "ids"])
def test_a_page_goes_on_past_a_lost_article_and_a_damaged_issue(
    desk, monkeypatch, days, damaged, rest, lost, name
):
    """Only what cannot be read is left out. The cursor still names the last article shown."""
    from dataclasses import replace

    from pjt03.common.clock import millis

    desk.permit = replace(desk.permit, until=millis(MORNING + timedelta(days=12)))
    for i in range(days):
        at = MORNING + timedelta(days=i)
        desk.clock.at = at - timedelta(hours=1)
        for j in range(3):
            queue(desk, f"entry-{i}-{j}", age=24 - 24 * i)
            desk.decide(
                f"entry-{i}-{j}",
                1,
                "approve",
                "確認",
                confirmed=True,
                confirmed_article_format="legacy",
            )
        night(desk, at.date())
        desk.clock.at = at
        desk.publish()
    api = _api(desk)
    first = api.news(lecture_no=4)
    last = first["items"][-1]["entry_id"]
    assert last == f"entry-{days - 7}-1" and first["total"] == 3 * days

    store, row = desk.store, desk.store.get("NEWS", last)
    if lost == "withdrawn":
        desk.decide(last, row["revision"], "hide", "訂正")
    elif lost == "ended":
        # Only there has a row its own end. This permission has no file to compare it with.
        desk.permit = replace(desk.permit, purpose="daily")
        monkeypatch.setattr(Permit, "check", lambda *_: None)
        store.commit(
            dict(row, retention_until=millis(desk.now()) // 1000),
            dict(pk="SETUP", sk="READY", grant=desk.permit.grant, purpose="daily"),
        )
    elif lost == "unplaced":
        store.commit({k: v for k, v in row.items() if k != "rank"})
    else:
        store.client.delete_item(TableName=store.table, Key=store.key("NEWS", last))
    issue = store.get("ISSUE", str((MORNING + timedelta(days=damaged)).date()))
    store.commit(dict(issue, **{name: [" ", *issue[name][1:]]}))

    more = api.news(lecture_no=4, cursor=first["next_cursor"])
    assert [c["entry_id"] for c in more["items"]] == rest and more["next_cursor"] is None
    assert more["total"] == 3 * days - 2 and more["today_count"] == 3
    for query in (dict(lecture_no=5), dict(), dict(lecture_no=4, q="別の語")):
        with pytest.raises(ApiError, match="INVALID_INPUT"):
            api.news(**query, cursor=first["next_cursor"])


def test_the_order_keeps_every_place_that_can_be_read(desk):
    desk.store.commit(
        *(
            dict(pk="ISSUE", sk=f"2026-12-{day}", grant=grant, ids=ids)
            for day, grant, ids in [
                (14, "other", ["a"]),
                (15, desk.permit.grant, ["b", "c"]),
                (16, desk.permit.grant, 7),
                (17, desk.permit.grant, ["d", "", "d", "e"]),
                (18, None, ["f"]),
            ]
        )
    )
    order = {"2026-12-18": ["f"], "2026-12-17": ["d", "e"], "2026-12-15": ["b", "c"]}
    assert desk.issue_order() == order


def test_body_in_article_only(desk):
    api = _api(desk)
    body = dict(detail="追加の事実", significance="何が変わるか", example="架空の場面")
    queue(desk, "long", body=body)
    night(desk)
    desk.decide(
        "long", 1, "approve_both", "確認", confirmed=True, confirmed_article_format="legacy"
    )
    desk.clock.at = MORNING
    desk.publish()
    assert "追加の事実" not in str(api.news())
    assert api.detail("long")["body"] == body
    assert "追加の事実" not in str(api.news(q="追加の事実"))


def test_supplement_preserves_original_issue_and_rejects_stale_copy(desk):
    from pjt03.adapters.dynamo import Conflict
    from pjt03.common.clock import millis
    from pjt03.daily.approval import with_supplement
    from pjt03.daily.desk import NEWS
    from pjt03.editorial.selection import Hold

    body = dict(detail="詳しい内容", significance="使い方と注意点", example="仮の活用例")
    api = _api(desk)
    queue(desk, "prior")
    queue(desk, "unaffected", age=30)
    night(desk)
    now = millis(MORNING)
    with pytest.raises(Hold):
        with_supplement(desk.store.get(NEWS, "prior"), body, now, owner="owner")
    desk.decide("prior", 1, "approve", "確認", confirmed=True, confirmed_article_format="legacy")
    desk.clock.at = MORNING
    issue = desk.publish()
    before = api.detail("prior")
    old = desk.store.get(NEWS, "prior")
    for invalid in (dict(body, extra="予備"), dict(example="不足"), dict(body, detail="")):
        with pytest.raises(Hold):
            with_supplement(old, invalid, now, owner="owner")
    a = with_supplement(old, body, now, owner="owner")
    b = with_supplement(old, dict(body, detail="別案"), now, owner="owner")
    desk.store.commit(a)
    with pytest.raises(Conflict):
        desk.store.commit(b)
    after = api.detail("prior")
    assert after["body"] == body and "approver" not in str(after)
    assert before["article"]["entry_version"] != after["article"]["entry_version"]
    assert before["article"]["summary"] == after["article"]["summary"]
    assert next(i for i in desk.admin() if i["id"] == "prior")["example"] == body["example"]
    assert "body" not in api.news()["items"][0]
    saved = desk.store.get(NEWS, "prior")
    assert old["seal"] == saved["seal"] == issue["seals"][0]
    assert old["evidence"] == saved["evidence"] and old["item"] == saved["item"]
    with pytest.raises(Hold):
        with_supplement(saved, body, now, owner="owner")
    saved["supplement"]["body"]["detail"] += "改変"
    desk.store.commit(saved)
    assert [item["id"] for item in desk.admin()] == ["unaffected"]
    assert not api.news()["items"]
    with pytest.raises(ApiError):
        api.detail("prior")


@pytest.mark.parametrize("field", ["detail", "summary", "evidence", "missing"])
def test_changed_checked_text_cannot_receive_new_approval(desk, field):
    from pjt03.daily.desk import NEWS
    from pjt03.editorial.selection import Hold

    queue(desk, "draft", body=dict(detail="詳しい内容", significance="注意点", example="架空例"))
    row = desk.store.get(NEWS, "draft")
    if field == "detail":
        del row["item"][field]
    elif field == "evidence":
        row["evidence"]["claims"][0]["text"] += "変更"
    elif field == "missing":
        del row["proof_binding"]
    else:
        row["item"][field] += "変更"
    desk.store.commit(row)
    version = desk.store.get(NEWS, "draft")["revision"]
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        desk.decide(
            "draft", version, "approve", "確認", confirmed=True, confirmed_article_format="legacy"
        )
    assert desk.store.get(NEWS, "draft")["state"] == "READY"


@pytest.mark.parametrize("decision", ["approve", "approve_both"])
def test_related_note_only_visible_on_the_approved_detail(desk, decision):
    from pjt03.daily.approval import is_approved, proof_binding
    from pjt03.daily.desk import NEWS
    from pjt03.daily.revision import fields_for

    api = _api(desk)
    note = "検索する文書が変わったときにも候補を拾えるかを考えよう。"
    queue(desk, "angle", body={"related_note": note})
    night(desk)
    assert "related_note" in fields_for(desk.store.get(NEWS, "angle")["item"])
    assert "related_note" not in fields_for({})
    desk.decide("angle", 1, decision, "確認", confirmed=True, confirmed_article_format="legacy")
    desk.clock.at = MORNING
    desk.publish()
    assert note not in str(api.news())
    detail = api.detail("angle")
    assert detail["related_note"] == note
    assert detail["article"]["related"] == api.news()["items"][0]["related"] == [5]
    assert ("question" in detail) == (decision == "approve_both")
    row = desk.store.get(NEWS, "angle")
    assert is_approved(row)
    original = proof_binding(row)
    row["item"]["related_note"] = "承認後に変わった視点。"
    assert proof_binding(row) != original and not is_approved(row)


@pytest.mark.parametrize("detailed", [False, True], ids=["brief", "full"])
@pytest.mark.parametrize("issue", ["QUESTION_OUTPUT_LIMIT", "MODEL_ABSTAINED", "ANSWER_HINT"])
def test_failed_quiz_keeps_approval_separate_and_reason_private(desk, detailed, issue):
    body = (
        dict(detail="質問ごとに集計した。", significance="比較対象に注意。", example="架空の例。")
        if detailed
        else {}
    )
    queue(desk, "solo", body=body, question_issue=issue)
    night(desk)
    (item,) = desk.admin()
    assert item["state"] == "READY" and item["question_issue"] == issue
    assert item["question"] is None and bool(item.get("detail")) == detailed
    with pytest.raises(Hold, match="NO_QUESTION"):
        desk.decide(
            "solo", 1, "approve_both", "確認", confirmed=True, confirmed_article_format="legacy"
        )
    assert desk.admin()[0]["state"] == "READY"
    api = _api(desk)
    with pytest.raises(ApiError, match="UNAVAILABLE"):
        api.detail("solo")
    desk.decide(
        "solo", 1, "approve", "記事を確認", confirmed=True, confirmed_article_format="legacy"
    )
    desk.clock.at = MORNING
    desk.publish()
    public = api.detail("solo")
    assert public["kind"] == "article" and "question" not in public
    assert issue not in str(public) and "question_issue" not in desk.detail("solo")
    listing = api.news()
    assert len(listing["items"]) == 1
    assert issue not in str(listing) and "question_issue" not in str(listing)
