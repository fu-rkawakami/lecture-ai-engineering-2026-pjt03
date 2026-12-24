"""Private, manually curated release features, independent of scheduled issues."""

from dataclasses import asdict
from datetime import date, datetime

from botocore.exceptions import BotoCoreError, ClientError

from pjt03.common.clock import JST, millis
from pjt03.common.config import OperationsLedger, digest, encoded
from pjt03.daily import early
from pjt03.daily.desk import Desk
from pjt03.discovery.types import clean_url
from pjt03.editorial.checks import (
    check_answer_hints,
    parse_article,
    read_article,
    story_body,
    triple,
)
from pjt03.editorial.selection import TOPICS, Hold, exact, fold, plain
from pjt03.learning.scoring import feedback
from pjt03.operations import retrospective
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


def _verified(store, clock, owner):
    now = clock.now()
    if store.settings != OperationsLedger("early") or not early.START <= now < early.STOP:
        raise ApiError(404, "UNAVAILABLE")
    permit = active(store, now)
    row = store.get(PK, SK)
    if not row:
        return permit, None
    if (
        row["owner"] != digest(encoded(owner))
        or row["grant"] != permit.grant
        or row["expires_at"] != STOP
    ):
        raise ApiError(404, "UNAVAILABLE")
    for k, r in row["records"].items():
        if digest(encoded(r["item"])) != k:
            raise Hold("REVISION_MISMATCH")
    return permit, row


def _current(row):
    # Keep the complete ledger for CAS writes and prior-publication checks.
    return {k: rec for k, rec in row["records"].items() if "archived_at" not in rec}


def _merge(groups):
    """Preserve the daily rank, alternating owner features and daily items per day."""
    for day in sorted(groups, reverse=True):
        features, regular = groups[day]
        for i in range(max(len(features), len(regular))):
            for batch in (features, regular):
                if i < len(batch):
                    yield batch[i]


class PublishedDesk(Desk):
    """The owner's existing releases join the common feed without copying approvals."""

    def __init__(self, store, clock, permit, owner):
        super().__init__(store, clock, permit)
        self.owner = owner

    def _records(self):
        try:
            permit, row = _verified(self.store, self.clock, self.owner)
            if row and permit.grant == self.permit.grant:
                return _current(row) | retrospective.available(self.store, self.clock, row)[0]
        except ApiError, Hold, BotoCoreError, ClientError, KeyError, TypeError, ValueError:
            # Only the supplemental records fail closed. Daily approvals are independent.
            return {}
        return {}

    def issue_order(self):
        groups = {day: ([], ids) for day, ids in super().issue_order().items()}
        for key, rec in self._records().items():
            at = rec["at"] if rec["state"] == "PUBLISHED" else rec.get("listed_at")
            if at:
                day = datetime.fromisoformat(at).astimezone(JST).date().isoformat()
                groups.setdefault(day, ([], []))[0].append(key)
        return {day: list(_merge({day: groups[day]})) for day in sorted(groups, reverse=True)}

    def _features(self):
        for key, rec in self._records().items():
            if rec["state"] != "PUBLISHED":
                continue
            item = rec["item"]
            source, url = next(iter(item["sources"].items()))
            yield dict(
                **item["article"],
                id=key,
                version=millis(datetime.fromisoformat(rec["at"])),
                private_feature=True,
                news_kind="product",
                date=datetime.fromisoformat(rec["at"]).astimezone(JST).date().isoformat(),
                announced=item["date"],
                source=source,
                url=url,
                sources=[dict(issuer=n, url=u) for n, u in item["sources"].items()],
                primary=item["primary"],
                related=item.get("related", []),
                relation=item.get("relation", "応用"),
                topic=item["q"]["topic"] if item["q"] else item["topic"],
                question=item["q"],
            )

    def detail(self, key):
        for item in self._features():
            if item["id"] == key:
                return item
        return super().detail(key)

    def listing(self, q="", lecture_no="", since="", through=""):
        rows, status = super().listing(q, lecture_no, since, through)
        groups = {}
        for item in rows:
            groups.setdefault(item["date"], ([], []))[1].append(item)
        for item in self._features():
            if (
                item["date"] >= since
                and (not through or item["date"] <= through)
                and (
                    not lecture_no
                    or int(lecture_no) == item["primary"]
                    or int(lecture_no) in item.get("related", [])
                )
                and fold(q.strip()) in fold(item["title"] + " " + item["summary"])
            ):
                groups.setdefault(item["date"], ([], []))[0].append(item)
        return list(_merge(groups)), status


def route(store, clock, owner, method, path, body):
    permit, row = _verified(store, clock, owner)
    if not row:
        raise ApiError(404, "UNAVAILABLE")
    now = clock.now()
    if method == "GET" and path == "rehearsal":
        from pjt03.operations.rehearsal import week

        return week(store, clock, owner, permit, row)
    if method == "GET" and path in ("desk", "read"):
        items = []
        extra, _ = retrospective.available(store, clock, row)
        for key, rec in (_current(row) | extra).items():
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
                        q={k: item["q"][k] for k in ("situation", "choices", "reasons")}
                        if item["q"]
                        else None,
                    )
                )
        return dict(items=items, version=row["revision"])
    if method != "POST" or path not in ("decision", "answer"):
        raise ApiError(404, "UNAVAILABLE")
    exact(body, "id version choice reason" if path == "answer" else "id version action confirmed")
    key = body["id"]
    rec = _current(row).get(key)
    setup_revision = None
    if rec is None and key in row.get("retrospective", {}):
        records, setup_revision = retrospective.available(store, clock, row)
        rec = records.get(key)
    if not rec or type(body["version"]) is not int or body["version"] != row["revision"]:
        raise Hold("REVISION_MISMATCH")
    if path == "answer":
        if rec["state"] != "PUBLISHED" or not rec["item"]["q"]:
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
    if setup_revision is not None:
        if clock.now().timestamp() >= rec["item"]["until"]:
            raise Hold("REVIEW_REQUIRED")
        rec = row["retrospective"][key]
    elif state == "PUBLISHED":
        validate(rec["item"], now.astimezone(JST).date())
    permit.check(clock.now())
    if state == "HIDDEN":
        rec["listed_at"] = rec["at"]
    rec.update(state=state, at=now.isoformat())
    store.commit(row, active_grant=permit.grant, setup_revision=setup_revision)
    return dict(ok=True)
