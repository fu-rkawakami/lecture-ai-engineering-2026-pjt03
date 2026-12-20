"""Owner-only development shelf. Never writes the daily desk, grants or counters."""

import os
import re
from datetime import datetime

from pjt03.common.clock import JST
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily import early
from pjt03.editorial import paper_pilot
from pjt03.editorial.flags import review_flags
from pjt03.editorial.saved_papers import checked_rows
from pjt03.editorial.selection import exact, plain
from pjt03.entrypoints.reader import list_query
from pjt03.reader.contract import ApiError, validate
from pjt03.reader.drafts import DraftShelf
from pjt03.reader.service import Operation, Reader, Role

PK = "DEV_PREVIEW"
STOP = int(early.STOP.timestamp())


def owner():
    sub = os.environ["OWNER_SUB"]
    if not sub:
        raise Hold("PURPOSE_DENIED")
    return digest(encoded([PK, sub]))


def snapshot(batch, result):
    """Used by the trusted importer only. No network API accepts pilot material."""
    pairs = checked_rows(batch, result)
    selected = [
        dict(
            paper=paper,
            row={
                k: row[k]
                for k in (
                    "status",
                    "rank",
                    "selection",
                    "article",
                    "proof",
                    "question",
                    "event_id",
                    "id",
                )
            },
        )
        for paper, (_, row) in zip(batch, pairs, strict=True)
        if row["status"] == "DRAFT" and "question" in row
    ]
    if result["result"] != "FINISHED" or len(selected) != 2:
        raise Hold("NOT_READY")
    data = dict(policy=result["policy"], started_at=result["started_at"], selected=selected)
    Shelf(data)
    return dict(
        pk=PK, sk="PAIR", data=data, seal=digest(encoded(data)), expires_at=STOP, owner=owner()
    )


class Shelf(DraftShelf):
    def __init__(self, data, removed=()):
        selected = data["selected"]
        events = paper_pilot._events([x["paper"] for x in selected])
        pairs = [(event, x["row"]) for event, x in zip(events, selected, strict=True)]
        if len(pairs) != 2 or any(
            e.event_id != r["event_id"] or e.lead.version != r["id"] for e, r in pairs
        ):
            raise Hold("REVISION_MISMATCH")
        self._load(pairs, data, lambda: True)
        self.entries = tuple(e for e in self.entries if e.key not in removed)
        self.editions = {self.day: self.entries}


def current(store, clock):
    # In early mode the archive table is not a daily store. Its IAM grant only covers PK.
    isolated = os.environ.get("PURPOSE") == "early" and store.settings.purpose == "preview"
    if (
        not isolated and os.environ.get("LIVE_ENABLED") != "false"
    ) or clock.now().timestamp() >= STOP:
        return {}
    row = store.get(PK, "PAIR")
    if not row or row.get("owner") != owner() or (not isolated and store.get("SETUP", "READY")):
        return {}
    if row.get("expires_at") != STOP or row["seal"] != digest(encoded(row["data"])):
        raise Hold("REVISION_MISMATCH")
    return row


def available(store, clock):
    # A damaged preview cannot disable the unrelated daily console or login.
    try:
        row = current(store, clock)
        if row:
            return panel(store, clock, row)
    except Hold, KeyError, TypeError, ValueError, AttributeError, IndexError:
        pass
    return []


def panel(store, clock, row):
    data = row["data"]
    items = []
    for draft in Shelf(data).entries:
        story = draft.report.event.lead
        record = next(x["row"] for x in data["selected"] if x["row"]["id"] == story.version)
        selection = record["selection"]
        claims = record["proof"]["claims"]
        decision = row.get("decisions", {}).get(draft.key, {})
        items.append(
            dict(
                id=draft.key,
                version=row["revision"],
                state=decision.get("state", "PREVIEW"),
                last_reason=decision.get("reason"),
                editable=False,
                date=draft.published_at.astimezone(JST).date().isoformat(),
                **record["article"],
                primary=selection["primary"],
                topic=selection["topic"],
                why=selection["reason"],
                strength=selection["strength"],
                original_title=story.title,
                url=story.url,
                facts=list(story.facts),
                source_version=story.version,
                claims=claims,
                flags=review_flags(claims, story.facts),
                with_question=True,
                question=record["question"],
            )
        )
    if current(store, clock).get("revision") != row["revision"]:
        raise Hold("REVISION_MISMATCH")
    return items


def decide(store, clock, row, body):
    exact(body, "id version action reason confirmed")
    decisions = row.setdefault("decisions", {})
    key = body["id"]
    previous = decisions.get(key, {}).get("state", "PREVIEW")
    state = {"verify": "VERIFIED", "remove": "REMOVED"}.get(body["action"])
    if (
        type(body["version"]) is not int
        or body["version"] != row["revision"]
        or not state
        or previous == "REMOVED"
        or (state == "VERIFIED" and (previous != "PREVIEW" or body["confirmed"] is not True))
        or key not in {e.key for e in Shelf(row["data"]).entries}
        or clock.now().timestamp() >= STOP
    ):
        raise Hold("REVISION_MISMATCH")
    decisions[key] = dict(
        state=state, reason=plain(body["reason"], jp=False), at=int(clock.now().timestamp())
    )
    store.commit(row)
    return {"ok": True}


def route(store, clock, path, method, query, body):
    if (method, path) == ("GET", "status") and not query:
        return dict(until=STOP if available(store, clock) else None)
    row = current(store, clock)
    if not row:
        raise ApiError(404, "UNAVAILABLE")
    if (method, path) == ("GET", "desk") and not query:
        return dict(
            preview=True,
            articles=panel(store, clock, row),
            reviews=[],
            sources=[],
            control=None,
            metrics=dict(published=0, views=0, answers=0, last_monitor="対象外", spent_micro_usd=0),
        )
    if (method, path) == ("POST", "decision") and not query:
        return decide(store, clock, row, body)
    removed = {k for k, v in row.get("decisions", {}).items() if v["state"] == "REMOVED"}
    reader = Reader(Shelf(row["data"], removed), clock, lambda: Role.READER)
    if method == "GET" and path == "news":
        result = reader.news(**list_query(query))
    elif method == "GET" and (match := re.fullmatch("news/([a-f0-9]{64})", path)):
        result = reader.detail(match[1], **query)
        op = result["operation"]
        token = op["operation_id"]
        issue = reader.issued_operation(token)
        until = min(STOP, int(issue.expires.timestamp()))
        op["operation_expires_at"] = datetime.fromtimestamp(until, JST).isoformat()
        store.commit(
            dict(
                pk=PK,
                sk="OP#" + digest(encoded([owner(), token])),
                expires_at=until,
                entry=issue.entry_id,
                versions=list(issue.versions),
                seal=row["seal"],
            )
        )
    elif (
        method == "POST"
        and not query
        and (match := re.fullmatch("practice/([a-f0-9]{64})/answers", path))
    ):
        validate("Submission", body, request=True)
        token = body["operation_id"]
        receipt = store.get(PK, "OP#" + digest(encoded([owner(), token])))
        if receipt.get("seal") != row["seal"] or clock.now().timestamp() >= receipt["expires_at"]:
            raise ApiError(409, "OPERATION_EXPIRED")
        reader.restore_operation(
            token,
            Operation(
                receipt["entry"],
                tuple(receipt["versions"]),
                datetime.fromtimestamp(receipt["expires_at"], JST),
                Role.READER,
            ),
        )
        result = reader.answer(match[1], body)
    else:
        raise ApiError(404, "UNAVAILABLE")
    if current(store, clock).get("revision") != row["revision"]:
        raise ApiError(404, "UNAVAILABLE")
    return result
