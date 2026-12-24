import pytest
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_replay_bulletins import FIRST, bundle, feed

from pjt03.common.config import Hold
from pjt03.daily import early
from scripts.replay_bulletins import replay
from scripts.replay_snapshot import paired_counts, stage


def pair():
    return [
        replay(cloud=feed(), data=bundle(), since=FIRST.replace(day=1), hours=n)[0]
        for n in (72, 168)
    ]


def test_checkpoint_is_separate_immutable_and_counts_only(isolated):
    store, clock = isolated
    a, b = pair()
    with pytest.raises(ValueError):
        stage(store, clock, "a" * 64, a, b)
    clock.at = clock.at.replace(day=24)
    a["days"][0]["body"] = "should never persist"
    key = stage(store, clock, "a" * 64, a, b)
    assert key == stage(store, clock, "a" * 64, a, b)
    entry = store.get("REPLAY#SUPPLY", key)
    assert "never persist" not in str(entry)
    assert len(entry["rows"]) == 7 and entry["revision"] == 1
    assert entry["expires_at"] == int(early.STOP.timestamp())
    for pk in ("NEWS", "NIGHT", "OWNER_PRODUCTS", "ISSUE"):
        assert not list(store.query(pk, ""))
    entry["rows"] = []
    store.commit(entry)
    with pytest.raises(ValueError):
        stage(store, clock, "a" * 64, a, b)
    clock.at = early.STOP
    with pytest.raises((Hold, ValueError)):
        stage(store, clock, "a" * 64, a, b)


@pytest.mark.parametrize(
    "change",
    [dict(errors=["gcp"]), dict(day="2026-12-17"), dict(after=999), dict(by_feed={"cloud": False})],
)
def test_bad_pair_is_not_an_empty_day(change):
    a, b = pair()
    b["days"][1].update(change)
    with pytest.raises(ValueError):
        paired_counts(a, b)
    with pytest.raises(ValueError):
        paired_counts(a, a)
