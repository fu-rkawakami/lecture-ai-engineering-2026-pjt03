"""Operator-only aggregate snapshots. A missing measurement is distinct from zero."""

from .pipeline import measured

_FIELDS = (
    "fetched",
    "in_window",
    "duplicates",
    "merged",
    "evidence",
    "fresh",
    "generated",
    "checked",
    "drafted",
    "judge_hold",
    "validation_hold",
)
_STATES = {"RUNNING", "WAITING", "DONE", "PARTIAL", "FAILED"}
_LABELS = {
    "AWAITING_PRIMARY": "出典の登録・確認待ち",
    "EMPTY_UNCONFIRMED": "新着がないため再取得待ち",
    "BUDGET_BLOCKED": "利用枠の残りが次の処理の予約額に不足",
    "BILLING_BLOCKED": "支払い設定の確認が必要",
    "AUTH_BLOCKED": "認証の確認が必要",
    "PURPOSE_DENIED": "利用目的・許可範囲の確認が必要",
    "STORE_UNAVAILABLE": "保存先に接続できません",
    "WINDOW_CLOSED": "実行可能時間を終了",
    "RESERVATION_DAY_CHANGED": "利用枠の日付切替のため再開待ち",
    "PERMISSION_CHANGED": "利用許可の再確認が必要",
    "MISSING_KEY": "接続用のキーが未設定",
    "ROUTE_BLOCKED": "利用経路が停止中",
    "RETRY_BLOCKED": "再試行可能な時刻まで待機",
    "RESERVATION_CONFLICT": "ほかの処理と予約が競合",
    "OUTCOME_UNKNOWN": "実行結果の確認が必要",
    "USAGE_UNKNOWN": "利用量の確認が必要",
    "COST_OVERRUN": "予約上限の超過",
    "TIME_SLICE": "次の起動で処理を再開",
    "TEMPORARY_FAILURE": "一時的な通信エラー",
    "INTERVAL": "取得間隔の調整中",
    "FETCH_REFUSED": "取得元が接続を拒否",
    "FETCH_CONFIG_ERROR": "取得設定の確認が必要",
    "INVALID_FEED": "配信データの形式を確認",
    "STALE_ISSUE": "古い配信データを受信",
    "EDITORIAL_PARTIAL": "選定・原稿作成の一部が未完了",
    "DISCOVERY_PARTIAL": "一部の情報源で取得が未完了",
    "OTHER": "処理の詳細は運転記録を確認",
}


class Tally:
    """Event IDs exist in memory only. Rechecks never increment an event twice."""

    def __init__(self, received, fresh, resumed, papers):
        self.papers = {e.event_id for e in papers}
        self.drafted = {r["sk"] for r in resumed}
        self.received = {e.event_id for e in received} | self.drafted
        self.fresh = {e.event_id for e in fresh} | self.drafted
        self.generated = self.drafted.copy()
        self.checked = self.drafted.copy()

    def snapshot(self, view, done):
        result = {}
        if len(view.get("items", [])) == view.get("total"):
            known = {i["id"] for i in view["items"] if i["verified"]}
            evidence = known | self.received
            result.update(
                merged=len(evidence) + sum(not i["verified"] for i in view["items"]),
                evidence=len(evidence),
                fresh=len(known | self.fresh),
            )
        for field in ("generated", "checked", "drafted"):
            events = getattr(self, field)
            if events or done:
                result[field] = len(events)
        return result


def capture(run, board, tally=None):
    """Freeze only counts before the discovery board expires, never its candidate fields."""
    if run.get("discovery_progress") and "funnel" in run:
        return
    view = board["view"]
    routes = [
        r
        for r in view["routes"]
        if isinstance(r, dict) and r.get("status") in ("DONE", "EMPTY", "PARTIAL")
    ]
    counts = {}
    if attempt := board.get("feed_attempt"):
        state = attempt["state"]
        run["feed_attempt"] = {"state": "OUTCOME_UNKNOWN" if state == "STARTED" else state}
        if state == "DONE":
            run["feed_attempt"]["count"] = attempt["count"]
    if media := board.get("media_attempts"):
        run["media_attempts"] = [
            {"state": "DONE", "count": a["count"]}
            if a["state"] == "DONE"
            else {"state": "OUTCOME_UNKNOWN" if a["state"] == "STARTED" else a["state"]}
            for a in media.values()
        ]
    # Per-route hits already have repeated IDs within that route collapsed.
    if routes and all(type(r.get("count")) is int and r["count"] >= 0 for r in routes):
        hits = {r.get("id"): r["count"] for r in routes}
        if tally:
            # The discovery board projects only eligible papers. Include those
            # present at intake but rejected by the later publication-age test.
            hits["arxiv"] = len(tally.papers)
        counts["fetched"] = (
            sum(hits.values())
            + run.get("cloud_matched", 0)
            + run.get("bulletin_matched", 0)
            + run.get("feed_attempt", {}).get("count", 0)
            + sum(a.get("count", 0) for a in run.get("media_attempts", ()))
        )
        curve = hits.get("durability", 0)
        dated = run.get("durability_dated_count") if curve else 0
        if type(dated) is int and 0 <= dated <= curve:
            counts["in_window"] = counts["fetched"] - curve + dated
    if tally:
        counts.update(tally.snapshot(view, run["state"] in ("DONE", "PARTIAL")))
    elif len(view.get("items", [])) == view.get("total"):
        counts["merged"] = view["total"]
    if progress := board.get("progress"):
        counts.update({k: progress.get(k) for k in ("merged", "fresh", "drafted")})
    # Only a complete projection can distinguish unresolved hints from merged
    # events. Neither old publications nor rejected applications are duplicates.
    merged = counts.get("merged")
    if type(merged) is int and 0 <= merged <= counts.get("in_window", -1):
        counts["duplicates"] = counts["in_window"] - merged
    run["funnel"] = counts


def counts(run):
    """Only aggregate keys reach the reader. Never infer historical receipt from merged."""
    raw = run.get("funnel")
    data = dict(raw) if isinstance(raw, dict) else {}
    progress = run.get("discovery_progress")
    if isinstance(progress, dict) and progress.get("day") == run.get("sk"):
        # Historic 'evidence' was actually eligible for selection, not all material.
        data.update({k: progress.get(k) for k in ("merged", "fresh", "drafted")})
    clean = {k: v if type(v := data.get(k)) is int and v >= 0 else None for k in _FIELDS}
    if stages := measured(run):
        assessed = stages["passed"] + stages["judge_hold"] + stages["validation_hold"]
        clean["generated"] = assessed + stages["check_error"]
        clean["drafted"] = stages["passed"]
        # Legacy check errors can include a failed rewrite after a real verdict.
        # Without a per-event tally, that overlap cannot be reconstructed.
        clean["checked"] = (
            assessed
            if not stages["check_error"] or stages["repaired"] == stages["repaired_passed"]
            else None
        )
        clean["judge_hold"] = stages["judge_hold"]
        clean["validation_hold"] = stages["validation_hold"]
    else:
        generated, checked, drafted = clean["generated"], clean["checked"], clean["drafted"]
        outcomes = (drafted, clean["judge_hold"], clean["validation_hold"])
        known = sum(v for v in outcomes if v is not None)
        if (
            (generated is not None and checked is not None and checked > generated)
            or (generated is not None and known > generated)
            or (checked is not None and known > checked)
        ):
            clean["generated"] = clean["checked"] = clean["drafted"] = None
            clean["judge_hold"] = clean["validation_hold"] = None
    in_window, merged = clean["in_window"], clean["merged"]
    if merged is not None and clean["fresh"] is not None and clean["fresh"] > merged:
        clean["merged"] = clean["fresh"] = clean["duplicates"] = None
    elif in_window is None or merged is None:
        clean["duplicates"] = None
    elif merged > in_window:
        clean["merged"] = clean["duplicates"] = None
    elif clean["duplicates"] != in_window - merged:
        clean["duplicates"] = None
    return clean


def processing(run, day):
    state = run.get("state")
    if not isinstance(state, str) or state not in _STATES:
        state = "PENDING"
    reason = run.get("reason") if state in ("WAITING", "PARTIAL", "FAILED") else ""
    if state == "PARTIAL" and not reason:
        reason = "EDITORIAL_PARTIAL"
    if not isinstance(reason, str) or (reason and reason not in _LABELS):
        reason = "OTHER"
    retry = run.get("retry_at")
    return dict(
        day=day,
        state=state,
        reason=reason,
        reason_label=_LABELS.get(reason, ""),
        retry_at=retry if state == "WAITING" and type(retry) is int and retry > 0 else None,
        counts=counts(run),
    )
