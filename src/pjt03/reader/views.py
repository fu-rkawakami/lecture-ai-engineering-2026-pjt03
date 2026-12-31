"""Allowed response fields, in the order seen by the reader."""

from datetime import datetime

from pjt03.common.attribution import publisher_name
from pjt03.common.clock import JST
from pjt03.common.config import digest, encoded
from pjt03.delivery.edition import Listing
from pjt03.editorial.checks import SixArticle, story_body
from pjt03.learning.practice import Grade, present
from pjt03.reader.contract import validate
from pjt03.reader.daily import DailyEntry
from pjt03.reader.drafts import Draft


def _opaque(kind: str, value: str | None) -> str:
    return digest(encoded([kind, value]))


def versions(item: Listing | Draft | DailyEntry) -> tuple[str, str]:
    return _opaque("article", item.article_id), _opaque("question", item.question_id)


def question_id(item: Listing | Draft | DailyEntry) -> str:
    return _opaque("practice", item.key)


def _sources(item):
    if isinstance(item, DailyEntry):
        return list(item.sources) or [dict(issuer=item.source, url=item.url)]
    result = []
    for story in item.report.event.stories:
        source = dict(issuer=publisher_name(story.announcement), url=story.url)
        if story.url.startswith("https://arxiv.org/abs/"):
            source["kind"] = "research"
        if isinstance(item, Listing):
            source["published"] = (
                datetime.fromtimestamp(story.published_at / 1000, JST).date().isoformat()
            )
        result.append(source)
    return result


def card(item: Listing | Draft | DailyEntry) -> dict:
    report = item.report
    return {
        **({"news_kind": item.news_kind} if isinstance(item, DailyEntry) else {}),
        **(
            {"announced": item.announced} if isinstance(item, DailyEntry) and item.announced else {}
        ),
        "source_names": list(dict.fromkeys(s["issuer"] for s in _sources(item))),
        "entry_id": item.key,
        "entry_version": _opaque("article", item.article_id),
        "date": item.published_at.astimezone(JST).date().isoformat(),
        "title": report.article.title,
        "summary": report.article.summary,
        "primary": report.selection.primary,
        "related": list(report.selection.related),
    }


def _commentary(item: Listing | Draft | DailyEntry) -> dict:
    report = item.report
    return {
        "relation": report.selection.relation,
        "explanation": report.article.explanation,
        "focus": report.article.focus,
        "discussion": report.article.discussion,
    }


def detail(
    item: Listing | Draft | DailyEntry,
    now: datetime,
    *,
    event_token: str | None,
    operation: dict | None,
) -> dict:
    report = item.report
    data = {
        "article": card(item),
        "sources": _sources(item),
        "record_events": event_token is not None,
    }
    if event_token is not None:
        data["event_token"] = event_token
    if item.can_answer(now):
        q = present(report.question, item.question_id).quiz
        data["kind"] = "exercise" if operation else "read_only"
        data["question"] = {
            "question_id": question_id(item),
            "question_version": versions(item)[1],
            "challenge": {
                "situation": q.situation,
                "choices": list(q.choices),
                "reasons": list(q.reasons),
            },
        }
        if operation:
            data["operation"] = operation
    elif item.current_question:
        # The current approved article has a draft or revised question. An explicit
        # removal leaves only the superseded Listing.question_id, which cannot be used.
        data["kind"] = "pending"
    else:
        data.update(kind="article", commentary=_commentary(item))
    if (note := getattr(report.article, "related_note", None)) and len(
        report.selection.related
    ) == 1:
        data["related_note"] = note
    if isinstance(report.article, SixArticle):
        data["article_format"] = report.article.article_format
    if body := story_body(report.article):
        data["body"] = body
    validate("NewsDetail", data)
    return data


def feedback(item: Listing | Draft | DailyEntry, result: Grade, *, already_counted: bool) -> dict:
    view = present(item.report.question, item.question_id)
    a, b = result.answer
    article_version, quiz_version = versions(item)
    data = {
        "entry_id": item.key,
        "entry_version": article_version,
        "question_version": quiz_version,
        "choice_correct": result.choice,
        "reason_correct": result.reason,
        "correct": result.correct,
        "already_counted": already_counted,
        "solution": {
            "choice": view.choices.index(a),
            "reason": view.reasons.index(b),
            "rationale": result.explanation,
            "conditions": [result.conditions[i] for i in view.choices],
        },
        "commentary": _commentary(item),
    }
    validate("Feedback", data)
    return data
