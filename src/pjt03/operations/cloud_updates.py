"""One optional, explicitly licensed publisher. Never follow links found in Atom."""

from dataclasses import replace
from datetime import date, datetime, timedelta

from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.common.rehearsal import grant_time, policy_day, review_date
from pjt03.daily import policy
from pjt03.daily.calls import Calls
from pjt03.daily.desk import minute
from pjt03.discovery import cloud_notes as cloud
from pjt03.discovery.pipeline import Approval
from pjt03.discovery.primary import evidence_hash, evidence_version
from pjt03.editorial.events import Event, Story
from pjt03.operations import feed_rules
from pjt03.operations.releases import allowed, grant_draft

from . import fulltext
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
            and rule["registered_at"] < grant_time(millis(minute(day - timedelta(days=1), 18)))
            and feed_rules.active(binding, key, minute(day, 7, 15))
        ):
            return key, rule
    return None


def garden_grant(key, grant):
    # Additional owner approval for this feed version only. An existing
    # Gemini rule, a vendor list or a Web Search match is insufficient.
    return dict(
        rule=key,
        grant=grant,
        scope="google-model-garden-claude-v1",
        first_due="2026-12-23",
        last_due="2026-12-27",
    )


def garden_enabled(binding, key, day):
    expected = garden_grant(key, binding["grant"])
    return (
        binding.get("purpose") == "early"
        and binding.get("garden_grant") == expected
        and expected["first_due"] <= day.isoformat() <= expected["last_due"]
    )


class _NoteApproval(Approval):
    @property
    def event_id(self):
        a = self.primary.announcement
        # One stable public URL contains many independent announcements.
        # Preserve existing GA/Preview IDs if only the stage wording changes.
        return note_id(a.product, a.release, a.day.isoformat())


def mode_selection(event):
    """A selectable inference setting supplies a comparison, never a performance claim."""
    story = event.lead
    if (
        event.routes != ("cloud_notes",)
        or story.url != cloud.PAGE
        or not story.announcement.product.startswith("Claude ")
        or not story.facts
        or not story.facts[0].endswith(
            'Model Garden, including support for fast mode ("speed": "fast").'
        )
    ):
        return None
    return dict(
        primary=10,
        relation="実践",
        strength="中",
        reason="高速モードを選べるため、同じ入力で応答品質と待ち時間を比べて有効にするか判断できる。",
        evidence=0,
        condition=None,
        deadline=None,
        deadline_evidence=None,
        proximity=None,
    )


class NoteCalls(Calls):
    def __init__(self, desk, day, rights, event):
        super().__init__(desk, day)
        self.rights = rights
        self.expected = event
        # Preserve fingerprints of the previous editions, including recovery runs.
        self.publisher_check = (
            policy_day(day) >= date(2026, 12, 21) and rights.get("check_cap") == 8192
        )

    def __call__(self, event, stage, **fields):
        if "document" in self.rights and (stage == "select") == ("fulltext" in self.rights):
            raise Hold("PERMISSION_CHANGED")
        output = super().__call__(event, stage, **fields)
        if stage == "select" and "garden_grant" in self.rights:
            from pjt03.editorial.paper_pilot import checked_selection

            if (decision := mode_selection(event)) and not checked_selection(
                event, output, single="topics" not in fields
            ).included:
                return decision
        return output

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
            or (
                "fulltext" in self.rights
                and not fulltext.within_deadlines(
                    self.desk.store, binding["fulltext_grants"][event.event_id], now
                )
            )
            or not event.lead.source.permitted(millis(now), review_date(now.date()))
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


def _resume(desk, day, key, rule, marker, *, comparison=False, metrics=None):
    # A marker without its matching short-lived snapshot is never a fresh start.
    if (
        marker.get("grant") != desk.permit.grant
        or marker.get("rule") != key
        or marker.get("state") != "DONE"
    ):
        raise Hold("CLOUD_UNCONFIRMED")
    if metrics is not None and "obtained" in marker:
        metrics.update(cloud_obtained=marker["obtained"], cloud_held=marker["held"])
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
        if row["product"].startswith("Claude ") != ("garden_grant" in rights):
            raise Hold("PERMISSION_CHANGED")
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


def collect(desk, day, journal, *, recovery_title=None, supplement=False, metrics=None):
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
    recovery = recovery_title is not None or supplement
    pk = "CLOUD_RECOVERY" if recovery else "CLOUD_NOTES"
    marker = store.get(pk, day.isoformat())
    binding = store.get("SETUP", "READY")
    choice = scope(binding, day)
    if not choice:
        if marker or supplement:
            raise Hold("PERMISSION_CHANGED")
        return [], {}
    key, rule = choice
    garden = garden_enabled(binding, key, day) and recovery_title is None
    if supplement:
        if not garden or marker or not _empty_issue(desk, day, key, binding):
            raise Hold("PURPOSE_DENIED")
    if marker:
        return _resume(desk, day, key, rule, marker, metrics=metrics)
    if not journal.reserve_endpoint(
        cloud.FEED, rule["interval"], setup_revision=binding["revision"]
    ):
        if metrics is not None:
            metrics["cloud_not_run"] = True
        raise Hold("INTERVAL")
    marker = dict(pk=pk, sk=day.isoformat(), rule=key, state="FETCHING", grant=desk.permit.grant)
    store.commit(marker, active_grant=desk.permit.grant, setup_revision=binding["revision"])
    desk.check(desk.now())
    if store.get("SETUP", "READY").get("revision") != binding["revision"]:
        raise Hold("PERMISSION_CHANGED")
    data = journal.fetch_endpoint(cloud.FEED, (cloud.FEED,), kind="rss")
    # Version only fresh acquisitions. Reopened snapshots keep their original
    # fact numbers, approval and request fingerprints, even within this edition.
    notes, held = cloud.screen(
        data,
        day,
        desk.now(),
        include_heading=policy_day(day) >= HEADING_EDITION,
        include_claude=garden,
    )
    recovered = store.get("CLOUD_RECOVERY", day.isoformat()) if not recovery else {}
    previous = store.get("CLOUD_RECOVERY", (day - timedelta(days=1)).isoformat()) if garden else {}
    rows = []
    ids = []
    for note in notes:
        is_garden = note.product.startswith("Claude ")
        if supplement and (not is_garden or note.when.date() != day - timedelta(days=2)):
            continue
        if recovery_title is not None and (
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
            or (is_garden and identity in previous.get("ids", []))
            or store.get("NEWS", identity)
            or store.get("REVIEW", identity)
        ):
            continue
        row["draft_basis"] = rule["draft_basis"]
        grant_draft(binding, row, auth, binding["discovery_plan"], day, desk.permit)
        rights = row["rights"]
        rights.update(version=event.lead.version, license=cloud.LICENSE)
        if is_garden:
            rights["garden_grant"] = digest(encoded(binding["garden_grant"]))
        fulltext.bind(binding, rights)
        binding["release_grants"][auth.fingerprint] = digest(encoded(rights))
        binding["primary_approvals"].append(auth.fingerprint)
        ids.append(identity)
        rows.append(row)
    if supplement and set(ids) != set(binding["garden_supplement"]["ids"]):
        raise Hold("EVIDENCE_CHANGED")
    desk.check(desk.now())
    snapshot = f"{pk}#{day}"
    marker.update(
        state="DONE",
        matched=len(rows),
        obtained=len(notes),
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
    return _resume(desk, day, key, rule, marker, metrics=metrics)


def _empty_issue(desk, day, key, binding):
    store = desk.store
    due = day.isoformat()
    request = binding.get("garden_supplement", {})
    ids = request.get("ids", [])
    night = store.get("NIGHT", due)
    notes = store.get("CLOUD_NOTES", due)
    return (
        request.get("due") == due
        and request.get("rule") == key
        and request.get("grant") == desk.permit.grant
        and 1 <= len(ids) == len(set(ids)) <= 2
        and day - timedelta(days=1) == desk.now().date()
        and night.get("state") == notes.get("state") == "DONE"
        and night.get("grant") == notes.get("grant") == desk.permit.grant
        and notes.get("rule") == key
        and night.get("received") == notes.get("matched") == 0
        and not store.get("ISSUE", due)
    )


def _review_modes(desk, day, binding, receipt):
    """Only definitive exclusions, using the original verified snapshot; no second selection."""
    original = receipt.get("supplement", {})
    choice = scope(binding, day)
    if (
        not choice
        or original.get("state") != "DONE"
        or not _empty_issue(desk, day, choice[0], binding)
        or not garden_enabled(binding, choice[0], day)
        or set(binding["garden_supplement"]["ids"]) != set(receipt["ids"])
    ):
        raise Hold("PERMISSION_CHANGED")
    excluded = {
        row["event_id"]
        for row in original["outcomes"]
        if row["status"] == "EXCLUDED" and row["reason"] == "NOT_RELEVANT"
    }
    events, handlers = _resume(desk, day, *choice, receipt)
    eligible = [e for e in events if e.event_id in excluded and mode_selection(e)]
    if not eligible:
        raise Hold("NO_MATCH")
    receipt["mode_review"] = dict(state="RUNNING")
    desk.store.commit(receipt, active_grant=desk.permit.grant, setup_revision=binding["revision"])
    return eligible, handlers


def supplement_garden(store, clock, permit, *, review_modes=False):
    """One owner-triggered pass after an empty selection, with no client-supplied inputs."""
    from pjt03.daily.calls import Pause
    from pjt03.daily.desk import Desk, occupied
    from pjt03.editorial.paper_pilot import edit_events
    from pjt03.run_control.costs import can_repair

    from .discovery import _journal
    from .release_edit import save_hold

    desk = Desk(store, clock, permit)
    day = desk.now().date() + timedelta(days=1)
    due = day.isoformat()
    if permit.purpose != "early" or desk.now() < minute(day - timedelta(days=1), 18):
        raise Hold("PURPOSE_DENIED")
    receipt = store.get("CLOUD_RECOVERY", due)
    if receipt and (not review_modes or "mode_review" in receipt):
        return dict(state="DUPLICATE")
    binding = store.get("SETUP", "READY")
    if review_modes:
        events, handlers = _review_modes(desk, day, binding, receipt)
    else:
        journal = _journal(store, clock, day, permit, binding["discovery_plan"])
        events, handlers = collect(desk, day, journal, supplement=True)
        receipt = store.get("CLOUD_RECOVERY", due)
    by_id = {event.event_id: event for event in events}

    def invoke(event, stage, **fields):
        if review_modes and stage == "select":
            handlers[event.event_id].guard(event)
            return mode_selection(event)
        return handlers[event.event_id](event, stage, **fields)

    def enqueue(row):
        event = by_id[row["event_id"]]
        handler = handlers[event.event_id]
        handler.validate(event, desk.now())
        release = dict(rights=handler.rights, version=event.lead.version)
        desk.enqueue(day, event, row, release=release, night=True)

    try:
        rows = edit_events(
            events,
            permit.grant,
            minute(day, 7),
            invoke,
            refill=True,
            six=policy.NEW_ARTICLE_FORMAT == "six",
            on_draft=enqueue,
            product_review=True,
            draft_limit=desk.issue_limit(day),
            already=occupied(desk.rows(), due),
            can_repair=lambda e: can_repair(store, day, e, handlers[e.event_id]),
            banned=permit.banned,
        )
        for row in rows:
            if "held_article" in row:
                eid = row["event_id"]
                save_hold(desk, day, by_id[eid], row, handlers[eid])
        result = dict(
            state="DONE",
            outcomes=[
                {k: row[k] for k in ("event_id", "status", "reason", "question_issue") if k in row}
                for row in rows
            ],
        )
    except (Pause, Hold) as exc:
        result = dict(state="PARTIAL", reason=exc.reason)
    receipt["mode_review" if review_modes else "supplement"] = result
    store.commit(receipt, active_grant=permit.grant)
    return result
