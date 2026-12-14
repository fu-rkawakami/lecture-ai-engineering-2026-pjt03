"""T01 / T05 / T11: Fictional arXiv RSS 2.0 fixtures only. No live network, abstracts, or PDFs."""

import re
from dataclasses import replace
from datetime import datetime, timedelta
from xml.sax.saxutils import escape

import pytest

from pjt03.adapters.feed_http import FixtureTransport, Reply
from pjt03.administration.policy import as_source, public_url
from pjt03.administration.registry import Registry
from pjt03.collection.feed import InvalidFeed, parse_feed, version_id
from pjt03.collection.monitor import check_observation
from pjt03.collection.persistence import completed_items
from pjt03.common.clock import JST, FixtureClock, millis
from pjt03.common.config import LOCAL_ENDPOINT, ConfigError, Settings, digest, encoded
from pjt03.entrypoints.collect import dispatch

ARXIV_FEED_URL = "https://rss.arxiv.example.invalid/rss/cs.CL"
ARXIV_LINK_BASE = "https://arxiv.example.invalid"


def arxiv_item(
    paper_id: str = "2612.00001",
    version: int = 1,
    *,
    title: str = "Fictional Evaluation Protocol for Language Models",
    pub_date: str = "Mon, 14 Dec 2026 00:00:00 -0500",
    announce_type: str | None = "new",
    categories: tuple[str, ...] = ("cs.CL",),
    abstract: str = "Fictional abstract text that must never be stored.",
    creator: str = "Fictional Author",
    guid: str | None = None,
    link: str | None = None,
) -> str:
    guid_value = guid if guid is not None else f"oai:arXiv.org:{paper_id}v{version}"
    link_value = link if link is not None else f"{ARXIV_LINK_BASE}/abs/{paper_id}"
    parts = [
        "<item>",
        f"<title>{escape(title)}</title>" if title is not None else "",
        f"<link>{escape(link_value)}</link>" if link_value is not None else "",
        (
            f'<guid isPermaLink="false">{escape(guid_value)}</guid>'
            if guid_value != "__OMIT__"
            else ""
        ),
        f"<pubDate>{escape(pub_date)}</pubDate>" if pub_date is not None else "",
        f"<dc:creator>{escape(creator)}</dc:creator>" if creator is not None else "",
        "<dc:rights>http://creativecommons.org/licenses/by/4.0/</dc:rights>",
        (
            f"<arxiv:announce_type>{escape(announce_type)}</arxiv:announce_type>"
            if announce_type is not None
            else ""
        ),
        *(f"<category>{escape(cat)}</category>" for cat in categories),
        (
            f"<description>arXiv:{escape(paper_id)}v{version} "
            f"Announce Type: {escape(announce_type or '')} "
            f"Abstract: {escape(abstract)}</description>"
        ),
        "</item>",
    ]
    return "".join(parts)


def arxiv_rss(
    *items: str,
    pub_date: str = "Mon, 14 Dec 2026 00:00:00 -0500",
    last_build_date: str | None = "Mon, 14 Dec 2026 05:00:11 +0000",
    channel_link: str = f"{ARXIV_LINK_BASE}/",
    skip_days: tuple[str, ...] = ("Saturday", "Sunday"),
) -> bytes:
    skip = (
        "<skipDays>" + "".join(f"<day>{escape(day)}</day>" for day in skip_days) + "</skipDays>"
        if skip_days
        else ""
    )
    pub = f"<pubDate>{escape(pub_date)}</pubDate>" if pub_date is not None else ""
    built = (
        f"<lastBuildDate>{escape(last_build_date)}</lastBuildDate>"
        if last_build_date is not None
        else ""
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" '
        'xmlns:arxiv="http://arxiv.org/schemas/atom" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<channel>"
        "<title>cs.CL updates on arXiv.example.invalid</title>"
        f"<link>{escape(channel_link)}</link>"
        "<description>Fictional arXiv RSS fixture</description>"
        f"{pub}{built}{skip}" + "".join(items) + "</channel></rss>"
    ).encode()


def arxiv_source(source, *, feed_url: str = ARXIV_FEED_URL, hours: tuple[int, ...] = (18,)):
    return replace(
        source,
        feed_url=feed_url,
        feed_kind="daily",
        issue_weekdays=(0, 1, 2, 3, 4),
        hours_jst=hours,
        min_interval_s=3600,
    )


def test_arxiv_new_paper_collection(make_run):
    at = datetime(2026, 12, 14, 18, tzinfo=JST)
    payload = arxiv_rss(
        arxiv_item("2612.00001", 1, pub_date="Mon, 14 Dec 2026 00:00:00 -0500"),
        pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
        last_build_date="Mon, 14 Dec 2026 05:00:11 +0000",
    )
    r = make_run(Reply(200, payload), purpose="observe", at=at)
    r.source = arxiv_source(r.source)
    out = r.tick()
    assert out.status == "DONE" and out.reason == "OK"
    assert out.counts["created"] == 1
    run = r.record(out.slot_id)
    assert run["issue_state"] == "PUBLISHED"
    assert run["channel_at"] == millis(datetime.fromisoformat("2026-12-14T00:00:00-05:00"))
    assert run["channel_built_at"] == millis(datetime.fromisoformat("2026-12-14T05:00:11+00:00"))
    aid = digest(f"{ARXIV_LINK_BASE}/abs/2612.00001".encode())
    meta = r.store.get(f"ARTICLE#{aid}", "META")
    vers = list(r.store.query(f"ARTICLE#{aid}", "VER#"))
    assert meta["canonical_url"] == f"{ARXIV_LINK_BASE}/abs/2612.00001"
    assert len(vers) == 1
    ver = vers[0]
    assert ver["source_version"] == "v1"
    assert ver["announce_type"] == "new"
    assert ver["date_kind"] == "published"
    assert "updated_at" not in ver
    assert "description" not in ver and "abstract" not in ver


def test_arxiv_refetch_deduplication_and_cross_feed_sharing(make_run):
    at = datetime(2026, 12, 14, 18, tzinfo=JST)
    item = arxiv_item(
        "2612.00002",
        1,
        link=f"{ARXIV_LINK_BASE}/abs/2612.00002v1",
        pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
    )
    day1 = arxiv_rss(item, item, pub_date="Mon, 14 Dec 2026 00:00:00 -0500")
    day2 = arxiv_rss(item, pub_date="Tue, 15 Dec 2026 00:00:00 -0500")
    r = make_run(Reply(200, day1), Reply(200, day2), purpose="observe", at=at)
    r.source = arxiv_source(r.source)

    first = r.tick()
    assert first.counts["received"] == 2
    assert first.counts["duplicate"] == 1
    assert first.counts["created"] == 1
    assert r.tick().reason == "ALREADY_DONE"
    assert len(r.transport.requests) == 1

    second = r.tick(86400)
    assert second.reason == "OK"
    assert second.counts["known"] == 1 and second.counts["created"] == 0

    aid = digest(f"{ARXIV_LINK_BASE}/abs/2612.00002".encode())
    assert len(list(r.store.query(f"ARTICLE#{aid}", "VER#"))) == 1

    # Same v1 announced as 'new' in cs.CL and 'cross' in cs.AI shares META/VER without conflict.
    ai_source = replace(
        r.source,
        source_id="arxiv_cs_ai",
        feed_url="https://rss.arxiv.example.invalid/rss/cs.AI",
    )
    ai_feed_same_cats = arxiv_rss(
        arxiv_item(
            "2612.00002",
            1,
            announce_type="cross",
            categories=("cs.CL",),
            pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
        ),
        pub_date="Tue, 15 Dec 2026 00:00:00 -0500",
    )
    r.transport = FixtureTransport(Reply(200, ai_feed_same_cats))
    r.collector.transport = r.transport
    ai_out = r.collector.collect(ai_source, r.clock.now())
    assert ai_out.status == "DONE" and ai_out.counts["known"] == 1
    assert len(list(r.store.query(f"ARTICLE#{aid}", "VER#"))) == 1
    part = next(r.store.query(f"JOB#arxiv_cs_ai#{ai_out.slot_id}", "PART#"))
    assert part["items"][0]["announce_type"] == "cross"
    assert (
        parse_feed(ai_feed_same_cats, ai_source, "observe", r.clock.now()).items[0]["date_kind"]
        == "cross"
    )


def test_arxiv_revisions_cross_lists_and_legacy_ids(make_run):
    at = datetime(2026, 12, 14, 18, tzinfo=JST)
    v1_new = arxiv_rss(
        arxiv_item(
            "2612.00003", 1, announce_type="new", pub_date="Mon, 14 Dec 2026 00:00:00 -0500"
        ),
        arxiv_item(
            "2612.00004",
            1,
            announce_type="cross",
            categories=("cs.LG", "cs.CL"),
            pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
        ),
        arxiv_item(
            "cs/0501001",
            2,
            announce_type="replace",
            categories=("cs.CL",),
            pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
        ),
        pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
    )
    # Day 2: 2612.00003 becomes v2 (replace) with identical title, categories, and even same pubDate;
    # 2612.00004 becomes v2 (replace-cross) on Dec 15.
    v2_updates = arxiv_rss(
        arxiv_item(
            "2612.00003",
            2,
            announce_type="replace",
            pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
        ),
        arxiv_item(
            "2612.00004",
            2,
            announce_type="replace-cross",
            categories=("cs.LG", "cs.CL"),
            pub_date="Tue, 15 Dec 2026 00:00:00 -0500",
        ),
        pub_date="Tue, 15 Dec 2026 00:00:00 -0500",
    )
    r = make_run(Reply(200, v1_new), Reply(200, v2_updates), purpose="observe", at=at)
    r.source = arxiv_source(r.source)

    first = r.tick()
    assert first.counts["created"] == 3
    second = r.tick(86400)
    assert second.counts["updated"] == 2 and second.counts["created"] == 0

    aid3 = digest(f"{ARXIV_LINK_BASE}/abs/2612.00003".encode())
    vers3 = list(r.store.query(f"ARTICLE#{aid3}", "VER#"))
    assert {v["source_version"] for v in vers3} == {"v1", "v2"}
    assert {v["date_kind"] for v in vers3} == {"published", "updated"}

    aid4 = digest(f"{ARXIV_LINK_BASE}/abs/2612.00004".encode())
    vers4 = sorted(r.store.query(f"ARTICLE#{aid4}", "VER#"), key=lambda v: v["source_version"])
    assert [v["source_version"] for v in vers4] == ["v1", "v2"]
    assert vers4[0]["announce_type"] == "cross" and vers4[0]["date_kind"] == "cross"
    assert "updated_at" not in vers4[0]
    assert vers4[1]["announce_type"] == "replace-cross" and vers4[1]["date_kind"] == "updated"
    assert vers4[1]["updated_at"] == millis(datetime.fromisoformat("2026-12-15T00:00:00-05:00"))

    aid_legacy = digest(f"{ARXIV_LINK_BASE}/abs/cs/0501001".encode())
    legacy_vers = list(r.store.query(f"ARTICLE#{aid_legacy}", "VER#"))
    assert len(legacy_vers) == 1 and legacy_vers[0]["source_version"] == "v2"


def test_arxiv_multiple_categories_and_a04_registration(tmp_path):
    at = datetime(2026, 12, 14, 18, tzinfo=JST)
    payload = arxiv_rss(
        arxiv_item(
            "2612.00005",
            1,
            categories=(" cs.LG ", "cs.CL", "cs.AI", "cs.CL"),
            link="https://arxiv.org/abs/2612.00005",
        ),
        pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
        channel_link="https://arxiv.org/",
    )
    src = as_source(
        "arxiv_cs_cl",
        dict(
            name="arXiv cs.CL",
            feed_url="https://rss.arxiv.org/rss/cs.CL",
            terms="https://info.arxiv.org/help/api/tou.html",
            reviewed_on="2026-12-14",
            allow_fetch=True,
            allow_metadata=True,
            allow_model_input=False,
            allow_description_hash=False,
            allow_body_hash=False,
            hours_jst=[18],
            min_interval_s=3600,
            feed_kind="daily",
            issue_weekdays=[0, 1, 2, 3, 4],
        ),
    )
    batch = parse_feed(payload, src, "observe", at)
    assert len(batch.items) == 1
    assert batch.items[0]["categories"] == ["cs.AI", "cs.CL", "cs.LG"]

    # Verify A04 Registry accepts cs.CL, cs.AI, cs.LG, and combined cs.CL+cs.AI+cs.LG offline.
    for url in (
        "https://rss.arxiv.org/rss/cs.CL",
        "https://rss.arxiv.org/rss/cs.AI",
        "https://rss.arxiv.org/rss/cs.LG",
        "https://rss.arxiv.org/rss/cs.CL+cs.AI+cs.LG",
    ):
        assert public_url(url) == url

    catalog = Registry(
        tmp_path / "sources.local.json",
        FixtureClock(at),
        FixtureTransport(Reply(200, payload)),
    )
    saved = catalog.command(
        dict(
            op="save",
            id="",
            revision=0,
            fields=dict(
                name="arXiv cs.CL",
                feed_url="https://rss.arxiv.org/rss/cs.CL",
                terms="https://info.arxiv.org/help/api/tou.html",
                reviewed_on="2026-12-14",
                allow_fetch=True,
                allow_metadata=True,
                allow_model_input=False,
                allow_description_hash=False,
                allow_body_hash=False,
                hours_jst=[18],
                min_interval_s=3600,
                feed_kind="daily",
                issue_weekdays=[0, 1, 2, 3, 4],
            ),
        )
    )
    sid = saved["id"]
    tested = catalog.command(
        dict(op="test", id=sid, revision=catalog.view()["revision"], fields={})
    )
    assert tested["preview"]["received"] == 1
    assert tested["preview"]["hidden"] == 1
    assert tested["preview"]["articles"] == []
    catalog.command(dict(op="enable", id=sid, revision=catalog.view()["revision"], fields={}))
    (active_src,) = catalog.active()
    assert active_src.feed_kind == "daily" and active_src.issue_weekdays == (0, 1, 2, 3, 4)


def test_arxiv_weekend_empty_and_weekday_empty_vs_unexpected_weekend_items(make_run):
    fri = datetime(2026, 12, 18, 18, tzinfo=JST)
    r = make_run(
        Reply(
            200,
            arxiv_rss(
                arxiv_item("2612.00010", 1, pub_date="Fri, 18 Dec 2026 00:00:00 -0500"),
                pub_date="Fri, 18 Dec 2026 00:00:00 -0500",
            ),
            {"ETag": '"fri"'},
        ),
        Reply(200, arxiv_rss(pub_date="Sat, 19 Dec 2026 00:00:00 -0500"), {"ETag": '"sat"'}),
        Reply(200, arxiv_rss(pub_date="Sun, 20 Dec 2026 00:00:00 -0500"), {"ETag": '"sun"'}),
        Reply(
            200,
            arxiv_rss(
                arxiv_item("2612.00011", 1, pub_date="Mon, 21 Dec 2026 00:00:00 -0500"),
                pub_date="Mon, 21 Dec 2026 00:00:00 -0500",
            ),
        ),
        Reply(200, arxiv_rss(pub_date="Tue, 22 Dec 2026 00:00:00 -0500")),
        purpose="observe",
        at=fri,
    )
    r.source = arxiv_source(r.source)

    out_fri = r.tick()
    out_sat = r.tick(86400)
    out_sun = r.tick(86400)
    out_mon = r.tick(86400)
    out_tue = r.tick(86400)

    assert out_fri.reason == "OK" and r.record(out_fri.slot_id)["issue_state"] == "PUBLISHED"
    assert out_sat.reason == "OK" and r.record(out_sat.slot_id)["issue_state"] == "OFF_DAY"
    assert out_sun.reason == "OK" and r.record(out_sun.slot_id)["issue_state"] == "OFF_DAY"
    assert out_mon.reason == "OK" and r.record(out_mon.slot_id)["issue_state"] == "PUBLISHED"
    assert out_tue.reason == "OK" and r.record(out_tue.slot_id)["issue_state"] == "EMPTY"
    assert r.transport.requests == [{}, {}, {}, {}, {}]
    assert not list(r.store.query("SRC#fixture", "GAP#"))

    # Unexpected non-empty items on an off-day must flag GAP_SUSPECTED while still persisting items.


def test_arxiv_unexpected_nonempty_weekend_flags_gap(make_run):
    sat = datetime(2026, 12, 19, 18, tzinfo=JST)
    r = make_run(
        Reply(
            200,
            arxiv_rss(
                arxiv_item("2612.00012", 1, pub_date="Sat, 19 Dec 2026 00:00:00 -0500"),
                pub_date="Sat, 19 Dec 2026 00:00:00 -0500",
            ),
        ),
        purpose="observe",
        at=sat,
    )
    r.source = arxiv_source(r.source)
    bad_sat = r.tick()
    assert bad_sat.reason == "GAP_SUSPECTED"
    assert bad_sat.counts["created"] == 1
    assert r.record(bad_sat.slot_id)["issue_state"] == "GAP_SUSPECTED"


def test_arxiv_missing_issue_and_stale_issue_detection(make_run):
    # Thu OK -> Fri missed -> Sat empty cannot mask the missing Friday issue.
    thu = datetime(2026, 12, 17, 18, tzinfo=JST)
    r = make_run(
        Reply(
            200,
            arxiv_rss(
                arxiv_item("2612.00020", 1, pub_date="Thu, 17 Dec 2026 00:00:00 -0500"),
                pub_date="Thu, 17 Dec 2026 00:00:00 -0500",
            ),
        ),
        Reply(200, arxiv_rss(pub_date="Sat, 19 Dec 2026 00:00:00 -0500")),
        Reply(200, arxiv_rss(pub_date="Sun, 20 Dec 2026 00:00:00 -0500")),
        purpose="observe",
        at=thu,
    )
    r.source = arxiv_source(r.source)
    assert r.tick().reason == "OK"
    sat = r.tick(2 * 86400)
    assert sat.reason == "GAP_SUSPECTED"
    assert r.record(sat.slot_id)["issue_state"] == "GAP_SUSPECTED"
    assert r.store.get("SRC#fixture", f"GAP#{sat.slot_id}")["status"] == "OPEN"
    sun = r.tick(86400)
    assert sun.reason == "OK"
    assert r.record(sun.slot_id)["issue_state"] == "OFF_DAY"
    assert r.store.get("SRC#fixture", f"GAP#{sat.slot_id}")["status"] == "OPEN"


def test_arxiv_missing_monday_and_stale_friday_on_monday(make_run):
    # Fri OK -> Mon missed -> Tue arrives -> GAP_SUSPECTED.
    fri = datetime(2026, 12, 18, 18, tzinfo=JST)
    r = make_run(
        Reply(200, arxiv_rss(pub_date="Fri, 18 Dec 2026 00:00:00 -0500")),
        Reply(200, arxiv_rss(pub_date="Tue, 22 Dec 2026 00:00:00 -0500")),
        Reply(200, arxiv_rss(pub_date="Fri, 18 Dec 2026 00:00:00 -0500")),
        Reply(200, arxiv_rss(pub_date="Fri, 18 Dec 2026 00:00:00 -0500")),
        purpose="observe",
        at=fri,
    )
    r.source = arxiv_source(r.source)
    assert r.tick().reason == "OK"
    assert r.tick(4 * 86400).reason == "GAP_SUSPECTED"

    # Separate source in the same observe store: Fri OK -> Mon serves stale Friday issue -> GAP_SUSPECTED.
    stale_src = replace(
        arxiv_source(r.source),
        source_id="arxiv_stale",
        feed_url="https://rss.arxiv.example.invalid/rss/cs.AI",
    )
    r.clock.at = fri
    assert r.collector.collect(stale_src, fri).reason == "OK"
    mon = fri + timedelta(days=3)
    r.clock.at = mon
    assert r.collector.collect(stale_src, mon).reason == "GAP_SUSPECTED"


@pytest.mark.parametrize(
    ("pub_date", "last_build_date"),
    [
        (None, "Mon, 14 Dec 2026 05:00:11 +0000"),
        ("Mon, 14 Dec 2026 00:00:00", "Mon, 14 Dec 2026 05:00:11 +0000"),
        ("Tue, 15 Dec 2026 00:00:00 -0500", "Mon, 14 Dec 2026 05:00:11 +0000"),
        ("Mon, 14 Dec 2026 00:00:00 -0500", "bad-date"),
        ("Mon, 14 Dec 2026 00:00:00 -0500", "Tue, 15 Dec 2026 05:00:11 +0000"),
    ],
)
def test_arxiv_invalid_channel_dates_rejected(make_run, pub_date, last_build_date):
    at = datetime(2026, 12, 14, 18, tzinfo=JST)
    payload = arxiv_rss(pub_date=pub_date, last_build_date=last_build_date)
    r = make_run(Reply(200, payload), purpose="observe", at=at)
    r.source = arxiv_source(r.source)
    out = r.tick()
    assert out.status == "FAILED" and out.reason == "INVALID_FEED"

    dup_built = (
        payload
        if last_build_date != "bad-date"
        else arxiv_rss(
            pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
            last_build_date="Mon, 14 Dec 2026 05:00:11 +0000",
        ).replace(
            b"</lastBuildDate>",
            b"</lastBuildDate><lastBuildDate>Mon, 14 Dec 2026 05:00:12 +0000</lastBuildDate>",
        )
    )
    if last_build_date == "bad-date":
        with pytest.raises(InvalidFeed):
            parse_feed(dup_built, r.source, "observe", at)


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"pub_date": "Mon, 14 Dec 2026 00:00:00"},
        {"pub_date": "Tue, 15 Dec 2026 00:00:00 -0500"},
        {"title": ""},
        {"link": ""},
        {"link": f"{ARXIV_LINK_BASE}/pdf/2612.00030"},
        {"link": f"{ARXIV_LINK_BASE}/abs/2612.99999"},
        {"link": f"{ARXIV_LINK_BASE}/abs/2612.00030v2", "version": 1},
        {"guid": "__OMIT__"},
        {"guid": "oai:arXiv.org:2612.00030"},
        {"guid": "oai:arXiv.org:2612.00030v0"},
        {"announce_type": None},
        {"announce_type": "withdrawn"},
        {"categories": ()},
    ],
)
def test_arxiv_invalid_or_missing_item_fields_are_held(make_run, bad_kwargs):
    at = datetime(2026, 12, 14, 18, tzinfo=JST)
    valid = arxiv_item("2612.00031", 1)
    bad = (
        arxiv_item("2612.00030", **bad_kwargs)
        if "version" in bad_kwargs
        else arxiv_item("2612.00030", 1, **bad_kwargs)
    )
    payload = arxiv_rss(bad, valid, pub_date="Mon, 14 Dec 2026 00:00:00 -0500")
    r = make_run(Reply(200, payload), purpose="observe", at=at)
    r.source = arxiv_source(r.source)
    batch = parse_feed(payload, r.source, "observe", at)
    assert batch.counts["held"] == 1 and batch.uncertain and len(batch.items) == 1
    out = r.tick()
    assert out.reason == "GAP_SUSPECTED"
    assert out.counts["held"] == 1 and out.counts["created"] == 1

    # Duplicate <arxiv:announce_type> in one item is also held.
    dup_announce = arxiv_rss(
        arxiv_item("2612.00032", 1).replace(
            "<arxiv:announce_type>new</arxiv:announce_type>",
            "<arxiv:announce_type>new</arxiv:announce_type><arxiv:announce_type>replace</arxiv:announce_type>",
        ),
        pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
    )
    dup_batch = parse_feed(dup_announce, r.source, "observe", at)
    assert dup_batch.counts["held"] == 1 and dup_batch.uncertain and not dup_batch.items


def test_arxiv_304_not_modified_and_retry_interval(make_run):
    # 15:00 JST and 18:00 JST fall on the same Eastern day; 304 is valid at 18:00 JST.
    day1_15 = datetime(2026, 12, 14, 15, tzinfo=JST)
    r = make_run(
        Reply(
            200,
            arxiv_rss(
                arxiv_item("2612.00040", 1),
                pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
            ),
            {"ETag": '"day1"'},
        ),
        Reply(304),
        Reply(
            200,
            arxiv_rss(
                arxiv_item("2612.00041", 1, pub_date="Tue, 15 Dec 2026 00:00:00 -0500"),
                pub_date="Tue, 15 Dec 2026 00:00:00 -0500",
            ),
            {"ETag": '"day2"'},
        ),
        Reply(304),
        purpose="observe",
        at=day1_15,
        hours=(15, 18),
        interval=3600,
    )
    r.source = arxiv_source(r.source, hours=(15, 18))

    first = r.tick()
    second = r.tick(3 * 3600)
    third = r.tick(21 * 3600)
    # Day 2 18:00 JST gets ETag '"day2"', Day 3 15:00 JST clears headers and rejects un-conditional 304.
    assert first.reason == "OK" and first.counts["created"] == 1
    assert second.reason == "NOT_MODIFIED" and second.counts["received"] == 0
    assert third.reason == "OK" and third.counts["created"] == 1
    assert r.transport.requests[:3] == [{}, {"If-None-Match": '"day1"'}, {}]

    # Skip Day 2 18:00, advance directly to Day 3 15:00 where headers are cleared for the new Eastern day.
    fourth = r.tick(24 * 3600)
    assert fourth.reason == "INVALID_FEED"
    assert r.transport.requests[3] == {}
    assert r.state()["last_success_slot"] == third.slot_id


def test_arxiv_503_retry_respects_min_interval_and_attempt_cap(make_run):
    at = datetime(2026, 12, 14, 18, tzinfo=JST)
    retry_run = make_run(
        Reply(503), Reply(503), Reply(503), purpose="observe", at=at, hours=(18,), interval=3600
    )
    retry_run.source = arxiv_source(retry_run.source, hours=(18,))
    assert retry_run.tick().status == "WAITING"
    assert retry_run.tick(2700).reason == "TOO_EARLY"
    assert retry_run.tick(900).attempt_no == 2
    assert retry_run.tick(3600).reason == "RETRY_LIMIT"
    assert len(retry_run.transport.requests) == 3


def test_arxiv_permission_expiry_and_block_stop_fetch(make_run, tmp_path):
    at = datetime(2026, 12, 14, 18, tzinfo=JST)
    r = make_run(Reply(403), purpose="observe", at=at)
    r.source = replace(arxiv_source(r.source), expires_at=millis(at))
    assert r.tick().reason == "SOURCE_DISABLED"
    assert not r.transport.requests

    # Registry expiration stops active() and fetch() without network access.
    payload = arxiv_rss(
        arxiv_item("2612.00050", 1, link="https://arxiv.org/abs/2612.00050"),
        pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
        channel_link="https://arxiv.org/",
    )
    clock = FixtureClock(at)
    catalog = Registry(
        tmp_path / "sources.local.json", clock, FixtureTransport(Reply(200, payload))
    )
    sid = catalog.command(
        dict(
            op="save",
            id="",
            revision=0,
            fields=dict(
                name="arXiv cs.CL",
                feed_url="https://rss.arxiv.org/rss/cs.CL",
                terms="https://info.arxiv.org/help/api/tou.html",
                reviewed_on="2026-12-14",
                expires_on="2026-12-14",
                allow_fetch=True,
                allow_metadata=True,
                hours_jst=[18],
                min_interval_s=3600,
                feed_kind="daily",
                issue_weekdays=[0, 1, 2, 3, 4],
            ),
        )
    )["id"]
    catalog.command(dict(op="test", id=sid, revision=catalog.view()["revision"], fields={}))
    catalog.command(dict(op="enable", id=sid, revision=catalog.view()["revision"], fields={}))
    (src,) = catalog.active()
    clock.advance(6 * 3600)  # 2026-12-15 00:00 JST -> expired
    assert catalog.view()["entries"][0]["status"] == "EXPIRED"
    assert not catalog.active() and not catalog.registered(clock.now())
    assert catalog.fetch(src, {}).reason == "SOURCE_DISABLED"
    assert len(catalog.transport.requests) == 1

    # HTTP 403 blocks subsequent scheduled collections (on a fresh source_id in the same observe table).
    r.source = replace(arxiv_source(r.source), source_id="arxiv_blocked", expires_at=None)
    assert r.tick().reason == "FETCH_REFUSED"
    assert r.tick(86400).status == "BLOCKED"
    assert len(r.transport.requests) == 1


def test_arxiv_observe_and_dev_isolation(make_run, request):
    # Observation accepts Dec 14..27 and excludes <= Dec 13 18:00 JST.
    obs_at = datetime(2026, 12, 14, 18, tzinfo=JST)
    obs_payload = arxiv_rss(
        arxiv_item("2612.00060", 1, pub_date="Sun, 13 Dec 2026 04:00:00 -0500"),
        arxiv_item("2612.00061", 1, pub_date="Mon, 14 Dec 2026 00:00:00 -0500"),
        pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
    )
    obs = make_run(Reply(200, obs_payload), purpose="observe", at=obs_at)
    obs.source = arxiv_source(obs.source)
    obs_out = obs.tick()
    assert obs.store.settings.purpose == "observe"
    assert obs.store.settings.table == "pjt03-local-observe"
    if request.config.getoption("--dynamodb-local"):
        assert re.fullmatch(r"pjt03-local-observe-test-[0-9a-f]{32}", obs.store.table)
    else:
        assert obs.store.table == "pjt03-local-observe"
    assert obs_out.counts["outside"] == 1 and obs_out.counts["created"] == 1
    with pytest.raises(ConfigError, match="PURPOSE_DENIED"):
        completed_items(obs.store, "fixture", obs_out.slot_id)

    # Dev allows only .invalid fixtures <= Dec 13 18:00 JST and verifies source_version in completed_items.
    dev_at = datetime(2026, 12, 13, 18, tzinfo=JST)
    dev_payload = arxiv_rss(
        arxiv_item(
            "2612.00062", 2, announce_type="replace", pub_date="Sun, 13 Dec 2026 04:00:00 -0500"
        ),
        pub_date="Sun, 13 Dec 2026 00:00:00 -0500",
        last_build_date="Sun, 13 Dec 2026 05:00:11 +0000",
    )
    dev = make_run(Reply(200, dev_payload), purpose="dev", at=dev_at)
    dev.source = replace(arxiv_source(dev.source), reviewed_on="2026-12-13")
    dev_out = dev.tick()
    assert dev_out.status == "DONE" and dev_out.counts["created"] == 1
    items = completed_items(dev.store, "fixture", dev_out.slot_id)
    assert len(items) == 1 and items[0]["source_version"] == "v2"

    # Real arxiv.org URL is rejected in dev mode with PURPOSE_DENIED and 0 requests.
    dev_live_url = make_run(purpose="dev", at=dev_at)
    dev_live_url.source = replace(
        arxiv_source(dev_live_url.source, feed_url="https://rss.arxiv.org/rss/cs.CL"),
        reviewed_on="2026-12-13",
    )
    assert dev_live_url.tick().reason == "PURPOSE_DENIED"
    assert not dev_live_url.transport.requests

    with pytest.raises(ConfigError, match="PURPOSE_DENIED"):
        check_observation(dev.store, dev.source, dev_at, dev_at)


def test_arxiv_titles_and_abstracts_not_leaked_in_logs_or_ui(
    make_run, monkeypatch, capsys, caplog, tmp_path
):
    at = datetime(2026, 12, 14, 18, tzinfo=JST)
    title_secret = "ARXIV_SECRET_TITLE_TOKEN"
    abstract_secret = "ARXIV_SECRET_ABSTRACT_TOKEN"
    author_secret = "ARXIV_SECRET_AUTHOR_TOKEN"

    payload = arxiv_rss(
        arxiv_item(
            "2612.00070",
            1,
            title=title_secret,
            abstract=abstract_secret,
            creator=author_secret,
            pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
        ),
        pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
    )
    r = make_run(Reply(200, payload), purpose="observe", at=at)
    r.source = arxiv_source(r.source)
    r.store.settings = Settings("local", "observe", LOCAL_ENDPOINT, False, False)

    out = dispatch({"scheduled_at": at.isoformat()}, r.collector, (r.source,))
    report = check_observation(r.store, r.source, at, at)
    stored = r.store.client.scan(TableName=r.store.table)["Items"]
    captured = capsys.readouterr()

    assert abstract_secret not in repr(stored)
    assert author_secret not in repr(stored)
    for text in (repr(out), repr(report), captured.out, captured.err, caplog.text):
        assert title_secret not in text
        assert abstract_secret not in text
        assert author_secret not in text

    # A04 probe hides observation-window titles and persists neither title nor abstract.
    probe_payload = arxiv_rss(
        arxiv_item(
            "2612.00070",
            1,
            title=title_secret,
            abstract=abstract_secret,
            creator=author_secret,
            pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
            link="https://arxiv.org/abs/2612.00070",
        ),
        pub_date="Mon, 14 Dec 2026 00:00:00 -0500",
        channel_link="https://arxiv.org/",
    )
    catalog = Registry(
        tmp_path / "sources.local.json",
        FixtureClock(at),
        FixtureTransport(Reply(200, probe_payload)),
    )
    sid = catalog.command(
        dict(
            op="save",
            id="",
            revision=0,
            fields=dict(
                name="arXiv cs.CL",
                feed_url="https://rss.arxiv.org/rss/cs.CL",
                terms="https://info.arxiv.org/help/api/tou.html",
                reviewed_on="2026-12-14",
                allow_fetch=True,
                allow_metadata=True,
                hours_jst=[18],
                min_interval_s=3600,
                feed_kind="daily",
                issue_weekdays=[0, 1, 2, 3, 4],
            ),
        )
    )["id"]
    probe = catalog.command(dict(op="test", id=sid, revision=catalog.view()["revision"], fields={}))
    assert probe["preview"]["hidden"] == 1 and probe["preview"]["articles"] == []
    assert title_secret not in repr(probe) + catalog.path.read_text()
    assert abstract_secret not in repr(probe) + catalog.path.read_text()

    # Unexpected exception carrying title/abstract text is redacted in dispatch logs and output.
    def boom(*args):
        raise RuntimeError(f"{title_secret} {abstract_secret}")

    r.transport = FixtureTransport()
    r.collector.transport = r.transport
    monkeypatch.setattr(r.transport, "get", boom)
    err_source = replace(r.source, source_id="arxiv_err")
    err_out = dispatch({"scheduled_at": at.isoformat()}, r.collector, (err_source,))
    err_cap = capsys.readouterr()
    assert err_out["results"][0]["reason"] == "UNEXPECTED"
    for text in (repr(err_out), err_cap.out, err_cap.err, caplog.text):
        assert title_secret not in text
        assert abstract_secret not in text


_AT = datetime(2026, 12, 14, 18, tzinfo=JST)
_PUB_DATE = "Mon, 14 Dec 2026 00:00:00 -0500"
_REAL_FEED = "https://rss.arxiv.org/rss/cs.CL"
_ORDINARY_ITEM = (
    "<item><title>Ordinary News Story</title>"
    "<link>https://news.example.invalid/posts/ordinary</link>"
    f"<pubDate>{_PUB_DATE}</pubDate><category>tech</category></item>"
)


def _generic_rss(*items: str, link: str, built: str, xmlns: str = "") -> bytes:
    ns = f" {xmlns}" if xmlns else ""
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"{ns}><channel>'
        f"<title>Generic Tech News</title><link>{link}</link>"
        f"<lastBuildDate>{built}</lastBuildDate>{''.join(items)}</channel></rss>"
    ).encode()


def _assert_held(
    source,
    bad_item: str,
    *,
    feed_url: str = ARXIV_FEED_URL,
    valid_id: str = "2612.00093",
    valid_base: str = ARXIV_LINK_BASE,
    categories: tuple[str, ...] = ("cs.CL",),
) -> dict:
    expected_url = f"{valid_base}/abs/{valid_id}"
    payload = arxiv_rss(bad_item, arxiv_item(valid_id, 1, link=expected_url, categories=categories))
    batch = parse_feed(payload, arxiv_source(source, feed_url=feed_url), "observe", _AT)
    assert batch.counts["received"] == 2 and batch.counts["held"] == 1 and batch.uncertain
    assert len(batch.items) == 1 and batch.items[0]["canonical_url"] == expected_url
    return batch.items[0]


def test_generic_feed_ignores_arxiv_markers(source):
    published_ms = millis(datetime.fromisoformat("2026-12-14T00:00:00-05:00"))
    payload = _generic_rss(
        "<item><title>Weekly arXiv Roundup</title>"
        "<link>https://news.example.invalid/posts/arxiv-roundup</link>"
        '<guid isPermaLink="false">oai:arXiv.org:2612.00080v1</guid>'
        f"<arxiv:announce_type>new</arxiv:announce_type><pubDate>{_PUB_DATE}</pubDate></item>",
        _ORDINARY_ITEM,
        link="https://arxiv.org/",
        built="Mon, 14 Dec 2026 05:00:11 +0000",
        xmlns='xmlns:arxiv="http://arxiv.org/schemas/atom"',
    )
    batch = parse_feed(payload, source, "observe", _AT)
    assert batch.counts["received"] == 2 and batch.counts["held"] == 0 and not batch.uncertain
    by_url = {item["canonical_url"]: item for item in batch.items}
    assert len(by_url) == 2
    for slug, title, cats in (
        ("arxiv-roundup", "Weekly arXiv Roundup", []),
        ("ordinary", "Ordinary News Story", ["tech"]),
    ):
        url = f"https://news.example.invalid/posts/{slug}"
        item, aid = by_url[url], digest(url.encode())
        assert not {"source_version", "announce_type", "date_kind"} & item.keys()
        assert item["version_id"] == digest(encoded([aid, title, published_ms, cats]))
        assert item["version_id"] == version_id(aid, title, published_ms, cats)
        assert item["version_id"] != version_id(aid, title, published_ms, cats, "v1")

    # Non-rss arxiv hostnames must not enable the arXiv profile.
    non_rss = parse_feed(
        payload, replace(source, feed_url="https://arxiv.org/rss/cs.CL"), "observe", _AT
    )
    assert len(non_rss.items) == 2 and not non_rss.uncertain
    assert all("source_version" not in item for item in non_rss.items)


def test_generic_feed_ignores_invalid_optional_last_build_date(source):
    payload = _generic_rss(
        _ORDINARY_ITEM, link="https://news.example.invalid/", built="not-a-valid-date"
    )
    batch = parse_feed(payload, source, "observe", _AT)
    assert batch.counts["received"] == 1 and batch.counts["held"] == 0 and not batch.uncertain
    assert batch.channel_built_at is None
    assert [i["canonical_url"] for i in batch.items] == [
        "https://news.example.invalid/posts/ordinary"
    ]


def test_arxiv_real_configured_url_accepts_canonical_synthetic_articles(source):
    payload = arxiv_rss(
        arxiv_item("2612.00081", 1, link="https://arxiv.org/abs/2612.00081v1"),
        arxiv_item("2612.00082", 1, link="https://arxiv.org:443/abs/2612.00082"),
        channel_link="https://arxiv.org/",
    )
    batch = parse_feed(payload, arxiv_source(source, feed_url=_REAL_FEED), "observe", _AT)
    assert batch.counts["received"] == 2 and batch.counts["held"] == 0 and not batch.uncertain
    assert {item["canonical_url"] for item in batch.items} == {
        "https://arxiv.org/abs/2612.00081",
        "https://arxiv.org/abs/2612.00082",
    }
    assert all(
        i["source_version"] == "v1"
        and i["announce_type"] == "new"
        and i["date_kind"] == "published"
        for i in batch.items
    )


@pytest.mark.parametrize(
    ("feed_url", "bad_base"),
    [
        (_REAL_FEED, "https://evil.example"),
        (_REAL_FEED, "https://arxiv.example.invalid"),
        (_REAL_FEED, "https://www.arxiv.org"),
        (_REAL_FEED, "http://arxiv.org"),
        (_REAL_FEED, "https://arxiv.org:8443"),
        (_REAL_FEED, "https://arxiv.org:80"),
        (ARXIV_FEED_URL, "https://arxiv.org"),
        (ARXIV_FEED_URL, "https://other.example.invalid"),
        (ARXIV_FEED_URL, "http://arxiv.example.invalid"),
        (ARXIV_FEED_URL, "https://arxiv.example.invalid:8443"),
    ],
    ids=[
        "real-evil",
        "real-synth",
        "real-www",
        "real-http",
        "real-8443",
        "real-80",
        "synth-real",
        "synth-other",
        "synth-http",
        "synth-8443",
    ],
)
def test_arxiv_wrong_host_scheme_or_port_is_held_preserving_sibling(source, feed_url, bad_base):
    valid_base = "https://arxiv.org" if feed_url == _REAL_FEED else ARXIV_LINK_BASE
    bad = arxiv_item("2612.00090", 1, link=f"{bad_base}/abs/2612.00090")
    _assert_held(source, bad, feed_url=feed_url, valid_id="2612.00091", valid_base=valid_base)


@pytest.mark.parametrize(
    ("paper_id", "guid_ver", "link_ver"),
    [
        ("\u0662\u0666\u0661\u0662.\u0660\u0660\u0660\u0660\u0661", None, None),
        ("\uff12\uff16\uff11\uff12.\uff10\uff10\uff10\uff10\uff11", None, None),
        ("cs/\u0660\u0665\u0660\u0661\u0660\u0660\u0661", None, None),
        ("2612.00092", "v1\u0662", "v1\u0662"),
        ("2612.00092", "v1", "v1\u0662"),
    ],
    ids=["arabic-id", "fullwidth-id", "legacy-arabic-id", "arabic-ver-both", "arabic-ver-link"],
)
def test_arxiv_non_ascii_id_and_version_digits_are_held(source, paper_id, guid_ver, link_ver):
    guid = f"oai:arXiv.org:{paper_id}{guid_ver}" if guid_ver else None
    link = f"{ARXIV_LINK_BASE}/abs/{paper_id}{link_ver}" if link_ver else None
    _assert_held(source, arxiv_item(paper_id, 1, guid=guid, link=link))


@pytest.mark.parametrize(
    ("tag", "extra"),
    [
        ("title", "<title>Second Title</title>"),
        ("link", f"<link>{ARXIV_LINK_BASE}/abs/2612.00094</link>"),
        ("link", "<link>https://evil.example/abs/2612.00094</link>"),
        ("pubDate", f"<pubDate>{_PUB_DATE}</pubDate>"),
        ("guid", '<guid isPermaLink="false">oai:arXiv.org:2612.00094v1</guid>'),
        ("arxiv:announce_type", "<arxiv:announce_type>replace</arxiv:announce_type>"),
    ],
    ids=["title", "link-same", "link-other", "pubDate", "guid", "announce_type"],
)
def test_arxiv_duplicate_singleton_fields_preserve_valid_sibling(source, tag, extra):
    bad = arxiv_item("2612.00094", 1).replace(f"</{tag}>", f"</{tag}>{extra}", 1)
    assert bad.count(f"</{tag}>") == 2
    item = _assert_held(source, bad, valid_id="2612.00095", categories=("cs.LG", "cs.CL"))
    assert item["categories"] == ["cs.CL", "cs.LG"]


@pytest.mark.parametrize("tag", ["title", "link", "pubDate"])
def test_arxiv_missing_singleton_fields_preserve_valid_sibling(source, tag):
    bad = re.sub(rf"<{tag}\b[^>]*>.*?</{tag}>", "", arxiv_item("2612.00094", 1), count=1)
    assert f"<{tag}" not in bad
    item = _assert_held(source, bad, valid_id="2612.00095", categories=("cs.LG", "cs.CL"))
    assert item["categories"] == ["cs.CL", "cs.LG"]


def test_arxiv_duplicate_channel_pub_date_rejected(make_run):
    dup = b"</pubDate><pubDate>" + _PUB_DATE.encode() + b"</pubDate><lastBuildDate>"
    bad_synth = arxiv_rss(arxiv_item("2612.00096", 1)).replace(b"</pubDate><lastBuildDate>", dup, 1)
    r = make_run(Reply(200, bad_synth), purpose="observe", at=_AT)
    r.source = arxiv_source(r.source)
    with pytest.raises(InvalidFeed):
        parse_feed(bad_synth, r.source, "observe", _AT)
    out = r.tick()
    assert out.status == "FAILED" and out.reason == "INVALID_FEED"

    bad_real = arxiv_rss(
        arxiv_item("2612.00096", 1, link="https://arxiv.org/abs/2612.00096"),
        channel_link="https://arxiv.org/",
    ).replace(b"</pubDate><lastBuildDate>", dup, 1)
    with pytest.raises(InvalidFeed):
        parse_feed(bad_real, arxiv_source(r.source, feed_url=_REAL_FEED), "observe", _AT)
