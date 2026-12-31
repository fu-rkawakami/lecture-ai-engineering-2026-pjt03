"""Per-version decisions for a local operator rehearsal. No storage or posting here."""

from dataclasses import dataclass, field
from datetime import datetime

from pjt03.common.clock import millis
from pjt03.common.config import digest, encoded
from pjt03.editorial.selection import Hold
from pjt03.editorial.workflow import Report


class _Unset:
    pass


_UNSET = _Unset()


@dataclass(frozen=True)
class Action:
    at: int
    operation: str
    article_id: str
    question_id: str | None
    reason: str


@dataclass
class Review:
    report: Report
    actions: list[Action] = field(default_factory=list, init=False)
    _article: Action | None = field(default=None, init=False)
    _question: Action | None = field(default=None, init=False)
    closed: bool = field(default=False, init=False)
    _edition: int = field(default=1, init=False)
    _quiz: int = field(default=1, init=False)

    @property
    def article_id(self) -> str:
        return digest(encoded([self._edition, self.report.article_version]))

    @property
    def question_id(self) -> str | None:
        version = self.report.question_version
        if version is None:
            return None
        return digest(encoded([self.article_id, self._quiz, version]))

    @property
    def article_ok(self) -> int | None:
        if self._article and self._article.article_id == self.article_id:
            return self._article.at
        return None

    @property
    def question_ok(self) -> int | None:
        if self._question and self._question.question_id == self.question_id:
            return self._question.at
        return None

    def _audit(self, action: str, when: datetime, reason: str) -> Action:
        stamp = millis(when)
        if self.actions and self.actions[-1].at > stamp:
            raise Hold("INVALID_TIME")
        if not reason.strip():
            raise Hold("REASON_REQUIRED")
        record = Action(stamp, action, self.article_id, self.question_id, reason)
        self.actions.append(record)
        return record

    def approve_article(
        self, expected: str, when: datetime, reason: str, *, confirmed_topic_gap=False
    ):
        if self.closed or self.report.status != "READY" or expected != self.article_id:
            raise Hold("NOT_READY")
        # This local rehearsal has no per-warning review interface.
        if self.report.proof and self.report.proof.warnings:
            raise Hold("REVIEW_REQUIRED")
        if self.report.selection.topic is None and not confirmed_topic_gap:
            raise Hold("NO_TOPIC")
        self.report.confirm(when, "edit")
        if self.article_ok is None:
            self._article = self._audit("APPROVE_ARTICLE", when, reason)

    def approve_question(self, expected: str, when: datetime, reason: str):
        if (
            self.closed
            or self.report.status != "READY"
            or not expected
            or self.report.question_issue
            or expected != self.question_id
        ):
            raise Hold("NOT_READY")
        self.report.confirm(when, "edit")
        if self.question_ok is None:
            self._question = self._audit("APPROVE_QUESTION", when, reason)

    def close(self, expected: str, when: datetime, reason: str, *, reject=False):
        if self.closed or expected != self.article_id:
            raise Hold("REVISION_MISMATCH")
        self._audit("REJECT" if reject else "HIDE", when, reason)
        self.closed = True
        self._article = self._question = None

    def revise(
        self,
        expected: str,
        new: Report,
        when: datetime,
        reason: str,
        expected_question: str | None | _Unset = _UNSET,
    ):
        if new.status != "READY" or new.event.event_id != self.report.event.event_id:
            raise Hold("NOT_READY")
        if self.article_id != expected:
            raise Hold("REVISION_MISMATCH")
        changed = self.closed or new.article_version != self.report.article_version
        if (not changed and expected_question is _UNSET) or (
            expected_question is not _UNSET and expected_question != self.question_id
        ):
            raise Hold("REVISION_MISMATCH")
        if not changed and self.report.question_version == new.question_version:
            raise Hold("UNCHANGED")
        self._audit("REVISE_ARTICLE" if changed else "REVISE_QUESTION", when, reason)
        self._quiz += 1
        self._question = None
        if changed:
            self._article = None
            self._edition += 1
        self.closed = False
        self.report = new
