"""Owner read-model partition rules and immutable STOP records for pinned ledgers."""

import re
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

from pjt03.adapters.dynamo import Store
from pjt03.common.clock import earliest, millis, moment
from pjt03.common.config import Hold
from pjt03.common.rehearsal import RETENTION
from pjt03.daily.approval import approved_attachment, is_approved, question_approval
from pjt03.daily.publication import (
    named,
    names_article,
    publication_metrics,
    read_issue,
)
from pjt03.editorial.checks import BODY_FIELDS, article_fields
from pjt03.reader.contract import ApiError

READ_KINDS = frozenset({"ISSUE", "NEWS", "STOP"})
MAX_TX_OPS = 100
MAX_ITEM_BYTES = 390_000
MAX_TX_BYTES = 3_400_000
MAX_SOURCE_DIGESTS = 16

_LEDGER_RE = re.compile(r"^[a-f0-9]{32}$")
_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_ISO_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_READ_PK_RE = re.compile(r"^READ#([a-f0-9]{32})#owner#(ISSUE|NEWS|STOP)$")
_SOURCE_STOP_RE = re.compile(r"^SOURCE#[a-f0-9]{64}$")
_READ_NEWS_SK_RE = re.compile(r"^([^\s#]+)#([1-9][0-9]*)(#Q)?$")
_NEWS_KINDS = frozenset({"paper", "product"})
_SOURCE_KINDS = frozenset({"official", "report", "model_card", "release_record", "research"})
_QUESTION_REQUIRED_KEYS = frozenset(
    {"situation", "choices", "reasons", "answer", "rationale", "conditions"}
)
_QUESTION_ALLOWED_KEYS = _QUESTION_REQUIRED_KEYS | {"topic"}

_FORBIDDEN_PRIVATE_KEYS = frozenset(
    {
        "evidence",
        "facts",
        "why",
        "operator_log",
        "previous",
        "rewrite_note",
        "proof_binding",
        "lead_facts_binding",
        "discovery_source_ids",
        "retired_hash",
        "sim_expires",
    }
)
_READ_NEWS_BODY_KEYS = frozenset(
    {
        "pk",
        "sk",
        "id",
        "first_revision",
        "listed",
        "rank",
        "grant",
        "target",
        "seal",
        "source_digests",
        "item",
        "expires_at",
        "retention_until",
    }
)
_READ_NEWS_QUESTION_KEYS = frozenset(
    {
        "pk",
        "sk",
        "id",
        "first_revision",
        "listed",
        "grant",
        "target",
        "seal",
        "activated_revision",
        "scheduled_for",
        "question_digest",
        "source_digests",
        "question",
        "expires_at",
        "retention_until",
    }
)
_READ_ISSUE_REQUIRED_KEYS = frozenset(
    {
        "pk",
        "sk",
        "at",
        "cutoff",
        "grant",
        "target",
        "ids",
        "seals",
        "first_revisions",
        "pending",
        "candidates",
        "stale",
        "carry",
        "partial",
        "publication_snapshot",
    }
)
_READ_ISSUE_ALLOWED_KEYS = _READ_ISSUE_REQUIRED_KEYS | {"question_updates"}
_LEGACY_ISSUE_KEYS = frozenset({"at", "grant", "entries"})
_LEGACY_ENTRY_REQUIRED_KEYS = frozenset({"id", "rank", "first_revision", "seal", "withdrawn"})
_LEGACY_ENTRY_QUESTION_KEYS = frozenset({"question_revision", "question_digest"})
_LEGACY_ENTRY_ALLOWED_KEYS = _LEGACY_ENTRY_REQUIRED_KEYS | _LEGACY_ENTRY_QUESTION_KEYS


def is_hex64(value) -> bool:
    """Whether `value` is a 64-character lowercase hexadecimal digest string."""
    return type(value) is str and bool(_HEX64_RE.fullmatch(value))


def read_pk(ledger_id: str, kind: str) -> str:
    """Return the unprefixed read-model partition key for one pinned owner ledger."""
    if type(ledger_id) is not str or not _LEDGER_RE.fullmatch(ledger_id) or kind not in READ_KINDS:
        raise Hold("PURPOSE_DENIED")
    return f"READ#{ledger_id}#owner#{kind}"


def read_kind(pk: str) -> str | None:
    """Return ISSUE, NEWS or STOP for a strict owner read-model partition key, else None."""
    if type(pk) is not str:
        return None
    match = _READ_PK_RE.fullmatch(pk)
    return match.group(2) if match else None


def allowed_read_pk(pk: str, ledger_id: str | None) -> bool:
    """Whether `pk` is an owner read-model partition belonging strictly to `ledger_id`."""
    if type(pk) is not str or type(ledger_id) is not str or not _LEDGER_RE.fullmatch(ledger_id):
        return False
    match = _READ_PK_RE.fullmatch(pk)
    return bool(match and match.group(1) == ledger_id)


def stop_pk(store) -> str | None:
    """Return the pinned owner STOP partition key for `store`, or None before pinning."""
    target = getattr(store, "target", None)
    if (
        type(target) is dict
        and target.get("readers") == "owner"
        and type(target.get("ledger")) is str
        and _LEDGER_RE.fullmatch(target["ledger"])
    ):
        return read_pk(target["ledger"], "STOP")
    return None


def article_stop_sk(article_id: str) -> str:
    """Return the immutable STOP sort key for one article ID (no first-revision suffix)."""
    if (
        type(article_id) is not str
        or not article_id.strip()
        or article_id != article_id.strip()
        or "\n" in article_id
        or "\r" in article_id
    ):
        raise Hold("PURPOSE_DENIED")
    return f"ARTICLE#{article_id}"


def source_stop_sk(source_digest: str) -> str:
    """Return the immutable STOP sort key for one source permission digest."""
    if not is_hex64(source_digest):
        raise Hold("PURPOSE_DENIED")
    return f"SOURCE#{source_digest}"


def valid_stop_sk(sk: str) -> bool:
    """Whether `sk` is a valid ARTICLE# or SOURCE# stop key."""
    if type(sk) is not str:
        return False
    if sk.startswith("ARTICLE#"):
        ident = sk.removeprefix("ARTICLE#")
        return (
            bool(ident.strip())
            and ident == ident.strip()
            and "\n" not in ident
            and "\r" not in ident
        )
    return bool(_SOURCE_STOP_RE.fullmatch(sk))


def validate_stop_row(row: dict) -> None:
    """Enforce new-only, strictly 4-attribute (pk, sk, revision, stopped_at), TTL-free STOP rows."""
    if (
        row.get("revision", 0) != 0
        or set(row) != {"pk", "sk", "stopped_at"}
        or type(row["stopped_at"]) is not int
        or row["stopped_at"] <= 0
        or not valid_stop_sk(row["sk"])
    ):
        raise Hold("PURPOSE_DENIED")


def real_now_ms(store, fallback_now) -> int:
    """Real clock epoch ms for STOP timestamps, independent of any simulated business clock."""
    run = getattr(store, "run", None)
    return millis(run.clock.now() if run is not None else fallback_now)


def article_stop_row(store, article_id: str, stopped_at_ms: int) -> dict:
    """Build a new-only, TTL-free STOP item (persists pk, sk, revision, stopped_at only)."""
    pk = stop_pk(store)
    if pk is None or type(stopped_at_ms) is not int or stopped_at_ms <= 0:
        raise Hold("PURPOSE_DENIED")
    return dict(pk=pk, sk=article_stop_sk(article_id), stopped_at=stopped_at_ms)


def article_stop_write(
    store, article_id: str, stopped_at_ms: int
) -> tuple[tuple[dict, ...], tuple[tuple[str, str, int], ...]]:
    """Ensure ARTICLE#<id> STOP exists atomically without overwriting an existing STOP row."""
    pk = stop_pk(store)
    if pk is None:
        return (), ()
    sk = article_stop_sk(article_id)
    existing = store.get(pk, sk)
    if existing:
        rev = existing.get("revision")
        if type(rev) is not int or rev < 1:
            raise Hold("STORE_CONFLICT")
        return (), ((pk, sk, rev),)
    return (article_stop_row(store, article_id, stopped_at_ms),), ()


def is_article_stopped(store, article_id: str) -> bool:
    """Strongly consistent STOP lookup on a pinned owner store; False before pinning."""
    pk = stop_pk(store)
    if pk is None:
        return False
    return bool(store.get(pk, article_stop_sk(article_id)))


def source_stop_row(
    store, source_digest: str, stopped_at_ms: int, *, pk: str | None = None
) -> dict:
    """Build a new-only, TTL-free SOURCE# STOP item (persists pk, sk, revision, stopped_at only)."""
    stop = pk if pk is not None else stop_pk(store)
    if stop is None or type(stopped_at_ms) is not int or stopped_at_ms <= 0:
        raise Hold("PURPOSE_DENIED")
    return dict(pk=stop, sk=source_stop_sk(source_digest), stopped_at=stopped_at_ms)


def source_stop_write(
    store, source_digest: str, stopped_at_ms: int, *, pk: str | None = None
) -> tuple[tuple[dict, ...], tuple[tuple[str, str, int], ...]]:
    """Ensure SOURCE#<digest> STOP exists atomically without overwriting an existing STOP row."""
    stop = pk if pk is not None else stop_pk(store)
    if stop is None:
        return (), ()
    sk = source_stop_sk(source_digest)
    existing = store.get(stop, sk)
    if existing:
        rev = existing.get("revision")
        if type(rev) is not int or rev < 1:
            raise Hold("STORE_CONFLICT")
        return (), ((stop, sk, rev),)
    return (source_stop_row(store, source_digest, stopped_at_ms, pk=stop),), ()


def is_source_stopped(store, source_digest: str, *, pk: str | None = None) -> bool:
    """Strongly consistent SOURCE# STOP lookup on a pinned owner store; False before pinning."""
    stop = pk if pk is not None else stop_pk(store)
    if stop is None:
        return False
    if not is_hex64(source_digest):
        return True
    return bool(store.get(stop, source_stop_sk(source_digest)))


def source_digests_for_rights(rights) -> tuple[str, ...] | None:
    """Extract all 64-hex source permission digests from `rights`, or None if malformed."""
    if not isinstance(rights, dict):
        return None
    digests = []
    for presence, field in (
        ("rule_id", "rule_id"),
        ("bulletin", "bulletin_key"),
        ("bulletin_key", "bulletin_key"),
        ("record_grant", "record_grant"),
        ("document", "document"),
        ("garden_grant", "garden_grant"),
    ):
        if presence in rights:
            value = rights.get(field)
            if not is_hex64(value):
                return None
            if value not in digests:
                digests.append(value)
    return tuple(digests)


def source_digests_for_row(row) -> tuple[str, ...] | None:
    """Extract all source permission digests bound to a NEWS row, or None if malformed."""
    if not isinstance(row, dict):
        return None
    if "release" not in row:
        return ()
    release = row.get("release")
    if not isinstance(release, dict):
        return None
    return source_digests_for_rights(release.get("rights"))


def any_source_stopped(store, row_or_rights, *, is_rights: bool = False) -> bool:
    """Strongly consistent check across every source permission bound to a row or rights dict."""
    stop = stop_pk(store)
    if stop is None:
        return False
    digests = (
        source_digests_for_rights(row_or_rights)
        if is_rights
        else source_digests_for_row(row_or_rights)
    )
    if digests is None:
        return True
    return any(bool(store.get(stop, source_stop_sk(d))) for d in digests)


def valid_issue_sk(sk) -> bool:
    """Whether `sk` is a valid calendar YYYY-MM-DD issue key."""
    if type(sk) is not str or not _ISO_DAY_RE.fullmatch(sk):
        return False
    try:
        return date.fromisoformat(sk).isoformat() == sk
    except ValueError:
        return False


def read_news_sk(article_id: str, first_revision: int, *, question: bool = False) -> str:
    """Return the immutable READ#NEWS sort key `<id>#<first_rev>` or `<id>#<first_rev>#Q`."""
    if (
        type(article_id) is not str
        or not article_id
        or any(c.isspace() or c == "#" for c in article_id)
        or not article_id.isprintable()
        or type(first_revision) is not int
        or first_revision < 1
    ):
        raise Hold("PURPOSE_DENIED")
    suffix = "#Q" if question else ""
    return f"{article_id}#{first_revision}{suffix}"


def valid_read_news_sk(sk) -> bool:
    """Whether `sk` is `<id>#<first_rev>` or `<id>#<first_rev>#Q`."""
    if type(sk) is not str or not sk.isprintable():
        return False
    return bool(_READ_NEWS_SK_RE.fullmatch(sk))


def _has_forbidden_private_key(value) -> bool:
    """Recursively detect any forbidden private key inside nested mappings, lists, or tuples."""
    if isinstance(value, Mapping):
        if _FORBIDDEN_PRIVATE_KEYS & value.keys():
            return True
        return any(_has_forbidden_private_key(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_has_forbidden_private_key(elem) for elem in value)
    return False


def validate_issue_row(row: dict) -> None:
    """Enforce new-only, body-free, TTL-free READ#ISSUE rows."""
    if (
        not isinstance(row, dict)
        or row.get("revision", 0) != 0
        or not valid_issue_sk(row.get("sk"))
        or "expires_at" in row
        or "retention_until" in row
        or "sim_expires" in row
        or _has_forbidden_private_key(row)
        or "item" in row
        or "question" in row
        or not _READ_ISSUE_REQUIRED_KEYS.issubset(row.keys())
        or not set(row).issubset(_READ_ISSUE_ALLOWED_KEYS)
    ):
        raise Hold("PURPOSE_DENIED")
    ids = row["ids"]
    seals = row["seals"]
    first_revisions = row["first_revisions"]
    if (
        not isinstance(ids, list)
        or not isinstance(seals, list)
        or not isinstance(first_revisions, list)
        or not (len(ids) == len(seals) == len(first_revisions))
        or any(type(v) is not str or not v.strip() for v in ids + seals)
        or len(ids) != len(set(ids))
        or any(type(v) is not int or v < 1 for v in first_revisions)
        or type(row["at"]) is not int
        or type(row["cutoff"]) is not int
        or type(row["grant"]) is not str
        or not row["grant"].strip()
        or not isinstance(row["target"], dict)
        or type(row["partial"]) is not bool
        or any(
            type(row[k]) is not int or row[k] < 0
            for k in ("pending", "candidates", "stale", "carry")
        )
        or not isinstance(row["publication_snapshot"], dict)
    ):
        raise Hold("PURPOSE_DENIED")
    if "question_updates" in row:
        updates = row["question_updates"]
        if not isinstance(updates, list) or not updates:
            raise Hold("PURPOSE_DENIED")
        seen_q = set()
        for entry in updates:
            if (
                not isinstance(entry, dict)
                or set(entry) != {"id", "first_revision", "activated_revision"}
                or type(entry["id"]) is not str
                or not entry["id"].strip()
                or entry["id"] in seen_q
                or type(entry["first_revision"]) is not int
                or entry["first_revision"] < 1
                or type(entry["activated_revision"]) is not int
                or entry["activated_revision"] <= entry["first_revision"]
            ):
                raise Hold("PURPOSE_DENIED")
            seen_q.add(entry["id"])


def validate_read_news_row(row: dict, real_now: datetime, *, max_retention: timedelta) -> None:
    """Enforce new-only, private-evidence-free, real-TTL READ#NEWS (body or #Q) rows."""
    if (
        not isinstance(row, dict)
        or row.get("revision", 0) != 0
        or not valid_read_news_sk(row.get("sk"))
        or _has_forbidden_private_key(row)
    ):
        raise Hold("PURPOSE_DENIED")
    end = row.get("expires_at")
    ret = row.get("retention_until")
    max_end = int((real_now + max_retention).timestamp())
    if (
        type(end) is not int
        or type(ret) is not int
        or end != ret
        or not real_now.timestamp() < end <= max_end
    ):
        raise Hold("PURPOSE_DENIED")
    is_q = row["sk"].endswith("#Q")
    expected_keys = _READ_NEWS_QUESTION_KEYS if is_q else _READ_NEWS_BODY_KEYS
    if set(row) != expected_keys:
        raise Hold("PURPOSE_DENIED")
    if (
        row["sk"] != read_news_sk(row["id"], row["first_revision"], question=is_q)
        or not valid_issue_sk(row["listed"])
        or type(row["grant"]) is not str
        or not row["grant"].strip()
        or not isinstance(row["target"], dict)
        or type(row["seal"]) is not str
        or not row["seal"].strip()
        or not isinstance(row["source_digests"], list)
        or len(row["source_digests"]) > MAX_SOURCE_DIGESTS
        or any(not is_hex64(d) for d in row["source_digests"])
    ):
        raise Hold("PURPOSE_DENIED")
    if is_q:
        if (
            type(row["activated_revision"]) is not int
            or row["activated_revision"] <= row["first_revision"]
            or not valid_issue_sk(row["scheduled_for"])
            or type(row["question_digest"]) is not str
            or not row["question_digest"].strip()
            or not isinstance(row["question"], dict)
            or not row["question"]
            or _has_forbidden_private_key(row["question"])
        ):
            raise Hold("PURPOSE_DENIED")
    else:
        if (
            type(row["rank"]) is not int
            or row["rank"] < 1
            or not isinstance(row["item"], dict)
            or not row["item"]
            or _has_forbidden_private_key(row["item"])
        ):
            raise Hold("PURPOSE_DENIED")


def read_news_expiry_sec(
    row: dict,
    binding: dict,
    permit,
    real_now: datetime,
    *,
    max_retention: timedelta,
    question_approval_record: dict | None = None,
) -> int:
    """Compute the shortest real-clock expiry second for one READ#NEWS body or #Q row."""
    from pjt03.operations.releases import publication_end

    pub_end = publication_end(row, binding, permit, published=True)
    ends_ms = [
        pub_end,
        int((real_now + max_retention).timestamp()) * 1000,
    ]
    if "approval" in row:
        until = row["approval"].get("until") if isinstance(row["approval"], dict) else None
        if type(until) is not int:
            raise Hold("PERMISSION_CHANGED")
        ends_ms.append(until)
    if question_approval_record is not None and "approval" in question_approval_record:
        q_app = question_approval_record["approval"]
        q_until = q_app.get("until") if isinstance(q_app, dict) else None
        if type(q_until) is not int:
            raise Hold("PERMISSION_CHANGED")
        ends_ms.append(q_until)
    end_ms = earliest(*ends_ms)
    if type(end_ms) is not int:
        raise Hold("PERMISSION_CHANGED")
    end_sec = end_ms // 1000
    if end_sec <= int(real_now.timestamp()):
        raise Hold("PERMISSION_CHANGED")
    return end_sec


def build_read_model_rows(
    issue: dict,
    changes: list[dict],
    *,
    binding: dict,
    permit,
    target: dict,
    real_now: datetime,
    max_retention: timedelta,
    view_fn,
) -> list[dict]:
    """Build immutable READ#ISSUE, READ#NEWS body, and READ#NEWS#Q rows for one publish tx."""
    ledger_id = target["ledger"]
    issue_pk = read_pk(ledger_id, "ISSUE")
    news_pk = read_pk(ledger_id, "NEWS")
    listed_ids = set(issue["ids"])
    selected_by_id = {}
    attachments = []
    for row in changes:
        if row["sk"] in listed_ids:
            if row["sk"] in selected_by_id:
                raise Hold("STORAGE_LIMIT")
            selected_by_id[row["sk"]] = row
        else:
            attachments.append(row)
    if len(selected_by_id) != len(issue["ids"]):
        raise Hold("PERMISSION_CHANGED")
    selected = [selected_by_id[eid] for eid in issue["ids"]]

    read_issue = dict(
        pk=issue_pk,
        sk=issue["sk"],
        at=issue["at"],
        cutoff=issue["cutoff"],
        grant=issue["grant"],
        target=target,
        ids=list(issue["ids"]),
        seals=list(issue["seals"]),
        first_revisions=[r["published_revision"] for r in selected],
        pending=issue["pending"],
        candidates=issue["candidates"],
        stale=issue["stale"],
        carry=issue["carry"],
        partial=issue["partial"],
        publication_snapshot=issue["publication_snapshot"],
    )
    if attachments:
        read_issue["question_updates"] = [
            dict(
                id=r["sk"],
                first_revision=r["published_revision"],
                activated_revision=r["question_approval"]["activated_revision"],
            )
            for r in attachments
        ]

    news_rows = []
    for row in selected:
        digests = source_digests_for_row(row)
        if digests is None:
            raise Hold("PERMISSION_CHANGED")
        end_sec = read_news_expiry_sec(row, binding, permit, real_now, max_retention=max_retention)
        item = view_fn(row)
        if not isinstance(item, dict) or _has_forbidden_private_key(item):
            raise Hold("PURPOSE_DENIED")
        news_rows.append(
            dict(
                pk=news_pk,
                sk=read_news_sk(row["sk"], row["published_revision"], question=False),
                id=row["sk"],
                first_revision=row["published_revision"],
                listed=issue["sk"],
                rank=row["rank"],
                grant=row["grant"],
                target=target,
                seal=row["seal"],
                source_digests=list(digests),
                item=item,
                expires_at=end_sec,
                retention_until=end_sec,
            )
        )

    question_rows = []
    for row in attachments:
        digests = source_digests_for_row(row)
        if digests is None:
            raise Hold("PERMISSION_CHANGED")
        qa = row.get("question_approval")
        quiz = row.get("item", {}).get("question")
        if not isinstance(qa, dict) or not isinstance(quiz, dict) or not quiz:
            raise Hold("PERMISSION_CHANGED")
        if _has_forbidden_private_key(quiz):
            raise Hold("PURPOSE_DENIED")
        end_sec = read_news_expiry_sec(
            row,
            binding,
            permit,
            real_now,
            max_retention=max_retention,
            question_approval_record=qa,
        )
        question_rows.append(
            dict(
                pk=news_pk,
                sk=read_news_sk(row["sk"], row["published_revision"], question=True),
                id=row["sk"],
                first_revision=row["published_revision"],
                listed=row["listed"],
                grant=row["grant"],
                target=target,
                seal=row["seal"],
                activated_revision=qa["activated_revision"],
                scheduled_for=issue["sk"],
                question_digest=qa["digest"],
                source_digests=list(digests),
                question=dict(quiz),
                expires_at=end_sec,
                retention_until=end_sec,
            )
        )

    return [read_issue, *news_rows, *question_rows]


def _ddb_number_size(text: str) -> int:
    s = text.strip()
    neg = s.startswith("-")
    if neg or s.startswith("+"):
        s = s[1:]
    mantissa = s.split("e", 1)[0].split("E", 1)[0].replace(".", "").strip("0")
    if not mantissa:
        return 2
    return min(21, ((len(mantissa) + 1) // 2) + 1 + int(neg))


def ddb_value_size(av: dict) -> int:
    """DynamoDB storage size in bytes for one serialized AttributeValue dict."""
    if "S" in av:
        return len(av["S"].encode("utf-8"))
    if "B" in av:
        return len(av["B"])
    if "N" in av:
        return _ddb_number_size(av["N"])
    if "BOOL" in av or "NULL" in av:
        return 1
    if "L" in av:
        return 3 + sum(1 + ddb_value_size(elem) for elem in av["L"])
    if "M" in av:
        return 3 + sum(
            1 + len(k.encode("utf-8")) + ddb_value_size(val) for k, val in av["M"].items()
        )
    if "SS" in av:
        return sum(len(s.encode("utf-8")) for s in av["SS"])
    if "NS" in av:
        return sum(_ddb_number_size(n) for n in av["NS"])
    if "BS" in av:
        return sum(len(b) for b in av["BS"])
    raise Hold("STORAGE_LIMIT")


def ddb_item_size(packed_item: dict) -> int:
    """DynamoDB item size in bytes for a `pack(row)` attribute dict."""
    return sum(len(k.encode("utf-8")) + ddb_value_size(v) for k, v in packed_item.items())


def check_tx_limits(
    actions: list[dict],
    *,
    max_ops: int = MAX_TX_OPS,
    max_item_bytes: int = MAX_ITEM_BYTES,
    max_tx_bytes: int = MAX_TX_BYTES,
) -> None:
    """Enforce DynamoDB transaction invariants: <=100 ops, <390KB/item, <=3.4MB total, unique keys."""
    if len(actions) > max_ops:
        raise Hold("STORAGE_LIMIT")
    seen_keys: set[tuple[str, str]] = set()
    total_bytes = 0
    for action in actions:
        if "Put" in action:
            item = action["Put"]["Item"]
            key = (item["pk"]["S"], item["sk"]["S"])
            size = ddb_item_size(item)
            if size >= max_item_bytes:
                raise Hold("STORAGE_LIMIT")
            total_bytes += size
        elif "ConditionCheck" in action:
            k = action["ConditionCheck"]["Key"]
            key = (k["pk"]["S"], k["sk"]["S"])
            total_bytes += ddb_item_size(k)
        elif "Delete" in action:
            k = action["Delete"]["Key"]
            key = (k["pk"]["S"], k["sk"]["S"])
            total_bytes += ddb_item_size(k)
        elif "Update" in action:
            k = action["Update"]["Key"]
            key = (k["pk"]["S"], k["sk"]["S"])
            total_bytes += ddb_item_size(k)
        else:
            raise Hold("STORAGE_LIMIT")
        if key in seen_keys:
            raise Hold("STORAGE_LIMIT")
        seen_keys.add(key)
    if total_bytes > max_tx_bytes:
        raise Hold("STORAGE_LIMIT")


def validate_legacy_issues(legacy_issues, *, expected_grant: str | None = None) -> dict:
    """Strictly validate CURRENT.legacy_issues; reject any malformed or incompatible structure."""
    if (
        type(legacy_issues) is not dict
        or not legacy_issues
        or _has_forbidden_private_key(legacy_issues)
    ):
        raise Hold("PURPOSE_DENIED")
    seen_ids: set[str] = set()
    for day, record in legacy_issues.items():
        if (
            not valid_issue_sk(day)
            or type(record) is not dict
            or set(record) != _LEGACY_ISSUE_KEYS
            or type(record["at"]) is not int
            or record["at"] <= 0
            or not named(record["grant"])
            or (expected_grant is not None and record["grant"] != expected_grant)
            or type(record["entries"]) is not list
        ):
            raise Hold("PURPOSE_DENIED")
        for expected_rank, entry in enumerate(record["entries"], 1):
            if (
                type(entry) is not dict
                or not _LEGACY_ENTRY_REQUIRED_KEYS.issubset(entry.keys())
                or not set(entry).issubset(_LEGACY_ENTRY_ALLOWED_KEYS)
            ):
                raise Hold("PURPOSE_DENIED")
            q_keys = set(entry) & _LEGACY_ENTRY_QUESTION_KEYS
            if q_keys and q_keys != _LEGACY_ENTRY_QUESTION_KEYS:
                raise Hold("PURPOSE_DENIED")
            eid = entry["id"]
            first_rev = entry["first_revision"]
            if (
                type(eid) is not str
                or not eid.strip()
                or eid != eid.strip()
                or eid in seen_ids
                or type(entry["rank"]) is not int
                or entry["rank"] != expected_rank
                or type(first_rev) is not int
                or first_rev < 1
                or not named(entry["seal"])
                or type(entry["withdrawn"]) is not bool
            ):
                raise Hold("PURPOSE_DENIED")
            if q_keys and (
                type(entry["question_revision"]) is not int
                or entry["question_revision"] <= first_rev
                or not named(entry["question_digest"])
            ):
                raise Hold("PURPOSE_DENIED")
            seen_ids.add(eid)
    return legacy_issues


def legacy_issue_matches(legacy_record: dict, issue: dict) -> bool:
    """Whether a stored ISSUE row still matches the pinned non-body legacy_issues digest."""
    if (
        not isinstance(issue, dict)
        or not issue
        or type(issue.get("at")) is not int
        or issue.get("at") != legacy_record["at"]
        or issue.get("grant") != legacy_record["grant"]
    ):
        return False
    entries, metrics = read_issue(issue, False)
    if entries is None or len(entries) != len(legacy_record["entries"]):
        return False
    for (eid, eseal), expected in zip(entries, legacy_record["entries"], strict=True):
        if eid != expected["id"] or eseal not in (None, expected["seal"]):
            return False
    return metrics["publication_integrity"] in (None, "OK")


def legacy_article_days(store) -> dict[str, str]:
    """Return {article_id: legacy_day} from validated CURRENT.legacy_issues on a pinned store."""
    run = getattr(store, "run", None)
    if run is None or stop_pk(store) is None or "legacy_issues" not in run.marker:
        return {}
    legacy_issues = validate_legacy_issues(
        run.marker["legacy_issues"], expected_grant=run.permit.grant
    )
    return {
        entry["id"]: day for day, record in legacy_issues.items() for entry in record["entries"]
    }


def is_legacy_article_id(store, article_id: str) -> bool:
    """Whether `article_id` is already recorded in CURRENT.legacy_issues (including withdrawn)."""
    return type(article_id) is str and article_id in legacy_article_days(store)


def legacy_article_matches(legacy_record: dict, row: dict) -> bool:
    """Whether a published NEWS row on a legacy day still matches its pinned digest."""
    eid = row.get("sk")
    entry = next((e for e in legacy_record["entries"] if e["id"] == eid), None)
    if entry is None or entry["withdrawn"] is not False or "supplement" in row:
        return False
    if (
        row.get("grant") != legacy_record["grant"]
        or type(row.get("rank")) is not int
        or row.get("rank") != entry["rank"]
        or type(row.get("published_revision")) is not int
        or row.get("published_revision") != entry["first_revision"]
        or row.get("seal") != entry["seal"]
        or type(row.get("revision")) is not int
        or row["revision"] < entry["first_revision"]
    ):
        return False
    if "question_revision" in entry:
        try:
            qa = approved_attachment(row)
        except KeyError, TypeError, ValueError, AttributeError:
            return False
        return (
            qa is not None
            and type(qa.get("activated_revision")) is int
            and qa.get("activated_revision") == entry["question_revision"]
            and qa.get("digest") == entry["question_digest"]
        )
    return "question_approval" not in row


def build_legacy_issues(
    issues: list[dict], news_rows: list[dict], *, expected_grant: str, real_now: datetime
) -> dict:
    """Scan pre-pin ISSUE and NEWS rows and build non-body legacy_issues digests (fail-closed)."""
    news_by_id: dict[str, dict] = {}
    for row in news_rows:
        sk = row.get("sk")
        if type(sk) is not str or not sk or sk in news_by_id:
            raise ApiError(409, "UNAVAILABLE")
        news_by_id[sk] = row

    legacy_issues: dict[str, dict] = {}
    claimed_ids: set[str] = set()
    now_ts = real_now.timestamp()
    for issue in sorted(issues, key=lambda r: str(r.get("sk", ""))):
        day = issue.get("sk")
        at = issue.get("at")
        entries, metrics = read_issue(issue, False)
        if (
            not valid_issue_sk(day)
            or day in legacy_issues
            or issue.get("grant") != expected_grant
            or type(at) is not int
            or at <= 0
            or entries is None
            or metrics["publication_integrity"] not in (None, "OK")
        ):
            raise ApiError(409, "UNAVAILABLE")
        day_entries = []
        for rank, (article_id, issue_seal) in enumerate(entries, 1):
            if article_id in claimed_ids:
                raise ApiError(409, "UNAVAILABLE")
            row = news_by_id.get(article_id)
            if not row or "archived_at" in row or "supplement" in row:
                raise ApiError(409, "UNAVAILABLE")
            raw_end = row.get("expires_at")
            rev = row.get("revision")
            first_rev = row.get("published_revision")
            seal = row.get("seal")
            if (
                type(raw_end) is not int
                or now_ts >= raw_end
                or type(rev) is not int
                or rev < 1
                or type(first_rev) is not int
                or not (0 < first_rev <= rev)
                or row.get("grant") != expected_grant
                or row.get("listed") != day
                or row.get("rank") != rank
                or not named(seal)
                or (issue_seal is not None and seal != issue_seal)
            ):
                raise ApiError(409, "UNAVAILABLE")
            try:
                if not names_article(issue, row):
                    raise ApiError(409, "UNAVAILABLE")
            except KeyError, TypeError, ValueError, AttributeError:
                raise ApiError(409, "UNAVAILABLE") from None

            state = row.get("state")
            qa_entry = None
            if state == "PUBLISHED":
                try:
                    if not is_approved(row):
                        raise ApiError(409, "UNAVAILABLE")
                    if "question_approval" in row:
                        qa = approved_attachment(row)
                        if qa is None or type(qa.get("activated_revision")) is not int:
                            raise ApiError(409, "UNAVAILABLE")
                        qa_entry = qa
                except KeyError, TypeError, ValueError, AttributeError:
                    raise ApiError(409, "UNAVAILABLE") from None
                withdrawn = False
            elif state == "HIDDEN":
                if "question_approval" in row:
                    qa = row.get("question_approval")
                    if (
                        type(qa) is not dict
                        or type(qa.get("approved_at")) is not int
                        or not valid_issue_sk(qa.get("scheduled_for"))
                        or type(qa.get("activated_revision")) is not int
                        or not (first_rev < qa["activated_revision"] <= rev)
                        or not named(qa.get("digest"))
                    ):
                        raise ApiError(409, "UNAVAILABLE")
                    try:
                        expected_qa = question_approval(
                            row,
                            qa["approved_at"],
                            qa["scheduled_for"],
                            activated_revision=qa["activated_revision"],
                            approval=qa.get("approval"),
                        )
                    except KeyError, TypeError, ValueError, AttributeError:
                        raise ApiError(409, "UNAVAILABLE") from None
                    if qa != expected_qa:
                        raise ApiError(409, "UNAVAILABLE")
                    qa_entry = qa
                withdrawn = True
            else:
                raise ApiError(409, "UNAVAILABLE")

            entry = dict(
                id=article_id,
                rank=rank,
                first_revision=first_rev,
                seal=seal,
                withdrawn=withdrawn,
            )
            if qa_entry is not None:
                entry["question_revision"] = qa_entry["activated_revision"]
                entry["question_digest"] = qa_entry["digest"]
            day_entries.append(entry)
            claimed_ids.add(article_id)
        legacy_issues[day] = dict(at=at, grant=expected_grant, entries=day_entries)

    for sk, row in news_by_id.items():
        if sk in claimed_ids:
            continue
        if "question_approval" in row or "listed" in row:
            raise ApiError(409, "UNAVAILABLE")
        archived = "archived_at" in row and type(row.get("archived_at")) is int
        if row.get("state") == "PUBLISHED" and not archived:
            raise ApiError(409, "UNAVAILABLE")

    if legacy_issues:
        try:
            validate_legacy_issues(legacy_issues, expected_grant=expected_grant)
        except Hold:
            raise ApiError(409, "UNAVAILABLE") from None
    return legacy_issues


@dataclass(frozen=True)
class ReadModelArticle:
    """Validated read-model backing rows for one post-pin owner article."""

    issue_pk: str
    news_pk: str
    stop_pk: str
    article_id: str
    body: dict
    issue: dict
    question: dict | None = None
    question_issue: dict | None = None
    question_physical_revision: int | None = None


def _nonempty_str(value) -> bool:
    return type(value) is str and bool(value.strip())


def _valid_https_uri(value) -> bool:
    if (
        type(value) is not str
        or not value.startswith("https://")
        or any(c.isspace() or not c.isprintable() for c in value)
    ):
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return parsed.scheme == "https" and bool(parsed.netloc)


def _valid_question_dict(quiz) -> bool:
    """Strictly validate a reader Question dict for DailyShelf/present/feedback/OpenAPI."""
    if (
        not isinstance(quiz, dict)
        or not quiz
        or _has_forbidden_private_key(quiz)
        or not _QUESTION_REQUIRED_KEYS.issubset(quiz.keys())
        or not set(quiz).issubset(_QUESTION_ALLOWED_KEYS)
    ):
        return False
    if "topic" in quiz and not _nonempty_str(quiz["topic"]):
        return False
    if not _nonempty_str(quiz["situation"]) or not _nonempty_str(quiz["rationale"]):
        return False
    for field in ("choices", "reasons", "conditions"):
        seq = quiz[field]
        if not isinstance(seq, list) or len(seq) != 3 or any(not _nonempty_str(x) for x in seq):
            return False
    answer = quiz["answer"]
    if (
        not isinstance(answer, list | tuple)
        or len(answer) != 2
        or any(type(idx) is not int or idx not in (0, 1, 2) for idx in answer)
    ):
        return False
    return True


def _valid_source_entry(entry) -> bool:
    if (
        not isinstance(entry, dict)
        or not {"issuer", "url"}.issubset(entry.keys())
        or not set(entry).issubset({"issuer", "url", "kind", "published"})
        or not _nonempty_str(entry["issuer"])
        or not _valid_https_uri(entry["url"])
    ):
        return False
    if "kind" in entry and (type(entry["kind"]) is not str or entry["kind"] not in _SOURCE_KINDS):
        return False
    if "published" in entry and not valid_issue_sk(entry["published"]):
        return False
    return True


def _valid_read_item(item, *, eid: str, listed: str, first_rev: int) -> bool:
    """Strictly validate READ#NEWS body `item` against DailyShelf, read_article, and OpenAPI."""
    if (
        not isinstance(item, dict)
        or not item
        or "private_feature" in item
        or _has_forbidden_private_key(item)
        or item.get("id") != eid
        or not _ID_RE.fullmatch(eid)
        or item.get("date") != listed
        or item.get("state") != "PUBLISHED"
        or type(item.get("version")) is not int
        or item["version"] != first_rev
        or "question" not in item
        or type(item.get("news_kind")) is not str
        or item["news_kind"] not in _NEWS_KINDS
        or type(item.get("primary")) is not int
        or not (1 <= item["primary"] <= 13)
    ):
        return False
    for text_field in (
        "title",
        "summary",
        "explanation",
        "focus",
        "discussion",
        "relation",
        "topic",
    ):
        if not _nonempty_str(item.get(text_field)):
            return False
    if "related" in item:
        rel = item["related"]
        if (
            not isinstance(rel, list)
            or any(type(n) is not int or not (1 <= n <= 13) for n in rel)
            or len(rel) != len(set(rel))
        ):
            return False
    if "announced" in item and item["announced"] is not None:
        if not valid_issue_sk(item["announced"]):
            return False
    try:
        req_article_fields = article_fields(item)
    except Hold:
        return False
    if not set(req_article_fields).issubset(item.keys()):
        return False
    if "article_format" in item:
        detail = item.get("detail")
        if (
            item["article_format"] != "six"
            or not _nonempty_str(detail)
            or len(detail) > 300
            or item["question"] is not None
        ):
            return False
    elif any(k in item for k in BODY_FIELDS):
        for bf in BODY_FIELDS:
            val = item.get(bf)
            if not _nonempty_str(val) or len(val) > 300:
                return False
    if "related_note" in item:
        note = item["related_note"]
        if not _nonempty_str(note) or len(note) > 100:
            return False
    if "sources" in item and item["sources"] is not None:
        sources = item["sources"]
        if (
            not isinstance(sources, list)
            or not sources
            or any(not _valid_source_entry(s) for s in sources)
        ):
            return False
        if "source" in item and item["source"] is not None and not _nonempty_str(item["source"]):
            return False
        if "url" in item and item["url"] is not None and not _valid_https_uri(item["url"]):
            return False
    else:
        if not _nonempty_str(item.get("source")) or not _valid_https_uri(item.get("url")):
            return False
    if "source_kind" in item and item["source_kind"] is not None:
        if type(item["source_kind"]) is not str or item["source_kind"] not in _SOURCE_KINDS:
            return False
    if "source_date" in item and item["source_date"] is not None:
        if not valid_issue_sk(item["source_date"]):
            return False
    if item["question"] is not None and not _valid_question_dict(item["question"]):
        return False
    return True


def valid_read_target(value, *, expected_target: dict) -> bool:
    """Whether a persisted read-model target belongs to `expected_target`'s ledger and readers."""
    return (
        type(value) is dict
        and set(value) == {"ledger", "run", "readers"}
        and type(expected_target) is dict
        and value["ledger"] == expected_target.get("ledger")
        and value["readers"] == expected_target.get("readers")
        and type(value["run"]) is str
        and bool(_LEDGER_RE.fullmatch(value["run"]))
    )


def _valid_read_article_id(value) -> bool:
    return (
        type(value) is str
        and bool(value)
        and value.isprintable()
        and not any(c.isspace() or c == "#" for c in value)
    )


def valid_read_issue_row(
    row,
    *,
    expected_pk: str,
    expected_grant: str,
    expected_target: dict,
) -> bool:
    """Strictly validate one persisted READ#ISSUE row on read (fail-closed)."""
    if (
        not isinstance(row, dict)
        or not row
        or row.get("pk") != expected_pk
        or type(row.get("revision")) is not int
        or row["revision"] < 1
        or not valid_issue_sk(row.get("sk"))
        or "expires_at" in row
        or "retention_until" in row
        or "sim_expires" in row
        or "item" in row
        or "question" in row
        or _has_forbidden_private_key(row)
        or not (_READ_ISSUE_REQUIRED_KEYS | {"revision"}).issubset(row.keys())
        or not set(row).issubset(_READ_ISSUE_ALLOWED_KEYS | {"revision"})
    ):
        return False
    ids = row["ids"]
    seals = row["seals"]
    first_revisions = row["first_revisions"]
    if (
        row["grant"] != expected_grant
        or not valid_read_target(row["target"], expected_target=expected_target)
        or not isinstance(ids, list)
        or not isinstance(seals, list)
        or not isinstance(first_revisions, list)
        or not (len(ids) == len(seals) == len(first_revisions))
        or any(not _valid_read_article_id(v) for v in ids)
        or len(ids) != len(set(ids))
        or any(not named(v) for v in seals)
        or any(type(v) is not int or v < 1 for v in first_revisions)
        or type(row["at"]) is not int
        or moment(row["at"]) is None
        or type(row["cutoff"]) is not int
        or type(row["partial"]) is not bool
        or any(
            type(row[k]) is not int or row[k] < 0
            for k in ("pending", "candidates", "stale", "carry")
        )
        or not isinstance(row["publication_snapshot"], dict)
    ):
        return False
    if "question_updates" in row:
        updates = row["question_updates"]
        if not isinstance(updates, list) or not updates:
            return False
        seen_q = set()
        for entry in updates:
            if (
                not isinstance(entry, dict)
                or set(entry) != {"id", "first_revision", "activated_revision"}
                or not _valid_read_article_id(entry["id"])
                or entry["id"] in seen_q
                or type(entry["first_revision"]) is not int
                or entry["first_revision"] < 1
                or type(entry["activated_revision"]) is not int
                or entry["activated_revision"] <= entry["first_revision"]
            ):
                return False
            seen_q.add(entry["id"])
    return publication_metrics(row)["publication_integrity"] == "OK"


def valid_read_news_body_row(
    row,
    issue: dict,
    *,
    expected_pk: str,
    expected_grant: str,
    expected_target: dict,
    real_now: datetime,
    max_retention: timedelta = RETENTION,
) -> bool:
    """Strictly validate one persisted READ#NEWS body row against its READ#ISSUE row."""
    if (
        not isinstance(row, dict)
        or not row
        or row.get("pk") != expected_pk
        or type(row.get("revision")) is not int
        or row["revision"] < 1
        or set(row) != _READ_NEWS_BODY_KEYS | {"revision"}
        or _has_forbidden_private_key(row)
    ):
        return False
    end = row["expires_at"]
    ret = row["retention_until"]
    max_end = int((real_now + max_retention).timestamp())
    if (
        type(end) is not int
        or type(ret) is not int
        or end != ret
        or not real_now.timestamp() < end <= max_end
    ):
        return False
    eid = row["id"]
    first_rev = row["first_revision"]
    rank = row["rank"]
    if (
        not _valid_read_article_id(eid)
        or type(first_rev) is not int
        or first_rev < 1
        or type(rank) is not int
        or rank < 1
    ):
        return False
    try:
        expected_sk = read_news_sk(eid, first_rev, question=False)
    except Hold:
        return False
    if (
        row["sk"] != expected_sk
        or row["listed"] != issue["sk"]
        or row["grant"] != expected_grant
        or row["grant"] != issue["grant"]
        or not valid_read_target(row["target"], expected_target=expected_target)
        or row["target"] != issue["target"]
        or not named(row["seal"])
        or rank > len(issue["ids"])
        or issue["ids"][rank - 1] != eid
        or issue["seals"][rank - 1] != row["seal"]
        or issue["first_revisions"][rank - 1] != first_rev
        or not isinstance(row["source_digests"], list)
        or len(row["source_digests"]) > MAX_SOURCE_DIGESTS
        or any(not is_hex64(d) for d in row["source_digests"])
    ):
        return False
    return _valid_read_item(row["item"], eid=eid, listed=row["listed"], first_rev=first_rev)


def valid_read_news_question_row(
    q_row,
    body: dict,
    q_issue: dict,
    qu_entry: dict,
    *,
    expected_pk: str,
    expected_grant: str,
    expected_target: dict,
    real_now: datetime,
    max_retention: timedelta = RETENTION,
) -> bool:
    """Strictly validate one persisted READ#NEWS #Q row against both body and q_issue."""
    if (
        not isinstance(q_row, dict)
        or not q_row
        or q_row.get("pk") != expected_pk
        or type(q_row.get("revision")) is not int
        or q_row["revision"] < 1
        or set(q_row) != _READ_NEWS_QUESTION_KEYS | {"revision"}
        or _has_forbidden_private_key(q_row)
    ):
        return False
    end = q_row["expires_at"]
    ret = q_row["retention_until"]
    max_end = int((real_now + max_retention).timestamp())
    if (
        type(end) is not int
        or type(ret) is not int
        or end != ret
        or not real_now.timestamp() < end <= max_end
    ):
        return False
    if (
        body["item"].get("question") is not None
        or "article_format" in body["item"]
        or not valid_issue_sk(q_issue.get("sk"))
        or q_issue["sk"] <= body["listed"]
        or qu_entry.get("id") != body["id"]
        or qu_entry.get("first_revision") != body["first_revision"]
    ):
        return False
    try:
        expected_q_sk = read_news_sk(body["id"], body["first_revision"], question=True)
    except Hold:
        return False
    return (
        q_row["sk"] == expected_q_sk
        and q_row["id"] == body["id"]
        and q_row["first_revision"] == body["first_revision"]
        and q_row["listed"] == body["listed"]
        and q_row["seal"] == body["seal"]
        and q_row["grant"] == expected_grant == body["grant"] == q_issue["grant"]
        and valid_read_target(q_row["target"], expected_target=expected_target)
        and q_row["target"] == q_issue["target"]
        and type(q_row["activated_revision"]) is int
        and q_row["activated_revision"] == qu_entry["activated_revision"]
        and q_row["activated_revision"] > body["first_revision"]
        and q_row["scheduled_for"] == q_issue["sk"]
        and named(q_row["question_digest"])
        and isinstance(q_row["source_digests"], list)
        and len(q_row["source_digests"]) <= MAX_SOURCE_DIGESTS
        and all(is_hex64(d) for d in q_row["source_digests"])
        and q_row["source_digests"] == body["source_digests"]
        and _valid_question_dict(q_row["question"])
    )


def read_model_item(body: dict, question: dict | None = None) -> dict:
    """Project one validated READ#NEWS body (and optional validated #Q) into a reader item."""
    item = deepcopy(body["item"])
    if question is not None:
        item["question"] = deepcopy(question["question"])
        item["version"] = question["activated_revision"]
    return item


def read_model_expiry_sec(news: ReadModelArticle) -> int:
    """Shortest real-clock expiry second across body and active #Q READ#NEWS rows."""
    ends = [news.body.get("expires_at")]
    if news.question is not None:
        ends.append(news.question.get("expires_at"))
    if any(type(e) is not int for e in ends):
        raise Hold("PERMISSION_CHANGED")
    return min(ends)


def read_guards(store, key: str, news) -> tuple[tuple[str, str, int | None], ...]:
    """Build atomic ConditionCheckItem tuples for reader writes on READ#NEWS or legacy/daily NEWS."""
    if news is None:
        return ()
    if isinstance(news, ReadModelArticle):
        guards: list[tuple[str, str, int | None]] = [
            (news.stop_pk, article_stop_sk(news.article_id), None),
        ]
        seen_digests: list[str] = []
        for digest_val in news.body["source_digests"]:
            if digest_val not in seen_digests:
                seen_digests.append(digest_val)
        if news.question is not None:
            for digest_val in news.question["source_digests"]:
                if digest_val not in seen_digests:
                    seen_digests.append(digest_val)
        if len(seen_digests) > MAX_SOURCE_DIGESTS:
            raise Hold("STORAGE_LIMIT")
        for digest_val in seen_digests:
            guards.append((news.stop_pk, source_stop_sk(digest_val), None))
        guards.append((news.news_pk, news.body["sk"], news.body["revision"]))
        if news.question is not None:
            guards.append((news.news_pk, news.question["sk"], news.question["revision"]))
        else:
            q_sk = read_news_sk(news.article_id, news.body["first_revision"], question=True)
            q_rev = news.question_physical_revision
            if q_rev is not None and (type(q_rev) is not int or q_rev < 1):
                raise Hold("STORE_CONFLICT")
            guards.append((news.news_pk, q_sk, q_rev))
        guards.append((news.issue_pk, news.issue["sk"], news.issue["revision"]))
        if news.question_issue is not None and news.question_issue["sk"] != news.issue["sk"]:
            guards.append(
                (news.issue_pk, news.question_issue["sk"], news.question_issue["revision"])
            )
        return tuple(guards)
    guards = [("NEWS", key, news["revision"])]
    stop = stop_pk(store)
    if stop is not None:
        guards.append((stop, article_stop_sk(key), None))
        digests = source_digests_for_row(news)
        if digests is None:
            raise Hold("PERMISSION_CHANGED")
        for digest_val in digests:
            guards.append((stop, source_stop_sk(digest_val), None))
    return tuple(guards)


def find_read_news_body_for_takedown(
    store, article_id: str, *, expected_grant: str | None = None
) -> dict | None:
    """Locate a physical READ#NEWS body row for emergency takedown even if SIM#NEWS expired."""
    if stop_pk(store) is None or not _valid_read_article_id(article_id):
        return None
    news_pk = read_pk(store.target["ledger"], "NEWS")
    candidates = [
        row
        for row in Store.query(store, news_pk, article_id + "#")
        if type(row.get("sk")) is str
        and not row["sk"].endswith("#Q")
        and row.get("id") == article_id
        and (expected_grant is None or row.get("grant") == expected_grant)
    ]
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda r: r["first_revision"] if type(r.get("first_revision")) is int else 0,
    )


def takedown_versions(store, article_id: str, read_body: dict) -> set[int]:
    """Valid revision numbers accepted for emergency takedown when SIM#NEWS already expired."""
    phys_news = Store.get(store, "NEWS", article_id)
    return {
        v
        for v in (
            read_body.get("first_revision"),
            read_body.get("revision"),
            phys_news.get("revision") if phys_news else None,
        )
        if type(v) is int and v >= 1
    }


def takedown_decision_key(
    store, article_id: str, version: int, now, *, suffix: str = "HIDE"
) -> dict:
    """Return a non-colliding DECISION key for read-model-only emergency takedowns."""
    from pjt03.daily.desk import decision_key

    base = decision_key(store, article_id, version)
    if not Store.get(store, base["pk"], base["sk"]):
        return base
    ts = real_now_ms(store, now)
    candidate = dict(pk=base["pk"], sk=f"{base['sk']}#{suffix}#{ts}")
    seq = 1
    while Store.get(store, candidate["pk"], candidate["sk"]):
        candidate = dict(pk=base["pk"], sk=f"{base['sk']}#{suffix}#{ts}#{seq}")
        seq += 1
    return candidate
