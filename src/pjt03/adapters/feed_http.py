"""A fixture transport and a single-hop GET adapter. No general-purpose URL input."""

import errno
import socket
import ssl
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from http.client import HTTPException, HTTPSConnection
from threading import Timer
from time import monotonic
from typing import Protocol
from urllib.parse import urlsplit

from pjt03.collection.feed import MAX_RSS_BYTES
from pjt03.common.config import ConfigError, Source
from pjt03.common.diagnostics import record_detail
from pjt03.run_control.policy import Failure


@dataclass(frozen=True)
class Reply:
    status: int
    payload: bytes = b""
    headers: Mapping[str, str] = field(default_factory=dict)

    def header(self, name: str) -> str | None:
        return next((v for k, v in self.headers.items() if k.lower() == name.lower()), None)


class Transport(Protocol):
    def get(self, source: Source, headers: dict[str, str]) -> Reply | Failure: ...


def request_headers(state: dict) -> dict[str, str]:
    if (
        "unobserved_since" in state
        or not state.get("snapshot_slot")
        or state.get("force_unconditional")
    ):
        return {}
    if state.get("etag"):
        return {"If-None-Match": state["etag"]}
    if state.get("last_modified"):
        return {"If-Modified-Since": state["last_modified"]}
    return {}


class FixtureTransport:
    """Only serves the supplied sequence and never delegates to a network client."""

    def __init__(self, *replies: Reply | Failure):
        self.replies = iter(replies)
        self.requests: list[dict[str, str]] = []

    def get(self, source: Source, headers: dict[str, str]) -> Reply | Failure:
        self.requests.append(headers.copy())
        return next(self.replies)


def network_failure(exc: OSError | HTTPException, sent: bool) -> Failure:
    if isinstance(exc, ssl.SSLCertVerificationError):
        return Failure("FETCH_CONFIG_ERROR", block=True)
    if sent:
        return Failure("OUTCOME_UNKNOWN", temporary=True, unknown=True)
    if isinstance(exc, (socket.gaierror, ConnectionError, TimeoutError, ssl.SSLError)) or (
        isinstance(exc, OSError)
        and exc.errno
        in {
            errno.ENETDOWN,
            errno.ENETUNREACH,
            errno.EHOSTUNREACH,
            errno.ECONNREFUSED,
            errno.ETIMEDOUT,
        }
    ):
        return Failure("TEMPORARY_FAILURE", temporary=True)
    return Failure("FETCH_CONFIG_ERROR", block=True)


RESPONSE_SECONDS = 20


def _interrupt(sock):
    with suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


class HttpsFeed:
    """The approved URL and the full source fingerprint are fixed outside the event."""

    def __init__(self, approved: Mapping[str, str], *, connection_factory=None):
        self.approved = dict(approved)
        self.connection_factory = connection_factory or HTTPSConnection

    def get(self, source: Source, headers: dict[str, str]) -> Reply | Failure:
        if self.approved.get(source.policy_id) != source.fingerprint:
            raise ConfigError("SOURCE_DISABLED")
        from pjt03.common.rehearsal import rehearsal

        if io := rehearsal.get():
            return io.feed(source)
        u = urlsplit(source.feed_url)
        target = (u.path or "/") + ("?" + u.query if u.query else "")
        conn = self.connection_factory(
            u.hostname, port=443, timeout=5, context=ssl.create_default_context()
        )
        sent = False
        watch = None
        try:
            conn.connect()
            # A socket timeout alone restarts every time another chunk arrives.
            conn.sock.settimeout(RESPONSE_SECONDS)
            deadline = monotonic() + RESPONSE_SECONDS
            watch = Timer(RESPONSE_SECONDS, _interrupt, args=(conn.sock,))
            watch.start()
            sent = True
            conn.request(
                "GET",
                target,
                headers={"User-Agent": "PJT03-Feed/0.1", "Accept-Encoding": "identity", **headers},
            )
            with conn.getresponse() as response:
                keep = {"etag", "last-modified", "retry-after"}
                fields = {k.lower(): v for k, v in response.getheaders() if k.lower() in keep}
                payload = response.read(MAX_RSS_BYTES + 1) if response.status == 200 else b""
                if monotonic() >= deadline or (
                    response.status == 200 and len(payload) <= MAX_RSS_BYTES and response.length
                ):
                    raise TimeoutError()
                return Reply(response.status, payload, fields)
        except (OSError, HTTPException) as exc:
            record_detail("TRANSPORT")
            return network_failure(exc, sent)
        finally:
            if watch:
                watch.cancel()
                watch.join()
            conn.close()
