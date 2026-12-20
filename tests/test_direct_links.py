import pytest

from pjt03.discovery.publisher_links import direct_links
from pjt03.discovery.publishers import REFERENCE_PAGES
from pjt03.discovery.types import Hit


def _hub(repo: str, **overrides) -> Hit:
    return Hit(
        route="hf_hub",
        external_id=repo,
        title=repo,
        url=f"https://huggingface.co/{repo}",
        **overrides,
    )


def _search(url, title, ext_id=None, **overrides):
    return Hit(
        route="web_search",
        external_id=ext_id or url or "missing",
        title=title,
        url=url,
        **({"position": (0, 10)} | overrides),
    )


def test_empty_edition():
    assert direct_links([]) == {}


@pytest.mark.parametrize("repo, expected_url", sorted(REFERENCE_PAGES.items()))
def test_catalog_exact_reference_pages(repo, expected_url):
    hub = _hub(repo)
    assert direct_links([hub]) == {hub.url: (expected_url, "catalog")}


def test_catalog_apple_and_precedence_over_web_search():
    apple = _hub("apple/FLiTo")
    mistral = _hub("mistralai/NemoChonk-Flash-422B-A24B-Preview")
    search = _search(
        "https://mistral.ai/news/other-post",
        "NemoChonk Flash 422B A24B Preview",
    )
    assert direct_links([apple, mistral, search]) == {
        apple.url: (REFERENCE_PAGES["apple/FLiTo"], "catalog"),
        mistral.url: (REFERENCE_PAGES[mistral.title], "catalog"),
    }


@pytest.mark.parametrize(
    "hit",
    [
        _hub("apple/flito"),
        _hub("apple/FLiTo-Extra"),
        Hit(
            route="hf_hub",
            external_id="apple/FLiTo",
            title="apple/FLiTo",
            url="https://huggingface.co/apple/other",
        ),
        Hit(route="hf_hub", external_id="apple/FLiTo", title="apple/FLiTo", url=None),
        Hit(
            route="web_search",
            external_id="s1",
            title="apple/FLiTo",
            url="https://huggingface.co/apple/FLiTo",
            attribution="huggingface.co",
            position=(0, 10),
        ),
    ],
)
def test_catalog_requires_exact_hub_hit(hit):
    assert direct_links([hit]) == {}


@pytest.mark.parametrize(
    "title",
    [
        "DeepSeek V4",
        "Introducing DeepSeek V4",
        "Announcing DeepSeek V4",
        "DeepSeek V4 | DeepSeek",
        "Introducing DeepSeek V4 | DeepSeek",
        "Announcing DeepSeek V4 | DeepSeek",
    ],
)
def test_web_search_matches_versioned_title_with_known_wrappers(title):
    hub = _hub("deepseek-ai/DeepSeek-V4")
    ref = _search("https://api-docs.deepseek.com/news/deepseek-v4", title)
    assert direct_links([hub, ref]) == {hub.url: (ref.url, "web_search")}


def test_web_search_decimal_version_match():
    hub = _hub("Qwen/Qwen-3.5")
    ref = _search("https://qwen.ai/blog/qwen-3-5", "Announcing Qwen 3.5 | Qwen")
    assert direct_links([hub, ref]) == {hub.url: (ref.url, "web_search")}


@pytest.mark.parametrize(
    "repo, title",
    [
        ("deepseek-ai/DeepSeek-V4", "Launching DeepSeek V4"),
        ("deepseek-ai/DeepSeek-V4", "DeepSeek V4 Technical Report"),
        ("deepseek-ai/DeepSeek-V4", "Introducing DeepSeek V4 Today"),
        ("deepseek-ai/DeepSeek-V4", "DeepSeek V4 | Blog"),
        ("deepseek-ai/DeepSeek-V4", "DeepSeek V4 | Mistral"),
        ("deepseek-ai/DeepSeek-V4", "DeepSeek V4 - DeepSeek"),
        ("deepseek-ai/DeepSeek-V4", "DeepSeek V4.1"),
        ("Qwen/Qwen", "Introducing Qwen | Qwen"),
        ("Qwen/Qwen-3.5-Instruct", "Qwen 3.5"),
    ],
)
def test_web_search_rejects_unmatched_wrappers_suffixes_or_unversioned(repo, title):
    url = (
        "https://api-docs.deepseek.com/news/deepseek-v4"
        if repo.startswith("deepseek-ai/")
        else "https://qwen.ai/blog/qwen-3-5"
    )
    assert direct_links([_hub(repo), _search(url, title)]) == {}


@pytest.mark.parametrize(
    "ref_hit",
    [
        _search(
            "https://api-docs.deepseek.com/news/deepseek-v4",
            "DeepSeek V4",
            position=None,
            attribution="",
        ),
        _search(None, "DeepSeek V4"),
        Hit(
            route="arxiv",
            external_id="2612.00001",
            title="DeepSeek V4",
            url="https://api-docs.deepseek.com/news/deepseek-v4",
        ),
    ],
)
def test_only_cited_web_search_hits_link(ref_hit):
    assert direct_links([_hub("deepseek-ai/DeepSeek-V4"), ref_hit]) == {}


@pytest.mark.parametrize(
    "hub_repo, ref_url, ref_title",
    [
        ("Qwen/Qwen-3.5", "https://huggingface.co/Qwen/Qwen-3.5-Instruct", "Qwen 3.5"),
        ("Qwen/Qwen-3.5", "https://example.com/blog/qwen-3-5", "Qwen 3.5"),
        ("Qwen/Qwen-3.5", "https://qwen.ai/news/qwen-3-5", "Qwen 3.5"),
        ("Qwen/Acorn-2.0", "https://mistral.ai/news/acorn-2-0", "Acorn 2.0"),
        ("unknown-org/Acorn-2.0", "https://qwen.ai/blog/acorn-2-0", "Acorn 2.0"),
        ("google/Llama-4", "https://deepmind.google/blog/llama-4", "Llama 4"),
    ],
)
def test_rejects_non_official_hub_other_issuer_or_conflicting_vendor(hub_repo, ref_url, ref_title):
    assert direct_links([_hub(hub_repo), _search(ref_url, ref_title)]) == {}


def test_ambiguity_fails_closed_per_hub_model():
    ambiguous = _hub("deepseek-ai/DeepSeek-V4")
    clear = _hub("Qwen/Qwen-3.5")
    clear_ref = _search("https://qwen.ai/blog/qwen-3-5", "Qwen 3.5")
    hits = [
        ambiguous,
        _search("https://api-docs.deepseek.com/news/deepseek-v4-a", "DeepSeek V4"),
        _search("https://api-docs.deepseek.com/news/deepseek-v4-b", "DeepSeek V4"),
        clear,
        clear_ref,
    ]
    assert direct_links(hits) == {clear.url: (clear_ref.url, "web_search")}


def test_duplicate_identical_web_search_url_is_not_ambiguous():
    hub = _hub("deepseek-ai/DeepSeek-V4")
    url = "https://api-docs.deepseek.com/news/deepseek-v4"
    hits = [
        hub,
        _search(url, "DeepSeek V4"),
        _search(url, "Introducing DeepSeek V4 | DeepSeek"),
    ]
    assert direct_links(hits) == {hub.url: (url, "web_search")}


def test_cross_route_edition_requires_a_visible_matching_web_citation():
    from datetime import date
    from types import SimpleNamespace

    from pjt03.discovery.board import project
    from pjt03.discovery.pipeline import Batch
    from pjt03.discovery.runs import Result
    from pjt03.operations.candidate_view import mark_candidates

    hub = _hub("mistralai/Example-2.1")
    ref = _search("https://mistral.ai/news/example-2-1", "Introducing Example 2.1")
    batch = Batch(
        tuple(Result(h.route, "slot", "DONE", 1, (h,)) for h in (hub, ref)), (), {}, {}, 0
    )
    for visible in ("valid", "hidden", "verified", "wrong", "held"):
        items = project(batch, date(2026, 12, 20), ("hf_hub", "web_search"))["items"]
        item, web = sorted(items, key=lambda i: i["routes"])
        if visible == "hidden":
            items.remove(web)
        elif visible == "verified":
            web["verified"] = True
        elif visible == "wrong":
            web["title"] = "Different"
        elif visible == "held":
            web["reason"] = "PERMISSION_DENIED"
        mark_candidates(items, batch, SimpleNamespace(), day=date(2026, 12, 20))
        assert item.get("publisher_source") == ("web_search" if visible == "valid" else None)
        assert item.get("publisher_reference") == (ref.url if visible == "valid" else None)
        assert "cited" not in item and not item["verified"]


def test_web_and_hub_share_one_review_slot_without_merging_source_ids():
    from pjt03.discovery.suggestions import prioritize

    url = "https://mistral.ai/news/example"
    shared = dict(verified=False, reviewable=True, reason="EVIDENCE_REQUIRED")
    hub = dict(
        shared,
        id="a",
        title="mistralai/Example-2.1",
        routes=["hf_hub"],
        url="https://huggingface.co/mistralai/Example-2.1",
        publisher_source="web_search",
        publisher_hint="Mistral",
        publisher_reference=url + "/",
    )
    web = dict(
        shared, id="b", title="Introducing Example 2.1", routes=["web_search"], url=url, cited=True
    )
    other = dict(
        web, id="c", title="mistralai launches Example 2.1", url="https://example.org/story"
    )
    rows = prioritize([hub, web, other], set())
    assert [(i["id"], i["priority"]) for i in rows] == [("a", 1), ("b", 1), ("c", 2)]
    assert not any(i["verified"] for i in rows)


def test_model_card_is_separate_from_release_and_citation():
    from datetime import date

    from pjt03.operations.candidate_view import present

    item = dict(
        id="a",
        title="google/Example-1",
        url="https://huggingface.co/google/Example-1",
        routes=["hf_hub"],
        verified=False,
        reason="EVIDENCE_REQUIRED",
    )

    def model(repo):
        return dict(item, title=repo, url="https://huggingface.co/" + repo)

    report = dict(
        items=[
            item,
            model("google/Llama-1"),
            model("unknown/Example-1"),
            dict(item, url=item["url"] + "x"),
            dict(item, reason="PERMISSION_DENIED"),
            dict(item, verified=True),
        ],
        can_draft=False,
        can_register=False,
    )
    present(report, {}, {"purpose": "daily"}, date(2027, 2, 8))
    assert report["items"][0] == dict(item, hub_publisher="Google")
    assert not any(i.get("hub_publisher") for i in report["items"][1:])


def test_across_feeds_only_one_distinct_destination_is_allowed():
    hub = _hub("mistralai/Example-2.1")
    page = "https://mistral.ai/news/example"
    search = _search(page, "Example 2.1")
    other = _search(page + "-other", "Example 2.1")
    chart = Hit(
        "durability",
        "chart",
        "Example 2.1",
        page,
        kind="primary",
        day="2026-12-19",
        signal="Mistral",
    )
    for hits in ([hub, chart, other], [hub, chart, search, other], [hub, other, search, chart]):
        assert direct_links(hits) == {}
    for hits in ([hub, chart, search], [hub, search, chart]):
        assert direct_links(hits) == {hub.url: (page, "web_search")}


def test_nonvisible_match_can_only_prevent_a_false_unique_choice():
    model = _hub("mistralai/Example-2.1")
    web = _search("https://mistral.ai/news/example", "Example 2.1")
    other = _search(web.url + "-other", web.title)
    assert not direct_links([model, web, other], visible={model, web})
    assert not direct_links([model, web], visible={model})
    slash = _search(web.url + "/", web.title)
    assert direct_links([model, web, slash], visible={model, slash}) == {
        model.url: (slash.url, "web_search")
    }


def test_one_publication_for_two_repositories_does_not_create_a_shared_priority():
    from pjt03.discovery.suggestions import prioritize

    url = "https://mistral.ai/news/example"
    shared = dict(verified=False, reviewable=True, reason="EVIDENCE_REQUIRED")
    hubs = [
        dict(
            shared,
            id=repo,
            title=repo,
            routes=["hf_hub"],
            url="https://huggingface.co/" + repo,
            publisher_source="catalog",
            publisher_hint="Mistral",
            publisher_reference=url,
        )
        for repo in ("mistralai/Example-2.1", "mistralai/Example-2.1-Plus")
    ]
    web = dict(
        shared, id="b", title="Introducing Example 2.1", routes=["web_search"], url=url, cited=True
    )
    rows = prioritize(hubs + [web], set())
    assert len({i["priority"] for i in rows}) == 3
