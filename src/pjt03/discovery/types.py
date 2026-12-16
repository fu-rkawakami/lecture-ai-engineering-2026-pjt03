"""Immutable discovery metadata. Never treat provider snippets as editorial evidence."""

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from pjt03.collection.feed import canonical_url
from pjt03.common.config import digest, encoded

ROUTES = ("durability", "hf_hub", "web_search", "arxiv")


class Invalid(ValueError):
    """Malformed input. Never echo source text in exceptions or logs."""


def clean_url(s: str) -> str:
    if (
        not isinstance(s, str)
        or not 1 <= len(s) <= 2048
        or any(c.isspace() or ord(c) < 32 for c in s)
    ):
        raise Invalid()
    try:
        u = urlsplit(s)
        host = u.hostname or ""
        if (
            u.scheme != "https"
            or u.port not in (None, 443)
            or u.username is not None
            or "\\" in s
            or not host.isascii()
            or len(host) > 253
            or "." not in host
            or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", p) for p in host.split(".")
            )
            or host.endswith((".local", ".internal", ".localhost"))
        ):
            raise Invalid()
        if not host.split(".")[-1][0].isalpha():
            raise Invalid()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return canonical_url(
                s, ("utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content")
            )
    except ValueError:
        raise Invalid() from None
    raise Invalid()


@dataclass(frozen=True)
class Hit:
    route: str
    external_id: str
    title: str
    url: str | None
    kind: str = "unknown"
    day: str | None = None
    attribution: str = ""
    signal: str = ""
    position: tuple[int, int] | None = None
    revision: str = ""
    rank: int | None = None
    created_at: str = ""

    def __post_init__(self):
        if self.route not in ROUTES or self.kind not in ("primary", "secondary", "unknown"):
            raise Invalid()
        for field in (
            self.external_id,
            self.title,
            self.attribution,
            self.signal,
            self.revision,
            self.created_at,
        ):
            if not isinstance(field, str) or len(field) > 2048 or any(ord(c) < 32 for c in field):
                raise Invalid()
        if (
            not self.external_id.strip()
            or not self.title.strip()
            or (self.url and clean_url(self.url) != self.url)
        ):
            raise Invalid()

    @property
    def version(self):
        return digest(
            encoded(
                [
                    self.external_id,
                    self.title if self.route != "web_search" else "",
                    self.url,
                    self.kind,
                    self.day,
                    self.revision,
                    self.created_at,
                    self.signal if self.route == "durability" else "",
                ]
            )
        )
