"""Offline cs.CL metadata projection for evaluation.order. Never invent a comparison set."""

from datetime import datetime

from pjt03.adapters.dynamo import Store
from pjt03.collection.feed import ARXIV_ABS_PATH
from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, millis
from pjt03.common.config import digest, encoded
from pjt03.daily.harvest import EXTENDED_END, HarvestError
from pjt03.daily.inbox import candidate_metadata
from pjt03.daily.policy import Permit
from pjt03.daily.route_outcomes import failure_causes
from pjt03.daily.scope import coverage


def _project(meta, at, end):
    version = meta["version"]
    match = ARXIV_ABS_PATH.fullmatch("/abs/" + version)
    published, fetched = meta["published_at"], meta["fetched_at"]
    if (
        match is None
        or match["version"] is None
        or meta["url"] != "https://arxiv.org/abs/" + version
        or type(published) is not int
        or type(fetched) is not int
        or not millis(CANDIDATE_START) <= published < end
        or not published <= fetched <= at
    ):
        raise HarvestError("RECOVERY_UNAVAILABLE")
    base = "https://arxiv.org/abs/" + match["paper_id"]
    event = digest(encoded(("source", base)))
    if meta["event_id"] != event:
        raise HarvestError("RECOVERY_UNAVAILABLE")
    return dict(
        canonical_url=base,
        event=event,
        version_id=version,
        source="arxiv_cs_cl",
        language="und",  # cs.CL is a subject, not a language.
        primary=True,
        published_at=published,
        fetched_at=fetched,
        usable=True,
        model_used=False,
    )


def candidate_input(store: Store, permit: Permit, now: datetime) -> dict:
    """Return the private order template. Attach actual comparison and development records."""
    if permit.purpose != "candidate" or store.settings.purpose != "candidate":
        raise HarvestError("PURPOSE_DENIED", block=True)
    permit.check(now)
    at = millis(now)
    end = millis(EXTENDED_END if permit.extended else CANDIDATE_END)
    rows = candidate_metadata(store, permit.grant)
    selected = []
    for meta in rows:
        row = _project(meta, at, end)
        if row["event"] not in permit.excluded:
            selected.append(row)
    selected.sort(key=lambda r: (r["canonical_url"], r["published_at"], r["version_id"]))
    permit.check(now)
    return dict(
        coverage=coverage(store, permit, now),
        sources=["arxiv_cs_cl"],
        extended=permit.extended,
        excluded_count=len(rows) - len(selected),
        development=[],
        candidates=selected,
    )


def _failures(issue, monitor, count, night):
    """Keep confirmed local faults even when an additional upstream failure is unresolved."""
    failures = failure_causes(night)
    if (
        issue.get("partial", True)
        and "unknown" not in failures
        and (night.get("reason") != "DISCOVERY_PARTIAL" or not failures)
    ):
        failures.append("unknown")
    if monitor.get("state") != "OK" or monitor.get("published") != count:
        if monitor.get("reason") in {
            "MONITOR_LATE",
            "WEB_UNREACHABLE",
            "WEB_LATE",
            "INDEX_MISMATCH",
            "READER_MISMATCH",
            "SEARCH_MISMATCH",
            "DETAIL_MISMATCH",
        }:
            if "internal" not in failures:
                failures.append("internal")
        elif not failures:
            failures.append("unknown")
    return failures


def operations_input(store, permit, now):
    """Reproduce Web-only delivery from the dated ISSUE and individual paid attempts."""
    from datetime import timedelta

    from pjt03.common.clock import EPOCH, JST
    from pjt03.daily.inbox import accepted_grants
    from pjt03.daily.web_check import confirmed_at
    from pjt03.evaluation import OPERATION

    if store.settings.purpose != "daily" or permit.purpose != "daily":
        raise HarvestError("PURPOSE_DENIED", block=True)
    permit.check(now)
    accepted_grants(store, permit.grant)
    days, charges, seen = {}, [], set()
    ledger = True
    totals = {}
    for day in OPERATION:
        issue = store.get("ISSUE", day)
        check = store.get("WEB_CHECK", day)
        confirmed = confirmed_at(issue, check)
        monitor = store.get("MONITOR", day)
        attempts = list(store.query("PROBE#" + day, "TRY#"))
        night = store.get("NIGHT", day)
        if not issue and not attempts and not monitor and not night:
            continue
        if not issue or "candidates" not in issue:
            ledger = False
        ids = issue.get("ids", [])
        duplicate = bool(seen.intersection(ids)) or len(ids) != len(set(ids))
        seen.update(ids)
        days[day] = dict(
            completed_at=(EPOCH + timedelta(milliseconds=confirmed)).astimezone(JST).isoformat()
            if confirmed is not None
            else None,
            web_confirmed=confirmed is not None,
            web_check_reason=check.get("reason", "MISSING"),
            web_attempts=check.get("attempts", 0),
            last_web_failure=check.get("last_failure"),
            listed_at=(EPOCH + timedelta(milliseconds=issue["at"])).astimezone(JST).isoformat()
            if issue
            else None,
            candidates=issue.get("candidates", len(ids)),
            published=len(ids),
            notified=False,
            duplicate=duplicate,
            errors=None,
            failures=_failures(issue, monitor, len(ids), night),
            route_outcomes=night.get("route_outcomes", {}),
            cutoff=issue.get("cutoff"),
            candidate_count_known="candidates" in issue,
            publication_seals=issue.get("seals", []),
            monitor=monitor.get("state", "MISSING"),
            monitor_reason=monitor.get("reason", "MISSING"),
        )
        for a in attempts:
            if a["simulated"]:
                raise HarvestError("PURPOSE_DENIED")
            actual = a.get("actual_micro_usd") if a["status"] == "SETTLED" else None
            spent = totals.get(a["cost_day"], 0)
            totals[a["cost_day"]] = spent + (actual or 0)
            if actual is None:
                ledger = False
            charges.append(
                dict(
                    id=digest(encoded([a["pk"], a["sk"]])),
                    delivery_day=day,
                    reserved_micro_usd=a["reserved_micro_usd"],
                    actual_micro_usd=actual,
                    provider=a["route"]["provider"],
                    stage=a["stage"],
                    cost_day=a["cost_day"],
                )
            )
    for d in ("2027-02-07", *OPERATION):
        total = store.get("PROBE_DAY#" + d, "TOTAL")
        if (
            total.get("spent_micro_usd", 0) != totals.get(d, 0)
            or total.get("reserved_micro_usd")
            or d in totals
            and not total
        ):
            ledger = False
    accepted_grants(store, permit.grant)
    permit.check(now)
    return dict(
        mode="measurement",
        operations=dict(
            days=days,
            charges=charges,
            web_only=True,
            ledger_complete=ledger and len(days) == len(OPERATION),
            infrastructure_micro_usd=None,
        ),
    )


def rehearsal_input(store, permit, now):
    from pjt03.daily.inbox import PK, accepted_grants

    if store.settings.purpose != "rehearsal" or permit.purpose != "rehearsal":
        raise HarvestError("PURPOSE_DENIED", block=True)
    permit.check(now)
    accepted_grants(store, permit.grant)
    papers = {
        paper
        for run in store.query(PK, "RUN#")
        if run["status"] == "DONE"
        for paper in run["paper_ids"]
    }
    accepted_grants(store, permit.grant)
    return dict(
        rehearsal=[dict(canonical_url="https://arxiv.org/abs/" + paper) for paper in sorted(papers)]
    )


def early_development(store: Store) -> list[dict[str, str]]:
    """Append to development before comparison selection and candidate exclusion."""
    from pjt03.common.config import OperationsLedger
    from pjt03.daily.inbox import pk_for
    from pjt03.daily.scope import source_event

    if store.settings != OperationsLedger("early") or store.table != store.settings.table:
        raise HarvestError("PURPOSE_DENIED", block=True)
    binding = store.get("SETUP", "READY")
    if not binding or binding.get("purpose") != "early":
        raise HarvestError("RECOVERY_UNAVAILABLE")
    urls = set()
    regular = [r for r in store.query(pk_for("early"), "RUN#") if r["status"] == "DONE"]
    for run in [*regular, *store.query("RECOVERY_RUN", "")]:
        for paper in run["paper_ids"]:
            url = "https://arxiv.org/abs/" + paper
            source_event(url)
            urls.add(url)
    return [dict(canonical_url=url) for url in sorted(urls)]
