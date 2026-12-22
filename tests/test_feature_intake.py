from datetime import date

import pytest
from test_early_operations import isolated as isolated
from test_operations import env as env
from test_owner_products import ITEM

from pjt03.common.config import digest, encoded
from pjt03.editorial.selection import Hold
from pjt03.operations import feature_intake as fi
from pjt03.operations import products

DAY = date(2026, 12, 23)


def issue(isolated):
    store, clock = isolated
    clock.at = clock.at.replace(day=22, hour=22)
    binding = store.get("SETUP", "READY")
    binding["discovery_plan"] = {"synthetic": True}
    store.commit(binding)
    cards = [
        dict(
            ITEM,
            date="2026-12-21",
            name=f"Demo {i}",
            sources={"Shopify": f"https://www.shopify.com/news/fiction-{i}"},
        )
        for i in range(5)
    ]
    leads = [
        dict(
            id=str(i),
            url=a["sources"]["Shopify"],
            routes=["web_search"],
            verified=False,
            reviewable=True,
            reason="EVIDENCE_REQUIRED",
        )
        for i, a in enumerate(cards)
    ]
    leads += [
        dict(id=str(i), routes=["hf_hub"], url=f"https://huggingface.co/example/test-{i}")
        for i in range(5, 50)
    ]
    board = dict(
        pk="DISCOVERY_BOARD",
        sk=str(DAY),
        grant=binding["grant"],
        plan=digest(encoded(binding["discovery_plan"])),
        view={"items": leads},
        expires_at=int(clock.at.timestamp()) + 300,
    )
    store.commit(board)
    return cards, board


def test_only_visible_versions_count(isolated):
    store, clock = isolated
    cards, board = issue(isolated)
    p = fi.preview(store, clock, "owner", DAY, cards)
    assert not store.get(products.PK, products.SK)
    assert len(p["matches"]) == 5 and p["total"] == 50
    # Independently stage each synthetic draft. The preflight itself never publishes.
    row = products.batch(cards[:3], "owner", board["grant"], clock.at)
    row["records"].update(products.batch(cards[3:], "owner", board["grant"], clock.at)["records"])
    store.commit(row)

    def count():
        visible = products.route(store, clock, "owner", "GET", "read", {})["items"]
        return fi.published(p, [i["id"] for i in visible] + ["unrelated"])

    def decide(key, action):
        version = store.get(products.PK, products.SK)["revision"]
        products.route(
            store,
            clock,
            "owner",
            "POST",
            "decision",
            dict(id=key, action=action, confirmed=True, version=version),
        )

    assert count()["published"] == 0
    for n, key in enumerate(p["matches"].values(), 1):
        decide(key, "approve")
        assert count() == dict(total=50, published=n, target_met=n == 5)
    decide(key, "withdraw")
    assert count() == dict(total=50, published=4, target_met=False)
    with pytest.raises(Hold):
        fi.preview(store, clock, "owner", DAY, cards)
    assert store.get("DISCOVERY_BOARD", str(DAY))["view"] == board["view"]


@pytest.mark.parametrize(
    "case", ["unknown", "issuer", "older", "duplicate", "expired", "plan", "paused"]
)
def test_intake_rejects_entire_batch(isolated, case):
    store, clock = isolated
    cards, _ = issue(isolated)
    if case == "unknown":
        cards[-1]["sources"]["Shopify"] += "x"
    if case == "issuer":
        cards[-1]["sources"] = {"GitHub": cards[-1]["sources"]["Shopify"]}
    if case == "older":
        cards[-1]["date"] = "2026-12-20"
    if case == "duplicate":
        cards[-1] = cards[0]
    if case == "expired":
        clock.advance(300)
    if case in ("plan", "paused"):
        binding = store.get("SETUP", "READY")
        if case == "paused":
            binding["paused"] = True
        else:
            binding["discovery_plan"] = {"other": True}
        store.commit(binding)
    with pytest.raises(Hold):
        fi.preview(store, clock, "owner", DAY, cards)
    assert not store.get(products.PK, products.SK)


def test_links_are_hints_only(isolated):
    _, board = issue(isolated)
    items = board["view"]["items"]
    board["requests"] = [dict(ids=["0"])]
    items[1]["verified"] = True
    items[2]["url"] = "https://www.shopify.com.invalid/news/fake"
    items.append(dict(items[3], id="new", url=items[3]["url"] + "/"))
    assert not fi.candidates(board, {items[4]["url"]})
    assert not fi.published({"total": 0, "matches": {}}, [])["target_met"]


def test_localized_and_model_landing_pages_not_automatic_grants(isolated):
    _, board = issue(isolated)
    a, b, *_ = board["view"]["items"]
    a["url"] = "https://openai.com/is-IS/index/fictional-product/"
    b["url"] = "https://www.anthropic.com/claude-opus-9-9-and-sonnet-9-9"
    assert fi.candidates(board, set())[a["url"]] == ("0", "OpenAI")
    assert fi.candidates(board, set())[b["url"]] == ("1", "Anthropic")
    assert a["url"] not in fi.candidates(board, {"https://openai.com/index/fictional-product/"})
    board["view"]["items"].append(
        dict(a, id="alias", url="https://openai.com/ja-JP/index/fictional-product")
    )
    assert a["url"] not in fi.candidates(board, set())
    assert all(not i.get("verified") for i in board["view"]["items"])


@pytest.mark.parametrize(
    "url",
    [
        "https://openai.com/is-is/index/test/",
        "https://openai.com/is-IS/index/../admin",
        "https://openai.com.evil.invalid/is-IS/index/test",
        "https://www.anthropic.com/claude-opus-9-9/other",
        "https://www.anthropic.com/claude-opus-9-9?redirect=x",
        "https://www.anthropic.com/pricing",
    ],
)
def test_unknown_or_ambiguous_path_not_matched(url):
    assert not fi._source(url)
