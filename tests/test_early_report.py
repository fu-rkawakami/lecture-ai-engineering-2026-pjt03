"""Exercise the owner-only downloadable reports with the same API and worker as the pilot."""

import csv
from datetime import timedelta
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
    assert "掲載件数が未確認の日は11日" in empty["markdown"]
    assert "論文・ニュース　｜　2026年12月17日〜27日" in empty["markdown"]
    assert "研究・製品ニュース" not in empty["markdown"]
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
    assert entry["最終RSS試行開始_JST"].startswith("2026-12-16T16:00")
    assert entry["Web確認成功_JST"].startswith(day + "T07:")
    assert "gemini-helium" in data["markdown"] and "gpt-6.2-sol" in data["markdown"]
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


def test_report_separates_publication_probe_and_incomplete_search(isolated, monkeypatch):
    from pjt03.daily.pipeline import FIELDS

    store, clock = isolated
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "NO_PUBLICATION"
    clock.advance(900)
    assert wake(isolated) == "OK"
    day = clock.at.date().isoformat()
    night = store.get("NIGHT", day)
    assert night["validation_counts"] == {}
    assert rows(call(isolated, PATH))[0]["機械検査の主な理由"] == "なし"
    night.update(
        state="PARTIAL",
        validation_counts={"UNCHECKED_TEXT": 1},
        reason="DISCOVERY_PARTIAL",
        route_outcomes=dict(
            durability=dict(status="DONE", count=37, reason="=secret"),
            hf_hub=dict(status="EMPTY", count=0),
            web_search=dict(status="HELD", count=None, reason="COST_OVERRUN"),
            private=dict(status="=secret", count=1),
        ),
        pipeline={**dict.fromkeys(FIELDS, 0), "validation_hold": 1},
    )
    store.commit(night)
    result = call(isolated, PATH)
    first, second, *_ = rows(result)
    assert first["総合"] == "CHECK_REQUIRED"
    assert first["arXiv件数"] == "1"
    assert first["Web検索理由"] == "COST_OVERRUN" and first["Web検索件数"] == ""
    assert first["The Durability Curve件数"] == "37"
    assert first["Hugging Face Hub件数"] == "0" and not second["Hugging Face Hub件数"]
    assert first["機械検査保留"] == "1" and first["照合AI保留"] == "0"
    assert first["機械検査の主な理由"] == "照合範囲 1件"
    days = call(isolated, "admin/desk")["insights"]["days"]
    assert next(d for d in days if d["day"] == day)["validation_summary"] == "照合範囲 1件"
    assert "照合範囲 1件" in result["markdown"]
    assert not second["機械検査の主な理由"]
    assert not second["機械検査保留"] and not second["arXiv件数"]
    assert "=secret" not in str(result)
    md = result["markdown"]
    assert "総合正常率は0/1" in md and "Web表示を確認できた日は1/1" in md
    assert "掲載件数が未確認の日は0日" in md
    assert "新着を1件以上掲載した記録がある日は0/1" in md
    assert "DONE 37 | EMPTY 0 | HELD COST_OVERRUN" in md
    for invalid in (None, {"=secret": 1}, {"NUMBER_MISMATCH": 2}):
        night = store.get("NIGHT", day)
        night["validation_counts"] = invalid
        store.commit(night)
        report = call(isolated, PATH)
        assert "=secret" not in str(report)
        assert not rows(report)[0]["機械検査の主な理由"]
        days = call(isolated, "admin/desk")["insights"]["days"]
        assert "validation_summary" not in next(d for d in days if d["day"] == day)
        assert rows(report)[0]["機械検査保留"] == "1"
    night = store.get("NIGHT", day)
    night.update(
        route_outcomes=dict(
            durability=dict(status="DONE", count=True),
            hf_hub=dict(status="PARTIAL", count=2, reason="=secret"),
            web_search=dict(status="=secret", count=0),
        ),
        pipeline={"passed": 0},
    )
    store.commit(night)
    result = call(isolated, PATH)
    first = rows(result)[0]
    assert not first["照合通過"] and not first["The Durability Curve件数"]
    assert first["Hugging Face Hub件数"] == "2" and first["Web検索状態"] == "PENDING"
    assert "=secret" not in str(result)


@pytest.mark.parametrize(
    "run_day, reason, label",
    [
        (21, "INVALID_OUTPUT", "応答形式 1件"),
        (22, "ARTICLE_OUTPUT_LIMIT", "生成の出力上限 1件"),
    ],
)
def test_partial_article_at_cap_settled_and_reported_once(
    isolated, monkeypatch, run_day, reason, label
):
    from pjt03.adapters import models
    from pjt03.run_control.costs import Usage

    store, clock = isolated
    clock.at = clock.at.replace(day=run_day)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    original = models.decode_reply

    def decode(route, reply):
        if calls[-1] == "article":
            return '{"title":"unfinished', Usage(100, 84, 16300, 0, 0)
        return original(route, reply)

    monkeypatch.setattr(models, "decode_reply", decode)
    assert wake(isolated) == "DONE"
    day = f"2026-12-{run_day + 1}"
    night = store.get("NIGHT", day)
    assert night["generation_counts"] == {reason: 1}
    (attempt,) = [r for r in store.query("PROBE#" + day, "TRY#") if r["stage"] == "article"]
    assert attempt["max_output"] == 16384 and attempt["status"] == "SETTLED"
    days = call(isolated, "admin/desk")["insights"]["days"]
    assert next(d for d in days if d["day"] == day)["generation_summary"] == label
    report = call(isolated, PATH)
    entry = next(r for r in rows(report) if r["配信日"] == day)
    assert entry["生成保留の主な理由"] == label and label in report["markdown"]
    assert "unfinished" not in str(report)
    wake(isolated)
    assert calls.count("article") == 1 and not list(store.query("NEWS", ""))


@pytest.mark.parametrize(
    "index,refs,category",
    [
        (5, [], "MISSING_PREMISE"),
        (5, [0], "NO_SUMMARY_REFERENCE"),
        (6, [2, 5], "INFERENCE_REFERENCE"),
    ],
)
def test_premise_in_review_report_and_dashboard(isolated, monkeypatch, index, refs, category):
    import json

    from pjt03.adapters import models
    from pjt03.daily.pipeline import premise_summary

    store, clock = isolated
    clock.at = clock.at.replace(day=22)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    send = models.send_once

    def missing(*args, **kwargs):
        reply = send(*args, **kwargs)
        if calls[-1] == "check":
            body = json.loads(reply.body["text"])
            body["claims"][index].update(premise_ids=refs, reason="記録禁止の照合理由")
            reply.body["text"] = json.dumps(body)
        return reply

    monkeypatch.setattr(models, "send_once", missing)
    assert wake(isolated) == "DONE"
    (record,) = store.query("REVIEW", "")
    assert record["reason"] == "PREMISE_REQUIRED" and record["check_origin"] == "validation"
    diag = record["premise_check"]
    assert set(diag) == {"field", "category"} and diag["category"] == category
    label = premise_summary(record["reason"], record["check_origin"], diag)
    assert label
    desk = call(isolated, "admin/desk")
    (review,) = desk["reviews"]
    assert review["premise_summary"] == label
    day = next(r for r in desk["insights"]["days"] if r["day"] == "2026-12-23")
    assert day["validation_summary"] == label + " 1件"
    report = call(isolated, PATH)
    assert label in report["csv"] and label in report["markdown"]
    assert "記録禁止の照合理由" not in str([record, desk, report])
    assert calls.count("check") == 1 and not list(store.query("NEWS", ""))


@pytest.mark.parametrize("run_day,visible", [(21, 0), (22, 0), (22, 1563)])
def test_paper_check_budget_and_diagnostic(isolated, monkeypatch, run_day, visible):
    from pjt03.adapters import models
    from pjt03.run_control.costs import ROUTES, Usage

    store, clock = isolated
    clock.at = clock.at.replace(day=run_day)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    cap = 4096 if run_day == 21 else 8192
    original = models.decode_reply

    def decode(route, reply):
        if calls[-1] == "check":
            assert route.effort == "high"
            return ('{"claims":"unfinished' if visible else None), Usage(
                100, visible, cap - visible, 0, 0
            )
        return original(route, reply)

    monkeypatch.setattr(models, "decode_reply", decode)
    assert wake(isolated) == "DONE"
    day = f"2026-12-{run_day + 1}"
    night = store.get("NIGHT", day)
    code = "CHECK_OUTPUT_LIMIT" if cap == 8192 else "INVALID_OUTPUT"
    label = "照合の出力上限 1件" if cap == 8192 else "応答形式 1件"
    assert night["check_error_counts"] == {code: 1}
    assert night["pipeline"]["check_error"] == 1
    assert night["pipeline"]["judge_hold"] == night["pipeline"]["validation_hold"] == 0
    (ticket,) = [r for r in store.query("PROBE#" + day, "TRY#") if r["stage"] == "check"]
    assert ticket["max_output"] == cap and ticket["status"] == "SETTLED"
    assert ticket["reserved_micro_usd"] == ROUTES["check"].micros(12288, cap)
    assert ticket["actual_micro_usd"] == ROUTES["check"].micros(100, cap)
    days = call(isolated, "admin/desk")["insights"]["days"]
    assert next(d for d in days if d["day"] == day)["check_error_summary"] == label
    report = call(isolated, PATH)
    entry = next(r for r in rows(report) if r["配信日"] == day)
    assert entry["照合未完了の主な理由"] == label and label in report["markdown"]
    assert "unfinished" not in str(report)
    wake(isolated)
    assert calls.count("check") == 1 and not list(store.query("NEWS", ""))


def test_paper_check_complete_at_exact_limit(isolated, monkeypatch):
    from pjt03.adapters import models
    from pjt03.run_control.costs import Usage

    store, clock = isolated
    clock.at = clock.at.replace(day=22)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    original = models.decode_reply

    def decode(route, reply):
        text, usage = original(route, reply)
        return (text, Usage(100, 1500, 6692, 0, 0)) if calls[-1] == "check" else (text, usage)

    monkeypatch.setattr(models, "decode_reply", decode)
    assert wake(isolated) == "DONE"
    night = store.get("NIGHT", "2026-12-23")
    assert night["check_error_counts"] == {} and night["pipeline"]["passed"] == 1


@pytest.mark.parametrize("stage", ["select", "article", "check"])
def test_resume_preserves_limit_without_resending(isolated, monkeypatch, stage):
    from pjt03.adapters import models
    from pjt03.daily import jobs
    from pjt03.run_control.costs import Usage

    store, clock = isolated
    clock.at = clock.at.replace(day=22)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    original = models.decode_reply
    edit = jobs.edit_events

    def decode(route, reply):
        if calls[-1] == stage:
            return None, Usage(
                100, 0, {"select": 4096, "check": 8192, "article": 16384}[stage], 0, 0
            )
        return original(route, reply)

    def pause(*args, **kwargs):
        edit(*args, **kwargs)
        raise jobs.Pause("TIME_SLICE")

    monkeypatch.setattr(models, "decode_reply", decode)
    monkeypatch.setattr(jobs, "edit_events", pause)
    assert wake(isolated) == "WAITING"
    monkeypatch.setattr(jobs, "edit_events", edit)
    clock.at += timedelta(minutes=15)
    assert wake(isolated) == "DONE"
    assert calls.count(stage) == 1
    (r,) = store.query("REVIEW", "")
    assert r["reason"] == stage.upper() + "_OUTPUT_LIMIT"
    night = store.get("NIGHT", "2026-12-23")
    assert night["check_error_counts"] == ({"CHECK_OUTPUT_LIMIT": 1} if stage == "check" else {})
    assert night["generation_counts"] == ({"ARTICLE_OUTPUT_LIMIT": 1} if stage == "article" else {})
    assert night["pipeline"]["selection_hold"] == int(stage == "select")
    assert night["pipeline"]["check_error"] == int(stage == "check")
    assert night["pipeline"]["generation_hold"] == int(stage == "article")


def test_incomplete_reasons_do_not_expose_raw_labels():
    from pjt03.daily.pipeline import check_error_counts, check_error_text

    row = dict(event_id="x", status="HELD", selection={"test": True}, reason="sensitive")
    assert check_error_counts([row], {"x"}) == {"OTHER": 1}
    assert check_error_text({"sensitive": 1}, 1) is None
    assert check_error_text({"CHECK_OUTPUT_LIMIT": 1}, 2) is None
    assert check_error_text(None, 0) is None


def test_diagnostic_exception_cannot_prevent_settlement(isolated, monkeypatch):
    from pjt03.adapters import models
    from pjt03.daily import calls as gateway
    from pjt03.run_control.costs import Usage

    store, clock = isolated
    clock.at = clock.at.replace(day=22)
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    original = models.decode_reply
    parse = gateway.parse_response
    seen = []

    def decode(route, reply):
        if calls[-1] == "check":
            return None, Usage(100, 0, 8192, 0, 0)
        return original(route, reply)

    def flaky(text, stage):
        if stage == "check":
            seen.append(stage)
            if len(seen) == 1:
                raise RuntimeError("diagnostic failure")
        return parse(text, stage)

    monkeypatch.setattr(models, "decode_reply", decode)
    monkeypatch.setattr(gateway, "parse_response", flaky)
    assert wake(isolated) == "DONE"
    assert len(seen) == 2
    (ticket,) = [r for r in store.query("PROBE#2026-12-23", "TRY#") if r["stage"] == "check"]
    assert ticket["status"] == "SETTLED" and ticket["actual_micro_usd"] > 0
    assert not list(store.query("NEWS", ""))
    assert store.get("NIGHT", "2026-12-23")["check_error_counts"] == {"INVALID_OUTPUT": 1}
