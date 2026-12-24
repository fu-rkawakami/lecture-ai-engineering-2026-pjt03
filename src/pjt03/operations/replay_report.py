"""Internal development verification. Trial candidates cannot enter the daily decision paths."""

from datetime import date, timedelta

from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.desk import minute
from pjt03.discovery import bulletins
from pjt03.operations import bulletin_updates
from pjt03.operations.runtime import active
from pjt03.reader.contract import ApiError

PARTITION = "REPLAY#ONE#20261224"
EDITION = date(2026, 12, 25)
DEADLINE = int(minute(date(2026, 12, 27), 7, 15).timestamp())
ISSUES = tuple((date(2026, 12, 2) + timedelta(days=i)).isoformat() for i in range(23))


def _check(ok):
    if not ok:
        raise Hold("REVIEW_REQUIRED")


def _draft(candidate, slot, plan, scopes, index, issue, review):
    body = candidate["body"]
    _check(candidate["state"] == "UNAPPROVED" and digest(encoded(body)) == candidate["checksum"])
    name = body["source"]
    evidence = body["evidence"]
    scope = scopes.get(name)
    _check(scope and scope == body["rights"] and scope["key"] == plan["keys"][name])
    pin = digest(encoded(dict(issue=issue, name=name, row=evidence)))
    _check(body["issue"] == issue and slot["source"] == name and pin == plan["pins"][index])
    _check(slot["event"] == bulletins.identity(evidence))
    rule = scope["rule"]
    _check(evidence["url"].startswith(rule["prefix"]) and evidence["eligible"] is True)
    article = body["draft"]["article"]
    if review:
        selection = body["draft"]["selection"]
        return dict(
            bulletin=name,
            key=scope["key"],
            event=slot["event"],
            issue=issue,
            issuer=rule["issuer"],
            url=evidence["url"],
            date=evidence["day"],
            facts=evidence["facts"],
            license=rule["license"],
            article=article,
            **{k: selection[k] for k in ("primary", "related", "relation", "topic")},
        )
    return dict(
        title=article["title"],
        summary=article["summary"],
        explanation=article["explanation"],
        **{k: article[k] for k in ("detail", "example", "significance") if k in article},
        issuer=rule["issuer"],
        url=evidence["url"],
        day=evidence["day"],
        facts=evidence["facts"],
        license=rule["license"],
    )


def report(store, clock, *, review=False):
    now = clock.now()
    if store.settings.purpose != "early" or now.timestamp() >= DEADLINE:
        raise ApiError(404, "UNAVAILABLE")
    permit = active(store, now)
    plan = store.get(PARTITION, "PLAN")
    if not plan:
        raise ApiError(404, "UNAVAILABLE")
    binding = store.get("SETUP", "READY")
    scopes = bulletin_updates.scopes(binding, EDITION)
    until = min(DEADLINE, permit.until // 1000, plan["expires_at"])
    _check(plan["grant"] == permit.grant and now.timestamp() < until)
    base = store.get("REPLAY#SUPPLY", plan["baseline"])
    content = {k: base[k] for k in ("kind", "baseline", "since", "rows")}
    _check(base["grant"] == permit.grant and digest(encoded(content)) == plan["baseline"])
    _check([r["issue"] for r in base["rows"]] == list(ISSUES))
    until = min(until, base["expires_at"])
    order = plan["issues"]
    _check(len(order) == len(set(order)) == len(plan["pins"]) and set(order) <= set(ISSUES))
    slots = {r["sk"].removeprefix("DAY#"): r for r in store.query(PARTITION, "DAY#")}
    candidates = {
        r["sk"].removeprefix("CANDIDATE#"): r for r in store.query(PARTITION, "CANDIDATE#")
    }
    rows = []
    for data in base["rows"]:
        day = data["issue"]
        row = dict(
            issue=day,
            short=sum(data["72"].values()),
            week=sum(data["168"].values()),
            status="skipped",
        )
        rows.append(row)
        if day not in order:
            continue
        row["status"] = "pending"
        slot = slots.get(day)
        if not slot or slot["state"] != "DONE":
            continue
        _check(slot["grant"] == permit.grant)
        until = min(until, slot["expires_at"])
        reason = slot["report"]["result"]
        if reason != "REVIEW_REQUIRED":
            row["status"] = "excluded" if reason == "EXCLUDED" else "held"
            continue
        candidate = candidates.get(day)
        _check(candidate and candidate["grant"] == permit.grant)
        draft = _draft(candidate, slot, plan, scopes, order.index(day), day, review)
        until = min(
            until, candidate["expires_at"], candidate["body"]["rights"]["rule"]["until"] // 1000
        )
        row.update(status="passed", draft=draft)
    until = _expand(store, plan, slots, rows, scopes, until, review)
    permit.check(clock.now())
    _check(
        binding["revision"] == store.get("SETUP", "READY")["revision"]
        and clock.now().timestamp() < until
    )
    return dict(until=until, rows=rows)


EXPANDED = "REPLAY#EXPANDED#20261224"


def _expand(store, plan, first, rows, scopes, until, review):
    """Merge only distinct attempts from the same frozen baseline, never the daily tables."""
    more = store.get(EXPANDED, "PLAN")
    if not more:
        return until
    grant = plan["grant"]
    _check(
        more["previous"] == PARTITION
        and more["grant"] == grant
        and more["baseline"] == plan["baseline"]
        and more["keys"] == plan["keys"]
    )
    events, pins, issues = more["events"], more["pins"], more["issues"]
    size = len(events)
    _check(
        0 < size <= 131
        and len(set(events)) == len(set(pins)) == size
        and len(pins) == len(issues) == size
        and set(issues) <= set(ISSUES)
        and not set(events).intersection(r.get("event") for r in first.values())
        and not set(pins).intersection(plan["pins"])
    )
    until = min(until, more["expires_at"])
    items = {r["sk"]: r for r in store.query(EXPANDED, "ITEM#")}
    copies = {r["sk"]: r for r in store.query(EXPANDED, "CANDIDATE#")}
    for row in rows:
        issue = row["issue"]
        status = row["status"]
        counts = dict(
            passed=int(status == "passed"),
            excluded=int(status == "excluded"),
            held=int(status == "held"),
            pending=int(status == "pending"),
            untried=0,
            drafts=[row.pop("draft")] if "draft" in row else [],
        )
        for i, day in enumerate(issues):
            if day != issue:
                continue
            item = items.get(f"ITEM#{i:03d}")
            if item is None:
                counts["pending"] += 1
                continue
            _check(item["grant"] == grant and item["event"] == events[i] and item["issue"] == day)
            until = min(until, item["expires_at"])
            if item["state"] != "DONE":
                counts["pending"] += 1
                continue
            reason = item["result"]
            if reason == "REVIEW_REQUIRED":
                candidate = copies.get(f"CANDIDATE#{i:03d}")
                _check(candidate and candidate["grant"] == grant)
                counts["drafts"].append(_draft(candidate, item, more, scopes, i, day, review))
                until = min(
                    until,
                    candidate["expires_at"],
                    candidate["body"]["rights"]["rule"]["until"] // 1000,
                )
                counts["passed"] += 1
            elif reason in ("DRAFT_LIMIT", "BUDGET"):
                counts["untried"] += 1
            elif reason == "EXCLUDED":
                counts["excluded"] += 1
            else:
                counts["held"] += 1
        counts["tested"] = counts["passed"] + counts["excluded"] + counts["held"]
        _check(
            counts["passed"] <= 5
            and counts["tested"] + counts["pending"] + counts["untried"] <= row["week"]
        )
        row["expanded"] = counts
    return until
