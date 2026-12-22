"""Publisher navigation from this edition. No fetch permission, evidence or deduplication."""

import re
from collections import defaultdict
from datetime import date

from .publishers import REFERENCE_PAGES, claude_page, other_providers_model, recognized_issuer
from .suggestions import cited, linkable
from .types import Hit

_LABS = {"Mistral AI": "Mistral", "Zhipu (Z.ai)": "Z.ai", "Alibaba (Qwen)": "Qwen"}


def collision_names(issuer: str) -> set[str]:
    """Aliases can block an incomplete group, never authorize a source."""
    extra = {
        "Google": {"Google DeepMind", "DeepMind", "Google AI", "Google Research"},
        "Meta": {"Meta AI", "Facebook AI"},
    }
    return {issuer, *(lab for lab, name in _LABS.items() if name == issuer)} | extra.get(
        issuer, set()
    )


def official_hit(hit: Hit) -> str:
    """Require a primary citation to the declared publisher's announcement directory."""
    if hit.route != "durability" or hit.kind != "primary" or not hit.day:
        return ""
    try:
        if date.fromisoformat(hit.day).isoformat() != hit.day:
            return ""
    except TypeError, ValueError:
        return ""
    if hit.signal == "Anthropic" and hit.title and claude_page(hit.url, hit.title):
        return "Anthropic"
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


def _versioned(model):
    return bool(re.search(r"(?:^| )v?[0-9]+(?:\.[0-9]+)*(?: |$)", model))


def _web_model(hit):
    """Only an annotated link with an unambiguous release title can identify a Hub model."""
    if not cited(hit) or hit.url.startswith("https://huggingface.co/"):
        return None
    issuer = recognized_issuer(hit.url)
    title, sep, brand = hit.title.partition("|")
    brand = brand.strip()
    if not issuer or (sep and _LABS.get(brand, brand) != issuer):
        return None
    title = re.sub(r"^(?:Introducing|Announcing) +", "", title.strip(), flags=re.I | re.ASCII)
    if not title.isascii() or other_providers_model(
        dict(url=hit.url, routes=[hit.route], title=title)
    ):
        return None
    return issuer, _name(title)


def direct_links(hits, *, visible=None):
    """Resolve exact catalog matches, then one unique publisher URL across both feeds."""
    # Hidden or already handled links can veto a false unique match, but are
    # never offered to an operator. Preserve the actual cited URL for display.
    destinations = defaultdict(set)
    choices = defaultdict(list)
    models = {}
    for hit in hits:
        display = visible is None or hit in visible
        if hit.route == "web_search":
            key = _web_model(hit)
        elif hit.route == "durability" and hit.title.isascii():
            key = (issuer, _name(hit.title)) if (issuer := official_hit(hit)) else None
        elif (
            hit.route == "hf_hub"
            and display
            and hit.title.isascii()
            and hit.title == hit.external_id
            and hit.url == "https://huggingface.co/" + hit.title
            and (issuer := recognized_issuer(hit.url))
            and not other_providers_model(dict(url=hit.url, routes=[hit.route], title=hit.title))
        ):
            models[hit.url] = issuer, hit.title
            continue
        else:
            continue
        if key and linkable(hit.url):
            destinations[key].add(hit.url.rstrip("/"))
            if display:
                choices[key].append((hit.route != "web_search", hit.url, hit.route))

    result = {}
    for url, (issuer, repo) in models.items():
        if page := REFERENCE_PAGES.get(repo):
            result[url] = page, "catalog"
            continue
        model = _name(repo.partition("/")[2])
        key = issuer, model
        if _versioned(model) and len(destinations[key]) == 1 and choices[key]:
            _, page, source = min(choices[key])
            result[url] = page, source
    return result
