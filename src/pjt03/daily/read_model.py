"""Owner read-model partition rules and immutable STOP records for pinned ledgers."""

import re

from pjt03.common.clock import millis
from pjt03.common.config import Hold

READ_KINDS = frozenset({"ISSUE", "NEWS", "STOP"})
_LEDGER_RE = re.compile(r"^[a-f0-9]{32}$")
_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")
_READ_PK_RE = re.compile(r"^READ#([a-f0-9]{32})#owner#(ISSUE|NEWS|STOP)$")
_SOURCE_STOP_RE = re.compile(r"^SOURCE#[a-f0-9]{64}$")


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
