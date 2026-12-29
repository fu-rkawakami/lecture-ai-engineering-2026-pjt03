import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from datetime import date
from typing import Literal
from urllib.parse import urlsplit

Purpose = Literal["dev", "observe", "candidate"]
LOCAL_ENDPOINT = "http://127.0.0.1:8000"
IDENTIFIER = re.compile("[a-z][a-z0-9_]{0,31}")


def fixture_url(value: str) -> bool:
    """Host boundary for authored examples, separate from the runtime use policy."""
    try:
        host = urlsplit(value).hostname
    except ValueError:
        return False
    return bool(host and host.endswith(".invalid"))


class Hold(ValueError):
    """A fixed reason code without externally supplied text."""

    def __init__(self, reason="INVALID_OUTPUT"):
        self.reason = reason
        super().__init__(reason)


class ConfigError(ValueError):
    def __init__(self, reason: str = "CONFIG_INVALID"):
        self.reason = reason
        super().__init__(reason)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encoded(data: object) -> bytes:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


@dataclass(frozen=True)
class Settings:
    env: str
    purpose: Purpose
    endpoint: str | None
    fetch_enabled: bool = False
    local_observe: bool = False

    def __post_init__(self):
        if self.purpose == "dev" and (self.env != "local" or self.fetch_enabled):
            raise ConfigError("PURPOSE_DENIED")
        if self.purpose not in ("dev", "observe", "candidate"):
            raise ConfigError("PURPOSE_DENIED")
        if type(self.fetch_enabled) is not bool or type(self.local_observe) is not bool:
            raise ConfigError()
        if self.env == "course":
            if self.local_observe or self.endpoint is not None:
                raise ConfigError()
        elif self.env == "local":
            if self.endpoint != LOCAL_ENDPOINT or self.fetch_enabled != self.local_observe:
                raise ConfigError()
            if self.local_observe and self.purpose != "observe":
                raise ConfigError("PURPOSE_DENIED")
        else:
            raise ConfigError()

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        def flag(key):
            value = env.get(key, "false")
            if value not in ("true", "false"):
                raise ConfigError()
            return value == "true"

        try:
            return cls(
                env["PJT03_ENV"],
                env["PJT03_PURPOSE"],
                env.get("PJT03_DDB_ENDPOINT"),
                flag("PJT03_FETCH_ENABLED"),
                flag("PJT03_LOCAL_OBSERVE"),
            )
        except KeyError:
            raise ConfigError() from None

    @property
    def table(self) -> str:
        return f"pjt03-{self.env}-{self.purpose}"


@dataclass(frozen=True)
class DailyLedger:
    """Loopback-only operational stores, separate from observations and fixtures."""

    purpose: str = "daily"
    env = "local"
    fetch_enabled = True

    def __post_init__(self):
        if self.purpose not in ("daily", "candidate", "rehearsal"):
            raise ConfigError("PURPOSE_DENIED")

    @property
    def table(self):
        return "pjt03-local-news-" + self.purpose


@dataclass(frozen=True)
class OperationsLedger:
    """The operations stack cannot select a pilot, observation or local table."""

    purpose: str = "daily"
    env = "course"
    fetch_enabled = True
    # Keep the active table's physical name. The grant selects a keyspace, never a table.
    table = "pjt03-course-operations-early"

    def __post_init__(self):
        if self.purpose not in ("daily", "early"):
            raise ConfigError("PURPOSE_DENIED")


@dataclass(frozen=True)
class PreviewArchive:
    """Only the original two development drafts, never a delivery ledger."""

    purpose = "preview"
    env = "course"
    table = "pjt03-course-operations"


@dataclass(frozen=True)
class PilotLedger:
    """Fixed ledger only. This cannot be selected via the feed environment."""

    env = "course"
    purpose = "paper-pilot"
    fetch_enabled = False
    table = "pjt03-course-paper-pilot"


@dataclass(frozen=True)
class Source:
    source_id: str
    feed_url: str
    enabled: bool = False
    allow_fetch: bool = False
    allow_metadata: bool = False
    allow_description: bool = False
    allow_body: bool = False
    allow_model_input: bool = False
    allow_description_hash: bool = False
    allow_body_hash: bool = False
    policy_id: str | None = None
    expires_at: int | None = None
    reviewed_on: str | None = None
    min_interval_s: int | None = None
    hours_jst: tuple[int, ...] = (18,)
    strip_query_keys: tuple[str, ...] = ()
    feed_kind: Literal["rolling", "daily"] = "rolling"
    issue_weekdays: tuple[int, ...] = tuple(range(7))

    def __post_init__(self):
        if not isinstance(self.source_id, str) or not IDENTIFIER.fullmatch(self.source_id):
            raise ConfigError()
        if not isinstance(self.feed_url, str) or any(c.isspace() for c in self.feed_url):
            raise ConfigError()
        try:
            u = urlsplit(self.feed_url)
            if (
                u.scheme != "https"
                or not u.hostname
                or u.username is not None
                or u.port not in (None, 443)
                or u.fragment
                or "\\" in self.feed_url
            ):
                raise ConfigError()
            if (
                self.reviewed_on is not None
                and date.fromisoformat(self.reviewed_on).isoformat() != self.reviewed_on
            ):
                raise ConfigError()
        except ValueError, TypeError:
            raise ConfigError() from None
        for f in fields(self):
            if (f.name == "enabled" or f.name.startswith("allow_")) and type(
                getattr(self, f.name)
            ) is not bool:
                raise ConfigError()
        days = self.issue_weekdays
        if (
            not isinstance(days, tuple)
            or not days
            or any(type(i) is not int or not 0 <= i <= 6 for i in days)
            or tuple(sorted(set(days))) != days
            or (self.feed_kind != "daily" and days != tuple(range(7)))
        ):
            raise ConfigError()
        if self.feed_kind not in ("rolling", "daily"):
            raise ConfigError()
        if self.policy_id is not None and (
            not isinstance(self.policy_id, str) or not self.policy_id.strip()
        ):
            raise ConfigError()
        # This implementation deliberately has no text store or read permissions.
        if self.allow_description or self.allow_body:
            raise ConfigError("PURPOSE_DENIED")
        if self.expires_at is not None and (
            type(self.expires_at) is not int or self.expires_at <= 0
        ):
            raise ConfigError()
        if not isinstance(self.strip_query_keys, tuple) or any(
            type(k) is not str or not k for k in self.strip_query_keys
        ):
            raise ConfigError()
        h = self.hours_jst
        if (
            not isinstance(h, tuple)
            or not h
            or any(type(x) is not int or not 0 <= x < 24 for x in h)
            or len(set(h)) != len(h)
        ):
            raise ConfigError()
        if self.min_interval_s is not None:
            if type(self.min_interval_s) is not int or self.min_interval_s <= 0:
                raise ConfigError()
            hours = sorted(h)
            spacing = min(b - a for a, b in zip(hours, hours[1:] + [hours[0] + 24], strict=True))
            if self.min_interval_s > 3600 * spacing:
                raise ConfigError()

    def permitted(self, now_ms: int, today: date) -> bool:
        return bool(
            self.enabled
            and self.allow_fetch
            and self.allow_metadata
            and self.policy_id
            and self.min_interval_s
            and self.reviewed_on
            and date.fromisoformat(self.reviewed_on) <= today
            and (self.expires_at is None or now_ms < self.expires_at)
        )

    @property
    def fingerprint(self) -> str:
        return digest(encoded(asdict(self)))


def load_sources(data: bytes) -> tuple[Source, ...]:
    try:
        rows = json.loads(data)
        if not isinstance(rows, list):
            raise ConfigError()
        result = []
        for row in rows:
            if not isinstance(row, dict):
                raise ConfigError()
            for key in ("hours_jst", "strip_query_keys", "issue_weekdays"):
                if key in row:
                    if not isinstance(row[key], list):
                        raise ConfigError()
                    row[key] = tuple(row[key])
            result.append(Source(**row))
        if len({s.source_id for s in result}) != len(result):
            raise ConfigError()
        return tuple(result)
    except TypeError, ValueError:
        raise ConfigError() from None
