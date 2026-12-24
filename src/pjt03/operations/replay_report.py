"""Read-only owner inspection. Trial candidates cannot enter the daily decision paths."""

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


def _draft(candidate, slot, plan, scopes, index, issue):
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


def report(store, clock):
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
        draft = _draft(candidate, slot, plan, scopes, order.index(day), day)
        until = min(
            until, candidate["expires_at"], candidate["body"]["rights"]["rule"]["until"] // 1000
        )
        row.update(status="passed", draft=draft)
    permit.check(clock.now())
    _check(
        binding["revision"] == store.get("SETUP", "READY")["revision"]
        and clock.now().timestamp() < until
    )
    return dict(until=until, rows=rows)
