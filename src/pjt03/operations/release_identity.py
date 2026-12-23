"""Comparison keys only. Neither evidence nor authorization is transferable."""

import re

from pjt03.common.config import digest, encoded
from pjt03.discovery.cloud_notes import PAGE
from pjt03.discovery.publishers import RESEARCH_POSTS, publication_key, recognized_issuer
from pjt03.discovery.report_title import VERSION


def _declaration(request):
    values = [request.get(k) for k in ("issuer", "product", "release", "date", "change")]
    return values if all(isinstance(v, str) and v.strip() for v in values) else None


def announcement_key(request):
    """Compare complete declarations, never a product name or loose version."""
    values = _declaration(request)
    return digest(encoded(["release-v1", *values])) if values else None


def coverage_key(request, *, report=None):
    """A numeric release can have a different headline and date in each outlet.

    A media report only supports a hold for possible overlap. It cannot prove
    two official updates are the same, or identify a versionless release.
    """
    if not request.get("draft") or not _declaration(request):
        return None
    version = request["release"]
    if not re.fullmatch(VERSION, version):
        return None
    if report is None:
        report = request.get("source_kind") == "report"
    issuer, product = (" ".join(request[k].split()).casefold() for k in ("issuer", "product"))
    # Match the feed's ambiguity check. Preserve 1.01 versus 1.1.
    version = re.sub(r"(?:\.0)+$", "", version)
    return digest(encoded(["release-coverage-v1", report, issuer, product, version]))


def covered(request, prior, requests=()):
    url = publication_key(request["official"])
    # Evidence-only checks may compare two pages for one announcement.
    # Only block duplicate generation. URL restrictions always apply.
    key = announcement_key(request) if request.get("draft") else None
    # Two official updates still need the full declaration. If either
    # source is a report, compare the release even across publication days.
    comparisons = set()
    if key and (media := coverage_key(request, report=True)):
        comparisons.add(media)
        if request.get("source_kind") == "report":
            comparisons.add(coverage_key(request, report=False))
    return (
        url in prior
        or not comparisons.isdisjoint(prior)
        or (key and key in prior)
        or any(
            publication_key(r["official"]) == url
            or (key and r.get("draft") and announcement_key(r) == key)
            or (comparisons and coverage_key(r) in comparisons)
            for r in requests
        )
    )


def add_aliases(prior):
    # Only exact, reviewed pairs. REFERENCE_PAGES contains weaker hints.
    for page, post in RESEARCH_POSTS.items():
        if page in prior or post.model in prior:
            prior.update((page, post.model))


def note_id(product, release, day):
    """Existing Google Cloud IDs include the full product and availability stage."""
    return digest(encoded([PAGE, day, f"{product} ({release})"]))


def mark_overlap(items, batch, store, grant):
    """A dated model listing cannot establish which stage or service was launched.
    Keep it for manual review without silently re-creating a rejected draft.
    """
    hints = [
        h
        for r in batch.results
        if r.route == "durability"
        for h in r.items
        if h.day
        and h.kind == "primary"
        and h.signal == "Google"
        and h.title.startswith("Gemini ")
        and recognized_issuer(h.url) == "Google"
    ]
    if not hints:
        return
    notes = {
        r["sk"]
        for r in store.query("NEWS", "")
        if r.get("grant") == grant and "release" in r and r["item"]["url"] == PAGE
    }
    urls = {
        h.url
        for h in hints
        if any(note_id(h.title, stage, h.day) in notes for stage in ("GA", "Preview"))
    }
    for item in items:
        if item["url"] in urls and not item["verified"] and item["reason"] == "EVIDENCE_REQUIRED":
            item["reason"] = "REVIEW_OVERLAP"
