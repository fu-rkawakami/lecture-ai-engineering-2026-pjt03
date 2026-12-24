"""One-shot link inventory for Japanese media. No article requests, AI or daily writes."""

import argparse
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.request import HTTPRedirectHandler, Request, build_opener

from defusedxml.ElementTree import fromstring

FEEDS = {
    "codezine": "https://codezine.jp/rss/new/20/index.xml",
    "publickey": "https://www.publickey1.jp/atom.xml",
}
_PATTERNS = {
    "codezine": re.compile(r"https://codezine\.jp/article/detail/[0-9]{1,10}"),
    "publickey": re.compile(
        r"https://www\.publickey1\.jp/blog/[0-9]{2}/[a-zA-Z0-9_-]{1,180}\.html"
    ),
}
_ATOM = "{http://www.w3.org/2005/Atom}"
_LIMIT = 1024 * 1024


def _one(values):
    if len(values) != 1 or values[0] is None or values[0] == "":
        raise ValueError("missing or ambiguous field")
    return values[0]


def parse(source: str, data: bytes) -> dict[str, datetime]:
    """Return only validated permalink -> UTC publication time. No inference of launch dates."""
    if source not in FEEDS or len(data) > _LIMIT:
        raise ValueError("unsupported feed")
    root = fromstring(data, forbid_dtd=True)
    atom = source == "publickey"
    if root.tag != (_ATOM + "feed" if atom else "rss"):
        raise ValueError("unexpected feed type")
    entries = (
        root.findall(_ATOM + "entry") if atom else _one(root.findall("channel")).findall("item")
    )
    links = {}
    for entry in entries:
        if atom:
            url = _one(
                [
                    x.get("href")
                    for x in entry.findall(_ATOM + "link")
                    if x.get("rel", "alternate") == "alternate"
                ]
            )
            stamp = datetime.fromisoformat(
                _one([x.text for x in entry.findall(_ATOM + "published")])
            )
        else:
            url = _one([x.text for x in entry.findall("link")])
            stamp = parsedate_to_datetime(_one([x.text for x in entry.findall("pubDate")]))
        if not stamp.tzinfo or not _PATTERNS[source].fullmatch(url):
            raise ValueError("invalid reference")
        if url in links and links[url] != stamp:
            raise ValueError("conflicting publication times")
        links[url] = stamp.astimezone(UTC)
    return links


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("unexpected redirect")


def fetch(source):
    url = FEEDS[source]
    with build_opener(_NoRedirect).open(Request(url), timeout=10) as response:
        if response.status != 200 or response.url != url:
            raise ValueError("unexpected response")
        return parse(source, response.read(_LIMIT + 1))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=FEEDS)
    args = parser.parse_args()
    for url, published in fetch(args.source).items():
        print(published.isoformat(), url)
