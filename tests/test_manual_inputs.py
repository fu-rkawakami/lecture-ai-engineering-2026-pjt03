"""Development fetch policy and input-only checkpoints. No network access."""

from datetime import timedelta

import pytest
from test_bulletin_updates import DAY, WORKERS, register, remove, rss
from test_bulletin_updates import edition as edition
from test_bulletin_updates import job as job
from test_early_operations import isolated as isolated
from test_operations import env as env

from pjt03.common.config import Hold, digest, encoded
from pjt03.discovery import bulletins
from pjt03.discovery.primary import Refused
from pjt03.operations import manual, manual_collection, manual_inputs
from pjt03.operations.manual_review import partition
from pjt03.operations.replay_report import DEADLINE


@pytest.fixture
def frozen(edition):
    desk, journal = edition
    store = desk.store
    binding = register(desk, "workers")
    manual.start(store, desk.clock, "operator")

    def run():
        return manual.current(store, desk.clock, "operator")

    while run().day < DAY - timedelta(days=1):
        manual.advance(store, desk.clock, "operator", run().day + timedelta(days=1))
    row = bulletins.read("workers", rss())[0]
    frozen = dict(
        ref=bulletins.identity(row),
        version=digest(encoded(row["facts"])),
        **{k: row[k] for k in ("title", "day", "url", "when")},
    )
    groups = {k: [] for k in manual_collection.ARCHIVE | manual_collection.BULLETINS}
    groups["workers"] = [frozen]
    manual_collection.freeze(
        run(), run().day, groups, setup_revision=binding["revision"], expires_at=DEADLINE
    )
    collection = store.get("OWNER_PRODUCTS", manual_collection._key(run(), run().day))
    key = binding["bulletin_grants"]["workers"]["key"]

    def load(*, allow=True, interval=300):
        return manual_inputs.read(
            journal,
            collection,
            "workers",
            allow=lambda *args: allow,
            reviewed_intervals={} if interval is None else {key: interval},
        )

    return load, (partition(run()), "INPUT#workers")


@pytest.mark.parametrize(("interval", "seconds"), [(None, 3600), (5, 300), (300, 300), (900, 900)])
def test_manual_interval_never_relaxes_daily(edition, frozen, interval, seconds):
    desk, journal = edition
    load, _ = frozen
    assert load(interval=interval)["rows"]
    cursor = journal._cursor(WORKERS)
    assert cursor["next_at"] - cursor["at"] == seconds * 1000
    desk.clock.at += timedelta(seconds=seconds - 1)
    assert not journal.reserve_endpoint(WORKERS, 300)
    if seconds < 3600:
        desk.clock.at += timedelta(seconds=1)
        assert not journal.reserve_endpoint(WORKERS, 3600)
        assert journal.reserve_endpoint(WORKERS, 300)


def test_retry_after_and_block_still_apply(edition, frozen):
    desk, journal = edition
    load, _ = frozen
    journal.runs.get.side_effect = Refused(429, "1200")
    with pytest.raises(Refused):
        load()
    desk.clock.at += timedelta(minutes=6)
    with pytest.raises(Hold, match="INTERVAL"):
        load()
    desk.clock.at += timedelta(minutes=15)
    journal.runs.get.side_effect = Refused(403, None)
    with pytest.raises(Refused):
        load()
    desk.clock.at += timedelta(minutes=6)
    with pytest.raises(Hold, match="ROUTE_BLOCKED"):
        load()
    assert journal.runs.get.call_count == 2


@pytest.mark.parametrize(
    "change", ["none", "policy", "grant", "expired", "modified", "day", "blocked"]
)
def test_cached_input_must_still_be_authorized(edition, frozen, change):
    desk, journal = edition
    load, key = frozen
    original = load()
    assert original["rows"] and journal.runs.get.call_count == 1
    record = desk.store.get(*key)
    assert not {"article", "draft", "decision", "raw", "response"}.intersection(record["data"])
    assert record["expires_at"] <= DEADLINE
    if change == "none":
        assert load() == original
    elif change == "policy":
        assert not load(allow=False)["rows"]
    else:
        if change == "grant":
            remove(desk, "workers")
        if change == "expired":
            desk.clock.at += timedelta(days=4)
        if change == "modified":
            record["data"]["rows"][0]["facts"] = ["changed"]
            desk.store.commit(record)
        if change == "day":
            manual.advance(desk.store, desk.clock, "operator", DAY)
        if change == "blocked":
            desk.store.commit(dict(journal._cursor(WORKERS), blocked=True))
        with pytest.raises(Hold):
            load()
    assert journal.runs.get.call_count == 1


def test_no_persistence_of_unapproved_facts(edition, frozen):
    desk, _ = edition
    load, key = frozen
    assert not load(allow=False)["rows"]
    assert not desk.store.get(*key)["data"]["rows"]
    assert not load()["rows"]


def test_changed_title_is_not_cached_even_at_the_same_url(edition, frozen):
    desk, journal = edition
    load, key = frozen
    journal.runs.get.return_value = rss(title="AI ranking for search, revised")
    assert load()["rows"] == []
    assert desk.store.get(*key)["data"]["rows"] == []
    assert not load()["rows"]
    assert journal.runs.get.call_count == 1


def test_restriction_is_counted_separately_from_a_missing_version(edition, frozen):
    from pjt03.operations import manual_review

    desk, _ = edition
    load, _ = frozen
    result = load(allow=False)
    current = manual.current(desk.store, desk.clock, "operator")
    collection = desk.store.get("OWNER_PRODUCTS", manual_collection._key(current, current.day))
    picked, counts = manual_review.shortlist(
        collection,
        {"workers": result["rows"]},
        set(),
        lambda *_: True,
        denied={"workers": result["denied"]},
    )
    assert not picked and counts["restricted"] == 1 and not counts.get("version")


@pytest.mark.parametrize("count, picked", [(41, 41), (100, 100), (101, 100)])
def test_manual_day_selection_limit(count, picked):
    from pjt03.operations import manual_review

    rows = [
        bulletins.read("workers", rss(bulletins.FEEDS["workers"][2] + f"example-{i}/"))[0]
        for i in range(count)
    ]
    items = [
        dict(
            ref=bulletins.identity(r),
            version=digest(encoded(r["facts"])),
            **{k: r[k] for k in ("title", "url", "when", "day")},
        )
        for r in rows
    ]
    frozen = dict(day="2026-12-23", groups={"workers": {"items": items}})
    selected, counts = manual_review.shortlist(frozen, {"workers": rows}, set(), lambda *_: True)
    assert len(selected) == picked
    assert counts["capacity"] == count - picked
