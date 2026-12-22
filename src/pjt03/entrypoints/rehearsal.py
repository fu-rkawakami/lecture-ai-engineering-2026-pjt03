"""Run the existing F01 collector on a separate, authored development fixture."""

import json
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from email.utils import format_datetime
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from pjt03.adapters.dynamo import Store
from pjt03.adapters.feed_http import FixtureTransport, Reply
from pjt03.collection.collector import Collector
from pjt03.collection.persistence import completed_items
from pjt03.common.clock import JST, FixtureClock, edition_day, millis
from pjt03.common.config import ConfigError, Source, digest, encoded
from pjt03.editorial.events import Announcement, Story, group
from pjt03.editorial.permissions import DESTINATIONS, Grant, Permissions
from pjt03.editorial.selection import ROOT
from pjt03.editorial.workflow import Report, Response, Session, prepare_many
from pjt03.run_control.costs import EXAMPLE_TOKENS, Budget, Route

SAMPLE = ROOT / "tests" / "fixtures" / "news" / "synthetic.json"
SOURCE = Source(
    "rehearsal",
    "https://news.example.invalid/feed/",
    enabled=True,
    allow_fetch=True,
    allow_metadata=True,
    allow_description_hash=True,
    allow_model_input=True,
    policy_id="self-authored",
    reviewed_on="2026-11-30",
    min_interval_s=60,
)


FEEDS = {
    "kairo": ("Kairo Lab", SOURCE),
    "relay": (
        "リレーニュース",
        replace(
            SOURCE,
            source_id="relay",
            policy_id="example-relay",
            feed_url="https://relay.example.invalid/rss/",
        ),
    ),
    "nami": (
        "ナミ文庫",
        replace(
            SOURCE,
            source_id="nami",
            policy_id="example-nami",
            feed_url="https://nami.example.invalid/rss/",
        ),
    ),
    "sora": (
        "空工房",
        replace(
            SOURCE,
            source_id="sora",
            policy_id="example-sora",
            feed_url="https://sora.example.invalid/rss/",
        ),
    ),
    "sumire": (
        "スミレ技術室",
        replace(
            SOURCE,
            source_id="sumire",
            policy_id="example-sumire",
            feed_url="https://sumire.example.invalid/rss/",
        ),
    ),
}


def feed_for(url):
    return FEEDS[urlsplit(url).hostname.split(".")[0]][1]


class Replay:
    """Rehearse the model boundary without network access, embeddings or spending."""

    model_id = "fixed-response-v1"

    def __init__(self, responses: dict, route: Route):
        self.responses = responses
        self.route = route

    def reply(self, step: str, instruction: str, data: bytes) -> Response:
        if not instruction or not json.loads(data)["source_data"]["version"]:
            raise ValueError("INVALID_REQUEST")
        return self.restore(step, data)

    def restore(self, step: str, data: bytes) -> Response:
        answer = self.responses.get(step, {})
        if step == "check" and isinstance(answer, dict) and answer.get("reference") == "@draft":
            answer = dict(answer, reference=json.loads(data)["reference"])
        inputs, outputs = EXAMPLE_TOKENS[step]
        usage = self.route.usage(
            inputs=inputs, outputs=outputs, thinking=0, cache_read=0, cache_write=0
        )
        return Response(
            answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False), usage
        )


def fixture_grants():
    return {
        src.source_id: Grant(
            src.fingerprint,
            src.policy_id,
            1,
            src.feed_url + "terms",
            millis(datetime(2027, 3, 1, tzinfo=JST)),
            "dev",
            ("title", "description"),
            DESTINATIONS,
            True,
            True,
        )
        for _, src in FEEDS.values()
    }


def fixture_session(store, clock, delivery, rev, resolve, banned=()):
    return Session(
        clock,
        Budget(store, 1_000_000, 8192, 4096),
        Permissions(fixture_grants().get),
        resolve,
        delivery,
        rev,
        banned,
    )


def fixture_rss(rows: list[dict]) -> bytes:
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    for row in rows:
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = row["title"]
        ET.SubElement(item, "link").text = row["url"]
        ET.SubElement(item, "pubDate").text = format_datetime(datetime.fromisoformat(row["when"]))
        ET.SubElement(item, "description").text = "\n".join(row["facts"])
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


@dataclass(frozen=True)
class Night:
    delivery_at: datetime
    collected_at: datetime
    received: int
    reports: tuple[Report, ...]


def sample_rows() -> list[dict]:
    data = json.loads(SAMPLE.read_bytes())
    # The immutable v1 connectivity fixture predates the one-angle selection rule.
    for row in data:
        if selected := row["responses"].get("select"):
            selected["related"] = selected["related"][:1]
    return data


def rehearse(store: Store) -> tuple[Night, ...]:
    if (
        store.settings.env != "local"
        or store.settings.purpose != "dev"
        or store.settings.fetch_enabled
    ):
        raise ConfigError("PURPOSE_DENIED")
    data = sample_rows()
    from pjt03.entrypoints.demo import revision

    rev = revision()
    nights = []
    for day in sorted({row["when"][:10] for row in data}):
        at = datetime.combine(date.fromisoformat(day), time(18), JST)
        delivery = datetime.combine(edition_day(at), time(7), JST)
        rows = {row["url"]: row for row in data if row["when"].startswith(day)}
        received = 0
        stories = []
        for _, source in FEEDS.values():
            items = [row for url, row in rows.items() if feed_for(url) == source]
            if not items:
                continue
            collector = Collector(
                store,
                FixtureClock(at),
                FixtureTransport(Reply(200, fixture_rss(items))),
                activated_at=at,
                config_hash=digest(encoded(source.fingerprint)),
                dependency_hash=digest((ROOT / "uv.lock").read_bytes()),
                code_rev=rev,
            )
            result = collector.collect(source, at)
            if result.status != "DONE":
                raise RuntimeError(result.reason)
            received += result.counts["received"]
            for item in completed_items(store, source.source_id, result.slot_id):
                row = rows[item["canonical_url"]]
                meta = dict(row["announcement"])
                meta["day"] = date.fromisoformat(meta["day"])
                stories.append(
                    Story.bind(item, source, tuple(row["facts"]), Announcement(**meta), at)
                )
        joined = group(stories)
        if joined.review_pairs:
            raise RuntimeError("MANUAL_GROUPING_REQUIRED")

        def resolve(event, stage, route, rows=rows):
            return Replay(rows[event.lead.url]["responses"], route)

        session = fixture_session(store, FixtureClock(at), delivery, rev, resolve)
        reports = prepare_many(joined.events, session)
        nights.append(Night(delivery, at, received, reports))
    return tuple(nights)
