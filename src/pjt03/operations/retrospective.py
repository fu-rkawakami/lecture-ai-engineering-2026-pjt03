"""Opt-in, immutable copies for the private feature desk. No public import endpoint."""

from dataclasses import asdict
from datetime import date

from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.editorial.checks import parse_article
from pjt03.editorial.selection import RELATIONS
from pjt03.operations import bulletin_updates
from pjt03.operations import replay_report as replay

SK = "REVIEW#20261224"


def prepare(store, clock, row):
    """Offline only. Caller commits this sidecar and the desk revision atomically."""
    if (
        store.settings != OperationsLedger("early")
        or row["pk"] != "OWNER_PRODUCTS"
        or row["sk"] != "2026-12"
        or "retrospective" in row
        or not row["owner"]
    ):
        raise Hold("PURPOSE_DENIED")
    verified = replay.report(store, clock, review=True)
    copies = {}
    events = set()
    for day in verified["rows"]:
        group = day.get("expanded")
        if day["status"] == "pending" or (group and group["pending"]):
            raise Hold("REVIEW_REQUIRED")
        drafts = group["drafts"] if group else ([day["draft"]] if "draft" in day else [])
        for draft in drafts:
            event = draft["event"]
            if event in events:
                raise Hold("DUPLICATE")
            events.add(event)
            article = draft["article"]
            if (
                asdict(parse_article(article)) != article
                or not draft["facts"]
                or not date.fromisoformat(draft["date"]) <= date.fromisoformat(day["issue"])
                or draft["relation"] not in RELATIONS
                or any(
                    type(k) is not int or not 1 <= k <= 13
                    for k in [draft["primary"], *draft["related"]]
                )
            ):
                raise Hold("REVIEW_REQUIRED")
            copies[digest(encoded(draft))] = draft
    if not copies or len(encoded(copies)) > 320000 or copies.keys() & row["records"].keys():
        raise Hold("REVIEW_REQUIRED")
    sidecar = dict(
        pk=row["pk"],
        sk=SK,
        owner=row["owner"],
        grant=row["grant"],
        expires_at=verified["until"],
        copies=copies,
    )
    updated = dict(row, retrospective={k: dict(state="READY") for k in copies})
    records, rev = available(store, clock, updated, sidecar)
    if len(records) != len(copies):
        raise Hold("REVIEW_REQUIRED")
    return updated, sidecar, rev


def available(store, clock, row, sidecar=None):
    """Only the decision goes into the longer-lived owner row, never the text."""
    decisions = row.get("retrospective")
    now = clock.now().timestamp()
    if not decisions or now >= replay.DEADLINE:
        return {}, None
    if sidecar is None:
        sidecar = store.get(row["pk"], SK)
    until = sidecar.get("expires_at", 0)
    if (
        not now < until <= replay.DEADLINE
        or sidecar["grant"] != row["grant"]
        or sidecar["owner"] != row["owner"]
    ):
        return {}, None
    binding = store.get("SETUP", "READY")
    if binding.get("grant") != row["grant"]:
        return {}, None
    scopes = bulletin_updates.scopes(binding, replay.EDITION)
    records = {}
    for k, decision in decisions.items():
        d = sidecar["copies"].get(k)
        if not d or digest(encoded(d)) != k or k in row["records"]:
            continue
        scope = scopes.get(d["bulletin"])
        if not scope or scope["key"] != d["key"] or scope["rule"]["until"] < until * 1000:
            continue
        item = dict(
            name=d["article"]["title"],
            sources={d["issuer"]: d["url"]},
            route="過去の発表",
            retrospective=True,
            until=until,
            q=None,
            **{
                f: d[f]
                for f in (
                    "date",
                    "issue",
                    "facts",
                    "license",
                    "article",
                    "primary",
                    "related",
                    "topic",
                    "relation",
                )
            },
        )
        records[k] = dict(decision, item=item)
    return records, binding["revision"]
