"""Operator hints only. Never grant access, register sources or join evidence here."""

import re
from collections import defaultdict
from urllib.parse import urlsplit

from .publishers import (
    known_hub_hint,
    other_providers_model,
    publication_key,
    publisher_model,
    recognized_issuer,
)
from .types import Invalid, clean_url


def cited(hit):
    # The parser already checked both offsets against the original response.
    return bool(
        hit.route == "web_search"
        and hit.position
        and 0 <= hit.position[0] < hit.position[1]
        and hit.external_id == hit.url
        and linkable(hit.url)
    )


def linkable(url):
    try:
        return bool(clean_url(url)) and not urlsplit(url).hostname.endswith(".lan")
    except Invalid:
        return False


def _words(text):
    return tuple(re.findall(r"[a-z0-9]+(?:\.[0-9]+)*", text.lower()))


def _versioned(text):
    return any(re.fullmatch(r"v?\d+(?:\.\d+)*", word) for word in _words(text))


def _matches(hub, web):
    # A conservative display hint. Require a standalone issuer and the whole
    # versioned model name. "2.1" must not swallow "2.10" or "-GGUF".
    org, sep, model = hub.partition("/")
    if not sep or not org or not _versioned(model):
        return False
    title = web.lower()
    if not re.search(r"(?<![\w.-])" + re.escape(org.lower()) + r"(?![\w.-])", title):
        return False
    name = r"[-_ ]".join(map(re.escape, re.split("[-_ ]", model.lower())))
    return bool(re.search(r"(?<![\w.-])" + name + r"(?![\w.-])", title))


def _announcement(item):
    """A hint for review, never evidence of ownership or a release date."""
    if item["routes"] != ["web_search"] or item.get("cited") is not True:
        return False
    if not linkable(item["url"]):
        return False
    url = urlsplit(item["url"])
    host = url.hostname.lower().split(".")
    parts = url.path.strip("/").lower().split("/")
    if set(host + parts) & {"community", "forum", "forums", "podcast", "podcasts", "discuss"}:
        return False
    if (
        len(parts) < 2
        or not set(parts[:-1]) & {"blog", "news", "index", "announcements", "releases"}
        or parts[-1] in {"latest", "index", "archive", "releases", "news", "blog", "release-notes"}
    ):
        return False
    # A publisher mentioned in an unrelated site's title isn't a match.
    # This is a ranking signal, not domain verification or a fetch allowlist.
    title, _, publisher = item["title"].partition("|")
    title = title.strip()
    issuer = re.match(r"^(.+?)\s+(?:launches|announces|releases)\s+\S", title, re.I)
    japanese = re.match(r"^([^、が]+)[、が].+を(?:発表|リリース|公開|提供開始)", title)
    if issuer or japanese:
        publisher = (issuer or japanese)[1]
    elif not re.match(r"^(?:introducing|announcing)\s+\S", title, re.I):
        return False
    if re.search(
        r"\b(?:funding|fundraising|earnings|acquisition|podcast)\b|資金調達|決算", title, re.I
    ):
        return False
    brand = re.sub(r"[\s-]", "", publisher.casefold())
    return bool(brand and brand in (label.replace("-", "") for label in host[:-1]))


def _representatives(choices):
    """Pair one cited translation per announcement, retaining all original rows."""
    grouped = defaultdict(list)
    for item in choices:
        url = item.get("url")
        if (
            item["routes"] == ["web_search"]
            and recognized_issuer(url) == "OpenAI"
            and url.startswith("https://openai.com/")
        ):
            grouped[publication_key(url)].append(item)

    def preference(item):
        url = item["url"]
        locale = 0 if "/ja-JP/" in url else 2 if "/zh-Hans-CN/" in url else 1
        return item.get("cited") is not True, locale, item["id"]

    suppressed = set()
    for group in grouped.values():
        preferred = min(group, key=preference)
        suppressed.update(i["id"] for i in group if i is not preferred)
    return [i for i in choices if i["id"] not in suppressed]


def prioritize(items, excluded):
    """Rank at most three suggestions; keep every original id selectable."""
    choices = [
        i
        for i in items
        if i["routes"] in (["hf_hub"], ["web_search"])
        and i["id"] not in excluded
        and i["reviewable"]
        and not i["verified"]
        and i["reason"] == "EVIDENCE_REQUIRED"
        and not other_providers_model(i)
    ]
    choices = _representatives(choices)
    hubs = [i for i in choices if i["routes"] == ["hf_hub"]]
    # When the publisher is present, don't spend another priority slot on a
    # re-upload or fine-tune. Leave all IDs available for individual review.
    bases = [i["title"].casefold().split("/", 1) for i in hubs if known_hub_hint(i)]

    def variant(item):
        org, _, name = item["title"].casefold().partition("/")
        return not known_hub_hint(item) and any(
            org != publisher and (name == base or name.startswith((base + "-", base + "_")))
            for publisher, base in bases
        )

    pairs = defaultdict(list)
    for web in choices:
        if web["routes"] == ["web_search"]:
            for hub in hubs:
                if hub.get("publisher_source"):
                    same = (
                        web.get("cited") is True
                        and web["url"].rstrip("/") == hub["publisher_reference"].rstrip("/")
                        and recognized_issuer(web["url"]) == hub.get("publisher_hint")
                    )
                else:
                    same = _matches(hub["title"], web["title"])
                if same and not variant(hub):
                    pairs[web["id"]].append(hub["id"])
                    pairs[hub["id"]].append(web["id"])

    def key(item):
        k = item["id"]
        if len(pairs[k]) == 1 and len(pairs[pairs[k][0]]) == 1:
            return 0, "", min(k, pairs[k][0])
        if publisher_model(item):
            return 1, "0", k
        if (
            item["routes"] == ["web_search"]
            and item.get("cited") is True
            and not re.search(
                r"\b(?:funding|fundraising|earnings|acquisition|podcast)\b|資金調達|決算",
                item["title"],
                re.I,
            )
            and recognized_issuer(item["url"])
            and _versioned(item["title"])
        ):
            return 1, "1", k
        if known_hub_hint(item):
            return 1, "2", k
        if _announcement(item):
            return 2, "", k
        return (3 if _versioned(item["title"].split("/")[-1]) else 4, item["routes"][0], k)

    groups = defaultdict(list)
    for item in choices:
        groups[key(item)].append(item)
    selected = {}
    seen_models = set()
    rank = 0
    for group in sorted(groups):
        members = groups[group]
        # Suppress only a repeated suggestion, not the source or its separate ID.
        if any(variant(i) for i in members if i["routes"] == ["hf_hub"]):
            continue
        models = {
            i["title"].split("/", 1)[1].casefold()
            for i in members
            if i["routes"] == ["hf_hub"] and "/" in i["title"]
        }
        if len(members) == 1 and models & seen_models:
            continue
        seen_models.update(models)
        rank += 1
        selected.update({i["id"]: rank for i in members})
        if rank == 3:
            break
    # Preserve upstream ordering for all remaining items (Hub rank, papers, approvals).
    ordered = sorted(
        items, key=lambda i: (selected.get(i["id"], 4), i["id"] if i["id"] in selected else "")
    )
    return [
        dict(i, priority=selected[i["id"]]) if i["id"] in selected else dict(i) for i in ordered
    ]
