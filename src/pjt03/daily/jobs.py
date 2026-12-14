"""Single scheduler entry. It never serves HTTP or decides on behalf of the editor."""

from collections import Counter
from datetime import time, timedelta
from uuid import uuid4

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import CANDIDATE_END, JST, millis
from pjt03.common.config import DailyLedger
from pjt03.daily.calls import Calls, Pause
from pjt03.daily.desk import MAX_AGE, Desk, minute
from pjt03.daily.harvest import DAILY_START, EXTENDED_END, HarvestError
from pjt03.daily.inbox import collect
from pjt03.daily.retention import expire
from pjt03.editorial.checks import copied
from pjt03.editorial.paper_pilot import edit_events
from pjt03.editorial.selection import Hold
from pjt03.run_control.policy import LEASE_MS


def _night(desk, day):
    key = day.isoformat()
    store = desk.store
    permit = desk.permit
    run = store.get("NIGHT", key) or dict(pk="NIGHT", sk=key, grant=permit.grant)
    if run["grant"] != permit.grant:
        raise Hold("PERMISSION_CHANGED")
    now = desk.now()
    if run.get("state") in ("DONE", "PARTIAL", "FAILED"):
        return run
    if millis(now) < max(run.get("until", 0), run.get("retry_at", 0)):
        return dict(state="WAITING")
    run.update(state="RUNNING", owner=uuid4().hex, until=millis(now) + LEASE_MS)
    store.commit(run)
    try:
        permit.check(desk.now())
        events = collect(store, desk.now(), purpose="daily", grant=permit.grant)
        release = minute(day, 7)
        eligible = {
            e.event_id: e
            for e in events
            if e.event_id not in permit.excluded
            and 0 <= millis(release) - e.lead.published_at <= MAX_AGE
            and not store.get("NEWS", e.event_id)
            and not store.get("REVIEW", e.event_id)
        }
        run.update(received=len(events), skipped=len(events) - len(eligible), invalid=events.held)
        rows = edit_events(eligible.values(), permit.grant, release, Calls(desk, day), refill=True)
        counts = Counter()
        for row in rows:
            if millis(desk.now()) >= run["until"]:
                raise Pause("TIME_SLICE")
            permit.check(desk.now())
            event = eligible[row["event_id"]]

            if row["status"] == "DRAFT" and copied(
                "\n".join(event.lead.facts), row["selection"]["reason"]
            ):
                row.update(status="HELD", reason="COPY_REVIEW")
            counts[row["status"]] += 1
            if row["status"] == "DRAFT":
                desk.enqueue(day, event, row)
            else:
                store.commit(
                    dict(
                        pk="REVIEW",
                        sk=event.event_id,
                        day=key,
                        grant=permit.grant,
                        title=event.lead.title,
                        version=event.lead.version,
                        selection=row.get("selection"),
                        state=row["status"],
                        reason=row["reason"],
                    )
                )
        run.update(
            state="PARTIAL" if events.held or counts["HELD"] else "DONE",
            counts=dict(counts),
            reason="",
        )
    except HarvestError as exc:
        run.update(
            state="WAITING" if exc.retry_at and not exc.block else "FAILED",
            retry_at=exc.retry_at,
            reason=exc.reason,
        )
    except Pause as exc:
        run.update(state="WAITING", reason=exc.reason)
    run.update(until=0, finished=millis(desk.now()))
    store.commit(run)
    return run


def _monitor(desk):
    now = desk.now()
    key = now.date().isoformat()
    row = desk.store.get("MONITOR", key)
    if row:
        return row
    issue = desk.store.get("ISSUE", key)
    items, _ = desk.listing()
    ids = [item["id"] for item in items if item["date"] == key]
    ok = bool(
        issue
        and not issue["partial"]
        and ids == issue["ids"]
        and issue["at"] <= millis(minute(now.date(), 7, 15))
    )
    row = dict(
        pk="MONITOR",
        sk=key,
        state="OK" if ok else "CHECK_REQUIRED",
        published=len(ids),
        at=millis(now),
    )
    desk.store.commit(row)
    return row


def tick(store, clock, permit):
    now = clock.now().astimezone(JST)
    if type(store.settings) is not DailyLedger or store.settings.purpose != permit.purpose:
        raise Hold("PURPOSE_DENIED")
    binding = store.get("SETUP", "READY")
    if binding and (binding.get("revoked") or binding.get("grant") != permit.grant):
        raise Hold("PERMISSION_CHANGED")
    expire(store, now)
    if millis(now) >= permit.until:
        expire(store, now, revoke=True)
        return dict(state="EXPIRED")
    permit.check(now)
    if permit.purpose == "candidate":
        end = EXTENDED_END if permit.extended else CANDIDATE_END
        if now.hour < 18 and not end <= now < end + timedelta(hours=1):
            return dict(state="IDLE")
        collect(store, now, purpose="candidate", grant=permit.grant, extended=permit.extended)
        return dict(state="COLLECTED")
    if now < DAILY_START.replace(hour=18):
        return dict(state="IDLE")
    desk = Desk(store, clock, permit)
    try:
        if now.hour >= 18 or now.time() < time(6, 45):
            return _night(desk, now.date() + timedelta(days=int(now.hour >= 18)))
        if time(7) <= now.time() < time(7, 15):
            issue = desk.publish()
            return dict(
                state="PUBLISHED" if issue["ids"] else "NO_PUBLICATION",
                published=len(issue["ids"]),
                partial=issue["partial"],
            )
        if time(7, 15) <= now.time():
            return _monitor(desk)
        return dict(state="IDLE")
    except Conflict:
        return dict(state="CONFLICT")
