"""One durable review queue. CAS the approved content, listing and question together."""

from copy import deepcopy
from datetime import date, datetime, time, timedelta
from urllib.parse import urlsplit

from pjt03.adapters.dynamo import Conflict, Store
from pjt03.common.attribution import PRODUCT_KINDS, publisher_name
from pjt03.common.clock import JST, closed, earliest, millis, moment, morning_times, utc
from pjt03.common.config import OperationsLedger, digest, encoded
from pjt03.common.diagnostics import emit_hidden_article_log
from pjt03.common.rehearsal import RETENTION, policy_day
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
from pjt03.daily.publication import (
    ISSUE,
    in_issue,
    issue_entries,
    named,
    names_article,
    prepare_issue,
    publication_metrics,
    published_day,
    read_issue,
)
from pjt03.daily.read_model import (
    ReadModelArticle,
    any_source_stopped,
    article_stop_write,
    build_read_model_rows,
    check_tx_limits,
    find_read_news_body_for_takedown,
    is_article_stopped,
    is_legacy_article_id,
    is_source_stopped,
    legacy_article_days,
    legacy_article_matches,
    legacy_issue_matches,
    read_model_item,
    read_news_sk,
    read_pk,
    real_now_ms,
    stop_pk,
    takedown_decision_key,
    takedown_versions,
    valid_issue_sk,
    valid_read_issue_row,
    valid_read_news_body_row,
    valid_read_news_question_row,
    validate_legacy_issues,
)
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


def stored_ends(row, manual):
    """The seconds from which the stored text may not be shown, each in real time.

    The `expires_at` of a manual run follows its simulated clock, and ends nothing here.
    """
    if manual:
        return [row.get("retention_until")]
    return [row[k] for k in ("retention_until", "expires_at") if k in row]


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
        self.edition = None, "PENDING", None  # As the last list found it.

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
        is_issue = rows[0]["pk"] == ISSUE
        binding = None
        if is_issue and grant is not None:
            binding = self.store.get("SETUP", "READY")
            conditions["setup_revision"] = binding["revision"]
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
            if binding is None:
                binding = self.store.get("SETUP", "READY")
            now = self.now()
            if not all(self.readable(r, binding, at=now) for r in protected):
                if is_issue and any(any_source_stopped(self.store, r) for r in protected):
                    raise Conflict
                raise Hold("PERMISSION_CHANGED")
            if any(any_source_stopped(self.store, r) for r in protected):
                if is_issue:
                    raise Conflict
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
        read_rows = ()
        if is_issue:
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
                real_now = utc(self.store.run.clock.now())
                if not all(_retained(row, real_now) for row in rows[1:] if row["pk"] == NEWS):
                    raise Hold("PERMISSION_CHANGED")
            elif self.permit.purpose == "daily":
                if not all(self.readable(row, at=now) for row in rows[1:] if row["pk"] == NEWS):
                    raise Hold("PERMISSION_CHANGED")
            if any(
                is_legacy_article_id(self.store, row["sk"]) for row in rows[1:] if row["pk"] == NEWS
            ):
                raise Hold("PURPOSE_DENIED")
            if any(
                is_article_stopped(self.store, row["sk"]) or any_source_stopped(self.store, row)
                for row in rows[1:]
                if row["pk"] == NEWS
            ):
                raise Conflict
            issue["at"] = millis(now)
            if self.target:
                read_rows = tuple(
                    build_read_model_rows(
                        issue,
                        [r for r in rows[1:] if r["pk"] == NEWS],
                        binding=binding,
                        permit=self.permit,
                        target=self.target,
                        real_now=utc(self.store.run.clock.now()),
                        max_retention=RETENTION,
                        view_fn=_view,
                    )
                )
        if end is not None and self._real_at() // 1000 >= end:
            raise Hold("PERMISSION_CHANGED")
        if is_issue and self.target:
            check_tx_limits(self.store.plan_commit(*rows, *read_rows, **conditions))
        self.store.commit(*rows, *read_rows, **conditions)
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
        if (
            eid in self.permit.excluded
            or is_article_stopped(self.store, eid)
            or is_legacy_article_id(self.store, eid)
            or (release and any_source_stopped(self.store, release["rights"], is_rights=True))
            or record["status"] != "DRAFT"
            or record["event_id"] != eid
        ):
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

    def found(self):
        """saved(), and apart from it each article whose grant cannot be told.

        Only to show, decide on and publish the others. Whoever collects or compares articles
        needs every one of them, and still stops at it.
        """
        self.check(self.now())
        own, unclear = [], []
        for row in self.store.query(NEWS, ""):
            if row.get("grant") == self.permit.grant:
                own.append(row)
            elif not named(row.get("grant")):
                unclear.append(row)
        self.check(self.now())
        return own, unclear

    def taken(self, day, found=None):
        """occupied(), where an article of that day holds its place also if it cannot be told."""
        own, unclear = found or self.found()
        rows = [r | dict(state=r.get("state")) for r in own + unclear if "archived_at" not in r]
        return occupied(rows, day)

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
            and self.readable(row)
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
                    and self.readable(row, binding, at=at)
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
            or not self.readable(row, at=update)
            or is_article_stopped(self.store, row["sk"])
            or is_legacy_article_id(self.store, row["sk"])
            or any_source_stopped(self.store, row)
        ):
            return None
        issue = self.store.get(ISSUE, row["listed"])
        entries, at, rank = issue_entries(issue), moment(issue.get("at")), row.get("rank")
        if (
            entries is not None
            and at is not None
            and publication_metrics(issue)["publication_integrity"] in (None, "OK")
            and issue["grant"] == row["grant"]
            and type(rank) is int
            and 0 < rank <= len(entries)
            and entries[rank - 1] == (row["sk"], row["seal"])
            and minute(now.date(), 7) <= at <= now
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

    def admin(self, found=None):
        from pjt03.daily.reapproval import propose

        found = found or self.found()
        rows = [r for part in found for r in part if "archived_at" not in r and self._known(r)]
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
                        or self.taken(row["due"], found)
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
            if (
                self.readable(row)
                and not any_source_stopped(self.store, row)
                and ("supplement" not in row or self._reader_approved(row))
            ):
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
        if not row and action == "hide" and stop_pk(self.store) is not None:
            now = self.now()
            self.check(now)
            if (
                confirmed_article_format is not None
                or warning_reviews is not None
                or reapproval_confirmation is not None
            ):
                raise Hold("INVALID_ACTION")
            read_body = find_read_news_body_for_takedown(
                self.store, id, expected_grant=self.permit.grant
            )
            if read_body is None or version not in takedown_versions(self.store, id, read_body):
                raise Hold("REVISION_MISMATCH")
            note = plain(reason, jp=False)
            stop_rows, stop_checks = article_stop_write(
                self.store, id, real_now_ms(self.store, now)
            )
            key = takedown_decision_key(self.store, id, version, now, suffix="HIDE")
            log = dict(
                **key,
                at=millis(now),
                action="hide",
                confirmed=confirmed is True,
                reason=note,
                grant=self.permit.grant,
                seal=read_body.get("seal"),
                real_at=self._real_at(),
                read_model_only=True,
            )
            self._commit(log, *stop_rows, unchanged=stop_checks)
            return
        if not row or "archived_at" in row or row["revision"] != version:
            raise Hold("REVISION_MISMATCH")
        if not self._known(row):
            raise Hold("REVISION_MISMATCH" if named(row.get("grant")) else "PERMISSION_CHANGED")
        now = self.now()
        self.check(now, row["grant"])
        if "release" not in row and not (
            self.readable(row)
            if action in ("approve", "approve_both", "approve_question", "rewrite")
            else self._usable(row)
        ):
            raise Hold("PERMISSION_CHANGED")
        if action in ("approve", "approve_both", "approve_question", "rewrite"):
            if (
                is_article_stopped(self.store, id)
                or is_legacy_article_id(self.store, id)
                or any_source_stopped(self.store, row)
            ):
                raise Hold("PERMISSION_CHANGED")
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
            if not self.readable(row):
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
        stop_checks = ()
        was_published = row["state"] == "PUBLISHED"
        if action == "rewrite":
            from pjt03.daily.followup import request_rewrite

            related = request_rewrite(self, row, note, confirmed)
        elif action == "hide" and row["state"] in ("PUBLISHED", "APPROVED"):
            row.update(state="HIDDEN", hidden_at=millis(now))
            if was_published:
                stop_rows, stop_checks = article_stop_write(
                    self.store, id, real_now_ms(self.store, now)
                )
                related = (*related, *stop_rows)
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
            # Read APPROVAL_REVISION BEFORE found() and assembly so concurrent approvals
            # cannot both pass the 100-op / 4MB check against stale snapshots.
            pk, sk = APPROVAL_REVISION
            approval_marker = self.store.get(pk, sk) or dict(pk=pk, sk=sk)
            self._check_approval_limits(row, days, approval_rev=approval_marker.get("revision"))
            related = (*related, approval_marker)
        self._commit(
            row, log, *related, unchanged=(*still_open, *stop_checks), end=again and again.end
        )

    def _check_approval_limits(self, candidate_row, days, *, approval_rev):
        """Dry-run publish assembly across every open future issue day before committing approval."""
        binding = self.store.get("SETUP", "READY")
        real_now = utc(self.store.run.clock.now())
        grant = self.permit.grant if self.permit.purpose != "demo" else None
        sim_candidate = deepcopy(candidate_row)
        sim_candidate["revision"] = candidate_row.get("revision", 0) + 1
        found_rows = [r for part in self.found() for r in part]
        legacy_ids = set(legacy_article_days(self.store))
        sim_approvals = ((*APPROVAL_REVISION, approval_rev),)
        for day_str in days:
            day = date.fromisoformat(day_str)
            sim_at = morning_times(day)[0]
            eligible = []
            replaced = False
            for r in found_rows:
                if r["sk"] == sim_candidate["sk"]:
                    cur = deepcopy(sim_candidate)
                    replaced = True
                else:
                    cur = r
                if (
                    "archived_at" not in cur
                    and self._known(cur)
                    and self.readable(cur, binding, at=sim_at)
                    and not is_article_stopped(self.store, cur["sk"])
                    and cur["sk"] not in legacy_ids
                    and not any_source_stopped(self.store, cur)
                ):
                    eligible.append(cur)
            if not replaced:
                eligible.append(deepcopy(sim_candidate))
            night = self.store.get("NIGHT", day_str)
            sim_issue, sim_changes = prepare_issue(
                eligible,
                night,
                sim_at,
                self.permit.grant,
                limit=self.publication_limit(day),
                target=self.target,
                real_at=self._real_at(),
            )
            sim_issue.pop("_recheck_at", None)
            sim_read_rows = build_read_model_rows(
                sim_issue,
                sim_changes,
                binding=binding,
                permit=self.permit,
                target=self.target,
                real_now=real_now,
                max_retention=RETENTION,
                view_fn=_view,
            )
            planned = self.store.plan_commit(
                sim_issue,
                *sim_changes,
                *sim_read_rows,
                active_grant=grant,
                setup_revision=binding["revision"],
                unchanged=sim_approvals,
            )
            check_tx_limits(planned)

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
        # One without a state or grant is only looked at while its text may still be shown.
        legacy_ids = set(legacy_article_days(self.store))
        eligible = [
            row
            for part in self.found()
            for row in part
            if "archived_at" not in row
            and (self._known(row), self.readable(row))[1]
            and not is_article_stopped(self.store, row["sk"])
            and row["sk"] not in legacy_ids
            and not any_source_stopped(self.store, row)
        ]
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

    def readable(self, row, binding=None, *, at=None):
        """Whether its text may be shown now. Withdrawing an article does not ask this."""
        if self.permit.purpose == "daily":  # `_usable` already looks at the end of a manual row.
            ends = stored_ends(row, manual=False)
            when = (at or self.now()).timestamp()
            if not all(type(end) is int and when < end for end in ends):
                return False
        return self._usable(row, binding, at=at)

    def _reader_rows(self):
        """Unlike rows(), pass on a row that lost its grant, which is then hidden and reported."""
        return [row for part in self.found() for row in part]

    def _reader_approved(self, row, issue_of=None):
        """Hide only the article whose approval cannot be verified. Publication stays strict.

        For a reader, its issue must name it as well. No other day or place stands in for the one
        it recorded. The operator may still withdraw it when the issue cannot be read.
        """
        error_type, day = None, row.get("listed")
        try:
            if is_approved(row) and (
                issue_of is None or named(day) and names_article(issue_of(day), row)
            ):
                return True
        except (KeyError, TypeError) as exc:
            error_type = type(exc).__name__
        self._report(row, error_type)
        return False

    def _known(self, row):
        """Without a state or a grant, nothing may be done with an article. None is made up."""
        lost = [k for k in ("state", "grant") if not named(row.get(k))]
        if lost:
            self._report(row, None if all(k in row for k in lost) else "KeyError")
        return not lost

    def _report(self, row, error_type=None):
        if row["sk"] not in self._hidden:  # One request reads the same list more than once.
            self._hidden.add(row["sk"])
            emit_hidden_article_log(
                purpose=self.permit.purpose, target_day=row.get("listed"), error_type=error_type
            )

    def _uses_read_model(self) -> bool:
        """Whether reader paths use pinned owner READ#ISSUE/READ#NEWS/READ#STOP partitions."""
        return (
            type(self.target) is dict
            and self.target.get("readers") == "owner"
            and stop_pk(self.store) is not None
        )

    def _legacy_issues(self):
        """Return validated CURRENT.legacy_issues on a pinned owner ledger, or None."""
        run = getattr(self.store, "run", None)
        if run is None or self.target is None:
            return None
        if "legacy_issues" not in run.marker:
            return None
        return validate_legacy_issues(run.marker["legacy_issues"], expected_grant=self.permit.grant)

    def detail(self, id):
        return self.publication(id)[0]

    def _publication_legacy(self, id, legacy_issues, legacy_days):
        row = self.store.get(NEWS, id)
        if not row or "archived_at" in row or not self._known(row) or row["state"] != "PUBLISHED":
            raise Hold("UNAVAILABLE")
        day = row.get("listed")
        issue = self.store.get(ISSUE, day) if named(day) else {}
        if not self._reader_approved(row, lambda _: issue) or not self.readable(row):
            raise Hold("UNAVAILABLE")
        if legacy_issues is not None:
            if named(day) and day in legacy_issues:
                legacy = legacy_issues[day]
                if not legacy_issue_matches(legacy, issue) or not legacy_article_matches(
                    legacy, row
                ):
                    raise Hold("UNAVAILABLE")
            elif row["sk"] in legacy_days:
                raise Hold("UNAVAILABLE")
        self.check(self.now(), row["grant"])
        if is_article_stopped(self.store, row["sk"]) or any_source_stopped(self.store, row):
            raise Hold("UNAVAILABLE")
        return _view(row), row

    def _check_legacy_read_model_collision(
        self, legacy_issues, legacy_days, raw_issues, raw_news=()
    ):
        """Fail closed if any READ#ISSUE or READ#NEWS overlaps CURRENT.legacy_issues."""
        if legacy_issues is None:
            return
        for raw_issue in raw_issues:
            if not isinstance(raw_issue, dict):
                continue
            if type(raw_issue.get("sk")) is str and raw_issue["sk"] in legacy_issues:
                raise Hold("PURPOSE_DENIED")
            ids = raw_issue.get("ids")
            if isinstance(ids, list) and any(
                type(eid) is str and eid in legacy_days for eid in ids
            ):
                raise Hold("PURPOSE_DENIED")
            updates = raw_issue.get("question_updates")
            if isinstance(updates, list) and any(
                isinstance(entry, dict)
                and type(entry.get("id")) is str
                and entry["id"] in legacy_days
                for entry in updates
            ):
                raise Hold("PURPOSE_DENIED")
        for raw_n in raw_news:
            if not isinstance(raw_n, dict):
                continue
            if (type(raw_n.get("listed")) is str and raw_n["listed"] in legacy_issues) or (
                type(raw_n.get("id")) is str and raw_n["id"] in legacy_days
            ):
                raise Hold("PURPOSE_DENIED")

    def _publication_read_model(self, id):
        legacy_issues = self._legacy_issues()
        legacy_days = (
            {e["id"]: d for d, rec in legacy_issues.items() for e in rec["entries"]}
            if legacy_issues is not None
            else {}
        )
        ledger_id = self.target["ledger"]
        issue_pk = read_pk(ledger_id, "ISSUE")
        news_pk = read_pk(ledger_id, "NEWS")
        stop = stop_pk(self.store)

        if type(id) is str and id in legacy_days:
            raw_issues = list(self.store.query(issue_pk, ""))
            try:
                self._check_legacy_read_model_collision(legacy_issues, legacy_days, raw_issues)
            except Hold:
                raise Hold("UNAVAILABLE") from None
            if id and any(self.store.query(news_pk, id + "#")):
                raise Hold("UNAVAILABLE")
            return self._publication_legacy(id, legacy_issues, legacy_days)

        if type(id) is not str or not id:
            raise Hold("UNAVAILABLE")
        raw_issues = list(self.store.query(issue_pk, ""))
        try:
            self._check_legacy_read_model_collision(legacy_issues, legacy_days, raw_issues)
        except Hold:
            raise Hold("UNAVAILABLE") from None

        body_matches = []
        question_matches = []
        for raw_issue in raw_issues:
            if not valid_read_issue_row(
                raw_issue,
                expected_pk=issue_pk,
                expected_grant=self.permit.grant,
                expected_target=self.target,
            ):
                continue
            for rank, (eid, seal, first_rev) in enumerate(
                zip(
                    raw_issue["ids"],
                    raw_issue["seals"],
                    raw_issue["first_revisions"],
                    strict=True,
                ),
                1,
            ):
                if eid == id:
                    body_matches.append((raw_issue, rank, seal, first_rev))
            for entry in raw_issue.get("question_updates", ()):
                if entry["id"] == id:
                    question_matches.append((raw_issue, entry))

        if len(body_matches) != 1:
            raise Hold("UNAVAILABLE")

        issue, rank, seal, first_rev = body_matches[0]
        try:
            body_sk = read_news_sk(id, first_rev, question=False)
        except Hold:
            raise Hold("UNAVAILABLE") from None
        body = self.store.get(news_pk, body_sk)
        real_now = utc(self.store.run.clock.now())
        if not valid_read_news_body_row(
            body,
            issue,
            expected_pk=news_pk,
            expected_grant=self.permit.grant,
            expected_target=self.target,
            real_now=real_now,
        ):
            raise Hold("UNAVAILABLE")
        if body["rank"] != rank or body["seal"] != seal:
            raise Hold("UNAVAILABLE")

        self.check(self.now(), body["grant"])
        if is_article_stopped(self.store, id) or any(
            is_source_stopped(self.store, d) for d in body["source_digests"]
        ):
            raise Hold("UNAVAILABLE")

        active_q = None
        active_q_issue = None
        question_phys_rev = None
        try:
            q_sk = read_news_sk(id, first_rev, question=True)
        except Hold:
            q_sk = None
        if q_sk is not None:
            phys_q = Store.get(self.store, news_pk, q_sk)
            if phys_q:
                q_rev = phys_q.get("revision")
                if type(q_rev) is not int or q_rev < 1:
                    raise Hold("UNAVAILABLE")
                question_phys_rev = q_rev
                if not question_matches and valid_issue_sk(phys_q.get("scheduled_for")):
                    # Handle a publish that landed between the READ#ISSUE query and phys_q read.
                    late_issue = self.store.get(issue_pk, phys_q["scheduled_for"])
                    if valid_read_issue_row(
                        late_issue,
                        expected_pk=issue_pk,
                        expected_grant=self.permit.grant,
                        expected_target=self.target,
                    ):
                        for entry in late_issue.get("question_updates", ()):
                            if entry["id"] == id:
                                question_matches.append((late_issue, entry))
                if len(question_matches) == 1:
                    q_issue, qu_entry = question_matches[0]
                    if valid_read_news_question_row(
                        phys_q,
                        body,
                        q_issue,
                        qu_entry,
                        expected_pk=news_pk,
                        expected_grant=self.permit.grant,
                        expected_target=self.target,
                        real_now=real_now,
                    ) and not any(
                        is_source_stopped(self.store, d) for d in phys_q["source_digests"]
                    ):
                        active_q = phys_q
                        active_q_issue = q_issue

        item = read_model_item(body, active_q)
        backing = ReadModelArticle(
            issue_pk=issue_pk,
            news_pk=news_pk,
            stop_pk=stop,
            article_id=id,
            body=body,
            issue=issue,
            question=active_q,
            question_issue=active_q_issue,
            question_physical_revision=question_phys_rev,
        )
        return item, backing

    def publication(self, id):
        """Return the public projection and its exact backing row for conditional writes."""
        if self._uses_read_model():
            return self._publication_read_model(id)
        legacy_issues = self._legacy_issues()
        legacy_days = (
            {e["id"]: d for d, rec in legacy_issues.items() for e in rec["entries"]}
            if legacy_issues is not None
            else {}
        )
        return self._publication_legacy(id, legacy_issues, legacy_days)

    def answer(self, id, version, choice, reason):
        item = self.detail(id)
        quiz = item["question"]
        if type(version) is not int or item["version"] != version or not quiz:
            raise Hold("UNAVAILABLE")
        return item, feedback(quiz, choice, reason)

    def _issue_order_read_model(self):
        legacy_issues = self._legacy_issues()
        legacy_days = (
            {e["id"]: d for d, rec in legacy_issues.items() for e in rec["entries"]}
            if legacy_issues is not None
            else {}
        )
        days, placed = {}, set()
        if legacy_issues is not None:
            for legacy_day, legacy in legacy_issues.items():
                places = {entry["id"]: entry["rank"] for entry in legacy["entries"]}
                days[legacy_day] = places
                placed.update(places)
        ledger_id = self.target["ledger"]
        issue_pk = read_pk(ledger_id, "ISSUE")
        raw_issues = list(self.store.query(issue_pk, ""))
        self._check_legacy_read_model_collision(legacy_issues, legacy_days, raw_issues)
        for raw_issue in raw_issues:
            day = raw_issue.get("sk") if isinstance(raw_issue, dict) else None
            if not valid_read_issue_row(
                raw_issue,
                expected_pk=issue_pk,
                expected_grant=self.permit.grant,
                expected_target=self.target,
            ):
                continue
            places = {
                key: place for place, key in enumerate(raw_issue["ids"], 1) if key not in placed
            }
            if places:
                days[day] = places
                placed.update(places)
        return {day: sorted(days[day], key=days[day].get) for day in sorted(days, reverse=True)}

    def issue_order(self):
        """The place of every article that was ever listed, whether or not it may still be read.

        A page that was cut off after an article goes on from here. Nothing is shown because of it.
        """
        if self._uses_read_model():
            return self._issue_order_read_model()
        days, placed = {}, set()
        for issue in self.store.query(ISSUE, ""):
            ids, whose = issue.get("ids"), issue.get("grant")
            if isinstance(ids, list) and (whose == self.permit.grant or not named(whose)):
                places = {key: place for place, key in reversed([*enumerate(ids, 1)]) if named(key)}
                days[issue["sk"]] = places
                placed.update(places)
        for row in self.store.query(NEWS, ""):  # Also those whose issue no longer names them.
            day, rank = row.get("listed"), row.get("rank")
            if (
                row.get("grant") == self.permit.grant
                and named(day)
                and type(rank) is int
                and row["sk"] not in placed
            ):
                days.setdefault(day, {})[row["sk"]] = rank
        return {day: sorted(days[day], key=days[day].get) for day in sorted(days, reverse=True)}

    def _edition(self, issue, visible, had_article):
        """What today's issue is called with this many of its articles open, and when it was saved.

        Nothing else tells it, neither the words of a list nor the pages of a reader.
        `had_article` is whether any article was published today, also if it is hidden by now.
        """
        whose, at = issue.get("grant"), moment(issue.get("at"))
        if not issue:
            return ("FAILED" if had_article else "PENDING"), None
        if named(whose) and whose != self.permit.grant:
            return "PENDING", None
        entries, metrics = read_issue(issue, had_article)
        if (
            issue.get("partial") is not False
            or at is None
            or entries is None
            or metrics["publication_integrity"] not in (None, "OK")
        ):
            state = "PARTIAL" if visible else "FAILED"
        elif visible:
            state = "PUBLISHED"
        else:
            state = "WITHHELD" if entries or issue["pending"] else "EMPTY"
        return state, at if named(whose) else None

    def _reader_edition(self):
        """Read today's issues and articles together, re-reading once if an issue just landed."""
        for attempt in range(2):
            today = self.now().date().isoformat()
            issues = {issue["sk"]: issue for issue in self.store.query(ISSUE, "")}
            rows = self._reader_rows()
            had_article = any(published_day(row, self.permit.grant) == today for row in rows)
            if (
                not issues.get(today)
                and had_article
                and attempt == 0
                and self.store.get(ISSUE, today)
            ):
                continue
            return today, issues, rows, had_article

    def _listing_read_model(self, start, end, number, q):
        legacy_issues = self._legacy_issues()
        legacy_days = (
            {e["id"]: d for d, rec in legacy_issues.items() for e in rec["entries"]}
            if legacy_issues is not None
            else {}
        )
        ledger_id = self.target["ledger"]
        issue_pk = read_pk(ledger_id, "ISSUE")
        news_pk = read_pk(ledger_id, "NEWS")

        for attempt in range(2):
            today = self.now().date().isoformat()
            raw_read_issues = list(self.store.query(issue_pk, ""))
            raw_read_news = list(Store.query(self.store, news_pk, ""))
            real_now_ts = self.store.run.clock.now().timestamp()
            read_issue_days = {
                r["sk"] for r in raw_read_issues if isinstance(r, dict) and type(r.get("sk")) is str
            }
            has_today_read_news = any(
                isinstance(r, dict)
                and r.get("listed") == today
                and r.get("grant") == self.permit.grant
                and type(r.get("expires_at")) is int
                and real_now_ts < r["expires_at"]
                and not (type(r.get("sk")) is str and r["sk"].endswith("#Q"))
                for r in raw_read_news
            )
            if (
                today not in read_issue_days
                and has_today_read_news
                and attempt == 0
                and self.store.get(issue_pk, today)
            ):
                continue
            break

        self._check_legacy_read_model_collision(
            legacy_issues, legacy_days, raw_read_issues, raw_read_news
        )

        valid_read_issues = {}
        invalid_read_issue_days = set()
        id_issue_counts = {}
        question_updates_by_id = {}
        for raw_issue in raw_read_issues:
            day = raw_issue.get("sk") if isinstance(raw_issue, dict) else None
            if not valid_read_issue_row(
                raw_issue,
                expected_pk=issue_pk,
                expected_grant=self.permit.grant,
                expected_target=self.target,
            ):
                if type(day) is str:
                    invalid_read_issue_days.add(day)
                continue
            if day in valid_read_issues:
                invalid_read_issue_days.add(day)
                del valid_read_issues[day]
                continue
            valid_read_issues[day] = raw_issue
            for eid in raw_issue["ids"]:
                id_issue_counts[eid] = id_issue_counts.get(eid, 0) + 1
            for entry in raw_issue.get("question_updates", ()):
                question_updates_by_id.setdefault(entry["id"], []).append((raw_issue, entry))

        read_news_by_sk = {}
        for row in raw_read_news:
            if isinstance(row, dict) and type(row.get("sk")) is str:
                read_news_by_sk[row["sk"]] = row

        real_now = utc(self.store.run.clock.now())
        matches = []
        visible = 0
        for day, issue in valid_read_issues.items():
            for rank, (eid, _seal, first_rev) in enumerate(
                zip(issue["ids"], issue["seals"], issue["first_revisions"], strict=True), 1
            ):
                if id_issue_counts.get(eid, 0) != 1:
                    continue
                try:
                    body_sk = read_news_sk(eid, first_rev, question=False)
                except Hold:
                    continue
                body = read_news_by_sk.get(body_sk)
                if not valid_read_news_body_row(
                    body,
                    issue,
                    expected_pk=news_pk,
                    expected_grant=self.permit.grant,
                    expected_target=self.target,
                    real_now=real_now,
                ):
                    if body is not None and not (
                        type(body.get("expires_at")) is int
                        and real_now.timestamp() >= body["expires_at"]
                    ):
                        self._report({"sk": eid, "listed": day})
                    continue
                if is_article_stopped(self.store, eid) or any(
                    is_source_stopped(self.store, d) for d in body["source_digests"]
                ):
                    continue
                try:
                    q_sk = read_news_sk(eid, first_rev, question=True)
                except Hold:
                    q_sk = None
                phys_q = read_news_by_sk.get(q_sk) if q_sk is not None else None
                if phys_q is not None:
                    q_rev = phys_q.get("revision")
                    if type(q_rev) is not int or q_rev < 1:
                        self._report({"sk": eid, "listed": day})
                        continue
                active_q = None
                updates = question_updates_by_id.get(eid, ())
                if len(updates) == 1 and phys_q is not None:
                    q_issue, qu_entry = updates[0]
                    if valid_read_news_question_row(
                        phys_q,
                        body,
                        q_issue,
                        qu_entry,
                        expected_pk=news_pk,
                        expected_grant=self.permit.grant,
                        expected_target=self.target,
                        real_now=real_now,
                    ) and not any(
                        is_source_stopped(self.store, d) for d in phys_q["source_digests"]
                    ):
                        active_q = phys_q
                item = read_model_item(body, active_q)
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
                    matches.append((rank, item))

        legacy_sim_issues = {}
        legacy_had_today_article = False
        if legacy_issues is not None:
            for legacy_day, legacy in legacy_issues.items():
                sim_issue = self.store.get(ISSUE, legacy_day)
                if not legacy_issue_matches(legacy, sim_issue):
                    raise Hold("PURPOSE_DENIED")
                legacy_sim_issues[legacy_day] = sim_issue
            for legacy_day, legacy in legacy_issues.items():
                sim_issue = legacy_sim_issues[legacy_day]
                for entry in legacy["entries"]:
                    row = self.store.get(NEWS, entry["id"])
                    if not row or "archived_at" in row:
                        continue
                    if published_day(row, self.permit.grant) == today:
                        legacy_had_today_article = True
                    if not self._known(row) or row["state"] != "PUBLISHED":
                        continue
                    row_day = row.get("listed")
                    if row_day == legacy_day:
                        if not self._reader_approved(row, lambda _, issue=sim_issue: issue):
                            continue
                        if not legacy_article_matches(legacy, row):
                            raise Hold("PURPOSE_DENIED")
                    elif named(row_day):
                        try:
                            approved_ok = is_approved(row)
                        except KeyError, TypeError, ValueError, AttributeError:
                            approved_ok = False
                        if approved_ok:
                            raise Hold("PURPOSE_DENIED")
                        self._report(row)
                        continue
                    else:
                        self._report(row)
                        continue
                    if (
                        not self.readable(row)
                        or is_article_stopped(self.store, row["sk"])
                        or any_source_stopped(self.store, row)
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
        if legacy_issues is not None and today in legacy_issues:
            self.edition = (
                today,
                *self._edition(legacy_sim_issues[today], visible, legacy_had_today_article),
            )
        elif today in invalid_read_issue_days:
            self.edition = (today, "FAILED", None)
        elif today in valid_read_issues:
            today_issue = valid_read_issues[today]
            had_article = bool(today_issue["ids"]) or has_today_read_news
            self.edition = (today, *self._edition(today_issue, visible, had_article))
        elif has_today_read_news:
            self.edition = (today, "FAILED", None)
        else:
            self.edition = (today, "PENDING", None)
        _, state, at = self.edition
        new = f"本日の新着 {visible} 件"
        status = dict(
            PENDING="本日の更新待ち",
            PUBLISHED=new,
            PARTIAL=new + "（一部未確認）",
            FAILED="本日の更新は未完了です",
            WITHHELD="本日の掲載は見送り",
            EMPTY="本日の新着なし",
        )[state]
        if at:
            status += f"　{at:%H時%M分} 更新"
        self.check(self.now())
        return [item for _, item in matches], status

    def listing(self, q="", lecture_no="", since="", through=""):
        try:
            start = date.fromisoformat(since) if since else date.min
            end = date.fromisoformat(through) if through else date.max
            number = lecture(int(lecture_no)) if lecture_no else None
            if start > end or len(q) > 120:
                raise ValueError
        except TypeError, ValueError:
            raise Hold("INVALID_FILTER") from None
        if self._uses_read_model():
            return self._listing_read_model(start, end, number, q)
        legacy_issues = self._legacy_issues()
        legacy_days = (
            {e["id"]: d for d, rec in legacy_issues.items() for e in rec["entries"]}
            if legacy_issues is not None
            else {}
        )
        today, issues, rows, had_article = self._reader_edition()
        if legacy_issues is not None:
            for legacy_day, legacy in legacy_issues.items():
                if not legacy_issue_matches(legacy, issues.get(legacy_day, {})):
                    raise Hold("PURPOSE_DENIED")
        matches = []
        visible = 0
        for row in rows:
            if (
                "archived_at" in row
                or not self._known(row)
                or row["state"] != "PUBLISHED"
                or not self._reader_approved(row, lambda day: issues.get(day, {}))
            ):
                continue
            day = row.get("listed")
            if legacy_issues is not None:
                if named(day) and day in legacy_issues:
                    if not legacy_article_matches(legacy_issues[day], row):
                        raise Hold("PURPOSE_DENIED")
                elif row["sk"] in legacy_days:
                    raise Hold("PURPOSE_DENIED")
            if (
                not self.readable(row)
                or is_article_stopped(self.store, row["sk"])
                or any_source_stopped(self.store, row)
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
        today_issue = issues.get(today, {})
        matches.sort(key=lambda p: (-date.fromisoformat(p[1]["date"]).toordinal(), p[0]))
        self.edition = (today, *self._edition(today_issue, visible, had_article))
        _, state, at = self.edition
        new = f"本日の新着 {visible} 件"
        status = dict(
            PENDING="本日の更新待ち",
            PUBLISHED=new,
            PARTIAL=new + "（一部未確認）",
            FAILED="本日の更新は未完了です",
            WITHHELD="本日の掲載は見送り",
            EMPTY="本日の新着なし",
        )[state]
        if at:
            status += f"　{at:%H時%M分} 更新"
        self.check(self.now())
        return [item for _, item in matches], status
