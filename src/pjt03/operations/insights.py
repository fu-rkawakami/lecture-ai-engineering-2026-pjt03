"""Operator-only counts for the seven-day dashboard and the fixed early reporting period."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from pjt03.adapters.dynamo import Store
from pjt03.common.clock import EPOCH, JST, millis, moment, utc
from pjt03.daily import early, funnel, pipeline, source_outcomes
from pjt03.daily.approval import approved_attachment
from pjt03.daily.publication import issue_entries, named, published_day, read_issue
from pjt03.daily.quality import first_draft_id
from pjt03.daily.revision import BODY_LABELS, FIELDS, QUIZ

# A positive is a factual error. Neither an approval nor an edit is a human label.
_OUTCOMES = {
    ("hold", "error"): "tp",
    ("hold", "correct"): "fp",
    ("pass", "error"): "fn",
    ("pass", "correct"): "tn",
}
_EDITS = {"edit_article", "edit_question", "ai_rewrite"}
_FIELDS = FIELDS.keys() | BODY_LABELS.keys() | QUIZ.keys() | {"related_note"}
_STATES = frozenset({"RUNNING", "WAITING", "DONE", "PARTIAL", "FAILED"})
_MONITORS = frozenset({"OK", "CHECK_REQUIRED"})
_REVIEW_ACTIONS = frozenset({"approve", "approve_both", "reject"})


# Only fixed snapshot categories can reach the historic dashboard.
_DISCOVERY_STOPS = (
    "利用許可・資料の確認待ち",
    "同日・同名の発表を確認",
    "Hub・公式発表との対応を確認",
    "公式リンク候補・資料の確認待ち",
    "公式発表のリンク未特定",
    "Hub・既出または初検出の対象外",
    "Hub・登録企業の新着を確認",
    "Hub・その他の新着を確認",
    "自動照合の取得先上限",
    "複数の許可に一致",
    "資料と一致せず",
    "既出・対象外",
    "出典未確定",
    "鮮度切れ",
    "原稿作成の許可・対象外",
    "照合不通過",
    "選定対象外",
    "作成枠の上限",
    "原稿作成保留",
    "選定の入力上限",
    "選定の出力上限",
    "原稿生成の出力上限",
    "照合の出力上限",
    "選定に進まず",
    "一覧上限で内訳未確定",
)


def _allow(value, allowed):
    return value if type(value) is str and value in allowed else None


def _logs(row):
    logs = row.get("operator_log")
    return logs if isinstance(logs, list | tuple) else ()


def _has_edit(row):
    return any(isinstance(entry, dict) and entry.get("action") in _EDITS for entry in _logs(row))


def _is_reviewed(row):
    return row.get("state") in ("APPROVED", "PUBLISHED") or any(
        isinstance(entry, dict) and entry.get("action") in _REVIEW_ACTIONS for entry in _logs(row)
    )


def _is_false_or_absent(row, key):
    value = row.get(key)
    return value is None or value is False


def _pending_ids(admin_rows):
    if admin_rows is None:
        return None
    return {
        row["id"]
        for row in admin_rows
        if isinstance(row, dict)
        and type(row.get("id")) is str
        and row["id"]
        and row.get("state") == "READY"
        and _is_false_or_absent(row, "approval_closed")
        and _is_false_or_absent(row, "expired")
    }


@dataclass(frozen=True)
class _Approvals:
    """What the list of a pinned ledger says about its approvals. Nothing is checked twice."""

    current: set  # Still leads to an issue.
    scheduled: set  # The same for a question that is added later.
    again: set  # Waits for another approval.


def _approvals(admin_rows):
    return _Approvals(
        {
            row["id"]
            for row in admin_rows
            if row["state"] == "APPROVED" and row.get("publication_day") is not None
        },
        {row["id"] for row in admin_rows if "question_scheduled_for" in row},
        {row["id"] for row in admin_rows if "reapproval" in row},
    )


def overtaken(saved, issued, listing):
    """Whether an issue took something after these articles were read.

    Both are saved together, so an article can only be behind if it was read first. One that was
    withdrawn since its publication is no longer approved, and never counts as behind.
    """
    listed_by_id = {item["id"]: item for item in listing}
    published = issued["ids"] | listed_by_id.keys()
    for row in saved:
        if row.get("state") == "APPROVED" and row["sk"] in published:
            return True
        if attachment := approved_attachment(row):
            if attachment["activated_revision"] is None and (
                row["sk"] in issued["question_updates"]
                or (
                    not row.get("with_question")
                    and bool(listed_by_id.get(row["sk"], {}).get("question"))
                )
            ):
                return True
    return False


def _day_review_metrics(rows, pending_ids, measured, approvals=None):
    if not measured:
        return dict(pending=None, reviewed=None, reviewed_edited=None)
    reviewed = reviewed_edited = 0
    for row in rows:
        if _is_reviewed(row):
            reviewed += 1
            reviewed_edited += int(_has_edit(row))
    candidates = {
        row["sk"]
        for row in rows
        if row.get("state") == "READY" and not row.get("expired") and "archived_at" not in row
    }
    # Without an authorized list we cannot tell which READY rows are still actionable.
    pending = (None if candidates else 0) if pending_ids is None else len(candidates & pending_ids)
    if approvals:
        pending += sum(row["sk"] in approvals.again for row in rows)
    return dict(pending=pending, reviewed=reviewed, reviewed_edited=reviewed_edited)


def _log_dt(value):
    if type(value) is int:
        return moment(value)
    if type(value) is not str:
        return None
    try:
        dt = utc(datetime.fromisoformat(value)).astimezone(JST)
    except ValueError, OverflowError:
        return None
    return dt if dt > EPOCH else None


def _updated_at(night, issue, monitor, rows):
    stamps = []
    for value in (
        night.get("finished"),
        issue.get("at") if isinstance(issue, dict) else None,
        monitor.get("at"),
    ):
        if (dt := moment(value)) is not None:
            stamps.append(dt)
    for row in rows:
        for key in ("ready_at", "approved_at", "hidden_at"):
            if (dt := moment(row.get(key))) is not None:
                stamps.append(dt)
        for entry in _logs(row):
            if isinstance(entry, dict) and (dt := _log_dt(entry.get("at"))) is not None:
                stamps.append(dt)
    return max(stamps).isoformat() if stamps else None


def _question_approved(row, approvals):
    if row["with_question"]:
        return True
    if not (attachment := approved_attachment(row)):
        return False
    return (
        approvals is None
        or attachment["activated_revision"] is not None
        or row["sk"] in approvals.scheduled
    )


def _summary(rows, approvals=None):
    """What was published stays counted. With `approvals`, any other approval must still hold."""
    approved = approved_questions = questions = edited = 0
    for row in rows:
        accepted = row["state"] == "PUBLISHED" or (
            row["state"] == "APPROVED" and (approvals is None or row["sk"] in approvals.current)
        )
        quiz = bool(row["item"].get("question"))
        approved += int(accepted)
        questions += int(quiz)
        approved_questions += int(accepted and quiz and _question_approved(row, approvals))
        edited += int(_has_edit(row))
    return dict(
        drafts=len(rows),
        approved=approved,
        questions=questions,
        approved_questions=approved_questions,
        edited=edited,
    )


def _rounds(drafts, scores):
    """Pair labels for the same issue and grant without linking approval capabilities."""
    remaining = {row["sk"]: row for row in scores}
    for row in drafts:
        if (
            "auto_repair" in row
            and any(
                (log["judge"], log["human"]) in _OUTCOMES for log in row.get("operator_log", ())
            )
            and (first := remaining.pop(first_draft_id(row["sk"]), None))
        ):
            yield dict(row, operator_log=[*first.get("operator_log", ()), *row["operator_log"]])
        else:
            yield row
    yield from remaining.values()


def _measure(rows, quality):
    """One decision per paper and draft round, but time every recorded action."""
    durations = []
    for row in rows:
        labels = {}
        for log in row.get("operator_log", ()):
            seconds = log.get("seconds")
            if type(seconds) is int and seconds >= 0:
                durations.append(seconds)
            if log["action"] in _EDITS:
                quality["edits"] += 1
                quality["field_counts"].update(_FIELDS.intersection(log["fields"]))
            outcome = _OUTCOMES.get((log["judge"], log["human"]))
            if outcome:
                # Logs append in committed version order. A later abstention is not a label.
                labels[log["round"]] = outcome, log.get("profile")
        if 0 in labels and len(labels) > 1:
            # Compare the same paper once, using the most recent assessed rewrite.
            pair = quality["paired"]
            first = labels[0][0] in ("tp", "fn")
            last = labels[max(labels)][0] in ("tp", "fn")
            pair["count"] += 1
            pair["fixed"] += int(first and not last)
            pair["introduced"] += int(last and not first)
            pair["persistent"] += int(first and last)
        for revision, (outcome, profile) in labels.items():
            if isinstance(profile, str) and profile:
                matrix = quality["profiles"].setdefault(
                    profile, dict.fromkeys(_OUTCOMES.values(), 0)
                )
                matrix[outcome] += 1
            quality["before" if revision == 0 else "after"][outcome] += 1
            quality[outcome] += 1
    quality["measured"] += len(durations)
    quality["seconds"] += sum(durations)
    return sum(durations) if durations else None


def settled_amount(attempt):
    actual = attempt.get("actual_micro_usd")
    if (
        attempt.get("simulated")
        or attempt.get("status") != "SETTLED"
        or type(actual) is not int
        or actual < 0
    ):
        return None
    return actual


def _cost(attempts, night, eligible):
    """Delivery-day spend, including previous-evening calls and charged failures."""
    if not night:
        return None
    total = None
    for attempt in attempts:
        actual = settled_amount(attempt)
        if actual is None:
            return None
        total = (total or 0) + actual
    if total is None and night.get("state") == "DONE" and eligible == 0:
        return 0
    return total


def attach_visibility(data, listing):
    """Use the authorized reader listing only. Never expose article data in analytics."""
    visible = Counter(item["date"] for item in listing)
    features = Counter(item["date"] for item in listing if item.get("private_feature"))
    data["visible_total"] = sum(visible.values())
    for day in data["days"]:
        key = day["day"]
        # An unclear issue is still one. Only the number it had in the morning is unknown.
        issued = day["published"] is not None or day["publication_integrity"] is not None
        day["visible"] = visible[key] if key in visible or issued else None
        day["features"] = features[key]


def _rejected_by(entry, cutoff):
    if entry.get("action") != "reject":
        return False
    at = entry.get("at")
    if isinstance(at, str):
        try:
            at = millis(datetime.fromisoformat(at))
        except ValueError, OverflowError:
            return False
    return type(at) is type(cutoff) is int and 0 < at <= cutoff


def zero_reason(night, issue, drafts=()):
    """Explain a frozen morning result without exposing operator notes or model output."""
    if not issue or issue_entries(issue) != []:
        return None
    pending, cutoff = issue.get("pending"), issue.get("cutoff")
    if type(pending) is int and pending > 0:
        return f"締切までに承認が完了しなかった原稿が{pending}件ありました（照合・修正中を含む）。"
    if issue.get("stale"):
        return "記事の鮮度または対応期限の条件を満たしませんでした。"
    if issue.get("partial") or night.get("state") != "DONE":
        return "収集・選定処理に未完了または未確認の工程があります。"
    if night.get("received") == 0:
        return "収集後に選定へ進める素材が0件でした。追加情報源の検出数とは異なります。"
    if night.get("skipped") == night.get("received") and night.get("received"):
        return "収集分はすべて除外対象でした。"
    if drafts and all(
        any(_rejected_by(a, cutoff) for a in row.get("operator_log", ())) for row in drafts
    ):
        return "確認原稿はすべて締切までに却下されました。"
    if night.get("held"):
        return "選定・生成・照合で保留があり、掲載可能な原稿が残りませんでした。"
    if night.get("related") == 0:
        return "講義との関連条件を満たす候補がありませんでした。"
    return "掲載条件を満たす承認済み原稿がありませんでした。"


def monitor_note(reason, night):
    """Show only known diagnostic categories, never arbitrary captured text."""
    if reason == "PARTIAL":
        if night.get("reason") == "DISCOVERY_PARTIAL":
            return "一部の情報源からの取得が完了しませんでした。"
        if night.get("state") == "PARTIAL":
            return "選定・原稿作成の一部が完了しませんでした。"
        return "掲載時点で原稿準備の完了を確認できませんでした。"
    return {
        "MONITOR_LATE": "予定時刻に監視を実行できませんでした。",
        "MISSING_ISSUE": "朝の掲載記録が見つかりませんでした。",
        "WEB_LATE": "期限までにWebの掲載確認が終わりませんでした。",
        "WEB_UNREACHABLE": "監視時にWebに接続できませんでした。",
        "WEB_UNCONFIRMED": "Webへの掲載を確認できませんでした。",
        "ISSUE_CHANGED": "掲載内容が確認中に変わりました。",
        "INDEX_MISMATCH": "記事一覧が掲載記録と一致しませんでした。",
        "SEARCH_MISMATCH": "検索結果が掲載記録と一致しませんでした。",
        "DETAIL_MISMATCH": "記事の詳細が掲載記録と一致しませんでした。",
        "READER_MISMATCH": "読者画面が掲載記録と一致しませんでした。",
    }.get(reason, "監視の詳しい理由は記録から確認できません。")


def insights(
    store: Store,
    now: datetime,
    grant: str,
    *,
    first_day: date | None = None,
    admin_rows=None,
    saved=None,
) -> dict:
    """Attribute drafts to their scheduled issue and published counts to the actual issue."""
    local = utc(now).astimezone(JST)
    last = early.issue_date(local, store.settings.purpose)
    # Only the shared manual run has a known start. Keep later gaps visible for monitoring.
    window = (last - timedelta(days=i) for i in range(6, -1, -1))
    dates = [day.isoformat() for day in window if first_day is None or day >= first_day]

    return aggregate(store, dates, grant, admin_rows=admin_rows, saved=saved)


def search_counts(attempts, day):
    """Read only counters from scheduled searches. No inference for missing history."""
    result = {}
    for attempt in attempts:
        if attempt.get("pk") != "PROBE#" + day:
            continue
        key = attempt.get("sk")
        if key not in ("TRY#WEB#ja", "TRY#WEB#en") or attempt.get("stage") != "web_search":
            continue
        details = attempt.get("diagnostics")
        calls = details.get("tool_calls") if isinstance(details, dict) else None
        if type(calls) is not int or calls < 0:
            continue
        row = dict(reported=calls)
        actions = details.get("actions")
        if isinstance(actions, dict) and all(isinstance(v, dict) for v in actions.values()):
            values = [n for bucket in actions.values() for n in bucket.values()]
            if all(type(n) is int and n > 0 for n in values) and sum(values) == calls:
                row["completed"] = sum(bucket.get("completed", 0) for bucket in actions.values())
        requested, cap = attempt.get("requested_actions"), attempt.get("action_cap")
        if type(requested) is int and type(cap) is int and 0 < requested <= cap:
            row.update(requested=requested, cap=cap)
        result[key[-2:]] = row
    return result


def aggregate(store, dates, grant, *, detail=None, admin_rows=None, saved=None):
    """Use the same labels and issue counts in both views. No client-selected dates.

    `saved` are the articles that `admin_rows` was made from, if the ledger has a target. Then
    `issued` names what the issues had taken, for the caller to compare and remove.
    """

    def dated(pk):
        return {r["sk"]: r for r in store.query(pk, "") if r["sk"] in dates}

    def granted(rows):
        return {day: r for day, r in rows.items() if r.get("grant") == grant}

    nights, every_issue = granted(dated("NIGHT")), dated("ISSUE")
    issues = granted(every_issue)
    unnamed = {}
    if not detail:  # There, a number would stand without its publication_integrity.
        # Only the night of the same day can tell whose issue it is once it names no grant.
        # Its number and its integrity are shown then, and nothing else of it.
        unnamed = {
            day: r for day, r in every_issue.items() if day in nights and not named(r.get("grant"))
        }
    # MONITOR has no grant of its own. Join only to a run or issue in this grant.
    monitors = {
        r["sk"]: r for r in store.query("MONITOR", "") if r["sk"] in nights or r["sk"] in issues
    }

    had_article = set()

    def by_due(pk, rows=None):
        result = defaultdict(list)
        for row in store.query(pk, "") if rows is None else rows:
            # Not by the due day. An article may be published on the day after it.
            if pk == "NEWS" and (listed := published_day(row, grant)) in dates:
                had_article.add(listed)
            known = pk != "NEWS" or named(row.get("state"))
            if known and row.get("grant") == grant and row.get("due") in dates:
                result[row["due"]].append(row)
        return result

    # Held first drafts can be scored but never approved. Keep both populations distinct.
    drafts, scores = by_due("NEWS", saved), by_due("QA_SCORE")
    pending_ids = _pending_ids(admin_rows) if not detail else None
    approvals = None if saved is None else _approvals(admin_rows)

    zeros = dict.fromkeys(_OUTCOMES.values(), 0)
    quality = dict(
        **zeros,
        before=zeros.copy(),
        after=zeros.copy(),
        profiles={},
        paired=dict(count=0, fixed=0, introduced=0, persistent=0),
        measured=0,
        seconds=0,
        edits=0,
        field_counts=Counter(),
    )
    days = []
    for day in dates:
        night, issue = nights.get(day, {}), issues.get(day)
        counted = issue or unnamed.get(day)
        # Only a day without any saved issue of its own turns an orphaned article into UNKNOWN.
        entries, metrics = read_issue(
            counted or {}, day in had_article and (bool(counted) or day not in every_issue)
        )
        received = night.get("received")
        skipped = night.get("skipped")
        eligible = received - skipped if type(received) is int and type(skipped) is int else None
        measured = bool(drafts[day]) or night.get("state") in ("DONE", "PARTIAL")
        summary = _summary(drafts[day], approvals)
        if not measured:
            summary = dict.fromkeys(summary)
        monitor = monitors.get(day, {})
        attempts = list(store.query("PROBE#" + day, "TRY#")) if night else []
        previous = {k: quality[k] for k in zeros}
        daily = dict(
            day=day,
            state=night.get("state"),
            received=received,
            eligible=eligible,
            related=night.get("related"),
            held=night.get("held"),
            published=None if entries is None else len(entries),
            monitor=monitor.get("state"),
            cost=_cost(attempts, night, eligible),
            seconds=_measure(_rounds(drafts[day], scores[day]), quality),
            **summary,
        )
        if not detail:
            daily["state"] = _allow(daily["state"], _STATES)
            daily["monitor"] = _allow(daily["monitor"], _MONITORS)
            daily.update(_day_review_metrics(drafts[day], pending_ids, measured, approvals))
            daily["updated_at"] = _updated_at(night, issue, monitor, drafts[day])
            daily.update(metrics)
            daily["source_outcomes"] = source_outcomes.display(night)
            # Keep the frozen initial funnel and historical totals intact.
            replay = [row for row in drafts[day] if early.is_fact_replay(row)]
            if replay:
                # One damaged id leaves the number unknown. The other articles are shown.
                published = {key for key, _ in entries} if issue and entries is not None else None
                daily["fact_replay"] = dict(
                    drafts=len(replay),
                    approved=_summary(replay, approvals)["approved"],
                    published=sum(row["sk"] in published for row in replay)
                    if published is not None
                    else None,
                )
            if daily["monitor"] == "CHECK_REQUIRED":
                daily["monitor_note"] = monitor_note(monitor.get("reason"), night)
            if stages := pipeline.measured(night):
                daily["pipeline"] = stages
                if stages["generation_hold"]:
                    label = pipeline.generation_text(
                        night.get("generation_counts"), stages["generation_hold"]
                    )
                    if label:
                        daily["generation_summary"] = label
                if stages["check_error"]:
                    label = pipeline.check_error_text(
                        night.get("check_error_counts"), stages["check_error"]
                    )
                    if label:
                        daily["check_error_summary"] = label
                if stages["validation_hold"]:
                    label = pipeline.validation_text(
                        night.get("validation_counts"), stages["validation_hold"]
                    )
                    if label:
                        daily["validation_summary"] = label
            discovery = night.get("discovery_progress")
            if night.get("funnel") or discovery:
                daily["funnel"] = funnel.counts(night)
            if isinstance(discovery, dict) and discovery.get("day") == day:
                # Only the original merged counts, never a board or free-text reason.
                daily["discovery"] = {
                    k: v if type(v := discovery.get(k)) is int and v >= 0 else None
                    for k in ("merged", "fresh", "evidence", "drafted")
                }
                reasons = discovery.get("reasons")
                if isinstance(reasons, dict):
                    stops = {
                        k: n for k in _DISCOVERY_STOPS if type(n := reasons.get(k)) is int and n > 0
                    }
                    if stops:
                        daily["discovery_stops"] = stops
            dated = night.get("durability_dated_count")
            total = night.get("route_outcomes", {}).get("durability", {}).get("count")
            if type(dated) is int and type(total) is int and 0 <= dated <= total:
                daily["durability_dated_count"] = dated
        sound = not detail and daily["publication_integrity"] in (None, "OK")
        if sound and (reason := zero_reason(night, issue, drafts[day])):
            daily["zero_reason"] = reason
        if night.get("route_outcomes"):
            daily["route_outcomes"] = night["route_outcomes"]
            if not detail and "web_search" in night["route_outcomes"]:
                if counts := search_counts(attempts, day):
                    daily["search_counts"] = counts
        if night.get("state") == "WAITING" and night.get("reason") == "AWAITING_PRIMARY":
            daily["awaiting_primary"] = True
        if detail:
            daily.update({k: quality[k] - previous[k] for k in zeros})
            detail(daily, night, issue, monitor, attempts)
        days.append(daily)
    quality["field_counts"] = dict(sorted(quality["field_counts"].items()))
    result = dict(days=days, quality=quality)
    if saved is not None:
        result["issued"] = {
            k: {
                key
                for issue in issues.values()
                if isinstance(issue.get(k), list)
                for key in issue[k]
                if type(key) is str
            }
            for k in ("ids", "question_updates")
        }
    return result
