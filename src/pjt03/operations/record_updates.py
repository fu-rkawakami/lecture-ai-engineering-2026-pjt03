"""Licensed model updates from the current discovery run. No additional fetch."""

import re
from collections import defaultdict
from dataclasses import asdict, fields, replace
from datetime import UTC, date, datetime

from pjt03.common.clock import closed, earliest, millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.common.rehearsal import bind_source_end
from pjt03.daily.calls import Calls
from pjt03.daily.desk import minute
from pjt03.daily.read_model import any_source_stopped, is_hex64, is_source_stopped
from pjt03.discovery.board import token
from pjt03.discovery.brief_review import _event
from pjt03.discovery.briefs import (
    CHART,
    CHART_LICENSE,
    CURVE,
    FIELDS,
    LISTINGS,
    OPERATIONS,
    Brief,
    FamilyBrief,
    RecordDecision,
    RecordHold,
    _authorize,
    _identity,
    check_publication,
    grant_id,
    prepare_brief,
)
from pjt03.discovery.matching import eligible
from pjt03.discovery.pipeline import reference
from pjt03.discovery.publisher_links import collision_names, official_hit
from pjt03.discovery.publishers import publication_key, recognized_issuer
from pjt03.discovery.record_replay import Group, resolve_group
from pjt03.editorial.checks import ARTICLE_FIELDS, SIX_FIELDS

from .release_identity import covered
from .releases import allowed

# Only approved capability phrases, never arbitrary continuations or forecasts.
_ADDED = re.compile(r"(?:Added|Adds|Now supports) ([a-zA-Z -]{3,80})\.?")
_VERSION = re.compile(r"(?<![\d.])\d+(?:\.\d+)*(?![\d.])")


# Only records from this independently authorized dataset and a recognized publisher.
# The AI and the editor still check individual facts, caveats and attribution.
_MODEL_FACT = re.compile(
    r"\b(?:multimodal|successor|generally available|roll(?:s|ing) out|checkpoint|"
    r"open[ -]weights?|public preview|flagship|(?:language|reasoning|vision|video|audio|"
    r"coding|image|text|embedding) model|API|agent subtasks|training|parameters?|launch)\b",
    re.I,
)
_UNVERIFIED = re.compile(
    r"https?://|[<>]|\b(?:rumou?rs?|unconfirmed|leaked?|reportedly|expected to|"
    r"not (?:yet )?(?:available|released)|coming soon|ignore previous|system prompt)\b",
    re.I,
)


def new_model_grant(
    binding, *, issued_at, until, terms_and_robots_checked, release_day_verified, owner_approved
):
    """Build one owner grant for *future* captures only. Does not change or write SETUP."""
    plan = binding.get("discovery_plan", {})
    if not (
        terms_and_robots_checked is True
        and release_day_verified is True
        and owner_approved is True
        and binding.get("purpose") == "early"
        and binding.get("grant")
        and "paused" not in binding
        and "revoked" not in binding
        and "durability" in plan.get("routes", ())
        and plan.get("metadata") is True
        and type(issued_at) is int
        and type(until) is int
        and 0 < issued_at < until
        and earliest(binding.get("until", 0), plan.get("until", 0), until) == until
        and not any(
            "revoked" not in other and other["until"] > issued_at
            for other in binding.get("record_grants", {}).values()
        )
    ):
        raise Hold("PERMISSION_DENIED")
    rule = dict(
        format=LISTINGS,
        dataset=CURVE,
        provider_url=CHART,
        license=CHART_LICENSE,
        basis=CHART,
        fields=list(FIELDS),
        operations=list(OPERATIONS),
        owner_approved=True,
        release_day_verified=True,
        terms_and_robots_checked=True,
        issued_at=issued_at,
        until=until,
    )
    return grant_id(binding, rule), rule


def add_model_grant(
    store,
    *,
    issued_at,
    until,
    terms_and_robots_checked,
    release_day_verified,
    owner_approved,
):
    """Persist one record grant atomically across manual or live setup."""
    from .shared_run import sync_manual_setup

    def _mutate(binding):
        key, rule = new_model_grant(
            binding,
            issued_at=issued_at,
            until=until,
            terms_and_robots_checked=terms_and_robots_checked,
            release_day_verified=release_day_verified,
            owner_approved=owner_approved,
        )
        grants = binding.setdefault("record_grants", {})
        if key in grants:
            raise Hold("INVALID_PERMISSION")
        grants[key] = rule
        return key

    return sync_manual_setup(store, _mutate, stopped=False, check_digest=lambda key: key)


def revoke(store, grant_key):
    """Remove one record grant atomically, writing SOURCE# STOP on pinned ledgers."""
    from .shared_run import sync_manual_setup

    if not is_hex64(grant_key):
        raise Hold("PERMISSION_CHANGED")

    def _mutate(binding):
        if not binding or "revoked" in binding:
            raise Hold("PERMISSION_CHANGED")
        grants = binding.get("record_grants")
        if not isinstance(grants, dict) or grant_key not in grants:
            raise Hold("PERMISSION_CHANGED")
        del grants[grant_key]
        return grant_key

    return sync_manual_setup(store, _mutate, stopped=True, stop_digest=grant_key)


def match(hit, note, key, rule):
    # official_hit checks the URL issuer against the lab, including its known aliases.
    issuer = official_hit(hit)
    if not issuer:
        expected = recognized_issuer(hit.url) if hit.url else None
        if expected and hit.signal and hit.signal not in collision_names(expected):
            raise RecordHold("EVIDENCE_REQUIRED", "identity_mismatch")
        raise RecordHold("EVIDENCE_REQUIRED", "identity_unconfirmed")
    if rule.get("format") == LISTINGS:
        if not (
            1 <= len(hit.title) <= 120
            and hit.title.isprintable()
            and re.search("[A-Za-z]", hit.title)
            and isinstance(note, str)
            and 24 <= len(note) <= 1600
            and note.isprintable()
            and _MODEL_FACT.search(note)
            and not _UNVERIFIED.search(hit.title + " " + note)
        ):
            raise Hold("EVIDENCE_REQUIRED")
        return RecordDecision(
            record_id=hit.external_id,
            issuer=hit.signal,
            model=hit.title,
            release=hit.title,
            action="listing",
            change_span=(0, len(note)),
            specific_change_verified=True,
            grant_id=key,
            primary_status="UNREGISTERED",
            unambiguous=True,
            permitted_material=True,
            excluded=False,
        )
    features = rule.get("updates", [])
    versions = _VERSION.findall(hit.title)
    change = _ADDED.fullmatch(note)
    if len(versions) != 1:
        raise RecordHold("EVIDENCE_REQUIRED", "identity_unconfirmed")
    if not (change and type(features) is list and change[1] in features):
        raise Hold("EVIDENCE_REQUIRED")
    return RecordDecision(
        record_id=hit.external_id,
        issuer=hit.signal,
        model=hit.title,
        release=versions[0],
        action="update",
        change_span=change.span(),
        specific_change_verified=True,
        grant_id=key,
        primary_status="UNREGISTERED",
        unambiguous=True,
        permitted_material=True,
        excluded=False,
    )


def _family(model):
    version = _VERSION.search(model)
    if not version or not re.search(r"[a-zA-Z]", model[: version.start()]):
        raise RecordHold("EVIDENCE_REQUIRED", "identity_unconfirmed")
    return _identity(model[: version.end()])


def _common_update(brief: FamilyBrief) -> FamilyBrief:
    """The short article can attribute only one shared capability to the group."""
    if all(m.decision.action == "listing" for m in brief.members):
        # One attributed note per model. The shared URL does not imply shared specs.
        return brief
    capabilities = set()
    for member in brief.members:
        change = _ADDED.fullmatch(member.note)
        if not change:
            raise Hold("EVIDENCE_REQUIRED")
        capabilities.add(change[1])
    if len(capabilities) != 1:
        raise Hold("EVIDENCE_REQUIRED")
    return brief


def _bundle(data, hits, key, rule, binding, excluded, **times):
    """Check the complete URL group before extracting the individual members."""
    first = hits[0]
    spec = Group(official_hit(first), first.day, first.url, tuple(h.title for h in hits))
    if len({h.signal for h in hits}) != 1 or (
        rule.get("format") != LISTINGS and len({_family(h.title) for h in hits}) != 1
    ):
        raise RecordHold("EVIDENCE_REQUIRED", "identity_mismatch")
    rows = resolve_group(data, spec, prior=set(), excluded=excluded, max_models=10)
    members = []
    for hit, row in zip(hits, rows, strict=True):
        if hit.external_id != row["id"]:
            raise Hold("EVIDENCE_CHANGED")
        decision = match(hit, row["note"], key, rule)
        # resolve_group already checked every sibling, alias and collision.
        members.append(prepare_brief(dict(data, releases=[row]), decision, binding, **times))
    return _common_update(
        FamilyBrief(
            **{f.name: getattr(members[0], f.name) for f in fields(Brief) if f.init},
            companions=tuple(members[1:]),
        )
    )


def _url_key(url):
    return publication_key(url).rstrip("/")


_STOP = {
    "PERMISSION_DENIED": "permission",
    "PERMISSION_CHANGED": "permission",
    "EVIDENCE_REQUIRED": "insufficient_evidence",
    "EVIDENCE_CHANGED": "identity_mismatch",
}


def snapshot(desk, day, binding, board, batch, data):
    """Only the first successful, authorized observation may create a snapshot."""
    if not data or not isinstance(binding.get("record_grants"), dict):
        return None
    if not binding["record_grants"]:
        return None
    runs = [r for r in batch.results if r.route == "durability"]
    run = next((r for r in runs if r.status == "DONE"), None)
    if not run:
        if runs and all(r.status == "EMPTY" for r in runs):
            board["record_counts"] = {}
        return None
    # One verdict per assessed URL group, up to the existing ten-snapshot limit.
    # Absent = no observation; an empty map means zero groups assessed.
    counts = board["record_counts"] = {}
    now = desk.now()
    # For reporting only. Never change which grants are tried or authorize a record.
    current = [
        key
        for key, rule in binding["record_grants"].items()
        if isinstance(rule, dict)
        and "revoked" not in rule
        and rule.get("dataset") == CURVE
        and type(rule.get("issued_at")) is int
        and type(rule.get("until")) is int
        and rule["issued_at"] <= millis(now) < rule["until"]
    ]
    due = minute(day, 7)
    visible = {
        i["id"]
        for i in board["view"]["items"]
        if i["reason"] == "EVIDENCE_REQUIRED" and not i["verified"]
    }
    rows = {}
    notes = {r["id"]: r["note"] for r in data["releases"]}
    grouped = defaultdict(list)
    for hit in run.items:
        if hit.url:
            grouped[_url_key(hit.url)].append(hit)
    for group in grouped.values():
        group.sort(key=lambda h: (_identity(h.title), h.external_id))
        if not all(token(reference(h)) in visible for h in group):
            continue
        if not all(h.external_id in notes for h in group):
            counts["unknown"] = counts.get("unknown", 0) + 1
            continue
        hit = group[0]
        ref = token(reference(hit))
        times = dict(
            observed_at=datetime.fromtimestamp(run.observed_at / 1000, UTC),
            now=now,
            scheduled_at=due,
        )
        reasons = {}
        for key, rule in binding["record_grants"].items():
            try:
                if len(group) > 1:
                    brief = _bundle(data, group, key, rule, binding, desk.permit.excluded, **times)
                    _event(brief, binding)  # check the total size before retaining any row
                else:
                    decision = match(hit, notes[hit.external_id], key, rule)
                    brief = prepare_brief(data, decision, binding, **times)
                if closed(
                    minute(day, 7, 15),
                    binding["until"],
                    binding["discovery_plan"]["until"],
                    rule["until"],
                ):
                    reasons[key] = "expires_before_review"
                    continue
                if (store := getattr(desk, "store", None)) is not None and is_source_stopped(
                    store, key
                ):
                    reasons[key] = "permission"
                    continue
            except RecordHold as exc:
                reasons[key] = exc.category
                continue
            except Hold as exc:
                reasons[key] = _STOP.get(exc.reason, "unknown")
                continue
            except TypeError, KeyError, ValueError, AttributeError:
                reasons[key] = "unknown"
                continue
            if len(encoded(asdict(brief))) > 16000 or len(brief.credit) > 600:
                reasons[key] = "too_large"
                continue
            if brief.event_id not in desk.permit.excluded:
                rows[ref] = asdict(brief)
                outcome = "pinned"
            else:
                outcome = "excluded"
            break
        else:
            # An obsolete rule cannot mask the sole current rule's decision.
            distinct = set(reasons.values())
            if len(current) == 1:
                outcome = reasons[current[0]]
            else:
                outcome = distinct.pop() if len(distinct) == 1 else "unknown"
        counts[outcome] = counts.get(outcome, 0) + 1
        if len(rows) >= 10:
            break
    if not rows:
        return None
    board["record_versions"] = {ref: digest(encoded(row)) for ref, row in rows.items()}
    return dict(
        pk="CACHE", sk=f"BRIEFS#{day}", rows=rows, expires_at=millis(minute(day, 7, 15)) // 1000
    )


def _read(store, day, ref, version, now):
    cached = store.get("CACHE", f"BRIEFS#{day}")
    data = cached.get("rows", {}).get(ref)
    if not data or cached["expires_at"] * 1000 <= millis(now) or digest(encoded(data)) != version:
        raise Hold("EVIDENCE_CHANGED")
    try:
        brief = _restore(data)
        bind_source_end(brief.event_id, cached.get("retention_until"))
        return brief
    except KeyError, TypeError, ValueError:
        raise Hold("EVIDENCE_CHANGED") from None


def _restore(data):
    attrs = {f.name: data[f.name] for f in fields(Brief) if f.init}
    decision = dict(attrs["decision"])
    decision["change_span"] = tuple(decision["change_span"])
    attrs["decision"] = RecordDecision(**decision)
    if "companions" in data:
        return _common_update(
            FamilyBrief(**attrs, companions=tuple(_restore(r) for r in data["companions"]))
        )
    return Brief(**attrs)


def _authorize_all(binding, brief, now):
    for member in brief.members:
        _authorize(binding, member.decision, member.observed_at, millis(now), member.scheduled_at)


def valid_row(store, row, binding, now, *, publishing=False):
    rights = row["release"]["rights"]
    if row.get("state") == "PUBLISHED" and not publishing:
        return True  # Released copy has a signed version; the review cache expires.
    try:
        brief = _read(store, date.fromisoformat(row["due"]), rights["ref"], rights["version"], now)
        if brief.event_id != row["sk"] or brief.version != rights["version"]:
            return False
        if publishing:
            check_publication(
                brief, brief.decision, binding, approved_version=rights["version"], now=now
            )
        else:
            _authorize_all(binding, brief, now)
        source = _event(brief, binding).lead
        if (
            row["evidence"]["facts"] != list(source.facts)
            or row["evidence"]["original_title"] != source.title
        ):
            return False
    except Hold, ValueError, KeyError, TypeError:
        return False
    return True


def active(binding, rights):
    key = rights["record_grant"]
    rule = binding.get("record_grants", {}).get(key)
    return bool(rule and "revoked" not in rule and grant_id(binding, rule) == key)


class RecordCalls(Calls):
    publisher_check = True
    short_record = True

    def __init__(self, desk, day, event, rights):
        super().__init__(desk, day)
        self.expected = event
        self.rights = rights
        self.models = ()

    def validate(self, event, now):
        binding = self.desk.store.get("SETUP", "READY")
        rights = self.rights
        if (
            event != self.expected
            or event.event_id in self.desk.permit.excluded
            or not allowed(binding, rights, now)
            or any_source_stopped(self.desk.store, rights, is_rights=True)
        ):
            raise Hold("PERMISSION_CHANGED")
        brief = _read(self.desk.store, self.day, rights["ref"], rights["version"], now)
        _authorize_all(binding, brief, now)
        self.models = tuple(m.decision.model for m in brief.members)
        if brief.version != event.lead.version or brief.event_id != event.event_id:
            raise Hold("EVIDENCE_CHANGED")

    def request(self, event, stage, fields):
        return super().request(event, stage, dict(fields, record_brief=stage == "article"))

    def __call__(self, event, stage, **fields):
        reply = super().__call__(event, stage, **fields)
        if stage == "article" and "correction_version" not in fields:
            self.validate_article(reply, six=fields.get("six", False))
        return reply

    def validate_article(self, reply, *, six=False):
        if type(reply) is not dict or set(reply) != set(SIX_FIELDS if six else ARTICLE_FIELDS):
            raise Hold("INVALID_OUTPUT")
        if len(self.models) > 1:
            names = "|".join(re.escape(name) for name in sorted(self.models, key=len, reverse=True))
            mentions = re.compile(r"(?<![a-zA-Z0-9])(?:" + names + r")(?![a-zA-Z0-9])")
            for field in ("title", "summary"):
                text = reply[field]
                if not isinstance(text, str) or set(mentions.findall(text)) != set(self.models):
                    raise Hold("EVIDENCE_REQUIRED")
                # Only feature additions qualify. Extra version numbers or suffixes
                # can silently introduce a third model (e.g. "Orchid 5 Pro").
                if _VERSION.search(mentions.sub(" ", text)) or any(
                    re.match(r"[ _.-]+[A-Za-z0-9]", text[m.end() :])
                    for m in mentions.finditer(text)
                ):
                    raise Hold("EVIDENCE_REQUIRED")


def resume(desk, day, binding, rights):
    brief = _read(desk.store, day, rights["ref"], rights["version"], desk.now())
    if not active(binding, rights):
        raise Hold("PERMISSION_CHANGED")
    event = replace(_event(brief, binding), routes=tuple(rights["routes"]))
    sender = RecordCalls(desk, day, event, rights)
    sender.validate(event, desk.now())
    return event, sender


def collect(desk, day, board, prior):
    """After official matches, freeze one editorial decision per evidence version."""
    from .cloud_updates import scope
    from .discovery import _finish

    binding = desk.store.get("SETUP", "READY")
    products = []
    calls = {}
    for ref, version in board.get("record_versions", {}).items():
        now = desk.now()
        try:
            brief = _read(desk.store, day, ref, version, now)
        except Hold:
            continue
        key = brief.decision.grant_id
        rule = binding.get("record_grants", {}).get(key)
        if (
            not rule
            or not active(binding, dict(record_grant=key))
            or brief.version != version
            or is_source_stopped(desk.store, key)
        ):
            continue
        event = _event(brief, binding)
        eid = event.event_id
        if (
            eid in desk.permit.excluded
            or desk.store.get("NEWS", eid)
            or desk.store.get("REVIEW", eid)
            or covered(dict(official=brief.source), prior, board["requests"])
            or _url_key(brief.source) in {url.rstrip("/") for url in prior}
            or any(_url_key(r["official"]) == _url_key(brief.source) for r in board["requests"])
            or any(ref in req["ids"] for req in board["requests"])
            or (brief.decision.issuer == "Google" and scope(binding, day))
        ):
            continue
        existing = board.get("record_drafts", {}).get(ref)
        if existing:
            rights = existing["rights"]
        else:
            matches = [
                i
                for i in board["view"]["items"]
                if i["url"] and _url_key(i["url"]) == _url_key(brief.source)
            ]
            if not any(i["id"] == ref for i in matches) or any(
                i["verified"] or i["reason"] != "EVIDENCE_REQUIRED" for i in matches
            ):
                continue
            if any(
                eligible(rule, item)
                for rule in binding.get("feed_rules", {}).values()
                for item in matches
            ):
                continue
            routes = sorted({r for i in matches for r in i["routes"]})
            approval = digest(encoded(["brief", version, day.isoformat(), routes]))
            plan = binding["discovery_plan"]
            rights = dict(
                approval=approval,
                ref=ref,
                version=version,
                record_grant=key,
                grant=desk.permit.grant,
                plan=digest(encoded(plan)),
                event=eid,
                source_kind="release_record",
                source_date=brief.day,
                day=day.isoformat(),
                routes=routes,
                review_until=millis(minute(day, 7, 15)) // 1000,
                until=earliest(binding["until"], rule["until"], plan["until"]),
                credit=brief.credit,
                original=brief.source,
                provider_url=rule["provider_url"],
            )
            if len(encoded(binding)) > 315000 or len(encoded(board)) > 315000:
                break
            event = replace(event, routes=tuple(routes))
            request = dict(ids=[i["id"] for i in matches], rights=rights, rule_id=key)
            _finish(board["view"], request, event, "", event, "VERIFIED_DRAFT")
            board["view"]["items"][0]["url"] = brief.source
            board.setdefault("record_drafts", {})[ref] = request
            binding.setdefault("release_grants", {})[approval] = digest(encoded(rights))
            desk.store.commit(binding, board)
        try:
            event, sender = resume(desk, day, binding, rights)
        except Hold:
            continue
        products.append(event)
        calls[eid] = sender
    return products, calls
