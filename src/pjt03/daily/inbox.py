"""Purpose-specific arXiv snapshots. Only a complete, grant-bound run is visible."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from time import monotonic
from typing import Never
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError

from pjt03.adapters.dynamo import Conflict, Row, Store
from pjt03.collection.feed import normalize
from pjt03.common.clock import EPOCH, JST, millis
from pjt03.common.config import digest, encoded
from pjt03.common.diagnostics import (
    emit_fetch_log,
    safe_elapsed_ms,
    trial_diagnostics,
)
from pjt03.common.rehearsal import bind_source_end
from pjt03.daily import early
from pjt03.daily.harvest import Harvest, HarvestError, _source, fetch
from pjt03.daily.window import CollectionWindow, collection_window
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.run_control.policy import LEASE_MS, MAX_ATTEMPTS, WAIT_REVIEW_MS, next_tick

PK = "INBOX#cs.CL"
PAGE_ITEMS = 32
MIN_INTERVAL_MS = 3000
META = ("event_id", "title", "url", "version", "published_at", "description_hash", "fetched_at")


def pk_for(purpose: str) -> str:
    if purpose == "early":
        return "INBOX#cs.IR"
    if purpose not in ("daily", "candidate", "rehearsal"):
        raise HarvestError("PURPOSE_DENIED", block=True)
    return PK


def _check(store, purpose, grant):
    pk_for(purpose)
    if (
        store.settings.purpose != purpose
        or not isinstance(grant, str)
        or not re.fullmatch("[0-9a-f]{64}", grant)
    ):
        raise HarvestError("PURPOSE_DENIED", block=True)


def carry_forward(store: Store, previous_state: dict) -> None:
    """Import only source-wide stop/interval controls, never material or run keys."""
    pk = pk_for(store.settings.purpose)
    state = store.get(pk, "STATE") or dict(pk=pk, sk="STATE")
    until = max(previous_state.get("next_allowed_at", 0), previous_state.get("retry_at", 0))
    if until > state.get("next_allowed_at", 0):
        state["next_allowed_at"] = until
    if previous_state.get("blocked") or previous_state.get("active"):
        state.update(
            blocked=True, blocked_reason=previous_state.get("blocked_reason", "OUTCOME_UNKNOWN")
        )
    store.commit(state)


def _rows(events, purpose, at):
    for event in events:
        for story in event.stories:
            row = dict(
                event_id=event.event_id,
                title=story.title,
                url=story.url,
                version=story.version,
                published_at=story.published_at,
                description_hash=story.description_hash,
                fetched_at=at,
            )
            if purpose != "candidate":
                row["facts"] = list(story.facts)
                if story.ai_category:
                    row["ai_category"] = True
            yield row


def _snapshot(store, run, grant):
    if run["grant"] != grant or run["purpose"] != store.settings.purpose:
        raise HarvestError("PURPOSE_DENIED", block=True)
    if run["status"] != "DONE":
        raise HarvestError("RECOVERY_UNAVAILABLE")
    rows = []
    for page in store.query(pk_for(run["purpose"]), "ITEM#" + run["day"] + "#"):
        if page["grant"] != grant:
            raise HarvestError("PURPOSE_DENIED", block=True)
        end = page.get("retention_until")
        for item in page["items"]:
            bind_source_end(item["event_id"], end)
        rows.extend(page["items"])
    if digest(encoded(rows)) != run["snapshot_hash"]:
        raise HarvestError("RECOVERY_UNAVAILABLE")
    return rows


def accepted_grants(store, grant):
    binding = store.get("SETUP", "READY")
    if binding and (binding.get("revoked") or binding.get("grant") != grant):
        raise HarvestError("PERMISSION_CHANGED", block=True)
    return {grant, *binding.get("accepted_grants", [])}


def candidate_metadata(store: Store, grant: str) -> list[dict]:
    """Read only approved fields of committed candidate issues, once per version."""
    _check(store, "candidate", grant)
    allowed = accepted_grants(store, grant)
    seen = {}
    for run in store.query(PK, "RUN#"):
        if run["status"] == "DONE" and run["grant"] in allowed:
            for row in _snapshot(store, run, run["grant"]):
                seen.setdefault(row["version"], {k: row[k] for k in META})
    return list(seen.values())


def _resume(store, run, grant, now, start, end):
    if run["purpose"] == "candidate":
        return Harvest([], run["held"])
    source = _source(now, start, end, run["purpose"])
    grouped = {}
    for row in _snapshot(store, run, grant):
        facts = tuple(row["facts"])
        if digest(normalize("\n".join(facts)).encode()) != row["description_hash"]:
            raise HarvestError("MATERIAL_UNAVAILABLE")
        version = row["version"]
        day = (EPOCH + timedelta(milliseconds=row["published_at"])).astimezone(JST).date()
        story = Story(
            row["url"],
            row["title"],
            row["published_at"],
            version,
            facts,
            Announcement("arXiv", version.rsplit("v", 1)[0], day, version, ""),
            source,
            row["description_hash"],
            ai_category=row.get("ai_category") is True,
        )
        grouped.setdefault(row["event_id"], []).append(story)
    return Harvest((Event(k, tuple(v)) for k, v in grouped.items()), run["held"])


def _finish_error(
    store,
    state,
    run,
    attempt,
    exc,
    guard,
    *,
    detail=None,
    elapsed_ms=None,
    purpose=None,
    target_day=None,
) -> Never:
    _, at = guard
    # Delta-seconds is measured from the response, not the reservation.
    wait = exc.retry_at + (at - attempt["started_at"]) if exc.retry_at else 0
    unknown = exc.reason == "OUTCOME_UNKNOWN"
    stop = unknown or exc.block or wait > at + WAIT_REVIEW_MS
    if stop:
        state.update(blocked=True, blocked_reason=exc.reason)
    state.update(
        active="", next_allowed_at=max(state["next_allowed_at"], at + MIN_INTERVAL_MS, wait)
    )
    retry = next_tick(at, state["next_allowed_at"])
    if run["purpose"] == "early" and "empty_attempt" in run:
        # Blank weekday feeds may be placeholders. Keep the last GET for
        # editorial time if a previous slot was missed or an HTTP error
        # consumed one attempt. Never shorten Retry-After.
        day = date.fromisoformat(run["day"])
        recheck = millis(datetime.combine(day, early.EMPTY_RECHECK, JST))
        if retry > recheck or run["attempt_no"] >= MAX_ATTEMPTS - 1:
            recheck = millis(datetime.combine(day, early.EDITORIAL, JST))
        retry = max(retry, recheck)
    again = (
        exc.reason in ("TEMPORARY_FAILURE", "STALE_ISSUE", "EMPTY_UNCONFIRMED")
        and not stop
        and run["attempt_no"] < MAX_ATTEMPTS
        and retry < run["deadline"]
    )
    attempt.update(status="UNKNOWN" if unknown else "SETTLED", reason=exc.reason)
    if detail is not None:
        attempt["detail"] = detail
    if elapsed_ms is not None:
        attempt["elapsed_ms"] = elapsed_ms
    run.update(
        status="WAITING" if again else "FAILED", reason=exc.reason, retry_at=retry if again else 0
    )
    store.commit(run, state, attempt, guard=guard)
    if detail is not None:
        emit_fetch_log(
            purpose=purpose or run.get("purpose"),
            target_day=target_day or run.get("day"),
            source_id="arxiv",
            status=attempt["status"],
            reason=exc.reason,
            detail=detail,
            attempt_no=run.get("attempt_no"),
            elapsed_ms=elapsed_ms,
        )
    raise HarvestError(exc.reason, retry_at=run["retry_at"], block=stop) from None


def _check_active(store: Store, state: Row, at: int, day: str) -> None:
    if not state.get("active"):
        return
    if at < state["lease_until"]:
        raise HarvestError("LEASE_BUSY", retry_at=state["lease_until"])
    # The previous process died after reserving a request. Never blindly resend.
    pk = pk_for(store.settings.purpose)
    old = store.get(pk, state["active"])
    if old.get("status") != "CALLING":
        # A concurrent final transaction may already have advanced both rows.
        raise Conflict()
    pending = store.get(pk, old["attempt_key"])
    if old.get("purpose") == "candidate" and pending.get("status") == "RECEIVED":
        pending.update(status="SETTLED", reason="STORE_UNAVAILABLE", detail="UNCLASSIFIED")
        old.update(status="FAILED", reason="STORE_UNAVAILABLE", retry_at=0)
        state.update(active="")
        store.commit(state, old, pending)
        emit_fetch_log(
            purpose=old.get("purpose"),
            target_day=old.get("day"),
            source_id="arxiv",
            status=pending["status"],
            reason=pending["reason"],
            detail="UNCLASSIFIED",
            attempt_no=old.get("attempt_no"),
            elapsed_ms=None,
        )
        if old["day"] == day:
            raise HarvestError("STORE_UNAVAILABLE")
        return
    pending.update(status="UNKNOWN", reason="OUTCOME_UNKNOWN", detail="UNCLASSIFIED")
    old.update(status="FAILED", reason="OUTCOME_UNKNOWN")
    state.update(active="", blocked=True, blocked_reason="OUTCOME_UNKNOWN")
    store.commit(state, old, pending)
    emit_fetch_log(
        purpose=old.get("purpose"),
        target_day=old.get("day"),
        source_id="arxiv",
        status=pending["status"],
        reason=pending["reason"],
        detail="UNCLASSIFIED",
        attempt_no=old.get("attempt_no"),
        elapsed_ms=None,
    )
    raise HarvestError("OUTCOME_UNKNOWN", block=True)


@dataclass(frozen=True, repr=False)
class _Request:
    """A single wake-up. Read elapsed time from the same origin through the final write."""

    store: Store
    window: CollectionWindow
    purpose: str
    grant: str
    revalidate: Callable[[], None] | None
    began: float

    @property
    def pk(self) -> str:
        return pk_for(self.purpose)

    def current(self) -> int:
        return millis(self.window.local) + int((monotonic() - self.began) * 1000)

    def check_permission(self, *, before_fetch=False) -> None:
        if self.revalidate is not None:
            try:
                self.revalidate()
            except HarvestError:
                raise
            except BotoCoreError, ClientError:
                # No unverified writes. Never replay a GET once its response has arrived.
                reason = "TEMPORARY_FAILURE" if before_fetch else "STORE_UNAVAILABLE"
                raise HarvestError(reason) from None
            except Exception:
                raise HarvestError("PERMISSION_CHANGED", block=True) from None

    def execute(self) -> list[Event]:
        window = self.window
        state = self.store.get(self.pk, "STATE") or dict(pk=self.pk, sk="STATE", next_allowed_at=0)
        run = self.store.get(self.pk, "RUN#" + window.day)
        if run and (run["grant"] != self.grant or run["purpose"] != self.purpose):
            raise HarvestError("PURPOSE_DENIED", block=True)
        if state.get("blocked"):
            raise HarvestError(state["blocked_reason"], block=True)
        if run.get("status") == "DONE":
            if window.expires_ms is not None and self.current() >= window.expires_ms:
                raise HarvestError("WINDOW_CLOSED")
            return _resume(self.store, run, self.grant, window.local, window.start, window.end)

        attempt = self.reserve(state, run)
        owner = run["owner"]

        def guard() -> tuple[str, int]:
            at = self.current()
            if at >= run["lease_until"]:
                raise HarvestError("LEASE_LOST")
            return owner, at

        with trial_diagnostics() as diag:
            started = monotonic()
            try:
                if guard()[1] + MIN_INTERVAL_MS >= run["deadline"]:
                    raise HarvestError("WINDOW_CLOSED")
                self.check_permission(before_fetch=True)
                events = fetch(
                    window.local, start=window.start, end=window.end, purpose=self.purpose
                )
                self.check_permission()
                if self.current() >= run["deadline"]:
                    raise HarvestError("WINDOW_CLOSED")
                if (
                    self.purpose == "early"
                    and isinstance(events, Harvest)
                    and events.feed_counts is not None
                ):
                    attempt["feed_counts"] = events.feed_counts
                    if events.confirm_empty and (
                        "empty_attempt" not in run or window.local.time() < early.EDITORIAL
                    ):
                        # Only a repeated blank at or after editorial time is final.
                        run.setdefault("empty_attempt", run["attempt_no"])
                        raise HarvestError("EMPTY_UNCONFIRMED")
            except HarvestError as exc:
                _finish_error(
                    self.store,
                    state,
                    run,
                    attempt,
                    exc,
                    guard(),
                    detail=diag.resolve_failure_detail(),
                    elapsed_ms=safe_elapsed_ms(started),
                    purpose=self.purpose,
                    target_day=window.day,
                )

            if self.purpose != "candidate":
                self.save(
                    state,
                    run,
                    attempt,
                    events,
                    guard,
                    diag=diag,
                    started_mono=started,
                )
                return events
            # The committed receipt distinguishes an interrupted DB write from
            # an uncertain HTTP request. It contains no RSS data.
            attempt.update(status="RECEIVED", received_at=self.current())
            self.store.commit(
                run,
                attempt,
                guard=guard(),
                active_grant=self.grant if self.revalidate is not None else None,
            )
            try:
                self.save(
                    state,
                    run,
                    attempt,
                    events,
                    guard,
                    diag=diag,
                    started_mono=started,
                )
            except BotoCoreError, ClientError:
                # Transactions can complete on the service even if the reply is lost.
                persisted = self.store.get(self.pk, run["sk"])
                if persisted.get("status") == "DONE" and persisted.get("grant") == self.grant:
                    return Harvest([], persisted["held"])
                current = self.store.get(self.pk, "STATE")
                if (
                    persisted.get("owner") != owner
                    or persisted.get("status") != "CALLING"
                    or current.get("active") != run["sk"]
                ):
                    raise Conflict() from None
                _finish_error(
                    self.store,
                    current,
                    persisted,
                    self.store.get(self.pk, attempt["sk"]),
                    HarvestError("STORE_UNAVAILABLE"),
                    guard(),
                    detail=diag.resolve_failure_detail(),
                    elapsed_ms=safe_elapsed_ms(started),
                    purpose=self.purpose,
                    target_day=window.day,
                )
            return Harvest([], run["held"])

    def reserve(self, state: Row, run: Row) -> Row:
        at = millis(self.window.local)
        _check_active(self.store, state, at, self.window.day)
        if self.window.resume_only:
            raise HarvestError("WINDOW_CLOSED")
        if run and run["status"] != "WAITING":
            raise HarvestError(run.get("reason", "WINDOW_CLOSED"))
        until = max(state.get("next_allowed_at", 0), run.get("retry_at", 0))
        if at < until:
            raise HarvestError("WAITING", retry_at=until)
        day = self.window.day
        owner = uuid4().hex
        attempt_no = run.get("attempt_no", 0) + 1
        sent = self.current()
        if sent + MIN_INTERVAL_MS >= self.window.deadline_ms or attempt_no > MAX_ATTEMPTS:
            raise HarvestError("WINDOW_CLOSED")
        attempt = dict(pk=self.pk, sk=f"TRY#{day}#{attempt_no}", started_at=sent, status="RESERVED")
        run.update(
            pk=self.pk,
            sk="RUN#" + day,
            day=day,
            purpose=self.purpose,
            grant=self.grant,
            status="CALLING",
            owner=owner,
            lease_until=sent + LEASE_MS,
            attempt_no=attempt_no,
            attempt_key=attempt["sk"],
            deadline=self.window.deadline_ms,
        )
        state.update(
            active=run["sk"], lease_until=run["lease_until"], next_allowed_at=sent + MIN_INTERVAL_MS
        )
        self.store.commit(
            state, run, attempt, active_grant=self.grant if self.revalidate is not None else None
        )
        return attempt

    def save(
        self,
        state: Row,
        run: Row,
        attempt: Row,
        events: list[Event],
        guard: Callable[[], tuple[str, int]],
        *,
        diag=None,
        started_mono=None,
    ) -> None:
        received = self.current()
        state["next_allowed_at"] = max(state["next_allowed_at"], received + MIN_INTERVAL_MS)
        rows = list(_rows(events, self.purpose, received))
        active_grant = self.grant if self.revalidate is not None else None
        # Pages are invisible until the final transaction marks the run DONE.
        for n in range(0, len(rows), PAGE_ITEMS):
            page = dict(
                pk=self.pk,
                sk=f"ITEM#{self.window.day}#{n:08d}",
                grant=self.grant,
                items=rows[n : n + PAGE_ITEMS],
            )
            if self.window.expires_ms is not None:
                page["expires_at"] = self.window.expires_ms // 1000
            try:
                self.check_permission()
            except HarvestError as exc:
                _finish_error(
                    self.store,
                    state,
                    run,
                    attempt,
                    exc,
                    guard(),
                    detail=diag.resolve_failure_detail() if diag is not None else None,
                    elapsed_ms=safe_elapsed_ms(started_mono),
                    purpose=self.purpose,
                    target_day=self.window.day,
                )
            self.store.commit(run, page, guard=guard(), active_grant=active_grant)
        elapsed_ms = safe_elapsed_ms(started_mono)
        run.update(
            status="DONE",
            held=getattr(events, "held", 0),
            count=len(rows),
            snapshot_hash=digest(encoded(rows)),
            reason="",
            retry_at=0,
        )
        if self.purpose in ("rehearsal", "early"):
            # Retain only the version-free exclusion keys until this purpose is revoked.
            run["paper_ids"] = sorted({r["version"].rsplit("v", 1)[0] for r in rows})
        attempt.update(status="SETTLED", reason="DONE")
        if elapsed_ms is not None:
            attempt["elapsed_ms"] = elapsed_ms
        state["active"] = ""
        self.store.commit(
            run,
            state,
            attempt,
            guard=guard(),
            active_grant=active_grant,
        )
        if diag is not None:
            emit_fetch_log(
                purpose=self.purpose,
                target_day=self.window.day,
                source_id="arxiv",
                status="DONE" if rows else "EMPTY",
                reason="",
                detail=None,
                attempt_no=run.get("attempt_no"),
                elapsed_ms=elapsed_ms,
            )


def collect(
    store: Store, now: datetime, *, purpose: str, grant: str, extended=False, revalidate=None
) -> list[Event]:
    """Single scheduled wake-up. Caller validates grant scope, expiry and revocation."""
    _check(store, purpose, grant)
    try:
        began = monotonic()
        window = collection_window(now, purpose, extended)
        return _Request(store, window, purpose, grant, revalidate, began).execute()
    except Conflict:
        raise HarvestError("STORE_CONFLICT") from None
