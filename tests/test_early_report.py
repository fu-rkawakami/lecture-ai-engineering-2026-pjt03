"""Exercise the owner-only downloadable reports with the same API and worker as the pilot."""

import csv
from io import StringIO

import pytest
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, wake
from test_operations import env as env

from pjt03.daily import early
from pjt03.editorial.selection import Hold
from pjt03.operations import probe
from pjt03.reader.contract import ApiError

PATH = "admin/early-report"


def rows(report):
    assert report["csv"].startswith("\ufeff")
    result = list(csv.DictReader(StringIO(report["csv"][1:])))
    assert len(result) == 11
    assert [r["配信日"] for r in result] == [f"2026-12-{day:02d}" for day in range(17, 28)]
    return result


def test_owner_scope_and_time_bounds(isolated):
    store, clock = isolated
    for opts in (dict(user="reader"), dict(body={}), dict(query="day=2026-12-17")):
        with pytest.raises(ApiError):
            call(isolated, PATH, **opts)
    initial = call(isolated, PATH)
    assert initial["due"] == initial["missing"] == 0
    assert all(r["総合"] == "PENDING" and not r["収集"] for r in rows(initial))
    clock.at = early.START.replace(day=17, hour=7, minute=17, second=59)
    assert call(isolated, PATH)["missing"] == 0
    clock.advance(1)
    assert call(isolated, PATH)["missing"] == 1
    clock.at = early.LAST.replace(hour=23, minute=59)
    empty = call(isolated, PATH)
    assert empty["due"] == empty["missing"] == 11
    assert "0/11" in empty["markdown"] and all(r["総合"] == "MISSING" for r in rows(empty))
    binding = store.get("SETUP", "READY")
    binding["paused"] = True
    store.commit(binding)
    with pytest.raises(Hold):
        call(isolated, PATH)
    clock.at = early.STOP
    with pytest.raises(ApiError):
        call(isolated, PATH)


def test_reject_other_purpose(env):
    with pytest.raises(ApiError):
        call(env, PATH)


@pytest.mark.parametrize("retry,approve", [(True, True), (False, False)])
def test_recovery_and_zero_publication(isolated, monkeypatch, retry, approve):
    store, clock = isolated
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    (draft,) = call(isolated, "admin/desk")["articles"]
    if approve:
        call(
            isolated,
            "admin/decision",
            dict(
                id=draft["id"],
                version=draft["version"],
                action="approve",
                reason="非公開メモ",
                confirmed=True,
                review=dict(seconds=23, human="correct"),
            ),
        )
    clock.at = early.START.replace(day=17, hour=7)
    if retry:
        with monkeypatch.context() as m:
            m.setattr(probe, "verify_remote", lambda *_: "WEB_UNREACHABLE")
            assert wake(isolated) == "CHECK_REQUIRED"
        clock.advance(300)
    assert wake(isolated) == ("PUBLISHED" if approve else "NO_PUBLICATION")
    clock.at = clock.at.replace(minute=15)
    assert wake(isolated) == "OK"
    day = clock.at.date().isoformat()
    clock.at = early.LAST.replace(hour=12)
    data = call(isolated, PATH)
    assert len(calls) == 5 and data == call(isolated, PATH)
    assert data["due"] == 11 and data["missing"] == 10
    assert not any(
        x in str(data) for x in (draft["title"], draft["id"], draft["facts"][0], "非公開メモ")
    )
    entry = rows(data)[0]
    assert entry["総合"] == ("RECOVERED" if retry else "OK")
    assert entry["理由コード"] == ("WEB_UNREACHABLE" if retry else "")
    assert entry["朝の掲載"] == str(int(approve))
    assert entry["Web確認回数"] == str(1 + retry)
    assert entry["確認秒数"] == ("23" if approve else "")
    assert entry["AI通過_人誤りなし"] == str(int(approve))
    assert entry["最終RSS試行開始_JST"].startswith("2026-12-16T14:30")
    assert entry["Web確認成功_JST"].startswith(day + "T07:")
    assert "gemini-4-neon" in data["markdown"] and "gpt-6.2-sol" in data["markdown"]
    assert int(entry["推定費用_マイクロ米ドル"]) > 0
    # An unresolved reservation is never charged as zero or allowed to export arbitrary text.
    store.commit(
        dict(pk="PROBE#" + day, sk="TRY#extra", status="UNKNOWN", route={"model": "=private"})
    )
    pending = call(isolated, PATH)
    assert rows(pending)[0]["未精算予約数"] == "1"
    assert rows(pending)[0]["推定費用_マイクロ米ドル"] == ""
    assert "=private" not in str(pending)
    check = store.get("WEB_CHECK", day)
    check["issue"] = "other"
    check["last_failure"] = "=private"
    store.commit(check)
    stale = call(isolated, PATH)
    assert rows(stale)[0]["総合"] == "CHECK_REQUIRED" and "=private" not in str(stale)
    assert not rows(stale)[0]["Web確認回数"]
    assert not rows(stale)[0]["理由コード"]


@pytest.mark.parametrize(
    ("pk", "key"), [("WEB_CHECK", "attempts"), ("MONITOR", "at"), ("ISSUE", "seals")]
)
def test_incomplete_receipt_keeps_other_dates(isolated, monkeypatch, pk, key):
    store, clock = isolated
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "NO_PUBLICATION"
    clock.advance(900)
    assert wake(isolated) == "OK"
    receipt = store.get(pk, "2026-12-17")
    del receipt[key]
    store.commit(receipt)
    assert rows(call(isolated, PATH))[0]["総合"] == "CHECK_REQUIRED"
