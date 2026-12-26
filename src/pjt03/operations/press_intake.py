"""Pin an editor's original fact notes to dated links. No page fetches or implicit licence."""

from datetime import datetime, timedelta
from xml.etree.ElementTree import ParseError

from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.common.rehearsal import policy_day, rehearsal
from pjt03.daily import early
from pjt03.daily.calls import Pause
from pjt03.daily.desk import minute, occupied
from pjt03.discovery import press
from pjt03.discovery.bulletins import _safe
from pjt03.discovery.publishers import publication_key
from pjt03.editorial.checks import generated_article
from pjt03.editorial.claims import selection_data
from pjt03.editorial.paper_pilot import checked_selection, edit_events
from pjt03.editorial.selection import LECTURES, TOPICS, exact, plain
from pjt03.run_control.costs import can_repair

from . import bulletin_updates as bulletins
from . import discovery
from .release_identity import covered
from .releases import grant_draft

OUTLETS = {
    "openai": "OpenAI",
    "deepmind": "Google DeepMind",
    "anthropic": "Anthropic",
    "github": "GitHub",
    "codezine": "CodeZine",
    "publickey": "Publickey",
}
REPORTS = {"codezine", "publickey"}
PREFIX = "PRESS#"


def _check(desk, day):
    # Only the rollout uses the pinned policy. The edition and collection
    # window use business time, but permission and retention still expire in real time.
    if io := rehearsal.get():
        if io.store is not desk.store or io.clock is not desk.clock:
            raise Hold("PERMISSION_DENIED")
        io.check()
        if not discovery._plan(desk.store.get("SETUP", "READY"), io.store.run.clock.now()):
            raise Hold("PERMISSION_CHANGED")
    now = desk.now()
    desk.check(now)
    if not (
        desk.permit.purpose == "early"
        and day <= early.LAST.date()
        and early.WEEK_FIRST <= policy_day(day) <= early.LAST.date()
        and minute(day - timedelta(days=1), 0) <= now < minute(day, 6, 45)
    ):
        raise Hold("WINDOW_CLOSED")
    return now


def _item(name, reviewed, basis, issuer):
    rule = dict(name=name, issuer=issuer, feed=press.SOURCES[name], reviewed=reviewed, basis=basis)
    if name in REPORTS:
        rule.update(source_kind="report", source_name=OUTLETS[name])
    return {"rule": rule}


def _material(name, links, note, now, day):
    report = name in REPORTS
    exact(note, "url product title facts" + (" issuer" if report else ""))
    url = note["url"]
    if not isinstance(url, str):
        raise Hold("INVALID_SOURCE")
    if name in ("openai", "deepmind", "github"):
        url = url.removesuffix("/")
    stamp = links.get(url)
    if stamp is None:
        raise Hold("INVALID_SOURCE")
    if not isinstance(stamp, datetime):
        # Only consider a date-only entry after the last possible local day has ended.
        if now < datetime.fromisoformat(f"{stamp}T00:00:00-12:00") + timedelta(days=1):
            raise Hold("WINDOW_CLOSED")
        stamp = datetime.fromisoformat(f"{stamp}T00:00:00+14:00")
    if stamp > now or millis(minute(day, 7)) - millis(stamp) > early.intake_age(day):
        raise Hold("WINDOW_CLOSED")
    issuer = plain(note["issuer"], jp=False) if report else OUTLETS[name]
    title = plain(note["title"], jp=False)
    product = plain(note["product"], jp=False)
    if type(note["facts"]) is not list or not 2 <= len(note["facts"]) <= 8:
        raise Hold("INVALID_SOURCE")
    facts = [plain(v, jp=False) for v in note["facts"]]
    text = " ".join([title, *facts])
    if (
        len(set(facts)) != len(facts)
        or len(title) > 180
        or len(product) > 100
        or len(issuer) > 100
        or len(text) > 1200
        or not _safe(text, text)
        or not _safe(issuer + " " + product, text)
    ):
        raise Hold("INVALID_SOURCE")
    return issuer, dict(
        url=url,
        product=product,
        title=title,
        day=stamp.date().isoformat(),
        when=stamp.isoformat(),
        facts=[title, *facts],
    )


def _seen(desk, day, url, prior):
    if publication_key(url) in prior:
        return True
    for alias in {url, url.rstrip("/"), url.rstrip("/") + "/"}:
        eid = digest(encoded(("source", alias)))
        if (
            eid in desk.permit.excluded
            or desk.store.get("NEWS", eid)
            or desk.store.get("REVIEW", eid)
            or desk.store.get("PRESS_TRIED", eid)
        ):
            return True
        for offset in range(8):
            key = digest(encoded([eid, "select", None]))
            if desk.store.get("PROBE#" + str(day - timedelta(days=offset)), "RUN#" + key):
                return True
    return False


def install(desk, day, name, feed_data, notes, *, checked, owner_approved):
    """Trusted operator only. Bind one edition to the exact matched notes, not a whole domain."""
    now = _check(desk, day)
    binding = desk.store.get("SETUP", "READY")
    plan = discovery._plan(binding, now)
    if (
        checked is not True
        or owner_approved is not True
        or not plan
        or name not in OUTLETS
        or binding.get("purpose") != "early"
        or binding.get("grant") != desk.permit.grant
        or type(notes) is not list
        or not 1 <= len(notes) <= 4
        or now.date() >= early.LAST.date()
        or now.date() >= day
        or desk.store.get("PRESS", str(day))
        or desk.store.get("NIGHT", str(day))
    ):
        raise Hold("PERMISSION_DENIED")
    try:
        if feed_data is None:
            links, _ = press.read(name, product_only=name == "openai")
        else:
            links, _ = press.inventory(name, feed_data, product_only=name == "openai")
    except (ValueError, TypeError, OverflowError, LookupError, ParseError) as exc:
        raise Hold("INVALID_SOURCE") from exc
    prior = discovery._prior_publications(desk.store, desk.permit)
    rows = []
    for note in notes:
        issuer, row = _material(name, links, note, now, day)
        if _seen(desk, day, row["url"], prior):
            raise Hold("DUPLICATE")

        basis = digest(encoded(["press-facts-v1", name, issuer, str(day), row]))
        item = _item(name, str(now.date()), basis, issuer)
        req, auth, event = bulletins._event(item, day, row)
        req.update(draft_basis=basis, draft=True)
        if covered(req, prior):
            raise Hold("DUPLICATE")
        prior.add(publication_key(row["url"]))
        if auth.fingerprint in binding["primary_approvals"]:
            raise Hold("DUPLICATE")
        grant_draft(binding, req, auth, plan, day, desk.permit)
        rights = req["rights"]
        prior.add(rights["announcement_key"])
        rights.update(press=name, version=event.lead.version, draft_policy=bulletins.ARTICLE_POLICY)
        binding["release_grants"][auth.fingerprint] = digest(encoded(rights))
        binding["primary_approvals"].append(auth.fingerprint)
        binding.setdefault("press_grants", {})[auth.fingerprint] = basis
        rows.append(dict(item=item, row=row, rights=rights))
    if len(encoded(binding)) > 340000:
        raise Hold("INVALID_PERMISSION")
    key = str(day)
    marker = dict(
        pk="PRESS",
        sk=key,
        state="PENDING",
        grant=desk.permit.grant,
        checksum=digest(encoded(rows)),
        ids=[x["rights"]["event"] for x in rows],
    )
    cache = dict(
        pk="CACHE", sk=PREFIX + key, rows=rows, expires_at=millis(minute(day, 7, 15)) // 1000
    )
    _check(desk, day)
    desk.store.commit(binding, marker, cache)
    return marker["ids"]


class PressCalls(bulletins.BulletinCalls):
    """Only a separately claimed owner pass may start before the scheduled window."""

    def guard(self, event):
        if not getattr(self, "advance", False):
            return super().guard(event)
        now = _check(self.desk, self.day)
        if self.desk.clock.monotonic() - self.start >= 600:
            raise Pause("TIME_SLICE")
        marker = self.desk.store.get("PRESS", str(self.day))
        if (
            marker.get("state") != "STARTED"
            or marker.get("grant") != self.desk.permit.grant
            or event.event_id not in marker["ids"]
            or marker.get("mode") != "manual"
            or now >= minute(self.day - timedelta(days=1), early.OPEN.hour)
        ):
            raise Hold("PERMISSION_CHANGED")
        self.validate(event, now)
        return now


def _events(desk, day, marker, *, only=None):
    now = _check(desk, day)
    cache = desk.store.get("CACHE", PREFIX + str(day))
    rows = cache.get("rows")
    if (
        marker.get("grant") != desk.permit.grant
        or not rows
        or digest(encoded(rows)) != marker.get("checksum")
        or cache["expires_at"] * 1000 <= millis(now)
    ):
        raise Hold("EVIDENCE_CHANGED")
    for entry in rows:
        rights = entry["rights"]
        if only is not None and rights["event"] != only:
            continue
        _, auth, event = bulletins._event(entry["item"], day, entry["row"])
        handler = PressCalls(desk, day, rights, event)
        if auth.fingerprint != rights["approval"]:
            raise Hold("EVIDENCE_CHANGED")
        handler.validate(event, now)
        yield event, handler


def resume(desk, day, rights):
    marker = desk.store.get("PRESS", str(day))
    for event, handler in _events(desk, day, marker, only=rights["event"]):
        if handler.rights == rights:
            return event, handler
    raise Hold("EVIDENCE_CHANGED")


def _corrected(event, handler, summary):
    """Reuse exactly the paid selection and initial draft. Never reissue a cache miss."""
    desk, day = handler.desk, handler.day
    key = digest(encoded([event.event_id, "check", None]))
    if (
        desk.store.get("NEWS", event.event_id)
        or desk.store.get("PROBE#" + str(day), "RUN#" + key)
        or not can_repair(desk.store, day, event, handler)
    ):
        raise Hold("DUPLICATE")
    handler.cache_only = True
    try:
        choice = handler(event, "select", lectures=LECTURES, topics=TOPICS)
        selection = checked_selection(event, choice)
        original = handler(
            event, "article", selection=selection_data(selection), repair_phase="initial"
        )
    finally:
        handler.cache_only = False
    try:
        generated_article(original, selection, desk.permit.banned)
    except Hold as exc:
        if exc.reason != "COPY_REVIEW":
            raise
    else:
        raise Hold("REVISION_MISMATCH")
    # Only the summary is editable. Run all the same checks on the combined draft.
    revised = dict(original, summary=plain(summary))
    generated_article(revised, selection, desk.permit.banned)
    return {"select": choice, "article": revised}


def _edits(desk, day, marker, summaries):
    held = {
        r["event_id"]
        for r in marker["outcomes"]
        if r["status"] == "HELD" and r.get("reason") == "COPY_REVIEW"
    }
    if type(summaries) is not dict or not summaries or not summaries.keys() <= held:
        raise Hold("REVISION_MISMATCH")
    entries = {
        e.event_id: _corrected(e, h, summaries[e.event_id])
        for e, h in _events(desk, day, marker)
        if e.event_id in summaries
    }
    if entries.keys() != summaries.keys():
        raise Hold("EVIDENCE_CHANGED")
    return entries


def stage_summaries(desk, day, summaries, *, checked):
    """One operator correction after a copy hold, never a new selection or generation."""
    now = _check(desk, day)
    marker = desk.store.get("PRESS", str(day))
    if (
        checked is not True
        or marker.get("state") != "DONE"
        or "edit_hash" in marker
        or now >= minute(day - timedelta(days=1), early.OPEN.hour) - timedelta(minutes=10)
        or desk.store.get("NIGHT", str(day))
    ):
        raise Hold("WINDOW_CLOSED")
    entries = _edits(desk, day, marker, summaries)
    marker.update(state="EDIT_PENDING", edit_hash=digest(encoded(entries)))
    cache = dict(
        pk="CACHE",
        sk="PRESS_EDIT#" + str(day),
        summaries=summaries,
        expires_at=millis(minute(day - timedelta(days=1), early.OPEN.hour)) // 1000,
    )
    desk.store.commit(marker, cache, active_grant=desk.permit.grant)


def run(desk, day, *, existing=None):
    """Consume one matching batch once. A crash never authorizes an automatic retry."""
    now = _check(desk, day)
    store = desk.store
    marker = store.get("PRESS", str(day))
    if not marker:
        return dict(state="EMPTY")
    if marker["state"] in {"STARTED", "PARTIAL"}:
        return dict(state="PARTIAL", reason=marker.get("reason", "OUTCOME_UNKNOWN"))
    editing = marker["state"] == "EDIT_PENDING" and existing is None
    if not editing and marker["state"] != "PENDING":
        return dict(state="DUPLICATE")
    manual = existing is None
    previous = day - timedelta(days=1)
    if manual:
        if now >= minute(previous, early.OPEN.hour) - timedelta(minutes=10) or store.get(
            "NIGHT", str(day)
        ):
            raise Hold("WINDOW_CLOSED")
    elif now < minute(previous, early.EDITORIAL.hour, early.EDITORIAL.minute):
        raise Hold("WINDOW_CLOSED")
    binding = store.get("SETUP", "READY")
    prior = discovery._prior_publications(store, desk.permit)
    prior.update(publication_key(e.lead.url) for e in existing or ())
    corrections = {}
    if editing:
        patch = store.get("CACHE", "PRESS_EDIT#" + str(day))
        if patch.get("expires_at", 0) * 1000 <= millis(now):
            raise Hold("EVIDENCE_CHANGED")
        corrections = _edits(desk, day, marker, patch["summaries"])
        if digest(encoded(corrections)) != marker["edit_hash"]:
            raise Hold("EVIDENCE_CHANGED")
        marker["initial_outcomes"] = marker.pop("outcomes")
    handlers = {}
    events = {}
    started = []
    for event, handler in _events(desk, day, marker):
        if editing and event.event_id not in corrections:
            continue
        if handler.rights["announcement_key"] in prior or publication_key(event.lead.url) in prior:
            continue
        if not editing and _seen(desk, day, event.lead.url, prior):
            continue
        eid = event.event_id
        events[eid] = event
        handlers[eid] = handler
        handler.advance = manual
        if not editing:
            started.append(dict(pk="PRESS_TRIED", sk=eid, day=str(day)))
    if editing:
        if events.keys() != corrections.keys():
            raise Hold("DUPLICATE")
        patch.pop("summaries")
        started.append(patch)
    marker.update(state="STARTED", mode="manual" if manual else "scheduled")
    store.commit(
        marker, *started, active_grant=desk.permit.grant, setup_revision=binding["revision"]
    )

    def invoke(event, stage, **fields):
        if editing and stage in ("select", "article"):
            return corrections[event.event_id][stage]
        return handlers[event.event_id](event, stage, **fields)

    def enqueue(row):
        eid = row["event_id"]
        handler = handlers[eid]
        event = events[eid]
        handler.validate(event, desk.now())
        release = dict(rights=handler.rights, version=event.lead.version)
        desk.enqueue(day, event, row, release=release)

    try:
        saved = occupied(desk.rows(), str(day))
        limit = desk.issue_limit(day)
        if saved >= limit:
            result = dict(state="FULL")
        else:
            rows = edit_events(
                events.values(),
                desk.permit.grant,
                minute(day, 7),
                invoke,
                refill=True,
                on_draft=enqueue,
                product_review=True,
                draft_limit=limit,
                already=saved,
                can_repair=None
                if editing
                else lambda e: can_repair(store, day, e, handlers[e.event_id]),
                banned=desk.permit.banned,
                budgeted=True,
            )
            result = dict(
                state="DONE",
                outcomes=[
                    {
                        k: r[k]
                        for k in ("event_id", "status", "reason", "question_issue", "unsafe_text")
                        if k in r
                    }
                    for r in rows
                ],
            )
    except (Pause, Hold) as exc:
        result = dict(state="PARTIAL", reason=exc.reason)
    marker.update(result)
    store.commit(marker, active_grant=desk.permit.grant)
    return result
