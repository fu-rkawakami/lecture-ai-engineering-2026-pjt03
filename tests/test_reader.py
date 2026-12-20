"""T03/T04/T06/T08/T10: contract rehearsal with only the authored news fixtures."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta

import pytest
from moto import mock_aws
from test_practice import AT, DAY, another, approval, case

from pjt03.common.clock import FixtureClock
from pjt03.daily.demo import demo_store
from pjt03.delivery.edition import Book
from pjt03.entrypoints.rehearsal import rehearse
from pjt03.learning.practice import Profile, present
from pjt03.reader import views
from pjt03.reader.contract import ApiError, validate
from pjt03.reader.service import Reader, Role


@pytest.fixture(scope="module")
def report():
    with mock_aws():
        store = demo_store()
        try:
            return case(rehearse(store)[0])
        finally:
            store.client.close()


@pytest.fixture
def reader(report):
    book = Book()
    (entry,) = book.publish(DAY, [approval(report)])
    clock = FixtureClock(AT)
    return Reader(book, clock, lambda: Role.READER), entry


def submission(response, choice=0, reason=1):
    return {
        "entry_id": response["article"]["entry_id"],
        "entry_version": response["article"]["entry_version"],
        "question_version": response["question"]["question_version"],
        "operation_id": response["operation"]["operation_id"],
        "choice": choice,
        "reason": reason,
    }


def error(status, code, call, *args, **kwargs):
    with pytest.raises(ApiError) as caught:
        call(*args, **kwargs)
    assert (caught.value.status, caught.value.code) == (status, code)
    assert str(caught.value) == code


def test_direct_link_and_filtered_search(reader):
    api, item = reader
    page = api.news(q=item.review.report.article.title, lecture_no=4, since="2026-12-02")
    detail = api.detail(item.key, via="slack_1")
    assert page["items"] == [detail["article"]]
    assert api.news(q="不存在")["items"] == []
    assert api.news(q="不存在")["status"] == "PUBLISHED"
    assert api.news(through="2026-12-01")["items"] == []
    assert detail["record_events"] and detail["kind"] == "exercise"
    assert detail["sources"][0]["url"].startswith("https://")
    public = json.dumps([page, detail], ensure_ascii=False)
    report = item.review.report
    for forbidden in (
        report.question.rationale,
        *report.question.conditions,
        report.article.explanation,
        report.article.discussion,
        report.article.focus,
        report.selection.reason,
        *report.event.lead.facts,
        '"answer"',
        '"solution"',
        '"conditions"',
        '"grade"',
        item.question_id,
        item.article_id,
    ):
        assert forbidden not in public
    for obj in (detail, detail["question"], detail["question"]["challenge"], detail["article"]):
        obj["answer"] = [0, 1]
        error(500, "INVALID_RESPONSE", validate, "NewsDetail", detail)
        del obj["answer"]


@pytest.mark.parametrize(
    "params",
    [
        {"lecture_no": True},
        {"lecture_no": 14},
        {"user": "other"},
        {"q": "x" * 121},
        {"since": "2026-02-31"},
        {"cursor": "unknown"},
        {"since": "2026-12-23", "through": "2026-11-01"},
    ],
)
def test_invalid_filters(reader, params):
    error(400, "INVALID_INPUT", reader[0].news, **params)


def test_all_nine_pairs_with_displayed_order_and_anonymous_retry(reader):
    api, item = reader
    detail = api.detail(item.key)
    question_id = detail["question"]["question_id"]
    original = item.review.report.question
    shown = detail["question"]["challenge"]
    assert shown["choices"] == list(present(original, item.question_id).quiz.choices)
    solutions = 0
    for i in range(3):
        for j in range(3):
            result = api.answer(question_id, submission(detail, i, j))
            correct = (
                shown["choices"][i] == original.choices[original.answer[0]],
                shown["reasons"][j] == original.reasons[original.answer[1]],
            )
            assert result["already_counted"] == ((i, j) != (0, 0))
            assert (result["choice_correct"], result["reason_correct"]) == correct
            assert result["correct"] == all(correct)
            solutions += result["correct"]
            answer = result["solution"]
            assert answer["rationale"] == original.rationale
            assert shown["choices"][answer["choice"]] == original.choices[original.answer[0]]
            assert shown["reasons"][answer["reason"]] == original.reasons[original.answer[1]]
            assert all(
                answer["conditions"][i] == original.conditions[original.choices.index(label)]
                for i, label in enumerate(shown["choices"])
            )
    assert solutions == 1 and api.counter.counts == {"K04": 1}
    assert list(api.counter.receipts) == [detail["operation"]["operation_id"]]
    assert all(type(t) is int for t in api.counter.receipts.values())
    assert not api.answer(question_id, submission(api.detail(item.key)))["already_counted"]
    assert api.counter.counts == {"K04": 2}


def test_concurrent_submission_does_not_double_count(reader):
    api, item = reader
    question = api.detail(item.key)
    body = submission(question)
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [
            pool.submit(api.answer, question["question"]["question_id"], body) for _ in range(8)
        ]
    results = [f.result() for f in futures]
    assert sum(r["already_counted"] for r in results) == 7
    assert api.counter.counts == {"K04": 1}


def test_invalid_answer_or_wrong_version_is_never_counted(reader):
    api, item = reader
    detail = api.detail(item.key)
    qid = detail["question"]["question_id"]
    data = submission(detail)
    for bad in [True, "0", 1.0, -1, 3, None, [1]]:
        for field in ("choice", "reason"):
            error(400, "INVALID_INPUT", api.answer, qid, data | {field: bad})
    for field in data:
        error(400, "INVALID_INPUT", api.answer, qid, {k: v for k, v in data.items() if k != field})
    error(400, "INVALID_INPUT", api.answer, qid, data | {"profile": "injected"})
    error(409, "STALE_QUESTION", api.answer, "another", data)
    for field in ("entry_version", "question_version"):
        error(409, "STALE_QUESTION", api.answer, qid, data | {field: "changed"})
    error(409, "OPERATION_EXPIRED", api.answer, qid, data | {"operation_id": "missing"})
    error(404, "UNAVAILABLE", api.answer, qid, data | {"entry_id": "unknown"})
    assert not api.counter.counts
    assert not api.answer(qid, data)["already_counted"]
    api.clock.advance(15 * 60)
    error(409, "OPERATION_EXPIRED", api.answer, qid, data)
    assert not api.counter.receipts
    assert api.counter.counts == {"K04": 1}


def test_permission_rechecked_on_read_and_replay(reader):
    api, item = reader
    current = Role.READER
    api = Reader(api.book, api.clock, lambda: current)
    detail = api.detail(item.key)
    qid, data = detail["question"]["question_id"], submission(detail)
    current = Role.MONITOR
    probe = api.detail(item.key)
    assert probe["kind"] == "read_only" and not probe["record_events"]
    assert "event_token" not in probe
    assert "operation" not in probe and "commentary" not in probe
    error(403, "FORBIDDEN", api.answer, "!", {})
    error(403, "FORBIDDEN", api.answer, qid, data)
    current = None
    error(401, "UNAUTHORIZED", api.detail, item.key)
    error(401, "UNAUTHORIZED", api.news)
    error(401, "UNAUTHORIZED", api.answer, qid, data)
    error(401, "UNAUTHORIZED", api.answer, "!", {})
    current = "reader"
    error(403, "FORBIDDEN", api.detail, item.key)
    current = Role.READER
    assert not api.answer(qid, data)["already_counted"]
    item.review.close(item.article_id, AT, "取り下げ")
    error(404, "UNAVAILABLE", api.answer, qid, data)
    error(404, "UNAVAILABLE", api.detail, item.key)
    assert api.news()["status"] == "WITHHELD" and not api.news()["items"]
    assert api.news()["updated_at"] is None
    assert api.counter.counts == {"K04": 1}


def test_token_bound_to_publication_and_current_question(report):
    book = Book()
    entries = book.publish(
        DAY,
        [
            approval(another(report, "a")),
            approval(another(report, "b")),
            approval(replace(another(report, "c"), question=None), quiz=False),
        ],
    )
    api = Reader(book, FixtureClock(AT), lambda: Role.READER)
    first, other = (item for item in entries if item.question_id)
    plain = next(item for item in entries if not item.question_id)
    visible = api.detail(plain.key)
    assert visible["commentary"]["explanation"] == report.article.explanation
    assert visible["record_events"] and visible["event_token"]
    assert "question" not in visible and "operation" not in visible
    a, b = api.detail(first.key), api.detail(other.key)
    error(
        409,
        "OPERATION_EXPIRED",
        api.answer,
        b["question"]["question_id"],
        submission(b) | {"operation_id": submission(a)["operation_id"]},
    )
    old = first.review.report
    edited = replace(old, question=replace(old.question, situation="改訂版の設問"))
    first.review.revise(first.article_id, edited, AT, "設問を更新", first.question_id)
    pending = api.detail(first.key)
    assert pending["kind"] == "pending"
    assert not {"commentary", "question", "operation"} & pending.keys()
    error(409, "STALE_QUESTION", api.answer, a["question"]["question_id"], submission(a))
    assert not api.counter.counts


def test_awaiting_first_attachment_is_not_a_plain_article(report):
    book = Book()
    (item,) = book.publish(DAY, [approval(report, quiz=False)])
    for role in Role:
        api = Reader(book, FixtureClock(AT), lambda role=role: role, profile=Profile())
        pending = api.detail(item.key)
        assert pending["kind"] == "pending"
        assert ("event_token" in pending) == (role is Role.READER)
        assert not {"commentary", "question", "operation"} & pending.keys()
        error(500, "INVALID_RESPONSE", validate, "NewsDetail", pending | {"commentary": {}})


def test_event_tickets_are_separate_and_only_bind_known_links(reader):
    api, item = reader
    api = Reader(api.book, api.clock, lambda: Role.READER, links={"known": item.key, "other": "x"})
    for via in ("known", "other", "fake"):
        doc = api.detail(item.key, via=via)
        token = doc["event_token"]
        assert api._tickets[token].via == ("known" if via == "known" else None)
        assert token != doc["operation"]["operation_id"]
        event = {"event_token": token, "kind": "detail", "entry_id": item.key}
        validate("ReaderEvent", event, request=True)
        error(400, "INVALID_INPUT", validate, "ReaderEvent", event | {"via": via}, request=True)
        error(500, "INVALID_RESPONSE", validate, "NewsDetail", doc | {"record_events": False})
        error(
            500,
            "INVALID_RESPONSE",
            validate,
            "NewsDetail",
            {k: v for k, v in doc.items() if k != "event_token"},
        )
        error(
            409,
            "OPERATION_EXPIRED",
            api.answer,
            doc["question"]["question_id"],
            submission(doc) | {"operation_id": token},
        )
    api.clock.advance(900)
    api.detail(item.key)
    assert len(api._tickets) == 1 and token not in api._tickets
    assert not api.counter.counts


def test_news_discloses_only_visible_publication_times(reader):
    api, item = reader
    early = Reader(api.book, FixtureClock(DAY - timedelta(seconds=1)), lambda: Role.READER)
    assert early.news() == {
        "status": "PENDING",
        "items": [],
        "next_cursor": None,
        "total": 0,
        "updated_at": None,
    }
    assert api.news()["updated_at"] == DAY.isoformat()
    empty = Reader(Book({DAY.date(): ()}), api.clock, lambda: Role.READER)
    assert empty.news()["status"] == "EMPTY"


def test_approval_lost_during_feedback_is_not_counted(reader, monkeypatch):
    api, item = reader
    question = api.detail(item.key)
    build = views.feedback

    def withdraw(*args, **kwargs):
        result = build(*args, **kwargs)
        item.review.close(item.article_id, AT, "取り下げ")
        return result

    monkeypatch.setattr(views, "feedback", withdraw)
    error(404, "UNAVAILABLE", api.answer, question["question"]["question_id"], submission(question))
    assert not api.counter.counts and not api.counter.receipts


def test_explicit_removal_releases_commentary_only_and_invalidates_prior_operation(reader):
    api, item = reader
    before = api.detail(item.key)
    revised = replace(item.review.report, question=None)
    item.review.revise(item.article_id, revised, AT, "設問を削除", item.question_id)
    after = api.detail(item.key)
    assert after["kind"] == "article" and "operation" not in after and "question" not in after
    assert after["commentary"]["explanation"] == revised.article.explanation
    error(409, "STALE_QUESTION", api.answer, before["question"]["question_id"], submission(before))
    assert not api.counter.counts


def test_review_replays_first_attempt_without_touching_reader_events_or_counts(reader):
    source, item = reader
    role = Role.REVIEW
    unassigned = Reader(source.book, source.clock, lambda: role)
    error(403, "FORBIDDEN", unassigned.detail, item.key)
    profile = Profile()
    api = Reader(source.book, source.clock, lambda: role, profile=profile)
    doc = api.detail(item.key)
    assert doc["kind"] == "exercise" and not doc["record_events"]
    assert "event_token" not in doc and not api._tickets
    qid = doc["question"]["question_id"]
    key = doc["operation"]["operation_id"]
    quiz = present(item.review.report.question, item.question_id).quiz
    right = submission(doc, *quiz.answer)
    wrong = right | {"choice": (right["choice"] + 1) % 3}
    assert api.answer(qid, right)["correct"]
    replay = api.answer(qid, wrong)
    assert replay["already_counted"] and replay["correct"]
    assert list(profile.history) == [key]
    assert not api.counter.counts and not api.counter.receipts
    role = Role.READER
    error(403, "FORBIDDEN", api.answer, qid, right)
    anonymous = submission(api.detail(item.key))
    role = Role.REVIEW
    error(403, "FORBIDDEN", api.answer, qid, anonymous)
    error(400, "INVALID_INPUT", api.answer, qid, right | {"profile_id": "other"})
    assert list(profile.history) == [key] and not api.counter.counts


def test_cursor_remains_valid_after_last_item_of_page_is_withdrawn(report):
    editions = {}
    for i in range(7):
        articles = [approval(another(report, f"p{i}-{j}")) for j in range(3)]
        edition = Book().publish(DAY, articles)
        then = DAY - timedelta(days=i)
        editions[then.date()] = tuple(replace(item, published_at=then) for item in edition)
    api = Reader(Book(editions), FixtureClock(AT), lambda: Role.READER)
    page = api.news(lecture_no=4)
    assert page["total"] == 21
    assert len(page["items"]) == 20
    search = {"lecture_no": 4, "q": report.article.title}
    matches = api.news(**search)
    assert matches["items"] == page["items"]
    assert matches["next_cursor"] and matches["next_cursor"] != page["next_cursor"]
    cursor = page["next_cursor"]
    assert cursor
    _, last, remaining = editions[min(editions)]
    assert page["items"][-1]["entry_id"] == last.key
    last.review.close(last.article_id, AT, "取り下げ")
    rest = api.news(lecture_no=4, cursor=cursor)
    assert [row["entry_id"] for row in rest["items"]] == [remaining.key]
    assert api.news(**search, cursor=matches["next_cursor"]) == rest
    error(400, "INVALID_INPUT", api.news, **search, cursor=cursor)
    assert rest["next_cursor"] is None
    error(400, "INVALID_INPUT", api.news, lecture_no=3, cursor=cursor)


def test_restored_operation_still_expires(reader):
    original, item = reader
    detail = original.detail(item.key)
    data = submission(detail)
    key = data["operation_id"]
    pending = original.issued_operation(key)
    restored = Reader(original.book, original.clock, lambda: Role.READER)
    restored.restore_operation(key, pending)
    assert restored.issued_operation(key) == pending
    restored.clock.at = pending.expires
    error(409, "OPERATION_EXPIRED", restored.answer, detail["question"]["question_id"], data)
