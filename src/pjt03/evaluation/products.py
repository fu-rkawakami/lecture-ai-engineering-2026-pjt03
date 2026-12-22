"""Fixed-size supplement for independently collected product announcements."""

from hashlib import sha256

from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, millis
from pjt03.common.config import digest, encoded
from pjt03.evaluation import require, seal
from pjt03.evaluation.sampling import components, identities, representative, validate

SAMPLE_SIZE = 10


def _version_id(row):
    return row["version_id"]


def _rank(row):
    return sha256(f"PJT03-product-v1|{row['event']}".encode()).digest()


# A rolling changelog has one URL for many releases. In that case the
# operator-assigned event ID, shared across translations and sources, is decisive.
_ROLLING = {
    "url:https://docs.cloud.google.com/gemini-enterprise-agent-platform/release-notes",
    "url:https://docs.cloud.google.com/bigquery/docs/release-notes",
    "url:https://durabilitycurve.com/chart",
    "url:https://durabilitycurve.com/chart/releases.json",
}


def _identities(row):
    keys = identities(row)
    # Treat localized URLs of the same registered archive as the same rolling page.
    return {k for k in keys if k.partition("?")[0].rstrip("/") not in _ROLLING} | {
        "version:" + _version_id(row)
    }


def product_manifest(data):
    """All exclusion sources must be accounted for before freezing the sample."""
    require(set(data) == {"rows", "excluded"})
    excluded = data["excluded"]
    require(
        isinstance(excluded, dict)
        and set(excluded) == {"development", "comparison", "tune", "papers"}
    )
    require(all(isinstance(batch, list) and batch for batch in excluded.values()))
    rows = data["rows"]
    result = sample_products(rows, [r for batch in excluded.values() for r in batch])
    canonical = {k: sorted(batch, key=encoded) for k, batch in excluded.items()}
    return seal(
        {
            **{k: v for k, v in result.items() if k != "sha256"},
            "input_hash": digest(encoded([sorted(rows, key=encoded), canonical])),
            "exclusion_counts": {k: len(v) for k, v in excluded.items()},
        }
    )


def sample_products(rows, excluded):
    require(type(rows) is list and type(excluded) is list)
    for row in [*rows, *excluded]:
        validate(row)
    if len({_version_id(row) for row in rows}) != len(rows):
        raise ValueError("duplicate candidate version_id")

    start, end = millis(CANDIDATE_START), millis(CANDIDATE_END)
    selected = []
    blocked = {_version_id(row) for row in excluded}
    for group in components([*rows, *excluded], identify=_identities):
        # 除外判定は期間で絞る前のグループ全体に適用する。
        if any(_version_id(row) in blocked for row in group):
            continue
        # 代表は対象期間内の行だけから選ぶ。
        current = [row for row in group if start <= row["published_at"] < end]
        if current:
            selected.append(representative(current))

    ids = [_version_id(row) for row in sorted(selected, key=_rank)[:SAMPLE_SIZE]]
    return seal(
        {
            "kind": "products-v1",
            "ids": ids,
            "eligible": len(selected),
            "shortfall": max(0, SAMPLE_SIZE - len(selected)),
        }
    )
