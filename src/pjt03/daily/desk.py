"""One durable review queue. CAS the approved content, listing and question together."""

from datetime import date, datetime, time, timedelta
from urllib.parse import urlsplit

from pjt03.common.attribution import PRODUCT_KINDS, publisher_name
from pjt03.common.clock import JST, closed, earliest, millis, morning_times, utc
from pjt03.common.config import OperationsLedger, digest, encoded
from pjt03.common.diagnostics import emit_hidden_article_log
from pjt03.common.rehearsal import policy_day
from pjt03.daily import early, quality, warnings
from pjt03.daily.approval import (
    APPROVAL_REVISION,
    applies,
    approved_attachment,
    article_seal,
    bind_draft,
    check_draft_version,
    in_force,
    is_approved,
    proof_binding,
    question_approval,
)
from pjt03.daily.publication import ISSUE, in_issue, prepare_issue
from pjt03.editorial.flags import review_flags
from pjt03.editorial.selection import ISSUE_LIMIT, Hold, fold, lecture, legacy_fields, plain
from pjt03.learning.scoring import feedback

NEWS = "NEWS"
MAX_AGE = early.MAX_AGE


def approval_cutoff(row):
    day = date.fromisoformat(row["due"])
    if early.carry_deadline(row):
        day += timedelta(days=1)
    return morning_times(day)[1]


def occupied(rows, day):
    """Rejected and withdrawn drafts consume attempts but release their shortlist slots."""
    return sum(r["due"] == day and r["state"] not in ("REJECTED", "HIDDEN") for r in rows)


def decision_key(store, key, version):
    """Keep legacy keys intact. A new grant can redact all decisions with Query."""
    if store.settings == OperationsLedger("daily"):
        return dict(pk="DECISION", sk=f"{key}#V#{version}")
    return dict(pk="DECISION#" + key, sk=f"V#{version}")


def check_news_version(store, row):
    six = check_draft_version(row)
    # Only the matching manual edit describes this item. Later rewrites and quiz edits
    # legitimately change the item digest. A retry may advance revision, not review_version.
    version = row.get("review_version")
    if version and "release" not in row:
        last = next(
            (
                e["action"]
                for e in reversed(row.get("operator_log", ()))
                if e["action"] in ("edit_article", "edit_question", "ai_rewrite")
            ),
            None,
        )
        if last == "edit_article" or row["state"] == "RECHECK":
            key = decision_key(store, row["sk"], version - 1)
            log = store.get(key["pk"], key["sk"])
            if "after" in log and log["after"] != digest(encoded(row["item"])):
                raise Hold("REVISION_MISMATCH")
    return six


def minute(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), JST)


def _view(row, private=False):
    attachment = approved_attachment(row)
    activated = attachment and attachment["activated_revision"]
    item = dict(
        row["item"], version=row["revision"], state=row["state"], date=row.get("listed", row["due"])
    )
    if "supplement" in row and row["state"] == "PUBLISHED":
        item.update(row["supplement"]["body"])
    if row.get("release"):
        rights = row["release"]["rights"]
        item["source_kind"] = rights.get("source_kind", "official")
        if rights.get("source_date"):
            item["source_date"] = rights["source_date"]
        if not private and ("sections" in rights or "fulltext" in rights):
            from pjt03.operations.bulletin_overlap import references

            if refs := references(rights, item["url"]):
                item["sources"] = refs
    elif item.get("url", "").startswith("https://arxiv.org/abs/"):
        item["source_kind"] = "research"
    if "source_date" not in item and row.get("published_at"):
        item["source_date"] = (
            datetime.fromtimestamp(row["published_at"] / 1000, JST).date().isoformat()
        )
    if private:
        if not item.get("question") and row.get("question_issue"):
            item["question_issue"] = row["question_issue"]
        return dict(
            item,
            with_question=row["with_question"] or bool(activated),
            flags=_flags(row),
            issue=row.get("issue") or row.get("rewrite_issue", ""),
            **{k: v for k, v in row["evidence"].items() if k != "warning_refs"},
        )
    item.pop("why", None)
    item["news_kind"] = "product" if row.get("release") else "paper"
    # Removing private evidence must not invalidate an unchanged reader form.
    item["version"] = activated or row.get("published_revision", row["revision"])
    if not row["with_question"] and not activated:
        item["question"] = None
    return item


def _flags(row):
    return review_flags(row["evidence"]["claims"], row["evidence"]["facts"])


def _safe_https_url(value):
    if (
        not isinstance(value, str)
        or not value
        or "\\" in value
        or any(c.isspace() or not c.isprintable() for c in value)
    ):
        return None
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 443)
        ):
            return None
    except ValueError:
        return None
    return value


def _lead_facts_binding(source, url, facts, source_version, original_title):
    return digest(encoded(["lead-facts-v1", source, url, facts, source_version, original_title]))


def _evidence_sources(row, view):
    marker = row.get("lead_facts_binding")
    facts = view.get("facts")
    source = view.get("source")
    url = view.get("url")
    if (
        type(marker) is not str
        or not isinstance(facts, list)
        or not facts
        or any(not isinstance(fact, str) for fact in facts)
        or not isinstance(source, str)
        or not source.strip()
        or marker
        != _lead_facts_binding(
            source, url, facts, view.get("source_version"), view.get("original_title")
        )
    ):
        return None
    rights = row.get("release", {}).get("rights", {})
    if "sections" in rights or rights.get("fulltext", {}).get("url", url) != url:
        from pjt03.operations.bulletin_overlap import references

        # Secondary release headings have no independent facts. The document does.
        split = rights.get("fulltext", {}).get("first", len(facts))
        return [
            dict(
                display_name=ref["issuer"],
                url=_safe_https_url(ref["url"]),
                fact_indices=list(range(split, len(facts)))
                if ref["url"] != url
                else []
                if i
                else list(range(split)),
            )
            for i, ref in enumerate(references(rights, url))
        ]
    return [
        dict(
            display_name=source,
            url=_safe_https_url(url),
            fact_indices=list(range(len(facts))),
        )
    ]


def _retained(row, real_now):
    """A manual run has no closing date, so a saved draft without its own end is never usable."""
    if "revision" not in row:
        return True  # Its end is set when it is saved.
    end = row.get("retention_until")
    return type(end) is int and real_now.timestamp() < end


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
        self._hidden = set()

    def now(self):
        return self.clock.now().astimezone(JST)

    @property
    def target(self):
        """What new approvals and issues are for. The store decides it, never a request."""
        return getattr(self.store, "target", None)

    def _real_at(self):
        """Real time in ms, wherever approvals have a target. The business clock can stand still."""
        return millis(self.store.run.clock.now()) if self.target else None

    def review_limit(self, day: date) -> int:
        return getattr(self.store, "review_limit", self.issue_limit(day))

    def publication_limit(self, day: date) -> int | None:
        """Only the isolated manual desk publishes all eligible approvals."""
        if getattr(self.store, "publish_all_approved", False) is True:
            return None
        return self.issue_limit(day)

    def issue_limit(self, day: date) -> int:
        """Default daily quota. Manual review and publication have separate policies."""
        if self.permit.purpose == "early" and policy_day(day) >= date(2026, 12, 23):
            return 5
        return ISSUE_LIMIT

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
        from pjt03.operations.owner_window import window

        if window(self.store) is not None:
            self.store.check()

    def _usable(self, row, binding=None, *, at=None):
        from pjt03.operations.owner_window import window

        real_now = None
        if window(self.store) is not None:
            real_now = utc(self.store.run.clock.now())
            if not _retained(row, real_now):
                return False
        if "release" not in row:
            return True
        from pjt03.operations.releases import allowed

        release = row["release"]
        rights = release["rights"]
        if binding is None:
            binding = self.store.get("SETUP", "READY")
        if "record_grant" in rights:
            from pjt03.operations.record_updates import valid_row

            if not valid_row(self.store, row, binding, at or self.now()):
                return False
        if real_now is not None and not allowed(binding, rights, real_now):
            return False
        return (
            self.permit.purpose in ("daily", "early")
            and rights["event"] == row["sk"]
            and rights["day"] == row["due"]
            and rights["review_until"] == row["review_until"]
            and release["version"] == row["evidence"]["source_version"]
            and (
                not ("record_grant" in rights or "bulletin" in rights or "fulltext" in rights)
                or rights["version"] == release["version"]
            )
            and rights["grant"] == self.permit.grant
            and allowed(binding, rights, at or self.now())
        )

    def _commit(self, *rows, unchanged=(), end=None) -> bool:
        """Return False only when a pending issue needs a fresh selection before writing.

        `end` is a real second from which nothing may be saved, whatever permits it still.
        """
        self.check(self.now())
        if self.target and rows[0]["pk"] == ISSUE:
            issue, at = rows[0], self._real_at()
            for row in rows[1:]:
                given = row if row["sk"] in issue["ids"] else row["question_approval"]
                if not applies(given, self.target, issue["sk"], at):
                    return False  # It ended after the selection. Keep the others.
        grant = self.permit.grant if self.permit.purpose != "demo" else None
        conditions = dict(active_grant=grant)
        if unchanged:
            conditions["unchanged"] = unchanged
        protected = [
            r
            for r in rows
            if "release" in r and r["state"] in ("READY", "APPROVED", "PUBLISHED", "REWRITE")
        ]
        if protected:
            if any(
                "fulltext" in r["release"]["rights"] and len(encoded(r)) >= 340_000
                for r in protected
            ):
                raise Hold("INPUT_TOO_LARGE")
            binding = self.store.get("SETUP", "READY")
            now = self.now()
            if not all(self._usable(r, binding, at=now) for r in protected):
                raise Hold("PERMISSION_CHANGED")
            for row in protected:
                if row["state"] != "PUBLISHED" or "record_grant" not in row["release"]["rights"]:
                    continue
                from pjt03.operations.record_updates import valid_row

                # An already published article can receive its approved question later.
                # Only the stored state at the revision guarded by this transaction counts.
                previous = self.store.get(NEWS, row["sk"])
                if previous.get("state") == "PUBLISHED" and previous.get("listed") == row.get(
                    "listed"
                ):
                    continue
                issue = rows[0]
                if (
                    previous.get("state") != "APPROVED"
                    or not is_approved(row)
                    or issue["pk"] != ISSUE
                    or row.get("listed") != issue["sk"]
                    or row["sk"] not in issue["ids"]
                    or not valid_row(self.store, row, binding, now, publishing=True)
                ):
                    raise Hold("PERMISSION_CHANGED")
            conditions["setup_revision"] = binding["revision"]
        if rows[0]["pk"] == ISSUE:
            issue = rows[0]
            now = self.now()
            if (
                now.date().isoformat() != issue["sk"]
                or millis(now) < issue["at"]
                or closed(now, self.permit.until)
            ):
                raise Hold("PERMISSION_CHANGED")
            if millis(now) >= issue.pop("_recheck_at"):
                return False
            from pjt03.operations.owner_window import window

            if window(self.store) is not None:
                real_now = self.store.run.clock.now()
                if not all(_retained(row, real_now) for row in rows[1:] if row["pk"] == NEWS):
                    raise Hold("PERMISSION_CHANGED")
            issue["at"] = millis(now)
        if end is not None and self._real_at() // 1000 >= end:
            raise Hold("PERMISSION_CHANGED")
        self.store.commit(*rows, **conditions)
        return True

    def enqueue(
        self,
        day,
        event,
        record,
        *,
        release=None,
        related=(),
        night=False,
        initial=False,
        source_ids=None,
    ):
        self.check(self.now())
        story = event.lead
        eid = event.event_id
        if self.permit.purpose in ("daily", "early") and bool(release) != (
            story.source.source_id in PRODUCT_KINDS
        ):
            raise Hold("PURPOSE_DENIED")
        if release and "document" in release["rights"] and "fulltext" not in release["rights"]:
            raise Hold("EVIDENCE_REQUIRED")
        if eid in self.permit.excluded or record["status"] != "DRAFT" or record["event_id"] != eid:
            raise Hold("PURPOSE_DENIED")
        if self.store.get(NEWS, eid):
            return False
        s = record["selection"]
        item = dict(
            id=eid,
            **record["article"],
            url=story.url,
            source=publisher_name(story.announcement),
            primary=s["primary"],
            **legacy_fields(s),
            relation=s["relation"],
            strength=s["strength"],
            why=s["reason"],
            question=record.get("question"),
        )
        if release and "record_grant" in release["rights"]:
            item.update(source=release["rights"]["credit"], url=release["rights"]["provider_url"])
        evidence = dict(
            facts=list(story.facts),
            original_title=story.title,
            source_version=story.version,
        )
        warnings.set_proof(evidence, record["proof"])
        row = dict(
            pk=NEWS,
            sk=eid,
            **({"release": release} if release else {}),
            item=item,
            selection=s,
            description_hash=getattr(story, "description_hash", ""),
            evidence=evidence,
            judge_profile=quality.profile(
                release=bool(release),
                edition=day,
                source_kind=story.source.source_id if release else None,
                rights=release["rights"] if release else None,
            )
            if self.permit.purpose in ("early", "daily")
            else "",
            state="READY",
            grant=self.permit.grant,
            review_until=earliest(self.permit.until, millis(minute(day, 7, 15))) // 1000,
            published_at=story.published_at,
            **({"multi_route": True} if getattr(event, "multi_route", False) else {}),
            **{k: record[k] for k in ("retention_until",) if k in record},
            deadline=s["deadline"],
            due=day.isoformat(),
            ready_at=millis(self.now()),
            with_question=False,
        )
        if (
            policy_day(day) >= early.WEEK_FIRST
            and self.permit.purpose in ("early", "daily")
            and not early.is_fact_replay(row)
        ):
            row["freshness_version"] = early.WEEK_VERSION
        if record.get("manual_history"):
            row["operator_log"] = record["manual_history"]
            row["product_corrected"] = record.get("product_corrected", False)
        if night:
            # Persist beside the draft so a timeout cannot lose an accepted check.
            row["night_pass"] = dict(day=day.isoformat(), repaired="auto_repair" in record)
            if initial:
                from .supply import origin

                row["night_pass"]["origin"] = origin(release)
        if not record.get("question") and record.get("question_issue"):
            row["question_issue"] = record["question_issue"]
        if "auto_repair" in record:
            row.update(auto_repair=record["auto_repair"], previous=record["previous"])
        if release and "repair_comparison" in record:
            row["repair_comparison"] = record["repair_comparison"]
        if extra := early.carry_limit(day, self.permit.purpose, self.permit.until):
            row["carry_until"] = extra
            if not early.carry_deadline(row):
                row.pop("carry_until")
        if source_ids is not None:
            from .source_outcomes import valid_ids

            validated = valid_ids(source_ids)
            if validated is not None:
                row["discovery_source_ids"] = validated
        if evidence["facts"]:
            row["lead_facts_binding"] = _lead_facts_binding(
                item["source"],
                item["url"],
                evidence["facts"],
                evidence["source_version"],
                evidence["original_title"],
            )
        if item.get("article_format") == "six":
            row["draft_format"] = "six"
        bind_draft(row)
        row["proof_binding"] = proof_binding(row)
        self._commit(row, *related)
        return True

    def saved(self):
        """Every article of this grant. The archived ones only count, and are never shown."""
        self.check(self.now())
        rows = [r for r in self.store.query(NEWS, "") if r["grant"] == self.permit.grant]
        self.check(self.now())
        return rows

    def rows(self, saved=None):
        # Retain the original NEWS for historical metrics, duplicate checks and expiry.
        return [r for r in (self.saved() if saved is None else saved) if "archived_at" not in r]

    def can_return(self, row):
        return (
            self.permit.purpose in ("daily", "early")
            and row["state"] in ("READY", "HELD", "REJECTED")
            and not row.get("rewrite_used")
            and not early.is_fact_replay(row)
            and "record_grant" not in row.get("release", {}).get("rights", {})
            and bool(row.get("selection") and row["evidence"].get("facts"))
            and self.now() < minute(date.fromisoformat(row["due"]), 6, 30)
            and millis(self.now()) < row["review_until"] * 1000
            and self._usable(row)
        )

    def _approval_closed(self, row, now):
        """Time limits only. Permission and the reviewed version are checked separately."""
        dated = "release" in row or self.permit.purpose == "early"
        return (dated and now > approval_cutoff(row)) or (
            self.permit.purpose != "demo" and millis(now) // 1000 >= early.evidence_end(row)
        )

    def _mornings(self, now, closed_today):
        """Today until its issue is final, then tomorrow. Skip a morning without permission."""
        today = now.date()
        tomorrow = today + timedelta(days=1)
        for day in (tomorrow,) if closed_today else (today, tomorrow):
            at = max(now, morning_times(day)[0])
            try:
                self.permit.check(at)
            except Hold:
                continue
            if self.target and self.store.get(ISSUE, day.isoformat()):
                continue  # A final issue is never opened again, even for another run.
            yield at

    def _publication_day(self, row, now, mornings, binding):
        """The next issue open to this version, if approved by now. Ranking can still defer it."""
        try:
            given = row["state"] == "APPROVED"
            real_at = self._real_at()
            if given:
                approved_at, valid = row["approved_at"], is_approved(row)
            else:
                approved_at, valid = millis(now), row["proof_binding"] == proof_binding(row)
                valid = valid and not self._approval_closed(row, now)
            for at in mornings if valid else ():
                day = at.date().isoformat()
                if (
                    in_issue(row, at, approved_at)
                    and (not given or applies(row, self.target, day, real_at))
                    and self._usable(row, binding, at=at)
                ):
                    return day
        except KeyError, TypeError, ValueError, AttributeError:
            pass  # A damaged record cannot be published. Keep the rest of the list.
        return None

    def _issue_days(self, row, now, mornings=None, binding=None):
        """Every issue that could carry the article if approved now, from the next open one.

        Saving the decision must find them all open. A run can skip a day, so a later issue can
        become final first. Freshness bounds the list, never a stored date.
        """
        if not self.target:
            return ()
        if mornings is None:
            mornings = list(self._mornings(now, now.time() >= time(7, 15)))
        binding = binding or self.store.get("SETUP", "READY")
        first = self._publication_day(row, now, mornings, binding)
        if not first:
            raise Hold("WINDOW_CLOSED")
        days = [first]
        last = row["approval"]["last"] if row["state"] == "APPROVED" else None
        following = date.fromisoformat(first) + timedelta(days=1)
        while in_issue(row, morning_times(following)[0], millis(now)):
            if last and following.isoformat() > last:
                break
            days.append(following.isoformat())
            following += timedelta(days=1)
        return days

    def _approval(self, row, days, binding=None):
        """Name the target, its issues and the real end of an approval given now."""
        if not self.target:
            return None
        from pjt03.operations.releases import publication_end

        binding = binding or self.store.get("SETUP", "READY")
        at, until = self._real_at(), publication_end(row, binding, self.permit)
        if at >= until:
            raise Hold("PERMISSION_CHANGED")
        return dict(target=self.target, first=days[0], last=days[-1], at=at, until=until)

    def _question_day(self, row, now):
        """Only schedule during the original review window, without retaining evidence longer."""
        if (
            row["state"] != "PUBLISHED"
            or row["with_question"]
            or not row["item"].get("question")
            or "question_approval" in row
            or "supplement" in row
            or "published_revision" not in row
            or row.get("listed") != now.date().isoformat()
            or not time(7) <= now.time() < time(7, 15)
            or millis(now) >= row.get("review_until", 0) * 1000
            or not row["evidence"].get("facts")
            or not in_force(row, self.target, self._real_at())
            or not is_approved(row)
        ):
            return None
        day = now.date() + timedelta(days=1)
        update = minute(day, 7)
        if (
            closed(update, self.permit.until)
            or (row.get("deadline") and row["deadline"] <= millis(update))
            or not self._usable(row, at=update)
        ):
            return None
        issue = self.store.get(ISSUE, row["listed"])
        rank = row.get("rank")
        if (
            issue.get("grant") == row["grant"]
            and type(rank) is int
            and 0 < rank <= len(issue.get("ids", [])) == len(issue.get("seals", []))
            and issue["ids"][rank - 1] == row["sk"]
            and issue["seals"][rank - 1] == row["seal"]
            and millis(minute(now.date(), 7)) <= issue.get("at", 0) <= millis(now)
            and not (self.target and self.store.get(ISSUE, day.isoformat()))
        ):
            return day.isoformat()
        return None

    def _replay_slots(self, rows, items):
        """Preview the shared ranking; publication rechecks permissions and time independently."""
        now = self.now()
        days = {
            i["date"] for i in items if i.get("fact_replay") and i["state"] in ("READY", "APPROVED")
        }
        for key in days:
            day = date.fromisoformat(key)
            release, _ = morning_times(day)
            if now.date() > day or (now >= release and self.store.get(ISSUE, key)):
                for item in items:
                    if (
                        item.get("fact_replay")
                        and item["date"] == key
                        and item["state"] == "APPROVED"
                    ):
                        item["publication_closed"] = True
                        item.pop("freshness_hours", None)
                continue
            limit = self.publication_limit(day)
            if limit is None:
                continue
            at = max(release, now)
            approved = [
                row
                for row in rows
                if row["state"] == "APPROVED" and row["due"] <= key and self._usable(row, at=at)
            ]
            preview, _ = self.select(approved, {}, at, len(approved))
            ranked = {eid: rank for rank, eid in enumerate(preview["ids"], 1)}
            for item in items:
                if item["state"] not in ("READY", "APPROVED") or item.get("approval_closed"):
                    continue
                if item.get("approval_day", item["date"]) != key and item["id"] not in ranked:
                    continue
                slots = dict(day=key, limit=limit, approved=len(ranked))
                if item["id"] in ranked:
                    slots["rank"] = ranked[item["id"]]
                item["slots"] = slots

    def admin(self, saved=None):
        from pjt03.daily.reapproval import propose

        rows = self.rows(saved)
        now = self.now()  # One instant for every date in this list.
        # The issue can become final before the morning window ends.
        closed_today = now.time() >= time(7, 15) or (
            now.time() >= time(7) and bool(self.store.get(ISSUE, now.date().isoformat()))
        )
        scheduled = self.permit.purpose in ("early", "daily")
        mornings = list(self._mornings(now, closed_today)) if scheduled else []
        binding = self.store.get("SETUP", "READY") if scheduled else None

        def current(row):
            view = _view(row, True)
            if "release" in row:
                view["release_granted"] = True
                if early.is_fact_replay(row):
                    view["fact_replay"] = True
            if self.permit.purpose in ("early", "daily"):
                view.update(
                    judge=quality.judge(row),
                    returnable=self.can_return(row)
                    and (
                        row["state"] != "REJECTED"
                        or occupied(rows, row["due"])
                        < self.review_limit(date.fromisoformat(row["due"]))
                    ),
                    edition=quality.edition(row),
                    history=[
                        {
                            k: entry[k]
                            for k in (
                                "version",
                                "action",
                                "seconds",
                                "human",
                                "fields",
                                "at",
                                "edition",
                            )
                            if k in entry
                        }
                        for entry in row.get("operator_log", [])
                    ],
                )
                if row["state"] in ("READY", "APPROVED"):
                    view["publication_day"] = self._publication_day(row, now, mornings, binding)
                if again := propose(self, row, now, mornings, binding):
                    view["reapproval"] = again.view
            if attachment := approved_attachment(row):
                if not attachment["activated_revision"] and now < minute(
                    date.fromisoformat(attachment["scheduled_for"]), 7, 15
                ):
                    if in_force(attachment, self.target, self._real_at()):
                        view["question_scheduled_for"] = attachment["scheduled_for"]
                elif not attachment["activated_revision"]:
                    view["question_missed_on"] = attachment["scheduled_for"]
            elif self._question_day(row, now):
                view["can_schedule_question"] = True
            if self.permit.purpose == "early" and row["state"] == "READY":
                first = date.fromisoformat(row["due"])
                cutoff = approval_cutoff(row)
                next_day = now > minute(first, 6, 45)
                view.update(
                    approval_day=(
                        first + timedelta(days=int(next_day and now <= cutoff))
                    ).isoformat(),
                    approval_last=cutoff.date().isoformat(),
                    carried=next_day and now <= cutoff,
                    approval_closed=now > cutoff,
                )
            if row.get("expired") or (
                row["state"] == "REJECTED"
                and row.get("retired_hash")
                and not any(e["action"] == "reject" for e in row.get("operator_log", []))
            ):
                view["expired"] = True
            if (
                self.permit.purpose in ("early", "daily")
                and not view.get("expired")
                and row["state"] in ("READY", "APPROVED")
            ):
                day = date.fromisoformat(view.get("approval_day", row["due"]))
                if row["state"] == "APPROVED":
                    day = max(day, now.date() + timedelta(days=int(closed_today)))
                if row["state"] == "APPROVED" or now <= approval_cutoff(row):
                    view["freshness_hours"] = early.publication_age(row, day) // 3600_000
            if "auto_repair" in row:
                view["auto_repair"] = row["auto_repair"]
            if "previous" in row and millis(now) // 1000 < row["review_until"]:
                view["previous"] = row["previous"]
            view["editable"] = (
                self.permit.purpose in ("daily", "rehearsal", "early")
                and "release" not in row
                and row.get("selection")
                and row["state"] in ("READY", "APPROVED", "HELD")
                and now < minute(date.fromisoformat(row["due"]), 6, 45)
            )
            expired = self.permit.purpose != "demo" and millis(now) // 1000 >= early.evidence_end(
                row
            )
            if expired:
                view.update(facts=[], original_title="審査期限終了")
            if (
                expired
                or view.get("expired")
                or (row.get("retired_hash") and not view.get("facts"))
            ):
                view["discovery_source_ids"] = None
                view["evidence_sources"] = None
            else:
                from .source_outcomes import valid_ids

                view["discovery_source_ids"] = valid_ids(row.get("discovery_source_ids"))
                view["evidence_sources"] = _evidence_sources(row, view)
                warnings.attach(row, view)
            return view

        items = []
        for row in sorted(rows, key=lambda r: (r["state"] != "READY", -r["published_at"])):
            if self._usable(row) and ("supplement" not in row or self._reader_approved(row)):
                items.append(current(row))
        if self.permit.purpose == "early":
            from pjt03.daily.reserve import suggest_reserve

            self._replay_slots(rows, items)
            suggest_reserve(self, rows, items)
        return items

    def reviews(self):
        self.check(self.now())
        rows = [
            {key: r.get(key) for key in ("day", "title", "reason", "state")}
            for r in self.store.query("REVIEW", "")
            if r["grant"] == self.permit.grant
        ]
        self.check(self.now())
        return rows

    def decide(
        self,
        id,
        version,
        action,
        reason,
        *,
        confirmed=False,
        confirmed_article_format=None,
        warning_reviews=None,
        reapproval_confirmation=None,
        review=None,
    ):
        row = self.store.get(NEWS, id)
        if not row or "archived_at" in row or row["revision"] != version:
            raise Hold("REVISION_MISMATCH")
        now = self.now()
        self.check(now, row["grant"])
        if "release" not in row and not self._usable(row):
            raise Hold("PERMISSION_CHANGED")
        if action in ("approve", "approve_both", "approve_question", "rewrite"):
            six = check_news_version(self.store, row)
            if six and action in ("approve_both", "approve_question"):
                raise Hold("REVIEW_REQUIRED")
            if action in ("approve", "approve_both") and (six or "discussion" in row["item"]):
                if (
                    confirmed_article_format != ("six" if six else "legacy")
                    or confirmed is not True
                ):
                    raise Hold("REVIEW_REQUIRED")
            elif confirmed_article_format is not None:
                raise Hold("REVISION_MISMATCH")
        elif confirmed_article_format is not None:
            raise Hold("INVALID_ACTION")
        if warning_reviews is not None and (
            action != "approve" or confirmed_article_format != "six"
        ):
            raise Hold("INVALID_ACTION")
        again = None
        if reapproval_confirmation is not None:
            from pjt03.daily.reapproval import propose

            if action not in ("approve", "approve_both") or confirmed is not True:
                raise Hold("REVIEW_REQUIRED")
            again = propose(self, row, now)
            if not again or again.view["confirmation"] != reapproval_confirmation:
                raise Hold("REVISION_MISMATCH")
        schedule = action == "approve_question" and row["state"] == "PUBLISHED"
        days = ()  # The issues that this approval is for.
        if "release" in row and action.startswith("approve"):
            if not schedule and now > approval_cutoff(row):
                raise Hold("WINDOW_CLOSED")
            if not self._usable(row):
                raise Hold("PERMISSION_CHANGED")
        if (
            action in ("approve", "approve_both", "approve_question")
            and type(reason) is str
            and len(reason) <= 2000
            and not reason.strip()
        ):
            reason = "承認（コメントなし）"
        note = plain(reason, jp=False)
        if self.permit.purpose in ("daily", "early"):
            quality.record(row, now, action, review)
        previous, proof = None, None
        if again:
            # Recorded as approved above. From here on it is approved like a waiting draft.
            previous = {
                k: row[k] for k in ("seal", "approved_at", "with_question", "approval") if k in row
            }
            row.update(state=again.row["state"], proof_binding=again.row["proof_binding"])
        related = ()
        if action == "rewrite":
            from pjt03.daily.followup import request_rewrite

            related = request_rewrite(self, row, note, confirmed)
        elif action == "hide" and row["state"] in ("PUBLISHED", "APPROVED"):
            row.update(state="HIDDEN", hidden_at=millis(now))
        elif schedule:
            day = self._question_day(row, now)
            if not day:
                raise Hold("WINDOW_CLOSED")
            row["question_approval"] = question_approval(
                row, millis(now), day, approval=self._approval(row, [day])
            )
            days = [day]
        elif (
            action == "approve_question" and row["state"] == "APPROVED" and not row["with_question"]
        ):
            if not is_approved(row) or not row["item"]["question"]:
                raise Hold("NO_QUESTION")
            if not in_force(row, self.target, self._real_at()):
                raise Hold("PERMISSION_CHANGED")
            if (
                millis(now) > millis(minute(now.date(), 6, 45))
                and now.date().isoformat() >= row["due"]
                or millis(now) // 1000 >= row["review_until"]
            ):
                raise Hold("WINDOW_CLOSED")
            days = self._issue_days(row, now)
            row.update(with_question=True, approved_at=millis(now))
            row["seal"] = article_seal(row)
        elif row["state"] == "HELD" and action == "reject":
            row.update(state="REJECTED")
        elif row["state"] != "READY":
            raise Hold("REVISION_MISMATCH")
        elif action == "reject":
            row.update(state="REJECTED")
        elif action in ("approve", "approve_both"):
            if self.permit.purpose == "early" and now > approval_cutoff(row):
                raise Hold("WINDOW_CLOSED")
            if self.permit.purpose != "demo" and millis(now) // 1000 >= early.evidence_end(row):
                raise Hold("WINDOW_CLOSED")
            if row.get("proof_binding") != proof_binding(row):
                raise Hold("REVISION_MISMATCH")
            warnings.require_reviews(row, warning_reviews)
            if _flags(row) and confirmed is not True:
                raise Hold("REVIEW_REQUIRED")
            if action == "approve_both" and not row["item"]["question"]:
                raise Hold("NO_QUESTION")
            # The confirmed issues, not those of a later reading.
            days = again.days if again else self._issue_days(row, now)
            if approval := again.approval if again else self._approval(row, days):
                row["approval"] = approval
            proof = row.pop("proof_binding")
            row.update(
                state="APPROVED", approved_at=millis(now), with_question=action == "approve_both"
            )
            row["seal"] = article_seal(row)
        else:
            raise Hold("INVALID_ACTION")
        if (
            row.get("carry_until")
            and row["state"] in ("APPROVED", "REJECTED", "HIDDEN")
            and millis(now) >= early.evidence_end(row) * 1000
            and row["evidence"].get("facts")
        ):
            from pjt03.daily.retention import redact_evidence

            redact_evidence(row)
        log = dict(
            **decision_key(self.store, id, version),
            at=millis(now),
            action=action,
            confirmed=confirmed is True,
            reason=note,
            grant=row["grant"],
            seal=row.get("seal"),
            **({"real_at": self._real_at()} if self.target else {}),
            **({"approval": row["approval"]} if "approval" in row else {}),
            **({"retention_until": row["retention_until"]} if "retention_until" in row else {}),
        )
        if warning_reviews:
            log["warning_reviews"] = warning_reviews
        if self.target and proof:
            log["proof"] = proof
        if again:
            log["reapproval"] = dict(
                reason=again.view["reason"],
                confirmation=reapproval_confirmation,
                previous=previous,
            )
        if schedule:
            log["question_approval"] = row["question_approval"]
        if action in ("approve", "rewrite", "reject"):
            if action == "reject":
                check_news_version(self.store, row)
            bind_draft(row)
        still_open = tuple((ISSUE, day, None) for day in days) if self.target else ()
        if still_open:
            # Saved with every approval, so that an issue selected before it is selected again.
            pk, sk = APPROVAL_REVISION
            related = (*related, self.store.get(pk, sk) or dict(pk=pk, sk=sk))
        self._commit(row, log, *related, unchanged=still_open, end=again and again.end)

    def select(self, rows, night, at, limit):
        """Choose an issue, or preview one, by the same rules."""
        return prepare_issue(
            rows,
            night,
            at,
            self.permit.grant,
            limit=limit,
            target=self.target,
            real_at=self._real_at(),
        )

    def publish(self):
        now = self.now()
        day = now.date()
        key = day.isoformat()
        if now < morning_times(day)[0]:
            raise Hold("TOO_EARLY")
        self.check(now)
        existing = self.store.get(ISSUE, key)
        if existing:
            self.check(now, existing["grant"])
            if existing.get("target") != self.target:
                raise Hold("STORE_CONFLICT")  # The day is final, but not for this target.
            return existing
        approvals = ()
        if self.target:  # Read before the articles. None means that nothing was approved yet.
            revision = self.store.get(*APPROVAL_REVISION).get("revision")
            approvals = ((*APPROVAL_REVISION, revision),)
        eligible = [row for row in self.rows() if self._usable(row)]
        night = self.store.get("NIGHT", key)
        # Each row can enter and then leave its time window at most once.
        # Rebuild from untouched snapshots before any writes take place.
        for _ in range(2 * len(eligible) + 1):
            now = self.now()
            if now.date() != day:
                raise Hold("PERMISSION_CHANGED")
            issue, changes = self.select(eligible, night, now, self.publication_limit(day))
            if self._commit(issue, *changes, unchanged=approvals):
                return issue
        raise Hold("STORE_CONFLICT")

    def _reader_rows(self):
        """Unlike rows(), pass a row that lost its grant to the approval check, which hides it."""
        self.check(self.now())
        grant = self.permit.grant
        rows = [
            r
            for r in self.store.query(NEWS, "")
            if r.get("grant", grant) == grant and "archived_at" not in r
        ]
        self.check(self.now())
        return rows

    def _reader_approved(self, row):
        """Hide only the article whose approval cannot be verified. Publication stays strict."""
        error_type = None
        try:
            if is_approved(row):
                return True
        except (KeyError, TypeError) as exc:
            error_type = type(exc).__name__
        if row["sk"] not in self._hidden:  # One request reads the same list more than once.
            self._hidden.add(row["sk"])
            emit_hidden_article_log(
                purpose=self.permit.purpose, target_day=row.get("listed"), error_type=error_type
            )
        return False

    def detail(self, id):
        return self.publication(id)[0]

    def publication(self, id):
        """Return the public projection and its exact backing row for conditional writes."""
        row = self.store.get(NEWS, id)
        if (
            not row
            or "archived_at" in row
            or row["state"] != "PUBLISHED"
            or not self._reader_approved(row)
            or not self._usable(row)
        ):
            raise Hold("UNAVAILABLE")
        self.check(self.now(), row["grant"])
        return _view(row), row

    def answer(self, id, version, choice, reason):
        item = self.detail(id)
        quiz = item["question"]
        if type(version) is not int or item["version"] != version or not quiz:
            raise Hold("UNAVAILABLE")
        return item, feedback(quiz, choice, reason)

    def issue_order(self):
        issues = sorted(self.store.query(ISSUE, ""), key=lambda i: i["sk"], reverse=True)
        return {day["sk"]: day["ids"] for day in issues if day["grant"] == self.permit.grant}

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
        for row in self._reader_rows():
            if (
                row["state"] != "PUBLISHED"
                or not self._reader_approved(row)
                or not self._usable(row)
            ):
                continue
            item = _view(row)
            visible += int(item["date"] == today)
            if (
                start <= date.fromisoformat(item["date"]) <= end
                and (
                    not number
                    or number == item["primary"]
                    or ("related" in item and number in item["related"])
                )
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
