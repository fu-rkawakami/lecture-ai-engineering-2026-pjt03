"""Pure extraction of a single reviewed official page. Never resolve links in its body."""

import re
from html.parser import HTMLParser

from pjt03.collection.feed import MAX_RSS_BYTES
from pjt03.common.config import Hold
from pjt03.discovery.bulletins import _UNSAFE
from pjt03.discovery.types import Invalid

_BODY = {
    "gcp": "devsite-article-body",
    "workers": "sl-markdown-content",
    "gateway": "sl-markdown-content",
    "kubernetes": "td-content",
}
_VOID = set("area base br col embed hr img input link meta param source track wbr".split())
_SKIP = set(
    "nav footer header script style template noscript iframe svg canvas video audio "
    "object pre form button dialog textarea select".split()
)
_BLOCK = set(
    "article aside section div h1 h2 h3 h4 h5 h6 p ul ol li br hr table tr dl dt dd blockquote".split()
)


class _Body(HTMLParser):
    def __init__(self, name, url):
        super().__init__()
        self.selector = _BODY.get(name)
        self.implied = set()
        self.nav = None
        self.name = name
        self.articles = 0
        self.article = []
        self.changelog = False
        self.inline = None
        self.contact = None
        self.url = url
        self.stack = []
        self.found = False
        self.parts = []
        self.lines = []

    def flush(self):
        text = " ".join("".join(self.parts).split())
        if text:
            self.lines.append(text)
        self.parts.clear()

    def handle_starttag(self, tag, attrs):
        self.contact = None
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag == "link" and "canonical" in (a.get("rel") or "").lower().split():
            if a.get("href") != self.url:
                raise Invalid()
        root = (
            self.name != "digital"
            and tag in ("article", "div", "main", "section")
            and (self.selector in classes or a.get("itemprop") == "articleBody")
        )
        if self.name == "digital" and self.stack and tag == "main":
            raise Invalid()
        if self.name == "digital" and not self.stack:
            root = self.start_outer(tag, a)
        if self.name in ("workers", "gateway") and tag == "article":
            self.articles += 1
        if not self.stack:
            if (
                self.name in ("workers", "gateway")
                and tag == "div"
                and {"docs-content", "nb-cl-prose"} <= set(classes)
            ):
                if self.article != ["article"]:
                    raise Invalid()
                root = self.changelog = True
            if (
                self.name in ("workers", "gateway")
                and not root
                and tag not in _VOID
                and (tag == "article" or self.article)
            ):
                self.article.append(tag)
            if not root:
                return
            if self.found:
                raise Invalid()
            self.found = True
        elif self.name == "gcp":
            if self.stack[-1][0] == "p" and tag in _BLOCK - {"br"}:
                self.handle_endtag("p")
                if tag != "p":
                    self.implied.add(len(self.stack))
            if self.stack[-1][0] == "li" and tag == "li":
                self.handle_endtag("li")
        skip = (
            tag in _SKIP
            or (
                self.name == "digital"
                and (
                    a.get("id") in ("snsShare", "feedbackForm")
                    or (tag == "a" and self.is_attachment(a))
                )
            )
            or "hidden" in a
            or a.get("aria-hidden") == "true"
            or a.get("role") in ("navigation", "contentinfo")
            or re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", a.get("style") or "", re.I)
            or {
                "toc",
                "breadcrumb",
                "td-page-meta",
                "td-byline",
                "td-post-date",
                "td-prev-next",
                "td-page-meta--lastmod",
                "td-page-meta__lastmod",
                "snsShare",
                "feedbackForm",
                "last-modified",
                "pagination",
                "pager",
                "post-nav",
                "page-nav",
                "highlight",
                "code-block",
                "devsite-feedback",
                "expressive-code",
            }.intersection(classes)
            or (self.stack and self.stack[-1][1])
        )
        if tag == "aside" and not skip:
            google_notice = (
                self.name == "gcp"
                and len(classes) == 1
                and classes[0] in {"beta", "special", "objective"}
            )
            if {"related", "related-links", "related-content"}.intersection(classes):
                skip = True
            elif not (
                google_notice
                or {
                    "note",
                    "caution",
                    "warning",
                    "important",
                    "tip",
                    "starlight-aside",
                }.intersection(classes)
                or a.get("role") in ("alert", "note")
            ):
                raise Invalid()
        if (
            self.name == "gcp"
            and tag == "a"
            and not skip
            and len(attrs) == 1
            and ("aside", False) in self.stack
            and re.fullmatch(r"mailto:[A-Za-z0-9._+-]+@google\.com", a.get("href") or "")
        ):
            self.contact = (a["href"].removeprefix("mailto:"), len(self.parts))
        if self.name == "kubernetes" and not skip:
            if tag == "ul" and {
                "list-unstyled",
                "d-flex",
                "justify-content-between",
                "pt-5",
            } <= set(classes):
                self.flush()
                self.nav = (len(self.stack), len(self.lines), False)
            if (
                self.nav
                and tag == "a"
                and (a.get("aria-label") or "").startswith(("Previous - ", "Next - "))
            ):
                self.nav = (*self.nav[:2], True)
        if not skip and tag == "code":
            if self.inline is not None:
                raise Invalid()
            self.inline = len(self.parts)
        if not skip and tag in _BLOCK:
            self.flush()
        if skip or tag in ("td", "th"):
            self.parts.append(" ")
        if tag not in _VOID:
            self.stack.append((tag, bool(skip)))

    def handle_endtag(self, tag):
        if tag == "a" and self.contact is not None:
            address, start = self.contact
            if self.parts[start:] == [address]:
                self.parts[start] = "[email address omitted]"
        self.contact = None
        if tag in _VOID:
            return
        if self.name == "digital" and not self.stack:
            self.end_outer(tag)
            return
        if not self.stack and self.article:
            if self.article[-1] != tag:
                raise Invalid()
            self.article.pop()
        elif self.stack:
            # Only optional end tags, never cross an unclosed container or hidden subtree.
            if self.name == "gcp":
                if tag == "p" and len(self.stack) in self.implied and self.stack[-1][0] != "p":
                    self.implied.remove(len(self.stack))
                    return
                if self.stack[-1][0] == "p" and tag in (
                    "div",
                    "aside",
                    "section",
                    "article",
                    "li",
                    "ul",
                    "ol",
                    "main",
                ):
                    self.handle_endtag("p")
                if self.stack[-1][0] == "li" and tag in ("ul", "ol"):
                    self.handle_endtag("li")
            self.implied.discard(len(self.stack))
            opened, skipped = self.stack.pop()
            if opened != tag:
                raise Invalid()
            if not skipped and tag == "code":
                value = "".join(self.parts[self.inline :])
                normalized = " ".join(value.split())
                if "\n" in value.strip() and re.search(
                    r"[;{}=]|^\s*(?:import|def|class|return|function)\s", value, re.M
                ):
                    self.parts[self.inline :] = [" "]
                elif len(normalized) > 160 or (
                    "\n" in value.strip() and not re.fullmatch(r"[\w. /%:()@+-]+", normalized)
                ):
                    raise Invalid()
                self.inline = None
            if not skipped and (tag in _BLOCK or not self.stack):
                self.flush()

            if tag == "ul" and self.nav and len(self.stack) == self.nav[0]:
                if self.nav[2]:
                    del self.lines[self.nav[1] :]
                self.nav = None

    def handle_data(self, data):
        if self.stack and not self.stack[-1][1]:
            self.parts.append(data)


_DIGITAL = re.compile(
    r"https://www\.digital\.go\.jp/(?:news|policies/genai)/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*/?"
)
_END = re.compile(
    r"(?:[0-9０-９]+[.．]\s*)?(?:参考資料|添付資料|関連資料|関連情報|問合せ先)\s*[:：]?"
)


_FILE = r"(?:pdf|docx?|xlsx?|xlsm|pptx?|zip|csv|tsv|txt|rtf|odt|ods|odp|json|xml)"
_DOWNLOAD = re.compile(rf"\.{_FILE}(?:[?#]|$)", re.I)
_FILE_LABEL = re.compile(
    rf"(?:\.{_FILE}|[（(【\[]\s*(?:{_FILE}|Word|Excel|PowerPoint)(?:形式)?)"
    r"[\s、,/:：／\d.）)】\]KMGiBバイト]*$|^添付(?:資料|ファイル)?\s*[:：]",
    re.I,
)
_SIZE = re.compile(r"[\d.,]+\s*(?:[KMG]?i?B|[KMG]?バイト)\s*[）)】\]]?$", re.I)


class _Digital(_Body):
    """Offline evaluation only. The caller reviews the exact article and excluded works."""

    def __init__(self, url, approval):
        if (
            not isinstance(approval, dict)
            or approval.get("url") != url
            or approval.get("pdl_1_0") is not True
            or approval.get("third_party_excluded") is not True
            or not isinstance(url, str)
            or not _DIGITAL.fullmatch(url)
        ):
            raise Invalid()
        super().__init__("digital", url)
        self.main = False
        self.outer = []
        self.level = None
        self.notice = False
        self.date = False
        self.finished = False
        self.attachment = False

    def is_attachment(self, attrs):
        if "download" in attrs or _DOWNLOAD.search(attrs.get("href") or ""):
            self.attachment = True
            return True
        return False

    def start_outer(self, tag, attrs):
        if tag == "main":
            if self.main:
                raise Invalid()
            self.main = True
        elif not self.outer:
            return False
        if tag == "h1":
            if self.level is not None:
                raise Invalid()
            self.level = len(self.outer)
        elif self.level == len(self.outer) and not self.found:
            if not self.notice and tag == "div" and attrs:
                self.notice = True
            elif self.notice and tag == "dl" and not self.date:
                self.date = True
            elif self.notice and tag == "div" and not attrs:
                return True
            else:
                raise Invalid()
        if tag not in _VOID:
            self.outer.append(tag)
        return False

    def end_outer(self, tag):
        if self.outer and self.outer.pop() != tag:
            raise Invalid()

    def handle_data(self, data):
        if self.stack:
            super().handle_data(data)
        elif self.notice and not self.found and not self.date and data.strip():
            raise Invalid()

    def flush(self):
        value = " ".join("".join(self.parts).split())
        if _END.fullmatch(value):
            self.finished = True
        if self.finished or _FILE_LABEL.search(value) or (self.attachment and _SIZE.search(value)):
            self.parts.clear()
        self.attachment = False
        super().flush()


def extract(name: str, url: str, data: bytes, *, approval=None) -> tuple[str, ...]:
    """Return all prose blocks in order or fail. Do not silently truncate an article."""
    if (name not in _BODY and name != "digital") or not data or len(data) > MAX_RSS_BYTES:
        raise Invalid()
    parser = _Digital(url, approval) if name == "digital" else _Body(name, url)
    parser.feed(data.decode("utf-8-sig"))
    parser.close()
    if (
        parser.stack
        or (name == "digital" and parser.outer)
        or not parser.lines
        or (parser.changelog and (parser.articles != 1 or parser.article))
    ):
        raise Invalid()
    text = " ".join(parser.lines)
    if len(text.encode()) > 180_000:
        raise Hold("INPUT_TOO_LARGE")
    if (
        not text.isprintable()
        or _UNSAFE.search(text)
        or re.search(r"https?://|<[^>]+>", text, re.I)
    ):
        raise Invalid()
    return tuple(parser.lines)
