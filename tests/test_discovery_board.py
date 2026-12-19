from datetime import date
from types import SimpleNamespace

from pjt03.discovery.board import project
from pjt03.discovery.pipeline import reference
from pjt03.discovery.types import Hit

EXPECTED_ROUTES = ["arxiv", "durability", "hf_hub", "web_search"]
OUT_KEYS = {"day", "enabled", "total", "routes", "items"}
ROUTE_KEYS = {"id", "status", "observed_at", "data_through", "count", "held", "reason"}
ITEM_KEYS = {"id", "title", "routes", "url", "verified", "reason", "attribution"}


def _hit(route, eid, title, *, day=None, attribution="", rank=None):
    return Hit(
        route,
        eid,
        title,
        f"https://example.org/{route}/{eid}",
        kind="unknown",
        day=day,
        attribution=attribution,
        rank=rank,
    )


def _res(
    route, status, items=(), *, slot="main", observed_at=1000, data_through="2026-12-16", reason=""
):
    return SimpleNamespace(
        route=route,
        slot=slot,
        status=status,
        observed_at=observed_at,
        data_through=data_through,
        items=tuple(items),
        reason=reason,
    )


def _batch(results=(), held=None, events=(), references=None, paper_holds=0):
    return SimpleNamespace(
        results=tuple(results),
        held=held or {},
        events=tuple(events),
        references=references or {},
        paper_holds=paper_holds,
    )


def test_empty_disabled_routes_and_exact_schema():
    out = project(_batch(results=[_res("arxiv", "EMPTY", reason="none")]), date(2026, 12, 16), ())
    assert set(out) == OUT_KEYS
    assert out["day"] == "2026-12-16"
    assert out["enabled"] is False
    assert out["total"] == 0
    assert out["items"] == []
    assert [r["id"] for r in out["routes"]] == EXPECTED_ROUTES
    assert all(set(r) == ROUTE_KEYS for r in out["routes"])
    arxiv, *optional = out["routes"]
    assert arxiv["status"] == "EMPTY" and arxiv["observed_at"] == 1000
    assert all(
        r["status"] == "DISABLED"
        and r["observed_at"] is None
        and r["count"] == 0
        and r["held"] == 0
        for r in optional
    )


def test_verified_events_dedup_grouping_and_stable_unverified_id():
    day = date(2026, 12, 16)
    h1 = _hit("hf_hub", "m1", "Model One", attribution="HF Org", rank=2)
    h2 = _hit("web_search", "w1", "Model One Post", attribution="Web News", rank=1)
    h3 = _hit("web_search", "w2", "Unverified Note", attribution="Blog", rank=3)
    evt = SimpleNamespace(
        event_id="evt-1",
        lead=SimpleNamespace(title="Model One Launch", url="https://example.org/launch"),
    )
    batch = _batch(
        results=[_res("hf_hub", "DONE", [h1]), _res("web_search", "DONE", [h2, h3])],
        held={reference(h3): "EVIDENCE_REQUIRED"},
        events=[evt],
        references={"evt-1": (reference(h1), reference(h2))},
    )
    out = project(batch, day, ("hf_hub", "web_search"))
    out2 = project(batch, day, ("hf_hub", "web_search"))
    assert out["enabled"] is True and out["total"] == 2 and len(out["items"]) == 2
    assert all(set(item) == ITEM_KEYS for item in out["items"])
    ver, held = out["items"]
    assert ver["id"] == "evt-1" and ver["verified"] is True
    assert ver["url"] == "https://example.org/launch"
    assert set(ver["routes"]) == {"hf_hub", "web_search"}
    assert "HF Org" in ver["attribution"] and "Web News" in ver["attribution"]
    assert held["verified"] is False and held["reason"] == "EVIDENCE_REQUIRED"
    assert held["url"] == "https://example.org/web_search/w2"
    assert isinstance(held["id"], str) and held["id"] and held["id"] == out2["items"][1]["id"]


def test_durability_window_keeps_verified_and_counts_unique_refs():
    day = date(2026, 12, 16)
    h_old_ver = _hit("durability", "d0", "Old Verified", day="2026-11-01")
    h_in_lo = _hit("durability", "d1", "Edge Old", day="2026-12-13", rank=2)
    h_in_hi = _hit("durability", "d2", "Edge New", day="2026-12-16", rank=1)
    h_in_dup = _hit("durability", "d2", "Edge New", day="2026-12-16", rank=9)
    h_too_old = _hit("durability", "d3", "Too Old", day="2026-12-12")
    h_future = _hit("durability", "d4", "Future", day="2026-12-17")
    evt = SimpleNamespace(
        event_id="evt-d", lead=SimpleNamespace(title="Old Verified", url="https://example.org/d0")
    )
    held = {reference(h): "EVIDENCE_REQUIRED" for h in (h_in_lo, h_in_hi, h_too_old, h_future)}
    batch = _batch(
        results=[
            _res("durability", "DONE", [h_old_ver, h_in_lo, h_in_hi, h_in_dup, h_too_old, h_future])
        ],
        held=held,
        events=[evt],
        references={"evt-d": (reference(h_old_ver),)},
    )
    out = project(batch, day, ("durability",))
    dur = out["routes"][1]
    assert dur["id"] == "durability" and dur["count"] == 5 and dur["held"] == 2
    assert dur["dated_count"] == 2  # duplicate, future, old and date-less hits do not add up
    assert project(batch, day, ("durability",), limit=1)["routes"][1]["dated_count"] == 2
    assert out["total"] == 3
    assert {item["title"] for item in out["items"]} == {"Old Verified", "Edge Old", "Edge New"}


def test_route_statuses_partial_pending_held_and_paper_holds():
    h_ax = _hit("arxiv", "a1", "Paper One", rank=1)
    h_hf = _hit("hf_hub", "m1", "Model", rank=1)
    h_ws = _hit("web_search", "w1", "News", rank=1)
    batch = _batch(
        results=[
            _res("arxiv", "DONE", [h_ax]),
            _res("durability", "RUNNING", []),
            _res("hf_hub", "DONE", [h_hf], slot="s1"),
            _res("hf_hub", "INVALID_RESPONSE", [], slot="s2", reason="bad json"),
            _res("web_search", "HELD", [h_ws]),
        ],
        held={reference(h): "EVIDENCE_REQUIRED" for h in (h_ax, h_hf, h_ws)},
        paper_holds=4,
    )
    out = project(batch, date(2026, 12, 16), ("durability", "hf_hub", "web_search"))
    by_id = {r["id"]: r for r in out["routes"]}
    assert by_id["arxiv"]["status"] == "DONE" and by_id["arxiv"]["held"] == 5
    assert by_id["durability"]["status"] == "PENDING"
    assert by_id["hf_hub"]["status"] == "PARTIAL"
    assert by_id["web_search"]["status"] == "HELD"


def test_cap_100_prioritizes_verified_and_product_news_over_arxiv():
    h_ver = _hit("web_search", "w0", "Verified Launch", rank=5)
    h_news = _hit("web_search", "w1", "Product News", rank=1)
    ax_hits = [_hit("arxiv", f"a{i}", f"Paper {i}", rank=i) for i in range(105)]
    evt = SimpleNamespace(
        event_id="evt-cap",
        lead=SimpleNamespace(title="Verified Launch", url="https://example.org/v"),
    )
    held = {reference(h): "EVIDENCE_REQUIRED" for h in [h_news, *ax_hits]}
    batch = _batch(
        results=[_res("arxiv", "DONE", ax_hits), _res("web_search", "DONE", [h_ver, h_news])],
        held=held,
        events=[evt],
        references={"evt-cap": (reference(h_ver),)},
    )
    out = project(batch, date(2026, 12, 16), ("web_search",))
    assert out["total"] == 107 and len(out["items"]) == 100
    assert out["items"][0]["id"] == "evt-cap" and out["items"][0]["verified"] is True
    news_idx = next(i for i, item in enumerate(out["items"]) if item["title"] == "Product News")
    first_ax_idx = next(i for i, item in enumerate(out["items"]) if item["routes"] == ["arxiv"])
    assert 0 < news_idx < first_ax_idx
    by_id = {r["id"]: r for r in out["routes"]}
    assert by_id["arxiv"]["count"] == 105 and by_id["arxiv"]["held"] == 105
