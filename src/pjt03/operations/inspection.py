"""One operator-only spot check per delivery day, independent of publication and scoring."""

from collections import Counter

from pjt03.collection.feed import ARXIV_ABS_PATH
from pjt03.common.clock import JST, millis
from pjt03.daily import early
from pjt03.daily.desk import Desk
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


def _records(store, grant):
    reviews = [r for r in store.query("REVIEW", "") if r.get("grant") == grant]
    checks = {r["sk"]: r for r in store.query("INSPECTION", "") if r.get("grant") == grant}
    return reviews, checks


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
    closed = desk.permit.purpose == "early" and day > early.LAST.date().isoformat()
    if closed:
        day = early.LAST.date().isoformat()

    # Read completed nights first. Selection may checkpoint reviews across multiple invocations.
    ready = {
        n["sk"]
        for n in desk.store.query("NIGHT", "")
        if n.get("grant") == grant and n["state"] in ("DONE", "PARTIAL") and n["sk"] <= day
    }
    rows, all_checks = _records(desk.store, grant)
    checks = {k: v for k, v in all_checks.items() if k in ready}
    candidates = [r for r in rows if r["day"] in ready and _eligible(r)]
    today = [r for r in candidates if r["day"] == day]
    checked = checks.get(day)
    target = (
        next((r for r in today if r["sk"] == checked["event_id"]), None)
        if checked
        else min(today, key=_key, default=None)
    )
    if closed:
        status = "closed"
        target = None
    elif day not in ready:
        status = "waiting"
    elif checked:
        status = "done"
    else:
        status = "pending" if target else "empty"
    summary = dict(
        day=day,
        status=status,
        excluded=len(today),
        deferred=sum(r["day"] == day and _deferred(r) for r in rows),
        item=_item(target) if target else None,
        result=dict(mistaken=checked["mistaken"], seconds=checked["seconds"]) if checked else None,
        totals=dict(
            targets=len({r["day"] for r in candidates}),
            checked=len(checks),
            mistaken=sum(c["mistaken"] for c in checks.values()),
            seconds=sum(c["seconds"] for c in checks.values()),
        ),
    )
    desk.check(desk.now())
    return summary, rows, target


def report_metrics(store, grant):
    reviews, checks = _records(store, grant)
    counts = Counter(r["day"] for r in reviews if _eligible(r))
    deferred = Counter(r["day"] for r in reviews if _deferred(r))

    def metrics(day, state):
        ready = state in {"DONE", "PARTIAL"}
        check = checks.get(day) if ready else None
        return dict(
            excluded=counts[day] if ready else None,
            deferred=deferred[day] if ready else None,
            inspect_targets=int(counts[day] > 0) if ready else None,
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
        type(data["mistaken"]) is not bool
        or type(data["seconds"]) is not int
        or not 0 <= data["seconds"] <= 7200
        or type(data["version"]) is not int
    ):
        raise ValueError
    summary, _, target = _read(desk)
    now = desk.now()
    if (
        summary["status"] != "pending"
        or data["day"] != summary["day"]
        or delivery_day(now, desk.permit.purpose) != data["day"]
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
            grant=desk.permit.grant,
            event_id=target["sk"],
            reviewed_revision=data["version"],
            mistaken=data["mistaken"],
            seconds=data["seconds"],
            at=millis(now),
        ),
    )
