"""One optional, explicitly licensed publisher. Never follow links found in Atom."""

from dataclasses import replace
from datetime import date, datetime, timedelta

from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.calls import Calls
from pjt03.daily.desk import minute
from pjt03.discovery import cloud_notes as cloud
from pjt03.discovery.pipeline import Approval
from pjt03.discovery.primary import evidence_hash, evidence_version
from pjt03.editorial.events import Event, Story
from pjt03.operations import feed_rules
from pjt03.operations.releases import allowed, grant_draft

from .release_identity import note_id

HEADING_EDITION = date(2026, 12, 21)

SCOPE = dict(
    feed=cloud.FEED,
    prefix="https://docs.cloud.google.com/gemini-enterprise-agent-platform/",
    issuer=cloud.ISSUER,
    product="Gemini",
    hub_org="",
    basis=cloud.BASIS,
    draft_basis=cloud.DRAFT_BASIS,
)


def scope(binding, day):
    if binding.get("purpose") != "early":
        return None
    for key, rule in binding.get("feed_rules", {}).items():
        if (
            all(rule.get(k) == v for k, v in SCOPE.items())
            and not rule.get("page")
            and not rule.get("unversioned")
            and rule["registered_at"] < millis(minute(day - timedelta(days=1), 18))
            and feed_rules.active(binding, key, minute(day, 7, 15))
        ):
            return key, rule
    return None


class _NoteApproval(Approval):
    @property
    def event_id(self):
        a = self.primary.announcement
        # One stable public URL contains many independent announcements.
        # Preserve existing GA/Preview IDs if only the stage wording changes.
        return note_id(a.product, a.release, a.day.isoformat())


class NoteCalls(Calls):
    def __init__(self, desk, day, rights, event):
        super().__init__(desk, day)
        self.rights = rights
        self.expected = event
        # Preserve fingerprints of the previous editions, including recovery runs.
        self.publisher_check = day >= date(2026, 12, 21) and rights.get("check_cap") == 8192

    def validate(self, event, now):
        binding = self.desk.store.get("SETUP", "READY")
        if (
            self.desk.permit.purpose != "early"
            or event != self.expected
            or self.rights.get("grant") != self.desk.permit.grant
            or self.rights.get("version") != event.lead.version
            or self.rights["review_until"] * 1000 <= millis(now)
            or event.event_id != self.rights["event"]
            or event.event_id in self.desk.permit.excluded
            or self.rights["day"] != self.day.isoformat()
            or not allowed(binding, self.rights, now)
            or not event.lead.source.permitted(millis(now), now.date())
            or event.lead.description_hash != evidence_hash(event.lead.facts)
        ):
            raise Hold("PERMISSION_CHANGED")


def _event(key, rule, day, row):
    from .discovery import _approval

    when = datetime.fromisoformat(row["when"])
    facts = tuple(row["facts"])
    checksum = evidence_hash(facts)
    req = dict(
        rule,
        ids=[checksum],
        official=cloud.PAGE,
        product=row["product"],
        release=row["release"],
        change=row["title"],
        date=when.date().isoformat(),
        rule_id=key,
        expires=millis(minute(day, 7, 15)),
    )
    base = _approval(req, {checksum: ("cloud_notes", checksum)})
    primary = replace(base.primary, kind="cloud_notes")
    auth = _NoteApproval(primary, base.refs, rule_id=key)
    published = millis(when)
    version = evidence_version(primary, row["title"], published, checksum)
    story = Story(
        cloud.PAGE,
        row["title"],
        published,
        version,
        facts,
        primary.announcement,
        primary.source,
        checksum,
    )
    return auth, Event(auth.event_id, (story,), routes=("cloud_notes",))


def _resume(desk, day, key, rule, marker, *, comparison=False):
    # A marker without its matching short-lived snapshot is never a fresh start.
    if (
        marker.get("grant") != desk.permit.grant
        or marker.get("rule") != key
        or marker.get("state") != "DONE"
    ):
        raise Hold("CLOUD_UNCONFIRMED")
    cached = desk.store.get("CACHE", marker["snapshot"])
    rows = cached.get("rows")
    if (
        not isinstance(rows, list)
        or cached.get("expires_at", 0) * 1000 <= millis(desk.now())
        or digest(encoded(rows)) != marker["checksum"]
        or len(rows) != marker["matched"]
    ):
        raise Hold("EVIDENCE_CHANGED")
    events, calls = [], {}
    for row in rows:
        auth, event = _event(key, rule, day, row)
        rights = row["rights"]
        if auth.fingerprint != rights["approval"]:
            raise Hold("EVIDENCE_CHANGED")
        if not comparison and (
            desk.store.get("NEWS", event.event_id) or desk.store.get("REVIEW", event.event_id)
        ):
            continue
        handler = NoteCalls(desk, day, rights, event)
        handler.validate(event, desk.now())
        calls[event.event_id] = handler
        events.append(event)
    desk.check(desk.now())
    return events, calls


def collect(desk, day, journal, *, recovery_title=None):
    """One GET per issue. Bind the exact paragraph set and never send a full feed."""
    store = desk.store
    desk.check(desk.now())
    if (
        journal.permit is not desk.permit
        or journal.runs.store is not store
        or journal.runs.day != day
        or journal.runs.grant != desk.permit.grant
        or desk.permit.purpose != "early"
    ):
        raise Hold("PURPOSE_DENIED")
    if not minute(day - timedelta(days=1), 0) <= desk.now() < minute(day, 6, 45):
        raise Hold("WINDOW_CLOSED")
    recovery = recovery_title is not None
    pk = "CLOUD_RECOVERY" if recovery else "CLOUD_NOTES"
    marker = store.get(pk, day.isoformat())
    binding = store.get("SETUP", "READY")
    choice = scope(binding, day)
    if not choice:
        if marker:
            raise Hold("PERMISSION_CHANGED")
        return [], {}
    key, rule = choice
    if marker:
        return _resume(desk, day, key, rule, marker)
    if not journal.reserve_endpoint(
        cloud.FEED, rule["interval"], setup_revision=binding["revision"]
    ):
        raise Hold("INTERVAL")
    marker = dict(pk=pk, sk=day.isoformat(), rule=key, state="FETCHING", grant=desk.permit.grant)
    store.commit(marker, active_grant=desk.permit.grant, setup_revision=binding["revision"])
    desk.check(desk.now())
    if store.get("SETUP", "READY").get("revision") != binding["revision"]:
        raise Hold("PERMISSION_CHANGED")
    data = journal.fetch_endpoint(cloud.FEED, (cloud.FEED,), kind="rss")
    # Version only fresh acquisitions. Reopened snapshots keep their original
    # fact numbers, approval and request fingerprints, even within this edition.
    notes, held = cloud.screen(data, day, desk.now(), include_heading=day >= HEADING_EDITION)
    recovered = store.get("CLOUD_RECOVERY", day.isoformat()) if not recovery else {}
    rows = []
    ids = []
    for note in notes:
        if recovery and (
            note.when.date() != day - timedelta(days=2) or note.title != recovery_title
        ):
            continue
        row = dict(
            when=note.when.isoformat(),
            title=note.title,
            product=note.product,
            release=note.release,
            facts=list(note.facts),
        )
        auth, event = _event(key, rule, day, row)
        identity = event.event_id
        if (
            identity in desk.permit.excluded
            or identity in recovered.get("ids", [])
            or store.get("NEWS", identity)
            or store.get("REVIEW", identity)
        ):
            continue
        row["draft_basis"] = rule["draft_basis"]
        grant_draft(binding, row, auth, binding["discovery_plan"], day, desk.permit)
        rights = row["rights"]
        rights.update(version=event.lead.version, license=cloud.LICENSE)
        binding["release_grants"][auth.fingerprint] = digest(encoded(rights))
        binding["primary_approvals"].append(auth.fingerprint)
        ids.append(identity)
        rows.append(row)
    desk.check(desk.now())
    snapshot = f"{pk}#{day}"
    marker.update(
        state="DONE",
        matched=len(rows),
        held=held,
        ids=ids,
        snapshot=snapshot,
        checksum=digest(encoded(rows)),
    )
    cached = dict(pk="CACHE", sk=snapshot, rows=rows, expires_at=millis(minute(day, 7, 15)) // 1000)
    if max(len(encoded(binding)), len(encoded(cached))) > 340000 or len(rows) > 10:
        raise Hold("INVALID_PERMISSION")
    # Atomic revision checks on both SETUP and the reservation. A withdrawn rule
    # cannot be reinserted by a worker that read it before the GET.
    store.commit(binding, marker, cached)
    return _resume(desk, day, key, rule, marker)
