"""Offline overlap checks use fictional tokens and never call a provider."""

from collections import Counter

import pytest

from pjt03.editorial.course_index import explanation_hints, rank


@pytest.fixture
def blocks():
    rows = [(n, frozenset({"query", "search", "accuracy", "private"})) for n in range(1, 5)]
    rows.extend([(5, frozenset({"query", "search", "hidden"})), (6, frozenset({"other"}))])
    return rows, Counter(t for _, tokens in rows for t in tokens)


def test_selected_before_top_hits_with_global_weights(blocks):
    query = "SEARCH query accuracy"
    assert [hit["lecture"] for hit in rank(*blocks, query)] == [1, 2, 3]
    # Both query and search occur in every selected block. Local IDF would lose them.
    assert explanation_hints(*blocks, query, 5, [4]) == [
        dict(lecture=5, status="matched", matched=["query", "search"]),
        dict(lecture=4, status="matched", matched=["accuracy", "query", "search"]),
    ]


def test_no_hit_distinct_from_unindexed(blocks):
    assert explanation_hints(*blocks, "query", 13, (5,)) == [
        dict(lecture=13, status="unindexed", matched=[]),
        dict(lecture=5, status="no_hit", matched=[]),
    ]
    assert explanation_hints(*blocks, "", 6) == [dict(lecture=6, status="no_hit", matched=[])]


@pytest.mark.parametrize(
    "primary, related",
    [(0, []), (None, []), (True, []), (3, [False]), (4, [4]), (1, [2, 3]), (1, [14]), (1, "2")],
)
def test_invalid_selection(blocks, primary, related):
    with pytest.raises(ValueError):
        explanation_hints(*blocks, "query", primary, related)
