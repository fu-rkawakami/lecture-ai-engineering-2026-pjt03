"""Retrospective replay of local, fictional feeds only."""

import json

import pytest
from test_bulletin_updates import URL, atom, rss
from test_cloud_notes import feed

from pjt03.daily import early
from pjt03.discovery import bulletins as feeds
from scripts.replay_bulletins import FIRST, replay

STAMP = b"Wed, 23 Dec 2026 09:00:00"
FIRST_READ = b"Wed, 16 Dec 2026 09:03:00"


def bundle(**changes):
    return {
        "workers": rss(),
        "gateway": rss(URL.replace("orchid", "second"), product="AI Gateway"),
        "kubernetes": rss(feeds.K8S + "2026/12/23/demo/"),
        "gcp": atom(),
        **changes,
    }


def test_same_edition_never_reappears_and_a_future_item_is_not_backdated():
    day_one = rss().replace(STAMP, FIRST_READ)
    next_day = rss(URL.replace("orchid", "rain"), product="AI Gateway").replace(
        STAMP, b"Wed, 16 Dec 2026 09:03:01"
    )
    summary, extras = replay(cloud=feed(), data=bundle(workers=day_one, gateway=next_day))
    assert len(extras) == len(summary["days"]) == 7
    assert summary["days_with_errors"] == 0
    assert [d["before"] for d in summary["days"]] == [0, 0, 1, 0, 0, 0, 0]
    assert [d["after"] for d in summary["days"]] == [1, 1, 1, 0, 0, 0, 0]
    assert summary["before_mean"] == 1 / 7 and summary["after_mean"] == 3 / 7
    assert summary["added"] == 2
    assert extras["2026-12-17"] == [("workers", feeds.read("workers", day_one)[0])]
    assert extras["2026-12-18"][0][0] == "gateway"
    assert "orchid" not in json.dumps(summary)


@pytest.mark.parametrize(
    "stamp,count", [(b"Wed, 09 Dec 2026 22:00:00", 1), (b"Wed, 09 Dec 2026 21:59:59", 0)]
)
def test_issue_time_age_and_restore_real_policy(stamp, count):
    summary, _ = replay(cloud=feed(), data=bundle(workers=rss().replace(STAMP, stamp)))
    assert summary["added"] == count
    assert early.freshness_hours(FIRST) == 72


def test_capacity_carries_new_only_and_rotates_sources():
    rows = [
        rss(URL.replace("orchid", f"demo-{i}")).split(b"<channel>")[1].split(b"</channel>")[0]
        for i in range(12)
    ]
    stamp = b"Fri, 18 Dec 2026 09:00:00"
    raw = b"<rss><channel>" + b"".join(rows) + b"</channel></rss>"
    k = rss(feeds.K8S + "2026/12/18/fixture/").replace(STAMP, stamp)
    summary, extras = replay(
        cloud=feed(), data=bundle(workers=raw.replace(STAMP, stamp), kubernetes=k), target=6
    )
    first = summary["days"][2]
    assert first["after"] == 6 and first["before"] == 1
    assert first["by_feed"]["kubernetes"] == 1 and first["by_feed"]["workers"] == 4
    assert summary["days"][3]["added"] == 6
    assert summary["days"][4]["added"] == 2
    assert (
        len({feeds.identity(r) for group in extras.values() for _, r in group})
        == summary["added"]
        == 13
    )


def test_specialized_announcement_excludes_generic_duplicate_across_days():
    same = (
        atom()
        .replace(b"December 23", b"December 18")
        .replace(b"December_23", b"December_18")
        .replace(b"2026-12-23", b"2026-12-18")
        .replace(b"AI Platform", b"Gemini Enterprise Agent Platform")
        .replace(b"<p>", b"<p>Gemini Marble ", 1)
    )
    assert len(feeds.read("gcp", same)) == 1
    summary, extras = replay(cloud=feed(), data=bundle(gcp=same))
    assert summary["before"] == 1 and not any(extras.values())


def test_malformed_is_visible_and_missing_feed_is_not_valid_data():
    data = bundle(workers=b"bad")
    summary, _ = replay(cloud=feed(), data=data)
    assert summary["days_with_errors"] == 7
    assert all(d["errors"] == ["workers"] for d in summary["days"])
    del data["gateway"]
    with pytest.raises(ValueError):
        replay(cloud=feed(), data=data)


def test_full_month_replay_carries_seen_but_never_uses_future_publications():
    first, last = FIRST.replace(day=2), FIRST.replace(day=24)
    summary, extras = replay(cloud=feed(), data=bundle(), first=first, last=last)
    assert len(extras) == 23
    assert not any(extras[day] for day in extras if day < "2026-12-24")
    assert len(extras["2026-12-24"]) == 4
    assert sum(d["before"] for d in summary["days"]) == 1
    assert early.freshness_hours(FIRST) == 72


def test_rule_is_independent_of_issue_date_and_invalid_ranges_fail_closed():
    old = rss().replace(STAMP, b"Fri, 11 Dec 2026 09:00:00")
    for hours, count in [(72, 0), (168, 1)]:
        summary, _ = replay(cloud=feed(), data=bundle(workers=old), last=FIRST, hours=hours)
        assert summary["added"] == count
    for setting in (
        dict(last=FIRST.replace(day=16)),
        dict(hours=96),
        dict(first="2026-12-02"),
        dict(last=FIRST.replace(day=28)),
    ):
        with pytest.raises(ValueError):
            replay(cloud=feed(), data=bundle(), **setting)
    assert early.freshness_hours(FIRST) == 72


def test_period_floor_excludes_backlog_in_both_paths():
    # The dedicated fixture and the optional release are both dated Dec 18.
    start = FIRST.replace(day=20)
    bundle_data = bundle(workers=rss().replace(STAMP, b"Fri, 18 Dec 2026 09:00:00"))
    params = dict(cloud=feed(), data=bundle_data, first=start, last=start)
    assert replay(**params)[0]["after"] == 2
    assert replay(**params, since=FIRST.replace(day=19))[0]["after"] == 0
    with pytest.raises(ValueError):
        replay(**params, since=start)
