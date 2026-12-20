"""U01–U03 for published editions and isolated, unapproved development snapshots."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import Enum, auto
from secrets import token_urlsafe
from threading import Lock

from pjt03.common.clock import JST, Clock
from pjt03.common.config import digest, encoded
from pjt03.delivery.edition import Book, Listing
from pjt03.editorial.selection import Hold
from pjt03.learning.practice import AnonymousCounter, Profile, grade, present
from pjt03.reader import views
from pjt03.reader.contract import ApiError, validate, validate_query
from pjt03.reader.daily import DailyEntry, DailyShelf
from pjt03.reader.drafts import Draft, DraftShelf


class Role(Enum):
    """Resolved only by the trusted caller. A request never supplies its own role."""

    READER = auto()
    REVIEW = auto()
    MONITOR = auto()


@dataclass(frozen=True)
class Operation:
    entry_id: str
    versions: tuple[str, str]
    expires: datetime
    role: Role


@dataclass(frozen=True)
class EventTicket:
    entry_id: str
    via: str | None
    expires: datetime


def _date(value: str | None) -> date | None:
    return None if value is None else date.fromisoformat(value)


def _page[T: (Listing, Draft)](
    book: Book | DraftShelf, entries: list[T], filters: dict
) -> tuple[list[T], str | None]:
    """Resume from the fixed edition order, even if its last visible item was withdrawn."""
    query = {k: v for k, v in filters.items() if k != "cursor"}

    def cursor_for(key: str) -> str:
        return digest(encoded(["page", key, query]))

    if "cursor" in filters:
        order = [e.key for day in sorted(book.editions, reverse=True) for e in book.editions[day]]
        for i, key in enumerate(order):
            if cursor_for(key) == filters["cursor"]:
                remaining = set(order[i + 1 :])
                entries = [e for e in entries if e.key in remaining]
                break
        else:
            raise ApiError(400, "INVALID_INPUT")
    return entries[:20], cursor_for(entries[19].key) if len(entries) > 20 else None


class Reader:
    """One local rehearsal with at most one pre-authorized fictional review profile."""

    def __init__(
        self,
        book: Book | DraftShelf | DailyShelf,
        clock: Clock,
        authorize: Callable[[], Role | None],
        *,
        links: Mapping[str, str] | None = None,
        profile: Profile | None = None,
    ):
        self.book = book
        self._local = isinstance(book, (DraftShelf, DailyShelf))
        self.clock = clock
        self._authorize = authorize
        self._issued: dict[str, Operation] = {}
        self._links = dict(links or {})
        self._profile = profile
        self._tickets: dict[str, EventTicket] = {}
        self._lock = Lock()
        self.counter = AnonymousCounter()

    def issued_operation(self, key: str) -> Operation:
        """Return an immutable snapshot for the persistence adapter."""
        with self._lock:
            return self._issued[key]

    def restore_operation(self, key: str, operation: Operation) -> None:
        """Restore a bound receipt. answer() still verifies expiry, role and versions."""
        with self._lock:
            self._issued[key] = operation

    def _role(self) -> Role:
        role = self._authorize()
        if role is None:
            raise ApiError(401, "UNAUTHORIZED")
        if not isinstance(role, Role) or (role is Role.REVIEW and self._profile is None):
            raise ApiError(403, "FORBIDDEN")
        if (
            self._local
            and role is not Role.READER
            and not (isinstance(self.book, DailyShelf) and role is Role.MONITOR)
        ):
            raise ApiError(403, "FORBIDDEN")
        return role

    def _read(self, entry_id: str, now: datetime) -> Listing | Draft | DailyEntry:
        item = self.book.read(entry_id, now)
        if item is None:
            raise ApiError(404, "UNAVAILABLE")
        return item

    def news(self, /, **filters) -> dict:
        self._role()
        validate_query("/news", filters)
        start, end = _date(filters.get("since")), _date(filters.get("through"))
        if start and end and start > end:
            raise ApiError(400, "INVALID_INPUT")
        now = self.clock.now()
        if isinstance(self.book, DailyShelf):
            return self.book.news(filters)
        today = now.astimezone(JST).date()
        entries = self.book.find(
            now,
            query=filters.get("q", "").strip(),
            lecture=filters.get("lecture_no"),
            since=start,
            through=end,
        )
        total = len(entries)
        entries, cursor = _page(self.book, entries, filters)
        # Only states available in the fixture Book. Search results never set today's status.
        edition = self.book.editions.get(today)
        visible = self.book.find(now, since=today, through=today)
        updated = max((entry.published_at for entry in visible), default=None)
        if self._local:
            status, updated = "PENDING", None
        elif visible:
            status = "PUBLISHED"
        elif edition is None or (edition and all(e.published_at > now for e in edition)):
            status = "PENDING"
        else:
            status = "WITHHELD" if edition else "EMPTY"
        data = {
            "status": status,
            "updated_at": updated.isoformat() if updated else None,
            "total": total,
            "items": [views.card(entry) for entry in entries],
            "next_cursor": cursor,
        }
        validate("NewsPage", data)
        checked = self.clock.now()
        if any(not entry.visible(checked) for entry in [*entries, *visible]):
            raise ApiError(404, "UNAVAILABLE")
        return data

    def _expire(self, now: datetime) -> None:
        for key in [k for k, op in self._issued.items() if op.expires <= now]:
            del self._issued[key]
            self.counter.receipts.pop(key, None)
        for key in [k for k, ticket in self._tickets.items() if ticket.expires <= now]:
            del self._tickets[key]

    def detail(self, entry_id: str, **params) -> dict:
        role = self._role()
        validate("Id", entry_id, request=True)
        validate_query("/news/{entry_id}", params)
        with self._lock:
            now = self.clock.now()
            self._expire(now)
            item = self._read(entry_id, now)
            versions = views.versions(item)
            expected = item.current_question
            expires = now + timedelta(minutes=15)
            token = token_urlsafe(24) if role is Role.READER and not self._local else None
            operation = None
            if role is not Role.MONITOR and item.can_answer(now):
                key = token_urlsafe(24)
                operation = {"operation_id": key, "operation_expires_at": expires.isoformat()}
            data = views.detail(item, now, event_token=token, operation=operation)
            checked = self.clock.now()
            if (
                not item.visible(checked)
                or expected != item.current_question
                or versions != views.versions(item)
                or ("question" in data and not item.can_answer(checked))
            ):
                raise ApiError(404, "UNAVAILABLE")
            if token:
                via = params.get("via")
                verified = via if via and self._links.get(via) == entry_id else None
                self._tickets[token] = EventTicket(entry_id, verified, expires)
            if operation and data["kind"] == "exercise":
                self._issued[key] = Operation(entry_id, versions, expires, role)
            return data

    def answer(self, question_id: str, submission: dict) -> dict:
        with self._lock:
            role = self._role()
            if role is Role.MONITOR:
                raise ApiError(403, "FORBIDDEN")
            validate("Id", question_id, request=True)
            validate("Submission", submission, request=True)
            now = self.clock.now()
            self._expire(now)
            item = self._read(submission["entry_id"], now)
            version = item.question_id
            versions = (submission["entry_version"], submission["question_version"])
            if (
                question_id != views.question_id(item)
                or not item.can_answer(now)
                or versions != views.versions(item)
            ):
                raise ApiError(409, "STALE_QUESTION")
            key = submission["operation_id"]
            op = self._issued.get(key)
            if op is None or op.entry_id != item.key or op.versions != versions:
                raise ApiError(409, "OPERATION_EXPIRED")
            if op.role is not role:
                raise ApiError(403, "FORBIDDEN")
            try:
                view = present(item.report.question, version)
                pair = view.original(submission["choice"], submission["reason"])
                if role is Role.REVIEW:
                    return self._review_answer(key, op, item, version, now, pair)
                result = grade(item, version, now, *pair)
                data = views.feedback(item, result, already_counted=key in self.counter.receipts)
                if self._local:
                    checked = self.clock.now()
                    if not item.can_answer(checked):
                        raise Hold("STALE_QUESTION")
                    if checked >= op.expires:
                        raise Hold("STALE_OPERATION")
                    return data
                self.counter.count_once(key, op.expires, item, version, self.clock.now())
            except Hold as error:
                if not item.visible(self.clock.now()):
                    raise ApiError(404, "UNAVAILABLE") from None
                if error.reason == "STALE_OPERATION":
                    raise ApiError(409, "OPERATION_EXPIRED") from None
                raise ApiError(409, "STALE_QUESTION") from None
            return data

    def _review_answer(
        self,
        key: str,
        op: Operation,
        item: Listing,
        version: str,
        now: datetime,
        pair: tuple[int, int],
    ) -> dict:
        profile = self._profile
        if profile is None:
            raise ApiError(403, "FORBIDDEN")
        attempt = profile.prepare_answer(key, item, version, now, *pair)
        data = views.feedback(item, attempt.result, already_counted=key in profile.history)
        checked = self.clock.now()
        if checked >= op.expires:
            raise Hold("STALE_OPERATION")
        if not item.can_answer(checked) or item.question_id != version:
            raise Hold("STALE_QUESTION")
        profile.history[key] = attempt
        return data
