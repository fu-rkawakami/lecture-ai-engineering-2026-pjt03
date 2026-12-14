"""Optional TTL-isolated arXiv cs.CL abstract writer and pure access verification."""

import hmac
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit
from uuid import UUID

from pjt03.adapters.dynamo import pack
from pjt03.collection.feed import (
    ARXIV_ABS_PATH,
    ARXIV_ANNOUNCE_TYPES,
    ARXIV_ID_PART,
    ARXIV_LINK_HOSTS,
    MAX_ITEM_BYTES,
    RawDescription,
    in_window,
)
from pjt03.collection.feed import version_id as calculate_version_id
from pjt03.common.clock import (
    CANDIDATE_START,
    EPOCH,
    JST,
    OBSERVE_START,
    OBSERVE_THROUGH,
    millis,
)
from pjt03.common.config import (
    IDENTIFIER,
    LOCAL_ENDPOINT,
    ConfigError,
    Settings,
    Source,
    digest,
    encoded,
)

MATERIAL_KIND: Literal["description"] = "description"
ALLOWED_LIVE_FEED_URL = "https://rss.arxiv.org/rss/cs.CL"
ALLOWED_FIXTURE_FEED_URL = "https://rss.arxiv.example.invalid/rss/cs.CL"
ALLOWED_MATERIAL_FEED_URLS = frozenset({ALLOWED_LIVE_FEED_URL, ALLOWED_FIXTURE_FEED_URL})

CAPTURE_START = OBSERVE_START  # 2026-12-14T00:00:00+09:00
CAPTURE_END = CANDIDATE_START  # 2026-12-28T00:00:00+09:00 (exclusive; Dec 14..27 inclusive JST)
CAPTURE_START_MS = millis(CAPTURE_START)
CAPTURE_END_MS = millis(CAPTURE_END)
OBSERVE_THROUGH_MS = millis(OBSERVE_THROUGH)

MATERIAL_EXPIRES_AT = datetime(2027, 2, 12, 0, 0, tzinfo=JST)
MATERIAL_EXPIRES_AT_MS = millis(MATERIAL_EXPIRES_AT)
MAX_MATERIAL_BYTES = 256 * 1024
COMPARE_START = datetime(2027, 2, 9, tzinfo=JST)
COMPARE_START_MS = millis(COMPARE_START)
COURSE_POLICY = "arxiv-cs-cl-abstract-20261214"

_SHA256_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)
_SOURCE_VERSION_RE = re.compile(r"v([1-9][0-9]*)", re.ASCII)
_XML_LANG_ATTR = "{http://www.w3.org/XML/1998/namespace}lang"
_ARXIV_HEADER_HINT = re.compile(r"^(?:arxiv\s*:|announce\s+type\s*:)", re.IGNORECASE | re.ASCII)
_ARXIV_PREFIX = re.compile(
    rf"^arXiv:(?P<paper_id>{ARXIV_ID_PART})v(?P<version>[1-9][0-9]*)"
    rf"(?:\s+Announce\s+Type:\s*(?P<announce_type>[A-Za-z-]+))?"
    rf"\s+Abstract:\s*",
    re.ASCII,
)
_BARE_ABSTRACT_PREFIX = re.compile(r"^Abstract:\s*", re.ASCII)
_HTML_TAG_RE = re.compile(
    r"<!--|-->"
    r"|</[a-zA-Z][a-zA-Z0-9-]*\s*>"
    r"|<[a-zA-Z][a-zA-Z0-9-]*(?:\s+[a-zA-Z_:][a-zA-Z0-9_.:-]*"
    r"(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'=<>`]+))?)*\s*/?>",
    re.ASCII,
)
_REF_KEYS = frozenset({"material_id", "kind", "captured_at", "policy_id"})


def _valid_policy_id(value: object) -> bool:
    return (
        type(value) is str
        and bool(value)
        and value == value.strip()
        and len(value) <= 128
        and not any(ord(c) < 32 or ord(c) == 127 for c in value)
    )


def ttl_seconds(expires_at_ms: int) -> int:
    if type(expires_at_ms) is not int or expires_at_ms <= 0:
        raise ConfigError()
    return (expires_at_ms + 999) // 1000


def material_id(kind: str, text: str, policy_id: str, expires_at: int) -> str:
    return digest(encoded([kind, text, policy_id, expires_at]))


def materials_table_name(settings: Settings, *, test_id: UUID | None = None) -> str:
    if settings.purpose != "observe":
        raise ConfigError("PURPOSE_DENIED")
    name = f"pjt03-{settings.env}-observe-materials"
    if test_id is not None:
        if settings.env != "local" or settings.fetch_enabled:
            raise ConfigError("PURPOSE_DENIED")
        if not isinstance(test_id, UUID):
            raise ConfigError()
        name += "-test-" + test_id.hex
    return name


def create_fixture_materials_table(client, name: str) -> None:
    if not name.startswith("pjt03-local-observe-materials"):
        raise ConfigError("PURPOSE_DENIED")
    client.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"} for key in ("pk", "sk")],
        BillingMode="PAY_PER_REQUEST",
    )


def _allowed_feed_url(settings: Settings, feed_url: str) -> bool:
    if feed_url not in ALLOWED_MATERIAL_FEED_URLS:
        return False
    if settings.env == "course" or settings.fetch_enabled:
        return feed_url == ALLOWED_LIVE_FEED_URL
    return True


@dataclass(frozen=True)
class MaterialPermit:
    """Independent, explicit, time-bound grant for observe-only arXiv cs.CL abstracts."""

    source_id: str
    source_fingerprint: str
    policy_id: str
    purpose: Literal["observe"] = "observe"
    kind: Literal["description"] = MATERIAL_KIND
    expires_at: int = MATERIAL_EXPIRES_AT_MS
    capture_start: int = CAPTURE_START_MS
    capture_end: int = CAPTURE_END_MS
    enabled: bool = True

    def __post_init__(self) -> None:
        if self.purpose != "observe" or self.kind != MATERIAL_KIND:
            raise ConfigError("PURPOSE_DENIED")
        if type(self.enabled) is not bool:
            raise ConfigError()
        if not isinstance(self.source_id, str) or not IDENTIFIER.fullmatch(self.source_id):
            raise ConfigError()
        if not isinstance(self.source_fingerprint, str) or not _SHA256_RE.fullmatch(
            self.source_fingerprint
        ):
            raise ConfigError()
        if not _valid_policy_id(self.policy_id):
            raise ConfigError()
        if (
            type(self.expires_at) is not int
            or type(self.capture_start) is not int
            or type(self.capture_end) is not int
        ):
            raise ConfigError()
        if (
            self.capture_start < CAPTURE_START_MS
            or self.capture_end > CAPTURE_END_MS
            or self.capture_start >= self.capture_end
        ):
            raise ConfigError()
        if self.expires_at <= 0 or self.expires_at > MATERIAL_EXPIRES_AT_MS:
            raise ConfigError()

    def allows_capture(
        self,
        source: Source,
        settings: Settings,
        captured_at: int,
        channel_at: int | None,
    ) -> bool:
        if not self.enabled or settings.purpose != "observe":
            return False
        if settings.env == "course" and (
            not settings.fetch_enabled or self.policy_id != COURSE_POLICY
        ):
            return False
        if source.allow_description or source.allow_body or source.allow_model_input:
            return False
        if source.source_id != self.source_id or not hmac.compare_digest(
            source.fingerprint, self.source_fingerprint
        ):
            return False
        if source.feed_kind != "daily" or not _allowed_feed_url(settings, source.feed_url):
            return False
        if type(captured_at) is not int or type(channel_at) is not int:
            return False
        if not (CAPTURE_START_MS <= captured_at < CAPTURE_END_MS):
            return False
        if not (self.capture_start <= captured_at < self.capture_end):
            return False
        if captured_at >= self.expires_at or self.expires_at > MATERIAL_EXPIRES_AT_MS:
            return False
        if not (CAPTURE_START_MS <= channel_at <= OBSERVE_THROUGH_MS):
            return False
        if not (self.capture_start <= channel_at < self.capture_end):
            return False
        if channel_at > captured_at:
            return False
        today_jst = (EPOCH + timedelta(milliseconds=captured_at)).astimezone(JST).date()
        return source.permitted(captured_at, today_jst)


@dataclass(frozen=True)
class MaterialRef:
    material_id: str
    kind: Literal["description"]
    captured_at: int
    policy_id: str

    def __post_init__(self) -> None:
        if (
            type(self.material_id) is not str
            or not _SHA256_RE.fullmatch(self.material_id)
            or self.kind != MATERIAL_KIND
            or type(self.captured_at) is not int
            or self.captured_at <= 0
            or not _valid_policy_id(self.policy_id)
        ):
            raise ConfigError()

    def as_dict(self) -> dict[str, Any]:
        return {
            "material_id": self.material_id,
            "kind": self.kind,
            "captured_at": self.captured_at,
            "policy_id": self.policy_id,
        }


class MaterialWriter(Protocol):
    def write_description(
        self,
        *,
        settings: Settings,
        source: Source,
        item: Mapping[str, Any],
        raw_description: RawDescription,
        channel_at: int | None,
        captured_at: int,
    ) -> MaterialRef | None: ...


def extract_arxiv_abstract(
    raw_description: RawDescription,
    *,
    paper_id: str,
    source_version: str,
    announce_type: str,
) -> str | None:
    """Normalize an arXiv RSS <description> into bounded plain text, or return None."""
    if (
        not isinstance(raw_description, RawDescription)
        or raw_description.count != 1
        or raw_description.has_children
        or not isinstance(raw_description.text, str)
    ):
        return None
    if any(key != _XML_LANG_ATTR for key, _ in raw_description.attrs):
        return None
    text = raw_description.text.replace("\r\n", "\n").replace("\r", "\n")
    if "\x00" in text or _HTML_TAG_RE.search(text):
        return None
    normalized = unicodedata.normalize("NFC", text).strip()
    if not normalized:
        return None

    if _ARXIV_HEADER_HINT.match(normalized):
        match = _ARXIV_PREFIX.match(normalized)
        if match is None:
            return None
        if match.group("paper_id") != paper_id:
            return None
        if f"v{match.group('version')}" != source_version:
            return None
        header_announce = match.group("announce_type")
        if header_announce is not None and header_announce.lower() != announce_type:
            return None
        body = normalized[match.end() :]
    else:
        bare = _BARE_ABSTRACT_PREFIX.match(normalized)
        body = normalized[bare.end() :] if bare is not None else normalized

    cleaned = unicodedata.normalize("NFC", body).strip()
    if not cleaned:
        return None
    if len(cleaned.encode("utf-8")) > MAX_MATERIAL_BYTES:
        return None
    return cleaned


def _extract_item_identity(
    source: Source, item: Mapping[str, Any]
) -> tuple[str, str, str, str, str] | None:
    article_id = item.get("article_id")
    version_id = item.get("version_id")
    canonical_url = item.get("canonical_url")
    source_version = item.get("source_version")
    announce_type = item.get("announce_type")
    published_at = item.get("published_at")
    if (
        type(article_id) is not str
        or not _SHA256_RE.fullmatch(article_id)
        or type(version_id) is not str
        or not _SHA256_RE.fullmatch(version_id)
        or type(canonical_url) is not str
        or type(source_version) is not str
        or not _SOURCE_VERSION_RE.fullmatch(source_version)
        or type(announce_type) is not str
        or announce_type not in ARXIV_ANNOUNCE_TYPES
        or type(published_at) is not int
        or not in_window("observe", published_at)
    ):
        return None
    if digest(canonical_url.encode()) != article_id:
        return None
    if version_id != calculate_version_id(
        article_id, item["title"], published_at, item["categories"], source_version
    ):
        return None
    feed_host = (urlsplit(source.feed_url).hostname or "").lower()
    expected_link_host = ARXIV_LINK_HOSTS.get(feed_host)
    if expected_link_host is None:
        return None
    split = urlsplit(canonical_url)
    if split.scheme != "https" or split.netloc != expected_link_host or split.fragment:
        return None
    path_match = ARXIV_ABS_PATH.fullmatch(split.path)
    if path_match is None or path_match.group("version") is not None:
        return None
    paper_id = path_match.group("paper_id")
    return article_id, version_id, paper_id, source_version, announce_type


class DynamoMaterialWriter:
    """Conditional PutItem-only writer to pjt03-{env}-observe-materials. Never reads or overwrites."""

    def __init__(
        self,
        client,
        settings: Settings,
        permit: MaterialPermit,
        *,
        test_id: UUID | None = None,
    ):
        if settings.purpose != "observe":
            raise ConfigError("PURPOSE_DENIED")
        if not isinstance(permit, MaterialPermit) or not callable(
            getattr(client, "put_item", None)
        ):
            raise ConfigError()
        endpoint = getattr(getattr(client, "meta", None), "endpoint_url", None)
        if settings.env == "local" and settings.fetch_enabled and endpoint != LOCAL_ENDPOINT:
            raise ConfigError("PURPOSE_DENIED")
        if (
            settings.env == "course"
            and endpoint is not None
            and not endpoint.startswith("https://")
        ):
            raise ConfigError("PURPOSE_DENIED")
        self.client = client
        self.settings = settings
        self.permit = permit
        self.table = materials_table_name(settings, test_id=test_id)

    def write_description(
        self,
        *,
        settings: Settings,
        source: Source,
        item: Mapping[str, Any],
        raw_description: RawDescription,
        channel_at: int | None,
        captured_at: int,
    ) -> MaterialRef | None:
        if settings.purpose != "observe":
            raise ConfigError("PURPOSE_DENIED")
        if settings != self.settings:
            return None
        if not self.permit.allows_capture(source, settings, captured_at, channel_at):
            return None
        identity = _extract_item_identity(source, item)
        if identity is None:
            return None
        article_id, version_id, paper_id, source_version, announce_type = identity
        # Course consent covers identified arXiv abstracts only, never arbitrary description text.
        if settings.env == "course" and not _ARXIV_PREFIX.match(
            (raw_description.text or "").strip()
        ):
            return None
        text = extract_arxiv_abstract(
            raw_description,
            paper_id=paper_id,
            source_version=source_version,
            announce_type=announce_type,
        )
        if text is None:
            return None
        mid = material_id(self.permit.kind, text, self.permit.policy_id, self.permit.expires_at)
        ref = MaterialRef(
            material_id=mid,
            kind=self.permit.kind,
            captured_at=captured_at,
            policy_id=self.permit.policy_id,
        )
        if len(encoded({**dict(item), "material": ref.as_dict()})) > MAX_ITEM_BYTES:
            return None
        row = {
            "pk": f"ITEM#{source.source_id}#{article_id}",
            "sk": f"INPUT#{version_id}#{mid}",
            "kind": self.permit.kind,
            "text": text,
            "policy_id": self.permit.policy_id,
            "captured_at": captured_at,
            "expires_at": self.permit.expires_at,
            "ttl": ttl_seconds(self.permit.expires_at),
        }
        try:
            self.client.put_item(
                TableName=self.table,
                Item=pack(row),
                ConditionExpression="attribute_not_exists(pk) AND attribute_not_exists(sk)",
            )
        except Exception:
            # Never overwrite, reuse, or leak raw text on any write or conditional failure.
            return None
        return ref


class MaterialAccessDenied(ValueError):
    """Reason-code-only denial for retained material verification. Never includes material text."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class MaterialAccessContext:
    """Explicit access check context; pure verification without any database read."""

    now_ms: int
    measurement_started: bool
    selected_group: str
    allowed_groups: frozenset[str]
    operation: str
    consented_operations: frozenset[str]
    policy_id: str
    # The caller must confirm current permission on every access, including after revocation.
    consent_active: bool = False
    consent_expires_at: int | None = None


def verify_material_access(
    record: Mapping[str, Any],
    *,
    source_id: str,
    article_id: str,
    version_id: str,
    pinned_ref: Mapping[str, Any],
    context: MaterialAccessContext,
) -> str:
    """Pure verifier for start/selection, consent, expiry, identity, and content integrity."""
    if not isinstance(context, MaterialAccessContext):
        raise MaterialAccessDenied("CONSENT_DENIED")
    if type(context.now_ms) is not int or context.now_ms >= MATERIAL_EXPIRES_AT_MS:
        raise MaterialAccessDenied("MATERIAL_EXPIRED")
    if context.measurement_started is not True or context.now_ms < COMPARE_START_MS:
        raise MaterialAccessDenied("MEASUREMENT_NOT_STARTED")
    if (
        type(context.selected_group) is not str
        or not context.selected_group
        or not isinstance(context.allowed_groups, frozenset)
        or context.selected_group not in context.allowed_groups
    ):
        raise MaterialAccessDenied("GROUP_NOT_SELECTED")
    if (
        context.consent_active is not True
        or type(context.operation) is not str
        or context.operation != "compare_view"
        or not isinstance(context.consented_operations, frozenset)
        or context.operation not in context.consented_operations
        or not _valid_policy_id(context.policy_id)
    ):
        raise MaterialAccessDenied("CONSENT_DENIED")
    if context.consent_expires_at is not None and (
        type(context.consent_expires_at) is not int or context.now_ms >= context.consent_expires_at
    ):
        raise MaterialAccessDenied("CONSENT_DENIED")

    if (
        not isinstance(pinned_ref, Mapping)
        or set(pinned_ref) != _REF_KEYS
        or not isinstance(record, Mapping)
        or type(source_id) is not str
        or not IDENTIFIER.fullmatch(source_id)
        or type(article_id) is not str
        or not _SHA256_RE.fullmatch(article_id)
        or type(version_id) is not str
        or not _SHA256_RE.fullmatch(version_id)
    ):
        raise MaterialAccessDenied("IDENTITY_MISMATCH")

    ref_mid = pinned_ref["material_id"]
    ref_kind = pinned_ref["kind"]
    ref_captured = pinned_ref["captured_at"]
    ref_policy = pinned_ref["policy_id"]
    if (
        type(ref_mid) is not str
        or not _SHA256_RE.fullmatch(ref_mid)
        or ref_kind != MATERIAL_KIND
        or type(ref_captured) is not int
        or not CAPTURE_START_MS <= ref_captured < CAPTURE_END_MS
        or not _valid_policy_id(ref_policy)
    ):
        raise MaterialAccessDenied("IDENTITY_MISMATCH")

    if ref_policy != context.policy_id or record.get("policy_id") != context.policy_id:
        raise MaterialAccessDenied("CONSENT_DENIED")

    expected_pk = f"ITEM#{source_id}#{article_id}"
    expected_sk = f"INPUT#{version_id}#{ref_mid}"
    if (
        record.get("pk") != expected_pk
        or record.get("sk") != expected_sk
        or record.get("kind") != ref_kind
        or record.get("captured_at") != ref_captured
    ):
        raise MaterialAccessDenied("IDENTITY_MISMATCH")

    expires_at = record.get("expires_at")
    if (
        type(expires_at) is not int
        or expires_at <= 0
        or expires_at > MATERIAL_EXPIRES_AT_MS
        or ref_captured >= expires_at
        or context.now_ms >= expires_at
    ):
        raise MaterialAccessDenied("MATERIAL_EXPIRED")

    if type(record.get("ttl")) is not int or record["ttl"] != ttl_seconds(expires_at):
        raise MaterialAccessDenied("MATERIAL_EXPIRED")

    text = record.get("text")
    if type(text) is not str or not text or len(text.encode("utf-8")) > MAX_MATERIAL_BYTES:
        raise MaterialAccessDenied("INTEGRITY_MISMATCH")

    computed = material_id(ref_kind, text, ref_policy, expires_at)
    if not hmac.compare_digest(computed, ref_mid):
        raise MaterialAccessDenied("INTEGRITY_MISMATCH")
    return text
