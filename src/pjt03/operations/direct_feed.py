"""Discover new official or attributed media releases in one explicitly opted-in RSS response only."""

from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.discovery.board import token
from pjt03.discovery.cloud_notes import FEED
from pjt03.discovery.matching import _releases, inside
from pjt03.discovery.primary import _rss
from pjt03.discovery.publishers import RESEARCH_POSTS, publication_key
from pjt03.discovery.types import Invalid

from . import media_feed

ROUTE = "official_rss"


def eligible(rule):
    return media_feed.opted_in(rule) or (
        rule.get("discover_from_feed") is True
        and not any(
            rule.get(k)
            for k in ("unversioned", "page", "source_kind", "report_headlines", "hub_card")
        )
        and rule["feed"] != FEED
        and rule["feed"] not in RESEARCH_POSTS
    )


def reference(key, day, url, *, route=ROUTE):
    return (route, digest(encoded([key, day.isoformat(), url])))


def additions(key, rule, body, day, now, items, scopes, prior, *, records=None):
    """Never synthesize a search citation or bypass an unresolved cross-route hit."""
    if not eligible(rule):
        raise Hold("PERMISSION_DENIED")
    urls = {publication_key(i["url"]).rstrip("/") for i in items if i.get("url")}
    urls.update(url.rstrip("/") for url in prior)
    report = media_feed.opted_in(rule)
    if records is None:
        records = (
            media_feed.rows(rule, body, day, now) if report else _releases(rule, body, day, now)
        )
    route = media_feed.ROUTE if report else ROUTE
    for release in records:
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
            _, _, facts = _rss(body, url, report=report)
        except ValueError, Invalid, OverflowError:
            continue
        if not any(f.strip() for f in facts):
            continue
        ref = reference(key, day, url, route=route)
        ident = token(ref)
        item = dict(
            id=ident,
            routes=[route],
            title=release["change"],
            url=url,
            reviewable=False,
            verified=False,
            reason="EVIDENCE_REQUIRED",
            attribution=rule.get("source_name", rule["issuer"]),
        )
        yield dict(ids=[ident], **release), item, list(ref)


def verify(runs, approval, binding):
    """Check the same atomic board receipt and approval before each use of its evidence."""
    from .discovery import BOARD

    key = approval.rule_id
    rule = binding.get("feed_rules", {}).get(key, {})
    a = approval.primary.announcement
    report = media_feed.opted_in(rule)
    ref = reference(key, runs.day, a.official, route=media_feed.ROUTE if report else ROUTE)
    ident = token(ref)
    board = runs.store.get(BOARD, runs.day.isoformat())
    receipt = (
        board.get("media_attempts", {}).get(key, {}) if report else board.get("feed_attempt", {})
    )
    if (
        binding.get("purpose") != "early"
        or not eligible(rule)
        or approval.primary.kind != "rss"
        or approval.primary.source.feed_url != rule["feed"]
        or (a.issuer, a.product) not in media_feed.targets(rule)
        or approval.primary.source.source_id != rule.get("source_kind", "official")
        or a.publisher != rule.get("source_name")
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
