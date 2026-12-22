"""Fixed columns only. Markdown never embeds drafts, event IDs or free-form review notes."""

import csv
from io import StringIO

from pjt03.daily.pipeline import check_error_text, generation_text, validation_text
from pjt03.daily.route_outcomes import recorded_outcome

COLUMNS = dict(
    day="配信日",
    status="総合",
    state="夜間処理",
    started_at="最終RSS試行開始_JST",
    fetches="RSS試行数",
    received="収集",
    eligible="選定対象",
    related="関連",
    drafts="確認原稿",
    held="保留",
    excluded="AI対象外",
    deferred="原稿上限見送り",
    inspect_targets="除外点検対象",
    inspect_checked="除外点検済み",
    inspect_mistaken="誤除外",
    inspect_seconds="除外点検秒数",
    approved="現在承認",
    published="朝の掲載",
    questions="設問",
    approved_questions="承認設問",
    edited="修正原稿",
    seconds="確認秒数",
    published_at="掲載枠確定_JST",
    checked_at="Web確認成功_JST",
    attempts="Web確認回数",
    monitor="監視",
    reason="理由コード",
    cost="推定費用_マイクロ米ドル",
    pending="未精算予約数",
    tp="AI保留_人誤りあり",
    fp="AI保留_人誤りなし",
    fn="AI通過_人誤りあり",
    tn="AI通過_人誤りなし",
)
STATUS = dict(
    PENDING="判定前", MISSING="欠測", CHECK_REQUIRED="要確認", OK="正常", RECOVERED="再確認で復旧"
)


def show(x):
    return "—" if x is None else str(x)


def rate(n, d):
    return f"{n}/{d}（{100 * n / d:.1f}%）" if d else "未測定"


def usd(micros):
    return "—" if micros is None else f"{micros / 1_000_000:.6f}"


def model_table(days) -> list[str]:
    totals: dict[str, list[int]] = {}
    for day in days:
        for model_id, stats in (day.get("models") or {}).items():
            acc = totals.setdefault(model_id, [0, 0, 0])
            acc[0] += int(stats.get("calls", 0))
            acc[1] += int(stats.get("spent", 0))
            acc[2] += int(stats.get("pending", 0))

    lines = [
        "| モデル（思考レベル） | 予約件数 | 精算分の推定費用 (USD) | 未精算の予約数 |",
        "| --- | ---: | ---: | ---: |",
    ]
    if not totals:
        lines.append("| 記録なし | — | — | — |")
        return lines

    for model_id, (calls, spent, pending) in sorted(
        totals.items(), key=lambda x: (-x[1][1], -x[1][0], x[0])
    ):
        sign = "-" if spent < 0 else ""
        usd, micros = divmod(abs(spent), 1_000_000)
        lines.append(f"| {model_id} | {calls:,} | {sign}${usd:,}.{micros:06d} | {pending:,} |")
    return lines


ROUTES = {
    "durability": "The Durability Curve",
    "hf_hub": "Hugging Face Hub",
    "web_search": "Web検索",
}
STAGES = {
    "generation_hold": "生成保留",
    "judge_hold": "照合AI保留",
    "validation_hold": "機械検査保留",
    "check_error": "照合未完了",
    "passed": "照合通過",
}


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _breakdown(day):
    """Same projection for both exports, with no URLs, drafts or free text."""
    fields = {"arXiv件数": _count(day.get("rss_count"))}
    cells = [day["day"], show(fields["arXiv件数"])]
    outcomes = day.get("route_outcomes")
    for key, title in ROUTES.items():
        row = (
            recorded_outcome(outcomes[key])
            if isinstance(outcomes, dict) and key in outcomes
            else {}
        )
        status, count, reason = row.get("status"), row.get("count"), row.get("reason")
        fields.update({title + "状態": status, title + "件数": count, title + "理由": reason})
        cells.append(
            " ".join(str(v) for v in [status, count, reason] if v not in (None, "")) or "—"
        )
    for key, title in STAGES.items():
        fields[title] = _count(day["pipeline"].get(key))
        cells.append(show(fields[title]))
    fields["生成保留の主な理由"] = generation_text(day.get("generation_counts"), fields["生成保留"])
    cells.append(show(fields["生成保留の主な理由"]))
    fields["機械検査の主な理由"] = validation_text(
        day.get("validation_counts"), fields["機械検査保留"]
    )
    cells.append(show(fields["機械検査の主な理由"]))
    fields["照合未完了の主な理由"] = check_error_text(
        day.get("check_error_counts"), fields["照合未完了"]
    )
    cells.append(show(fields["照合未完了の主な理由"]))
    return fields, "| " + " | ".join(cells) + " |"


def export_files(days, quality, as_of):
    stream = StringIO(newline="")
    writer = csv.writer(stream)
    breakdown = [_breakdown(d) for d in days]
    writer.writerow(["集計開始_JST", *COLUMNS.values(), *breakdown[0][0]])
    for d, (fields, _) in zip(days, breakdown, strict=True):
        values = []
        for key in COLUMNS:
            value = d[key]
            if key not in {
                "day",
                "status",
                "state",
                "started_at",
                "published_at",
                "checked_at",
                "monitor",
                "reason",
            }:
                value = _count(value)
            values.append(value)
        writer.writerow([as_of, *values, *fields.values()])

    due = [d for d in days if d["status"] != "PENDING"]
    ok = sum(d["status"] in ("OK", "RECOVERED") for d in due)
    missing = sum(d["status"] == "MISSING" for d in due)
    web = sum(d["checked_at"] is not None for d in due)
    published_days = sum(bool(d["published"]) for d in due)
    unknown_days = sum(d["published"] is None for d in due)
    costs = published = unit = None
    if due and all(d["cost"] is not None for d in due):
        costs = sum(d["cost"] for d in due)
    if due and all(d["published"] is not None for d in due):
        published = sum(d["published"] for d in due)
        if costs is not None and published:
            unit = costs / published
    lines = [
        "# AIE Journal　先行運転レポート",
        "",
        f"研究・製品ニュース　｜　2026年12月17日〜27日　｜　集計開始 {as_of}",
        "",
        "本人限定の開発記録。時刻は日本時間。2月の正式評価から除外する。",
        "",
        "## 監視期限を迎えた配信日の集計",
        "",
        f"期限到来{len(due)}日、うち欠測{missing}日。総合正常率は{rate(ok, len(due))}。"
        f"7時15分までにWeb表示を確認できた日は{rate(web, len(due))}、"
        f"朝に新着を1件以上掲載した記録がある日は{rate(published_days, len(due))}。"
        f"掲載件数が未確認の日は{unknown_days}日。",
        "",
        f"掲載は{show(published)}件、推定費用は{usd(costs)}米ドル、掲載1件あたり{usd(unit)}米ドル。",
        "",
        "## 全11配信日の記録",
        "",
        "| 配信日 | 状態 | 収集 | 選定対象 | 関連 | 原稿 | 保留 | 現在承認 | 朝の掲載 | 確認秒数 | 推定USD | 理由 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for d in days:
        values = [
            show(d[k])
            for k in (
                "received",
                "eligible",
                "related",
                "drafts",
                "held",
                "approved",
                "published",
                "seconds",
            )
        ]
        lines.append(
            "| "
            + " | ".join(
                [d["day"], STATUS[d["status"]], *values, usd(d["cost"]), d["reason"] or "—"]
            )
            + " |"
        )
    q = quality
    tp, fn, fp, tn = (q[k] for k in ("tp", "fn", "fp", "tn"))
    inspected = [d for d in days if d["inspect_checked"]]
    targets = sum(d["inspect_targets"] or 0 for d in days)
    mistakes = sum(d["inspect_mistaken"] for d in inspected)
    seconds = sum(d["inspect_seconds"] for d in inspected)
    pair = q["paired"]
    lines.extend(
        [
            "",
            "欠測も各割合の分母に含める。総合正常は原稿準備・掲載処理・Web照合・監視がそろった日で、再確認での復旧を含む。掲載0件でも正常な場合がある。"
            "「—」は未測定か未確定。未精算が残る日の費用と、その日を含む合計・単価は算出しない。",
            "",
            "## 配信日別の取得と照合",
            "",
            "arXivは前日のRSS保存件数。他の3経路は取得時点の状態と件数。重複や既出を含むため、上表の収集（編集に渡した候補）とは合計が一致しない。",
            "DONEは取得、EMPTYは0件、PARTIALは一部取得、HELDは保留、PENDINGは未確認。「—」は記録なし。照合は日次処理の最終判定で、掲載承認とは別に数える。",
            "機械検査の理由は原稿ごとに最終検査で最初に止まった理由を1件数える。内訳が確認できない日は「—」とする。",
            "",
            "| 配信日 | arXiv | "
            + " | ".join([*ROUTES.values(), *STAGES.values()])
            + " | 生成保留の主な理由 | 機械検査の主な理由 | 照合未完了の主な理由 |",
            "| --- | ---: | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- | --- |",
            *(line for _, line in breakdown),
            "",
            "## 集計時点までの全記録（判定前の日を含む）",
            "",
            f"除外点検は対象{targets}件中{len(inspected)}件を確認。"
            + (
                f"誤除外は{mistakes}件、点検時間は計{seconds}秒。"
                if inspected
                else "誤除外と点検時間は未測定。"
            ),
            "1日最大1件の優先抽出で、全件の誤除外率は推定しない。点検時間は原稿確認と別に集計する。",
            "",
            f"確認時間は保存した{q['measured']}操作で計{q['seconds']}秒。"
            if q["measured"]
            else "確認時間は未測定。",
            "",
            f"AIと人の一致率は{rate(tp + tn, tp + fn + fp + tn)}。誤り検出率は{rate(tp, tp + fn)}、"
            f"見逃し率は{rate(fn, tp + fn)}、誤保留率は{rate(fp, tn + fp)}。",
            "",
            f"同じ記事の初稿と最後に判定した修正版がそろった組は{pair['count']}件。"
            f"誤りの解消{pair['fixed']}件、残存{pair['persistent']}件、新規発生{pair['introduced']}件。",
            "",
            "本人がAIの判定を見て出典を確認した原稿が対象。承認だけでは正誤を判定しない。"
            "同じ内容の版は最後の有効判定を使い、設問だけの変更は別の原稿に数えない。",
            "",
            *model_table(days),
            "",
            "推論費用は配信日ごとに前夜の処理を含める。予約日の支出上限や請求明細とは別の推定値で、AWS利用料は含まない。",
        ]
    )
    return "\ufeff" + stream.getvalue(), "\n".join(lines) + "\n"
