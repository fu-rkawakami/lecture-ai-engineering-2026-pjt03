"""Operator hints only. Never grant access, register sources or join evidence here."""

import re
from collections import defaultdict
from urllib.parse import urlsplit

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
    ]
    hubs = [i for i in choices if i["routes"] == ["hf_hub"]]
    pairs = defaultdict(list)
    for web in choices:
        if web["routes"] == ["web_search"]:
            for hub in hubs:
                if _matches(hub["title"], web["title"]):
                    pairs[web["id"]].append(hub["id"])
                    pairs[hub["id"]].append(web["id"])

    def key(item):
        k = item["id"]
        if len(pairs[k]) == 1 and len(pairs[pairs[k][0]]) == 1:
            return 0, "", min(k, pairs[k][0])
        return (1 if _versioned(item["title"].split("/")[-1]) else 2, item["routes"][0], k)

    ranks = {group: n for n, group in enumerate(sorted({key(i) for i in choices})[:3], 1)}
    selected = {i["id"]: ranks[key(i)] for i in choices if key(i) in ranks}
    # Preserve upstream ordering for all remaining items (Hub rank, papers, approvals).
    ordered = sorted(
        items, key=lambda i: (selected.get(i["id"], 4), i["id"] if i["id"] in selected else "")
    )
    return [
        dict(i, priority=selected[i["id"]]) if i["id"] in selected else dict(i) for i in ordered
    ]
