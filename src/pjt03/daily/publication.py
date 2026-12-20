"""Prepare one issue and its transactional writes, without accessing the store."""

from collections.abc import Iterable
from datetime import date, datetime, time, timedelta

from pjt03.common.clock import millis, morning_times
from pjt03.daily.approval import approved_attachment, is_approved, question_approval
from pjt03.daily.early import MAX_AGE
from pjt03.editorial.selection import ISSUE_LIMIT, publication_rank

ISSUE = "ISSUE"


def _rank(row, scheduled_at):
    item = row["item"]
    return publication_rank(
        scheduled_at=scheduled_at,
        strength=item["strength"],
        deadline=row.get("deadline"),
        multi_route=row.get("multi_route", False),
        published_at=row["published_at"],
        url=item["url"],
        event_id=row["sk"],
    )


def prepare_issue(
    rows: Iterable[dict], night: dict, now: datetime, grant: str
) -> tuple[dict, list]:
    """Consume eligible row snapshots. Persist the returned changes together or not at all."""
    day = now.date()
    key = day.isoformat()
    release, close = morning_times(day)
    cutoff = millis(close)
    at = millis(now)
    ready = []
    attachments = []
    pending = stale = candidates = 0
    for row in rows:
        if attachment := approved_attachment(row):
            if (
                not attachment["activated_revision"]
                and attachment["scheduled_for"] == key
                and now.time() < time(7, 15)
                and attachment["approved_at"] <= cutoff
                and (not row.get("deadline") or row["deadline"] > at)
            ):
                row["question_approval"] = question_approval(
                    row, attachment["approved_at"], key, activated_revision=row["revision"] + 1
                )
                attachments.append(row)
            continue
        if row.get("carry_until") and day > date.fromisoformat(row["due"]) + timedelta(days=1):
            continue
        if (
            (row["due"] == key or row["due"] < key and row["state"] in ("APPROVED", "READY"))
            and row.get("ready_at", 0) <= cutoff
            and not row.get("listed")
            and 0 <= cutoff - row["published_at"] <= MAX_AGE
            and (row.get("deadline") or cutoff + 1) > cutoff
        ):
            candidates += 1
        if row["due"] > key or row["state"] not in (
            "APPROVED",
            "READY",
            "RECHECK",
            "REWRITE",
            "HELD",
        ):
            continue
        if not 0 <= at - row["published_at"] <= MAX_AGE or (row.get("deadline") or at + 1) <= at:
            stale += 1
        elif row["state"] != "APPROVED" or row["approved_at"] > cutoff or not is_approved(row):
            pending += 1
        else:
            ready.append(row)
    scheduled_at = millis(release)
    selected = sorted(ready, key=lambda r: _rank(r, scheduled_at))[:ISSUE_LIMIT]
    for rank, row in enumerate(selected, 1):
        row.update(state="PUBLISHED", listed=key, rank=rank, published_revision=row["revision"] + 1)
    partial = night.get("state") != "DONE" or night.get("grant") != grant
    issue = dict(
        pk=ISSUE,
        sk=key,
        at=at,
        grant=grant,
        ids=[r["sk"] for r in selected],
        seals=[r["seal"] for r in selected],
        pending=pending,
        candidates=candidates,
        cutoff=cutoff,
        stale=stale,
        carry=len(ready) - len(selected),
        partial=partial,
    )
    if attachments:
        issue["question_updates"] = [row["sk"] for row in attachments]
    return issue, selected + attachments
