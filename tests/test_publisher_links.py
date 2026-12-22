from types import SimpleNamespace

import pytest

from pjt03.discovery.publisher_links import direct_links, official_hit


def _h(route, title, url, kind="primary", day="2026-03-15", signal="", eid="1"):
    return SimpleNamespace(
        route=route,
        external_id=title if route == "hf_hub" else eid,
        title=title,
        url=url,
        kind=kind,
        day=day,
        attribution="",
        signal=signal,
        position=None,
        revision="",
        rank=None,
        created_at="",
    )


def test_official_hit_accepts_canonical_and_mistral_alias():
    u = "https://mistral.ai/news/example-5.1-beta"
    assert official_hit(_h("durability", "Example 5.1 Beta", u, signal="Mistral")) == "Mistral"
    assert official_hit(_h("durability", "Example 5.1 Beta", u, signal="Mistral AI")) == "Mistral"
    assert (
        official_hit(
            _h("durability", "Vector 2.0", "https://openai.com/index/vector-2.0", signal="OpenAI")
        )
        == "OpenAI"
    )


@pytest.mark.parametrize(
    "hit",
    [
        _h(
            "hf_hub",
            "mistralai/Example-5.1",
            "https://huggingface.co/mistralai/Example-5.1",
            signal="Mistral",
        ),
        _h("web_search", "Example 5.1", "https://mistral.ai/news/example-5.1", signal="Mistral"),
        _h(
            "durability",
            "Example 5.1",
            "https://mistral.ai/news/example-5.1",
            kind="secondary",
            signal="Mistral",
        ),
        _h(
            "durability",
            "Example 5.1",
            "https://mistral.ai/news/example-5.1",
            kind="unknown",
            signal="Mistral",
        ),
        _h(
            "durability",
            "Example 5.1",
            "https://mistral.ai/news/example-5.1",
            day=None,
            signal="Mistral",
        ),
        _h(
            "durability",
            "Example 5.1",
            "https://mistral.ai/news/example-5.1",
            day="2026-02-30",
            signal="Mistral",
        ),
        _h(
            "durability",
            "Example 5.1",
            "https://mistral.ai/news/example-5.1",
            day="",
            signal="Mistral",
        ),
        _h("durability", "Example 5.1", "https://mistral.ai/news/example-5.1", signal="OpenAI"),
        _h(
            "durability",
            "Example 5.1",
            "https://mistral.ai/news/example-5.1",
            signal="Mistral Labs",
        ),
        _h("durability", "Example 5.1", None, signal="Mistral"),
        _h("durability", "Example 5.1", "http://mistral.ai/news/example-5.1", signal="Mistral"),
        _h(
            "durability",
            "Example 5.1",
            "https://mistral.ai.evil.example/news/example-5.1",
            signal="Mistral",
        ),
        _h(
            "durability", "Example 5.1", "https://mistral.ai/news/sub/example-5.1", signal="Mistral"
        ),
        _h("durability", "Llama 9 Beta", "https://openai.com/index/llama-9-beta", signal="OpenAI"),
    ],
)
def test_official_hit_rejects_invalid_cases(hit):
    assert official_hit(hit) == ""


def test_correlate_matches_exact_versioned_name_and_skips_bad_candidates():
    hits = (
        h
        for h in [
            _h(
                "hf_hub",
                "mistralai/Example_5.1-Beta",
                "https://huggingface.co/mistralai/Example_5.1-Beta",
                eid="h1",
            ),
            _h(
                "durability",
                "Example 5.1 Beta",
                "https://mistral.ai/news/example-5.1-beta",
                signal="Mistral AI",
                eid="d1",
            ),
            _h("hf_hub", "openai/Pulse-5.1", "https://huggingface.co/openai/Pulse-5.1", eid="h2"),
            _h(
                "durability",
                "Pulse 51",
                "https://openai.com/index/pulse-51",
                signal="OpenAI",
                eid="d2",
            ),
            _h("hf_hub", "google/Axis-3.2", "https://huggingface.co/google/Axis-3.2", eid="h3"),
            _h(
                "durability",
                "Axis 3-2",
                "https://deepmind.google/blog/axis-3-2",
                signal="Google",
                eid="d3",
            ),
            _h(
                "hf_hub",
                "meta-models/Ridge-7.2-Instruct",
                "https://huggingface.co/meta-models/Ridge-7.2-Instruct",
                eid="h4",
            ),
            _h(
                "durability",
                "Ridge 7.2",
                "https://ai.meta.com/blog/ridge-7.2",
                signal="Meta",
                eid="d4",
            ),
            _h(
                "hf_hub",
                "deepseek-ai/Sample-4.0",
                "https://huggingface.co/deepseek-ai/Sample-4.0",
                eid="h5",
            ),
            _h(
                "durability",
                "Sample 4.0",
                "https://openai.com/index/sample-4.0",
                signal="OpenAI",
                eid="d5",
            ),
            _h(
                "hf_hub",
                "CohereLabs/Echo-2.0",
                "https://huggingface.co/CohereLabs/Echo-2.0",
                eid="h6",
            ),
            _h(
                "durability",
                "Echo 2.0",
                "https://cohere.com/blog/echo-2.0",
                kind="secondary",
                signal="Cohere",
                eid="d6",
            ),
            _h("hf_hub", "Qwen/Orbit-3.0", "https://huggingface.co/Qwen/Orbit-3.0", eid="h7"),
            _h(
                "durability",
                "Orbit 3.0",
                "https://qwen.ai/blog/orbit-3.0",
                signal="Qwen",
                eid="d7a",
            ),
            _h(
                "durability",
                "Orbit 3.0",
                "https://qwen.ai/blog/orbit-3.0-launch",
                signal="Qwen",
                eid="d7b",
            ),
            _h(
                "hf_hub",
                "mistralai/Fake-1.0",
                "https://huggingface.co.evil.example/mistralai/Fake-1.0",
                eid="h8",
            ),
            _h(
                "durability",
                "Fake 1.0",
                "https://mistral.ai/news/fake-1.0",
                signal="Mistral",
                eid="d8",
            ),
            _h(
                "hf_hub",
                "mistralai-community/Clone-1.0",
                "https://huggingface.co/mistralai-community/Clone-1.0",
                eid="h9",
            ),
            _h(
                "durability",
                "Clone 1.0",
                "https://mistral.ai/news/clone-1.0",
                signal="Mistral",
                eid="d9",
            ),
            _h("hf_hub", "google/Bad-1.0", "http://huggingface.co/google/Bad-1.0", eid="h10"),
            _h(
                "durability",
                "Bad 1.0",
                "https://deepmind.google/blog/bad-1.0",
                signal="Google",
                eid="d10",
            ),
        ]
    )
    assert direct_links(hits) == {
        "https://huggingface.co/mistralai/Example_5.1-Beta": (
            "https://mistral.ai/news/example-5.1-beta",
            "durability",
        ),
    }


def test_exact_landing_page_only_matches_the_named_primary_records():
    from pjt03.discovery.publishers import recognized_issuer

    page = "https://www.anthropic.com/claude-opus-9-1-and-sonnet-9-2"

    def match(title, url=page, **extra):
        return official_hit(
            _h("durability", title, url, signal=extra.pop("issuer", "Anthropic"), **extra)
        )

    assert match("Claude Opus 9.1") == "Anthropic"
    assert match("Claude Sonnet 9.2", page + "/") == "Anthropic"
    assert not recognized_issuer(page)
    for name in (
        "Claude Sonnet 9.1",
        "Claude Opus 9.10",
        "Claude Opus 9.1 Fast",
        "Claude Haiku 9.1",
        "",
    ):
        assert not match(name)
    for url in (
        page + "/other",
        page + "?tracking",
        page.replace("com", "com.example.invalid"),
        page.replace("sonnet", "opus"),
    ):
        assert not match("Claude Opus 9.1", url)
    for kw in (dict(issuer="Google"), dict(kind="secondary"), dict(day=None)):
        assert not match("Claude Opus 9.1", **kw)
