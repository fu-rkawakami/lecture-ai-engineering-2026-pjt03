import pytest

from pjt03.discovery.publishers import known_hub_hint, publisher_model, recognized_issuer
from pjt03.discovery.suggestions import prioritize


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://research.meta.ai/blog/new-model", "Meta"),
        ("https://huggingface.co/google/gemma", "Google"),
        ("https://openai.com/index/new-model/", "OpenAI"),
    ],
)
def test_recognized_issuer_accepts_official_urls(url: str, expected: str) -> None:
    assert recognized_issuer(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        # 非HTTPS・不正スキーム
        "http://research.meta.ai/blog/new-model",
        "http://huggingface.co/google/gemma",
        "http://openai.com/index/new-model/",
        "ftp://openai.com/index/new-model/",
        "javascript:alert(1)",
        "openai.com/index/new-model/",
        "//openai.com/index/new-model/",
        "",
        "   ",
        # ポート指定
        "https://research.meta.ai:443/blog/new-model",
        "https://research.meta.ai:8443/blog/new-model",
        "https://huggingface.co:443/google/gemma",
        "https://openai.com:443/index/new-model/",
        "https://openai.com:8080/index/new-model/",
        # クエリ
        "https://research.meta.ai/blog/new-model?utm_source=test",
        "https://huggingface.co/google/gemma?download=true",
        "https://openai.com/index/new-model/?ref=test",
        # パストラバーサル
        "https://research.meta.ai/blog/../../admin",
        "https://huggingface.co/google/../evil/gemma",
        "https://huggingface.co/google/gemma/../../evil",
        "https://huggingface.co/google/%2e%2e/evil/gemma",
        "https://huggingface.co/google\\..\\evil/gemma",
        "https://openai.com/index/../secret",
        "https://openai.com/index/%2e%2e/new-model",
        "https://openai.com/index/new-model/..",
        # 各種詐称（ドメインサフィックス・プレフィックス・サブドメイン・userinfo・パス・ホモグラフ）
        "https://openai.com.evil.example/index/new-model/",
        "https://research.meta.ai.evil.example/blog/new-model",
        "https://huggingface.co.evil.example/google/gemma",
        "https://evil-openai.com/index/new-model/",
        "https://notopenai.com/index/new-model/",
        "https://fakemeta.ai/blog/new-model",
        "https://fakehuggingface.co/google/gemma",
        "https://evil.openai.com/index/new-model/",
        "https://evil.research.meta.ai/blog/new-model",
        "https://evil.huggingface.co/google/gemma",
        "https://openai.com@evil.example/index/new-model/",
        "https://research.meta.ai:pass@evil.example/blog/new-model",
        "https://huggingface.co@evil.example/google/gemma",
        "https://openai.com\\@evil.example/index/new-model/",
        "https://evil.example\\@openai.com/index/new-model/",
        "https://evil.example/https://openai.com/index/new-model/",
        "https://оpenai.com/index/new-model/",  # U+043E Cyrillic 'о'
        "https://huggingface.co/gоogle/gemma",  # U+043E Cyrillic 'о'
        # 非公式HF派生組織・別組織
        "https://huggingface.co/google-community/gemma",
        "https://huggingface.co/google-research/gemma",
        "https://huggingface.co/google-unofficial/gemma",
        "https://huggingface.co/google2/gemma",
        "https://huggingface.co/googleai/gemma",
        "https://huggingface.co/google_official/gemma",
        "https://huggingface.co/my-google/gemma",
        "https://huggingface.co/openai-community/gpt2",
        "https://huggingface.co/meta-unofficial/model",
        "https://huggingface.co/random-user/gemma",
        "https://huggingface.co/evil/google",
    ],
)
def test_recognized_issuer_rejects_invalid_or_unofficial_urls(url: str) -> None:
    assert recognized_issuer(url) == ""


def _candidate(item_id, *, routes, title, url, cited=None):
    item = {
        "id": item_id,
        "routes": routes,
        "title": title,
        "url": url,
        "reviewable": True,
        "verified": False,
        "reason": "EVIDENCE_REQUIRED",
    }
    if cited is not None:
        item["cited"] = cited
    return item


def test_prioritize_distinguishes_official_hub_from_third_party_variants():
    items = [
        _candidate(
            "hub-deriv",
            routes=["hf_hub"],
            title="hobby-quant/Quartz-Loom-2.1-8B-GGUF",
            url="https://huggingface.co/hobby-quant/Quartz-Loom-2.1-8B-GGUF",
        ),
        _candidate(
            "hub-reupload",
            routes=["hf_hub"],
            title="mirror-box/Quartz-Loom-2.1-8B",
            url="https://huggingface.co/mirror-box/Quartz-Loom-2.1-8B",
        ),
        _candidate(
            "hub-indie",
            routes=["hf_hub"],
            title="indie-foundry/Velvet-Harbor-1.4-3B",
            url="https://huggingface.co/indie-foundry/Velvet-Harbor-1.4-3B",
        ),
        _candidate(
            "hub-official",
            routes=["hf_hub"],
            title="mistralai/Quartz-Loom-2.1-8B",
            url="https://huggingface.co/mistralai/Quartz-Loom-2.1-8B",
        ),
    ]

    result = prioritize(items, excluded=set())
    by_id = {item["id"]: item for item in result}

    assert [item["id"] for item in result] == [
        "hub-official",
        "hub-indie",
        "hub-deriv",
        "hub-reupload",
    ]
    assert by_id["hub-official"]["priority"] == 1
    assert by_id["hub-indie"]["priority"] == 2
    assert "priority" not in by_id["hub-deriv"]
    assert "priority" not in by_id["hub-reupload"]
    assert by_id["hub-official"]["verified"] is False
    assert by_id["hub-official"]["reason"] == "EVIDENCE_REQUIRED"


def test_prioritize_keeps_official_candidates_unverified_and_excludes_derivative_from_pairing():
    items = [
        _candidate(
            "hub-deriv",
            routes=["hf_hub"],
            title="hobby-quant/Aether-Loom-3.2-GGUF",
            url="https://huggingface.co/hobby-quant/Aether-Loom-3.2-GGUF",
        ),
        _candidate(
            "web-deriv",
            routes=["web_search"],
            title="hobby-quant releases Aether Loom 3.2 GGUF",
            url="https://example.invalid/posts/aether-loom-3-2-gguf",
            cited=False,
        ),
        _candidate(
            "web-official",
            routes=["web_search"],
            title="Google introduces Aether Loom 3.2",
            url="https://deepmind.google/blog/aether-loom-3-2",
            cited=True,
        ),
        _candidate(
            "hub-official",
            routes=["hf_hub"],
            title="google/Aether-Loom-3.2",
            url="https://huggingface.co/google/Aether-Loom-3.2",
        ),
    ]

    result = prioritize(items, excluded=set())
    by_id = {item["id"]: item for item in result}

    assert [item["id"] for item in result] == [
        "hub-official",
        "web-official",
        "web-deriv",
        "hub-deriv",
    ]
    assert by_id["hub-official"]["priority"] == 1
    assert by_id["web-official"]["priority"] == 1
    assert by_id["web-deriv"]["priority"] == 2
    assert "priority" not in by_id["hub-deriv"]
    assert all(item["verified"] is False for item in result)
    assert by_id["hub-official"]["reason"] == "EVIDENCE_REQUIRED"
    assert by_id["web-official"]["reason"] == "EVIDENCE_REQUIRED"


HF_HUB_ISSUERS = [
    ("xai-org", "xAI"),
    ("amazon", "Amazon"),
    ("nvidia", "NVIDIA"),
    ("apple", "Apple"),
    ("moonshotai", "Moonshot AI"),
    ("zai-org", "Z.ai"),
    ("MiniMaxAI", "MiniMax"),
    ("pfnet", "Preferred Networks"),
]


@pytest.mark.parametrize(("org", "expected_issuer"), HF_HUB_ISSUERS)
def test_hf_hub_known_org_is_hint_only(org, expected_issuer):
    item = dict(
        routes=["hf_hub"],
        title=f"{org}/Example-1.0",
        url=f"https://huggingface.co/{org}/Example-1.0",
    )

    assert recognized_issuer(item["url"]) == expected_issuer
    assert known_hub_hint(item) is True
    assert publisher_model(item) is False


@pytest.mark.parametrize(("org", "_expected_issuer"), HF_HUB_ISSUERS)
@pytest.mark.parametrize("suffix", ["-unofficial", "-community", "_mirror"])
def test_hf_hub_third_party_suffix_is_not_prioritized(org, _expected_issuer, suffix):
    bad_org = f"{org}{suffix}"
    item = dict(
        routes=["hf_hub"],
        title=f"{bad_org}/Example-1.0",
        url=f"https://huggingface.co/{bad_org}/Example-1.0",
    )

    assert recognized_issuer(item["url"]) == ""
    assert known_hub_hint(item) is False
    assert publisher_model(item) is False


@pytest.mark.parametrize(
    ("title", "url", "expected_issuer"),
    [
        pytest.param(
            "other-org/Example-1.0",
            "https://huggingface.co/other-org/Example-1.0",
            "",
            id="different_org",
        ),
        pytest.param(
            "xai-org/Example-1.0",
            "https://huggingface.co/other-org/Example-1.0",
            "",
            id="title_known_url_other_org",
        ),
        pytest.param(
            "other-org/Example-1.0",
            "https://huggingface.co/xai-org/Example-1.0",
            "xAI",
            id="title_other_url_known_org",
        ),
        pytest.param(
            "nvidia/Example-1.0",
            "https://huggingface.co/amazon/Example-1.0",
            "Amazon",
            id="different_known_orgs",
        ),
        pytest.param(
            "pfnet/Example-1.0",
            "https://example.com/pfnet/Example-1.0",
            "",
            id="non_huggingface_url",
        ),
    ],
)
def test_hf_hub_other_org_and_url_mismatch_are_not_prioritized(title, url, expected_issuer):
    item = dict(routes=["hf_hub"], title=title, url=url)

    assert recognized_issuer(url) == expected_issuer
    assert known_hub_hint(item) is False
    assert publisher_model(item) is False


@pytest.mark.parametrize(
    ("source", "issuer"),
    [
        ("deepmind.google/blog", "Google"),
        ("research.meta.ai/blog", "Meta"),
        ("openai.com/index", "OpenAI"),
        ("www.anthropic.com/news", "Anthropic"),
        ("www.microsoft.com/en-us/research/blog", "Microsoft"),
        ("api-docs.deepseek.com/news", "DeepSeek"),
        ("qwen.ai/blog", "Qwen"),
        ("mistral.ai/news", "Mistral"),
        ("cohere.com/blog", "Cohere"),
        ("sakana.ai", "Sakana AI"),
        ("x.ai/news", "xAI"),
        ("spacexsi.com/news", "xAI"),
        ("aws.amazon.com/blogs/aws", "Amazon"),
        ("aws.amazon.com/blogs/machine-learning", "Amazon"),
        ("blogs.nvidia.com/blog", "NVIDIA"),
        ("machinelearning.apple.com/research", "Apple"),
        ("www.kimi.com/blog", "Moonshot AI"),
        ("www.kimi.com/en/blog", "Moonshot AI"),
        ("z.ai/blog", "Z.ai"),
        ("www.minimax.io/news", "MiniMax"),
        ("www.minimax.io/blog", "MiniMax"),
        ("www.preferred.jp/ja/news", "Preferred Networks"),
        ("www.preferred.jp/ja/blog/tech", "Preferred Networks"),
    ],
)
def test_issuer_directory_ranks_only_the_cited_candidate(source, issuer):
    url = f"https://{source}/example-1-0/"
    host, _, path = source.partition("/")
    copy = url.replace(host, host + ".invalid")
    assert recognized_issuer(url) == issuer
    assert recognized_issuer(copy) == ""
    assert recognized_issuer(f"https://{host}/{path}extra/example-1-0") == ""

    def item(key, url, cited):
        return _candidate(key, routes=["web_search"], url=url, title="Example 1.0", cited=cited)

    ranked = prioritize([item("a", copy, True), item("b", url, False), item("c", url, True)], set())
    assert ranked[0]["id"] == "c" and ranked[0]["priority"] == 1
    assert all(not row["verified"] and row["reason"] == "EVIDENCE_REQUIRED" for row in ranked)


@pytest.mark.parametrize("org", ["NVIDIA", "minimaxai", "qwen", "PFNet"])
def test_org_case_is_significant(org):
    assert recognized_issuer(f"https://huggingface.co/{org}/Sample-1") == ""


def test_hosted_model_does_not_displace_its_publisher():
    def hub(repo):
        return _candidate(repo, routes=["hf_hub"], title=repo, url="https://huggingface.co/" + repo)

    conversion = hub("nvidia/DeepSeek-Example-1.0-FP4")
    provider = hub("deepseek-ai/DeepSeek-Example-1.0")
    own = hub("nvidia/Llama-Nemotron-Example-1.0")
    hosted = _candidate(
        "hosted",
        routes=["web_search"],
        title="Llama 4 on Bedrock",
        url="https://aws.amazon.com/blogs/aws/new-example/",
        cited=True,
    )
    result = prioritize([conversion, hosted, provider, own], set())
    assert {r["id"] for r in result if "priority" in r} == {provider["id"], own["id"]}
    assert result[2:] == [conversion, hosted]
