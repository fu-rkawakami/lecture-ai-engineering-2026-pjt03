import pytest

from pjt03.daily.pipeline import generation_counts, generation_text, summarize

LABELS = {
    "ARTICLE_OUTPUT_LIMIT": "生成の出力上限",
    "ARTICLE_JSON_INVALID": "JSON形式",
    "ARTICLE_FIELDS_INVALID": "原稿の項目",
    "ARTICLE_EMPTY": "本文なし",
    "INVALID_OUTPUT": "応答形式",
    "BUDGET_BLOCKED": "予算不足",
    "TEMPORARY_FAILURE": "APIの一時障害",
    "OUTCOME_UNKNOWN": "APIの結果不明",
    "OTHER": "その他",
}


def _row(event_id="event-1", **overrides):
    return {"event_id": event_id, "status": "HELD", "selection": True, **overrides}


@pytest.mark.parametrize("reason", LABELS)
def test_counts_each_known_reason(reason):
    assert generation_counts([_row(reason=reason)], set()) == {reason: 1}


@pytest.mark.parametrize(
    "reason",
    [
        "UNKNOWN_REASON",
        "NUMBER_MISMATCH",
        "article_empty",
        "ARTICLE_EMPTY ",
        "",
        None,
        1,
        ["ARTICLE_EMPTY"],
        {"reason": "ARTICLE_EMPTY"},
    ],
)
def test_unknown_or_malformed_reason_is_other(reason):
    assert generation_counts([_row(reason=reason)], set()) == {"OTHER": 1}


def test_legacy_row_without_reason_is_other():
    assert generation_counts([_row()], set()) == {"OTHER": 1}


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "DRAFT"},
        {"status": "EXCLUDED"},
        {"status": "DEFERRED"},
        {"selection": None},
        {"selection": False},
        {"check_origin": "judge"},
        {"check_origin": "validation"},
    ],
)
def test_ignores_other_outcomes(overrides):
    row = _row(reason="ARTICLE_EMPTY", **overrides)

    assert generation_counts([row], set()) == {}


def test_excludes_checked_events():
    rows = [
        _row("checked", reason="ARTICLE_EMPTY"),
        _row("unchecked", reason="ARTICLE_JSON_INVALID"),
    ]

    assert generation_counts(rows, {"checked"}) == {"ARTICLE_JSON_INVALID": 1}


def test_counts_each_generation_hold_exactly_once():
    rows = [
        _row("a", reason="ARTICLE_OUTPUT_LIMIT"),
        _row("b", reason="ARTICLE_OUTPUT_LIMIT", auto_repair={}),
        _row("c", reason="ARTICLE_FIELDS_INVALID"),
        _row("d", reason="UNKNOWN_REASON"),
        _row("e"),
        _row("f", reason="ARTICLE_EMPTY", status="DRAFT"),
        _row("g", reason="ARTICLE_EMPTY"),
    ]
    checked = {"g"}

    counts = generation_counts(rows, checked)

    assert counts == {
        "ARTICLE_OUTPUT_LIMIT": 2,
        "ARTICLE_FIELDS_INVALID": 1,
        "OTHER": 2,
    }
    assert sum(counts.values()) == summarize(rows, checked, 0)["generation_hold"]


def test_counts_empty_rows():
    assert generation_counts([], set()) == {}


def test_counts_do_not_keep_model_text():
    rows = [_row(reason="model supplied text", title="private title", body="private body")]

    assert generation_counts(rows, set()) == {"OTHER": 1}


@pytest.mark.parametrize(("reason", "label"), LABELS.items())
def test_text_uses_fixed_label(reason, label):
    assert generation_text({reason: 2}, 2) == f"{label} 2件"


def test_text_has_stable_order_and_no_duplicates():
    counts = {reason: 1 for reason in reversed(LABELS)}

    assert generation_text(counts, len(LABELS)) == "、".join(
        f"{label} 1件" for label in LABELS.values()
    )


def test_text_for_no_holds():
    assert generation_text({}, 0) == "なし"


@pytest.mark.parametrize(
    ("counts", "total"),
    [
        (None, 0),
        (None, 1),
        ([], 0),
        ("OTHER", 1),
        ({}, 1),
        ({}, None),
        ({"OTHER": 1}, None),
        ({"OTHER": 1}, "1"),
        ({"OTHER": 1}, 1.0),
        ({"OTHER": 1}, True),
        ({"OTHER": 1}, 2),
        ({"OTHER": 2}, 1),
        ({"OTHER": 0}, 0),
        ({"OTHER": -1}, -1),
        ({"OTHER": True}, 1),
        ({"OTHER": 1.0}, 1),
        ({"OTHER": "1"}, 1),
        ({"OTHER": None}, 0),
        ({"model supplied text": 1}, 1),
        ({"NUMBER_MISMATCH": 1}, 1),
        ({"OTHER": 1, "UNKNOWN_REASON": 1}, 2),
    ],
)
def test_text_rejects_partial_inconsistent_or_untrusted_records(counts, total):
    assert generation_text(counts, total) is None
