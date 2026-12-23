"""Read a pinned Google Cloud Atom feed without fetching any linked document.

An entry groups updates by Pacific date. Its midnight is a conservative
age bound, not the minute at which a particular feature became available.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, time
from xml.etree.ElementTree import ParseError
from zoneinfo import ZoneInfo

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from pjt03.collection.feed import normalize
from pjt03.common.clock import JST, millis
from pjt03.daily.desk import minute
from pjt03.daily.early import intake_age
from pjt03.discovery.types import Invalid

ATOM = "{http://www.w3.org/2005/Atom}"
NAME = "gemini-enterprise-agent-platform-release-notes"
IDENTITY = "tag:google.com,2016:" + NAME
FEED = f"https://docs.cloud.google.com/feeds/{NAME}.xml"
PAGE = "https://docs.cloud.google.com/gemini-enterprise-agent-platform/release-notes"
LIMIT = 512 * 1024
MONTHS = (
    "January February March April May June July August September October November December"
).split()

ISSUER = "Google Cloud"
BASIS = PAGE
DRAFT_BASIS = "https://developers.google.com/terms/site-policies"
LICENSE = "https://creativecommons.org/licenses/by/4.0/"
ATTRIBUTION = (
    f"Google Cloud「Gemini platform release notes」を日本語で要約・編集（CC BY 4.0、{LICENSE}）"
)


def _text(node, name):
    (child,) = node.findall(ATOM + name)
    if len(child) or not child.text:
        raise ValueError
    return child.text.strip()


def _link(node, rel):
    (link,) = node.findall(f"{ATOM}link[@rel='{rel}']")
    return link.get("href")


def entries(data: bytes) -> list[tuple[datetime, str, str]]:
    """The scheduled path only accepts the original, explicitly licensed feed."""
    return _entries(data, IDENTITY, FEED, PAGE)


def _entries(
    data: bytes, identity: str, feed: str, page: str, *, limit=LIMIT
) -> list[tuple[datetime, str, str]]:
    """Validate every entry before returning any date, anchor and section HTML."""
    if len(data) > limit:
        raise ValueError
    root = ElementTree.fromstring(data, forbid_dtd=True)
    if root.tag != ATOM + "feed" or _text(root, "id") != identity or _link(root, "self") != feed:
        raise ValueError
    seen = set()
    groups = []
    for entry in root.findall(ATOM + "entry"):
        stamp = datetime.fromisoformat(_text(entry, "updated"))
        if not stamp.tzinfo:
            raise ValueError
        local = stamp.astimezone(ZoneInfo("America/Los_Angeles"))
        label = f"{MONTHS[local.month - 1]} {local.day:02d}, {local.year:04d}"
        anchor = "#" + label.replace(",", "").replace(" ", "_")
        if (
            anchor in seen
            or _text(entry, "title") != label
            or _text(entry, "id") != identity + anchor
            or _link(entry, "alternate") != page + anchor
        ):
            raise ValueError
        seen.add(anchor)
        (content,) = entry.findall(ATOM + "content")
        if content.get("type") != "html" or "src" in content.attrib:
            raise ValueError
        groups.append(
            (
                datetime.combine(local.date(), time.min, local.tzinfo),
                anchor,
                _text(entry, "content"),
            )
        )
    if not groups:
        raise ValueError
    return groups


@dataclass(frozen=True, repr=False)
class Note:
    title: str
    product: str
    release: str
    when: datetime
    facts: tuple[str, ...]
    anchor: str
    url: str = PAGE


_LABEL = re.compile(
    r"(Gemini(?: (?:[A-Z][A-Za-z0-9-]*|[0-9]+(?:\.[0-9]+)*)){1,4}( in CodeMender)?) \((GA|General Availability|Preview|Public Preview)\)"
)


def _paragraph(element, *, tag="p"):
    if element.tag != tag or element.attrib or (element.tail or "").strip():
        raise Invalid()
    for child in element.iter():
        if child is element:
            continue
        if child.tag == "a" and set(child.attrib) == {"href"}:
            continue  # Link text only. Never dereference an embedded URL.
        if child.tag not in ("strong", "em", "b", "i", "code") or child.attrib:
            raise Invalid()
    text = normalize(" ".join("".join(element.itertext()).split()))
    if not text or "<" in text or not text.isprintable():
        raise Invalid()
    return text


def _body(nodes, *, paragraph_items=False):
    """Keep every condition, including lists, in order or reject the entire section."""
    for node in nodes:
        if node.tag != "ul":
            yield _paragraph(node)
            continue
        if node.attrib or (node.text or "").strip() or (node.tail or "").strip() or not len(node):
            raise Invalid()
        for item in node:
            # Use one evidence item per bullet. Never combine mentions of a
            # service and a model ID across separate list items.
            if paragraph_items and len(item) and item[0].tag == "p":
                # Atom may wrap each bullet in one or more paragraphs. Keep
                # the entire bullet together, including qualification paragraphs.
                if (
                    item.tag != "li"
                    or item.attrib
                    or (item.text or "").strip()
                    or (item.tail or "").strip()
                ):
                    raise Invalid()
                yield "• " + " ".join(_paragraph(paragraph) for paragraph in item)
            else:
                yield "• " + _paragraph(item, tag="li")


_CLAUDE = re.compile(r"Anthropic['’]s (Claude (?:Opus|Sonnet|Haiku) [1-9][0-9]?\.[0-9]{1,2})")


def _garden_offer(title, product, nodes, include_heading):
    """Bind a single Model Garden offer to its exact model and ID, including any qualifier."""
    model_id = product.lower().replace(" ", "-").replace(".", "-")
    prefix = re.escape(f"{product} ({model_id}) is available in ")
    try:
        facts = tuple(_body(nodes))
    except Invalid:
        facts = ()
    match = len(facts) == 1 and re.fullmatch(
        prefix + r"(?:(General Availability \(GA\)|Public Preview) in )?Model Garden"
        r'(?:, including support for fast mode \("speed": "fast"\))?\.',
        facts[0],
    )
    if not match:
        return title, product, "", ()
    # "Available" alone does not imply GA, or any other provider's availability.
    stage = {None: "Available", "General Availability (GA)": "GA", "Public Preview": "Preview"}
    return title, product, stage[match[1]], (*facts, title) if include_heading else facts


# Alternative first paragraphs from the same licensed feed. Keep the model
# as the identity so alternate wording cannot create a second approval.
_MODEL = r"Gemini(?: (?:[A-Z][A-Za-z0-9-]*|[0-9]+(?:\.[0-9]+)*)){1,4}"
_JOINT = re.compile(rf"Decisions API and ({_MODEL}) \((Preview|Public Preview)\)")
_INLINE = re.compile(
    rf"({_MODEL}) \(([a-z0-9.-]+)\) is available in "
    r"(General Availability \(GA\)|Preview|Public Preview) on the Gemini platform"
    r"(?: on the (?:global|`global`) endpoint \(locations/global\))?\."
)


def _additional_offer(title, nodes):
    joint = _JOINT.fullmatch(title)
    inline = _INLINE.match(title)
    if not (joint or inline):
        return None
    product = (joint or inline)[1]
    # Some feeds join the launch and capability sentences in one <p>.
    # Split only at the exact launch statement. Never discard trailing text.
    continuation = ""
    if inline and inline.end() < len(title):
        continuation = title[inline.end() :]
        title = inline[0]
    release = "GA" if inline and inline[3] == "General Availability (GA)" else "Preview"
    held = title, product, release, ()
    model_id = product.lower().replace(" ", "-")
    try:
        body = tuple(_body(nodes, paragraph_items=True))
    except Invalid:
        return held
    if continuation:
        if not continuation.startswith(" "):
            return held
        body = (continuation[1:], *body)
    if not body or len("\n".join((title, *body)).encode()) > 3200:
        return held
    if joint:
        # Require the API, model, exact identifier and stage in the same statement.
        prefix = f"The Decisions API and {product} ({model_id}) are available in "
        if not re.match(
            re.escape(prefix) + r"(?:Public )?Preview on the Gemini platform\.", body[0]
        ):
            return held
        return title, product, release, (*body, title)
    if inline[2] != model_id or not body[0].startswith(product + " supports "):
        return held
    # The first paragraph is itself evidence. Include its scope exactly once.
    return title, product, release, (title, *body)


def _sections(html, *, include_heading=False, include_claude=False):
    # Accept a strict subset of balanced markup. A hidden or unknown node
    # could change the meaning of a sentence if omitted during extraction.
    root = ElementTree.fromstring("<section>" + html + "</section>", forbid_dtd=True)
    if (root.text or "").strip():
        raise Invalid()
    indexes = [i for i, child in enumerate(root) if child.tag == "h3"]
    if not indexes or indexes[0]:
        raise Invalid()
    for i, end in zip(indexes, [*indexes[1:], len(root)], strict=True):
        header = root[i]
        if header.text not in {"Announcement", "Feature"}:
            continue
        if len(header) or header.attrib or (header.tail or "").strip() or i + 1 >= end:
            raise Invalid()
        title = _paragraph(root[i + 1])
        if include_claude and (offer := _CLAUDE.fullmatch(title)):
            yield _garden_offer(title, offer[1], root[i + 2 : end], include_heading)
            continue
        if include_heading and (offer := _additional_offer(title, root[i + 2 : end])):
            yield offer
            continue
        if not (match := _LABEL.fullmatch(title)):
            continue
        product, integration, label = match.groups()
        # Keep the exact heading, but check uniqueness by release stage.
        release = {"General Availability": "GA", "Public Preview": "Preview"}.get(label, label)
        # This identity is known even if its body is unusable. Never salvage
        # selected sentences from a rejected section, or lose a duplicate key.
        try:
            facts = tuple(_body(root[i + 2 : end]))
        except Invalid:
            facts = ()
        content = "\n".join(facts)
        # A tool integration and the base model can launch on the same day.
        # Preserve the entire service-specific heading in the event identity.
        model = product.removesuffix(integration) if integration else product
        model_id = re.escape(model.lower().replace(" ", "-"))
        if release == "Preview" and not model_id.endswith("-preview"):
            model_id += "(?:-preview)?"
        if integration and not any(
            re.search(r"(?<![\w.-])CodeMender(?![\w-])", line)
            and re.search(rf"(?<![\w.-]){model_id}(?![\w-]|\.[0-9])", line)
            for line in facts
        ):
            facts = ()
        # Only the body may establish a model/tool match. Append the official
        # label last to keep all paragraph and bullet indices stable.
        size = len(content.encode()) + (1 + len(title.encode()) if include_heading else 0)
        if size > 3200 or not re.search(
            rf"(?<![A-Za-z0-9_.-]){model_id}(?![A-Za-z0-9_-]|\.[0-9])", content
        ):
            facts = ()
        elif include_heading and facts:
            facts = (*facts, title)
        yield title, product, release, facts


def _notes(
    data: bytes,
    target: datetime,
    now: datetime,
    *,
    include_heading: bool,
    include_claude: bool = False,
) -> tuple[tuple[Note, ...], int]:
    try:
        at, observed = millis(target), millis(now)
        age_limit = intake_age(target.astimezone(JST).date())
        candidates: dict[tuple[str, str], Note | None] = {}
        count = 0
        for when, anchor, html in entries(data):
            start = millis(when)
            if min(at, observed) < start or max(at, observed) - start > age_limit:
                continue
            for title, product, release, facts in _sections(
                html, include_heading=include_heading, include_claude=include_claude
            ):
                key = (product.casefold(), "" if product.startswith("Claude ") else release)
                count += 1
                if key in candidates or not facts:
                    candidates[key] = None
                else:
                    candidates[key] = Note(title, product, release, when, facts, anchor)
        recent = tuple(n for n in candidates.values() if n is not None)
        if count and not recent:
            raise Invalid()
        return recent, count - len(recent)
    except ValueError, ParseError, DefusedXmlException, LookupError, OverflowError:
        raise Invalid() from None


def screen(
    data: bytes,
    day: date,
    now: datetime,
    *,
    include_heading: bool = False,
    include_claude: bool = False,
) -> tuple[tuple[Note, ...], int]:
    """Return fresh offers and the count of unusable, individually identified sections."""
    return _notes(
        data, minute(day, 7), now, include_heading=include_heading, include_claude=include_claude
    )


def notes(
    data: bytes, day: date, now: datetime, *, include_heading: bool = False
) -> tuple[Note, ...]:
    """Only offers fresh at the issue's scheduled 07:00 JST delivery."""
    return screen(data, day, now, include_heading=include_heading)[0]


def resolve_note(
    data: bytes,
    product: str,
    release: str,
    announced: date,
    now: datetime,
    *,
    include_heading: bool = False,
) -> tuple[str, datetime, tuple[str, ...]]:
    """Revalidate the exact section, including its date, when preparing or approving."""
    for note in _notes(data, now, now, include_heading=include_heading)[0]:
        if (note.product, note.release, note.when.date()) == (product, release, announced):
            return note.title, note.when, note.facts
    raise Invalid()
