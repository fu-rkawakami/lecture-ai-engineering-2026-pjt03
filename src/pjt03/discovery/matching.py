"""Join candidate links to one scoped RSS release or an approved official page."""

import re
from collections import Counter
from email.utils import parsedate_to_datetime
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from pjt03.common.clock import millis
from pjt03.daily.desk import minute
from pjt03.daily.early import discovery_start, intake_age

from .hub_card import card_for, extract, validate_scope
from .primary import _field, _page
from .publishers import RESEARCH_POSTS, publication_key
from .report_title import VERSION, report_version
from .types import Invalid


def inside(rule, url):
    # Match the literal origin + directory boundary, without URL decoding.
    return bool(
        url
        and url.startswith(rule["prefix"])
        and re.fullmatch(
            r"(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*/?", url[len(rule["prefix"]) :]
        )
    )


def _hub(rule):
    return "https://huggingface.co/" + rule["hub_org"] + "/" + rule["product"] + "-"


def _translated_citation(rule, item):
    # A translated citation is a discovery hint. The evidence URL and the
    # fetch endpoint are still restricted to the exact approved RSS scope.
    return (
        item["routes"] == ["web_search"]
        and item.get("cited") is True
        and not rule.get("page")
        and rule["prefix"] == "https://openai.com/index/"
    )


def eligible(rule, item):
    if not item["reviewable"] or item["verified"] or not item["url"]:
        return False
    if rule.get("hub_card"):
        card = card_for(rule["feed"], rule["issuer"], rule["product"])
        return item["routes"] == ["hf_hub"] and card.identifies(item)
    if post := RESEARCH_POSTS.get(rule["feed"]):
        return post.scoped(rule) and item["routes"] == ["hf_hub"] and post.identifies(item)
    if item["routes"] == ["hf_hub"]:
        return bool(
            not rule.get("page")
            and not rule.get("unversioned")
            and rule["hub_org"]
            and re.fullmatch(re.escape(_hub(rule)) + VERSION, item["url"])
        )
    url = publication_key(item["url"]) if _translated_citation(rule, item) else item["url"]
    return (
        item["routes"] in (["durability"], ["web_search"])
        and inside(rule, url)
        and (not rule.get("page") or item["url"] == rule["feed"])
    )


def _matches_link(rule, item, post, url, release):
    if post:
        return post.identifies(item) and release == post.release and url == rule["feed"]
    if item["routes"] == ["hf_hub"]:
        return item["url"] == _hub(rule) + release
    if _translated_citation(rule, item):
        return publication_key(item["url"]) == publication_key(url)
    return item["url"] == url


def _entries(rule, data):
    if rule.get("page"):
        title, at, facts = _page(data, rule["feed"], rule["issuer"])
        if not any(f.strip() for f in facts):
            raise Invalid()
        yield rule["feed"], title, at, True
        return
    try:
        root = ElementTree.fromstring(data, forbid_dtd=True)
    except (ParseError, DefusedXmlException, LookupError, ValueError) as exc:
        raise Invalid() from exc
    if root.tag != "rss" or root.get("version") != "2.0" or len(root.findall("channel")) != 1:
        raise Invalid()
    entries = root.findall("channel/item")
    links = Counter(row.findtext("link", "").strip() for row in entries)
    for row in entries:
        try:
            url = _field(row, "link")
            title = _field(row, "title")
        except Invalid:
            continue
        try:
            at = parsedate_to_datetime(_field(row, "pubDate"))
        except ValueError, TypeError, OverflowError, IndexError:
            # A duplicate announcement with a malformed date still makes the match ambiguous.
            at = None
        yield url, title, at, links[url] == 1


def _releases(rule, data, day, now):
    """Check source entries only. These rows have no candidate IDs or publication rights."""
    unversioned = rule.get("unversioned", False)
    title_pattern = re.compile(
        r"(?:Introducing |Announcing )?"
        + re.escape(rule["product"])
        + ("" if unversioned else r"(?: |-(?=[0-9]{1,4}\.))(" + VERSION + r")")
    )
    releases = []
    versions = Counter()
    reports = (
        rule.get("report_headlines") is True
        and rule.get("source_kind") == "report"
        and not unversioned
        and not rule.get("page")
        and not rule.get("hub_org")
    )
    # A rejection may still be a conflicting report on the same version.
    mention = re.compile(
        rf"(?<![a-z0-9]){re.escape(rule['product'])}[ -]v?({VERSION})(?![0-9])",
        re.I | re.ASCII,
    )

    def ambiguity_key(release):
        # Treat every permitted spelling of a versionless launch as one announcement.
        return "" if unversioned else re.sub(r"(?:\.0)+$", "", release)

    for url, raw_title, at, unique in _entries(rule, data):
        if not inside(rule, url):
            continue
        title = " ".join(raw_title.split())
        # Only the registered publisher may appear as a site suffix. Preserve
        # the exact heading for approval and count both forms as the same release.
        post = RESEARCH_POSTS.get(rule["feed"])
        if url in RESEARCH_POSTS and (url != rule["feed"] or not post.scoped(rule)):
            continue
        label = (
            title.partition(": ")[0]
            if post
            else title.removesuffix(" | " + rule.get("source_name", rule["issuer"]))
        )
        match = title_pattern.fullmatch(label)
        if match:
            release = title if unversioned else match[1]
        elif reports:
            release = report_version(label, rule["issuer"], rule["product"])
            if not release or len(title) > 120:
                versions.update(ambiguity_key(v) for v in mention.findall(label))
                continue
        else:
            continue
        versions[ambiguity_key(release)] += 1
        if not unique or at is None:
            continue
        try:
            stamp = millis(at)
        except ValueError, OverflowError:
            continue
        if (
            stamp > millis(now)
            or not discovery_start(day, timezone_margin=True) <= at.date() <= day
            or not 0 <= millis(minute(day, 7)) - stamp <= intake_age(day)
        ):
            continue
        releases.append(
            dict(official=url, date=at.date().isoformat(), release=release, change=title)
        )
    return [r for r in releases if versions[ambiguity_key(r["release"])] == 1]


def matches(rule, items, data, day, now):
    if rule.get("hub_card"):
        card = validate_scope(rule)
        title, at, _ = extract(card, data, now)
        ids = [item["id"] for item in items if eligible(rule, item)]
        if (
            len(ids) != 1
            or at > now
            or not 0 <= millis(minute(day, 7)) - millis(at) <= intake_age(day)
        ):
            return []
        return [
            dict(
                ids=ids,
                official=card.model,
                date=at.date().isoformat(),
                release=card.release,
                change=title,
            )
        ]
    post = RESEARCH_POSTS.get(rule["feed"])
    linked = []
    for row in _releases(rule, data, day, now):
        ids = [
            item["id"]
            for item in items
            if eligible(rule, item)
            and _matches_link(rule, item, post, row["official"], row["release"])
        ]
        if 1 <= len(ids) <= 5:
            linked.append(dict(ids=ids, **row))
    return linked
