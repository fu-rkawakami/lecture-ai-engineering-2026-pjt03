"""Explicit grants for reviewed official bulletins in the private pilot only."""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import zip_longest

from pjt03.common.clock import JST, closed, earliest, millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.common.rehearsal import bind_source_end, grant_time, policy_day
from pjt03.daily.desk import minute
from pjt03.daily.early import WEEK_FIRST
from pjt03.daily.read_model import is_hex64, is_source_stopped
from pjt03.discovery import bulletins as feeds
from pjt03.discovery.cloud_notes import DRAFT_BASIS, LICENSE
from pjt03.discovery.pipeline import Approval
from pjt03.discovery.primary import evidence_hash, evidence_version
from pjt03.editorial.bulletin_policy import SPLIT_POLICY, Treatment, uses_detail
from pjt03.editorial.events import Event, Story

from . import bulletin_overlap, fulltext
from .cloud_updates import NoteCalls
from .release_identity import note_id
from .releases import grant_draft

BASIS = {
    "gcp": DRAFT_BASIS,
    "workers": "https://github.com/cloudflare/cloudflare-docs#license-and-legal-notices",
    "gateway": "https://github.com/cloudflare/cloudflare-docs#license-and-legal-notices",
    "kubernetes": "https://github.com/kubernetes/website/blob/main/LICENSE",
}
PROFILE = "official-bulletins-v1"
ADAPTIVE_FROM = date(2026, 12, 24)
ARTICLE_POLICY = "bulletin-adaptive-basis-v1"
# Limit official inputs before selection. Specialised notes take priority.
DAILY_TARGET = 100
CACHE_BYTES = 300_000


def _key(binding, rule):
    return digest(encoded([PROFILE, binding["grant"], binding["discovery_plan"], rule]))


def register(binding, name, now, *, checked, owner_approved):
    """One consciously reviewed endpoint. No implicit grant when code is updated."""
    plan = binding.get("discovery_plan", {})
    if (
        checked is not True
        or owner_approved is not True
        or name not in feeds.FEEDS
        or binding.get("purpose") != "early"
        or not plan.get("metadata")
        or "paused" in binding
        or "revoked" in binding
        or now.tzinfo is None
    ):
        raise Hold("PERMISSION_DENIED")
    issuer, feed, prefix = feeds.FEEDS[name]
    until = earliest(binding["until"], plan["until"])
    if (
        closed(now, until)
        or any(r["feed"] == feed for r in binding.get("feed_rules", {}).values())
        or name in binding.get("bulletin_grants", {})
    ):
        raise Hold("INVALID_PERMISSION")
    rule = dict(
        name=name,
        issuer=issuer,
        feed=feed,
        prefix=prefix,
        basis=BASIS[name],
        license=LICENSE,
        issued=millis(now),
        until=until,
        reviewed=now.astimezone(JST).date().isoformat(),
    )
    key = _key(binding, rule)
    binding.setdefault("bulletin_grants", {})[name] = {"key": key, "rule": rule}
    return key


def add(store, clock, name, *, checked, owner_approved):
    """Persist one official bulletin grant atomically across manual or live setup."""
    from .shared_run import sync_manual_setup

    now = clock.now()

    def _mutate(binding):
        return register(binding, name, now, checked=checked, owner_approved=owner_approved)

    return sync_manual_setup(store, _mutate, stopped=False, check_digest=lambda key: key)


def revoke(store, name, *, key=None):
    """Revoke one official bulletin grant atomically, writing SOURCE# STOP on pinned ledgers."""
    from .shared_run import sync_manual_setup

    def _mutate(binding):
        if not binding or "revoked" in binding:
            raise Hold("PERMISSION_CHANGED")
        grants = binding.get("bulletin_grants")
        if not isinstance(grants, dict) or name not in grants:
            raise Hold("PERMISSION_CHANGED")
        item = grants[name]
        if not isinstance(item, dict):
            raise Hold("PERMISSION_CHANGED")
        digest_val = item.get("key")
        if not is_hex64(digest_val) or (key is not None and digest_val != key):
            raise Hold("PERMISSION_CHANGED")
        del grants[name]
        return digest_val

    return sync_manual_setup(store, _mutate, stopped=True, stop_digest=lambda val: val)


def scopes(binding, day):
    if (
        binding.get("purpose") != "early"
        or "paused" in binding
        or "revoked" in binding
        or not binding.get("discovery_plan")
        or policy_day(day) < WEEK_FIRST
    ):
        return {}
    result = {}
    for name, (issuer, feed, prefix) in feeds.FEEDS.items():
        item = binding.get("bulletin_grants", {}).get(name)
        if not isinstance(item, dict) or not isinstance(item.get("rule"), dict):
            continue
        rule = item["rule"]
        if (
            item.get("key") == _key(binding, rule)
            and rule["name"] == name
            and rule["issuer"] == issuer
            and rule["feed"] == feed
            and rule["prefix"] == prefix
            and rule["license"] == LICENSE
            and rule["basis"] == BASIS[name]
            and rule["issued"] < grant_time(millis(minute(day - timedelta(days=1), 18)))
            and not closed(minute(day, 7, 15), rule["until"])
        ):
            result[name] = item
    return result


def active(binding, rights):
    approved = scopes(binding, date.fromisoformat(rights["day"])).get(rights["bulletin"])
    return bool(
        approved
        and approved["key"] == rights.get("bulletin_key")
        and (
            "draft_policy" not in rights or rights["draft_policy"] in (ARTICLE_POLICY, SPLIT_POLICY)
        )
        and earliest(rights["until"], approved["rule"]["until"]) == rights["until"]
        and rights["approval"] in binding.get("primary_approvals", ())
    )


@dataclass(frozen=True)
class _Approval(Approval):
    identity: str = ""

    @property
    def event_id(self):
        return self.identity


def _event(item, day, row):
    from .discovery import _approval

    rule = item["rule"]
    when = datetime.fromisoformat(row["when"])
    facts = tuple(row["facts"])
    checksum = evidence_hash(facts)
    req = dict(
        rule,
        ids=[checksum],
        official=row["url"],
        product=row["product"],
        # Several sections can share a day, product, heading and URL.
        release=row["checksum"] if rule["name"] == "gcp" else row["day"],
        change=row["title"],
        date=row["day"],
        interval=3600,
        expires=millis(minute(day, 7, 15)),
    )
    base = _approval(req, {checksum: ("bulletin", checksum)})
    auth = _Approval(base.primary, base.refs, identity=feeds.identity(row))
    published = millis(when)
    version = evidence_version(auth.primary, row["title"], published, checksum)
    story = Story(
        row["url"],
        row["title"],
        published,
        version,
        facts,
        auth.primary.announcement,
        auth.primary.source,
        checksum,
    )
    return req, auth, Event(auth.event_id, (story,), routes=("bulletin",))


class BulletinCalls(NoteCalls):
    """Apply the generation policy bound to this receipt, including resumed drafts."""

    @property
    def detail_premises(self):
        return self._routine() and uses_detail(self.rights)

    def _routine(self):
        return policy_day(self.day) >= ADAPTIVE_FROM

    def __call__(self, event, stage, **fields):
        if "correction_version" in fields:
            # Corrections return sentence patches. Validate detail on the reconstructed article.
            return super().__call__(event, stage, **fields)
        ordinary = fields.get("repair_phase") in (None, "initial", "repair")
        split = ordinary and self.detail_premises and stage in ("article", "check")
        if fields.get("detail_premises", split) != split or "treatment" in fields:
            raise Hold("PURPOSE_DENIED")
        if split:
            fields["detail_premises"] = True
            if stage == "article":
                fields["treatment"] = Treatment(adaptive=True, basis=True, split_detail=True)
        elif (
            stage == "article"
            and self._routine()
            and ordinary
            and self.rights.get("draft_policy") == ARTICLE_POLICY
            and fields.get("rewrite_version") is None
            and "revision_request" not in fields
        ):
            fields["treatment"] = Treatment(adaptive=True, basis=True)
        return super().__call__(event, stage, **fields)


def _part_key(snapshot, index):
    return snapshot if not index else f"{snapshot}#{index}"


def _cache_parts(snapshot, rows, expiry):
    """Keep each DynamoDB item small and commit all parts with the day marker."""
    parts = []
    size = 0
    for row in rows:
        length = len(encoded(row)) + 1
        if not parts or size + length > CACHE_BYTES:
            parts.append(
                dict(pk="CACHE", sk=_part_key(snapshot, len(parts)), rows=[], expires_at=expiry)
            )
            size = 0
        parts[-1]["rows"].append(row)
        size += length
    if not parts:
        parts.append(dict(pk="CACHE", sk=snapshot, rows=[], expires_at=expiry))
    if (
        len(parts) > 90
        or sum(len(encoded(part)) for part in parts) > 3_000_000
        or any(len(encoded(part)) > 340000 for part in parts)
    ):
        raise Hold("INVALID_PERMISSION")
    return parts


def _resume(desk, day, binding, marker, *, only=None, counts=None):
    if marker.get("grant") != desk.permit.grant or marker.get("state") != "DONE":
        raise Hold("OUTCOME_UNKNOWN")
    parts = marker.get("parts", 1)
    if type(parts) is not int or not 1 <= parts <= 90:
        raise Hold("EVIDENCE_CHANGED")
    rows = []
    for i in range(parts):
        key = _part_key(marker["snapshot"], i)
        cache = desk.store.get("CACHE", key)
        if not isinstance(cache.get("rows"), list) or cache.get("expires_at", 0) * 1000 <= millis(
            desk.now()
        ):
            raise Hold("EVIDENCE_CHANGED")
        end = cache.get("retention_until")
        for item in cache["rows"]:
            bind_source_end(item["rights"]["event"], end)
        rows.extend(cache["rows"])
    if digest(encoded(rows)) != marker["checksum"]:
        raise Hold("EVIDENCE_CHANGED")
    events, calls = [], {}
    grants = scopes(binding, day)
    for row in rows:
        rights = row["rights"]
        if only is not None and rights["event"] != only:
            continue
        try:
            if not (item := grants.get(rights["bulletin"])):
                raise Hold("PERMISSION_CHANGED")
            _, auth, event = _event(item, day, row)
            if auth.fingerprint != rights["approval"]:
                raise Hold("EVIDENCE_CHANGED")
            if only is None and (
                desk.store.get("NEWS", event.event_id) or desk.store.get("REVIEW", event.event_id)
            ):
                continue
            sender = BulletinCalls(desk, day, rights, event)
            sender.validate(event, desk.now())
        except Hold:
            # Only a verified snapshot can degrade per item. Direct recovery must fail closed.
            if only is not None or counts is None:
                raise
            counts[rights["bulletin"]] = -1
            continue
        events.append(event)
        calls[event.event_id] = sender
    return events, calls


def resume(desk, day, binding, rights):
    events, senders = _resume(
        desk, day, binding, desk.store.get("BULLETINS", day.isoformat()), only=rights["event"]
    )
    if len(events) != 1 or senders[events[0].event_id].rights != rights:
        raise Hold("EVIDENCE_CHANGED")
    return events[0], senders[events[0].event_id]


def shortlist(groups, excluded, *, limit):
    """Alternate publishers before using several updates from the same feed."""
    seen = set()
    rows = []
    for batch in zip_longest(*groups.values()):
        for name, row in zip(groups, batch, strict=True):
            if row is None or len(rows) >= limit:
                continue
            identity = feeds.identity(row)
            if identity not in seen and not excluded(identity):
                rows.append((name, row))
                seen.add(identity)
    return rows


def cloud_overlap(row, prior_notes):
    """The specialised Atom feed wins only for a matching dated model."""
    return row["product"] == "Gemini Enterprise Agent Platform" and any(
        day == row["day"]
        and re.search(rf"(?<![\w.-]){re.escape(product)}(?![\w-]|\.\d)", row["facts"][-1], re.I)
        for day, product in prior_notes
    )


def _model_receipt(text, day, stages, ids):
    if not ids:
        return False
    # Start at every mention, including the second model in a joint launch.
    for model in re.finditer(
        r"\b(?=((?:Gemini|Claude)(?: [A-Za-z0-9-]+(?:\.\d+)*){1,12})(?![\w-]|\.\d))", text
    ):
        product = model[1]
        while " " in product:
            if any(note_id(product, stage, day) in ids for stage in stages):
                return True
            product = product.rsplit(" ", 1)[0]
    return False


def _covered_sections(store, day, existing, rows, uncertain):
    notes = {
        (a.day.isoformat(), a.product, getattr(a, "release", None))
        for e in existing
        if e.routes == ("cloud_notes",)
        for a in (e.lead.announcement,)
    }
    # The original text may have expired. Match only exact IDs from the specialised feed.
    ids = {
        eid
        for offset in range(8)
        for pk in ("CLOUD_NOTES", "CLOUD_RECOVERY")
        for eid in store.get(pk, (day - timedelta(days=offset)).isoformat()).get("ids", ())
    }
    if not notes and not ids:
        return
    for row in rows:
        if match := bulletin_overlap.specialized(row):
            announced, target, stage, key, exact, suffix = match
            # Only the exact target can suppress generation. A mention in
            # the rest of the section can indicate a second launch: hold it.
            section = row["facts"][-1]
            if exact and (
                (announced, target, stage) in notes or note_id(target, stage, announced) in ids
            ):
                yield feeds.identity(row)
            elif (
                any(
                    d == announced
                    and re.search(
                        rf"(?<![\w.-]){re.escape(product)}(?![\w-]|\.\d)",
                        section if release in (stage, "Available", None) else suffix,
                        re.I,
                    )
                    for d, product, release in notes
                )
                or _model_receipt(section, announced, (stage, "Available"), ids)
                or _model_receipt(suffix, announced, ("GA", "Preview", "Available"), ids)
            ):
                uncertain.add(key)
            continue
        if row["product"] != "Gemini Enterprise Agent Platform":
            continue
        if cloud_overlap(row, ((d, p) for d, p, _ in notes)) or _model_receipt(
            row["facts"][-1], row["day"], ("GA", "Preview", "Available"), ids
        ):
            yield feeds.identity(row)


def _attempted(store, day, candidates):
    # BULLETINS.ids is the saved shortlist. A select RUN exists only after a
    # reservation, including interrupted sends whose outcome is still unknown.
    prior = set()
    if not candidates:
        return prior
    for offset in range(1, 8):
        last = (day - timedelta(days=offset)).isoformat()
        for eid in candidates.intersection(store.get("BULLETINS", last).get("ids", ())):
            key = digest(encoded([eid, "select", None]))
            if store.get("PROBE#" + last, "RUN#" + key):
                prior.add(eid)
    return prior


def collect(desk, day, journal, existing, *, metrics=None):
    store = desk.store
    desk.check(desk.now())
    binding = store.get("SETUP", "READY")
    grants = {
        name: item
        for name, item in scopes(binding, day).items()
        if not is_source_stopped(store, item["key"])
    }
    if (
        not grants
        or journal.permit is not desk.permit
        or journal.runs.store is not store
        or journal.runs.day != day
        or journal.runs.grant != desk.permit.grant
        or binding["grant"] != desk.permit.grant
    ):
        raise Hold("PERMISSION_CHANGED")
    if not minute(day - timedelta(days=1), 18) <= desk.now() < minute(day, 6, 45):
        raise Hold("WINDOW_CLOSED")
    marker = store.get("BULLETINS", day.isoformat())
    if marker:
        counts = dict(marker.get("counts", {}))
        result = _resume(desk, day, binding, marker, counts=counts)
        if metrics is not None:
            metrics["bulletin_not_run"] = marker.get("not_run", [])
            if "overlap_count" in marker:
                metrics["bulletin_overlap_held"] = marker["overlap_count"]
        return (*result, counts)
    marker = dict(pk="BULLETINS", sk=day.isoformat(), state="STARTED", grant=desk.permit.grant)
    store.commit(marker, active_grant=desk.permit.grant, setup_revision=binding["revision"])
    groups, counts, not_run = {}, {}, []
    for name, item in grants.items():
        endpoint = item["rule"]["feed"]
        try:
            if not journal.reserve_endpoint(endpoint, 3600, setup_revision=binding["revision"]):
                not_run.append(name)
                raise Hold("INTERVAL")
            desk.check(desk.now())
            if store.get("SETUP", "READY")["revision"] != binding["revision"]:
                raise Hold("PERMISSION_CHANGED")
            data = journal.fetch_endpoint(endpoint, (endpoint,), kind="rss")
            groups[name] = feeds.fresh(feeds.read(name, data), day, desk.now())
            counts[name] = len(groups[name])
        except OSError, ValueError, Hold:
            counts[name] = -1
    prior = set(desk.permit.excluded) | {e.event_id for e in existing}
    uncertain = set()
    if groups.get("gcp"):
        # Keep covered rows in the comparison so their siblings cannot re-enter.
        prior.update(_covered_sections(store, day, existing, groups["gcp"], uncertain))
    prior.update(
        _attempted(store, day, {feeds.identity(row) for rows in groups.values() for row in rows})
    )

    def excluded(eid):
        return eid in prior or store.get("NEWS", eid) or store.get("REVIEW", eid)

    held = []
    if "gcp" in groups:
        groups["gcp"], held = bulletin_overlap.compare(
            desk, day, groups["gcp"], excluded, uncertain
        )
        marker["overlap_count"] = len(held)
        marker["overlap_groups"] = sorted(
            {hint for entry in held for hint in (entry["group"], *entry["members"])}
        )
    rows = []
    # Discovery requests have their own limit. They are not official feed candidates.
    dedicated = sum(e.routes == ("cloud_notes",) for e in existing)
    limit = max(0, DAILY_TARGET - dedicated)
    for name, row in shortlist(groups, excluded, limit=limit):
        item = grants[name]
        req, auth, event = _event(item, day, row)
        req["draft_basis"] = BASIS[name]
        grant_draft(binding, req, auth, binding["discovery_plan"], day, desk.permit)
        rights = req["rights"]
        rights.update(
            bulletin=name,
            bulletin_key=item["key"],
            license=LICENSE,
            version=event.lead.version,
            until=earliest(item["rule"]["until"], rights["until"]),
        )
        if name == "gcp" and "availability" in row:
            rights["availability"] = row["availability"]
            if len(row.get("sections", ())) > 1:
                rights["sections"] = row["sections"]
        if policy_day(day) >= ADAPTIVE_FROM:
            rights["draft_policy"] = SPLIT_POLICY
        fulltext.bind(binding, rights)
        binding["release_grants"][auth.fingerprint] = digest(encoded(rights))
        binding["primary_approvals"].append(auth.fingerprint)
        rows.append(dict(row, rights=rights))
    snapshot = f"BULLETINS#{day}"
    marker.update(
        state="DONE",
        snapshot=snapshot,
        checksum=digest(encoded(rows)),
        counts=counts,
        not_run=not_run,
        ids=[r["rights"]["event"] for r in rows],
    )
    parts = _cache_parts(snapshot, rows, millis(minute(day, 7, 15)) // 1000)
    marker["parts"] = len(parts)
    if held:
        # Separate expiring evidence, never fed into _resume, approval, or selection.
        parts.extend(_cache_parts(f"OVERLAP#{day}", held, millis(minute(day, 7, 15)) // 1000))
    if (
        len(parts) > 90
        or sum(len(encoded(part)) for part in parts) > 3_000_000
        or max(len(encoded(binding)), len(encoded(marker))) > 340000
    ):
        raise Hold("INVALID_PERMISSION")
    desk.check(desk.now())
    store.commit(binding, marker, *parts)
    if metrics is not None:
        metrics["bulletin_not_run"] = not_run
        if "overlap_count" in marker:
            metrics["bulletin_overlap_held"] = marker["overlap_count"]
    return (*_resume(desk, day, binding, marker, counts=counts), counts)
