"""Read-only December evidence for the owner. No client-supplied dates or selectors."""

from datetime import date, datetime, timedelta

from pjt03.common.clock import JST, millis, utc
from pjt03.daily import early, pipeline
from pjt03.daily.desk import minute
from pjt03.daily.inbox import pk_for
from pjt03.daily.jobs import TECHNICAL
from pjt03.daily.web_check import confirmed_at, matches_issue
from pjt03.editorial.selection import Hold
from pjt03.operations.insights import aggregate, settled_amount
from pjt03.operations.inspection import report_metrics
from pjt03.operations.report_files import export_files
from pjt03.run_control.costs import NEON, ROUTES

DATES = [
    (early.START + timedelta(days=i)).date().isoformat()
    for i in range(1, (early.LAST - early.START).days + 1)
]
REASONS = TECHNICAL | {
    "DISCOVERY_PARTIAL",
    "AWAITING_PRIMARY",
    "INDEX_MISMATCH",
    "DETAIL_MISMATCH",
    "SEARCH_MISMATCH",
    "ISSUE_CHANGED",
    "WEB_LATE",
    "WEB_UNREACHABLE",
    "WEB_UNCONFIRMED",
    "MONITOR_LATE",
    "MISSING_ISSUE",
    "PARTIAL",
    "FETCH_CONFIG_ERROR",
    "INVALID_FEED",
    "STALE_ISSUE",
    "EMPTY_UNCONFIRMED",
    "WINDOW_CLOSED",
    "STORE_UNAVAILABLE",
    "WAITING",
    "TIME_SLICE",
    "LEASE_LOST",
    "LEASE_BUSY",
    "STORE_CONFLICT",
}
MODELS = {r.model for r in ROUTES.values()} | {NEON.model}


def stamp(at):
    return (
        datetime.fromtimestamp(at / 1000, JST).isoformat(timespec="seconds")
        if type(at) is int
        else None
    )


def model_counts(attempts):
    models = {}
    for a in attempts:
        route = a.get("route") or {}
        name, effort = route.get("model"), route.get("effort")
        label = "UNKNOWN"
        if isinstance(name, str) and name in MODELS:
            level = effort if effort in ("low", "medium", "high") else "不明"
            label = f"{name} ({level})"
        m = models.setdefault(label, dict(calls=0, spent=0, pending=0))
        m["calls"] += 1
        amount = settled_amount(a)
        if amount is None:
            m["pending"] += 1
        else:
            m["spent"] += amount
    return models


def outcome(now, day, night, issue, monitor, check):
    # Wait for the last permitted 07:15 scheduler invocation before calling a day missing.
    if now < minute(day, 7, 15) or (not monitor and now < minute(day, 7, 18)):
        return "PENDING"
    if not night or not issue or not monitor:
        return "MISSING"
    if (
        night.get("state") != "DONE"
        or issue.get("partial") is not False
        or monitor.get("state") != "OK"
        or not isinstance(issue.get("ids"), list)
        or monitor.get("published") != len(issue["ids"])
        or type(monitor.get("at")) is not int
        or type(check.get("attempts")) is not int
        or check["attempts"] < 1
        or confirmed_at(issue, check) is None
        or not millis(minute(day, 7, 15)) <= monitor["at"] < millis(minute(day, 7, 16))
    ):
        return "CHECK_REQUIRED"
    return "RECOVERED" if check["attempts"] > 1 else "OK"


def report(store, clock, permit):
    if permit.purpose != "early" or store.settings.purpose != "early":
        raise Hold("PURPOSE_DENIED")
    now = utc(clock.now()).astimezone(JST)
    permit.check(now)
    pk = pk_for("early")
    starts = {r["sk"]: r.get("started_at") for r in store.query(pk, "TRY#")}
    runs = {r["day"]: r for r in store.query(pk, "RUN#") if r["grant"] == permit.grant}
    checks = {r["sk"]: r for r in store.query("WEB_CHECK", "")}

    inspection = report_metrics(store, permit.grant, now)

    def detail(row, night, issue, monitor, attempts):
        day = date.fromisoformat(row["day"])
        run = runs.get((day - timedelta(days=1)).isoformat(), {})
        check = checks.get(row["day"], {})
        if not matches_issue(issue, check):
            check = {}
        reason = night.get("reason") or monitor.get("reason") or check.get("last_failure")
        state = row["state"]
        models = model_counts(attempts)
        row.update(
            status=outcome(now, day, night, issue, monitor, check),
            state=state if state in {"DONE", "PARTIAL", "RUNNING", "WAITING", "FAILED"} else None,
            monitor=row["monitor"] if row["monitor"] in {"OK", "CHECK_REQUIRED"} else None,
            reason=reason if reason in REASONS else "OTHER" if reason else None,
            started_at=stamp(starts.get(run.get("attempt_key"))),
            fetches=run.get("attempt_no"),
            rss_count=run.get("count") if run.get("status") == "DONE" else None,
            pipeline=pipeline.measured(night) or {},
            generation_counts=night.get("generation_counts"),
            check_error_counts=night.get("check_error_counts"),
            validation_counts=night.get("validation_counts"),
            attempts=check.get("attempts"),
            published_at=stamp(issue.get("at")) if issue else None,
            checked_at=stamp(confirmed_at(issue, check)),
            models=models,
            **inspection(row["day"], state),
            pending=sum(m["pending"] for m in models.values()) if night else None,
        )

    result = aggregate(store, DATES, permit.grant, detail=detail)
    days = result["days"]
    as_of = now.isoformat(timespec="seconds")
    csv, markdown = export_files(days, result["quality"], as_of)
    permit.check(clock.now())
    return dict(
        as_of=as_of,
        csv=csv,
        markdown=markdown,
        due=sum(d["status"] != "PENDING" for d in days),
        missing=sum(d["status"] == "MISSING" for d in days),
    )
