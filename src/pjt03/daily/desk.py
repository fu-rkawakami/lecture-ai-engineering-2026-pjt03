"""One durable review queue. CAS the approved content, listing and question together."""

from datetime import date, datetime, time

from pjt03.common.clock import JST, millis
from pjt03.common.config import digest, encoded
from pjt03.daily import quality
from pjt03.editorial.checks import (
    ARTICLE_FIELDS,
    BODY_FIELDS,
    check_answer_hints,
    parse_article,
    story_body,
)
from pjt03.editorial.flags import review_flags
from pjt03.editorial.selection import Hold, fold, lecture, plain
from pjt03.learning.scoring import feedback

NEWS = "NEWS"
ISSUE = "ISSUE"
MAX_AGE = 72 * 3600 * 1000


def minute(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), JST)


def _rank(row, at):
    item = row["item"]
    due = row.get("deadline")
    soon = bool(due and due <= at + 7 * 86400000)
    return (
        item["strength"] != "強",
        not soon,
        due if soon else 0,
        not row.get("multi_route", False),
        -row["published_at"],
        item["url"],
        row["sk"],
    )


def _supplement_hash(row, body, approved_at, approver):
    return digest(
        encoded(
            ["supplement-v1", row["seal"], row["published_revision"], approved_at, approver, body]
        )
    )


def with_supplement(row, body, approved_at, *, owner):
    """Build a separately approved edition offline. Never rewrite morning evidence."""
    if (
        not isinstance(owner, str)
        or not owner.strip()
        or type(approved_at) is not int
        or approved_at <= 0
        or row["state"] != "PUBLISHED"
        or not _approved(row)
        or "supplement" in row
        or "release" in row
        or any(k in row["item"] for k in BODY_FIELDS)
        or type(body) is not dict
        or body.keys() != set(BODY_FIELDS)
    ):
        raise Hold("REVISION_MISMATCH")
    draft = parse_article({**{k: row["item"][k] for k in ARTICLE_FIELDS}, **body})
    if story_body(draft) != body:
        raise Hold("REVIEW_REQUIRED")
    if row["with_question"]:
        quiz = row["item"]["question"]
        choice, reason = quiz["answer"]
        check_answer_hints(
            draft, quiz["choices"][choice], quiz["reasons"][reason], row["item"]["why"]
        )
    edition = dict(row, published_revision=row["revision"] + 1)
    approver = digest(encoded(owner))
    edition["supplement"] = dict(
        body=dict(body),
        approved_at=approved_at,
        approver=approver,
        digest=_supplement_hash(edition, body, approved_at, approver),
    )
    return edition


def _view(row, private=False):
    item = dict(
        row["item"], version=row["revision"], state=row["state"], date=row.get("listed", row["due"])
    )
    if "supplement" in row and row["state"] == "PUBLISHED":
        if not _approved(row):
            raise Hold("REVISION_MISMATCH")
        item.update(row["supplement"]["body"])
    if private:
        return dict(
            item,
            with_question=row["with_question"],
            flags=_flags(row),
            issue=row.get("issue", ""),
            **row["evidence"],
        )
    item.pop("why", None)
    # Removing private evidence must not invalidate an unchanged reader form.
    item["version"] = row.get("published_revision", row["revision"])
    if not row["with_question"]:
        item["question"] = None
    return item


def _flags(row):
    return review_flags(row["evidence"]["claims"], row["evidence"]["facts"])


def _seal(row):
    basis = row["evidence"]
    return digest(
        encoded(
            [row[k] for k in ("sk", "grant", "item", "published_at", "due", "with_question")]
            + ([row["release"]] if "release" in row else [])
            + [
                row.get("approved_at"),
                row.get("deadline"),
                (
                    row["retired_hash"]
                    if "retired_hash" in row and not basis["facts"]
                    else digest(encoded([basis["original_title"], basis["facts"]]))
                ),
                basis["reference"],
                basis["source_version"],
                basis["claims"],
            ]
        )
    )


def _approved(row):
    if row.get("seal") != _seal(row):
        return False
    if "supplement" not in row:
        return True
    extra = row["supplement"]
    return (
        type(extra) is dict
        and type(extra.get("body")) is dict
        and extra["body"].keys() == set(BODY_FIELDS)
        and type(extra.get("approved_at")) is int
        and type(extra.get("approver")) is str
        and "published_revision" in row
        and extra.get("digest")
        == _supplement_hash(row, extra["body"], extra["approved_at"], extra["approver"])
    )


class Desk:
    def __init__(self, store, clock, permit):
        if (store.settings.purpose, permit.purpose) not in (
            ("daily", "daily"),
            ("early", "early"),
            ("dev", "demo"),
            ("rehearsal", "rehearsal"),
        ):
            raise Hold("PURPOSE_DENIED")
        self.store, self.clock, self.permit = store, clock, permit

    def now(self):
        return self.clock.now().astimezone(JST)

    def check(self, now, expected=None):
        self.permit.check(now, expected)
        if self.permit.purpose != "demo":
            binding = self.store.get("SETUP", "READY")
            if (
                binding.get("grant") != self.permit.grant
                or binding.get("purpose") != self.permit.purpose
                or "revoked" in binding
            ):
                raise Hold("PERMISSION_CHANGED")

    def _usable(self, row, binding=None):
        if "release" not in row:
            return True
        from pjt03.operations.releases import allowed

        release = row["release"]
        rights = release["rights"]
        return (
            self.permit.purpose == "daily"
            and rights["event"] == row["sk"]
            and rights["day"] == row["due"]
            and rights["review_until"] == row["review_until"]
            and release["version"] == row["evidence"]["source_version"]
            and rights["grant"] == self.permit.grant
            and allowed(
                binding if binding is not None else self.store.get("SETUP", "READY"),
                rights,
                self.now(),
            )
        )

    def _commit(self, *rows):
        self.check(self.now())
        grant = self.permit.grant if self.permit.purpose != "demo" else None
        protected = [
            r for r in rows if "release" in r and r["state"] in ("READY", "APPROVED", "PUBLISHED")
        ]
        if protected:
            binding = self.store.get("SETUP", "READY")
            if not all(self._usable(r, binding) for r in protected):
                raise Hold("PERMISSION_CHANGED")
            self.store.commit(*rows, active_grant=grant, setup_revision=binding["revision"])
        else:
            self.store.commit(*rows, active_grant=grant)

    def enqueue(self, day, event, record, *, release=None):
        self.check(self.now())
        story = event.lead
        eid = event.event_id
        if self.permit.purpose == "daily" and bool(release) != (
            story.source.source_id == "official"
        ):
            raise Hold("PURPOSE_DENIED")
        if eid in self.permit.excluded or record["status"] != "DRAFT" or record["event_id"] != eid:
            raise Hold("PURPOSE_DENIED")
        if self.store.get(NEWS, eid):
            return False
        s = record["selection"]
        item = dict(
            id=eid,
            **record["article"],
            url=story.url,
            source=story.announcement.issuer,
            primary=s["primary"],
            related=s["related"],
            topic=s["topic"],
            relation=s["relation"],
            strength=s["strength"],
            why=s["reason"],
            question=record.get("question"),
        )
        evidence = dict(
            facts=list(story.facts),
            original_title=story.title,
            claims=record["proof"]["claims"],
            reference=record["proof"]["reference"],
            source_version=story.version,
        )
        self._commit(
            dict(
                pk=NEWS,
                sk=eid,
                **({"release": release} if release else {}),
                item=item,
                selection=s,
                description_hash=getattr(story, "description_hash", ""),
                evidence=evidence,
                judge_profile=quality.profile()
                if self.permit.purpose in ("early", "daily")
                else "",
                state="READY",
                grant=self.permit.grant,
                review_until=min(self.permit.until, millis(minute(day, 7, 15))) // 1000,
                published_at=story.published_at,
                **({"multi_route": True} if getattr(event, "multi_route", False) else {}),
                deadline=s["deadline"],
                due=day.isoformat(),
                ready_at=millis(self.now()),
                with_question=False,
            )
        )
        return True

    def rows(self):
        self.check(self.now())
        rows = [r for r in self.store.query(NEWS, "") if r["grant"] == self.permit.grant]
        self.check(self.now())
        return rows

    def admin(self):
        def current(row):
            view = _view(row, True)
            if "release" in row:
                view["release_granted"] = True
            if self.permit.purpose in ("early", "daily"):
                view.update(
                    judge=quality.judge(row),
                    history=[
                        {
                            k: entry[k]
                            for k in ("version", "action", "seconds", "human", "fields", "at")
                        }
                        for entry in row.get("operator_log", [])
                    ],
                )
            view["editable"] = (
                self.permit.purpose in ("daily", "rehearsal", "early")
                and "release" not in row
                and row.get("selection")
                and row["state"] in ("READY", "APPROVED", "HELD")
                and self.now() < minute(date.fromisoformat(row["due"]), 6, 45)
            )
            if self.permit.purpose != "demo" and millis(self.now()) // 1000 >= row["review_until"]:
                view.update(facts=[], original_title="審査期限終了")
            return view

        return [
            current(r)
            for r in sorted(self.rows(), key=lambda r: (r["state"] != "READY", -r["published_at"]))
            if self._usable(r)
        ]

    def reviews(self):
        self.check(self.now())
        rows = [
            {key: r.get(key) for key in ("day", "title", "reason", "state")}
            for r in self.store.query("REVIEW", "")
            if r["grant"] == self.permit.grant
        ]
        self.check(self.now())
        return rows

    def decide(self, id, version, action, reason, *, confirmed=False, review=None):
        row = self.store.get(NEWS, id)
        if not row or row["revision"] != version:
            raise Hold("REVISION_MISMATCH")
        now = self.now()
        self.check(now, row["grant"])
        if "release" in row and action.startswith("approve"):
            if now >= minute(date.fromisoformat(row["due"]), 6, 45):
                raise Hold("WINDOW_CLOSED")
            if not self._usable(row):
                raise Hold("PERMISSION_CHANGED")
        note = plain(reason, jp=False)
        if self.permit.purpose in ("daily", "early"):
            quality.record(row, now, action, review)
        if action == "hide" and row["state"] in ("PUBLISHED", "APPROVED"):
            row.update(state="HIDDEN", hidden_at=millis(now))
        elif (
            action == "approve_question" and row["state"] == "APPROVED" and not row["with_question"]
        ):
            if not _approved(row) or not row["item"]["question"]:
                raise Hold("NO_QUESTION")
            if (
                millis(now) > millis(minute(now.date(), 6, 45))
                and now.date().isoformat() >= row["due"]
                or millis(now) // 1000 >= row["review_until"]
            ):
                raise Hold("WINDOW_CLOSED")
            row.update(with_question=True, approved_at=millis(now))
            row["seal"] = _seal(row)
        elif row["state"] == "HELD" and action == "reject":
            row.update(state="REJECTED")
        elif row["state"] != "READY":
            raise Hold("REVISION_MISMATCH")
        elif action == "reject":
            row.update(state="REJECTED")
        elif action in ("approve", "approve_both"):
            if self.permit.purpose == "early" and now > minute(
                date.fromisoformat(row["due"]), 6, 45
            ):
                raise Hold("WINDOW_CLOSED")
            if self.permit.purpose != "demo" and millis(now) // 1000 >= row["review_until"]:
                raise Hold("WINDOW_CLOSED")
            if _flags(row) and confirmed is not True:
                raise Hold("REVIEW_REQUIRED")
            if action == "approve_both" and not row["item"]["question"]:
                raise Hold("NO_QUESTION")
            row.update(
                state="APPROVED", approved_at=millis(now), with_question=action == "approve_both"
            )
            row["seal"] = _seal(row)
        else:
            raise Hold("INVALID_ACTION")
        log = dict(
            pk="DECISION#" + id,
            sk=f"V#{version}",
            at=millis(now),
            action=action,
            confirmed=confirmed is True,
            reason=note,
            grant=row["grant"],
            seal=row.get("seal"),
        )
        self._commit(row, log)

    def publish(self):
        now = self.now()
        day = now.date()
        key = day.isoformat()
        if now.time() < time(7):
            raise Hold("TOO_EARLY")
        self.check(now)
        existing = self.store.get(ISSUE, key)
        if existing:
            self.check(now, existing["grant"])
            return existing
        cutoff = millis(minute(day, 6, 45))
        at = millis(now)
        ready = []
        pending = stale = candidates = 0
        for row in self.rows():
            if not self._usable(row):
                continue
            if (
                (row["due"] == key or row["due"] < key and row["state"] in ("APPROVED", "READY"))
                and row.get("ready_at", 0) <= cutoff
                and not row.get("listed")
                and 0 <= cutoff - row["published_at"] <= MAX_AGE
                and (row.get("deadline") or cutoff + 1) > cutoff
            ):
                candidates += 1
            if row["due"] > key or row["state"] not in ("APPROVED", "READY", "RECHECK", "HELD"):
                continue
            if (
                not 0 <= at - row["published_at"] <= MAX_AGE
                or (row.get("deadline") or at + 1) <= at
            ):
                stale += 1
            elif row["state"] != "APPROVED" or row["approved_at"] > cutoff or not _approved(row):
                pending += 1
            else:
                ready.append(row)
        selected = sorted(ready, key=lambda r: _rank(r, at))[:3]
        for rank, row in enumerate(selected, 1):
            row.update(
                state="PUBLISHED", listed=key, rank=rank, published_revision=row["revision"] + 1
            )
        night = self.store.get("NIGHT", key)
        partial = night.get("state") != "DONE" or night.get("grant") != self.permit.grant
        issue = dict(
            pk=ISSUE,
            sk=key,
            at=at,
            grant=self.permit.grant,
            ids=[r["sk"] for r in selected],
            seals=[r["seal"] for r in selected],
            pending=pending,
            candidates=candidates,
            cutoff=cutoff,
            stale=stale,
            carry=len(ready) - len(selected),
            partial=partial,
        )
        self.check(self.now())
        self._commit(issue, *selected)
        return issue

    def detail(self, id):
        row = self.store.get(NEWS, id)
        if not row or row["state"] != "PUBLISHED" or not _approved(row) or not self._usable(row):
            raise Hold("UNAVAILABLE")
        self.check(self.now(), row["grant"])
        return _view(row)

    def answer(self, id, version, choice, reason):
        item = self.detail(id)
        quiz = item["question"]
        if type(version) is not int or item["version"] != version or not quiz:
            raise Hold("UNAVAILABLE")
        return item, feedback(quiz, choice, reason)

    def listing(self, q="", lecture_no="", since="", through=""):
        try:
            start = date.fromisoformat(since) if since else date.min
            end = date.fromisoformat(through) if through else date.max
            number = lecture(int(lecture_no)) if lecture_no else None
            if start > end or len(q) > 120:
                raise ValueError
        except TypeError, ValueError:
            raise Hold("INVALID_FILTER") from None
        matches = []
        today = self.now().date().isoformat()
        visible = 0
        for row in self.rows():
            if row["state"] != "PUBLISHED" or not _approved(row) or not self._usable(row):
                continue
            item = _view(row)
            visible += int(item["date"] == today)
            if (
                start <= date.fromisoformat(item["date"]) <= end
                and (not number or number in (item["primary"], *item["related"]))
                and fold(q.strip()) in fold(item["title"] + " " + item["summary"])
            ):
                matches.append((row["rank"], item))
        matches.sort(key=lambda p: (-date.fromisoformat(p[1]["date"]).toordinal(), p[0]))
        issue = self.store.get(ISSUE, today)
        if not issue or issue["grant"] != self.permit.grant:
            status = "本日の更新待ち"
        elif visible:
            status = f"本日の新着 {visible} 件"
        elif issue["pending"] or issue["ids"]:
            status = "本日の掲載は見送り"
        else:
            status = "本日の新着なし"
        if issue.get("partial"):
            status = (status + "（一部未確認）") if visible else "本日の更新は未完了です"
        if issue and issue.get("at"):
            updated = datetime.fromtimestamp(issue["at"] / 1000, JST)
            status += f"　{updated:%H時%M分} 更新"
        self.check(self.now())
        return [item for _, item in matches], status
