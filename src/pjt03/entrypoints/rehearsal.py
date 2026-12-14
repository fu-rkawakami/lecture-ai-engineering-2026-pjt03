"""Run the existing F01 collector on a separate, authored development fixture."""

import json
from dataclasses import dataclass
from datetime import date, datetime, time
from email.utils import format_datetime
from xml.etree import ElementTree as ET

from pjt03.adapters.dynamo import Store
from pjt03.adapters.feed_http import FixtureTransport, Reply
from pjt03.collection.collector import Collector
from pjt03.collection.persistence import completed_items
from pjt03.common.clock import JST, FixtureClock, edition_day
from pjt03.common.config import ConfigError, Source, digest, encoded
from pjt03.editorial.events import Announcement, Story, group
from pjt03.editorial.selection import ROOT
from pjt03.editorial.workflow import Report, prepare
from pjt03.entrypoints.demo import revision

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


class Replay:
    """Rehearse the model boundary without network access, embeddings or spending."""

    model_id = "fixed-response-v1"

    def __init__(self, responses: dict):
        self.responses = responses

    def reply(self, step: str, instruction: str, data: bytes) -> object:
        if not instruction or not json.loads(data)["source_data"]["version"]:
            raise ValueError("INVALID_REQUEST")
        answer = self.responses.get(step, {})
        return answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)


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


def rehearse(store: Store) -> tuple[Night, ...]:
    if (
        store.settings.env != "local"
        or store.settings.purpose != "dev"
        or store.settings.fetch_enabled
    ):
        raise ConfigError("PURPOSE_DENIED")
    data = json.loads(SAMPLE.read_bytes())
    rev = revision()
    nights = []
    for day in sorted({row["when"][:10] for row in data}):
        at = datetime.combine(date.fromisoformat(day), time(18), JST)
        delivery = datetime.combine(edition_day(at), time(7), JST)
        rows = {row["url"]: row for row in data if row["when"].startswith(day)}
        rss = fixture_rss(list(rows.values()))
        collector = Collector(
            store,
            FixtureClock(at),
            FixtureTransport(Reply(200, rss)),
            activated_at=at,
            config_hash=digest(encoded(SOURCE.fingerprint)),
            dependency_hash=digest((ROOT / "uv.lock").read_bytes()),
            code_rev=rev,
        )
        result = collector.collect(SOURCE, at)
        if result.status != "DONE":
            raise RuntimeError(result.reason)
        stories = []
        for item in completed_items(store, SOURCE.source_id, result.slot_id):
            row = rows[item["canonical_url"]]
            meta = dict(row["announcement"])
            meta["day"] = date.fromisoformat(meta["day"])
            stories.append(Story.bind(item, SOURCE, tuple(row["facts"]), Announcement(**meta), at))
        joined = group(stories)
        if joined.review_pairs:
            raise RuntimeError("MANUAL_GROUPING_REQUIRED")
        reports = tuple(
            prepare(
                ev,
                Replay(rows[ev.lead.url]["responses"]),
                now=at,
                delivery_at=delivery,
                code_rev=rev,
            )
            for ev in joined.events
        )
        nights.append(Night(delivery, at, result.counts["received"], reports))
    return tuple(nights)
