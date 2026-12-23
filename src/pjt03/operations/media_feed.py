"""Opt-in discovery in a reviewed outlet's RSS. Never follow article links."""

import re
from collections import Counter

from pjt03.common.config import Hold
from pjt03.discovery.matching import _releases, eligible
from pjt03.discovery.primary import _rss
from pjt03.discovery.report_title import report_version
from pjt03.discovery.types import Invalid

ROUTE = "report_rss"
# The operator must also vet the outlet. This is a negative screen, not proof.
_UNCONFIRMED = re.compile(
    r"\b(rumou?rs?|rumou?red|reportedly|unconfirmed|unverified|allegedly|anonymous|"
    r"unnamed|sources? (say|said)|leaks?|leaked|last (week|month|year)|previously|"
    r"repost(ed)?|reprinted|sponsored|advertorial)\b|"
    r"匿名|未確認|未確定|噂|うわさ|リーク|関係者によると|関係者によれば|転載|広告記事|先月|先週|昨年|振り返",
    re.I,
)


def opted_in(rule):
    return (
        rule.get("discover_from_feed") is True
        and rule.get("source_kind") == "report"
        and rule.get("report_headlines") is True
        and rule.get("outlet_reviewed") is True
        and not any(rule.get(k) for k in ("unversioned", "page", "hub_org", "hub_card"))
    )


def targets(rule):
    yield rule["issuer"], rule["product"]
    for item in rule.get("additional_products", []):
        yield item["issuer"], item["product"]


def validate(rule):
    if not opted_in(rule):
        raise Hold("INVALID_PERMISSION")
    extras = rule.get("additional_products", [])
    if (
        type(extras) is not list
        or len(extras) > 17
        or any(type(pair) is not dict or set(pair) != {"issuer", "product"} for pair in extras)
    ):
        raise Hold("INVALID_PERMISSION")
    seen = set()
    for issuer, product in targets(rule):
        if (
            type(issuer) is not str
            or not issuer.isprintable()
            or not issuer.strip()
            or issuer != issuer.strip()
            or len(issuer) > 120
            or type(product) is not str
            or len(product) > 60
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*(?: [A-Za-z0-9][A-Za-z0-9-]*)*", product)
        ):
            raise Hold("INVALID_PERMISSION")
        key = (issuer.casefold(), product.casefold())
        if key in seen:
            raise Hold("INVALID_PERMISSION")
        seen.add(key)


def rows(rule, body, day, now):
    """One response, explicitly named pairs. Products alone cannot identify the vendor."""
    validate(rule)
    offers = []
    for issuer, product in targets(rule):
        scoped = dict(rule, issuer=issuer, product=product)
        for row in _releases(scoped, body, day, now):
            title = row["change"].removesuffix(" | " + rule["source_name"])
            if report_version(title, issuer, product) != row["release"]:
                continue
            try:
                _, _, facts = _rss(body, row["official"], report=True)
            except ValueError, Invalid, OverflowError:
                continue
            if not any(f.strip() for f in facts) or _UNCONFIRMED.search(" ".join(facts)):
                continue
            offers.append(dict(row, issuer=issuer, product=product))
    counts = Counter(r["official"] for r in offers)
    return [r for r in offers if counts[r["official"]] == 1]


def linked(rule, items, records):
    """Reuse an existing discovery reference for an exact link, without another GET."""
    for row in records:
        ids = [i["id"] for i in items if eligible(rule, i) and i["url"] == row["official"]]
        if 1 <= len(ids) <= 5:
            yield dict(row, ids=ids)
