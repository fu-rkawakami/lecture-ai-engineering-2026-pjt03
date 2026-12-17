"""Private, manually curated release features, independent of scheduled issues."""

from dataclasses import asdict
from datetime import date, datetime

from pjt03.common.clock import JST
from pjt03.common.config import OperationsLedger, digest, encoded
from pjt03.daily import early
from pjt03.discovery.types import clean_url
from pjt03.editorial.checks import (
    check_answer_hints,
    parse_article,
    read_article,
    story_body,
    triple,
)
from pjt03.editorial.selection import TOPICS, Hold, exact, plain
from pjt03.learning.scoring import feedback
from pjt03.operations.runtime import active
from pjt03.reader.contract import ApiError

PK = "OWNER_PRODUCTS"
SK = "2026-12"
STOP = int(early.STOP.timestamp())


def validate(item, today):
    exact(item, "name date sources route primary article q")
    plain(item["name"], jp=False)
    plain(item["route"], jp=False)
    if date.fromisoformat(item["date"]) > today or not 1 <= len(item["sources"]) <= 5:
        raise Hold("INVALID_SOURCE")
    for name, url in item["sources"].items():
        plain(name, jp=False)
        if clean_url(url) != url:
            raise Hold("INVALID_SOURCE")
    draft = parse_article(item["article"])
    if asdict(draft) != item["article"]:
        raise Hold("REVIEW_REQUIRED")
    q = exact(item["q"], "topic situation choices reasons answer rationale conditions")
    if type(item["primary"]) is not int or item["primary"] not in TOPICS[q["topic"]]["lectures"]:
        raise Hold("INVALID_LECTURE")
    plain(q["situation"])
    plain(q["rationale"])
    for key in ("choices", "reasons", "conditions"):
        triple(q[key])
    feedback(q, 0, 0)
    if story_body(draft):
        check_answer_hints(draft, q["choices"][q["answer"][0]], q["reasons"][q["answer"][1]])


def batch(items, owner, grant, now):
    """Trusted offline import. HTTP clients can never insert or replace content."""
    if not owner or not grant or not early.START <= now < early.STOP or not 1 <= len(items) <= 3:
        raise Hold("PURPOSE_DENIED")
    records = {}
    names, urls = set(), set()
    for item in items:
        validate(item, now.astimezone(JST).date())
        if item["name"] in names or urls.intersection(item["sources"].values()):
            raise Hold("DUPLICATE")
        names.add(item["name"])
        urls.update(item["sources"].values())
        records[digest(encoded(item))] = {"item": item, "state": "READY"}
    return dict(
        pk=PK, sk=SK, owner=digest(encoded(owner)), grant=grant, records=records, expires_at=STOP
    )


def route(store, clock, owner, method, path, body):
    now = clock.now()
    if store.settings != OperationsLedger("early") or not early.START <= now < early.STOP:
        raise ApiError(404, "UNAVAILABLE")
    permit = active(store, now)
    row = store.get(PK, SK)
    if (
        not row
        or row["owner"] != digest(encoded(owner))
        or row["grant"] != permit.grant
        or row["expires_at"] != STOP
    ):
        raise ApiError(404, "UNAVAILABLE")
    for k, r in row["records"].items():
        if digest(encoded(r["item"])) != k:
            raise Hold("REVISION_MISMATCH")
    if method == "GET" and path in ("desk", "read"):
        items = []
        for key, rec in row["records"].items():
            item = rec["item"]
            if path == "desk":
                items.append(dict(id=key, state=rec["state"], **item))
            elif rec["state"] == "PUBLISHED":
                items.append(
                    dict(
                        id=key,
                        name=item["name"],
                        date=item["date"],
                        listed=datetime.fromisoformat(rec["at"]).astimezone(JST).date().isoformat(),
                        sources=item["sources"],
                        primary=item["primary"],
                        route=item["route"],
                        article={k: item["article"][k] for k in ("title", "summary")},
                        **(
                            {"body": sections}
                            if (sections := story_body(read_article(item["article"])))
                            else {}
                        ),
                        q={k: item["q"][k] for k in ("situation", "choices", "reasons")},
                    )
                )
        return dict(items=items, version=row["revision"])
    if method != "POST" or path not in ("decision", "answer"):
        raise ApiError(404, "UNAVAILABLE")
    exact(body, "id version choice reason" if path == "answer" else "id version action confirmed")
    rec = row["records"].get(body["id"])
    if not rec or type(body["version"]) is not int or body["version"] != row["revision"]:
        raise Hold("REVISION_MISMATCH")
    if path == "answer":
        if rec["state"] != "PUBLISHED":
            raise ApiError(404, "UNAVAILABLE")
        item = rec["item"]
        grade = feedback(item["q"], body["choice"], body["reason"]).grade
        return dict(
            choice=grade.choice,
            reason=grade.reason,
            answer=grade.answer,
            rationale=grade.explanation,
            conditions=grade.conditions,
            **{k: item["article"][k] for k in ("explanation", "focus", "discussion")},
        )
    transition = {
        ("READY", "approve"): "PUBLISHED",
        ("READY", "reject"): "REJECTED",
        ("PUBLISHED", "withdraw"): "HIDDEN",
    }
    state = transition.get((rec["state"], body["action"]))
    if not state or body["confirmed"] is not True:
        raise Hold("REVIEW_REQUIRED")
    if state == "PUBLISHED":
        validate(rec["item"], now.astimezone(JST).date())
    permit.check(clock.now())
    rec.update(state=state, at=now.isoformat())
    store.commit(row, active_grant=permit.grant)
    return dict(ok=True)
