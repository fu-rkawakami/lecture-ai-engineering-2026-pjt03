"""Read-only coverage check. No grants, storage, model calls or delivery."""

import re
from html.parser import HTMLParser

from .cloud_notes import _entries
from .primary import safe_get

PAGES = {
    "bigquery": "https://docs.cloud.google.com/bigquery/docs/release-notes",
}
TERM = re.compile(r"\b(?:gemini|vertex\s+ai|generative\s+ai)\b|\bAI\.[A-Z_]+", re.I)


class _Visible(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def probe(product, get=safe_get):
    """Count dated sections, not announcements. Never follow embedded links."""
    page = PAGES[product]
    name = product + "-release-notes"
    feed = f"https://docs.cloud.google.com/feeds/{name}.xml"
    groups = _entries(get(feed, (feed,), kind="rss"), "tag:google.com,2016:" + name, feed, page)
    hits = []
    for when, anchor, html in groups:
        parser = _Visible()
        parser.feed(html)
        parser.close()
        if TERM.search(" ".join(parser.parts)):
            hits.append({"day": when.date().isoformat(), "url": page + anchor})
    return {
        "days": len(groups),
        "latest": max(t for t, _, _ in groups).date().isoformat(),
        "matches": sorted(hits, key=lambda h: h["day"], reverse=True),
    }
