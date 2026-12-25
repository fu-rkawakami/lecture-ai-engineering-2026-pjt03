"""Focused tests for admin dashboard day metrics, allowlists, and timestamps."""

from datetime import datetime, timedelta

from test_insights import AT, DAY, GRANT, _action, _row
from test_operations import env as env

from pjt03.common.clock import JST, millis
from pjt03.operations.insights import insights

PREV = "2026-12-16"


def _log(action, at=None, fields=()):
    entry = _action(action, "pass", "unknown", None, fields=fields)
    return dict(entry, at=at) if at is not None else entry


def test_pending_and_reviewed_metrics(env):
    store, _ = env
    store.commit(
        dict(pk="NIGHT", sk=DAY, grant=GRANT, state="DONE", received=9, skipped=0),
        dict(pk="NIGHT", sk=PREV, grant=GRANT, state="PARTIAL", received=0, skipped=0),
        _row("open"),
        _row("closed"),
        dict(_row("archived"), archived_at=1),
        dict(_row("exp-row"), expired=True),
        _row("other-grant", _log("approve"), grant="other"),
        _row("approved", _log("approve"), state="APPROVED"),
        _row("edited-pub", _log("edit_article", fields=["title"]), state="PUBLISHED"),
        _row("edited-ready", _log("edit_question", fields=["answer"])),
        _row("rejected", _log("reject"), state="REJECTED"),
        dict(_row("auto-exp", state="REJECTED"), expired=True),
        dict(_row("legacy-exp", state="REJECTED"), retired_hash="x"),
        dict(_row("edited-exp", _log("edit_article"), state="REJECTED"), expired=True),
    )
    admin_rows = [
        dict(id="open", state="READY", approval_closed=False),
        dict(id="closed", state="READY", approval_closed=True),
        dict(id="archived", state="READY"),
        dict(id="exp-row", state="READY"),
        dict(id="other-grant", state="READY"),
        dict(id="edited-ready", state="READY", expired=True),
        dict(id="approved", state="APPROVED"),
        dict(id="unknown", state="READY"),
    ]
    assert {d["day"]: d for d in insights(store, AT, GRANT)["days"]}[DAY]["pending"] is None
    days = {d["day"]: d for d in insights(store, AT, GRANT, admin_rows=admin_rows)["days"]}
    today, prev, older = days[DAY], days[PREV], days["2026-12-15"]
    assert (today["pending"], today["reviewed"]) == (1, 3)
    assert (today["reviewed_edited"], today["edited"]) == (1, 3)
    assert (prev["pending"], prev["reviewed"], prev["reviewed_edited"]) == (0, 0, 0)
    assert (older["pending"], older["reviewed"], older["reviewed_edited"]) == (None, None, None)


def test_updated_at_statuses_and_grant_isolation(env):
    store, _ = env
    t_iso = "2026-12-16T11:00:00Z"  # 20:00 JST
    t_latest = millis(datetime(2026, 12, 17, 8, 30, tzinfo=JST))
    later = millis(datetime(2026, 12, 20, 0, 0, tzinfo=JST))
    bad = [_log("hide", v) for v in ("2026-12-17T23:59:59", "bad", True, 10**25)]
    store.commit(
        dict(pk="NIGHT", sk=DAY, grant=GRANT, state="DONE", finished=millis(AT), until=later),
        dict(pk="ISSUE", sk=DAY, grant=GRANT, ids=["a"], at=millis(AT), cutoff=later),
        dict(pk="MONITOR", sk=DAY, state="OK", at=millis(AT)),
        dict(_row("a", _log("approve", t_iso), *bad), state="HIDDEN", hidden_at=t_latest),
        dict(_row("iso", _log("approve", t_iso), due=PREV), state="APPROVED"),
        dict(pk="NIGHT", sk="2026-12-15", grant=GRANT, state="UNKNOWN", finished=0, until=later),
        dict(pk="MONITOR", sk="2026-12-15", state={"ok": True}, at=-5),
        dict(pk="NIGHT", sk="2026-12-14", grant=GRANT, state=["DONE"]),
        dict(pk="MONITOR", sk="2026-12-14", state="BAD"),
        dict(pk="NIGHT", sk="2026-12-13", grant="other", state="DONE", finished=later),
        dict(pk="MONITOR", sk="2026-12-13", state="CHECK_REQUIRED", at=later),
    )
    days = {d["day"]: d for d in insights(store, AT + timedelta(hours=12), GRANT)["days"]}
    assert (days[DAY]["state"], days[DAY]["monitor"]) == ("DONE", "OK")
    assert days[DAY]["updated_at"] == "2026-12-17T08:30:00+09:00"
    assert days[PREV]["updated_at"] == "2026-12-16T20:00:00+09:00"
    d15, d14, d13 = (days[f"2026-12-{n}"] for n in (15, 14, 13))
    assert (d15["state"], d15["monitor"], d15["updated_at"]) == (None, None, None)
    assert "monitor_note" not in d15
    assert (d14["state"], d14["monitor"]) == (None, None)
    assert (d13["state"], d13["monitor"], d13["updated_at"]) == (None, None, None)
