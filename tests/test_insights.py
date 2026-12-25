"""Operator-only rollups use the scheduled JST delivery day and explicit assessments."""

import json
from datetime import UTC, datetime, timedelta

from test_operations import env as env

from pjt03.operations.insights import insights

GRANT = "active"
AT = datetime(2026, 12, 16, 9, tzinfo=UTC)
DAY = "2026-12-17"


def _row(ident, *logs, state="READY", grant=GRANT, due=DAY, quiz=True):
    return dict(
        pk="NEWS",
        sk=ident,
        state=state,
        grant=grant,
        due=due,
        item=dict(title="private", question=dict(answer="private") if quiz else None),
        with_question=quiz,
        operator_log=list(logs),
    )


def _action(action, judge, human, seconds, rev=0, fields=()):
    return dict(
        action=action, judge=judge, human=human, seconds=seconds, round=rev, fields=list(fields)
    )


def test_dates_and_unmeasured_days(env):
    store, _ = env
    before = insights(store, AT - timedelta(microseconds=1), GRANT)["days"]
    assert [d["day"] for d in before] == [f"2026-12-{n}" for n in range(10, 17)]
    days = insights(store, AT, GRANT)["days"]
    assert [d["day"] for d in days] == [f"2026-12-{n}" for n in range(11, 18)]
    assert days == insights(store, AT + timedelta(hours=13), GRANT)["days"]
    assert all(value is None for d in days for key, value in d.items() if key != "day")


def test_no_new_items_is_distinct_from_failure_or_unpublished(env):
    store, _ = env
    store.commit(
        dict(
            pk="NIGHT", sk=DAY, grant=GRANT, state="DONE", received=0, skipped=0, related=0, held=0
        ),
        dict(pk="NIGHT", sk="2026-12-16", grant=GRANT, state="FAILED", reason="private"),
        dict(pk="ISSUE", sk="2026-12-16", grant=GRANT, ids=[]),
        dict(pk="MONITOR", sk="2026-12-16", state="CHECK_REQUIRED"),
    )
    failed, empty = insights(store, AT, GRANT)["days"][-2:]
    assert failed["state"] == "FAILED" and failed["monitor"] == "CHECK_REQUIRED"
    assert failed["published"] == 0 and failed["drafts"] is None and failed["received"] is None
    assert failed["cost"] is None and empty["cost"] == 0
    assert empty["published"] is None and empty["seconds"] is None
    assert empty["drafts"] == empty["eligible"] == empty["held"] == empty["approved"] == 0


def test_label_revision_counts_denominators_and_privacy(env):
    store, _ = env
    revised = _row(
        "a",
        _action("edit_question", "pass", "correct", 0, fields=["answer", "answer"]),
        _action("edit_article", "pass", "error", 12, fields=["title", "summary", "private"]),
        _action("edit_article", "hold", "error", None, 1, ["summary"]),
        _action("approve_both", "pass", "correct", 5, 2),
        _action("hide", "pass", "unknown", None, 2),
        state="HIDDEN",
    )
    held = _row("b", _action("reject", "hold", "correct", None), state="REJECTED", quiz=False)
    approved = _row("c", _action("approve_both", "unknown", "correct", 3), state="PUBLISHED")
    store.commit(
        revised,
        held,
        approved,
        dict(
            pk="NIGHT",
            sk=DAY,
            grant=GRANT,
            state="PARTIAL",
            received=8,
            skipped=3,
            related=4,
            held=1,
        ),
        dict(pk="ISSUE", sk=DAY, grant=GRANT, ids=["a", "c"]),
        dict(pk="MONITOR", sk=DAY, state="OK"),
    )
    result = insights(store, AT + timedelta(hours=14), GRANT)
    assert "private" not in json.dumps(result)
    assert result["days"][-1] == dict(
        day=DAY,
        state="PARTIAL",
        received=8,
        eligible=5,
        related=4,
        drafts=3,
        approved=1,
        published=2,
        held=1,
        edited=1,
        questions=2,
        approved_questions=1,
        seconds=20,
        monitor="OK",
        cost=None,
        reviewed=3,
        reviewed_edited=1,
        pending=0,
        updated_at=None,
        approved_at_cutoff=None,
        publishable_at_release=None,
        publication_limit=None,
        publication_integrity=None,
        source_outcomes=None,
    )
    assert result["quality"] == dict(
        tp=1,
        tn=1,
        fp=1,
        fn=1,
        before=dict(tp=0, tn=0, fp=1, fn=1),
        after=dict(tp=1, tn=1, fp=0, fn=0),
        seconds=20,
        measured=4,
        edits=3,
        profiles={},
        paired=dict(count=1, fixed=1, introduced=0, persistent=0),
        field_counts=dict(answer=1, title=1, summary=2),
    )


def test_other_grants_and_old_drafts_do_not_affect_current_totals(env):
    store, _ = env
    excluded = _action("edit_article", "pass", "correct", 55, fields=["summary"])
    store.commit(
        dict(pk="NIGHT", sk=DAY, grant="previous", state="DONE", received=6, skipped=0),
        dict(pk="ISSUE", sk=DAY, grant="previous", ids=["x"]),
        dict(pk="MONITOR", sk=DAY, state="OK"),
        _row("x", excluded, grant="previous"),
        _row("y", excluded, due="2026-12-10"),
        _row(
            "z",
            _action("approve", "pass", "correct", 0),
            due="2026-12-11",
            state="APPROVED",
            quiz=False,
        ),
    )
    result = insights(store, AT, GRANT)
    assert all(v is None for k, v in result["days"][-1].items() if k != "day")
    assert result["days"][0]["seconds"] == 0 and result["days"][0]["approved"] == 1
    quality = result["quality"]
    assert quality["tn"] == quality["measured"] == 1
    assert not quality["edits"] and not quality["field_counts"]


def test_rejected_by_judge_contributes_only_to_time_and_quality(env):
    store, _ = env
    store.commit(
        dict(
            pk="NIGHT", sk=DAY, grant=GRANT, state="DONE", received=1, skipped=0, related=1, held=1
        ),
        dict(
            pk="QA_SCORE",
            sk="held",
            grant=GRANT,
            due=DAY,
            operator_log=[
                _action("assess", "hold", "error", 54),
                _action("assess", "hold", "correct", 6),
            ],
        ),
        dict(
            pk="QA_SCORE",
            sk="prior",
            grant="prior",
            due=DAY,
            operator_log=[_action("assess", "hold", "error", 5)],
        ),
    )
    result = insights(store, AT, GRANT)
    day, quality = result["days"][-1], result["quality"]
    assert day["drafts"] == day["approved"] == day["questions"] == day["edited"] == 0
    assert day["held"] == 1
    assert day["seconds"] == quality["seconds"] == 60 and quality["measured"] == 2
    assert quality["before"] == dict(tp=0, tn=0, fp=1, fn=0)
    assert quality["after"] == dict(tp=0, tn=0, fp=0, fn=0)


def test_each_valid_judgement_tied_to_exact_prompt_profile(env):
    store, _ = env
    old, new = "model:" + "0" * 64, "model:" + "1" * 64
    store.commit(
        _row(
            "a",
            dict(_action("edit_question", "pass", "correct", None), profile=old),
            dict(_action("edit_article", "pass", "error", None), profile=old),
            dict(_action("approve", "pass", "correct", None, 1), profile=new),
        ),
        _row("b", _action("approve", "pass", "correct", None)),
        dict(
            pk="QA_SCORE",
            sk="held",
            due=DAY,
            grant=GRANT,
            operator_log=[dict(_action("assess", "hold", "error", None), profile=new)],
        ),
    )
    quality = insights(store, AT, GRANT)["quality"]
    assert quality["tn"] == 2 and quality["fn"] == quality["tp"] == 1
    assert quality["profiles"] == {
        old: dict(tp=0, tn=0, fp=0, fn=1),
        new: dict(tp=1, tn=1, fp=0, fn=0),
    }


def test_issue_spend_uses_only_settled_attempts_including_previous_evening(env):
    store, _ = env

    def settled(day, sk, amount):
        return dict(
            pk="PROBE#" + day,
            sk="TRY#" + sk,
            status="SETTLED",
            simulated=False,
            actual_micro_usd=amount,
        )

    dates = [f"2026-12-{i}" for i in range(11, 18)]
    store.commit(
        *(
            dict(
                pk="NIGHT",
                sk=d,
                grant=GRANT,
                state="DONE",
                received=3,
                skipped=3 if d == dates[0] else 0,
            )
            for d in dates
        ),
        dict(settled(DAY, "a", 200), cost_day="2026-12-16"),
        dict(settled(DAY, "b", 300), outcome="CHARGED_FAILURE"),
        dict(pk="PROBE#" + DAY, sk="RUN#ignored", status="RESERVED"),
        settled(dates[1], "a", 25),
        dict(pk="PROBE#" + dates[1], sk="TRY#b", status="UNKNOWN"),
        dict(pk="PROBE#" + dates[2], sk="TRY#a", status="SETTLED"),
        dict(pk="PROBE#" + dates[3], sk="TRY#a", status="RESERVED"),
        settled(dates[4], "a", 0),
    )
    assert [d["cost"] for d in insights(store, AT, GRANT)["days"]] == [
        0,
        None,
        None,
        None,
        0,
        None,
        500,
    ]


def test_attach_visibility_sums_all_dates_and_separates_history_and_features(env):
    from pjt03.operations.insights import attach_visibility

    store, _ = env
    store.commit(
        dict(pk="NIGHT", sk=DAY, grant=GRANT, state="DONE", received=2, skipped=0),
        dict(pk="ISSUE", sk=DAY, grant=GRANT, ids=["a", "b"]),
        dict(pk="NIGHT", sk="2026-12-16", grant=GRANT, state="DONE", received=0, skipped=0),
        dict(pk="ISSUE", sk="2026-12-16", grant=GRANT, ids=[]),
    )
    data = insights(store, AT, GRANT)
    days_ref = data["days"]
    listing = [
        dict(date=DAY, private_feature=False, title="private", summary="private"),
        dict(date=DAY, private_feature=True, title="private", body="private"),
        dict(date="2026-12-15", private_feature=True, id="private"),
        dict(date="2026-12-01", title="private"),
        dict(date="2026-12-10", private_feature=True, title="private"),
    ]

    attach_visibility(data, listing)

    assert data["days"] is days_ref
    assert "private" not in json.dumps(data)
    assert type(data["visible_total"]) is int and data["visible_total"] == 5

    by_day = {d["day"]: d for d in data["days"]}
    assert by_day[DAY]["published"] == 2
    assert by_day[DAY]["visible"] == 2
    assert by_day[DAY]["features"] == 1

    assert by_day["2026-12-16"]["published"] == 0
    assert by_day["2026-12-16"]["visible"] == 0
    assert by_day["2026-12-16"]["features"] == 0

    assert by_day["2026-12-15"]["published"] is None
    assert by_day["2026-12-15"]["visible"] == 1
    assert by_day["2026-12-15"]["features"] == 1

    assert by_day["2026-12-14"]["published"] is None
    assert by_day["2026-12-14"]["visible"] is None


def test_attach_visibility_empty_listing_distinguishes_vacant_from_missing(env):
    from pjt03.operations.insights import attach_visibility

    store, _ = env
    store.commit(dict(pk="ISSUE", sk=DAY, grant=GRANT, ids=[]))
    data = insights(store, AT, GRANT)

    attach_visibility(data, [])

    assert type(data["visible_total"]) is int and data["visible_total"] == 0
    missing, vacant = data["days"][-2:]
    assert vacant["published"] == 0
    assert vacant["visible"] == 0
    assert vacant["features"] == 0
    assert missing["published"] is None
    assert missing["visible"] is None


def test_zero_reason_distinguishes_vacant_from_missing_and_preserves_privacy():
    from pjt03.operations.insights import zero_reason

    assert zero_reason(dict(state="DONE", received=0), None) is None
    assert zero_reason(dict(state="DONE", received=0), {}) is None
    assert zero_reason(dict(state="DONE", received=0), dict(ids=["a"])) is None

    empty = zero_reason(
        dict(state="DONE", received=0, skipped=0, related=0, held=0),
        dict(ids=[]),
    )
    assert isinstance(empty, str) and "収集" in empty

    pending = zero_reason(dict(state="DONE", received=3), dict(ids=[], pending=2))
    assert isinstance(pending, str) and "承認" in pending

    failed = zero_reason(dict(state="FAILED", reason="private"), dict(ids=[]))
    assert isinstance(failed, str) and failed
    assert any("\u3040" <= ch <= "\u9fff" for ch in failed)
    assert "private" not in failed

    no_night = zero_reason({}, dict(ids=[]))
    assert isinstance(no_night, str) and no_night
    assert any("\u3040" <= ch <= "\u9fff" for ch in no_night)


def test_zero_reason_only_counts_rejections_by_morning_cutoff():
    from pjt03.common.clock import millis
    from pjt03.operations.insights import zero_reason

    issue = dict(ids=[], cutoff=millis(AT))
    night = dict(state="DONE", received=1)
    event = dict(action="reject", at=AT.isoformat())
    drafts = [_row("a", event, state="REJECTED")]
    assert "却下" in zero_reason(night, issue, drafts)
    event["at"] = (AT + timedelta(milliseconds=1)).isoformat()
    assert "却下" not in zero_reason(night, issue, drafts)
    event["at"] = millis(AT)
    assert "却下" in zero_reason(night, issue, drafts)
    event["at"] = "2026-12-16T09:00:00"
    assert "却下" not in zero_reason(night, issue, drafts)


def test_operator_pipeline_preserves_missing_data_and_restricts_projection(env):
    from pjt03.daily.pipeline import summarize

    store, _ = env
    counts = summarize(
        [dict(status="HELD", selection={"title": "secret"}, check_origin="judge")], set(), 1
    )
    store.commit(
        dict(
            pk="NIGHT",
            sk=DAY,
            grant=GRANT,
            state="PARTIAL",
            pipeline=dict(counts, raw="secret"),
            discovery_progress=dict(
                day=DAY,
                merged=41,
                fresh=2,
                evidence=2,
                drafted=2,
                reasons={"secret": 1, "利用許可・資料の確認待ち": 39, "鮮度切れ": True},
            ),
            durability_dated_count=2,
            route_outcomes={"durability": dict(count=226, status="DONE", reason="")},
        ),
        dict(pk="NIGHT", sk="2026-12-16", grant=GRANT, state="DONE", held=3),
        dict(pk="NIGHT", sk="2026-12-15", grant=GRANT, state="WAITING", pipeline=counts),
        dict(
            pk="NIGHT",
            sk="2026-12-14",
            grant=GRANT,
            state="DONE",
            pipeline=dict(counts, passed=True),
        ),
        dict(pk="NIGHT", sk="2026-12-13", grant="other", state="DONE", pipeline=counts),
    )
    data = insights(store, AT, GRANT)
    assert "secret" not in json.dumps(data)
    *earlier, latest = data["days"]
    assert all("pipeline" not in d for d in earlier)
    assert latest["pipeline"] == counts
    assert latest["discovery"] == dict(merged=41, fresh=2, evidence=2, drafted=2)
    assert latest["discovery_stops"] == {"利用許可・資料の確認待ち": 39}
    assert latest["durability_dated_count"] == 2


def test_monitor_diagnostics_do_not_leak_private_reasons_or_other_grants(env):
    store, _ = env
    for day, reason, grant in [
        ("2026-12-14", "PARTIAL", GRANT),
        ("2026-12-15", "WEB_UNREACHABLE", GRANT),
        ("2026-12-16", "private-exception", GRANT),
        ("2026-12-17", "MISSING_ISSUE", "other"),
    ]:
        store.commit(
            dict(pk="NIGHT", sk=day, grant=grant, state="PARTIAL", reason="DISCOVERY_PARTIAL"),
            dict(pk="MONITOR", sk=day, state="CHECK_REQUIRED", reason=reason),
        )
    rows = insights(store, AT, GRANT)["days"][-4:]
    assert "情報源" in rows[0]["monitor_note"]
    assert "Webに接続" in rows[1]["monitor_note"]
    assert "確認できません" in rows[2]["monitor_note"]
    assert "private-exception" not in str(rows)
    assert "monitor_note" not in rows[3] and rows[3]["monitor"] is None
