"""T03, T04, T06, T08. Local rehearsal of the two publication dates."""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from pjt03.common.clock import JST
from pjt03.delivery.edition import Book
from pjt03.editorial.claims import reference
from pjt03.editorial.review import Review
from pjt03.editorial.selection import Hold
from pjt03.entrypoints.rehearsal import rehearse
from pjt03.learning.practice import AnonymousCounter, Profile

DAY = datetime(2026, 12, 2, 7, tzinfo=JST)
CUTOFF = DAY - timedelta(minutes=15)
AT = DAY + timedelta(minutes=90)
WEEK = timedelta(days=7)
DUE = AT + WEEK


@pytest.fixture
def nights(make_run):
    r = make_run(purpose="dev", at=DAY - timedelta(hours=13))
    return rehearse(r.store)


def case(night):
    return next(report for report in night.reports if report.question)


def approval(report, when=CUTOFF, quiz=True):
    r = Review(report)
    r.approve_article(r.article_id, when, "模擬確認")
    if quiz and report.question:
        r.approve_question(r.question_id, when, "設問を確認")
    return r


def rebind_fixture(report, at=CUTOFF + WEEK):
    # The practice tests reuse the same authored text for another example/announcement.
    grants = report.permissions.check(report.event, at)
    proof = replace(
        report.proof,
        version=report.event.lead.version,
        reference=reference(report.selection, report.article, grants),
    )
    return replace(report, grants=grants, proof=proof)


def another(report, key, topic="K04"):
    s = report.event.lead
    lead = replace(s, url="https://demo.example.invalid/" + key, version=key)
    event = replace(report.event, event_id=key, stories=(lead,))
    return rebind_fixture(
        replace(
            report,
            event=event,
            selection=replace(report.selection, event=event, topic=topic),
            question=replace(report.question, topic=topic),
        )
    )


def timeline(nights, include=True):
    book = Book()
    (first,) = book.publish(DAY, [approval(case(nights[0]))])
    target = case(nights[1])
    if include:
        (second,) = book.publish(DAY + WEEK, [approval(target, CUTOFF + WEEK)])
    else:
        second = None
    return book, first, second


@pytest.mark.parametrize("variant", ["unanswered", "correct", "incorrect", "unavailable"])
@pytest.mark.parametrize("pair", [(0, 2), (1, 1), (2, 2)])
def test_twelve_recommendation_cases(nights, variant, pair):
    book, first, next_item = timeline(nights, variant != "unavailable")
    profile = Profile()
    if variant != "unanswered":
        choice, reason = (0, 1) if variant == "correct" else pair
        profile.answer("one", first, first.question_id, AT, choice, reason)
    result = profile.plan("K04", DUE, book)
    if variant in ("unanswered", "correct"):
        assert result.status == ("NONE" if variant == "unanswered" else "CLEARED")
        assert not result.due and not result.target
        return
    assert result.due == DUE
    for t in [AT + timedelta(days=6), DUE - timedelta(milliseconds=1)]:
        assert profile.plan("K04", t, book).status == "WAITING"
    if variant == "unavailable":
        assert result.status == "NO_MATCH" and result.target is None
    else:
        assert result.status == "READY" and result.target == next_item.key
        assert book.read(result.target, DUE).event_id != first.event_id
    assert profile.plan("K05", DUE, book).status == "NONE"
    assert Profile().plan("K04", DUE, book).status == "NONE"


def test_filter_wrong_topic_same_event_and_pending(nights):
    book = Book()
    (first,) = book.publish(DAY, [approval(case(nights[0]))])
    profile = Profile()
    profile.answer("x", first, first.question_id, AT, 0, 2)
    other = case(nights[1])
    candidates = [
        approval(another(other, "same-topic"), CUTOFF + WEEK),
        approval(another(other, "same-lecture", "K05"), CUTOFF + WEEK),
        approval(another(other, "pending"), CUTOFF + WEEK, False),
    ]
    book.publish(DAY + WEEK, candidates)
    assert profile.plan("K04", DUE, book, {"same-topic": first.event_id}).status == "NO_MATCH"
    pick = profile.plan("K04", DUE, book)
    assert book.read(pick.target, DUE).event_id == "same-topic"
    with pytest.raises(Hold):
        profile.plan("K04", DUE, book, {"same-topic": "x", "x": "same-topic"})


def test_late_candidate_and_resubmission(nights):
    book, item, _ = timeline(nights, False)
    p = Profile()
    a = p.answer("first", item, item.question_id, AT, 1, 1)
    assert p.answer("first", item, item.question_id, AT + timedelta(hours=2), 0, 1) == a
    assert len(p.history) == 1 and p.plan("K04", DUE, book).status == "NO_MATCH"
    later = DAY + timedelta(days=8)
    (target,) = book.publish(later, [approval(case(nights[1]), CUTOFF + WEEK)])
    assert p.plan("K04", later, book).target == target.key
    p.answer("next", target, target.question_id, later, 0, 0)
    assert p.plan("K04", later, book).due == later + WEEK
    assert len(p.history) == 2 and p.history["first"].at == AT
    target.review.close(target.article_id, later, "模擬撤回")
    assert p.plan("K04", later, book).due == DUE


def test_clear_and_withdraw(nights):
    book, old, new = timeline(nights)
    p = Profile()
    p.answer("first", old, old.question_id, AT, 2, 2)
    assert p.answer("next", new, new.question_id, DUE, 2, 2).correct
    assert p.plan("K04", DUE, book).status == "CLEARED"
    old.review.close(old.article_id, DUE, "誤りを確認")
    assert book.read(old.key, DUE) is None and book.find(DUE) == [new]
    new.review.close(new.article_id, DUE, "発表を訂正")
    assert p.plan("K04", DUE, book).status == "NONE"
    with pytest.raises(Hold):
        p.answer("next", new, new.question_id, DUE, 2, 2)


def test_anonymous_count_only(nights):
    book, item, _ = timeline(nights)
    counter = AnonymousCounter()
    exp = AT + timedelta(minutes=2)
    assert not counter.record("op", exp, item, item.question_id, AT, 0, 2).correct
    assert counter.record("op", exp, item, item.question_id, AT, 0, 2) is None
    assert counter.counts == {"K04": 1} and set(counter.receipts) == {"op"}
    assert item.question_id not in repr(counter)
    with pytest.raises(Hold):
        counter.record("op", exp, item, item.question_id, exp, 0, 1)
    with pytest.raises(Hold):
        counter.record("op2", exp, item, item.question_id, AT, 0, None)
    assert counter.counts == {"K04": 1}


@pytest.mark.parametrize(("delta", "count"), [(-1, 1), (0, 1), (1, 0)])
def test_approval_boundary(nights, delta, count):
    reviewer = approval(case(nights[0]), CUTOFF + timedelta(seconds=delta))
    book = Book()
    with pytest.raises(Hold):
        book.publish(DAY - timedelta(seconds=1), [reviewer])
    out = book.publish(DAY, [reviewer])
    assert len(out) == count
    assert book.publish(DAY + timedelta(minutes=5), []) is out


def test_three_slots_order_search_and_unapproved_question(nights):
    night = nights[0]
    approved = [approval(r) for r in night.reports if r.status == "READY"]
    approved.append(approval(another(case(night), "fourth")))
    book = Book()
    out = book.publish(DAY, approved + approved)
    assert len(out) == 3 and len({r.event_id for r in out}) == 3
    assert [r.review.report.selection.strength for r in out] == ["強", "強", "中"]
    assert out[-1].review.report.selection.deadline is not None
    assert not out[-1].can_answer(DAY)
    assert book.find(DAY, query="ｋａｉｒｏ", lecture=5) == list(out[:2])
    assert not book.find(DAY, query="架空の該当なし")
    assert not book.find(DAY, since=DUE.date())
    for report in night.reports:
        if report.status != "READY":
            with pytest.raises(Hold):
                Review(report).approve_article("no", CUTOFF, "無効")


def test_edit_resets_only_affected_approvals(nights):
    report = case(nights[0])
    r = approval(report)
    old = r.article_id
    question = r.question_id
    book = Book()
    (item,) = book.publish(DAY, [r])
    edited = replace(report, question=replace(report.question, situation="問いを明確に修正した。"))
    r.revise(old, edited, AT, "再確認")
    assert r.article_ok and r.question_ok is None and item.visible(AT) and not item.can_answer(AT)
    with pytest.raises(Hold):
        r.approve_question(question, AT, "旧版の確認")
    r.approve_question(r.question_id, AT, "修正版を確認")
    assert not item.can_answer(AT)
    tomorrow = DAY + timedelta(days=1)
    assert not book.publish(tomorrow, [r])
    assert item.can_answer(tomorrow)
    revised = replace(report, article=replace(report.article, summary="事実を修正した。"))
    r.revise(old, revised, tomorrow, "記事を訂正")
    assert r.article_ok is None and r.question_ok is None
    assert not item.can_answer(tomorrow) and book.read(item.key, tomorrow) is None
    with pytest.raises(Hold):
        r.approve_article(old, tomorrow, "編集前の版")
    r.revise(r.article_id, report, tomorrow, "再検査")
    assert r.article_id != old


def test_rejection_requires_reason_and_new_version(nights):
    r = Review(case(nights[0]))
    with pytest.raises(Hold):
        r.close(r.article_id, CUTOFF, "")
    r.close(r.article_id, CUTOFF, "要修正", reject=True)
    with pytest.raises(Hold):
        r.approve_article(r.article_id, CUTOFF, "再申請")
    assert not Book().publish(DAY, [r])


def test_post_publication_merge_does_not_publish_twice(nights):
    from pjt03.editorial.events import Decision, group

    book = Book()
    report = case(nights[0])
    (first,) = book.publish(DAY, [approval(report)])
    story = report.event.lead
    second = replace(
        story,
        url="https://other.example.invalid/doc",
        announcement=replace(story.announcement, official=None),
    )
    merge = Decision("one", "発表資料で確認")
    (joined,) = group([story, second], {s.url: merge for s in (story, second)}).events
    merged = replace(report, event=joined, selection=replace(report.selection, event=joined))
    assert not book.publish(DAY + timedelta(days=1), [approval(rebind_fixture(merged))])
    assert book.find(DUE) == [first]
    assert book.canonical(first.event_id) == joined.event_id
    p = Profile()
    p.answer("one", first, first.question_id, AT, 1, 1)
    assert p.plan("K04", DUE, book).status == "NO_MATCH"


def test_already_published_duplicates_hidden_after_confirmation(nights):
    book = Book()
    r = case(nights[0])
    first, other = book.publish(DAY, [approval(another(r, "a")), approval(another(r, "b"))])
    book.link_events({"a": "new", "b": "new"})
    assert book.find(AT) == [first]
    assert not book.read(other.key, AT)
    with pytest.raises(Hold):
        book.link_events({"new": "a"})
    assert book.canonical("a") == "new"


@pytest.mark.parametrize("extra_ms", [0, 1])
def test_freshness_applies_before_publication_only(nights, extra_ms):
    from pjt03.common.clock import millis

    report = case(nights[0])
    lead = replace(report.event.lead, published_at=millis(DAY) - 72 * 3600_000 - extra_ms)
    event = replace(report.event, stories=(lead,))
    review = approval(
        rebind_fixture(
            replace(report, event=event, selection=replace(report.selection, event=event))
        )
    )
    book = Book()
    out = book.publish(DAY, [review])
    assert bool(out) == (not extra_ms)
    assert book.find(DUE) == list(out)
    if extra_ms:
        assert book.deferred[DAY.date()][review.article_id] == "FRESHNESS_REVIEW"


def test_presentation_preserves_choice_conditions_and_grading(nights):
    from pjt03.learning.practice import present

    quiz = case(nights[0]).question
    seen = set()
    for version in map(str, range(25)):
        shown = present(quiz, version)
        assert shown == present(quiz, version)
        seen.add((shown.choices, shown.reasons))
        assert shown.original(*shown.quiz.answer) == quiz.answer
        for i in range(3):
            a, b = shown.original(i, i)
            assert (shown.quiz.choices[i], shown.quiz.conditions[i]) == (
                quiz.choices[a],
                quiz.conditions[a],
            )
            assert shown.quiz.reasons[i] == quiz.reasons[b]
    assert len(seen) > 5


def test_source_pause_before_release_skips_even_related_source(nights):
    report = next(r for r in nights[0].reports if r.status == "READY" and len(r.event.stories) > 1)
    review = approval(report)
    stopped = set()

    def current(source):
        return source.source_id not in stopped

    blocked = next(
        story.source.source_id for story in report.event.stories if story != report.event.lead
    )
    stopped.add(blocked)
    assert not Book(source_current=current).publish(DAY, [review])
    stopped.clear()
    book = Book(source_current=current)
    (item,) = book.publish(DAY, [review])
    stopped.add(blocked)
    assert book.read(item.key, AT) == item
    review.closed = True
    assert not book.publish(AT, [review])


@pytest.mark.parametrize(
    "when", ["before", "exact", "after", "down", "revision", "missing", "before_slack"]
)
def test_approval_is_bound_to_all_live_grants(nights, when):
    from pjt03.common.clock import millis
    from pjt03.editorial.permissions import Permissions
    from pjt03.entrypoints.rehearsal import fixture_grants

    grants = fixture_grants()

    def lookup(key):
        if not grants:
            raise RuntimeError("no register")
        return grants.get(key)

    report = case(nights[0])
    related = report.event.stories[1].source.source_id
    if when in ("exact", "after"):
        expiry = DAY + timedelta(milliseconds=int(when == "after"))
        grants[related] = replace(grants[related], expires_at=millis(expiry))
    current = rebind_fixture(replace(report, permissions=Permissions(lookup)), CUTOFF)
    review = approval(current)
    book = Book()
    if when == "before":
        grants[related] = replace(grants[related], web=False)
    elif when == "down":
        grants.clear()
    elif when == "revision":
        grants[related] = replace(grants[related], revision=2)
    elif when == "missing":
        del grants[related]
    if when not in ("after", "before_slack"):
        assert not book.publish(DAY, [review])
        assert not book.publish(DAY + timedelta(minutes=5), [review])
        return
    (item,) = book.publish(DAY, [review])
    assert book.notification_items(DAY.date(), DAY) == (item,)
    if when == "before_slack":
        grants[related] = replace(grants[related], slack=False)
    later = DAY + timedelta(milliseconds=1)
    assert not book.notification_items(DAY.date(), later)
    assert not book.read(item.key, later) and not item.can_answer(later)
    assert not book.publish(later + timedelta(minutes=10), [review])


def test_unchecked_edit_cannot_be_approved(nights):
    r = case(nights[0])
    changed = Review(replace(r, article=replace(r.article, summary="確認を受けていない。")))
    with pytest.raises(Hold, match="UNCHECKED_TEXT"):
        changed.approve_article(changed.article_id, CUTOFF, "確認")
    with pytest.raises(Hold, match="UNCHECKED_TEXT"):
        changed.approve_question(changed.question_id, CUTOFF, "確認")


def test_approval_cannot_follow_replaced_report(nights):
    r = case(nights[0])
    review = approval(r)
    review.report = another(r, "another")
    assert review.article_ok is None and review.question_ok is None
    assert not Book().publish(DAY, [review])
