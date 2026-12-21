"""F08: trusted source annotations, stable decisions, reversible grouping."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from itertools import combinations

from pjt03.collection.feed import canonical_url, normalize
from pjt03.common.clock import JST, millis
from pjt03.common.config import ConfigError, Source, digest, encoded, fixture_url


@dataclass(frozen=True)
class Announcement:
    issuer: str
    product: str
    day: date
    release: str
    change: str
    official: str | None = None
    publisher: str | None = None


@dataclass(frozen=True)
class Story:
    url: str
    title: str
    published_at: int
    version: str
    facts: tuple[str, ...]
    announcement: Announcement
    source: Source
    description_hash: str
    ai_category: bool = False

    def verify(self, now: datetime) -> None:
        if not (
            self.source.permitted(millis(now), now.astimezone(JST).date())
            and self.source.allow_model_input
            and self.source.allow_description_hash
            and fixture_url(self.source.feed_url)
            and fixture_url(self.url)
            and self.published_at <= millis(now)
        ):
            raise ConfigError("PURPOSE_DENIED")
        if not self.facts or any(not f.strip() for f in self.facts):
            raise ConfigError("MATERIAL_UNAVAILABLE")
        if digest(normalize("\n".join(self.facts)).encode()) != self.description_hash:
            raise ConfigError("MATERIAL_UNAVAILABLE")

    @classmethod
    def bind(
        cls,
        item: dict,
        source: Source,
        facts: tuple[str, ...],
        announcement: Announcement,
        now: datetime,
    ) -> Story:
        if item.get("hash_format") != "rss-text-nfc-v1" or not item.get("description_sha256"):
            raise ConfigError("MATERIAL_UNAVAILABLE")
        story = cls(
            item["canonical_url"],
            item["title"],
            item["published_at"],
            item["version_id"],
            facts,
            announcement,
            source,
            item["description_sha256"],
        )
        story.verify(now)
        return story


@dataclass(frozen=True)
class Decision:
    # Assign a shared key to merge; a distinct key separates an incorrectly merged story.
    group: str
    reason: str

    def __post_init__(self):
        if not self.group.strip() or not self.reason.strip():
            raise ValueError("INVALID_DECISION")


@dataclass(frozen=True)
class Event:
    event_id: str
    stories: tuple[Story, ...]
    previous_ids: tuple[str, ...] = ()
    routes: tuple[str, ...] = ()

    @property
    def multi_route(self) -> bool:
        return len(set(self.routes)) > 1

    @property
    def lead(self) -> Story:
        return self.stories[0]


@dataclass(frozen=True)
class Grouping:
    events: tuple[Event, ...]
    review_pairs: tuple[tuple[str, str], ...]


def official(story: Story) -> str | None:
    raw = story.announcement.official
    if raw is None:
        return None
    url = canonical_url(raw, ())
    if not fixture_url(url):
        raise ConfigError("PURPOSE_DENIED")
    return url


def group(stories: Iterable[Story], decisions: Mapping[str, Decision] | None = None) -> Grouping:
    """One current version per source URL. Do not guess between conflicting versions."""
    decisions = decisions or {}
    by_url = {}
    grouped = defaultdict(list)
    targets = defaultdict(set)
    for story in stories:
        if by_url.setdefault(story.url, story) != story:
            raise ValueError("CONFLICTING_VERSION")
    if decisions.keys() - by_url.keys():
        raise ValueError("UNKNOWN_STORY")
    for url, story in by_url.items():
        ref = official(story)
        identity = (
            ("official", ref, story.announcement.release, story.announcement.change)
            if ref
            else ("source", url)
        )
        natural = digest(encoded(identity))
        eid = digest(encoded(("manual", decisions[url].group))) if url in decisions else natural
        targets[natural].add(eid)
        grouped[eid].append(story)

    def order(s):
        return (s.url != official(s), -s.published_at, s.url)

    # A split has multiple destinations and cannot be inferred as a merge.
    previous = defaultdict(list)
    for old, destinations in targets.items():
        if len(destinations) == 1 and old not in destinations:
            previous[next(iter(destinations))].append(old)
    events = tuple(
        Event(k, tuple(sorted(v, key=order)), tuple(sorted(previous[k])))
        for k, v in sorted(grouped.items())
    )
    pairs = []
    # Compare only plausible pairs, never merge on keywords or a shared product name.
    buckets = defaultdict(list)
    for event in events:
        a = event.lead.announcement
        if not any(s.url in decisions for s in event.stories) and a.issuer and a.product:
            buckets[(a.issuer, a.product, a.day)].append(event)
    for bucket in buckets.values():
        for x, y in combinations(bucket, 2):
            a, b = x.lead.announcement, y.lead.announcement
            if a.release and b.release and a.release != b.release:
                continue
            if a.change and b.change and a.change != b.change:
                continue
            pairs.append((x.event_id, y.event_id))
    return Grouping(events, tuple(sorted(pairs)))
