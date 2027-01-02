"""Offline comparison and adoption-gate evaluator for Issue #191 course vector retrieval.

Pure offline utility using the Python standard library only:
- No network requests, no paid API calls, no AWS access.
- Emits only public candidate hints (``status``, ``lecture``, ``strength``) and aggregate
  metrics; never exposes raw similarity scores or course material text.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sqlite3
import struct
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

COMMON_SLUG = "common"
INDEXED_LECTURES = tuple(range(1, 9))
UNINDEXED_LECTURES = tuple(range(9, 14))
ALL_LECTURES = tuple(range(1, 14))
DEFAULT_LECTURE_MAP: dict[str, int] = {f"lecture-{i:02d}": i for i in INDEXED_LECTURES}

DEV_A_REQUIRED_SIZE = 50
DEV_A_MIN_NET_GAIN = 5
REQUIRED_TRIALS = 3

Strength = Literal["強", "中", "弱"]
Status = Literal["候補あり", "候補なし"]

_WORD_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{1,63}")
_JP_RUN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]{2,}")


@dataclass(frozen=True)
class SearchPolicy:
    """Thresholds and dimension-truncation settings shared across vector/lexical searchers."""

    target_dim: int | None = None
    min_score: float = 0.35
    medium_score: float = 0.50
    strong_score: float = 0.70
    min_margin: float = 0.05

    def __post_init__(self) -> None:
        if self.target_dim is not None and (
            type(self.target_dim) is not int or self.target_dim < 1
        ):
            raise ValueError("target_dim must be a positive integer or None")
        for name, val in (
            ("min_score", self.min_score),
            ("medium_score", self.medium_score),
            ("strong_score", self.strong_score),
            ("min_margin", self.min_margin),
        ):
            if isinstance(val, bool) or not isinstance(val, int | float) or not math.isfinite(val):
                raise ValueError(f"{name} must be a finite number")
        if not (0.0 <= self.min_score <= self.medium_score <= self.strong_score <= 1.0):
            raise ValueError("score thresholds must satisfy 0 <= min <= medium <= strong <= 1")
        if self.min_margin < 0.0:
            raise ValueError("min_margin must be non-negative")


@dataclass(frozen=True)
class CandidateHint:
    """Public retrieval output: lecture number + strength band, or no candidate."""

    status: Status
    lecture: int | None = None
    strength: Strength | None = None

    def to_public_dict(self) -> dict[str, str | int | None]:
        return {
            "status": self.status,
            "lecture": self.lecture,
            "strength": self.strength,
        }


NO_CANDIDATE = CandidateHint(status="候補なし", lecture=None, strength=None)


@dataclass(frozen=True)
class IndexRecord:
    """Validated chunk entry loaded from a schema_version=2 course index."""

    lecture_slug: str
    lecture: int | None  # None iff lecture_slug == common_slug
    text: str
    embedding: tuple[float, ...]


@dataclass(frozen=True)
class IndexAudit:
    """Integrity metadata for an offline course index (B-4)."""

    schema_version: str
    index_sha256: str
    embedding_dim: int
    total_chunks: int
    counts_by_lecture: dict[str, int]

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "index_sha256": self.index_sha256,
            "embedding_dim": self.embedding_dim,
            "total_chunks": self.total_chunks,
            "counts_by_lecture": dict(self.counts_by_lecture),
        }


@dataclass(frozen=True)
class GateResult:
    """Outcome of the Issue #191 four-condition adoption gate."""

    adopt: bool
    reasons: tuple[str, ...]
    metrics: dict[str, int]

    def to_dict(self) -> dict[str, object]:
        return {
            "adopt": self.adopt,
            "reasons": list(self.reasons),
            "metrics": dict(self.metrics),
        }


# ---------------------------------------------------------------------------
# Vector math & B-4 input integrity validation
# ---------------------------------------------------------------------------


def encode_float32_blob(values: Sequence[float]) -> bytes:
    """Encode a float sequence as little-endian IEEE 754 float32 bytes."""
    if not values:
        raise ValueError("vector must not be empty")
    return struct.pack(f"<{len(values)}f", *values)


def decode_float32_blob(blob: bytes | memoryview) -> tuple[float, ...]:
    """Decode little-endian float32 BLOB into a tuple of floats."""
    if not isinstance(blob, bytes | bytearray | memoryview):
        raise ValueError("embedding blob must be bytes-like")
    raw = bytes(blob)
    if not raw or len(raw) % 4 != 0:
        raise ValueError("embedding blob must be non-empty and a multiple of 4 bytes")
    count = len(raw) // 4
    return struct.unpack(f"<{count}f", raw)


def validate_vector(vec: Sequence[float], *, expected_dim: int | None = None) -> tuple[float, ...]:
    """Verify finite values (reject NaN/Inf), matching dimension, and non-zero L2 norm."""
    if not isinstance(vec, Sequence) or isinstance(vec, str | bytes | bytearray) or not vec:
        raise ValueError("vector must be a non-empty numeric sequence")
    out: list[float] = []
    sq_sum = 0.0
    for item in vec:
        if isinstance(item, bool) or not isinstance(item, int | float):
            raise ValueError("vector elements must be finite real numbers")
        val = float(item)
        if not math.isfinite(val):
            raise ValueError("vector contains non-finite value (NaN or Inf)")
        out.append(val)
        sq_sum += val * val
    if expected_dim is not None and len(out) != expected_dim:
        raise ValueError(f"vector dimension mismatch: expected {expected_dim}, got {len(out)}")
    norm = math.sqrt(sq_sum)
    if not math.isfinite(norm) or norm == 0.0:
        raise ValueError("vector must have non-zero finite L2 norm")
    return tuple(out)


def truncate_and_normalize(
    vec: Sequence[float], target_dim: int | None = None
) -> tuple[float, ...]:
    """Validate full vector, optionally slice prefix to target_dim, and L2-normalize."""
    full = validate_vector(vec)
    if target_dim is None:
        sliced = full
    else:
        if type(target_dim) is not int or not 1 <= target_dim <= len(full):
            raise ValueError(f"target_dim {target_dim} out of bounds for dim {len(full)}")
        sliced = validate_vector(full[:target_dim], expected_dim=target_dim)
    norm = math.sqrt(sum(x * x for x in sliced))
    return tuple(x / norm for x in sliced)


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Compute cosine similarity between two equal-dimension unit vectors (clamped to [-1, 1])."""
    if len(a) != len(b) or not a:
        raise ValueError("cosine_similarity requires non-empty equal-dimension vectors")
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    if not math.isfinite(dot):
        raise ValueError("non-finite similarity")
    return max(-1.0, min(1.0, dot))


# ---------------------------------------------------------------------------
# SQLite schema_version=2 loader & integrity verification (B-4)
# ---------------------------------------------------------------------------


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {row[1] for row in rows}


def _read_index_from_conn(
    conn: sqlite3.Connection,
    *,
    course_slug: str,
    lecture_map: Mapping[str, int],
    common_slug: str,
    file_sha256: str | None,
) -> tuple[list[IndexRecord], IndexAudit]:
    meta_rows = dict(conn.execute("SELECT key, value FROM index_meta").fetchall())
    schema_version = str(meta_rows.get("schema_version", ""))
    if schema_version != "2":
        raise ValueError(f"unsupported schema_version: {schema_version!r}")

    for slug, lec in lecture_map.items():
        if not isinstance(slug, str) or not slug or slug == common_slug:
            raise ValueError(f"invalid lecture slug: {slug!r}")
        if type(lec) is not int or not 1 <= lec <= 13:
            raise ValueError(f"invalid lecture number: {lec!r}")

    chunk_cols = _table_columns(conn, "chunks")
    if "embedding" not in chunk_cols:
        raise ValueError("chunks table is missing embedding column")

    if "block_id" in chunk_cols:
        query = """
            SELECT m.lecture_slug, b.content, c.embedding
            FROM chunks c
            JOIN blocks b ON c.block_id = b.id
            JOIN materials m ON b.material_id = m.id
            WHERE m.course_slug = ? AND m.visible = 1
            ORDER BY c.rowid
        """
    elif "material_id" in chunk_cols and "content" in chunk_cols:
        query = """
            SELECT m.lecture_slug, c.content, c.embedding
            FROM chunks c
            JOIN materials m ON c.material_id = m.id
            WHERE m.course_slug = ? AND m.visible = 1
            ORDER BY c.rowid
        """
    else:
        raise ValueError("chunks table must have block_id or (material_id, content)")

    records: list[IndexRecord] = []
    counts: dict[str, int] = {}
    expected_dim: int | None = None
    content_hasher = hashlib.sha256()

    for lecture_slug, content, raw_blob in conn.execute(query, (course_slug,)):
        if lecture_slug == common_slug:
            lecture_num: int | None = None
        elif lecture_slug in lecture_map:
            lecture_num = lecture_map[lecture_slug]
        else:
            continue

        decoded = decode_float32_blob(raw_blob)
        vec = validate_vector(decoded, expected_dim=expected_dim)
        if expected_dim is None:
            expected_dim = len(vec)

        text = content if isinstance(content, str) else ""
        records.append(IndexRecord(lecture_slug, lecture_num, text, vec))
        counts[lecture_slug] = counts.get(lecture_slug, 0) + 1
        content_hasher.update(lecture_slug.encode("utf-8"))
        content_hasher.update(b"\x00")
        content_hasher.update(bytes(raw_blob))
        content_hasher.update(b"\x00")

    if not records or expected_dim is None:
        raise ValueError("no valid visible chunks found in course index")

    audit = IndexAudit(
        schema_version=schema_version,
        index_sha256=file_sha256 if file_sha256 is not None else content_hasher.hexdigest(),
        embedding_dim=expected_dim,
        total_chunks=len(records),
        counts_by_lecture=dict(sorted(counts.items())),
    )
    return records, audit


def load_sqlite_index(
    source: Path | str | sqlite3.Connection,
    *,
    course_slug: str = "aie-2026",
    lecture_map: Mapping[str, int] = DEFAULT_LECTURE_MAP,
    expected_sha256: str | None = None,
    common_slug: str = COMMON_SLUG,
) -> tuple[list[IndexRecord], IndexAudit]:
    """Load and validate a schema_version=2 SQLite course index (file path or in-memory conn)."""
    if isinstance(source, sqlite3.Connection):
        records, audit = _read_index_from_conn(
            source,
            course_slug=course_slug,
            lecture_map=lecture_map,
            common_slug=common_slug,
            file_sha256=None,
        )
        if expected_sha256 is not None and audit.index_sha256 != expected_sha256:
            raise ValueError("index sha256 mismatch")
        return records, audit

    path = Path(source).resolve(strict=True)
    with path.open("rb") as fh:
        file_sha256 = hashlib.file_digest(fh, "sha256").hexdigest()
    if expected_sha256 is not None and file_sha256 != expected_sha256:
        raise ValueError("index sha256 mismatch")
    uri = f"{path.as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        return _read_index_from_conn(
            conn,
            course_slug=course_slug,
            lecture_map=lecture_map,
            common_slug=common_slug,
            file_sha256=file_sha256,
        )


# ---------------------------------------------------------------------------
# Shared B-1..B-3 candidate selection (threshold, margin, common suppression)
# ---------------------------------------------------------------------------


def select_candidate(
    scores_by_lecture: Mapping[int, float],
    policy: SearchPolicy,
    *,
    common_score: float | None = None,
) -> CandidateHint:
    """Apply threshold, top1-top2 margin, and common-top1 suppression; emit public hint only."""
    ranked: list[tuple[float, bool, int]] = []
    for lec, score in scores_by_lecture.items():
        if type(lec) is not int or not 1 <= lec <= 13:
            raise ValueError(f"invalid lecture number: {lec!r}")
        if (
            isinstance(score, bool)
            or not isinstance(score, int | float)
            or not math.isfinite(score)
        ):
            raise ValueError(f"invalid score for lecture {lec}")
        ranked.append((float(score), False, lec))
    if common_score is not None:
        if (
            isinstance(common_score, bool)
            or not isinstance(common_score, int | float)
            or not math.isfinite(common_score)
        ):
            raise ValueError("invalid common_score")
        ranked.append((float(common_score), True, 0))

    if not ranked:
        return NO_CANDIDATE

    # Sort descending by score; on exact tie, common wins (fail closed) before lower lecture number.
    ranked.sort(key=lambda item: (-item[0], not item[1], item[2]))
    top_score, top_is_common, top_lecture = ranked[0]

    # B-3: if common is top-1 (or tied for top-1), return no candidate.
    if top_is_common:
        return NO_CANDIDATE

    # B-1: minimum score threshold.
    if top_score < policy.min_score:
        return NO_CANDIDATE

    # B-2: minimum margin against runner-up (another lecture or common).
    if len(ranked) >= 2:
        second_score = ranked[1][0]
        if top_score - second_score < policy.min_margin:
            return NO_CANDIDATE

    if top_score >= policy.strong_score:
        band: Strength = "強"
    elif top_score >= policy.medium_score:
        band = "中"
    else:
        band = "弱"
    return CandidateHint(status="候補あり", lecture=top_lecture, strength=band)


# ---------------------------------------------------------------------------
# Four offline search methods
# ---------------------------------------------------------------------------


def tokenize(text: str) -> frozenset[str]:
    """Extract normalized alphanumeric words and Japanese character bigrams."""
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    norm = unicodedata.normalize("NFKC", text).casefold()
    tokens = set(_WORD_RE.findall(norm))
    for run in _JP_RUN_RE.findall(norm):
        for i in range(len(run) - 1):
            tokens.add(run[i : i + 2])
    return frozenset(tokens)


class LexicalBaselineSearcher:
    """Method 1: Offline lexical overlap baseline over lecture docs (and optional common)."""

    def __init__(
        self,
        lecture_texts: Mapping[int, str],
        *,
        common_text: str | None = None,
        policy: SearchPolicy | None = None,
    ) -> None:
        self.policy = policy or SearchPolicy(
            min_score=0.20, medium_score=0.40, strong_score=0.65, min_margin=0.05
        )
        self._lecture_tokens = {lec: tokenize(text) for lec, text in lecture_texts.items()}
        self._common_tokens = tokenize(common_text) if common_text is not None else None

    @classmethod
    def from_records(
        cls,
        records: Sequence[IndexRecord],
        *,
        policy: SearchPolicy | None = None,
    ) -> LexicalBaselineSearcher:
        by_lecture: dict[int, list[str]] = {}
        common_parts: list[str] = []
        for rec in records:
            if rec.lecture is None:
                common_parts.append(rec.text)
            else:
                by_lecture.setdefault(rec.lecture, []).append(rec.text)
        return cls(
            {lec: "\n".join(parts) for lec, parts in by_lecture.items()},
            common_text="\n".join(common_parts) if common_parts else None,
            policy=policy,
        )

    def search(self, query_text: str) -> CandidateHint:
        q_tokens = tokenize(query_text)
        if not q_tokens:
            return NO_CANDIDATE
        denom = float(len(q_tokens))
        scores = {
            lec: len(q_tokens & tokens) / denom for lec, tokens in self._lecture_tokens.items()
        }
        common_score = (
            len(q_tokens & self._common_tokens) / denom if self._common_tokens is not None else None
        )
        return select_candidate(scores, self.policy, common_score=common_score)


class TruncatedVectorSearcher:
    """Method 2: Exhaustive cosine search over truncated & L2 re-normalized chunk vectors."""

    def __init__(
        self,
        records: Sequence[IndexRecord],
        *,
        policy: SearchPolicy | None = None,
    ) -> None:
        if not records:
            raise ValueError("records must not be empty")
        self.policy = policy or SearchPolicy()
        full_dim = len(records[0].embedding)
        self.source_dim = full_dim
        self.active_dim = self.policy.target_dim or full_dim
        self._chunks: list[tuple[int | None, tuple[float, ...]]] = []
        for rec in records:
            validate_vector(rec.embedding, expected_dim=full_dim)
            normed = truncate_and_normalize(rec.embedding, self.policy.target_dim)
            self._chunks.append((rec.lecture, normed))

    def search(self, query_vector: Sequence[float]) -> CandidateHint:
        q = truncate_and_normalize(query_vector, self.policy.target_dim)
        if len(q) != self.active_dim:
            raise ValueError(f"query dimension mismatch: expected {self.active_dim}, got {len(q)}")
        lecture_scores: dict[int, float] = {}
        common_score: float | None = None
        for lecture, vec in self._chunks:
            sim = cosine_similarity(q, vec)
            if lecture is None:
                common_score = sim if common_score is None else max(common_score, sim)
            else:
                prev = lecture_scores.get(lecture)
                lecture_scores[lecture] = sim if prev is None else max(prev, sim)
        return select_candidate(lecture_scores, self.policy, common_score=common_score)


class CentroidVectorSearcher:
    """Method 3: Per-lecture (and common) normalized centroid cosine search."""

    def __init__(
        self,
        records: Sequence[IndexRecord],
        *,
        policy: SearchPolicy | None = None,
    ) -> None:
        if not records:
            raise ValueError("records must not be empty")
        self.policy = policy or SearchPolicy()
        full_dim = len(records[0].embedding)
        self.source_dim = full_dim
        self.active_dim = self.policy.target_dim or full_dim
        buckets: dict[int | None, list[tuple[float, ...]]] = {}
        for rec in records:
            validate_vector(rec.embedding, expected_dim=full_dim)
            normed = truncate_and_normalize(rec.embedding, self.policy.target_dim)
            buckets.setdefault(rec.lecture, []).append(normed)

        self.lecture_centroids: dict[int, tuple[float, ...]] = {}
        self.common_centroid: tuple[float, ...] | None = None
        for bucket, vecs in buckets.items():
            mean = [sum(v[i] for v in vecs) / len(vecs) for i in range(self.active_dim)]
            centroid = truncate_and_normalize(mean)
            if bucket is None:
                self.common_centroid = centroid
            else:
                self.lecture_centroids[bucket] = centroid

    def search(self, query_vector: Sequence[float]) -> CandidateHint:
        q = truncate_and_normalize(query_vector, self.policy.target_dim)
        if len(q) != self.active_dim:
            raise ValueError(f"query dimension mismatch: expected {self.active_dim}, got {len(q)}")
        scores = {
            lec: cosine_similarity(q, centroid) for lec, centroid in self.lecture_centroids.items()
        }
        common_score = (
            cosine_similarity(q, self.common_centroid) if self.common_centroid is not None else None
        )
        return select_candidate(scores, self.policy, common_score=common_score)


class CatalogEmbeddingSearcher:
    """Method 4: Embedding baseline over only the 13-row lecture catalog (lectures 1..13)."""

    def __init__(
        self,
        catalog_vectors: Mapping[int, Sequence[float]],
        *,
        policy: SearchPolicy | None = None,
    ) -> None:
        if set(catalog_vectors) != set(ALL_LECTURES):
            raise ValueError("catalog_vectors must contain exactly lectures 1 through 13")
        self.policy = policy or SearchPolicy()
        first_dim = len(next(iter(catalog_vectors.values())))
        self.source_dim = first_dim
        self.active_dim = self.policy.target_dim or first_dim
        self.vectors: dict[int, tuple[float, ...]] = {}
        for lec in ALL_LECTURES:
            vec = validate_vector(catalog_vectors[lec], expected_dim=first_dim)
            self.vectors[lec] = truncate_and_normalize(vec, self.policy.target_dim)

    @classmethod
    def from_catalog(
        cls,
        catalog: Mapping[int, str],
        embed_fn: Callable[[str], Sequence[float]],
        *,
        policy: SearchPolicy | None = None,
    ) -> CatalogEmbeddingSearcher:
        if set(catalog) != set(ALL_LECTURES):
            raise ValueError("catalog must contain exactly lectures 1 through 13")
        return cls({lec: embed_fn(catalog[lec]) for lec in ALL_LECTURES}, policy=policy)

    def search(self, query_vector: Sequence[float]) -> CandidateHint:
        q = truncate_and_normalize(query_vector, self.policy.target_dim)
        if len(q) != self.active_dim:
            raise ValueError(f"query dimension mismatch: expected {self.active_dim}, got {len(q)}")
        scores = {lec: cosine_similarity(q, vec) for lec, vec in self.vectors.items()}
        return select_candidate(scores, self.policy, common_score=None)


# ---------------------------------------------------------------------------
# Adoption gate evaluation (Issue #191 confirmed 4 conditions)
# ---------------------------------------------------------------------------


def _require_int(name: str, value: object, *, minimum: int | None = None) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an int")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def evaluate_adoption_gate(
    *,
    dev_a_total: int,
    baseline_dev_a_correct: int,
    candidate_dev_a_correct: int,
    lectures_9_13_regressions: int,
    baseline_unrelated_fp: int,
    candidate_unrelated_fp: int,
    trials: int,
    baseline_unstable: int,
    candidate_unstable: int,
) -> GateResult:
    """Evaluate all 4 Issue #191 adoption conditions; adopt=True iff every condition passes."""
    total = _require_int("dev_a_total", dev_a_total, minimum=1)
    base_ok = _require_int("baseline_dev_a_correct", baseline_dev_a_correct, minimum=0)
    cand_ok = _require_int("candidate_dev_a_correct", candidate_dev_a_correct, minimum=0)
    reg_9_13 = _require_int("lectures_9_13_regressions", lectures_9_13_regressions, minimum=0)
    base_fp = _require_int("baseline_unrelated_fp", baseline_unrelated_fp, minimum=0)
    cand_fp = _require_int("candidate_unrelated_fp", candidate_unrelated_fp, minimum=0)
    trial_count = _require_int("trials", trials, minimum=1)
    base_unst = _require_int("baseline_unstable", baseline_unstable, minimum=0)
    cand_unst = _require_int("candidate_unstable", candidate_unstable, minimum=0)

    if total != DEV_A_REQUIRED_SIZE:
        raise ValueError(f"dev_a_total must be {DEV_A_REQUIRED_SIZE}, got {total}")
    if base_ok > total or cand_ok > total:
        raise ValueError("correct counts cannot exceed dev_a_total")
    if trial_count != REQUIRED_TRIALS:
        raise ValueError(f"trials must be {REQUIRED_TRIALS}, got {trial_count}")

    net_gain = cand_ok - base_ok
    fp_increase = cand_fp - base_fp
    instability_increase = cand_unst - base_unst

    reasons: list[str] = []
    if net_gain < DEV_A_MIN_NET_GAIN:
        reasons.append("INSUFFICIENT_DEV_A_NET_GAIN")
    if reg_9_13 > 0:
        reasons.append("LECTURES_9_13_REGRESSION")
    if fp_increase > 0:
        reasons.append("UNRELATED_FALSE_POSITIVE_INCREASE")
    if instability_increase > 0:
        reasons.append("TRIAL_INSTABILITY_INCREASE")

    return GateResult(
        adopt=not reasons,
        reasons=tuple(reasons),
        metrics={
            "dev_a_total": total,
            "baseline_dev_a_correct": base_ok,
            "candidate_dev_a_correct": cand_ok,
            "dev_a_net_gain": net_gain,
            "lectures_9_13_regressions": reg_9_13,
            "baseline_unrelated_fp": base_fp,
            "candidate_unrelated_fp": cand_fp,
            "unrelated_fp_increase": fp_increase,
            "trials": trial_count,
            "baseline_unstable": base_unst,
            "candidate_unstable": cand_unst,
            "instability_increase": instability_increase,
        },
    )


def evaluate_trials(
    ground_truth: Mapping[str, int],
    baseline_trials: Sequence[Mapping[str, int | None]],
    candidate_trials: Sequence[Mapping[str, int | None]],
) -> GateResult:
    """Compute gate metrics from 3-trial baseline & candidate lecture predictions.

    ``ground_truth`` maps item_id -> expected lecture (1..13) or 0 for unrelated articles.
    Each trial maps item_id -> predicted lecture (1..13) or None for ``候補なし``.
    """
    if len(baseline_trials) != REQUIRED_TRIALS or len(candidate_trials) != REQUIRED_TRIALS:
        raise ValueError(f"expected exactly {REQUIRED_TRIALS} trials for baseline and candidate")
    ids = set(ground_truth)
    for expected in ground_truth.values():
        if type(expected) is not int or not 0 <= expected <= 13:
            raise ValueError(f"invalid expected lecture: {expected!r}")
    for trials in (baseline_trials, candidate_trials):
        for run in trials:
            if set(run) != ids:
                raise ValueError("every trial must cover the exact ground_truth item IDs")
            for pred in run.values():
                if pred is not None and (type(pred) is not int or not 1 <= pred <= 13):
                    raise ValueError(f"invalid predicted lecture: {pred!r}")

    def _is_correct(expected: int, pred: int | None) -> bool:
        return (pred is None) if expected == 0 else (pred == expected)

    def _unstable_count(trials: Sequence[Mapping[str, int | None]]) -> int:
        return sum(len({run[item_id] for run in trials}) > 1 for item_id in ids)

    b0, c0 = baseline_trials[0], candidate_trials[0]
    base_correct = sum(_is_correct(ground_truth[i], b0[i]) for i in ids)
    cand_correct = sum(_is_correct(ground_truth[i], c0[i]) for i in ids)
    reg_9_13 = sum(
        1
        for i in ids
        if 9 <= ground_truth[i] <= 13 and b0[i] == ground_truth[i] and c0[i] != ground_truth[i]
    )
    base_fp = sum(1 for i in ids if ground_truth[i] == 0 and b0[i] is not None)
    cand_fp = sum(1 for i in ids if ground_truth[i] == 0 and c0[i] is not None)

    return evaluate_adoption_gate(
        dev_a_total=len(ids),
        baseline_dev_a_correct=base_correct,
        candidate_dev_a_correct=cand_correct,
        lectures_9_13_regressions=reg_9_13,
        baseline_unrelated_fp=base_fp,
        candidate_unrelated_fp=cand_fp,
        trials=REQUIRED_TRIALS,
        baseline_unstable=_unstable_count(baseline_trials),
        candidate_unstable=_unstable_count(candidate_trials),
    )


def run_offline_comparison(
    index_source: Path | str | sqlite3.Connection,
    catalog: Mapping[int, str],
    queries: Sequence[Mapping[str, object]],
    *,
    embed_fn: Callable[[str], Sequence[float]],
    policy: SearchPolicy | None = None,
    lexical_policy: SearchPolicy | None = None,
    course_slug: str = "aie-2026",
    lecture_map: Mapping[str, int] = DEFAULT_LECTURE_MAP,
    expected_sha256: str | None = None,
) -> dict[str, object]:
    """Run all 4 offline retrieval methods and return public-only comparison output."""
    records, audit = load_sqlite_index(
        index_source,
        course_slug=course_slug,
        lecture_map=lecture_map,
        expected_sha256=expected_sha256,
    )
    vec_policy = policy or SearchPolicy()
    lexical = LexicalBaselineSearcher.from_records(records, policy=lexical_policy)
    truncated = TruncatedVectorSearcher(records, policy=vec_policy)
    centroid = CentroidVectorSearcher(records, policy=vec_policy)
    catalog_emb = CatalogEmbeddingSearcher.from_catalog(catalog, embed_fn, policy=vec_policy)

    methods: dict[str, dict[str, dict[str, str | int | None]]] = {
        "lexical": {},
        "truncated_vector": {},
        "centroid_vector": {},
        "catalog_embedding": {},
    }
    for row in queries:
        qid = str(row["id"])
        text = str(row["text"])
        qvec = row["vector"] if "vector" in row else embed_fn(text)
        methods["lexical"][qid] = lexical.search(text).to_public_dict()
        methods["truncated_vector"][qid] = truncated.search(qvec).to_public_dict()
        methods["centroid_vector"][qid] = centroid.search(qvec).to_public_dict()
        methods["catalog_embedding"][qid] = catalog_emb.search(qvec).to_public_dict()

    return {
        "index_audit": audit.to_dict(),
        "policy": {
            "target_dim": vec_policy.target_dim,
            "min_score": vec_policy.min_score,
            "medium_score": vec_policy.medium_score,
            "strong_score": vec_policy.strong_score,
            "min_margin": vec_policy.min_margin,
        },
        "methods": methods,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", required=True, type=Path)
    parser.add_argument("--expected-sha256", default=None)
    parser.add_argument("--course-slug", default="aie-2026")
    args = parser.parse_args(argv)
    _, audit = load_sqlite_index(
        args.index, course_slug=args.course_slug, expected_sha256=args.expected_sha256
    )
    print(json.dumps({"index_audit": audit.to_dict()}, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
