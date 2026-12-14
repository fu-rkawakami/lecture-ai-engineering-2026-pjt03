"""Per-version decisions for a local operator rehearsal. No storage or posting here."""

from dataclasses import dataclass, field
from datetime import datetime

from pjt03.common.clock import millis
from pjt03.common.config import digest, encoded
from pjt03.editorial.selection import Hold
from pjt03.editorial.workflow import Report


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
    article_ok: int | None = field(default=None, init=False)
    question_ok: int | None = field(default=None, init=False)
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

    def _audit(self, action: str, when: datetime, reason: str):
        stamp = millis(when)
        if self.actions and self.actions[-1].at > stamp:
            raise Hold("INVALID_TIME")
        if not reason.strip():
            raise Hold("REASON_REQUIRED")
        self.actions.append(Action(stamp, action, self.article_id, self.question_id, reason))

    def approve_article(
        self, expected: str, when: datetime, reason: str, *, confirmed_topic_gap=False
    ):
        if self.closed or self.report.status != "READY" or expected != self.article_id:
            raise Hold("NOT_READY")
        if self.report.selection.topic is None and not confirmed_topic_gap:
            raise Hold("NO_TOPIC")
        for source in self.report.event.stories:
            source.verify(when)
        if self.article_ok is None:
            self._audit("APPROVE_ARTICLE", when, reason)
            self.article_ok = millis(when)

    def approve_question(self, expected: str, when: datetime, reason: str):
        if (
            self.closed
            or self.report.status != "READY"
            or not expected
            or self.report.question_issue
            or expected != self.question_id
        ):
            raise Hold("NOT_READY")
        if self.question_ok is None:
            self._audit("APPROVE_QUESTION", when, reason)
            self.question_ok = millis(when)

    def close(self, expected: str, when: datetime, reason: str, *, reject=False):
        if self.closed or expected != self.article_id:
            raise Hold("REVISION_MISMATCH")
        self._audit("REJECT" if reject else "HIDE", when, reason)
        self.closed = True
        self.article_ok = self.question_ok = None

    def revise(self, expected: str, new: Report, when: datetime, reason: str):
        if new.status != "READY" or new.event.event_id != self.report.event.event_id:
            raise Hold("NOT_READY")
        if self.article_id != expected:
            raise Hold("REVISION_MISMATCH")
        changed = self.closed or new.article_version != self.report.article_version
        if not changed and self.report.question_version == new.question_version:
            raise Hold("UNCHANGED")
        self._audit("REVISE_ARTICLE" if changed else "REVISE_QUESTION", when, reason)
        self._quiz += 1
        self.question_ok = None
        if changed:
            self.article_ok = None
            self._edition += 1
        self.closed = False
        self.report = new
