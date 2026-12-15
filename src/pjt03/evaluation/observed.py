"""Freeze comparison days after collection closes. Export only IDs and URLs for separation."""

from datetime import timedelta

from pjt03.collection.persistence import observed_items
from pjt03.common.clock import CANDIDATE_START, EPOCH, observation_day
from pjt03.daily.scope import source_event
from pjt03.evaluation import require
from pjt03.evaluation.sampling import comparison


def comparison_bundle(store, source, report, records, now):
    require(
        now >= CANDIDATE_START
        and store.settings.purpose == "observe"
        and not store.settings.fetch_enabled
    )
    require(set(records) == {"development", "seen"} and report["purpose"] == "observe")

    def ids(rows):
        require(isinstance(rows, list))
        return [
            dict(canonical_url=r["canonical_url"], event=source_event(r["canonical_url"]))
            for r in rows
        ]

    dev = ids(records["development"])
    require(dev)
    seen = {r["event"] for r in ids(records["seen"])}
    by_version = {}
    for slot in report["slots"]:
        if slot["status"] != "DONE" or slot["due_state"] != "DUE":
            continue
        key = slot["slot"]
        run = store.get("SRC#" + source.source_id, "RUN#" + key)
        require(run.get("status") == "DONE" and run["reason"] == slot["reason"])
        for item in observed_items(store, source.source_id, key, run):
            event = source_event(item.canonical_url)
            row = dict(
                canonical_url=item.canonical_url,
                title=item.title,
                categories=item.categories,
                published_at=item.published_at,
                version_id=item.version_id,
                announce_type=item.announce_type,
                fetched_at=run["fetched_at"],
                event=event,
                source="arxiv_cs_cl",
                primary=True,
                language="und",
                seen=event in seen,
            )
            by_version.setdefault(item.version_id, row)
    rows = list(by_version.values())
    result = comparison(
        dict(
            closed=True,
            complete_days=[r["date"] for r in report["days"] if r["complete"]],
            development=dev,
            observe=rows,
        )
    )
    selected = {g["day"] for g in result["groups"]}
    chosen = ids(
        [
            r
            for r in rows
            if observation_day(EPOCH + timedelta(milliseconds=r["published_at"])).isoformat()
            in selected
        ]
    )
    return dict(compare=result, development=dev, comparison=chosen)
