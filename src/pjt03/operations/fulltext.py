"""A second, explicit grant for one official page, separate from candidate discovery."""

import re
from dataclasses import replace

from pjt03.common.clock import closed, earliest, millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.common.rehearsal import bind_source_end
from pjt03.daily.read_model import any_source_stopped, is_hex64
from pjt03.discovery import bulletins
from pjt03.discovery.fulltext import extract
from pjt03.discovery.primary import evidence_hash

PROFILE = "official-body-v1"
_GOOGLE = re.compile(
    r"https://docs\.cloud\.google\.com/"
    r"(?:(?:[a-z0-9-]+/)+docs|gemini/platform|gemini/data-agents|"
    r"kubernetes-engine/ai-ml|model-armor|agent-registry)/"
    r"[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*/?"
)
_PATH = {
    "workers": r"[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*/",
    "gateway": r"[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*/",
    "kubernetes": r"[0-9]{4}/[0-9]{2}/[0-9]{2}/[a-zA-Z0-9-]+/",
}


def _url(name, url):
    if not isinstance(url, str) or len(url) > 1024:
        return False
    if name == "gcp":
        return bool(_GOOGLE.fullmatch(url))
    if name not in _PATH:
        return False
    prefix = bulletins.FEEDS[name][2]
    return url.startswith(prefix) and bool(re.fullmatch(_PATH[name], url[len(prefix) :]))


def register(
    binding,
    name,
    event_id,
    version,
    url,
    now,
    *,
    basis,
    fetch_until,
    store_until,
    ai_until,
    publish_until,
    checked,
    owner_approved,
):
    """Local registration only. Each purpose needs its own explicit UTC millisecond deadline."""
    deadlines = dict(fetch=fetch_until, store=store_until, ai=ai_until, publish=publish_until)
    if (
        checked is not True
        or owner_approved is not True
        or binding.get("purpose") != "early"
        or "paused" in binding
        or "revoked" in binding
        or not _url(name, url)
        or not isinstance(basis, str)
        or not basis.strip()
        or len(basis) > 512
        or not all(
            isinstance(k, str) and re.fullmatch("[a-f0-9]{64}", k) for k in (version, event_id)
        )
        or any(
            type(v) is not int or closed(now, v) or earliest(v, binding["until"]) != v
            for v in deadlines.values()
        )
        or event_id in binding.get("fulltext_grants", {})
    ):
        raise Hold("INVALID_PERMISSION")
    rule = dict(
        profile=PROFILE,
        grant=binding["grant"],
        name=name,
        event=event_id,
        version=version,
        url=url,
        basis=basis,
        issued=millis(now),
        **deadlines,
    )
    record = dict(rule, key=digest(encoded(rule)))
    grants = dict(binding.get("fulltext_grants", {}))
    grants[event_id] = record
    if len(encoded(dict(binding, fulltext_grants=grants))) >= 340_000:
        raise Hold("INVALID_PERMISSION")
    binding["fulltext_grants"] = grants


def add(
    store,
    clock,
    name,
    event_id,
    version,
    url,
    *,
    basis,
    fetch_until,
    store_until,
    ai_until,
    publish_until,
    checked,
    owner_approved,
):
    """Persist one fulltext grant atomically across manual or live setup."""
    from .shared_run import sync_manual_setup

    now = clock.now()

    def _mutate(binding):
        register(
            binding,
            name,
            event_id,
            version,
            url,
            now,
            basis=basis,
            fetch_until=fetch_until,
            store_until=store_until,
            ai_until=ai_until,
            publish_until=publish_until,
            checked=checked,
            owner_approved=owner_approved,
        )
        return binding["fulltext_grants"][event_id]["key"]

    return sync_manual_setup(store, _mutate, stopped=False, check_digest=lambda key: key)


def revoke(store, event_id, *, key=None):
    """Revoke one fulltext grant atomically, writing SOURCE# STOP on pinned ledgers."""
    from .shared_run import sync_manual_setup

    def _mutate(binding):
        if not binding or "revoked" in binding:
            raise Hold("PERMISSION_CHANGED")
        grants = binding.get("fulltext_grants")
        if not isinstance(grants, dict) or event_id not in grants:
            raise Hold("PERMISSION_CHANGED")
        rule = grants[event_id]
        if not isinstance(rule, dict):
            raise Hold("PERMISSION_CHANGED")
        digest_val = rule.get("key")
        if not is_hex64(digest_val) or (key is not None and digest_val != key):
            raise Hold("PERMISSION_CHANGED")
        del grants[event_id]
        return digest_val

    return sync_manual_setup(store, _mutate, stopped=True, stop_digest=lambda val: val)


def bind(binding, rights):
    """Freeze the choice at discovery. Later revocation cannot switch a draft to excerpts."""
    grants = binding.get("fulltext_grants", {})
    if rights["event"] in grants:
        rule = grants[rights["event"]]
        rights["document"] = rule.get("key") if isinstance(rule, dict) else None
        if isinstance(rule, dict) and type(rule.get("store")) is int:
            # Every row that carries these rights ends with the permission to store the text.
            rights["until"] = min(rights["until"], rule["store"])


def original(rights):
    if "fulltext" not in rights:
        return rights
    base = dict(rights)
    info = base.pop("fulltext")
    if not isinstance(info, dict) or "original" not in info:
        raise Hold("EVIDENCE_CHANGED")
    base["version"] = info["original"]
    return base


def permitted(binding, rights, now):
    try:
        base = original(rights)
    except Hold:
        return False
    grants = binding.get("release_grants", {})
    if grants.get(base.get("approval")) != digest(encoded(base)):
        return False
    if "document" not in base:
        return "fulltext" not in rights
    rule = binding.get("fulltext_grants", {}).get(base["event"])
    return bool(
        isinstance(rule, dict)
        and rule.get("key") == base["document"]
        and digest(encoded({k: v for k, v in rule.items() if k != "key"})) == base["document"]
        and rule["profile"] == PROFILE
        and rule["grant"] == base["grant"]
        and rule["name"] == base.get("bulletin", "gcp")
        and rule["version"] == base["version"]
        and rule["event"] == base["event"]
        and _url(rule["name"], rule["url"])
        and rule["issued"] <= millis(now) < rule["publish"]
        and ("fulltext" not in rights or grants.get(_key(base)) == digest(encoded(rights)))
    )


def _key(rights):
    return "FULL#" + digest(encoded([rights["approval"], rights["document"], rights["day"]]))


def within_deadlines(store, rule, now, *, fetching=False):
    """Check both the edition clock and absolute grants, including the physical TTL."""
    end = min(rule["ai"], rule["store"], rule["publish"])
    if fetching:
        end = min(end, rule["fetch"])
    if not rule["issued"] <= millis(now) < end:
        return False
    run = getattr(store, "run", None)
    if run is None:
        return True
    return rule["issued"] <= millis(run.clock.now()) < end


def _live(sender, event, *, fetching=False):
    desk = sender.desk
    now = sender.guard(event)
    binding = desk.store.get("SETUP", "READY")
    rights = sender.rights
    rule = binding.get("fulltext_grants", {}).get(event.event_id)
    if (
        not permitted(binding, rights, now)
        or not rule
        or rule["store"] < rights.get("carry_until", rights["review_until"]) * 1000
        or not within_deadlines(desk.store, rule, now, fetching=fetching)
        or (rule["name"] != "gcp" and rule["url"] != event.lead.url)
        or any_source_stopped(desk.store, rights, is_rights=True)
    ):
        raise Hold("PERMISSION_CHANGED")
    return binding, rule


def _expanded(event, base, rule, body):
    story = event.lead
    # Retain selection indices and the exact update. Don't duplicate identical RSS paragraphs.
    facts = story.facts + tuple(body)
    if rule["name"] != "gcp" and tuple(body[: len(story.facts) - 1]) == story.facts[1:]:
        facts = (story.title, *body)
    checksum = evidence_hash(facts)
    version = digest(encoded([PROFILE, story.version, base["document"], checksum, body]))
    info = dict(original=story.version, url=rule["url"], first=len(story.facts))
    rights = dict(base, version=version, fulltext=info)
    story = replace(story, facts=facts, description_hash=checksum, version=version)
    return replace(event, stories=(story,)), rights


def prepare(sender, event, *, restore=None):
    """Reserve before GET. Only a committed snapshot can be replayed or used in a revision."""
    if not hasattr(sender, "rights") or "document" not in sender.rights:
        return event
    from pjt03.operations.discovery import _journal

    desk, base = sender.desk, sender.rights
    binding, rule = _live(sender, event)
    key = _key(base)
    store = desk.store
    saved = store.get("CACHE", key)
    if saved:
        if (
            saved.get("state") != "DONE"
            or not isinstance(saved.get("body"), list)
            or not saved["body"]
            or any(type(line) is not str for line in saved["body"])
            or saved.get("expires_at", 0) * 1000 <= millis(desk.now())
        ):
            raise Hold("EVIDENCE_CHANGED")
        expanded, rights = _expanded(event, base, rule, saved["body"])
        bind_source_end(event.event_id, saved.get("retention_until"))
        if (restore is not None and rights != restore) or not permitted(
            binding, rights, desk.now()
        ):
            raise Hold("EVIDENCE_CHANGED")
    else:
        if restore is not None or key in binding["release_grants"]:
            raise Hold("EVIDENCE_CHANGED")
        binding, rule = _live(sender, event, fetching=True)
        url = rule["url"]
        journal = _journal(store, desk.clock, sender.day, desk.permit, binding["discovery_plan"])
        receipt = dict(
            pk="CACHE",
            sk=key,
            state="STARTED",
            expires_at=base["review_until"],
            retention_until=rule["store"] // 1000,
        )
        # The durable marker outlives a purged CACHE entry and prevents a second GET.
        binding["release_grants"][key] = "STARTED"
        if len(encoded(binding)) + 64 >= 340_000:
            raise Hold("INVALID_PERMISSION")
        store.commit(binding, receipt)
        if not journal.reserve_endpoint(url, 3600, setup_revision=binding["revision"]):
            raise Hold("INTERVAL")
        _live(sender, event, fetching=True)
        try:
            data = journal.fetch_endpoint(url, (url,), kind="page")
            body = extract(rule["name"], url, data)
        except ValueError, OSError:
            raise Hold("EVIDENCE_REQUIRED") from None
        binding, rule = _live(sender, event, fetching=True)
        if binding["release_grants"].get(key) != "STARTED":
            raise Hold("EVIDENCE_CHANGED")
        expanded, rights = _expanded(event, base, rule, body)
        receipt.update(state="DONE", body=list(body))
        if len(encoded(receipt)) >= 340_000:
            raise Hold("INPUT_TOO_LARGE")
        binding["release_grants"][key] = digest(encoded(rights))
        if len(encoded(binding)) > 340000:
            raise Hold("INVALID_PERMISSION")
        store.commit(binding, receipt)
        bind_source_end(event.event_id, receipt.get("retention_until"))
    sender.expected, sender.rights = expanded, rights
    sender.validate(expanded, desk.now())
    return expanded
