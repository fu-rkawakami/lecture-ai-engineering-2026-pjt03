from hashlib import sha256

import pytest

from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, millis
from pjt03.evaluation import products, seal

START = millis(CANDIDATE_START)
END = millis(CANDIDATE_END)


def make_row(version_id, *, event=None, url=None, official=None, published_at=START):
    row = {
        "canonical_url": url or f"https://example.org/{version_id}",
        "event": event or f"event-{version_id}",
        "primary": True,
        "published_at": published_at,
        "fetched_at": published_at + 1,
        "source": "example",
        "language": "en",
        "version_id": version_id,
    }
    if official:
        row["official"] = official
    return row


def expected(ids, eligible=None):
    eligible = len(ids) if eligible is None else eligible
    return seal(
        {
            "kind": "products-v1",
            "ids": ids,
            "eligible": eligible,
            "shortfall": max(0, 10 - eligible),
        }
    )


def ranked(rows):
    ordered = sorted(
        rows,
        key=lambda row: sha256(f"PJT03-product-v1|{row['event']}".encode()).hexdigest(),
    )
    return [row["version_id"] for row in ordered]


def test_takes_first_ten_by_hash_regardless_of_order():
    rows = [make_row(f"v{i}") for i in range(12)]
    wanted = expected(ranked(rows)[:10], eligible=12)

    assert products.sample_products(rows, []) == wanted
    assert products.sample_products(rows[::-1], []) == wanted


@pytest.mark.parametrize("count", [0, 3, 10])
def test_reports_shortfall(count):
    rows = [make_row(f"v{i}") for i in range(count)]

    assert products.sample_products(rows, []) == expected(ranked(rows))


def test_excludes_transitive_group_before_period_filter():
    used = make_row("old", url="https://example.org/shared", published_at=START - 10)
    a = make_row("a", url="https://example.org/shared", event="linked")
    b = make_row("b", event="linked", official="https://example.org/official")
    c = make_row("c", official="https://example.org/official")
    d = make_row("d")

    assert products.sample_products([a, b, c, d], [used]) == expected(["d"])


def test_excludes_equal_copy_of_candidate():
    candidate = make_row("a")

    assert products.sample_products([candidate], [dict(candidate)]) == expected([])


def test_period_is_half_open():
    rows = [
        make_row("before", published_at=START - 1),
        make_row("start", published_at=START),
        make_row("last", published_at=END - 1),
        make_row("end", published_at=END),
    ]

    assert products.sample_products(rows, []) == expected(ranked(rows[1:3]))


def test_representative_is_chosen_within_period():
    old = make_row("old", event="same", published_at=START - 1)
    current = make_row("current", event="same")

    assert products.sample_products([old, current], []) == expected(["current"])


def test_rejects_duplicate_candidate_version_id():
    rows = [make_row("a"), make_row("a", event="other", url="https://example.org/b")]

    with pytest.raises(ValueError):
        products.sample_products(rows, [])


def test_shared_changelog_is_not_a_single_announcement():
    page = "https://docs.cloud.google.com/bigquery/docs/release-notes"
    past = make_row("old", url=page + "#December_10_2026", published_at=START - 1)
    fresh = make_row("new", url=page + "#January_01_2027")
    alias = make_row("alias", event=past["event"], official=page)
    assert products.sample_products([fresh, alias], [past]) == expected(["new"])


def test_version_alias_blocks_transitive_match():
    past = make_row("same", url="https://example.org/a", event="past")
    first = make_row("same", event="new")
    second = make_row("copy", event="new")
    assert products.sample_products([first, second], [past]) == expected([])


def test_manifest_requires_all_four_exclusion_sources():
    excluded = {k: [make_row(k)] for k in ("development", "comparison", "tune", "papers")}
    rows = [make_row("candidate"), make_row("tune")]
    result = products.product_manifest(dict(rows=rows, excluded=excluded))
    assert result["ids"] == ["candidate"] and len(result["input_hash"]) == 64
    assert result["exclusion_counts"] == dict.fromkeys(excluded, 1)
    assert products.product_manifest(dict(rows=rows[::-1], excluded=excluded)) == result
    for bad in ({}, [], dict(excluded, papers=[]), dict(excluded, other=[])):
        with pytest.raises(ValueError):
            products.product_manifest(dict(rows=rows, excluded=bad))


@pytest.mark.parametrize(
    "page",
    [
        "https://durabilitycurve.com/chart/",
        "https://docs.cloud.google.com/bigquery/docs/release-notes?hl=ja",
    ],
)
def test_localized_rolling_pages_keep_distinct_events(page):
    assert products.sample_products([make_row("a", url=page)], [make_row("b", url=page)])[
        "ids"
    ] == ["a"]
