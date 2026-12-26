"""A read-only hint for the owner. Never move an issue or reserve a slot."""

from pjt03.common.clock import millis, morning_times
from pjt03.daily import early
from pjt03.daily.approval import proof_binding
from pjt03.daily.publication import prepare_issue
from pjt03.daily.retention import _can_extend


def suggest_reserve(desk, rows, items):
    """Keep at least one separately approved candidate for this morning."""
    now = desk.now()
    day = early.issue_date(now, desk.permit.purpose)
    limit = desk.publication_limit(day)
    if limit is None:
        return
    release, cutoff = morning_times(day)
    if now > cutoff or not early.carry_limit(day, desk.permit.purpose, desk.permit.until):
        return

    key = day.isoformat()
    visible = {item["id"]: item for item in items}
    fresh = [
        row
        for row in rows
        if row["sk"] in visible
        and row["due"] == key
        and not row.get("listed")
        and row["published_at"] <= millis(release)
        and early.carry_deadline(row)
        and row.get("proof_binding") == proof_binding(row)
    ]
    if not fresh:
        return

    # An approval from a previous edition can still compete, but a stale or
    # invalid approval cannot cover today's issue. Use the publication rules.
    approved = [
        row
        for row in rows
        if row["sk"] in visible
        and row["state"] == "APPROVED"
        and not row.get("expired")
        and not row.get("listed")
        and row["due"] <= key
        and type(row.get("approved_at")) is int
        and row["approved_at"] <= millis(now)
        and desk._usable(row, at=release)
    ]
    preview, _ = prepare_issue(approved, {}, release, desk.permit.grant, limit=limit)
    if not preview["ids"]:
        return

    # Prefer material without a response deadline, then the newest source.
    fresh.sort(key=lambda r: (bool(r.get("deadline")), -r["published_at"], r["sk"]))
    for row in fresh:
        if _can_extend(desk.store, row, row["carry_until"]):
            visible[row["sk"]]["reserve_suggestion"] = True
            return
