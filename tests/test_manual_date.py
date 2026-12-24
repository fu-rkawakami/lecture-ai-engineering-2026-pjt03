from datetime import date, timedelta

import pytest
from test_early_operations import isolated as isolated
from test_operations import call
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict
from pjt03.operations import manual
from pjt03.reader.contract import ApiError


def test_owner_starts_empty_and_stays_on_the_same_date(isolated):
    store, clock = isolated
    clock.at += timedelta(days=8)
    grant = store.get("SETUP", "READY")["grant"]
    store.commit(
        dict(pk="NEWS", sk="old", grant=grant),
        dict(pk="NIGHT", sk="2026-12-18", grant=grant, state="DONE"),
        dict(pk="ISSUE", sk="2026-12-18", grant=grant),
    )
    manual.start(store, clock, "owner")
    original = store.get(*manual.KEY)
    with pytest.raises(Conflict):
        manual.start(store, clock, "owner")
    for _ in range(2):
        assert call(isolated, "v1/session")["manual_day"] == "2026-12-18"
        page = call(isolated, "v1/news")
        assert page["issue_day"] == "2026-12-18" and page["status"] == "PENDING"
        assert page["items"] == [] and page["total"] == 0
        desk = call(isolated, "admin/desk")
        assert desk["manual_day"] == "2026-12-18" and not desk["articles"]
        assert "insights" not in desk and desk["metrics"]["published"] == 0
        assert not call(isolated, "admin/products/desk")["items"]
        clock.at += timedelta(days=1)
    for path in [
        "admin/early-report",
        "admin/products/rehearsal",
        "admin/pilot/desk",
        "v1/news/old",
    ]:
        with pytest.raises(ApiError):
            call(isolated, path)
    with pytest.raises(ApiError):
        call(isolated, "admin/desk", query="day=2026-12-19")
    with pytest.raises(ApiError):
        call(isolated, "admin/decision", body={"action": "approve"})
    with pytest.raises(ApiError):
        call(isolated, "admin/desk", user="reader")
    assert store.get(*manual.KEY) == original
    assert store.get("NEWS", "old") and store.get("ISSUE", "2026-12-18")
    run = manual.current(store, clock, "owner")
    with pytest.raises(ApiError):
        manual.advance(store, clock, "owner", date(2026, 12, 20))
    manual.advance(store, clock, "owner", date(2026, 12, 19))
    with pytest.raises(ApiError):
        manual.advance(store, clock, "owner", date(2026, 12, 19))
    with pytest.raises(ApiError):
        run.dashboard()
    assert call(isolated, "admin/desk")["manual_day"] == "2026-12-19"
    store.commit(dict(store.get(*manual.KEY), expires_at=1))
    with pytest.raises(ApiError):
        call(isolated, "v1/news")


def test_collection_freezes_inputs_not_decisions(isolated):
    from pjt03.daily.desk import minute
    from pjt03.operations.manual_collection import ARCHIVE, BULLETINS, freeze

    store, clock = isolated
    manual.start(store, clock, "owner")
    run = manual.current(store, clock, "owner")
    day = run.day
    revision = store.get("SETUP", "READY")["revision"]
    options = dict(setup_revision=revision, expires_at=run.marker["expires_at"] - 60)
    note = dict(
        ref="a",
        day=str(day),
        when=minute(day, 18, 3).isoformat(),
        title="test",
        url="https://example.org/",
        version="1",
    )
    groups = {k: [] for k in ARCHIVE | BULLETINS}
    groups["gcp"] = [note, note, dict(note, ref="b", when=minute(day, 18, 4).isoformat())]
    groups["durability"] = [dict(ref="old", day="2026-12-02"), dict(ref="ok", day=str(day))]
    with pytest.raises(ApiError):
        freeze(run, day + timedelta(days=1), groups, **options)
    with pytest.raises(ApiError):
        freeze(run, day, dict(groups, gcp=[dict(note, facts="private")]), **options)
    with pytest.raises(Conflict):
        freeze(run, day, groups, **dict(options, setup_revision=revision + 1))
    freeze(run, day, groups, **options)
    with pytest.raises(ApiError):
        freeze(run, day, groups, **options)
    desk = call(isolated, "admin/desk")
    (report,) = desk["collections"]
    assert report["day"] == str(day) == desk["manual_day"]
    assert [(s["count"], s["kept"]) for s in report["feeds"] if s["count"]] == [(2, 1), (3, 1)]
    counted = [s["excluded"] for s in report["feeds"] if s["count"]]
    assert counted == [
        dict(outside=1, undated=0, duplicate=0),
        dict(outside=1, undated=0, duplicate=1),
    ]
    assert "example.org" not in str(report)
    assert not desk["articles"] and "insights" not in desk
    assert call(isolated, "v1/news")["items"] == []
    assert manual.current(store, clock, "owner").desk().now() == minute(day, 18, 3)
    manual.advance(store, clock, "owner", day + timedelta(days=1))
    assert call(isolated, "admin/desk")["collections"] == [report]


def test_collection_counts_only_first_exclusion_and_validates_legacy(isolated):
    from pjt03.common.config import digest, encoded
    from pjt03.operations import manual_collection as mc

    store, clock = isolated
    manual.start(store, clock, "owner")
    run = manual.current(store, clock, "owner")
    day = run.day
    entry = dict(ref="kept", day=str(day - timedelta(days=6)))
    entries = [entry, entry, dict(ref="unknown", day=None), dict(ref="old", day="2026-12-11")]
    batch = mc._batch(day, "durability", entries)
    counts = dict(outside=1, undated=1, duplicate=1)
    assert batch.pop("excluded") == counts
    assert batch == dict(count=4, items=[entry])
    assert mc._breakdown(batch, dict(counts, outside=0)) is None
    assert mc._breakdown(batch, dict(counts, outside=-1, duplicate=3)) is None
    row = dict(
        sk=mc._key(run, day),
        grant=run.permit.grant,
        groups={"durability": batch},
        expires_at=run.marker["expires_at"] - 60,
    )
    assert mc._legacy_counts(run, row) == {}
    extra = dict(
        pk="OWNER_PRODUCTS",
        sk=row["sk"] + "#EXCLUSIONS",
        grant=row["grant"],
        expires_at=row["expires_at"],
        snapshot=digest(encoded(row)),
        counts={"durability": counts},
    )
    store.commit(extra, active_grant=run.permit.grant)
    assert mc._legacy_counts(run, row) == extra["counts"]
    assert mc._legacy_counts(run, dict(row, revision=2)) == {}


def test_search_refresh_isolated_once_before_selection(isolated):
    from pjt03.common.config import digest, encoded
    from pjt03.discovery.types import Hit
    from pjt03.operations import manual_collection as mc
    from pjt03.operations import manual_search as search

    store, clock = isolated
    manual.start(store, clock, "owner")
    run = manual.current(store, clock, "owner")
    day = run.day
    revision = store.get("SETUP", "READY")["revision"]
    groups = {k: [] for k in mc.ARCHIVE | mc.BULLETINS}
    groups["hf_hub"] = [dict(ref="ok", day=str(day))]
    mc.freeze(run, day, groups, setup_revision=revision, expires_at=run.marker["expires_at"] - 60)
    run = manual.current(store, clock, "owner")
    key = ("OWNER_PRODUCTS", mc._key(run, day))
    original = store.get(*key)
    hits = [Hit("web_search", "https://example.org/a", "Test", "https://example.org/a")]
    batches = {}
    for language in ["ja", "en"]:
        q = search.query(day, language)
        assert "2026-12-17T16:00:00+09:00" in q and "2026-12-18T16:00:00+09:00" in q
        batches[language] = dict(status="DONE", query_hash=digest(q.encode()), hits=hits)

    def apply(r, data):
        search.complete(
            r, day, results=data, snapshot=digest(encoded(store.get(*key))), setup_revision=revision
        )

    for wrong in (
        {"ja": batches["ja"]},
        dict(batches, en=dict(batches["en"], status="HELD")),
        dict(batches, en=batches["ja"]),
    ):
        with pytest.raises(ApiError):
            apply(run, wrong)
    assert original == store.get(*key)
    apply(run, batches)
    fresh = manual.current(store, clock, "owner")
    assert fresh.day == day
    record = store.get(*key)
    assert record["groups"]["web_search"]["count"] == 1
    assert record["groups"]["hf_hub"] == original["groups"]["hf_hub"]
    assert "example.org" not in str(record)
    with pytest.raises(ApiError):
        apply(fresh, batches)


def test_search_output_limit_is_visible_and_independent_of_feeds(isolated):
    from pjt03.common.config import digest, encoded
    from pjt03.operations import manual_collection as mc
    from pjt03.operations import manual_search as search

    store, clock = isolated
    manual.start(store, clock, "owner")
    run = manual.current(store, clock, "owner")
    day = run.day
    revision = store.get("SETUP", "READY")["revision"]
    groups = {k: [] for k in mc.ARCHIVE | mc.BULLETINS}
    groups["hf_hub"] = [dict(ref="ok", day=str(day))]
    mc.freeze(run, day, groups, setup_revision=revision, expires_at=run.marker["expires_at"] - 60)
    run = manual.current(store, clock, "owner")
    snapshot = digest(encoded(store.get("OWNER_PRODUCTS", mc._key(run, day))))
    results = {}
    for lang in ("en", "ja"):
        q = search.query(day, lang, focused=True)
        assert q != search.query(day, lang)
        results[lang] = dict(
            status="INCOMPLETE_MAX_OUTPUT_TOKENS", query_hash=digest(q.encode()), hits=[]
        )
    search.complete(
        run, day, focused=True, results=results, snapshot=snapshot, setup_revision=revision
    )
    report = call(isolated, "admin/desk")["collections"][0]
    assert report["search_incomplete"] == ["ja", "en"]
    assert sum(f["kept"] for f in report["feeds"]) == 1


def test_additional_search_does_not_change_selection_or_invent_an_article(isolated):
    from pjt03.common.config import digest, encoded
    from pjt03.discovery.runs import hit_key
    from pjt03.discovery.types import Hit
    from pjt03.operations import manual_collection as mc
    from pjt03.operations import manual_search as search

    store, clock = isolated
    manual.start(store, clock, "owner")
    run = manual.current(store, clock, "owner")
    day = run.day
    rev = store.get("SETUP", "READY")["revision"]
    mc.freeze(
        run,
        day,
        {name: [] for name in mc.ARCHIVE | mc.BULLETINS},
        setup_revision=rev,
        expires_at=run.marker["expires_at"] - 60,
    )
    run = manual.current(store, clock, "owner")
    key = ("OWNER_PRODUCTS", mc._key(run, day))
    results = {
        lang: dict(
            query_hash=digest(search.query(day, lang).encode()),
            status="INCOMPLETE_MAX_OUTPUT_TOKENS",
            hits=[],
        )
        for lang in ("ja", "en")
    }
    search.complete(
        run, day, results=results, snapshot=digest(encoded(store.get(*key))), setup_revision=rev
    )
    run = manual.current(store, clock, "owner")
    original = store.get(*key)
    hit = Hit("web_search", "https://example.org/item", "Test", "https://example.org/item")
    follow = {
        lang: dict(
            query_hash=digest(search.query(day, lang, focused=True).encode()),
            status="DONE",
            hits=[hit],
        )
        for lang in ("ja", "en")
    }
    options = dict(results=follow, snapshot=digest(encoded(original)), setup_revision=rev)
    with pytest.raises(ApiError):
        search.supplement(run, day, **options, excluded={})
    search.supplement(run, day, **options, excluded={hit_key(hit): "unverified"})
    with pytest.raises(Conflict):
        search.supplement(run, day, **options, excluded={hit_key(hit): "unverified"})
    assert original == store.get(*key)
    report = mc.reports(run)[0]
    assert sum(f["kept"] for f in report["feeds"]) == 1
    assert "review" not in report and "example.org" not in str(report)
    stats = dict(staged=0, reasons=[])
    sample = dict(review=stats, feeds=[])
    mc._supplement(run, original, sample)
    assert sample["review"]["reasons"][0]["count"] == 1 and stats["reasons"] == []
    stale = dict(review=stats, feeds=[])
    mc._supplement(run, dict(original, revision=1234), stale)
    assert not stale["feeds"]
