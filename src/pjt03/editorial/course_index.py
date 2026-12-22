"""Private open-quri schema v2. Only lecture numbers and query-side terms leave the job."""

import json
import math
import os
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime
from functools import lru_cache
from hashlib import file_digest
from pathlib import Path

from pjt03.common.config import Hold
from pjt03.editorial.selection import fold

ROOT = Path("/opt/pjt03-course")
STOP = set(
    "and the that with from this for our are can model models learning using data large language into their how which results performance than across has new through show method based between paper".split()
)
TOKEN = re.compile(r"[a-z][a-z0-9]{2,}|[一-龯ァ-ヴー]{2,}")
JAPANESE = re.compile(r"[一-龯ァ-ヴー]")
MAX_HITS = 3


def _terms(text):
    for match in TOKEN.finditer(fold(text)):
        word = match[0]
        if JAPANESE.match(word):
            for i in range(len(word) - 1):
                yield word[i : i + 2]
        elif word not in STOP and len(word) <= 32:
            yield word


@lru_cache(maxsize=1)
def _load(path, checksum, course, mapping):
    # Only a pinned, immutable file in the private mount. No chat DB or HTTP fallback.
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != checksum:
            raise ValueError
    rows = []
    counts = Counter()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        if db.execute("SELECT value FROM index_meta WHERE key='schema_version'").fetchone() != (
            "2",
        ):
            raise ValueError
        for slug, number in mapping:
            found = False
            for (content,) in db.execute(
                """SELECT b.content FROM blocks b JOIN materials m ON m.id=b.material_id
                   JOIN lectures l ON l.course_slug=m.course_slug AND l.slug=m.lecture_slug
                   WHERE m.course_slug=? AND m.lecture_slug=? AND m.visible=1
                   ORDER BY b.id""",
                (course, slug),
            ):
                tokens = frozenset(_terms(content))
                if tokens:
                    found = True
                    counts.update(tokens)
                    rows.append((number, tokens))
            if not found:
                raise ValueError
    return rows, counts


def retrieve(root, query, now):
    """Require an operator-verified manifest. Fail closed on empty or mismatched scopes."""
    try:
        config = json.loads((root / "policy.private.json").read_text(encoding="utf-8"))
        mapping = config["lectures"]
        course = config["course"]
        if not (
            config["purpose"] == "PJT03"
            and config["private"] is True
            and config["provider"] == "openai"
            and config["training_disabled"] is True
            and now < datetime.fromisoformat(config["until"])
            and type(course) is str
            and course.strip()
            and type(mapping) is dict
            and len(mapping) == 8
            and all(k.strip() and type(n) is int for k, n in mapping.items())
            and set(mapping.values()) == set(range(1, 9))
        ):
            raise ValueError
        rows, counts = _load(
            root / "index.sqlite", config["sha256"], course, tuple(sorted(mapping.items()))
        )
    except sqlite3.Error, OSError, TypeError, KeyError, ValueError, AttributeError, OverflowError:
        raise Hold("COURSE_INDEX_UNAVAILABLE") from None

    return rank(rows, counts, query)


def rank(rows, counts, query, *, lectures=None):
    """Rank preloaded blocks without accessing providers or returning passages."""
    # Inverse document frequency downweights boilerplate. One best block per lecture
    # so the longest lecture cannot dominate. Never include filenames or passages.
    weights = {
        t: math.log((len(rows) + 1) / (counts[t] + 1)) for t in set(_terms(query)) if counts[t]
    }
    best = {}
    for number, tokens in rows:
        # Apply the scope before taking the top hits but keep corpus-wide IDF.
        if lectures is not None and number not in lectures:
            continue
        matches = sorted(
            (t for t in weights.keys() & tokens if weights[t] > 0), key=lambda t: (-weights[t], t)
        )
        if len(matches) < 2:
            continue
        score = sum(weights[t] for t in matches[:8])
        if number not in best or score > best[number][0]:
            best[number] = (score, matches[:4])
    return [
        dict(lecture=n, matched=best[n][1])
        for n in sorted(best, key=lambda n: (-best[n][0], n))[:MAX_HITS]
    ]


def explanation_hints(rows, counts, query, primary, related=()):
    """Offline only. Check query overlap for selected lectures, never re-select."""
    if not isinstance(related, (list, tuple)) or len(related) > 1:
        raise ValueError("Expected at most one related lecture")
    selected = (primary, *related)
    if any(type(n) is not int or not 1 <= n <= 13 for n in selected) or primary in related:
        raise ValueError("Expected distinct selected lecture numbers")
    indexed = {number for number, _ in rows}
    matches = {
        hit["lecture"]: hit["matched"] for hit in rank(rows, counts, query, lectures=selected)
    }
    return [
        dict(
            lecture=n,
            status="unindexed" if n not in indexed else "matched" if n in matches else "no_hit",
            matched=matches.get(n, []),
        )
        for n in selected
    ]


def query_for(event):
    story = event.lead
    return "\n".join([story.title, *story.facts])


def hints(event, stage, provider, now):
    if stage != "select" or not os.environ.get("PJT03_COURSE_INDEX"):
        return []
    if os.environ["PJT03_COURSE_INDEX"] != "enabled" or provider != "openai":
        raise Hold("COURSE_INDEX_UNAVAILABLE")
    return retrieve(ROOT, query_for(event), now)
