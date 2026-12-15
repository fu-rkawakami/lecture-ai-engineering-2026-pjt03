"""D02/D03: two answers, explicit version, live visibility and a seven-day delay."""

from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from pjt03.common.clock import millis, utc
from pjt03.common.config import digest, encoded
from pjt03.delivery.edition import Book, Listing
from pjt03.editorial.checks import Question
from pjt03.editorial.selection import Hold, index
from pjt03.learning.scoring import Grade, score

if TYPE_CHECKING:
    from pjt03.reader.drafts import Draft


@dataclass(frozen=True)
class Presentation:
    quiz: Question
    choices: tuple[int, ...]
    reasons: tuple[int, ...]

    def original(self, choice: int, reason: int) -> tuple[int, int]:
        return self.choices[index(choice, 3)], self.reasons[index(reason, 3)]


def present(q: Question, question_id: str) -> Presentation:
    """Map display indices to the canonical, approved version, including feedback."""

    def order(axis):
        return tuple(sorted(range(3), key=lambda i: digest(encoded([question_id, axis, i]))))

    a, b = order("choice"), order("reason")
    displayed = replace(
        q,
        choices=tuple(q.choices[i] for i in a),
        conditions=tuple(q.conditions[i] for i in a),
        reasons=tuple(q.reasons[i] for i in b),
        answer=(a.index(q.answer[0]), b.index(q.answer[1])),
    )
    return Presentation(displayed, a, b)


def _require_question(item: Listing | Draft, version: str, when: datetime) -> None:
    if not item.can_answer(when) or item.question_id != version:
        raise Hold("STALE_QUESTION")


def grade(item: Listing | Draft, version: str, when: datetime, choice: int, reason: int) -> Grade:
    _require_question(item, version, when)
    q = item.report.question
    return score(choice, reason, answer=q.answer, rationale=q.rationale, conditions=q.conditions)


@dataclass(frozen=True)
class Attempt:
    listing: str
    version: str
    event: str
    topic: str
    at: datetime
    result: Grade


@dataclass(frozen=True)
class Plan:
    status: str
    due: datetime | None = None
    target: str | None = None


@dataclass
class Profile:
    """One instance per fictional user. Never instantiate it for anonymous readers."""

    history: dict[str, Attempt] = field(default_factory=dict)

    def answer(
        self, operation: str, item: Listing, version: str, when: datetime, choice: int, reason: int
    ) -> Grade:
        attempt = self.prepare_answer(operation, item, version, when, choice, reason)
        self.history[operation] = attempt
        return attempt.result

    def prepare_answer(
        self, operation: str, item: Listing, version: str, when: datetime, choice: int, reason: int
    ) -> Attempt:
        """Return the original attempt on replay. Leave history unchanged until commit."""
        if not operation:
            raise Hold("STALE_QUESTION")
        _require_question(item, version, when)
        prior = self.history.get(operation)
        if prior:
            if prior.listing != item.key or prior.version != version:
                raise Hold("STALE_OPERATION")
            return prior
        result = grade(item, version, when, choice, reason)
        return Attempt(
            item.key, version, item.event_id, item.review.report.selection.topic, utc(when), result
        )

    def plan(
        self, topic: str, now: datetime, book: Book, aliases: dict[str, str] | None = None
    ) -> Plan:
        live = {item.key: item for item in book.find(now) if item.can_answer(now)}

        def canonical(eid):
            return book.canonical(eid, aliases)

        answered = set()
        last = None
        for a in self.history.values():
            if a.at > utc(now):
                continue
            answered.add(canonical(a.event))
            if (
                a.topic != topic
                or a.listing not in live
                or live[a.listing].question_id != a.version
            ):
                continue
            if last is None or a.at >= last.at:
                last = a
        if last is None:
            return Plan("NONE")
        if last.result.correct:
            return Plan("CLEARED")
        due = last.at + timedelta(days=7)
        if utc(now) < due:
            return Plan("WAITING", due)
        candidates = [
            item
            for item in live.values()
            if item.review.report.selection.topic == topic
            and canonical(item.event_id) not in answered
        ]
        if not candidates:
            return Plan("NO_MATCH", due)
        best = min(candidates, key=lambda item: (-millis(item.published_at), item.key))
        return Plan("READY", due, best.key)


@dataclass
class AnonymousCounter:
    """In-memory local rehearsal. Receipts hold only opaque operation IDs and expiry."""

    counts: Counter = field(default_factory=Counter)
    receipts: dict[str, int] = field(default_factory=dict)

    def record(
        self,
        operation: str,
        expires: datetime,
        item: Listing,
        version: str,
        when: datetime,
        choice: int,
        reason: int,
    ) -> Grade | None:
        result = grade(item, version, when, choice, reason)
        if self.count_once(operation, expires, item, version, when):
            return result
        return None

    def count_once(
        self, operation: str, expires: datetime, item: Listing, version: str, when: datetime
    ) -> bool:
        """Commit an already validated result. The caller serializes the local transaction."""
        current = millis(when)
        self.receipts = {k: v for k, v in self.receipts.items() if v > current}
        if not operation or current >= millis(expires):
            raise Hold("STALE_OPERATION")
        _require_question(item, version, when)
        if operation in self.receipts:
            return False
        self.receipts[operation] = millis(expires)
        self.counts[item.review.report.selection.topic] += 1
        return True
