"""Preparation of the purpose and exclusion boundary."""

from datetime import datetime, timedelta
from urllib.parse import urlsplit

from pjt03.collection.feed import ARXIV_ABS_PATH
from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, JST, millis
from pjt03.common.config import digest, encoded
from pjt03.daily import early
from pjt03.daily.harvest import DAILY_START, EXTENDED_END
from pjt03.daily.inbox import PK, accepted_grants
from pjt03.editorial.selection import Hold


def source_event(url):
    parsed = urlsplit(url)
    match = ARXIV_ABS_PATH.fullmatch(parsed.path)
    if (
        not match
        or parsed.scheme != "https"
        or parsed.netloc != "arxiv.org"
        or parsed.query
        or parsed.fragment
    ):
        raise Hold("INVALID_SOURCE_URL")
    return digest(encoded(("source", "https://arxiv.org/abs/" + match["paper_id"])))


def exclusions(records, purpose):
    """Input consists of original records. Never interpret a hash as an article ID."""
    names = {"development", "comparison"}
    if purpose == "early":
        names = {"development"}
    elif purpose != "candidate":
        names.add("evaluation")
    if purpose == "daily":
        names.add("rehearsal")
    compare = None
    if isinstance(records, dict) and "compare" in records:
        from pjt03.evaluation import unseal
        from pjt03.evaluation.sampling import identity_hashes

        records = dict(records)
        compare = unseal(records.pop("compare"), "compare")
        for field, key in (("development", "development_ids"), ("comparison", "excluded_ids")):
            hashes = set().union(*(identity_hashes(r) for r in records.get(field, [])))
            if hashes != set(compare[key]):
                raise Hold("EXCLUSION_MISMATCH")
    if not isinstance(records, dict) or set(records) != names:
        raise Hold("MISSING_EXCLUSIONS")
    manifest = {}
    ids = set()
    for name in sorted(names):
        rows = records[name]
        can_be_empty = (
            name == "rehearsal" or name == "comparison" and compare and not compare["groups"]
        )
        if not isinstance(rows, list) or (not rows and not can_be_empty):
            raise Hold("MISSING_EXCLUSIONS")
        subset = set()
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("canonical_url"), str):
                raise Hold("MISSING_EXCLUSIONS")
            subset.add(source_event(row["canonical_url"]))
        manifest[name] = dict(count=len(subset), sha256=digest(encoded(sorted(subset))))
        ids.update(subset)
    return dict(
        purpose=purpose,
        inputs=manifest,
        excluded_event_ids=sorted(ids),
        sha256=digest(encoded(sorted(ids))),
    )


def setup(permit, records, now):
    permit.check(now)
    return initial_binding(permit, records)


def initial_binding(permit, records):
    if permit.purpose == "candidate":
        # Allow the final hour of catch-up and a full day for an operator export.
        minimum = (EXTENDED_END if permit.extended else CANDIDATE_END) + timedelta(hours=25)
    elif permit.purpose == "early":
        minimum = early.STOP
        if permit.until != millis(minimum):
            raise Hold("PILOT_OVERLAP")
    elif permit.purpose == "rehearsal":
        minimum = DAILY_START.replace(hour=8)
        if permit.until > millis(DAILY_START.replace(hour=18)):
            raise Hold("PILOT_OVERLAP")
    else:
        minimum = datetime(2027, 2, 23, tzinfo=JST)
    if permit.until < millis(minimum):
        raise Hold("EXPORT_WINDOW_REQUIRED")
    manifest = exclusions(records, permit.purpose)
    if set(manifest["excluded_event_ids"]) != permit.excluded:
        raise Hold("EXCLUSION_MISMATCH")
    return dict(
        pk="SETUP",
        sk="READY",
        purpose=permit.purpose,
        grant=permit.grant,
        until=permit.until,
        sources=manifest["inputs"],
        exclusion_hash=manifest["sha256"],
        count=len(permit.excluded),
        limit=permit.limit,
        extended=permit.extended,
    )


def renew(store, previous, permit, records, now):
    """Local-only rollover. The fixed course window requires a separate operator decision."""
    if store.settings.env != "local":
        raise Hold("PURPOSE_DENIED")
    replacement = setup(permit, records, now)
    binding = store.get("SETUP", "READY")
    if (
        not binding
        or binding.get("revoked")
        or binding["purpose"] != permit.purpose
        or store.settings.purpose != permit.purpose
        or binding["grant"] != previous
        or previous == permit.grant
        or millis(now) >= binding.get("until", 0)
    ):
        raise Hold("PERMISSION_CHANGED")
    local = now.astimezone(JST)
    if not 8 <= local.hour < 17 or store.get(PK, "STATE").get("active"):
        raise Hold("UNSAFE_WINDOW")
    if any(r.get("active") for r in store.query("PROBE_PENDING", "")):
        raise Hold("OUTCOME_UNKNOWN")
    today = store.get("PROBE_DAY#" + local.date().isoformat(), "TOTAL")
    if today and today["limit_micro_usd"] != permit.limit:
        raise Hold("BUDGET_BLOCKED")
    if store.get("GRANT", permit.grant):
        raise Hold("RETIRED_GRANT")
    if permit.purpose == "candidate":
        if binding.get("extended") and not permit.extended:
            raise Hold("PERMISSION_CHANGED")
        if binding["exclusion_hash"] != replacement["exclusion_hash"]:
            raise Hold("EXCLUSION_MISMATCH")
        replacement["accepted_grants"] = binding.get("accepted_grants", []) + [previous]
    replacement["revision"] = binding["revision"]
    store.commit(replacement, dict(pk="GRANT", sk=previous, at=millis(now), successor=permit.grant))
    return dict(state="RENEWED", count=replacement["count"], grant=permit.grant)


def coverage(store, permit, now):
    """A missing scheduled run cannot be recovered from the list of successful runs."""
    end = EXTENDED_END if permit.extended else CANDIDATE_END
    slots = [
        CANDIDATE_START.replace(hour=18) + timedelta(days=n)
        for n in range((end - CANDIDATE_START).days)
    ] + [end]
    runs = {r["day"]: r for r in store.query(PK, "RUN#")}
    accepted = accepted_grants(store, permit.grant)
    days = []
    for at in slots:
        key = ("CLOSE#" if at == end else "") + at.date().isoformat()
        run = runs.get(key, {})
        if at > now:
            state = "FUTURE"
        elif not run:
            state = "MISSING"
        elif run.get("grant") not in accepted:
            state = "UNVERIFIED"
        elif run.get("status") != "DONE":
            state = run["status"]
        elif run.get("held"):
            state = "INCOMPLETE"
        elif run["count"] == 0:
            state = "ZERO"
        elif run.get("attempt_no", 1) > 1:
            state = "RECOVERED"
        else:
            state = "OK"
        days.append(
            dict(
                slot=at.isoformat(),
                state=state,
                count=run.get("count"),
                held=run.get("held"),
                attempts=run.get("attempt_no", 0),
            )
        )
    return dict(
        slots=days,
        complete=all(d["state"] in ("OK", "RECOVERED", "ZERO") for d in days),
        sha256=digest(encoded(days)),
    )
