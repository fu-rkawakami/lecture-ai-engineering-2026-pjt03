"""Input policy for operator-approved, public, credential-free RSS 2.0 feeds."""

import re
import socket
from datetime import date, datetime, time, timedelta
from http.client import HTTPSConnection
from ipaddress import ip_address
from urllib.parse import parse_qsl, urlsplit

from pjt03.collection.feed import canonical_url
from pjt03.common.clock import JST, millis
from pjt03.common.config import ConfigError, Source, digest, encoded, load_sources


class Invalid(ValueError):
    """Only reason codes from this module cross the UI boundary."""


def public_url(url: str) -> str:
    if (
        not isinstance(url, str)
        or not url
        or len(url) > 1500
        or not url.isascii()
        or re.search(r"[\x00-\x20\x7f\\#]", url)
    ):
        raise Invalid("URL")
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if (
            parts.scheme != "https"
            or parts.port not in (443, None)
            or parts.username is not None
            or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
            or host.endswith(
                (".invalid", ".internal", ".localhost", ".local", ".test", ".home.arpa")
            )
            or any(
                key.lower()
                not in {
                    "feed",
                    "category",
                    "cat",
                    "tag",
                    "lang",
                    "page",
                    "id",
                    "format",
                    "type",
                    "topic",
                    "section",
                    "channel_id",
                }
                for key, _ in parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True)
            )
        ):
            raise Invalid("URL")
        return canonical_url(parts._replace(path=parts.path or "/").geturl(), ())
    except ValueError:
        raise Invalid("URL") from None


class PublicConnection(HTTPSConnection):
    """Connect directly to a checked public address, verifying TLS against the DNS name."""

    def connect(self):
        answers = socket.getaddrinfo(self.host, 443, type=socket.SOCK_STREAM)
        for _, _, _, _, addr in answers:
            ip = ip_address(addr[0])
            if (
                not ip.is_global
                or ip.is_multicast
                or ip.is_reserved
                or (ip.version == 6 and ip.is_site_local)
            ):
                raise ConfigError("NON_PUBLIC")
            if ip.version == 6 and (
                ip.ipv4_mapped
                or ip.sixtofour
                or ip.teredo
                or ip.packed.startswith(bytes.fromhex("0064ff9b0000000000000000"))
            ):
                raise ConfigError("NON_PUBLIC")
        if not answers:
            raise socket.gaierror()
        af, kind, proto, _, address = next(
            (a for a in answers if a[0] == socket.AF_INET), answers[0]
        )
        sock = socket.socket(af, kind, proto)
        try:
            sock.settimeout(self.timeout)
            sock.connect(address)
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


DEFAULTS = dict(
    name="",
    feed_url="",
    terms="",
    reviewed_on="",
    expires_on="",
    allow_fetch=False,
    allow_metadata=False,
    allow_model_input=False,
    allow_description_hash=False,
    allow_body_hash=False,
    hours_jst=[18],
    min_interval_s=3600,
    feed_kind="rolling",
    issue_weekdays=list(range(7)),
    strip_query_keys=[],
)


def identifier(url: str) -> str:
    return "rss_" + digest(url.encode())[:20]


def normalize(fields: dict) -> dict:
    if type(fields) is not dict or set(fields) - set(DEFAULTS):
        raise Invalid("CONFIG")
    d = DEFAULTS | fields
    if (
        not isinstance(d["name"], str)
        or not 1 <= len(d["name"].strip()) <= 70
        or not d["name"].isprintable()
    ):
        raise Invalid("NAME")
    d["name"] = d["name"].strip()
    d["feed_url"] = public_url(d["feed_url"])
    if d["terms"] != "":
        d["terms"] = public_url(d["terms"])
    for name in ("reviewed_on", "expires_on"):
        if d[name] != "":
            try:
                if date.fromisoformat(d[name]).isoformat() != d[name]:
                    raise Invalid("DATE")
            except ValueError, TypeError:
                raise Invalid("DATE") from None
    if type(d["min_interval_s"]) is not int:
        raise Invalid("CONFIG")
    return d


def as_source(sid: str, fields: dict, enabled: bool = True) -> Source:
    d = normalize(fields)
    # A permission applies to this URL and evidence, not to the operator's display name.
    try:
        expiry = d.pop("expires_on")
        terms = d.pop("terms")
        d.pop("name")
        d["reviewed_on"] = d["reviewed_on"] or None
        d["expires_at"] = (
            millis(datetime.combine(date.fromisoformat(expiry) + timedelta(days=1), time(), JST))
            if expiry
            else None
        )
        d.update(
            source_id=sid,
            enabled=enabled,
            policy_id=("review-" + digest(encoded([sid, terms, d["reviewed_on"]]))[:24])
            if terms
            else None,
        )
        return load_sources(encoded([d]))[0]
    except ValueError, TypeError, OverflowError, ConfigError:
        raise Invalid("CONFIG") from None
