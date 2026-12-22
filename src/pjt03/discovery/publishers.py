"""Exact publisher links. A catalog entry is never a fetch or editorial grant."""

import re
from dataclasses import dataclass

# A hint for the operator. Entries are exact origins and editorial paths, not
# domains that may be crawled. In particular Hub organization != release date.
ANNOUNCEMENTS = {
    "research.meta.ai/blog": "Meta",
    "ai.meta.com/blog": "Meta",
    "deepmind.google/blog": "Google",
    "blog.google/technology/ai": "Google",
    "openai.com/index": "OpenAI",
    "openai.com/ja-JP/index": "OpenAI",
    "openai.com/zh-Hans-CN/index": "OpenAI",
    "cloud.google.com/blog/products/business-intelligence": "Google",
    "blog.google/innovation-and-ai/models-and-research/gemini-models": "Google",
    "www.anthropic.com/news": "Anthropic",
    "api-docs.deepseek.com/news": "DeepSeek",
    "qwen.ai/blog": "Qwen",
    "mistral.ai/news": "Mistral",
    "cohere.com/blog": "Cohere",
    "www.microsoft.com/en-us/research/blog": "Microsoft",
    "sakana.ai": "Sakana AI",
    "x.ai/news": "xAI",
    # x.ai/news also links to Grok releases at this exact origin.
    "spacexsi.com/news": "xAI",
    "aws.amazon.com/blogs/aws": "Amazon",
    "aws.amazon.com/blogs/machine-learning": "Amazon",
    "blogs.nvidia.com/blog": "NVIDIA",
    "machinelearning.apple.com/research": "Apple",
    "www.kimi.com/blog": "Moonshot AI",
    "www.kimi.com/en/blog": "Moonshot AI",
    "z.ai/blog": "Z.ai",
    "www.minimax.io/news": "MiniMax",
    "www.minimax.io/blog": "MiniMax",
    "www.preferred.jp/ja/news": "Preferred Networks",
    "www.preferred.jp/ja/blog/tech": "Preferred Networks",
}
ORGANIZATIONS = {
    "google": "Google",
    "meta-models": "Meta",
    "meta-llama": "Meta",
    "Qwen": "Qwen",
    "deepseek-ai": "DeepSeek",
    "mistralai": "Mistral",
    "openai": "OpenAI",
    "SakanaAI": "Sakana AI",
    "microsoft": "Microsoft",
    "CohereLabs": "Cohere",
    "xai-org": "xAI",
    "amazon": "Amazon",
    "nvidia": "NVIDIA",
    "apple": "Apple",
    "moonshotai": "Moonshot AI",
    "zai-org": "Z.ai",
    "MiniMaxAI": "MiniMax",
    "pfnet": "Preferred Networks",
}


# Ranking hints only. A hosting announcement or conversion is useful but
# should not displace the model maker's own release. Unknown names stay eligible.
_FAMILIES = {
    "gemini": "Google",
    "gemma": "Google",
    "llama": "Meta",
    "muse glimmer": "Meta",
    "gpt": "OpenAI",
    "claude": "Anthropic",
    "deepseek": "DeepSeek",
    "qwen": "Qwen",
    "mistral": "Mistral",
    "grok": "xAI",
    "amazon nova": "Amazon",
    "nemotron": "NVIDIA",
    "kimi": "Moonshot AI",
    "glm": "Z.ai",
    "minimax": "MiniMax",
    "plamo": "Preferred Networks",
}
_FAMILY_PATTERN = re.compile(
    r"(?<![a-z0-9])(" + "|".join(map(re.escape, _FAMILIES)) + r")(?![a-z])"
)


def other_providers_model(item):
    issuer = recognized_issuer(item.get("url"))
    if not issuer or publisher_model(item):
        return False
    title = item["title"]
    if item["routes"] == ["hf_hub"]:
        title = title.partition("/")[2]
    text = re.sub(r"[-_ ]+", " ", title.casefold())
    providers = {_FAMILIES[name] for name in _FAMILY_PATTERN.findall(text)}
    return bool(providers and issuer not in providers)


_CLAUDE = re.compile(
    r"https://www\.anthropic\.com/claude-(?:opus|sonnet|haiku)-[0-9]+-[0-9]+"
    r"(?:-and-(?:opus|sonnet|haiku)-[0-9]+-[0-9]+)?/?"
)


def claude_page(url, name=None):
    """A publication hint only. Do not widen the allowlist for HTTP access."""
    if not isinstance(url, str) or not _CLAUDE.fullmatch(url):
        return False
    if name is None:
        return True
    if not isinstance(name, str) or not re.fullmatch(
        r"Claude (?:Sonnet|Haiku|Opus) [1-9][0-9]*[.][0-9]+", name
    ):
        return False
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    parts = slug.removeprefix("claude-").split("-and-")
    if len({part.split("-")[0] for part in parts}) != len(parts):
        return False
    return name.removeprefix("Claude ").lower().replace(" ", "-").replace(".", "-") in parts


def recognized_issuer(url):
    if not isinstance(url, str) or not url.startswith("https://"):
        return ""
    path, _, slug = url[8:].removesuffix("/").rpartition("/")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*(?:[.][A-Za-z0-9_-]+)*", slug):
        return ""
    if path.startswith("huggingface.co/"):
        return ORGANIZATIONS.get(path.removeprefix("huggingface.co/"), "")
    return ANNOUNCEMENTS.get(path, "")


# Editorial navigation only. Deliberately separate from the automatic publisher rules.
_REVIEW = {
    "https://www.shopify.com/news": "Shopify",
    "https://blog.github.com/changelog": "GitHub",
    "https://www.aboutamazon.com/news/retail": "Amazon",
    "https://news.cognizant.com": "Cognizant",
}


_LOCALIZED = re.compile(r"https://openai\.com/[a-z]{2}-[A-Z]{2}/index/([a-z0-9]+(?:-[a-z0-9]+)*)/?")


def review_issuer(url):
    """The publisher of the cited page, not permission to fetch it or its model vendor."""
    if not isinstance(url, str):
        return ""
    if _LOCALIZED.fullmatch(url):
        return "OpenAI"
    if claude_page(url):
        return "Anthropic"
    prefix, _, slug = url.removesuffix("/").rpartition("/")
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", slug):
        if issuer := _REVIEW.get(prefix):
            return issuer
    return recognized_issuer(url)


def review_key(url):
    if localized := _LOCALIZED.fullmatch(url):
        return "https://openai.com/index/" + localized[1]
    return publication_key(url).removesuffix("/")


def publication_key(url):
    """For comparing releases only. Never fetch the derived address."""
    if recognized_issuer(url) == "OpenAI" and url.startswith("https://openai.com/"):
        return "https://openai.com/index/" + url.rstrip("/").rsplit("/", 1)[1]
    return url


@dataclass(frozen=True)
class Publication:
    issuer: str
    product: str
    release: str
    repository: str

    @property
    def model(self):
        return "https://huggingface.co/" + self.repository

    def identifies(self, item):
        return item.get("url") == self.model and item.get("title") == self.repository

    def accepts(self, primary):
        a = primary.announcement
        return (
            primary.kind == "page"
            and primary.source.feed_url == a.official
            and (a.issuer, a.product, a.release) == (self.issuer, self.product, self.release)
        )

    def scoped(self, rule):
        return (
            rule.get("page") is True
            and not rule.get("unversioned")
            and rule["issuer"] == self.issuer
            and rule["product"] == self.product
            and not rule["hub_org"]
        )


RESEARCH_POSTS = {
    "https://research.meta.ai/blog/muse-glimmer-1-5": Publication(
        "Meta", "Muse Glimmer", "1.5", "meta-models/Muse-Glimmer-1.5-30B"
    ),
}


def publisher_model(item):
    return item["routes"] == ["hf_hub"] and any(
        post.identifies(item) for post in RESEARCH_POSTS.values()
    )


def known_hub_hint(item):
    """For ranking only, without establishing the provenance of this model."""
    if publisher_model(item):
        return True
    url = item.get("url")
    return bool(
        item["routes"] == ["hf_hub"]
        and url == "https://huggingface.co/" + item["title"]
        and recognized_issuer(url)
    )


# Static, human-reviewed navigation only. Never used as approval, publication date
# or fetch endpoint. A distribution name need not be the announcement's title.
REFERENCE_PAGES = {
    "mistralai/NemoChonk-Flash-422B-A24B-Preview": "https://mistral.ai/news/mistral-5/",
    "mistralai/NemoChonk-Nano-95B-A7B-Preview": "https://mistral.ai/news/mistral-5/",
    "apple/FLiTo": "https://apple-aiml-research.github.io/ml-flito/",
    **{post.repository: url for url, post in RESEARCH_POSTS.items()},
}


def reference_page(item):
    if (
        item.get("routes") == ["hf_hub"]
        and not item.get("verified")
        and item.get("reason") == "EVIDENCE_REQUIRED"
        and known_hub_hint(item)
    ):
        return REFERENCE_PAGES.get(item["title"])
    return None
