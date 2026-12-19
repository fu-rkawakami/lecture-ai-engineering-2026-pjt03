import pytest

from pjt03.discovery.publishers import recognized_issuer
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
