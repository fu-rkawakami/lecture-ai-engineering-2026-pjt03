"""Replay release metadata without credentials, HTTP, a scheduler or production writes."""

import argparse
import json
import sys
from collections import Counter
from datetime import date, timedelta

from pjt03.discovery.board import project
from pjt03.discovery.parsers import durability
from pjt03.discovery.pipeline import Batch
from pjt03.discovery.publisher_links import official_hit
from pjt03.discovery.runs import Result
from pjt03.discovery.types import Invalid

DAY = timedelta(days=1)


def replay(hits, through: date, start: date, end: date):
    """Model availability on the declared day, never claim this is a historic observation."""
    if start < date.min + 2 * DAY or start > end or (end - start).days >= 366 or end == date.max:
        raise ValueError
    dated = []
    seen = set()
    unknown = future = 0
    for hit in hits:
        if hit.route != "durability" or hit.external_id in seen or len(seen) >= 2000:
            raise Invalid
        seen.add(hit.external_id)
        if not hit.day:
            unknown += 1
            continue
        day = date.fromisoformat(hit.day)
        if day.isoformat() != hit.day:
            raise Invalid
        if day > through:
            future += 1
            continue
        dated.append(hit)
    days = []
    sources = set()
    issuers = Counter()
    current = start
    while current <= min(through, end):
        day = current.isoformat()
        # On this simulated collection date even tomorrow's pre-announced entries
        # must be absent. The production board then applies its own age filter.
        visible = tuple(h for h in dated if h.day <= day)
        result = Result("durability", "releases", "DONE", 0, visible, data_through=day)
        report = project(
            Batch((result,), (), {}, {}, 0), current + DAY, ("durability",), limit=None
        )
        new = [h for h in visible if h.day == day]
        linked = [h for h in new if official_hit(h)]
        sources.update(h.url for h in linked)
        issuers.update(official_hit(h) for h in linked)
        days.append(
            dict(day=day, candidates=report["total"], releases=len(new), official_links=len(linked))
        )
        current += DAY
    return dict(
        mode="by_release_date",
        data_through=through.isoformat(),
        undated_in_snapshot=unknown,
        after_cutoff_in_snapshot=future,
        days=days,
        missing_days=max(0, (end - current).days + 1),
        releases=sum(d["releases"] for d in days),
        official_links=sum(issuers.values()),
        distinct_urls=len(sources),
        issuers=dict(sorted(issuers.items())),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise Invalid
        data_through, hits = durability(json.loads(raw))
        report = replay(hits, date.fromisoformat(data_through), args.start, args.end)
    except Invalid, ValueError, OverflowError, RecursionError:
        parser.error("日付の範囲または入力データを確認してください。")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
