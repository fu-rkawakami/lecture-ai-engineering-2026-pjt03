"""F01: one arXiv issue from the source bound to this run.

The caller owns authorization, scheduling, rate limits, cross-run exclusions and
storage. No observation store, paper page, PDF or model is accessed here.
"""

import re
from datetime import datetime, time, timedelta
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from pjt03.adapters.feed_http import HttpsFeed
from pjt03.administration.policy import PublicConnection
from pjt03.collection.feed import (
    ARXIV_ANNOUNCE_TYPE,
    MAX_RSS_BYTES,
    _parse_arxiv_item,
    _raw_description,
    _singleton_text,
    canonical_url,
    instant,
    normalize,
)
from pjt03.collection.materials import ALLOWED_LIVE_FEED_URL, extract_arxiv_abstract
from pjt03.collection.snapshot import eastern_day, missing_issue
from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, EPOCH, JST, millis, utc
from pjt03.common.config import ConfigError, Hold, Source, digest, encoded
from pjt03.common.diagnostics import is_rehearsal_missing, record_detail
from pjt03.daily import early
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.run_control.policy import Failure, http_failure, retry_after_ms

DAILY_START = datetime(2027, 2, 7, tzinfo=JST)
EXTENDED_END = CANDIDATE_END + timedelta(days=7)
EARLY_CUTOFF = time(6, 45)


class HarvestError(Hold):
    """Reason and scheduling hints only. Never echo untrusted content."""

    def __init__(self, reason: str, *, retry_at: int = 0, block: bool = False):
        super().__init__(reason)
        self.retry_at = retry_at
        self.block = block


class Harvest(list[Event]):
    def __init__(
        self,
        events,
        held: int,
        *,
        feed_counts: dict[str, int] | None = None,
        confirm_empty: bool = False,
        source_failure: str = "",
    ):
        super().__init__(events)
        self.held = held
        self.feed_counts = feed_counts
        self.confirm_empty = confirm_empty
        self.source_failure = source_failure


def _source(now: datetime, start: datetime, end: datetime, purpose: str) -> Source:
    try:
        first, last, at = utc(start), utc(end), utc(now)
    except ValueError, AttributeError, TypeError:
        raise HarvestError("PURPOSE_DENIED", block=True) from None
    if not (
        first < last
        and first <= at
        and (
            (purpose == "daily" and first >= DAILY_START)
            or (
                purpose == "early"
                and early.START <= first < last <= early.LAST
                and last.astimezone(JST).time() == time.min
                and datetime.combine(
                    last.astimezone(JST).date() - timedelta(days=1), early.OPEN, JST
                )
                <= at
                < datetime.combine(last.astimezone(JST).date(), EARLY_CUTOFF, JST)
            )
            or (
                purpose == "rehearsal"
                and EXTENDED_END + timedelta(days=1) <= first
                and last <= DAILY_START
                and at < DAILY_START.replace(hour=7)
            )
            or (purpose == "candidate" and first >= CANDIDATE_START and last <= EXTENDED_END)
        )
    ):
        raise HarvestError("PURPOSE_DENIED", block=True)
    return Source(
        early.SOURCE_ID if purpose == "early" else "arxiv_cs_cl",
        early.URL if purpose == "early" else ALLOWED_LIVE_FEED_URL,
        feed_kind="daily",
        issue_weekdays=(0, 1, 2, 3, 4),
        policy_id=early.POLICY_ID if purpose == "early" else f"arxiv-cs-cl-{purpose}-v1",
        allow_description_hash=True,
        min_interval_s=3,
    )


def _issue(payload: bytes, now_ms: int):
    if not payload or len(payload) > MAX_RSS_BYTES:
        record_detail("INVALID_FORMAT")
        raise HarvestError("INVALID_FEED")
    try:
        root = ElementTree.fromstring(
            payload, forbid_dtd=True, forbid_entities=True, forbid_external=True
        )
        channels = root.findall("channel")
        if root.tag != "rss" or len(channels) != 1:
            raise ValueError
        channel = channels[0]
        for tag in ("pubDate", "lastBuildDate"):
            if tag == "lastBuildDate" and channel.find(tag) is None:
                continue
            if instant(_singleton_text(channel, tag)) > now_ms or len(channel.find(tag)):
                raise ValueError
        return instant(_singleton_text(channel, "pubDate")), channel.findall("item")
    except DefusedXmlException, ParseError, ValueError, LookupError:
        record_detail("INVALID_FORMAT")
        raise HarvestError("INVALID_FEED") from None


def _identity(item, published: int):
    fields = ("link", "guid", ARXIV_ANNOUNCE_TYPE)
    if any(len(child) for tag in fields for child in item.findall(tag)):
        raise ValueError
    url = _singleton_text(item, "link")
    if "?" in url or "#" in url:
        raise ValueError
    return _parse_arxiv_item(item, canonical_url(url, ()), published, "arxiv.org")


def _early_exclusion(item, info, within: bool) -> str | None:
    if not within:
        return "outside_window"
    if info["announce_type"] != "new" or info["source_version"] != "v1":
        return "not_new"
    categories = [normalize(c.text or "") for c in item.findall("category")]
    if categories[:1] != ["cs.IR"]:
        return "other_primary"
    if "cs.cl" in {c.casefold() for c in categories}:
        return "cs_cl"
    if not all(re.fullmatch("[A-Za-z0-9.-]+", c) for c in categories):
        return "invalid_category"
    return None


def _event(item, source: Source, published: int, base, info) -> Event:
    if any(len(child) for tag in ("title", "category") for child in item.findall(tag)):
        raise ValueError
    if source.source_id != early.SOURCE_ID and "cs.CL" not in {
        normalize(c.text or "") for c in item.findall("category")
    }:
        raise ValueError
    paper = base.removeprefix("https://arxiv.org/abs/")
    version = paper + info["source_version"]
    raw = _raw_description(item)
    if not (raw.text or "").lstrip().startswith("arXiv:"):
        raise ValueError
    abstract = extract_arxiv_abstract(
        raw,
        paper_id=paper,
        source_version=info["source_version"],
        announce_type=info["announce_type"],
    )
    title = " ".join(normalize(_singleton_text(item, "title")).split())
    if not title or len(title.encode()) > 512 or not abstract or len(abstract.encode()) > 3200:
        raise ValueError
    facts = tuple(re.split(r"(?<=[.!?]) (?=[A-Z])", " ".join(abstract.split())))
    day = (EPOCH + timedelta(milliseconds=published)).astimezone(JST).date()
    story = Story(
        base + info["source_version"],
        title,
        published,
        version,
        facts,
        Announcement("arXiv", paper, day, version, ""),
        source,
        digest(normalize("\n".join(facts)).encode()),
        ai_category=any(
            normalize(c.text or "") in {"cs.AI", "cs.LG"} for c in item.findall("category")
        ),
    )
    return Event(digest(encoded(("source", base))), (story,))


def fetch(now: datetime, *, start: datetime, end: datetime, purpose: str) -> list[Event]:
    """Fetch one issue, accepting only publications in [start, end) and at most now.

    Candidate callers pass the extended end only when the original sample is
    insufficient. A partial issue exposes held counts, a wholly invalid one fails.
    """
    source = _source(now, start, end, purpose)
    if purpose == "early" and now >= end:
        raise HarvestError("WINDOW_CLOSED")
    try:
        reply = HttpsFeed(
            {source.policy_id: source.fingerprint}, connection_factory=PublicConnection
        ).get(source, {})
    except ConfigError:
        raise HarvestError("FETCH_CONFIG_ERROR", block=True) from None
    if isinstance(reply, Failure):
        raise HarvestError(reply.reason, block=reply.block)
    at = millis(now)
    failure = http_failure(reply.status)
    if failure:
        if not is_rehearsal_missing():
            record_detail("HTTP_STATUS")
        try:
            retry = retry_after_ms(reply.header("Retry-After"), at)
        except ValueError:
            raise HarvestError("FETCH_CONFIG_ERROR", block=True) from None
        raise HarvestError(failure.reason, retry_at=retry, block=failure.block)
    if reply.status != 200:  # No validators were sent, so 304 is not a usable response.
        record_detail("HTTP_STATUS")
        raise HarvestError("INVALID_FEED")

    events: dict[str, Event] = {}
    conflicts = set()
    held = 0
    excluded = set()
    channel_at, items = _issue(reply.payload, at)
    if purpose == "early" and missing_issue(
        None, channel_at, now, source.issue_weekdays, received=len(items)
    ):
        # A cached issue at the afternoon cutover must not finalize an empty day.
        raise HarvestError("STALE_ISSUE")
    counts = None
    if purpose == "early":
        counts = dict(
            received=len(items),
            outside_window=0,
            not_new=0,
            other_primary=0,
            cs_cl=0,
            invalid_category=0,
        )
    for item in items:
        base = None
        try:
            published = instant(_singleton_text(item, "pubDate"))
            if published > at or len(item.find("pubDate")):
                raise ValueError
            within = start <= EPOCH + timedelta(milliseconds=published) < end
            if purpose != "early" and not within:
                continue
            base, info = _identity(item, published)
            if counts is not None and (reason := _early_exclusion(item, info, within)):
                counts[reason] += 1
                # Veto the entire paper even if its eligible copy occurs first.
                excluded.add(digest(encoded(("source", base))))
                continue
            event = _event(item, source, published, base, info)
        except ValueError:
            if purpose == "early":
                if base is None:
                    # A conflicting GUID/link cannot be safely assigned to a paper.
                    record_detail("INVALID_FORMAT")
                    raise HarvestError("INVALID_FEED") from None
                excluded.add(digest(encoded(("source", base))))
            held += 1
            continue
        # Keep distinct revisions together for the caller's cross-purpose ID checks.
        key = event.lead.version
        if key in conflicts:
            held += 1
        elif key in events and events[key] != event:
            conflicts.add(key)
            del events[key]
            held += 2
        else:
            events[key] = event
    if excluded:
        events = {key: event for key, event in events.items() if event.event_id not in excluded}
    if held and not events:
        record_detail("INVALID_FORMAT")
        raise HarvestError("INVALID_FEED")
    if counts is not None:
        # Each final version consumes one input. The remainder consists of
        # equivalent duplicates and candidates vetoed by a sibling record.
        rejected = sum(counts.values()) - counts["received"]
        counts.update(
            held=held,
            accepted=len(events),
            duplicate_or_vetoed=len(items) - rejected - held - len(events),
        )
    grouped: dict[str, list[Story]] = {}
    for event in events.values():
        grouped.setdefault(event.event_id, []).append(event.lead)

    def latest(story: Story):
        version = story.version.rsplit("v", 1)[1]
        return story.published_at, len(version), version

    return Harvest(
        (
            Event(key, tuple(sorted(stories, key=latest, reverse=True)))
            for key, stories in grouped.items()
        ),
        held,
        feed_counts=counts,
        # An issue with only excluded entries is complete. A weekday feed with
        # no RSS items at all can be a placeholder even with today's pubDate.
        confirm_empty=(
            purpose == "early" and not items and eastern_day(at).weekday() in source.issue_weekdays
        ),
    )
