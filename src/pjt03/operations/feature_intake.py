"""Read-only recovery of web leads. No network fetch, inference, approval or write."""

import re
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone

from pjt03.common.clock import JST
from pjt03.common.config import digest, encoded
from pjt03.daily import early
from pjt03.discovery.publishers import publication_key, recognized_issuer
from pjt03.editorial.selection import Hold, fold

from . import discovery, products

# Editorial navigation only. Deliberately separate from the automatic publisher rules.
_REVIEW = {
    "https://www.shopify.com/news": "Shopify",
    "https://blog.github.com/changelog": "GitHub",
    "https://www.aboutamazon.com/news/retail": "Amazon",
    "https://news.cognizant.com": "Cognizant",
}


_LOCALIZED = re.compile(r"https://openai\.com/[a-z]{2}-[A-Z]{2}/index/([a-z0-9]+(?:-[a-z0-9]+)*)/?")
_CLAUDE = re.compile(
    r"https://www\.anthropic\.com/claude-(?:opus|sonnet|haiku)-[0-9]+-[0-9]+"
    r"(?:-and-(?:opus|sonnet|haiku)-[0-9]+-[0-9]+)?/?"
)


def _source(url):
    if _LOCALIZED.fullmatch(url):
        return "OpenAI"
    if _CLAUDE.fullmatch(url):
        return "Anthropic"
    prefix, _, slug = url.removesuffix("/").rpartition("/")
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", slug):
        if issuer := _REVIEW.get(prefix):
            return issuer
    return recognized_issuer(url)


def _key(url):
    if localized := _LOCALIZED.fullmatch(url):
        return "https://openai.com/index/" + localized[1]
    return publication_key(url).removesuffix("/")


def candidates(board, prior):
    """Surface unique publisher links, including leads not cited in the search answer."""
    items = board["view"]["items"]
    counts = Counter(_key(i["url"]) for i in items if i.get("url"))
    seen = {_key(u) for u in prior}
    pending = {key for req in board.get("requests", ()) for key in req["ids"]}
    return {
        i["url"]: (i["id"], _source(i["url"]))
        for i in items
        if i["routes"] == ["web_search"]
        and i.get("reviewable") is True
        and i.get("verified") is False
        and i["reason"] == "EVIDENCE_REQUIRED"
        and i["id"] not in pending
        and i.get("url")
        and counts[_key(i["url"])] == 1
        and _key(i["url"]) not in seen
        and _source(i["url"])
    }


def preview(store, clock, owner, day, articles):
    """Bind manually sourced drafts to one live board. Caller must separately check rights."""
    now = clock.now().astimezone(JST)
    permit, existing = products._verified(store, clock, owner)
    binding = store.get("SETUP", "READY")
    board = store.get(discovery.BOARD, day.isoformat())
    plan = binding.get("discovery_plan")
    if (
        not plan
        or not board
        or not owner
        or not 1 <= len(articles) <= 5
        or not date(2026, 12, 23) <= day <= early.LAST.date()
        or day != now.date() + timedelta(days=1)
        or binding.get("paused")
        or binding.get("revoked")
        or permit.grant != binding.get("grant")
        or not discovery._current(board, binding, plan, now)
    ):
        raise Hold("PERMISSION_CHANGED")
    records = existing["records"] if existing else {}
    names = {fold(r["item"]["name"]) for r in records.values()}
    links = candidates(board, discovery._prior_publications(store, permit))
    matches = {}
    for article in articles:
        products.validate(article, now.date())
        if len(article["sources"]) != 1:
            raise Hold("INVALID_SOURCE")
        issuer, url = next(iter(article["sources"].items()))
        if url not in links or links[url][1] != issuer:
            raise Hold("INVALID_SOURCE")
        # A date-only announcement can be as early as midnight in UTC+14.
        earliest = datetime.combine(
            date.fromisoformat(article["date"]), time.min, timezone(timedelta(hours=14))
        )
        if now - earliest >= timedelta(hours=72):
            raise Hold("WINDOW_CLOSED")
        ident = links[url][0]
        name = fold(article["name"])
        if not ident or name in names or ident in matches:
            raise Hold("DUPLICATE")
        matches[ident] = digest(encoded(article))
        names.add(name)
    permit.check(clock.now())
    return {"due": day.isoformat(), "total": len(board["view"]["items"]), "matches": matches}


def published(snapshot, visible_ids):
    """Count distinct exact article versions visible in the authenticated reader."""
    total = snapshot["total"]
    count = len(set(snapshot["matches"].values()).intersection(visible_ids))
    return dict(total=total, published=count, target_met=total > 0 and 10 * count >= total)
