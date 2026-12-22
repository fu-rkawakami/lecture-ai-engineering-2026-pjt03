"""One operator-only spot check per delivery day, independent of publication and scoring."""

from collections import Counter
from datetime import date

from pjt03.collection.feed import ARXIV_ABS_PATH
from pjt03.common.clock import JST, millis
from pjt03.daily import early, pipeline
from pjt03.daily.desk import Desk, minute
from pjt03.editorial.selection import Hold, exact, exclusion_key


def delivery_day(now, purpose):
    return early.issue_date(now.astimezone(JST), purpose).isoformat()


def _eligible(row):
    return (
        row["state"] == "EXCLUDED"
        and row["reason"] == "NOT_RELEVANT"
        and (row.get("selection") or {}).get("strength") == "該当なし"
    )


def _deferred(row):
    return row["state"] == "DEFERRED" and row["reason"] == "DRAFT_LIMIT"


def _records(store, grant, now):
    # Expired rows can still exist until DynamoDB removes them. An occupied
    # check key must never turn into a second writable sample for the same day.
    reviews = [r for r in store.query("REVIEW", "") if r.get("grant") == grant and _valid(r, now)]
    checks = {r["sk"]: r for r in store.query("INSPECTION", "")}
    return reviews, checks


def _valid(row, now):
    return "expires_at" not in row or row["expires_at"] * 1000 > millis(now)


def _samples(rows, checks, grant, now):
    """One sample per issue. A recorded decision pins the event, even after a refresh."""
    samples = {}
    for row in rows:
        if not _eligible(row):
            continue
        day = row["day"]
        check = checks.get(day)
        if check is not None:
            if (
                check.get("grant") == grant
                and _valid(check, now)
                and check["event_id"] == row["sk"]
            ):
                samples[day] = (row, check)
        elif "inspected_at" not in row and (
            day not in samples or _key(row) < _key(samples[day][0])
        ):
            samples[day] = (row, None)
    return samples


def _key(row):
    return exclusion_key(
        row["day"], row["sk"], row.get("ai_category") is True, row["selection"]["proximity"]
    )


def _item(row):
    path = "/abs/" + row["version"]
    return dict(
        id=row["sk"],
        version=row["revision"],
        title=row["title"],
        url="https://arxiv.org" + path if ARXIV_ABS_PATH.fullmatch(path) else "",
        reason=row["selection"]["reason"],
        priority=not _key(row)[0],
    )


def _read(desk: Desk):
    now = desk.now()
    desk.check(now)
    day = delivery_day(now, desk.permit.purpose)
    grant = desk.permit.grant
    if desk.permit.purpose == "early":
        day = min(day, early.LAST.date().isoformat())

    # Read completed nights first. Selection may checkpoint reviews across multiple invocations.
    states = {
        n["sk"]: n["state"]
        for n in desk.store.query("NIGHT", "")
        if n.get("grant") == grant and n["sk"] <= day and _valid(n, now)
    }
    ready = {k for k, state in states.items() if state in ("DONE", "PARTIAL")}
    alert = None
    if states.get(day) == "FAILED":
        alert = "failed"
    elif (
        day not in ready
        and now >= minute(date.fromisoformat(day), 6, 45)
        and (desk.permit.purpose != "early" or day > early.START.date().isoformat())
    ):
        alert = "overdue"
    rows, checks = _records(desk.store, grant, now)
    samples = _samples([r for r in rows if r["day"] in ready], checks, grant, now)
    entries = [
        dict(
            day=issue,
            item=_item(target),
            result=dict(mistaken=check["mistaken"], seconds=check["seconds"]) if check else None,
        )
        for issue, (target, check) in sorted(samples.items(), reverse=True)
    ]
    results = [entry["result"] for entry in entries if entry["result"]]
    # Retain the current-issue fields for clients still running the previous bundle.
    current = next((entry for entry in entries if entry["day"] == day), None)
    status = "waiting" if day not in ready else "empty"
    if current:
        status = "done" if current["result"] else "pending"
    summary = dict(
        day=day,
        status=status,
        entries=entries,
        selection_alert=alert,
        excluded=sum(r["day"] == day and _eligible(r) for r in rows) if day in ready else 0,
        deferred=sum(r["day"] == day and _deferred(r) for r in rows),
        item=current and current["item"],
        result=current and current["result"],
        totals=dict(
            targets=len(entries),
            checked=len(results),
            mistaken=sum(c["mistaken"] for c in results),
            seconds=sum(c["seconds"] for c in results),
        ),
    )
    desk.check(desk.now())
    return summary, rows, samples


def report_metrics(store, grant, now):
    reviews, checks = _records(store, grant, now)
    samples = _samples(reviews, checks, grant, now)
    counts = Counter(r["day"] for r in reviews if _eligible(r))
    deferred = Counter(r["day"] for r in reviews if _deferred(r))

    def metrics(day, state):
        ready = state in {"DONE", "PARTIAL"} and day <= delivery_day(now, "early")
        check = samples[day][1] if ready and day in samples else None
        return dict(
            excluded=counts[day] if ready else None,
            deferred=deferred[day] if ready else None,
            inspect_targets=int(day in samples) if ready else None,
            inspect_checked=int(bool(check)) if ready else None,
            inspect_mistaken=int(check["mistaken"]) if check else None,
            inspect_seconds=check["seconds"] if check else None,
        )

    return metrics


def dashboard(desk):
    summary, rows, _ = _read(desk)
    reviews = [
        dict(
            day=r["day"],
            title=r["title"],
            state=r["state"],
            **(pipeline.premise_view(r, r["reason"]) if r["state"] == "HELD" else {}),
            reason=r["selection"]["reason"] if _eligible(r) else r["reason"],
            **(
                {"check_origin": r["check_origin"]}
                if r.get("check_origin") in ("judge", "validation")
                else {}
            ),
        )
        for r in sorted(rows, key=lambda r: r["day"], reverse=True)
        if r["state"] != "DRAFT"  # A retained retry record is no longer a hold.
    ]
    return summary, reviews


def record(desk, data):
    exact(data, "day id version mistaken seconds")
    if (
        type(data["day"]) is not str
        or type(data["mistaken"]) is not bool
        or type(data["seconds"]) is not int
        or not 0 <= data["seconds"] <= 7200
        or type(data["version"]) is not int
    ):
        raise ValueError
    _, _, samples = _read(desk)
    target, checked = samples.get(data["day"], (None, None))
    now = desk.now()
    if (
        target is None
        or checked is not None
        or not _valid(target, now)
        or target["sk"] != data["id"]
        or target["revision"] != data["version"]
    ):
        raise Hold("REVISION_MISMATCH")
    # CAS the displayed review and reserve the day in the same grant-checked transaction.
    # No draft, decision, recommendation or model request is created.
    target["inspected_at"] = millis(now)
    desk._commit(
        target,
        dict(
            pk="INSPECTION",
            sk=data["day"],
            expires_at=min(
                target.get("expires_at", desk.permit.until // 1000), desk.permit.until // 1000
            ),
            grant=desk.permit.grant,
            event_id=target["sk"],
            reviewed_revision=data["version"],
            mistaken=data["mistaken"],
            seconds=data["seconds"],
            at=millis(now),
        ),
    )
