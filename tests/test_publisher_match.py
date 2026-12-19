"""Only fictional releases and local responses."""

import json

import pytest
from test_early_discovery import services
from test_early_operations import isolated as isolated
from test_operations import call, wake
from test_operations import env as env

from pjt03.common.config import Hold
from pjt03.daily import early
from pjt03.discovery.matching import matches
from pjt03.discovery.primary import _page
from pjt03.discovery.publishers import RESEARCH_POSTS, Publication
from pjt03.discovery.suggestions import prioritize
from pjt03.discovery.types import Invalid
from pjt03.operations import discovery, worker

URL = "https://lab.example.org/blog/summer"
AT = "2026-12-16T05:00:00Z"
MODEL = Publication("Meta", "Summer Rain", "1.0", "Example/Summer-Rain-1.0-5B")


def page():
    title = "Summer Rain 1.0: A new local model"
    article = dict(
        url=URL,
        headline=title,
        mainEntityOfPage=URL,
        datePublished=AT,
        publisher={"@type": "Organization", "name": "Meta AI"},
        description="Summer Rain 1.0 is a 5-billion-parameter dense multimodal language model that achieves best-in-class agentic and coding performance on a Mac or PC with a single consumer GPU.",
    )
    article.update({"@type": "BlogPosting", "@context": "https://schema.org"})
    return (
        f'<link rel="canonical" href="{URL}"><meta property="article:published_time" content="{AT}">'
        f'<script type="application/ld+json">{json.dumps(article)}</script>'
        f'<h1><span>{title}</span></h1><a href="{MODEL.model}">model</a>'
    ).encode()


def hint(title):
    return dict(
        title=title,
        url="https://huggingface.co/" + title,
        id=title,
        reviewable=True,
        verified=False,
        reason="EVIDENCE_REQUIRED",
        routes=["hf_hub"],
    )


def test_prefer_verified_repository_over_copies(monkeypatch):
    monkeypatch.setitem(RESEARCH_POSTS, URL, MODEL)
    base = hint(MODEL.repository)
    fork = hint("AAA/Summer-Rain-1.0-5B-FT")
    copy = hint("AAA/Summer-Rain-1.0-5B")
    other = hint("ABC/Summer-Rain-1.0-50B")
    items = [fork, copy, other, base]
    result = prioritize(items, set())
    assert [i["title"] for i in result if "priority" in i] == [base["title"], other["title"]]
    assert [i["title"] for i in result[2:]] == [fork["title"], copy["title"]]
    assert "priority" not in next(
        i for i in prioritize(items, {base["id"]}) if i["id"] == base["id"]
    )
    assert not any("priority" in i for i in items)


def test_page_and_hub_automatic_match(monkeypatch):
    monkeypatch.setitem(RESEARCH_POSTS, URL, MODEL)
    rule = dict(
        page=True,
        feed=URL,
        prefix="https://lab.example.org/blog/",
        issuer="Meta",
        product=MODEL.product,
        hub_org="",
    )
    now = early.START.replace(hour=17)
    day = now.date().replace(day=17)
    base = hint(MODEL.repository)
    fork = hint(MODEL.repository + "-GGUF")
    assert matches(rule, [fork], page(), day, now) == []
    (match,) = matches(rule, [base, fork], page(), day, now)
    assert match["ids"] == [base["id"]] and match["date"] == "2026-12-16"
    for phrase in (
        b"Meta AI",
        b"single consumer",
        b"5-billion",
        b"published_time",
        b"canonical",
        MODEL.model.encode(),
        b"Summer Rain 1.0:",
    ):
        with pytest.raises(Invalid):
            _page(page().replace(phrase, b"other"), URL, "Meta")


def test_preparation_is_single_use_and_never_publishes(isolated, monkeypatch):
    store, clock = isolated
    calls, get, search = services(isolated, monkeypatch)
    assert wake(isolated) == "WAITING"
    view = call(isolated, "admin/discovery")
    item = next(i for i in view["items"] if i["routes"] == ["hf_hub"])
    post = Publication("Example", "Rain", "1.0", item["title"])
    monkeypatch.setitem(RESEARCH_POSTS, URL, post)
    # Test the ledger and worker with the same fictional facts as the mock editor.
    from test_discovery_pipeline import URL as fixture

    from pjt03.discovery import primary

    payload = get.side_effect(fixture, ())
    get.side_effect = lambda *a, **kw: payload
    monkeypatch.setattr(primary, "_research_metadata", lambda data, *a: primary._page(data))
    board = store.get(discovery.BOARD, view["day"])
    for i in board["view"]["items"]:
        i.pop("first_seen", None)
    store.commit(board)
    restored = call(isolated, "admin/discovery")
    assert next(i for i in restored["items"] if i["id"] == item["id"])["priority"] == 1
    args = dict(
        day=view["day"],
        ids=[item["id"]],
        official=URL,
        issuer=post.issuer,
        product=post.product,
        release=post.release,
        change="Release",
        date="2026-12-16",
        feed="",
        basis=URL,
        draft_basis=post.model,
        draft=True,
        confirmed=True,
        interval=300,
    )
    with pytest.raises(Hold):
        discovery.register(store, clock, dict(args, release="1.1"))
    discovery.register(store, clock, args)
    req = store.get(discovery.BOARD, view["day"])["requests"][0]
    event = dict(action="prepare_release", approval=req["rights"]["approval"])
    clock.at = early.START.replace(hour=17, minute=24)
    with pytest.raises(Hold):
        worker.execute(store, clock, dict(event, approval="unknown"), lane="job")
    result = worker.execute(store, clock, event, lane="job")
    assert result["state"] == "DRAFT_REVIEW", result
    assert worker.execute(store, clock, event, lane="job")["state"] == "ALREADY_CLAIMED"
    assert calls.count("article") == 1 and get.call_count == 4 and search.call_count == 2
    assert not call(isolated, "v1/news")["items"]
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    assert len(call(isolated, "admin/desk")["articles"]) == 2
    assert get.call_count == 4 and calls.count("article") == 2
    assert not call(isolated, "v1/news")["items"]
