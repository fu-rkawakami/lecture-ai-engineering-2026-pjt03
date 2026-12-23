"""Offline shape and freshness check. No client, credentials, raw text or grant output."""

import argparse
import json
import re
import sys
from datetime import date
from html.parser import HTMLParser
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException

from pjt03.common.clock import millis
from pjt03.daily.desk import minute
from pjt03.daily.early import intake_age
from pjt03.discovery import cloud_notes
from pjt03.discovery.cloud_notes import ATOM as ATOM
from pjt03.discovery.cloud_notes import FEED as FEED
from pjt03.discovery.cloud_notes import IDENTITY as IDENTITY
from pjt03.discovery.cloud_notes import LIMIT, PAGE

_DROP = frozenset(
    "script style table pre noscript template iframe svg object embed form nav aside footer".split()
)
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_HEADINGS = frozenset(("h1", "h2", "h3"))
_WS = re.compile(r"\s+")
_HIDE = re.compile(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.I)


def _hidden(attrs: list[tuple[str, str | None]]) -> bool:
    return any(
        k == "hidden"
        or (k == "aria-hidden" and (v or "").strip().lower() == "true")
        or (k == "style" and bool(v and _HIDE.search(v)))
        for k, v in attrs
    )


class _SectionParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[tuple[str, str]] = []
        self._skip: list[str] = []
        self._title: str | None = None
        self._mode = ""
        self._buf: list[str] = []
        self._paras: list[str] = []

    def _flush_buf(self) -> None:
        text = _WS.sub(" ", "".join(self._buf)).strip()
        if self._mode == "h3":
            self._title = text or None
        elif self._mode == "p" and text:
            self._paras.append(text)
        self._mode, self._buf = "", []

    def _flush_section(self) -> None:
        self._flush_buf()
        if self._title and self._paras:
            self.items.append((self._title, "\n".join(self._paras)))
        self._title, self._paras = None, []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip:
            if tag == self._skip[-1] and tag not in _VOID:
                self._skip.append(tag)
            return
        if tag in _HEADINGS:
            self._flush_section()
        if tag in _DROP or _hidden(attrs):
            if tag not in _VOID:
                self._skip.append(tag)
            return
        if tag == "h3":
            self._mode = "h3"
        elif tag == "p":
            self._flush_buf()
            if self._title is not None:
                self._mode = "p"
        elif tag == "br" and self._mode:
            self._buf.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if self._skip:
            if tag == self._skip[-1]:
                self._skip.pop()
        elif tag == self._mode:
            self._flush_buf()

    def handle_data(self, data: str) -> None:
        if not self._skip and self._mode:
            self._buf.append(data)


def sections(html: str) -> list[tuple[str, str]]:
    parser = _SectionParser()
    parser.feed(html)
    parser.close()
    parser._flush_section()
    return parser.items


def inspect(data: bytes, day: date):
    groups = cloud_notes.entries(data)
    recent = []
    at = millis(minute(day, 7))
    for local, anchor, html in groups:
        if not 0 <= at - millis(local) <= intake_age(day):
            continue
        entries = sections(html)
        count = sum(kind in {"Feature", "Announcement"} for kind, _ in entries)
        recent.append(dict(day=local.date().isoformat(), sections=count, url=PAGE + anchor))
    return dict(
        entries=len(groups), recent=recent, eligible_sections=sum(r["sections"] for r in recent)
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", type=date.fromisoformat, required=True)
    day = parser.parse_args().day
    try:
        result = inspect(sys.stdin.buffer.read(LIMIT + 1), day)
    except ParseError, DefusedXmlException, ValueError, OverflowError, LookupError:
        print('{"error":"INVALID_FEED"}')
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
