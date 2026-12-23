"""Build a small in-memory morning edition. Rendering always checks the current version."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from pjt03.common.clock import JST, millis, morning_times
from pjt03.common.config import ConfigError, Source, digest, encoded
from pjt03.daily.early import MAX_AGE, intake_age
from pjt03.editorial.review import Review
from pjt03.editorial.selection import ISSUE_LIMIT, Hold, fold, priority


@dataclass
class Listing:
    key: str
    review: Review
    article_id: str
    published_at: datetime
    question_id: str | None = None
    question_at: datetime | None = None

    def __post_init__(self) -> None:
        self._book: Book | None = None

    @property
    def report(self):
        return self.review.report

    @property
    def current_question(self) -> str | None:
        return self.review.question_id

    @property
    def event_id(self) -> str:
        return self.review.report.event.event_id

    def _published(self, now: datetime) -> bool:
        r = self.review
        if (
            r.closed
            or r.article_ok is None
            or r.article_id != self.article_id
            or millis(now) < millis(self.published_at)
        ):
            return False
        try:
            r.report.confirm(now, "web")
        except Hold, ConfigError:
            return False
        return True

    def visible(self, now: datetime) -> bool:
        if not self._published(now):
            return False
        return self._book is None or self._book._allows(self, now)

    def can_answer(self, now: datetime) -> bool:
        return bool(
            self.visible(now)
            and self.question_id
            and self.review.question_id == self.question_id
            and self.question_at
            and millis(now) >= millis(self.question_at)
            and self.review.question_ok is not None
        )

    def attach(self, cutoff: int, now: datetime):
        r = self.review
        if (
            self.visible(now)
            and r.question_ok is not None
            and r.question_ok <= cutoff
            and r.question_id != self.question_id
        ):
            self.question_id = r.question_id
            self.question_at = now


@dataclass
class Book:
    editions: dict[date, tuple[Listing, ...]] = field(default_factory=dict)

    aliases: dict[str, str] = field(default_factory=dict)
    freshness_hours: int | None = None
    deferred: dict[date, dict[str, str]] = field(default_factory=dict)
    # The rehearsal has immutable fixture sources. Bind Registry.current for a mutable catalog.
    source_current: Callable[[Source], bool] | None = None

    def __post_init__(self) -> None:
        self._bind()

    def _bind(self) -> None:
        for edition in self.editions.values():
            for item in edition:
                item._book = self

    def _first(self, now: datetime) -> dict[str, Listing]:
        first: dict[str, Listing] = {}
        for _, edition in sorted(self.editions.items()):
            for item in edition:
                item._book = self
                if item._published(now):
                    first.setdefault(self.canonical(item.event_id), item)
        return first

    def _allows(self, item: Listing, now: datetime) -> bool:
        return self._first(now).get(self.canonical(item.event_id)) is item

    def canonical(self, eid: str, extra: dict[str, str] | None = None) -> str:
        links = self.aliases if not extra else self.aliases | extra
        seen = set()
        while eid in links:
            if eid in seen or not eid or not links[eid]:
                raise Hold("INVALID_EVENT_MAP")
            seen.add(eid)
            eid = links[eid]
        return eid

    def link_events(self, changes: dict[str, str]) -> None:
        for old in changes:
            self.canonical(old, changes)
        self.aliases.update(changes)
        self._bind()

    def publish(self, now: datetime, reviews: Iterable[Review]) -> tuple[Listing, ...]:
        day = now.astimezone(JST).date()
        release, close = morning_times(day)
        cutoff = millis(close)
        if millis(now) < millis(release):
            raise Hold("TOO_EARLY")
        if day in self.editions:
            existing = self.editions[day]
            visible = tuple(self.find(now, since=day, through=day))
            return existing if visible == existing else visible
        reviews = tuple(
            r
            for r in reviews
            if not r.closed
            and r.article_ok is not None
            and r.article_ok <= cutoff
            and (
                self.source_current is None
                or all(self.source_current(s.source) for s in r.report.event.stories)
            )
        )
        changes = {}
        valid = []
        for r in reviews:
            try:
                r.report.confirm(now, "web")
            except Hold, ConfigError:
                continue
            valid.append(r)
            event = r.report.event
            for old in event.previous_ids:
                if changes.setdefault(old, event.event_id) != event.event_id:
                    raise Hold("INVALID_EVENT_MAP")
        self.link_events(changes)
        published = set()
        for item in self.find(now):
            item.attach(cutoff, now)
            published.add(self.canonical(item.event_id))
        candidates = []
        for r in valid:
            if self.canonical(r.report.event.event_id) in published:
                continue
            age_limit = (
                intake_age(day) if r.article_ok > millis(close - timedelta(days=1)) else MAX_AGE
            )
            if self.freshness_hours is not None:
                age_limit = self.freshness_hours * 3600_000
            if not 0 <= millis(now) - r.report.event.lead.published_at <= age_limit:
                self.deferred.setdefault(day, {})[r.article_id] = "FRESHNESS_REVIEW"
                continue
            try:
                r.report.confirm(now, "web")
                key = priority(r.report.selection, release)
                # Do not publish an already-expired alert on a delayed wake-up.
                priority(r.report.selection, now)
            except Hold, ConfigError:
                continue
            candidates.append((key, r.article_id, r))
        chosen = []
        for _, version, r in sorted(candidates, key=lambda x: x[:2]):
            eid = self.canonical(r.report.event.event_id)
            if eid in published:
                continue
            key = digest(encoded([day.isoformat(), eid, version]))
            chosen.append(Listing(key, r, version, now))
            published.add(eid)
            if len(chosen) == ISSUE_LIMIT:
                break
        self.editions[day] = tuple(chosen)
        self._bind()
        for item in chosen:
            item.attach(cutoff, now)
        return self.editions[day]

    def find(
        self,
        now: datetime,
        *,
        query="",
        lecture=None,
        since: date | None = None,
        through: date | None = None,
    ) -> list[Listing]:
        visible = []
        first = self._first(now)
        for day, edition in sorted(self.editions.items(), reverse=True):
            if (since and day < since) or (through and day > through):
                continue
            for item in edition:
                if first.get(self.canonical(item.event_id)) is not item:
                    continue
                report = item.review.report
                chosen = report.selection
                if lecture is not None and lecture not in (chosen.primary, *chosen.related):
                    continue
                if fold(query.strip()) in fold(report.article.title + " " + report.article.summary):
                    visible.append(item)
        return visible

    def notification_items(self, day: date, now: datetime) -> tuple[Listing, ...]:
        """Final recheck of a not-yet-sent digest. No network or delivery claim."""
        eligible = []
        for item in self.find(now, since=day, through=day):
            try:
                item.review.report.confirm(now, "slack")
            except Hold, ConfigError:
                continue
            eligible.append(item)
        return tuple(eligible)

    def read(self, key: str, now: datetime) -> Listing | None:
        return next((i for i in self.find(now) if i.key == key), None)
