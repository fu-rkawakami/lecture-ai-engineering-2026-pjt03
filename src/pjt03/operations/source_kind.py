"""Keep the news publisher separate from the vendor used to identify repeat events."""

from urllib.parse import urlsplit

from pjt03.common.attribution import SECONDARY
from pjt03.common.config import Hold
from pjt03.discovery.cloud_notes import FEED, PAGE
from pjt03.discovery.publishers import RESEARCH_POSTS


def extra_fields(data):
    # Absent on historical and first-party approvals. Preserve their fingerprints.
    if "source_kind" in data or "source_name" in data:
        return " source_kind source_name"
    return ""


def validate_source(data):
    # A product page must identify a single work. A discovery listing is never one.
    for endpoint in (data.get("official", ""), data.get("feed", "")):
        try:
            url = urlsplit(endpoint if isinstance(endpoint, str) else "")
            host = (url.hostname or "").lower().rstrip(".")
        except ValueError:
            raise Hold("INVALID_PERMISSION") from None
        path = url.path.lower().strip("/")
        if path.split("/")[0] in ("search", "search-results") or (
            host in ("huggingface.co", "www.huggingface.co", "hf.co")
            and (path in ("", "models", "trending") or path.startswith(("api/", "models/")))
        ):
            raise Hold("INVALID_PERMISSION")
    if not extra_fields(data):
        return
    kind, name = data.get("source_kind"), data.get("source_name")
    if (
        type(kind) is not str
        or kind not in SECONDARY
        or type(name) is not str
        or not name.isprintable()
        or not name.strip()
        or len(name) > 120
        or any(
            type(endpoint) is not str or endpoint in (FEED, PAGE) or endpoint in RESEARCH_POSTS
            for endpoint in (data.get("official", ""), data.get("feed"))
        )
    ):
        raise Hold("INVALID_PERMISSION")
