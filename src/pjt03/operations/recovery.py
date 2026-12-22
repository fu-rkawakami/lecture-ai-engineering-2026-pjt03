"""Owner-only catch-up of a confirmed empty issue. No event-provided data or clock."""

from collections import Counter
from datetime import timedelta

from pjt03.common.clock import millis
from pjt03.common.config import Hold, OperationsLedger, Source, digest, encoded
from pjt03.daily import early, quality
from pjt03.daily.calls import Calls, Pause, check_input
from pjt03.daily.desk import MAX_AGE, Desk, minute, occupied
from pjt03.daily.inbox import pk_for
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.editorial.paper_pilot import edit_events
from pjt03.operations import cloud_updates, discovery

SNAPSHOT = "EARLY_RECOVERY"
RECEIPT = "RECOVERY_RUN"


def _papers(desk, source_day, due, snapshot):
    store = desk.store
    original = store.get(pk_for("early"), "RUN#" + source_day.isoformat())
    now = desk.now()
    if (
        not original
        or original.get("status") != "DONE"
        or original.get("count") != 0
        or original.get("grant") != desk.permit.grant
        or snapshot.get("grant") != desk.permit.grant
        or snapshot.get("due") != due.isoformat()
        or snapshot.get("expires_at", 0) <= millis(now) // 1000
        or not snapshot.get("items")
        or snapshot.get("snapshot_hash") != digest(encoded(snapshot["items"]))
    ):
        raise Hold("RECOVERY_UNAVAILABLE")
    src = Source(
        early.SOURCE_ID,
        early.URL,
        feed_kind="daily",
        issue_weekdays=(0, 1, 2, 3, 4),
        policy_id=early.POLICY_ID,
        allow_description_hash=True,
        min_interval_s=3,
    )
    events = {}
    for row in snapshot["items"]:
        version = row["version"]
        pub = row["published_at"]
        if not (
            millis(minute(source_day, 0)) <= pub < millis(minute(source_day + timedelta(days=1), 0))
            and 0 <= millis(minute(due, 7)) - pub <= MAX_AGE
            and pub <= row["fetched_at"] <= millis(now)
        ):
            raise Hold("INVALID_PERMISSION")
        item = Story(
            row["url"],
            row["title"],
            pub,
            version,
            tuple(row["facts"]),
            Announcement("arXiv", version.rsplit("v", 1)[0], source_day, version, ""),
            src,
            row["description_hash"],
            ai_category=row.get("ai_category") is True,
        )
        event = Event(row["event_id"], (item,))
        check_input(event, desk.permit, now)
        if (
            event.event_id in events
            or store.get("NEWS", event.event_id)
            or store.get("REVIEW", event.event_id)
        ):
            raise Hold("RECOVERY_CONFLICT")
        events[event.event_id] = event
    return events


def check_window(desk, source_day, due, event, now, *, nomination=False):
    row = desk.store.get("EDITOR_CHECK" if nomination else RECEIPT, source_day.isoformat())
    if not (
        desk.store.settings == OperationsLedger("early")
        and desk.permit.purpose == "early"
        and source_day + timedelta(days=1) == now.date() == due - timedelta(days=1)
        and 8 <= now.hour < early.OPEN.hour - 1
        and row
        and row.get("state") == "RUNNING"
        and row["grant"] == desk.permit.grant
        and row["due"] == due.isoformat()
        and event.event_id in row["event_ids"]
    ):
        raise Pause("WINDOW_CLOSED")


def recover(store, clock, permit):
    desk = Desk(store, clock, permit)
    now = desk.now()
    if (
        store.settings != OperationsLedger("early")
        or not early.FIRST_RUN <= now < early.LAST
        or not 8 <= now.hour < early.OPEN.hour - 1
    ):
        raise Hold("WINDOW_CLOSED")
    desk.check(now)
    source_day = now.date() - timedelta(days=1)
    due = now.date() + timedelta(days=1)
    key = source_day.isoformat()
    if store.get(RECEIPT, key):
        return dict(state="DUPLICATE")
    data = store.get(SNAPSHOT, key)
    binding = store.get("SETUP", "READY")
    if (
        not data
        or not data.get("authorized")
        or not binding.get("discovery_plan")
        or data.get("authorized")
        != digest(
            encoded(
                [
                    permit.grant,
                    key,
                    due.isoformat(),
                    data.get("snapshot_hash"),
                    data.get("cloud_title", ""),
                ]
            )
        )
        or store.get("NIGHT", due.isoformat())
        or store.get("ISSUE", due.isoformat())
    ):
        raise Hold("PERMISSION_DENIED")
    papers = _papers(desk, source_day, due, data)
    receipt = dict(
        pk=RECEIPT,
        sk=key,
        due=due.isoformat(),
        grant=permit.grant,
        state="RUNNING",
        started=millis(now),
        snapshot_hash=data["snapshot_hash"],
        paper_ids=sorted(e.lead.version.rsplit("v", 1)[0] for e in papers.values()),
    )
    # Conditional first write prevents a second invocation from spending or enqueueing twice.
    store.commit(receipt, active_grant=permit.grant, setup_revision=binding["revision"])
    try:
        journal = discovery._journal(store, clock, due, permit, binding["discovery_plan"])
        try:
            products, senders = [], {}
            if title := data.get("cloud_title"):
                products, senders = cloud_updates.collect(desk, due, journal, recovery_title=title)
                if not products:
                    receipt["cloud_failure"] = "NO_MATCH"
        except (Hold, ValueError, OSError) as exc:
            receipt["cloud_failure"] = getattr(exc, "reason", "INVALID_FEED")
            products, senders = [], {}
        events = {**papers, **{e.event_id: e for e in products}}
        receipt["event_ids"] = sorted(events)
        store.commit(receipt, active_grant=permit.grant)
        paper = Calls(desk, due)
        for handler in (paper, *senders.values()):
            handler.recovery_day = source_day

        def invoke(event, stage, **fields):
            return senders.get(event.event_id, paper)(event, stage, **fields)

        def enqueue(row):
            eid = row["event_id"]
            event = events[eid]
            sender = senders.get(eid)
            info = dict(rights=sender.rights, version=event.lead.version) if sender else None
            desk.enqueue(due, event, row, release=info)

        def capture(event, draft, selection, reason):
            if event.event_id in papers:
                quality.save_hold(desk, due, event, draft, selection, reason)

        # Reserve the first available slot for an approved product announcement.
        # The same issue ledger enforces the combined cap even if a draft fails.
        saved = occupied(desk.rows(), due.isoformat())
        for label, group in (("products", products), ("papers", papers.values())):
            rows = edit_events(
                group,
                permit.grant,
                minute(due, 7),
                invoke,
                refill=not products or saved > 0,
                on_draft=enqueue,
                on_hold=capture,
                draft_limit=desk.issue_limit(due),
                already=saved,
                banned=permit.banned,
            )
            saved += sum(r["status"] == "DRAFT" for r in rows)
            receipt[label] = [
                dict(
                    event_id=r["event_id"],
                    state=r["status"],
                    reason=r["reason"],
                    question_issue=r.get("question_issue", ""),
                    origin=r.get("check_origin", ""),
                )
                for r in rows
            ]
            receipt[label + "_counts"] = dict(Counter(r["status"] for r in rows))
            store.commit(receipt, active_grant=permit.grant)
        receipt["state"] = "PARTIAL" if receipt.get("cloud_failure") else "DONE"
    except (Pause, Hold) as exc:
        receipt.update(state="PARTIAL", reason=exc.reason)
    receipt.update(finished=millis(desk.now()))
    store.commit(receipt, active_grant=permit.grant)
    return {
        k: v
        for k, v in receipt.items()
        if k in ("state", "products_counts", "papers_counts", "cloud_failure", "reason")
    }


def review_nomination(store, clock, permit, proposal_hash):
    """Review one editor proposal against a previously excluded, pinned Cloud note."""
    desk = Desk(store, clock, permit)
    now = desk.now()
    if (
        store.settings != OperationsLedger("early")
        or permit.purpose != "early"
        or not early.FIRST_RUN <= now < early.LAST
        or not 8 <= now.hour < early.OPEN.hour - 1
    ):
        raise Hold("WINDOW_CLOSED")
    desk.check(now)
    source_day = now.date() - timedelta(days=1)
    key = source_day.isoformat()
    due = now.date() + timedelta(days=1)
    previous = store.get(RECEIPT, key)
    if store.get("EDITOR_CHECK", key):
        return dict(state="DUPLICATE")
    proposal = store.get("CACHE", "EDITOR_PROPOSAL#" + key)
    binding = store.get("SETUP", "READY")
    marker = store.get("CLOUD_RECOVERY", due.isoformat())
    if not (
        previous.get("state") == "DONE"
        and previous.get("grant") == permit.grant
        and previous["due"] == due.isoformat()
        and proposal_hash == digest(encoded(proposal))
        and proposal.get("grant") == permit.grant
        and proposal["due"] == previous["due"]
        and proposal["expires_at"] * 1000 > millis(now)
        and proposal["checksum"] == marker.get("checksum")
        and proposal["checksum"]
        and proposal["selection"].get("strength") in ("強", "中")
        and any(
            x["event_id"] == proposal["event_id"]
            and x["state"] == "EXCLUDED"
            and x["reason"] == "NOT_RELEVANT"
            for x in previous.get("products", [])
        )
        and not store.get("NIGHT", due.isoformat())
        and not store.get("ISSUE", due.isoformat())
    ):
        raise Hold("PERMISSION_DENIED")
    saved = occupied(desk.rows(), due.isoformat())
    limit = desk.issue_limit(due)
    if saved >= limit:
        raise Hold("DRAFT_LIMIT")
    choice = cloud_updates.scope(binding, due)
    if not choice:
        raise Hold("PERMISSION_CHANGED")
    notes, senders = cloud_updates._resume(desk, due, *choice, marker)
    if len(notes) != 1 or notes[0].event_id != proposal["event_id"]:
        raise Hold("EVIDENCE_CHANGED")
    event = notes[0]
    sender = senders[event.event_id]
    sender.recovery_day = source_day
    sender.nomination = True
    receipt = dict(
        pk="EDITOR_CHECK",
        sk=key,
        grant=permit.grant,
        due=due.isoformat(),
        state="RUNNING",
        started=millis(now),
        event_ids=[event.event_id],
        proposal_hash=digest(encoded(proposal)),
    )
    store.commit(receipt, active_grant=permit.grant, setup_revision=binding["revision"])

    def invoke(item, stage, **fields):
        if stage in ("select", "article"):
            return proposal["selection" if stage == "select" else "article"]
        return sender(item, stage, **fields)

    def enqueue(row):
        sender.guard(event)
        if not desk.enqueue(
            due,
            event,
            row,
            release=dict(rights=sender.rights, version=event.lead.version, editor_proposal=True),
        ):
            raise Hold("RECOVERY_CONFLICT")

    try:
        (row,) = edit_events(
            notes,
            permit.grant,
            minute(due, 7),
            invoke,
            refill=False,
            draft_limit=limit,
            already=saved,
            on_draft=enqueue,
            banned=permit.banned,
        )
        receipt.update(
            state=row["status"],
            reason=row["reason"],
            origin=row.get("check_origin", ""),
            question_issue=row.get("question_issue", ""),
        )
    except (Hold, Pause) as exc:
        receipt.update(state="HELD", reason=exc.reason)
    receipt.update(finished=millis(desk.now()))
    store.commit(receipt, active_grant=permit.grant)
    return {
        k: v for k, v in receipt.items() if k in ("state", "reason", "origin", "question_issue")
    }
