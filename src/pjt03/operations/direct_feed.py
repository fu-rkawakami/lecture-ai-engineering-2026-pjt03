"""Discover new first-party releases in one explicitly opted-in RSS response only."""

from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.discovery.board import token
from pjt03.discovery.cloud_notes import FEED
from pjt03.discovery.matching import _releases, inside
from pjt03.discovery.primary import _rss
from pjt03.discovery.publishers import RESEARCH_POSTS, publication_key
from pjt03.discovery.types import Invalid

ROUTE = "official_rss"


def eligible(rule):
    return (
        rule.get("discover_from_feed") is True
        and not any(
            rule.get(k)
            for k in ("unversioned", "page", "source_kind", "report_headlines", "hub_card")
        )
        and rule["feed"] != FEED
        and rule["feed"] not in RESEARCH_POSTS
    )


def reference(key, day, url):
    return (ROUTE, digest(encoded([key, day.isoformat(), url])))


def additions(key, rule, body, day, now, items, scopes, prior):
    """Never synthesize a search citation or bypass an unresolved cross-route hit."""
    if not eligible(rule):
        raise Hold("PERMISSION_DENIED")
    urls = {publication_key(i["url"]).rstrip("/") for i in items if i.get("url")}
    urls.update(url.rstrip("/") for url in prior)
    for release in _releases(rule, body, day, now):
        url = release["official"]
        if publication_key(url).rstrip("/") in urls:
            continue
        if any(
            k != key and inside(r, url) and (not r.get("page") or r["feed"] == url)
            for k, r in scopes
        ):
            continue
        if rule["hub_org"] and any(
            i.get("url")
            == f"https://huggingface.co/{rule['hub_org']}/{rule['product']}-{release['release']}"
            for i in items
        ):
            continue
        try:
            _, _, facts = _rss(body, url)
        except ValueError, Invalid, OverflowError:
            continue
        if not any(f.strip() for f in facts):
            continue
        ref = reference(key, day, url)
        ident = token(ref)
        item = dict(
            id=ident,
            routes=[ROUTE],
            title=release["change"],
            url=url,
            reviewable=False,
            verified=False,
            reason="EVIDENCE_REQUIRED",
            attribution=rule["issuer"],
        )
        yield dict(ids=[ident], **release), item, list(ref)


def verify(runs, approval, binding):
    """Check the same atomic board receipt and approval before each use of its evidence."""
    from .discovery import BOARD

    key = approval.rule_id
    rule = binding.get("feed_rules", {}).get(key, {})
    a = approval.primary.announcement
    ref = reference(key, runs.day, a.official)
    ident = token(ref)
    board = runs.store.get(BOARD, runs.day.isoformat())
    receipt = board.get("feed_attempt", {})
    if (
        binding.get("purpose") != "early"
        or not eligible(rule)
        or approval.primary.kind != "rss"
        or approval.primary.source.feed_url != rule["feed"]
        or (a.issuer, a.product) != (rule["issuer"], rule["product"])
        or not inside(rule, a.official)
        or approval.refs != (ref,)
        or board.get("grant") != runs.grant
        or board.get("plan") != rule["plan"]
        or board.get("expires_at", 0) * 1000 <= millis(runs.clock.now())
        or receipt.get("rule") != key
        or receipt.get("state") != "DONE"
        or board.get("refs", {}).get(ident) != list(ref)
        or not any(
            r.get("ids") == [ident]
            and r.get("rights", {}).get("approval") == approval.fingerprint
            and r.get("rule_id") == key
            for r in board.get("requests", [])
        )
    ):
        raise Hold("PERMISSION_CHANGED")
