"""Owner-only review for a frozen day. Never copy an earlier decision or call a model."""

from datetime import date, datetime, timedelta

from pjt03.common.config import Hold, digest, encoded
from pjt03.operations import retrospective
from pjt03.operations.manual_collection import BULLETINS, _key

LIMIT = 5


def require(condition):
    if not condition:
        raise Hold("REVIEW_REQUIRED")


def _row(run):
    return dict(
        pk="OWNER_PRODUCTS",
        sk="2026-12",
        owner=run.marker["owner"],
        grant=run.permit.grant,
        records={},
    )


def _review_key(run, day):
    return f"RUN#{run.marker['run_id']}#REVIEW#{day}"


def _match(collected, drafts, used):
    """Only exact frozen versions, ordered by source timestamp and stable event ID."""
    by_event = {d["event"]: (k, d) for k, d in drafts.items()}
    selected = []
    for name, group in collected["groups"].items():
        if name not in BULLETINS:
            continue
        for item in group["items"]:
            event = item["ref"]
            if event not in by_event or event in used:
                continue
            key, d = by_event[event]
            if (
                d["bulletin"] == name
                and d["url"] == item["url"]
                and d["date"] == item["day"]
                and digest(encoded(d["facts"])) == item["version"]
            ):
                selected.append((-datetime.fromisoformat(item["when"]).timestamp(), event, key))
    require(len({event for _, event, _ in selected}) == len(selected))
    return [k for _, _, k in sorted(selected)]


def stage(run, day: date):
    """Offline, one transaction per collection. Verify original pins, grants and evidence."""
    run.check()
    days = run.marker.get("reviews", {})
    require(
        day == run.day and str(day) in run.marker.get("collected_days", []) and str(day) not in days
    )
    collected = run.base.get("OWNER_PRODUCTS", _key(run, day))
    require(collected and collected["grant"] == run.permit.grant and collected["day"] == str(day))
    require(run.clock.now().timestamp() < collected["expires_at"] <= run.marker["expires_at"])
    original = _row(run)
    _, verified, revision = retrospective.prepare(run.base, run.clock, original)
    drafts = verified["copies"]
    used = {event for entry in days.values() for event in entry["events"]}
    ranked = _match(collected, drafts, used)
    require(ranked)
    keys = ranked[:LIMIT]
    until = min(verified["expires_at"], collected["expires_at"])
    sidecar = dict(
        verified,
        sk=_review_key(run, day),
        day=str(day),
        expires_at=until,
        copies={k: drafts[k] for k in keys},
    )
    stats = dict(matched=len(ranked), staged=len(keys))
    entry = dict(
        events=[drafts[k]["event"] for k in keys],
        order=keys,
        decisions={k: dict(state="READY") for k in keys},
        stats=stats,
        until=until,
    )
    run.check()
    require(run.clock.now().timestamp() < until)
    run.base.commit(
        dict(run.marker, reviews={**days, str(day): entry}),
        sidecar,
        active_grant=run.permit.grant,
        setup_revision=revision,
    )
    return stats


def _load(run):
    entry = run.marker.get("reviews", {}).get(str(run.day))
    if not entry or run.clock.now().timestamp() >= entry["until"]:
        return {}, None
    copy = run.base.get("OWNER_PRODUCTS", _review_key(run, run.day))
    require(copy and copy["day"] == str(run.day) and copy["expires_at"] == entry["until"])
    row = dict(_row(run), retrospective=entry["decisions"])
    records, revision = retrospective.available(run.base, run.clock, row, copy)
    run.check()
    return {k: records[k] for k in entry["order"] if k in records}, revision


def _id(run, key):
    return digest(encoded([run.marker["run_id"], str(run.day), key]))


def batch(run):
    records, _ = _load(run)
    issue = str(run.day + timedelta(days=1))
    items = [
        dict(
            rec["item"],
            id=_id(run, key),
            state=rec["state"],
            issue=issue,
            manual=True,
            route="公式フィード（照合済み原稿を再利用）",
        )
        for key, rec in records.items()
    ]
    run.check()
    return dict(version=run.marker["revision"], items=items)


def decide(run, body):
    """Only reserve for the next virtual morning. No publish or advance path here."""
    require(set(body) == {"id", "action", "confirmed", "version"} and body["confirmed"] is True)
    require(type(body["version"]) is int and body["version"] == run.marker["revision"])
    require(body["action"] in ("approve", "reject"))
    records, revision = _load(run)
    key = next((k for k in records if _id(run, k) == body["id"]), None)
    require(key and records[key]["state"] == "READY")
    entry = run.marker["reviews"][str(run.day)]
    decision = dict(
        state="APPROVED" if body["action"] == "approve" else "REJECTED",
        at=run.clock.now().isoformat(),
        issue=str(run.day + timedelta(days=1)),
    )
    updated = dict(entry, decisions={**entry["decisions"], key: decision})
    days = {**run.marker["reviews"], str(run.day): updated}
    run.check()
    require(run.clock.now().timestamp() < entry["until"])
    run.base.commit(
        dict(run.marker, reviews=days), active_grant=run.permit.grant, setup_revision=revision
    )
    return dict(ok=True)
