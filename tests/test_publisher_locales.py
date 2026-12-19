import pytest

from pjt03.discovery.publishers import publication_key, recognized_issuer
from pjt03.discovery.suggestions import prioritize


def _candidate(
    item_id,
    *,
    routes,
    title,
    url,
    cited=None,
    reviewable=True,
    verified=False,
    reason="EVIDENCE_REQUIRED",
):
    item = {
        "id": item_id,
        "routes": routes,
        "title": title,
        "url": url,
        "reviewable": reviewable,
        "verified": verified,
        "reason": reason,
    }
    if cited is not None:
        item["cited"] = cited
    return item


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://openai.com/index/sample-model-2-0", "OpenAI"),
        ("https://openai.com/index/sample-model-2-0/", "OpenAI"),
        ("https://openai.com/ja-JP/index/sample-model-2-0", "OpenAI"),
        ("https://openai.com/ja-JP/index/sample-model-2-0/", "OpenAI"),
        ("https://openai.com/zh-Hans-CN/index/sample-model-2-0", "OpenAI"),
        ("https://openai.com/zh-Hans-CN/index/sample-model-2-0/", "OpenAI"),
        ("https://openai.com/ja-JP/index/aurora_1.5-preview/", "OpenAI"),
        (
            "https://cloud.google.com/blog/products/business-intelligence/sample-report-2-0",
            "Google",
        ),
        (
            "https://cloud.google.com/blog/products/business-intelligence/sample-report-2-0/",
            "Google",
        ),
        (
            "https://blog.google/innovation-and-ai/models-and-research/gemini-models/sample-model-2-0",
            "Google",
        ),
        (
            "https://blog.google/innovation-and-ai/models-and-research/gemini-models/sample-model-2-0/",
            "Google",
        ),
    ],
)
def test_recognized_issuer_accepts_new_openai_locales_and_google_paths(
    url: str, expected: str
) -> None:
    assert recognized_issuer(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        # OpenAI ロケールの大文字小文字違い
        "https://openai.com/ja-jp/index/sample-model-2-0/",
        "https://openai.com/JA-JP/index/sample-model-2-0/",
        "https://openai.com/zh-hans-cn/index/sample-model-2-0/",
        "https://openai.com/zh-Hans-cn/index/sample-model-2-0/",
        "https://openai.com/zh-hant-cn/index/sample-model-2-0/",
        # OpenAI 非対象ロケール・パス不一致・slug欠落・余剰階層
        "https://openai.com/en-US/index/sample-model-2-0/",
        "https://openai.com/fr-FR/index/sample-model-2-0/",
        "https://openai.com/zh-Hant-TW/index/sample-model-2-0/",
        "https://openai.com/ja-JP/blog/sample-model-2-0/",
        "https://openai.com/ja-JP/index/extra/sample-model-2-0/",
        "https://openai.com/zh-Hans-CN/index/extra/sample-model-2-0/",
        "https://openai.com/ja-JP/index/",
        "https://openai.com/ja-JP/index",
        "https://openai.com/zh-Hans-CN/index/",
        "https://openai.com/zh-Hans-CN/index",
        "https://openai.com/ja-JP/index-extra/sample-model-2-0/",
        "https://openai.com/zh-Hans-CN/index-extra/sample-model-2-0/",
        "https://openai.com/ja-JP//index/sample-model-2-0/",
        # OpenAI 新パスの不正スキーム・ポート・クエリ・フラグメント・トラバーサル・詐称
        "http://openai.com/ja-JP/index/sample-model-2-0/",
        "http://openai.com/zh-Hans-CN/index/sample-model-2-0/",
        "https://openai.com:443/ja-JP/index/sample-model-2-0/",
        "https://openai.com/ja-JP/index/sample-model-2-0/?ref=test",
        "https://openai.com/zh-Hans-CN/index/sample-model-2-0/#top",
        "https://openai.com/ja-JP/index/sample-model-2-0//",
        "https://openai.com/ja-JP/index/../index/sample-model-2-0/",
        "https://openai.com/zh-Hans-CN/index/..",
        "https://openai.com/zh-Hans-CN/index/%2e%2e/sample-model-2-0",
        "https://openai.com.invalid/ja-JP/index/sample-model-2-0/",
        "https://sub.openai.com/zh-Hans-CN/index/sample-model-2-0/",
        "https://openai.com@evil.example/ja-JP/index/sample-model-2-0/",
        # Google cloud.google.com 新パスの不正・不一致
        "http://cloud.google.com/blog/products/business-intelligence/sample-report-2-0/",
        "https://cloud.google.com:443/blog/products/business-intelligence/sample-report-2-0/",
        "https://cloud.google.com/blog/products/business-intelligence/sample-report-2-0/?hl=en",
        "https://cloud.google.com/blog/products/business-intelligence/sample-report-2-0/#sec",
        "https://cloud.google.com/blog/products/business-intelligence/sample-report-2-0//",
        "https://cloud.google.com/blog/products/business-intelligence/extra/sample-report-2-0/",
        "https://cloud.google.com/blog/products/business-intelligence-extra/sample-report-2-0/",
        "https://cloud.google.com/blog/products/business-intelligence/",
        "https://cloud.google.com/blog/products/data-analytics/sample-report-2-0/",
        "https://cloud.google.com/blog/products/business-intelligence/%2e%2e/other/sample-report-2-0/",
        "https://cloud.google.com.invalid/blog/products/business-intelligence/sample-report-2-0/",
        # Google blog.google 新パスの不正・不一致
        "http://blog.google/innovation-and-ai/models-and-research/gemini-models/sample-model-2-0/",
        "https://blog.google:443/innovation-and-ai/models-and-research/gemini-models/sample-model-2-0/",
        "https://blog.google/innovation-and-ai/models-and-research/gemini-models/sample-model-2-0/?hl=ja",
        "https://blog.google/innovation-and-ai/models-and-research/gemini-models/sample-model-2-0/#sec",
        "https://blog.google/innovation-and-ai/models-and-research/gemini-models/sample-model-2-0//",
        "https://blog.google/innovation-and-ai/models-and-research/gemini-models/extra/sample-model-2-0/",
        "https://blog.google/innovation-and-ai/models-and-research/gemini-models-extra/sample-model-2-0/",
        "https://blog.google/innovation-and-ai/models-and-research/gemini-models/",
        "https://blog.google/innovation-and-ai/models-and-research/other-models/sample-model-2-0/",
        "https://blog.google/innovation-and-ai/models-and-research/gemini-models/../other/sample-model-2-0/",
        "https://blog.google.invalid/innovation-and-ai/models-and-research/gemini-models/sample-model-2-0/",
    ],
)
def test_recognized_issuer_rejects_invalid_openai_locales_and_google_paths(url: str) -> None:
    assert recognized_issuer(url) == ""


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://openai.com/index/sample-model-2-0",
            "https://openai.com/index/sample-model-2-0",
        ),
        (
            "https://openai.com/index/sample-model-2-0/",
            "https://openai.com/index/sample-model-2-0",
        ),
        (
            "https://openai.com/ja-JP/index/sample-model-2-0",
            "https://openai.com/index/sample-model-2-0",
        ),
        (
            "https://openai.com/ja-JP/index/sample-model-2-0/",
            "https://openai.com/index/sample-model-2-0",
        ),
        (
            "https://openai.com/zh-Hans-CN/index/sample-model-2-0",
            "https://openai.com/index/sample-model-2-0",
        ),
        (
            "https://openai.com/zh-Hans-CN/index/sample-model-2-0/",
            "https://openai.com/index/sample-model-2-0",
        ),
        (
            "https://openai.com/ja-JP/index/aurora_1.5-preview/",
            "https://openai.com/index/aurora_1.5-preview",
        ),
    ],
)
def test_publication_key_canonicalizes_openai_recognized_paths(url: str, expected: str) -> None:
    assert publication_key(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://cloud.google.com/blog/products/business-intelligence/sample-report-2-0",
        "https://cloud.google.com/blog/products/business-intelligence/sample-report-2-0/",
        "https://blog.google/innovation-and-ai/models-and-research/gemini-models/sample-model-2-0",
        "https://blog.google/innovation-and-ai/models-and-research/gemini-models/sample-model-2-0/",
        "https://deepmind.google/blog/sample-model-2-0/",
        "https://www.anthropic.com/news/sample-model-2-0/",
        "https://openai.com/ja-jp/index/sample-model-2-0/",
        "https://openai.com/zh-hans-cn/index/sample-model-2-0/",
        "https://openai.com/fr-FR/index/sample-model-2-0/",
        "https://openai.com/ja-JP/index/sample-model-2-0/?ref=test",
        "https://openai.com/zh-Hans-CN/index/sample-model-2-0/#sec",
        "https://openai.com/ja-JP/index/sample-model-2-0//",
        "http://openai.com/ja-JP/index/sample-model-2-0/",
        "https://openai.com:443/ja-JP/index/sample-model-2-0/",
        "https://openai.com.invalid/ja-JP/index/sample-model-2-0/",
        "https://sub.openai.com/ja-JP/index/sample-model-2-0/",
        "https://openai.com/ja-JP/index/extra/sample-model-2-0/",
        "https://openai.com/ja-JP/index/",
        "https://openai.com/ja-JP/index/..",
        "",
        "not-a-url",
    ],
)
def test_publication_key_returns_other_inputs_unchanged(url: str) -> None:
    assert publication_key(url) == url


def _web(locale, slug="example", **changes):
    return (
        _candidate(
            locale or "default",
            routes=["web_search"],
            title="Sample Model 2.0",
            url=f"https://openai.com/{locale}index/{slug}/",
            cited=True,
        )
        | changes
    )


@pytest.mark.parametrize(
    ("locales", "chosen"),
    [
        (["zh-Hans-CN/", "", "ja-JP/"], "ja-JP/"),
        (["", "zh-Hans-CN/"], "default"),
        (["zh-Hans-CN/"], "zh-Hans-CN/"),
    ],
)
def test_one_slot_per_slug_keeps_every_original_link(locales, chosen):
    items = [_web(lang) for lang in locales] + [
        _web("", "other", id="other"),
        _web("", "third", id="third"),
    ]
    result = prioritize(items, set())
    assert {r["id"] for r in result if "priority" in r} == {chosen, "other", "third"}
    assert {r["url"] for r in result} == {r["url"] for r in items}
    assert len(result) == len(items)


@pytest.mark.parametrize(
    ("overrides", "excluded"),
    [
        pytest.param({"cited": False}, set(), id="uncited"),
        pytest.param({}, {"ja-row"}, id="excluded"),
        pytest.param({"reviewable": False}, set(), id="not_reviewable"),
        pytest.param({"verified": True}, set(), id="already_verified"),
        pytest.param({"reason": "ALREADY_APPROVED"}, set(), id="other_reason"),
        pytest.param({"routes": ["paper"]}, set(), id="wrong_route"),
    ],
)
def test_ineligible_translation_does_not_displace_original(overrides, excluded):
    items = [_web("ja-JP/", id="ja-row", **overrides), _web("")]
    first, second = prioritize(items, excluded)
    assert first == dict(items[1], priority=1)
    assert second == items[0]


@pytest.mark.parametrize(
    ("url", "spoofed_url", "title"),
    [
        (
            "https://cloud.google.com/blog/products/business-intelligence/harbor-report-1-0/",
            "https://cloud.google.com.invalid/blog/products/business-intelligence/harbor-report-1-0/",
            "Harbor Report 1.0",
        ),
        (
            "https://blog.google/innovation-and-ai/models-and-research/gemini-models/quartz-notes-3-0/",
            "https://blog.google.invalid/innovation-and-ai/models-and-research/gemini-models/quartz-notes-3-0/",
            "Quartz Notes 3.0",
        ),
    ],
)
def test_prioritize_ranks_only_cited_new_google_path(
    url: str, spoofed_url: str, title: str
) -> None:
    items = [
        _candidate("spoofed", routes=["web_search"], title=title, url=spoofed_url, cited=True),
        _candidate("uncited", routes=["web_search"], title=title, url=url, cited=False),
        _candidate("cited", routes=["web_search"], title=title, url=url, cited=True),
    ]

    result = prioritize(items, excluded=set())
    assert result[0]["id"] == "cited"
    assert result[0]["priority"] == 1
    assert all(
        item["verified"] is False and item["reason"] == "EVIDENCE_REQUIRED" for item in result
    )
