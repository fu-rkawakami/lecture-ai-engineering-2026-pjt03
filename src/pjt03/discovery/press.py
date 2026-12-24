"""URL and publication metadata only. No article fetching, writes or editorial grants."""

import re
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

from defusedxml.ElementTree import fromstring

from pjt03.collection.feed import MAX_RSS_BYTES
from pjt03.common.clock import JST
from pjt03.discovery.primary import safe_get
from pjt03.discovery.types import Invalid

SOURCES = {
    "openai": "https://openai.com/news/rss.xml",
    "anthropic": "https://www.anthropic.com/news",
    "deepmind": "https://deepmind.google/blog/rss.xml",
    "github": "https://blog.github.com/changelog/feed/",
    "codezine": "https://codezine.jp/rss/new/20/index.xml",
    "publickey": "https://www.publickey1.jp/atom.xml",
}
_PATHS = {
    "openai": r"https://openai\.com/index/[a-zA-Z0-9_-]{1,250}/?",
    "anthropic": r"https://www\.anthropic\.com/news/[a-zA-Z0-9_-]{1,250}/?",
    "deepmind": r"https://deepmind\.google/blog/[a-zA-Z0-9_-]{1,250}/?",
    "github": r"https://blog\.github\.com/changelog/\d{4}-\d{2}-\d{2}-[a-zA-Z0-9_-]{1,250}/?",
    "codezine": r"https://codezine\.jp/article/detail/[0-9]{1,10}",
    "publickey": r"https://www\.publickey1\.jp/blog/[0-9]{2}/[a-zA-Z0-9_-]{1,180}\.html",
}
_ATOM = "{http://www.w3.org/2005/Atom}"


class _Newsroom(HTMLParser):
    """Bind each heading link to a date only inside the same article or list row."""

    def __init__(self):
        super().__init__()
        self.links = set()
        self.heading = None
        self.stack = []
        self.in_time = False
        self.dates = {}
        self.conflicts = set()

    def handle_starttag(self, tag, attrs):
        if tag in ("article", "li", "div", "tr"):
            self.stack.append((tag, [], []))
            if len(self.stack) > 128:
                raise Invalid()
        if tag == "a":
            refs = [v for k, v in attrs if k == "href"]
            href = refs[0] if len(refs) == 1 else None
            self.heading = None
            if href and href.startswith("/news/"):
                url = "https://www.anthropic.com" + href
                if re.fullmatch(_PATHS["anthropic"], url):
                    self.heading = url
        if tag in ("h1", "h2", "h3", "h4") and self.heading and self.stack:
            self.stack[-1][1].append(self.heading)
            self.links.add(self.heading)
        if tag == "time":
            self.in_time = True

    def handle_data(self, data):
        if self.in_time and self.stack and data.strip():
            try:
                d = datetime.strptime(data.strip(), "%b %d, %Y").date()
            except ValueError:
                d = None
            self.stack[-1][2].append(d)

    def handle_endtag(self, tag):
        if tag == "a":
            self.heading = None
        if tag == "time":
            self.in_time = False
        if not self.stack or self.stack[-1][0] != tag:
            return
        _, links, dates = self.stack.pop()
        if len(links) == len(dates) == 1 and dates[0]:
            url = links[0]
            if self.dates.setdefault(url, dates[0]) != dates[0]:
                self.conflicts.add(url)
        if self.stack:
            self.stack[-1][1].extend(links)
            self.stack[-1][2].extend(dates)


def _single(values):
    if len(values) != 1 or not values[0]:
        raise Invalid()
    return values[0]


def inventory(source: str, data: bytes, *, product_only=False):
    """Date-only values cannot be placed before an hourly cutoff."""
    if product_only and source != "openai":
        raise Invalid()
    if source not in SOURCES or len(data) > (
        1024 * 1024 if source in ("codezine", "publickey") else MAX_RSS_BYTES
    ):
        raise Invalid()
    if source == "anthropic":
        page = _Newsroom()
        page.feed(data.decode("utf-8"))
        page.close()
        if not page.links or page.conflicts:
            raise Invalid()
        return {url: page.dates[url] for url in sorted(page.dates)}, len(page.links)
    root = fromstring(data, forbid_dtd=True)
    atom = source == "publickey"
    if root.tag != (_ATOM + "feed" if atom else "rss"):
        raise Invalid()
    if atom:
        entries = root.findall(_ATOM + "entry")
    else:
        channels = root.findall("channel")
        if len(channels) != 1:
            raise Invalid()
        entries = channels[0].findall("item")
    links = {}
    excluded = set()
    for entry in entries:
        if atom:
            url = _single(
                [
                    x.get("href")
                    for x in entry.findall(_ATOM + "link")
                    if x.get("rel", "alternate") == "alternate"
                ]
            )
            stamp = datetime.fromisoformat(
                _single([x.text for x in entry.findall(_ATOM + "published")])
            )
        else:
            url = _single([x.text for x in entry.findall("link")])
            stamp = parsedate_to_datetime(_single([x.text for x in entry.findall("pubDate")]))
        if stamp.tzinfo is None:
            raise Invalid()
        if not re.fullmatch(_PATHS[source], url):
            if source == "openai":
                # The publisher also links to external sites. Never follow those links.
                continue
            raise Invalid()
        if source in ("openai", "deepmind", "github"):
            url = url.rstrip("/")
        if links.setdefault(url, stamp.astimezone(UTC)) != stamp:
            if source != "openai":
                raise Invalid()
            # Historical conflicts must not invalidate all later announcements.
            # Discard *every* occurrence including a third, matching entry.
            excluded.add(url)
        if product_only and [x.text for x in entry.findall("category")] not in (
            ["Product"],
            ["Release"],
        ):
            excluded.add(url)
    for url in excluded:
        del links[url]
    return links, len(entries)


def read(source, *, product_only=False):
    if product_only and source != "openai":
        raise Invalid()
    url = SOURCES[source]
    return inventory(
        source,
        safe_get(url, (url,), kind="page" if source == "anthropic" else "rss"),
        product_only=product_only,
    )


def counts(links, first: date, last: date):
    """First possible next-morning issue under the historical 18:03 JST simulation."""
    if first > last:
        raise Invalid()
    published, issues = Counter(), Counter()
    for stamp in links.values():
        precise = isinstance(stamp, datetime)
        if precise and stamp.tzinfo is None:
            raise Invalid()
        local = stamp.astimezone(JST) if precise else stamp
        day = local.date() if precise else local
        if first <= day <= last:
            published[day.isoformat()] += 1
            if precise:
                issue = day + timedelta(days=1 + int(local.time() > time(18, 3)))
                if issue <= last + timedelta(days=1):
                    issues[issue.isoformat()] += 1
    return dict(published=dict(sorted(published.items())), issues=dict(sorted(issues.items())))
