"""Daily owner sandbox. Only the packaged fictional feed and fixed answers are inputs."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

import boto3

from pjt03.adapters.dynamo import Store
from pjt03.collection.feed import parse_feed
from pjt03.common.clock import JST, FixtureClock, millis
from pjt03.daily.desk import Desk, minute
from pjt03.daily.policy import Permit
from pjt03.editorial.events import Announcement, Story, group
from pjt03.editorial.paper_pilot import edit_events
from pjt03.entrypoints.rehearsal import FEEDS, feed_for, fixture_rss, sample_rows

NAME = "pjt03-course-journal"
STOP = datetime(2026, 12, 28, tzinfo=JST)
FIRST = date(2026, 12, 2)
DAYS = (FIRST, FIRST + timedelta(days=7))


@dataclass(frozen=True)
class Sandbox:
    table: str = NAME
    purpose: str = "dev"
    env: str = "course"


class EditionStore(Store):
    """Partition even repeated rehearsals by the actual scheduled delivery date."""

    def __init__(self, client, day):
        super().__init__(client, Sandbox())
        self.prefix = "DAY#" + day.isoformat() + "#"

    def get(self, pk, sk):
        row = super().get(self.prefix + pk, sk)
        if row:
            row["pk"] = pk
        return row

    def query(self, pk, prefix):
        return [dict(r, pk=pk) for r in super().query(self.prefix + pk, prefix)]

    def commit(self, *rows, active_grant=None):
        if active_grant is not None:
            raise ValueError
        super().commit(*(dict(r, pk=self.prefix + r["pk"]) for r in rows))


def desk_for(client, day, at):
    return Desk(
        EditionStore(client, day),
        FixtureClock(at),
        Permit("demo", "authored", millis(STOP), frozenset()),
    )


def prepare(desk, day, *, scheduled=False):
    if desk.store.get("NIGHT", day.isoformat()):
        return
    at = desk.now()
    rows = {r["url"]: r for r in sample_rows() if r["when"].startswith(at.date().isoformat())}
    stories = []
    for _, source in FEEDS.values():
        batch = [r for url, r in rows.items() if feed_for(url) == source]
        if not batch:
            continue
        items = parse_feed(fixture_rss(batch), source, "dev", at).items
        for item in items:
            row = rows[item["canonical_url"]]
            meta = row["announcement"]
            meta["day"] = date.fromisoformat(meta["day"])
            stories.append(Story.bind(item, source, tuple(row["facts"]), Announcement(**meta), at))
    joined = group(stories)
    if len(stories) != len(rows) or not rows or joined.review_pairs:
        raise ValueError
    events = {e.event_id: e for e in joined.events}

    def fixed(event, stage, **fields):
        answer = rows[event.lead.url]["responses"].get(stage, {})
        if stage == "check" and isinstance(answer, dict) and answer.get("reference") == "@draft":
            return dict(answer, reference=fields["reference"])
        return answer

    drafts = edit_events(events.values(), desk.permit.grant, minute(day, 7), fixed, refill=True)
    for record in drafts:
        if record["status"] == "DRAFT":
            desk.enqueue(day, events[record["event_id"]], record)
    for item in desk.admin():
        if item["state"] == "READY" and item["date"] == day.isoformat():
            desk.decide(
                item["id"],
                item["version"],
                "approve_both" if item.get("question") else "approve",
                "架空RSSの固定応答に対する模擬承認",
                confirmed=True,
                confirmed_article_format="legacy",
            )
    desk.store.commit(
        dict(
            pk="NIGHT",
            sk=day.isoformat(),
            state="DONE",
            grant=desk.permit.grant,
            received=len(stories),
            scheduled=scheduled,
        )
    )


def run(client, day, phase, *, scheduled=False):
    if phase not in ("prepare", "publish", "bootstrap"):
        raise ValueError
    if not scheduled:
        # Mark even a partial manual run before its first possible write.
        edition = EditionStore(client, day)
        if not edition.get("MANUAL", "TOUCHED"):
            edition.commit(dict(pk="MANUAL", sk="TOUCHED", manual=True))
    for sample in DAYS:
        desk = desk_for(client, day, minute(sample - timedelta(days=1), 18))
        if phase != "publish":
            prepare(desk, sample, scheduled=scheduled)
        if phase != "prepare":
            if not desk.store.get("NIGHT", sample.isoformat()):
                return {"state": "NOT_READY"}
            desk.clock.at = minute(sample, 7)
            if not desk.publish()["ids"]:
                raise ValueError
    if phase == "prepare":
        return {"state": "READY"}
    count = len(desk.listing()[0])
    if count != 4:
        raise ValueError
    pointer = Store(client, Sandbox())
    row = pointer.get("PUBLIC", "LATEST") or dict(pk="PUBLIC", sk="LATEST")
    if row.get("day", "") < day.isoformat():
        pointer.commit(dict(row, day=day.isoformat(), scheduled=scheduled))
    return {"state": "PUBLISHED", "count": count}


def handler(event, context):
    now = datetime.now(JST)
    if now >= STOP:
        return {"state": "DISABLED"}
    try:
        phase = event["phase"]
        if "scheduled_at" in event:
            from pjt03.common.clock import Clock
            from pjt03.entrypoints.journal_runs import execute

            return execute(boto3.client("dynamodb"), event, Clock())
        if event != {"phase": phase}:
            raise ValueError
        day = now.date() + timedelta(days=int(phase == "prepare"))
        if day >= STOP.date():
            return {"state": "DISABLED"}
        return run(boto3.client("dynamodb"), day, phase)
    except Exception:
        raise RuntimeError("JOURNAL_JOB_FAILED") from None
