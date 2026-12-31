"""F02, D01. A model proposes. The application validates, separates and ranks."""

import html
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pjt03.common.clock import millis
from pjt03.common.config import Hold as Hold
from pjt03.common.config import digest
from pjt03.editorial.events import Event

ROOT = Path(__file__).resolve().parents[3]
TOPIC_BYTES = (ROOT / "config" / "topics.json").read_bytes()
TOPICS = json.loads(TOPIC_BYTES)
LECTURE_BYTES = (ROOT / "config" / "lectures.json").read_bytes()
LECTURES = json.loads(LECTURE_BYTES)
LECTURE_HASH = digest(LECTURE_BYTES)
TOPIC_HASH = digest(TOPIC_BYTES + b"\x00" + LECTURE_BYTES)
ISSUE_LIMIT = 3
WEEK_MS = 7 * 86400 * 1000
RELATIONS = ("実践", "発展", "反例", "更新", "再考")


def exact(value: object, keys: str) -> dict:
    if type(value) is not dict or value.keys() != set(keys.split()):
        raise Hold()
    return value


def fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def check_exclusions(text: str, banned: tuple[str, ...]) -> None:
    base = "".join(fold(text).split())
    if any(word.strip() and "".join(fold(word).split()) in base for word in banned):
        raise Hold("EXCLUDED_TERM")


# The subcode is for aggregate diagnostics only. Keep the existing hold reason.
_UNSAFE_PATTERNS = {
    "LINK": re.compile(r"[/\\]{2}|(?:https?|ftp|mailto|javascript|data):|\bwww\."),
    "MARKUP": re.compile(r"<\s*(?:[!#@/?]|[a-z][^<>]*>)"),
    "MENTION": re.compile(r"@[\w-]+"),
    "DOMAIN": re.compile(r"[a-z0-9-]+\.[a-z]{2,}(?![a-z])"),
}
UNSAFE_TEXT_CODES = (*_UNSAFE_PATTERNS, "CONTROL", "NO_JAPANESE")


class UnsafeText(Hold):
    def __init__(self, code: str):
        super().__init__("UNSAFE_TEXT")
        self.code = code if code in UNSAFE_TEXT_CODES else None


def unsafe_text_diagnostic(exc: Exception) -> str | None:
    if isinstance(exc, UnsafeText) and exc.code in UNSAFE_TEXT_CODES:
        return exc.code
    return None


# Match only standalone, spelled-out names before normalization. Never exempt a
# host component, path, address, or another occurrence elsewhere in the field.
_JS_TERM = re.compile(r"(?:^|(?<=[ 「『（、]))(?:Node|Next|Vue)\.js(?=$|[ 」』）、])")


def plain(value: object, *, jp=True, mask_symbols=False) -> str:
    if type(value) is not str or not value.strip() or len(value) > 2000:
        raise Hold()
    text = html.unescape(fold(value))
    # Only domain and mention checks see this copy. Keep link and markup syntax intact.
    notation = text
    if mask_symbols:
        notation = "".join("_" if unicodedata.category(c)[0] in "PS" else c for c in text)
    for code, pattern in _UNSAFE_PATTERNS.items():
        if not pattern.search(notation if code in ("DOMAIN", "MENTION") else text):
            continue
        if code == "DOMAIN":
            checked = _JS_TERM.sub("js", value)
            if checked != value and not pattern.search(html.unescape(fold(checked))):
                continue
        raise UnsafeText(code)
    if any(unicodedata.category(c) in ("Cf", "Cc") for c in text):
        raise UnsafeText("CONTROL")
    if jp and not re.search(r"[ぁ-んァ-ヶ一-龯]", text):
        raise UnsafeText("NO_JAPANESE")
    return value.strip()


# Ignore only metric separators during the operator-only reason check.
# Keep the model's exact text for the proof and for request fingerprints.
_RANK_CUTOFF = re.compile(
    r"(?<![a-z0-9_@.+/-])(?:ndcg|recall|precision|mrr|map|f1|hits?)@[1-9][0-9]{0,3}"
    r"(?![a-z0-9_@.+/-]|[^\s、。！？]{1,32}[.．][a-z]{2,})",
    re.IGNORECASE | re.ASCII,
)


def selection_reason(value: object) -> str:
    if not isinstance(value, str):
        raise Hold()
    checked = _RANK_CUTOFF.sub(lambda m: m[0].replace("@", ":"), value)
    plain(checked)
    return value.strip()


def index(value: object, length: int) -> int:
    if type(value) is not int or not 0 <= value < length:
        raise Hold("BAD_REFERENCE")
    return value


def lecture(value: object) -> int:
    if type(value) is not int or not 1 <= value <= 13:
        raise Hold("INVALID_LECTURE")
    return value


@dataclass(frozen=True)
class Selection:
    event: Event
    primary: int | None
    related: tuple[int, ...]
    topic: str | None
    relation: str | None
    strength: str
    reason: str
    evidence: int | None
    condition: int | None
    deadline: int | None
    deadline_evidence: int | None
    nearest_topic: str | None = None
    proximity: str | None = None

    @property
    def included(self) -> bool:
        return self.strength != "該当なし"


@dataclass(frozen=True)
class LectureSelection:
    """Daily drafts have no quiz or secondary lecture metadata."""

    event: Event
    primary: int | None
    relation: str | None
    strength: str
    reason: str
    evidence: int | None
    condition: int | None
    deadline: int | None
    deadline_evidence: int | None
    proximity: str | None

    @property
    def included(self):
        return self.strength != "該当なし"


MAIN_FIELDS = (
    "primary relation strength reason evidence condition deadline deadline_evidence proximity"
)
LEGACY_FIELDS = "related topic nearest_topic"


def legacy_fields(data):
    """Only complete old selections may expose secondary lectures and quiz metadata."""
    if type(data) is not dict:
        raise Hold("REVISION_MISMATCH")
    if not set(LEGACY_FIELDS.split()).intersection(data):
        exact(data, MAIN_FIELDS)
        return {}
    # Older authored records predate the exclusion audit fields.
    if not {"related", "topic"} <= data.keys():
        raise Hold("REVISION_MISMATCH")
    return dict(related=data["related"], topic=data["topic"])


def saved_selection(event, data):
    legacy = legacy_fields(data)
    lecture(data["primary"])
    if legacy:
        try:
            return Selection(event, **data)
        except TypeError:
            raise Hold("REVISION_MISMATCH") from None
    return LectureSelection(event, **data)


def select(event: Event, output: object, *, archived=False, single=False):
    d = exact(output, MAIN_FIELDS if single else MAIN_FIELDS + " " + LEGACY_FIELDS)
    reason = selection_reason(d["reason"])
    strength = d["strength"]
    if strength == "該当なし":
        if any(
            d[k] is not None
            for k in MAIN_FIELDS.split()
            if k not in ("strength", "reason", "proximity")
        ) or d["proximity"] not in ("中", "低", "不明"):
            raise Hold()
        if single:
            return LectureSelection(event, **dict(d, reason=reason))
        topic = d["nearest_topic"]
        if (
            d["related"] != []
            or d["topic"] is not None
            or (topic is not None and (type(topic) is not str or topic not in TOPICS))
        ):
            raise Hold()
        return Selection(event, **dict(d, reason=reason, related=()))
    if d["proximity"] is not None or strength not in ("強", "中") or d["relation"] not in RELATIONS:
        raise Hold()
    primary = lecture(d["primary"])
    if not single:
        if d["nearest_topic"] is not None:
            raise Hold()
        if not isinstance(d["related"], list):
            raise Hold("INVALID_LECTURE")
        related = tuple(sorted(lecture(i) for i in d["related"]))
        if (
            primary in related
            or len(set(related)) != len(related)
            or (not archived and len(related) > 1)
        ):
            raise Hold("INVALID_LECTURE")
        topic = d["topic"]
        if topic is not None and (not isinstance(topic, str) or topic not in TOPICS):
            raise Hold("UNKNOWN_TOPIC")
        # Older, immutable pilot runs allowed the quiz topic to come from a secondary lecture.
        allowed = (primary, *related) if archived else (primary,)
        if topic and set(TOPICS[topic]["lectures"]).isdisjoint(allowed):
            raise Hold("TOPIC_REVIEW")
    facts = event.lead.facts
    index(d["evidence"], len(facts))
    condition = d["condition"]
    if condition is None and strength == "強":
        raise Hold("EVIDENCE_REQUIRED")
    if condition is not None:
        index(condition, len(facts))
    raw, anchor = d["deadline"], d["deadline_evidence"]
    deadline = None
    if raw is not None or anchor is not None:
        if (
            d["relation"] != "更新"
            or not isinstance(raw, str)
            or raw not in facts[index(anchor, len(facts))]
        ):
            raise Hold("UNVERIFIED_DEADLINE")
        try:
            if not re.fullmatch(
                r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,3}0{0,3})?(?:Z|[+-]\d\d:\d\d)", raw
            ):
                raise ValueError
            deadline = millis(datetime.fromisoformat(raw))
        except ValueError, OverflowError:
            raise Hold("UNVERIFIED_DEADLINE") from None
    values = dict(d, reason=reason, deadline=deadline)
    if single:
        return LectureSelection(event, **values)
    return Selection(event, **dict(values, related=related))


def priority(item: Selection, delivery_at: datetime) -> tuple:
    at = millis(delivery_at)
    if not item.included:
        raise Hold("NOT_RELEVANT")
    if item.deadline is not None and item.deadline <= at:
        raise Hold("DEADLINE_PASSED")
    return publication_rank(
        scheduled_at=at,
        strength=item.strength,
        deadline=item.deadline,
        multi_route=item.event.multi_route,
        published_at=item.event.lead.published_at,
        url=item.event.lead.url,
        event_id=item.event.event_id,
    )


def publication_rank(
    *,
    scheduled_at: int,
    strength: str,
    deadline: int | None,
    multi_route: bool,
    published_at: int,
    url: str,
    event_id: str,
) -> tuple:
    """Rank at the scheduled release. Eligibility is checked at actual publication."""
    urgent = deadline is not None and deadline <= scheduled_at + WEEK_MS
    return (
        strength != "強",
        not urgent,
        deadline if urgent else 0,
        not multi_route,
        -published_at,
        url,
        event_id,
    )


def exclusion_key(day: str, eid: str, ai_related: bool, proximity: str | None):
    """Rank within one delivery date, independent of feed and database order."""
    return (not ai_related and proximity != "中", digest(f"{day}|{eid}".encode()))


def sample_exclusion(
    items: list[Selection], delivery_at: datetime, ai_related: set[str], inspected: set[str]
) -> Selection | None:
    """One reproducible operator spot check. Only metadata can set the AI flag."""
    from pjt03.common.clock import JST

    day = delivery_at.astimezone(JST).date().isoformat()

    def key(item: Selection):
        eid = item.event.event_id
        return exclusion_key(day, eid, eid in ai_related, item.proximity)

    return min(
        (x for x in items if not x.included and x.event.event_id not in inspected),
        key=key,
        default=None,
    )
