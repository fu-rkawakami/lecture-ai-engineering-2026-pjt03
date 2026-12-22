"""Read one previously approved Google Cloud feed in memory. No credentials or publication."""

from collections import Counter
from datetime import date, datetime, timedelta
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException

from pjt03.discovery import cloud_notes as cloud
from pjt03.editorial import claims
from pjt03.editorial.checks import article, check_texts
from pjt03.editorial.paper_pilot import checked_selection, generate_selected
from pjt03.editorial.selection import LECTURES, TOPICS, Hold

STAGES = ("select", "article", "check")


def coverage(data, start, end, observed, *, include_claude=False, screen=cloud.screen):
    """Estimate fresh offers on a fixed snapshot, never infer arrival or publication.

    Simulate editorial time, not the time a record first became available in Atom.
    Keep invalid days visible and deduplicate within the requested period only.
    """
    from pjt03.daily.desk import minute

    if (
        observed.utcoffset() is None
        or start > end
        or (end - start).days >= 366
        or end == date.max
        or minute(end, 18, 3) > observed
    ):
        raise ValueError
    # Malformed identity or a truncated start cannot represent a run of empty days.
    if min(when.date() for when, _, _ in cloud.entries(data)) > start:
        raise ValueError
    dates = []
    seen = set()
    for index in range((end - start).days + 1):
        day = start + timedelta(days=index)
        row = {"collection_date": day.isoformat(), "fresh": None, "first": None, "held": None}
        dates.append(row)
        try:
            notes, held = screen(
                data,
                day + timedelta(days=1),
                minute(day, 18, 3),
                include_heading=True,
                include_claude=include_claude,
            )
        except cloud.Invalid:
            continue
        keys = {
            (note.when, note.product.casefold(), note.release)
            for note in notes
            if start <= note.when.date() <= day
        }
        row.update(fresh=len(keys), first=len(keys - seen), held=held)
        seen.update(keys)
    return dict(
        days=dates,
        invalid_days=sum(row["first"] is None for row in dates),
        distinct_observed=len(seen),
    )


def sample(
    data: bytes, start: date, observed: datetime, *, include_heading=False
) -> tuple[cloud.Note, ...]:
    """At most two distinct release sections, latest first. Not a freshness grant."""
    if observed.utcoffset() is None:
        raise ValueError
    notes = []
    for when, anchor, html in cloud.entries(data):
        if when.date() < start or when > observed:
            continue
        try:
            sections = tuple(cloud._sections(html, include_heading=include_heading))
        except ValueError, ParseError, DefusedXmlException:
            # Never salvage a paragraph from an unsupported day.
            continue
        for title, product, release, facts in sections:
            notes.append(cloud.Note(title, product, release, when, facts, anchor))
    counts = Counter((n.product.casefold(), n.release) for n in notes)
    valid = (n for n in notes if n.facts and counts[n.product.casefold(), n.release] == 1)
    return tuple(sorted(valid, key=lambda n: (-n.when.timestamp(), n.title))[:2])


def evaluate(event, invoke, grant, banned):
    """Same validators as the daily editor, stopping before questions, retries and enqueue."""
    summary = {"stage": "select"}
    try:
        selected = checked_selection(
            event, invoke(event, "select", lectures=LECTURES, topics=TOPICS)
        )
        if not selected.included:
            return dict(summary, state="EXCLUDED")
        summary.update(stage="article", lecture=selected.primary)
        draft = article(
            invoke(event, "article", selection=claims.selection_data(selected)), selected, banned
        )
        summary.update(stage="check")
        grants = (grant,)
        result = invoke(
            event,
            "check",
            reference=claims.reference(selected, draft, grants),
            sentences=claims.sentences(draft),
            criteria=claims.criteria(selected),
        )
        try:
            proof = claims.verify_claims(draft, selected, grants, result)
        except Hold as exc:
            if isinstance(exc, claims.NumberMismatch):
                # Validated coordinates and closed categories only. No amount or prose.
                summary["number_issue"] = {
                    key: exc.detail[key] for key in ("field", "sentence", "kind", "category")
                }
            if detail := claims.premise_diagnostic(exc):
                summary["premise_check"] = detail
            if isinstance(exc, claims.EvidenceGap):
                summary["evidence_gap"] = exc.category
            summary["check_origin"] = "judge" if isinstance(exc, claims.JudgeHold) else "validation"
            raise
        return dict(summary, state="VERIFIED", claims=len(proof.claims))
    except Hold as exc:
        return dict(summary, state="HELD", reason=exc.reason)


def evaluate_repair(event, invoke, grant, banned, *, save):
    """Exercise one daily repair, without questions, publication or model prose in metrics.

    The caller supplies an authorized, expiring sink for the first finding per draft.
    A failed write must interrupt the experiment before sending a revision.
    """
    summary = {"stage": "select"}
    try:
        selected = checked_selection(
            event, invoke(event, "select", lectures=LECTURES, topics=TOPICS)
        )
    except Hold as exc:
        return dict(summary, state="HELD", reason=exc.reason)
    if not selected.included:
        return dict(summary, state="EXCLUDED")
    summary["lecture"] = selected.primary

    def call(item, stage, **fields):
        if stage not in ("article", "check"):
            raise Hold("PURPOSE_DENIED")
        summary.update(stage=stage, phase=fields["repair_phase"])
        return invoke(item, stage, **fields)

    def record(phase, issue, text, reason):
        # Keep one private example per version. Repair uses all validated findings.
        origin = "judge" if isinstance(issue, claims.JudgeHold) else "validation"
        # The field, kind and category come from the closed sets in verify_claims.
        marker = dict(
            origin=origin,
            code=issue.reason,
            field=issue.detail["field"],
            sentence=issue.detail["sentence"],
            kind=issue.detail["kind"],
            category=issue.detail["category"],
        )
        check_texts(selected, [text, reason or ""], banned)
        save(phase, dict(marker, text=text, judge_reason=reason))
        summary[phase] = marker

    row = {"status": "DEFERRED"}
    generate_selected(
        selected,
        row,
        grant,
        call,
        banned,
        auto_repair=True,
        with_question=False,
        on_finding=record,
        product_review=True,
    )
    if "repair_comparison" in row:
        summary["repair_comparison"] = row["repair_comparison"]
    if row["status"] == "DRAFT":
        return dict(summary, state="VERIFIED", claims=len(row["proof"]["claims"]))
    if "premise_check" in row:
        summary["premise_check"] = row["premise_check"]
    if "evidence_gap" in row:
        summary["evidence_gap"] = row["evidence_gap"]
    if "check_origin" in row:
        summary["check_origin"] = row["check_origin"]
    if (
        row.get("auto_repair")
        and summary.get("phase") == "repair"
        and summary["stage"] == "article"
        and "check_origin" in row
    ):
        summary["unchanged"] = True
    return dict(summary, state="HELD", reason=row.get("reason", "DRAFT_LIMIT"))


class FindingCache:
    """Owner-only first finding per version. The same deadline covers both versions."""

    def __init__(self, desk, run_id, day, rule_id, revision):
        from pjt03.common.config import digest

        self.desk = desk
        self.prefix = "DEV_REPAIR#" + digest(run_id.encode()) + "#"
        self.day = day
        self.rule_id = rule_id
        self.revision = revision

    def _key(self, phase):
        if phase not in ("initial", "repair"):
            raise Hold("PURPOSE_DENIED")
        return self.prefix + phase

    def _deadline(self, event_id, started):
        from pjt03.common.clock import millis
        from pjt03.common.config import OperationsLedger
        from pjt03.daily.desk import minute
        from pjt03.operations import cloud_updates, feed_rules

        desk = self.desk
        now = desk.now()
        desk.check(now)
        store = desk.store
        if store.settings != OperationsLedger("early") or event_id in desk.permit.excluded:
            raise Hold("PURPOSE_DENIED")
        binding = store.get("SETUP", "READY")
        scope = cloud_updates.scope(binding, self.day)
        if (
            binding.get("revision") != self.revision
            or not scope
            or scope[0] != self.rule_id
            or not feed_rules.active(binding, self.rule_id, now)
            or any(
                store.get(pk, event_id).get("state") in ("HIDDEN", "REVOKED")
                for pk in ("NEWS", "REVIEW")
            )
        ):
            raise Hold("PERMISSION_CHANGED")
        return (
            min(
                started + 3600_000,
                desk.permit.until,
                millis(minute(self.day, 7, 15)),
                feed_rules._limit(binding),
                feed_rules._expires(scope[1]["until"]),
            )
            // 1000
        )

    def writer(self, event):
        from pjt03.common.clock import millis

        desk = self.desk
        story = event.lead
        started = millis(desk.now())
        if (
            event.routes != ("cloud_notes",)
            or story.source.feed_url != cloud.FEED
            or not story.source.allow_model_input
            or not story.source.expires_at
            or type(story.published_at) is not int
            or story.published_at > started
        ):
            raise Hold("PURPOSE_DENIED")

        def save(phase, finding):
            expires = min(
                self._deadline(event.event_id, started),
                story.source.expires_at // 1000,
                story.published_at // 1000 + 72 * 3600,
            )
            now = desk.now()
            if millis(now) >= expires * 1000 or not story.source.permitted(millis(now), now.date()):
                raise Hold("PERMISSION_CHANGED")
            desk.store.commit(
                dict(
                    pk="CACHE",
                    sk=self._key(phase),
                    event=event.event_id,
                    started=started,
                    expires_at=expires,
                    grant=desk.permit.grant,
                    setup_revision=self.revision,
                    rule_id=self.rule_id,
                    finding={k: finding[k] for k in ("text", "judge_reason")},
                ),
                active_grant=desk.permit.grant,
                setup_revision=self.revision,
            )

        return save

    def read(self, phase):
        from pjt03.common.clock import millis

        row = self.desk.store.get("CACHE", self._key(phase))
        if not row:
            return None
        if (
            row["grant"] != self.desk.permit.grant
            or row["setup_revision"] != self.revision
            or row["rule_id"] != self.rule_id
            or row["expires_at"] > self._deadline(row["event"], row["started"])
            or millis(self.desk.now()) >= row["expires_at"] * 1000
        ):
            raise Hold("PERMISSION_CHANGED")
        return row["finding"]
