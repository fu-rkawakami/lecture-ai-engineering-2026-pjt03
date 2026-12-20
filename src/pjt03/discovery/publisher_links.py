"""Publisher navigation from this edition. No fetch permission, evidence or deduplication."""

import re
from collections import defaultdict
from datetime import date

from .publishers import REFERENCE_PAGES, other_providers_model, recognized_issuer
from .types import Hit

_LABS = {"Mistral AI": "Mistral", "Zhipu (Z.ai)": "Z.ai", "Alibaba (Qwen)": "Qwen"}


def official_hit(hit: Hit) -> str:
    """Require a primary citation to the declared publisher's announcement directory."""
    if hit.route != "durability" or hit.kind != "primary" or not hit.day:
        return ""
    try:
        if date.fromisoformat(hit.day).isoformat() != hit.day:
            return ""
    except TypeError, ValueError:
        return ""
    issuer = recognized_issuer(hit.url)
    if (
        not issuer
        or hit.url.startswith("https://huggingface.co/")
        or _LABS.get(hit.signal, hit.signal) != issuer
        or other_providers_model(dict(url=hit.url, routes=[hit.route], title=hit.title))
    ):
        return ""
    return issuer


def _name(text):
    # Preserve decimal points, token boundaries and the complete version suffix.
    return re.sub(r"[-_ ]+", " ", text).casefold()


def correlate(hits):
    by_name = defaultdict(set)
    pages = set()
    hubs = []
    for hit in hits:
        if issuer := official_hit(hit):
            if hit.title.isascii():
                by_name[issuer, _name(hit.title)].add(hit.url)
            pages.add((issuer, hit.url))
        elif hit.route == "hf_hub" and hit.url == "https://huggingface.co/" + hit.title:
            hubs.append(hit)

    result = {}
    for hit in hubs:
        issuer = recognized_issuer(hit.url)
        if not issuer or not hit.title.isascii():
            continue
        known = REFERENCE_PAGES.get(hit.title)
        if known:
            if (issuer, known) in pages:
                result[hit.url] = known
            continue
        model = _name(hit.title.partition("/")[2])
        if not re.search(r"(?:^| )v?[0-9]+(?:\.[0-9]+)*(?: |$)", model):
            continue
        matches = by_name.get((issuer, model), ())
        if len(matches) == 1:
            result[hit.url] = next(iter(matches))
    return result
