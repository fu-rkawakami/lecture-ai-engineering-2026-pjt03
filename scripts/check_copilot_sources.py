"""In-memory source check for a cited Copilot changelog hit. No fetch, AI, grant or write."""

import re
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from pjt03.collection.feed import MAX_RSS_BYTES
from pjt03.common.clock import millis
from pjt03.daily.desk import minute
from pjt03.daily.early import intake_age
from pjt03.discovery.primary import _field
from pjt03.discovery.types import Invalid
from pjt03.operations.candidate_view import cited_web_issuer

FEED = "https://blog.github.com/changelog/feed/"
DOCS = "https://docs.github.com/api/article/body?pathname=/en/copilot/reference/ai-models/supported-models"
PATH = "https://blog.github.com/changelog/"
MODEL = r"Claude (?:Opus|Sonnet|Haiku) [1-9][0-9]?\.[0-9]{1,2}"
TITLE = re.compile(rf"({MODEL})(?: and ({MODEL}))? in GitHub Copilot")
SECTION = "## Supported AI models in Copilot"
NOTE = re.compile(r"(.+?)\[\^([a-z0-9-]+)\]")


def _models(url, data, day, observed):
    root = ElementTree.fromstring(data, forbid_dtd=True)
    if root.tag != "rss" or root.get("version") != "2.0" or len(root.findall("channel")) != 1:
        raise Invalid()
    (entry,) = [
        item
        for item in root.findall("channel/item")
        if any((link.text or "").strip() == url for link in item.findall("link"))
    ]
    title = _field(entry, "title")
    published = parsedate_to_datetime(_field(entry, "pubDate"))
    named = TITLE.fullmatch(title)
    if not named or not published.tzinfo or not observed.tzinfo:
        raise Invalid()
    # The slug is only an identity cross-check. It cannot supply a missing timestamp.
    slug = title.lower().replace(" ", "-").replace(".", "-")
    expected = PATH + published.astimezone(UTC).date().isoformat() + "-" + slug + "/"
    age = millis(minute(day, 7)) - millis(published)
    if (
        _field(entry, "link") != expected
        or url != expected
        or published > observed
        or not 0 <= age <= intake_age(day)
        or millis(observed) - millis(published) > intake_age(day)
    ):
        raise Invalid()
    names = tuple(name for name in named.groups() if name)
    if len(names) != len(set(names)):
        raise Invalid()
    return names


def _status(names, data):
    text = data.decode("utf-8")
    if not text.startswith("# Supported AI models in GitHub Copilot\n"):
        raise Invalid()
    sections = re.split(r"(?m)^## ", text)
    (section,) = [s for s in sections if "## " + s.split("\n", 1)[0] == SECTION]
    lines = [line.strip() for line in section.splitlines()]
    if lines.count('<div class="ghd-tool rowheaders">') != 1 or lines.count("</div>") != 1:
        raise Invalid()
    table = lines[lines.index('<div class="ghd-tool rowheaders">') + 1 : lines.index("</div>")]
    header, rule, *rows = [line for line in table if line]
    if re.sub(
        r" +", " ", header
    ) != "| Model name | Provider | Release status |" or not re.fullmatch(
        r"\|(?: *-+ *\|){3}", rule
    ):
        raise Invalid()
    found = set()
    qualified = 0
    for line in rows:
        before, raw, vendor, status, after = [v.strip() for v in line.split("|")]
        if before or after:
            raise Invalid()
        footnote = NOTE.fullmatch(raw)
        model = footnote[1] if footnote else raw
        if model not in names:
            if any(raw.startswith(name + "[") for name in names):
                raise Invalid()
            continue
        if model in found or vendor != "Anthropic" or status != "GA":
            raise Invalid()
        if footnote:
            prefix = f"[^{footnote[2]}]:"
            if sum(txt.startswith(prefix) for txt in text.splitlines()) != 1 or not any(
                txt.startswith(prefix) and txt[len(prefix) :].strip() for txt in lines
            ):
                raise Invalid()
            qualified += 1
        found.add(model)
    if found != set(names):
        raise Invalid()
    return qualified


def check(item: dict, sources: dict[str, bytes], day: date, observed: datetime) -> dict:
    """Compare two pinned inputs. Count a joint announcement once, never as a draft."""
    if (
        item.get("reason") != "EVIDENCE_REQUIRED"
        or item.get("reviewable") is not True
        or item.get("verified") is not False
        or cited_web_issuer(item) != "GitHub"
        or sources.keys() != {FEED, DOCS}
        or any(
            type(data) is not bytes or not 0 < len(data) <= MAX_RSS_BYTES
            for data in sources.values()
        )
    ):
        raise Invalid()
    try:
        names = _models(item["url"], sources[FEED], day, observed)
        qualified = _status(names, sources[DOCS])
    except ValueError, TypeError, OverflowError, ParseError, DefusedXmlException:
        raise Invalid() from None
    return dict(announcements=1, models=len(names), with_footnote=qualified)
