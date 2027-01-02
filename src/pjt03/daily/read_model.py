"""Owner read-model partition rules and immutable STOP records for pinned ledgers."""

import re
from datetime import date, datetime, timedelta

from pjt03.common.clock import earliest, millis
from pjt03.common.config import Hold

READ_KINDS = frozenset({"ISSUE", "NEWS", "STOP"})
MAX_TX_OPS = 100
MAX_ITEM_BYTES = 390_000
MAX_TX_BYTES = 3_400_000

_LEDGER_RE = re.compile(r"^[a-f0-9]{32}$")
_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")
_ISO_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_READ_PK_RE = re.compile(r"^READ#([a-f0-9]{32})#owner#(ISSUE|NEWS|STOP)$")
_SOURCE_STOP_RE = re.compile(r"^SOURCE#[a-f0-9]{64}$")
_READ_NEWS_SK_RE = re.compile(r"^([^\s#]+)#([1-9][0-9]*)(#Q)?$")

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
    """Recursively detect any forbidden private key inside nested dicts or lists."""
    if isinstance(value, dict):
        if _FORBIDDEN_PRIVATE_KEYS & value.keys():
            return True
        return any(_has_forbidden_private_key(v) for v in value.values())
    if isinstance(value, list):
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
        or len(ids) != len(set(ids))
        or any(type(v) is not str or not v.strip() for v in ids + seals)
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
