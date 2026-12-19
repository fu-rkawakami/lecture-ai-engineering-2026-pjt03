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
    "www.anthropic.com/news": "Anthropic",
    "api-docs.deepseek.com/news": "DeepSeek",
    "qwen.ai/blog": "Qwen",
    "mistral.ai/news": "Mistral",
    "cohere.com/blog": "Cohere",
    "www.microsoft.com/en-us/research/blog": "Microsoft",
    "sakana.ai": "Sakana AI",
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
}


def recognized_issuer(url):
    if not isinstance(url, str) or not url.startswith("https://"):
        return ""
    path, _, slug = url[8:].removesuffix("/").rpartition("/")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*(?:[.][A-Za-z0-9_-]+)*", slug):
        return ""
    if path.startswith("huggingface.co/"):
        return ORGANIZATIONS.get(path.removeprefix("huggingface.co/"), "")
    return ANNOUNCEMENTS.get(path, "")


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
