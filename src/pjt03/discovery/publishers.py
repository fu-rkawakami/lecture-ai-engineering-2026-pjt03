"""Exact publisher links. A catalog entry is never a fetch or editorial grant."""

from dataclasses import dataclass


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
