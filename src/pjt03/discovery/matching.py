"""Join candidate links to one scoped, publisher-controlled RSS release."""

import re
from collections import Counter
from datetime import timedelta
from email.utils import parsedate_to_datetime
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from pjt03.common.clock import millis
from pjt03.daily.desk import MAX_AGE, minute

from .primary import _field
from .types import Invalid

VERSION = r"[0-9]{1,4}(?:\.[0-9]{1,4}){0,3}"


def _inside(rule, url):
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


def eligible(rule, item):
    if not item["reviewable"] or item["verified"] or not item["url"]:
        return False
    if item["routes"] == ["hf_hub"]:
        return bool(rule["hub_org"] and re.fullmatch(re.escape(_hub(rule)) + VERSION, item["url"]))
    return item["routes"] in (["durability"], ["web_search"]) and _inside(rule, item["url"])


def _ambiguity_key(version):
    # Never widen the actual match. Treat alternate spellings as a reason to hold.
    return re.sub(r"(?:\.0)+$", "", version)


def matches(rule, items, data, day, now):
    try:
        root = ElementTree.fromstring(data, forbid_dtd=True)
    except (ParseError, DefusedXmlException, LookupError, ValueError) as exc:
        raise Invalid() from exc
    if root.tag != "rss" or root.get("version") != "2.0" or len(root.findall("channel")) != 1:
        raise Invalid()
    entries = root.findall("channel/item")
    links = Counter(row.findtext("link", "").strip() for row in entries)
    title_pattern = re.compile(
        r"(?:Introducing |Announcing )?" + re.escape(rule["product"]) + r" (" + VERSION + r")"
    )
    releases = []
    versions = Counter()
    for row in entries:
        try:
            url = _field(row, "link")
            if not _inside(rule, url):
                continue
            title = " ".join(_field(row, "title").split())
            match = title_pattern.fullmatch(title)
            if not match:
                continue
            version = match[1]
            versions[_ambiguity_key(version)] += 1
            at = parsedate_to_datetime(_field(row, "pubDate"))
            stamp = millis(at)
        except ValueError, TypeError, OverflowError, IndexError:
            continue
        if (
            links[url] != 1
            or stamp > millis(now)
            or not day - timedelta(days=4) <= at.date() <= day
            or not 0 <= millis(minute(day, 7)) - stamp <= MAX_AGE
        ):
            continue
        ids = [
            item["id"]
            for item in items
            if eligible(rule, item)
            and item["url"] == (_hub(rule) + version if item["routes"] == ["hf_hub"] else url)
        ]
        if 1 <= len(ids) <= 5:
            releases.append(
                dict(
                    ids=ids, official=url, date=at.date().isoformat(), release=version, change=title
                )
            )
    return [r for r in releases if versions[_ambiguity_key(r["release"])] == 1]
