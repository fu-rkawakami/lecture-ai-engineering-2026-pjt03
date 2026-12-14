"""Purpose-specific cs.CL snapshots. Only a complete, grant-bound run is visible."""

import re
from datetime import datetime, timedelta
from time import monotonic
from uuid import uuid4

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.collection.feed import normalize
from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, EPOCH, JST, millis, utc
from pjt03.common.config import digest, encoded
from pjt03.daily.harvest import DAILY_START, EXTENDED_END, Harvest, HarvestError, _source, fetch
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.run_control.policy import LEASE_MS, MAX_ATTEMPTS, WAIT_REVIEW_MS, next_tick

PK = "INBOX#cs.CL"
DAY = timedelta(days=1)
MIN_INTERVAL_MS = 3000
META = ("event_id", "title", "url", "version", "published_at", "description_hash", "fetched_at")


def _check(store, purpose, grant):
    if (
        purpose not in ("daily", "candidate", "rehearsal")
        or store.settings.purpose != purpose
        or not isinstance(grant, str)
        or not re.fullmatch("[0-9a-f]{64}", grant)
    ):
        raise HarvestError("PURPOSE_DENIED", block=True)


def carry_forward(store: Store, previous_state: dict) -> None:
    """Import only source-wide stop/interval controls, never material or run keys."""
    if store.settings.purpose not in ("candidate", "daily", "rehearsal"):
        raise HarvestError("PURPOSE_DENIED", block=True)
    state = store.get(PK, "STATE") or dict(pk=PK, sk="STATE")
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
            yield row


def _snapshot(store, run, grant):
    if run["grant"] != grant or run["purpose"] != store.settings.purpose:
        raise HarvestError("PURPOSE_DENIED", block=True)
    if run["status"] != "DONE":
        raise HarvestError("RECOVERY_UNAVAILABLE")
    rows = []
    for page in store.query(PK, "ITEM#" + run["day"] + "#"):
        if page["grant"] != grant:
            raise HarvestError("PURPOSE_DENIED", block=True)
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
        )
        grouped.setdefault(row["event_id"], []).append(story)
    return Harvest((Event(k, tuple(v)) for k, v in grouped.items()), run["held"])


def _finish_error(store, state, run, attempt, exc, guard):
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
    again = (
        exc.reason == "TEMPORARY_FAILURE"
        and not stop
        and run["attempt_no"] < MAX_ATTEMPTS
        and retry < run["deadline"]
    )
    attempt.update(status="UNKNOWN" if unknown else "SETTLED", reason=exc.reason)
    run.update(
        status="WAITING" if again else "FAILED", reason=exc.reason, retry_at=retry if again else 0
    )
    store.commit(run, state, attempt, guard=guard)
    raise HarvestError(exc.reason, retry_at=run["retry_at"], block=stop) from None


def _collect(store, now, purpose, grant, extended, revalidate):
    def check():
        if revalidate is not None:
            try:
                revalidate()
            except Exception:
                raise HarvestError("PERMISSION_CHANGED", block=True) from None

    began = monotonic()
    try:
        local = utc(now).astimezone(JST)
    except ValueError, AttributeError, TypeError:
        raise HarvestError("PURPOSE_DENIED", block=True) from None
    slot = local.replace(hour=18, minute=0, second=0, microsecond=0)
    overnight = local < slot
    if overnight:
        slot -= DAY
    midnight = slot.replace(hour=0) + DAY
    expiry = midnight + timedelta(hours=7, minutes=15)
    daily = purpose != "candidate"
    if daily:
        floor = DAILY_START if purpose == "daily" else EXTENDED_END + timedelta(days=1)
        start, end = max(floor, slot - 7 * DAY), midnight
        if purpose == "rehearsal" and slot >= DAILY_START:
            raise HarvestError("WINDOW_CLOSED")
    else:
        start, end = CANDIDATE_START, EXTENDED_END if extended else CANDIDATE_END
    # One closing snapshot covers the six hours after the final 18:00 run.
    # Its publication window is still half-open, even on a retry.
    closing = not daily and end <= local < end + timedelta(hours=1)
    if closing:
        slot = end
        midnight = end + timedelta(hours=1)
        overnight = False
    if (not closing and not start <= slot < end) or (overnight and (not daily or local >= expiry)):
        raise HarvestError("WINDOW_CLOSED")

    day = ("CLOSE#" if closing else "") + slot.date().isoformat()
    at = millis(local)

    def current():
        return at + int((monotonic() - began) * 1000)

    state = store.get(PK, "STATE") or dict(pk=PK, sk="STATE", next_allowed_at=0)
    run = store.get(PK, "RUN#" + day)
    if run and (run["grant"] != grant or run["purpose"] != purpose):
        raise HarvestError("PURPOSE_DENIED", block=True)
    if state.get("blocked"):
        raise HarvestError(state["blocked_reason"], block=True)
    if run and run["status"] == "DONE":
        if daily and current() >= millis(expiry):
            raise HarvestError("WINDOW_CLOSED")
        return _resume(store, run, grant, local, start, end)
    if state.get("active"):
        if at < state["lease_until"]:
            raise HarvestError("LEASE_BUSY", retry_at=state["lease_until"])
        # The previous process died after reserving a request. Never blindly resend.
        old = store.get(PK, state["active"])
        pending = store.get(PK, old["attempt_key"])
        pending.update(status="UNKNOWN", reason="OUTCOME_UNKNOWN")
        old.update(status="FAILED", reason="OUTCOME_UNKNOWN")
        state.update(active="", blocked=True, blocked_reason="OUTCOME_UNKNOWN")
        store.commit(state, old, pending)
        raise HarvestError("OUTCOME_UNKNOWN", block=True)
    if overnight:
        raise HarvestError("WINDOW_CLOSED")
    if run and run["status"] != "WAITING":
        raise HarvestError(run.get("reason", "WINDOW_CLOSED"))
    until = max(state.get("next_allowed_at", 0), run.get("retry_at", 0))
    if at < until:
        raise HarvestError("WAITING", retry_at=until)

    owner = uuid4().hex
    attempt_no = run.get("attempt_no", 0) + 1
    sent = current()
    if sent + MIN_INTERVAL_MS >= millis(midnight) or attempt_no > MAX_ATTEMPTS:
        raise HarvestError("WINDOW_CLOSED")
    attempt = dict(pk=PK, sk=f"TRY#{day}#{attempt_no}", started_at=sent, status="RESERVED")
    run.update(
        pk=PK,
        sk="RUN#" + day,
        day=day,
        purpose=purpose,
        grant=grant,
        status="CALLING",
        owner=owner,
        lease_until=sent + LEASE_MS,
        attempt_no=attempt_no,
        attempt_key=attempt["sk"],
        deadline=millis(midnight),
    )
    state.update(
        active=run["sk"], lease_until=run["lease_until"], next_allowed_at=sent + MIN_INTERVAL_MS
    )
    store.commit(state, run, attempt)

    def guard():
        check = current()
        if check >= run["lease_until"]:
            raise HarvestError("LEASE_LOST")
        return owner, check

    try:
        if guard()[1] + MIN_INTERVAL_MS >= run["deadline"]:
            raise HarvestError("WINDOW_CLOSED")
        check()
        events = fetch(local, start=start, end=end, purpose=purpose)
        check()
        if current() >= run["deadline"]:
            raise HarvestError("WINDOW_CLOSED")
    except HarvestError as exc:
        _finish_error(store, state, run, attempt, exc, guard())

    received = current()
    state["next_allowed_at"] = max(state["next_allowed_at"], received + MIN_INTERVAL_MS)
    rows = list(_rows(events, purpose, received))
    # A page holds at most 32 bounded records. An incomplete set is never visible.
    for n in range(0, len(rows), 32):
        page = dict(pk=PK, sk=f"ITEM#{day}#{n:08d}", grant=grant, items=rows[n : n + 32])
        if daily:
            page["expires_at"] = millis(expiry) // 1000
        try:
            check()
        except HarvestError as exc:
            _finish_error(store, state, run, attempt, exc, guard())
        store.commit(
            run, page, guard=guard(), active_grant=grant if revalidate is not None else None
        )
    run.update(
        status="DONE",
        held=getattr(events, "held", 0),
        count=len(rows),
        snapshot_hash=digest(encoded(rows)),
        reason="",
        retry_at=0,
    )
    if purpose == "rehearsal":
        # Retain only the version-free exclusion keys until this purpose is revoked.
        run["paper_ids"] = sorted({r["version"].rsplit("v", 1)[0] for r in rows})
    attempt.update(status="SETTLED", reason="DONE")
    state["active"] = ""
    store.commit(
        run,
        state,
        attempt,
        guard=guard(),
        active_grant=grant if purpose == "rehearsal" and revalidate is not None else None,
    )
    return events if daily else Harvest([], run["held"])


def collect(
    store: Store, now: datetime, *, purpose: str, grant: str, extended=False, revalidate=None
) -> list[Event]:
    """Single scheduled wake-up. Caller validates grant scope, expiry and revocation."""
    _check(store, purpose, grant)
    if type(extended) is not bool or (extended and purpose != "candidate"):
        raise HarvestError("PURPOSE_DENIED", block=True)
    try:
        return _collect(store, now, purpose, grant, extended, revalidate)
    except Conflict:
        raise HarvestError("STORE_CONFLICT") from None
