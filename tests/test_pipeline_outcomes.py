from pjt03.daily.pipeline import summarize

OUTCOME_KEYS = (
    "excluded",
    "selection_hold",
    "deferred",
    "generation_hold",
    "judge_hold",
    "validation_hold",
    "check_error",
    "passed",
)
EXPECTED_KEYS = set(OUTCOME_KEYS) | {"repaired", "repaired_passed", "previous"}


def _assert_shape(result, row_count, previous):
    assert set(result) == EXPECTED_KEYS
    assert all(type(value) is int for value in result.values())
    assert sum(result[key] for key in OUTCOME_KEYS) == row_count
    assert result["previous"] == previous


def test_summarize_empty():
    result = summarize([], set(), 2)
    _assert_shape(result, 0, 2)
    assert all(result[key] == 0 for key in OUTCOME_KEYS)
    assert result["repaired"] == 0
    assert result["repaired_passed"] == 0


def test_summarize_disjoint_outcomes_and_no_leaks():
    rows = [
        dict(
            id="priv-1",
            event_id="evt-1",
            status="EXCLUDED",
            reason="NOT_RELEVANT",
            selection={"included": False},
        ),
        dict(
            id="priv-2",
            event_id="evt-2",
            status="HELD",
            reason="secret selection text",
        ),
        dict(
            id="priv-3",
            event_id="evt-3",
            status="DEFERRED",
            reason="DRAFT_LIMIT",
            selection={"included": True},
            rank=4,
        ),
        dict(
            id="priv-4",
            event_id="evt-4",
            status="HELD",
            reason="secret generation text",
            selection={"included": True},
            rank=1,
        ),
        dict(
            id="priv-5",
            event_id="evt-5",
            status="HELD",
            reason="secret judge text",
            selection={"included": True},
            rank=2,
            check_origin="judge",
        ),
        dict(
            id="priv-6",
            event_id="evt-6",
            status="HELD",
            reason="secret validation text",
            selection={"included": True},
            rank=3,
            check_origin="validation",
        ),
        dict(
            id="priv-7",
            event_id="evt-7",
            status="HELD",
            reason="secret check error",
            selection={"included": True},
            rank=5,
        ),
        dict(
            id="priv-8",
            event_id="evt-8",
            status="DRAFT",
            selection={"included": True},
            rank=6,
        ),
    ]
    checked = {"evt-5", "evt-6", "evt-7", "evt-8"}
    result = summarize(rows, checked, 1)
    _assert_shape(result, len(rows), 1)
    assert {key: result[key] for key in OUTCOME_KEYS} == {key: 1 for key in OUTCOME_KEYS}
    assert result["repaired"] == 0
    assert result["repaired_passed"] == 0
    rendered = repr(result)
    assert all(token not in rendered for token in ("priv-", "evt-", "secret"))


def test_summarize_auto_repair_outcomes():
    rows = [
        dict(
            id="priv-r1",
            event_id="evt-r1",
            status="HELD",
            reason="STILL_UNSUPPORTED",
            selection={"included": True},
            rank=1,
            check_origin="judge",
            auto_repair={"status": "unchanged"},
        ),
        dict(
            id="priv-r2",
            event_id="evt-r2",
            status="HELD",
            reason="NUMBER_MISMATCH",
            selection={"included": True},
            rank=2,
            check_origin="validation",
            auto_repair={"status": "unchanged"},
        ),
        dict(
            id="priv-r3",
            event_id="evt-r3",
            status="HELD",
            reason="REPAIR_ERROR",
            selection={"included": True},
            rank=3,
            auto_repair={"status": "failed"},
        ),
        dict(
            id="priv-r4",
            event_id="evt-r4",
            status="DRAFT",
            selection={"included": True},
            rank=4,
            auto_repair={"status": "passed"},
        ),
    ]
    checked = {"evt-r1", "evt-r2", "evt-r3", "evt-r4"}
    result = summarize(rows, checked, 0)
    _assert_shape(result, len(rows), 0)
    assert result["judge_hold"] == 1
    assert result["validation_hold"] == 1
    assert result["check_error"] == 1
    assert result["passed"] == 1
    assert result["repaired"] == 4
    assert result["repaired_passed"] == 1


def test_summarize_draft_with_failed_optional_question_is_passed():
    rows = [
        dict(
            id="priv-opt",
            event_id="evt-opt",
            status="DRAFT",
            reason="OPTIONAL_QUESTION_FAILED",
            selection={"included": True},
            rank=1,
        )
    ]
    result = summarize(rows, {"evt-opt"}, 3)
    _assert_shape(result, 1, 3)
    assert result["passed"] == 1
    assert result["validation_hold"] == 0
    assert result["check_error"] == 0
    assert result["repaired"] == 0
    assert result["repaired_passed"] == 0


def test_contradictory_repair_totals_are_not_displayed():
    from pjt03.daily.pipeline import measured

    counts = summarize([], set(), 0)
    assert measured(dict(state="DONE", pipeline=dict(counts, repaired=1))) is None


def test_repaired_pass_survives_a_pause_alongside_an_unrelated_hold():
    earlier = dict(state="REJECTED", night_pass=dict(day="2026-12-21", repaired=True))
    held = dict(status="HELD", selection={"included": True}, check_origin="judge")
    counts = summarize([held], set(), 1, resumed=[earlier])
    assert counts["previous"] == 1
    assert counts["passed"] == counts["repaired"] == counts["repaired_passed"] == 1
    assert counts["judge_hold"] == 1


def test_validation_counts_filters_and_normalizes():
    from pjt03.daily.pipeline import validation_counts, validation_text

    def row(key, **fields):
        return (
            dict(
                event_id=key,
                status="HELD",
                selection={"included": True},
                check_origin="validation",
                reason="NUMBER_MISMATCH",
            )
            | fields
        )

    cases = [
        row("amount"),
        row(
            "date",
            number_check={"category": "DATE_ROLE_MISMATCH"},
            auto_repair={"reason": "private"},
        ),
        row("unknown", reason="private"),
        row("list", reason=["private"]),
        row("judge", check_origin="judge"),
        row("done", status="DRAFT"),
        row("later", status="DEFERRED"),
        row("excluded", status="EXCLUDED"),
        row("unselected", selection=None),
        row("error", check_origin=None),
    ]
    counts = validation_counts(cases, {r["event_id"] for r in cases})
    assert counts == {"NUMBER_MISMATCH": 1, "DATE_ROLE_MISMATCH": 1, "OTHER": 2}
    assert validation_text(counts, 4) == "数値・単位 1件、日付の用途 1件、その他 2件"


def test_validation_text_rejects_invalid_or_incomplete_counts():
    from pjt03.daily.pipeline import validation_text

    invalid = [
        ({"UNKNOWN": 1}, 1),
        ({"OTHER": True}, 1),
        ({"OTHER": 1}, True),
        ({"OTHER": -1}, -1),
        ({"NUMBER_MISMATCH": 1}, 2),
        (None, 1),
        ({"OTHER": 1}, None),
        ({"OTHER": 0}, 0),
        ({}, 1),
        ([], 0),
    ]
    assert all(validation_text(c, t) is None for c, t in invalid)


def test_text_counts_are_closed_and_distinguish_stages():
    from pjt03.daily import pipeline

    entry = dict(status="HELD", reason="UNSAFE_TEXT", unsafe_text="LINK", event_id="abc")
    gen = dict(entry, selection={"topic": "K01"})
    check = dict(gen, check_origin="validation", unsafe_text="private.invalid")
    assert pipeline.unsafe_counts([entry, gen, check], set()) == {
        "selection_hold": {"LINK": 1},
        "generation_hold": {"LINK": 1},
        "validation_hold": {"UNKNOWN": 1},
    }
    assert pipeline.generation_text(pipeline.generation_counts([gen], set()), 1) == "リンク形式 1件"
    assert pipeline.validation_counts([check], set()) == {"UNSAFE_TEXT": 1}
    assert pipeline.generation_counts([dict(gen, reason="UNSAFE_TEXT:LINK")], set()) == {"OTHER": 1}
