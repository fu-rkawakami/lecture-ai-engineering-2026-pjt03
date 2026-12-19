"""開発用の照合試験（2026年12月15日）の保存記録をオフラインで検査し、集計だけを表示する。"""

import argparse
import json
from pathlib import Path

from compare_judge import cases, fixed_reply, score, summarize

from pjt03.adapters import models
from pjt03.common.config import digest, encoded
from pjt03.editorial.selection import ROOT
from pjt03.evaluation import flag, integer, require
from pjt03.evaluation.__main__ import reject, unique
from pjt03.run_control.costs import ROUTES, Route

# This offline report must reproduce the 15 December wire bytes and prices.
ROUTE = Route("openai", "gpt-6.2-sol", "medium", 2000, 10000)
RESERVATION = 49_000
LIMIT = 1_000_000
# Canonical JSON independently reproduced from scripts/compare_judge.py at eb500fe.
BASELINE = "d8c1923fb0ee6903a37f845cba6de41cdc137be0aecb06a408e129bf81f9c275"


def request_set():
    """Rebuild exactly the 20 wire bodies. No key, network operation or reference label."""
    identities = []
    for case in cases():
        instruction, data = case.request()
        _, current = models._http_request(ROUTES["check"], instruction, data.decode(), 3800, "")
        obj = json.loads(current)
        obj.update(model=ROUTE.model, reasoning={"effort": ROUTE.effort})
        body = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        identities.append((case.id, digest(body)))
    return digest(encoded(identities))


def read(path):
    file = path.resolve(strict=True)
    require(file.is_file() and not file.is_relative_to(ROOT))
    return json.loads(file.read_bytes(), object_pairs_hook=unique, parse_constant=reject)


def check_fixed(before, after):
    """The two archives have no rows. Only the current rules can be replayed here."""
    replay = summarize([score(c, fixed_reply(c)) for c in cases()])
    current = dict(verdict_source="fixed_all_pass", model_calls=0, **replay)
    require(encoded(after) == encoded(current))

    require(digest(encoded(before)) == BASELINE)


def check_live(record):
    rows, usage = record["rows"], record["usage"]
    require(type(rows) is list and type(usage) is list and len(rows) == len(usage) == 20)
    require(record["request_set_sha256"] == request_set())
    for row in rows:
        require(
            row.keys()
            == {
                "id",
                "type",
                "has_error",
                "judge_held",
                "judge_flagged_field",
                "held",
                "review_prompt",
                "reason",
            }
        )
        require(not flag(row["judge_flagged_field"]) or row["judge_held"])
        flag(row["review_prompt"])
        if row["judge_held"]:
            require(row["reason"] in ("CONTRADICTION", "EVIDENCE_REQUIRED"))
        else:
            require(not row["held"] and row["reason"] is None)

    # summarize checks unique IDs, labels and the hold/prompt exclusions.
    summary = summarize(rows)
    # Only the documented December run belongs in this dated report. A
    # self-consistent different run must not be presented as that measurement.
    require(summary["hold_reasons"] == {"CONTRADICTION": 8, "EVIDENCE_REQUIRED": 2})
    require(summary["judge_flagged_error_sentence"] == 10 and not summary["controls"]["prompted"])
    require({item["id"] for item in usage} == {row["id"] for row in rows})
    total = 0
    for item in usage:
        require(item.keys() == {"id", "inputs", "outputs", "thinking", "micro_usd"})
        inputs = integer(item["inputs"], 1)
        outputs = integer(item["outputs"], 1)
        require(integer(item["thinking"]) < outputs)
        amount = ROUTE.micros(inputs, outputs)
        require(integer(item["micro_usd"]) == amount <= RESERVATION)
        total += amount
    tokens = {key: sum(u[key] for u in usage) for key in ("inputs", "outputs", "thinking")}
    require(tokens == dict(inputs=17754, outputs=9965, thinking=1093))
    require(total == 135_158 and total <= LIMIT)

    # Compare canonical JSON to reject unexpected fields and bool/int substitutions.
    expected = dict(
        mode="development_only",
        verdict_source=ROUTE.provider,
        model=ROUTE.model,
        effort=ROUTE.effort,
        status="COMPLETE",
        model_calls=len(rows),
        invalid=[],
        reserved_per_call_micro_usd=RESERVATION,
        limit_micro_usd=LIMIT,
        known_micro_usd=total,
        unresolved_micro_usd=0,
        rows=rows,
        usage=usage,
        request_set_sha256=record["request_set_sha256"],
        summary=summary,
    )
    require(encoded(record) == encoded(expected))
    return summary, tokens


def report(before, after, live):
    check_fixed(before, after)
    measured, tokens = check_live(live)
    trials = [("固定・修正前", before), ("固定・修正後", after), ("実測", measured)]
    lines = [
        "# 照合AIと機械検査の開発用比較（2026年12月15日）",
        "",
        "架空の事例から作った誤り10件と正しい対照10件。数値・単位・実施主体・比較条件・因果関係の"
        "各種類で要約と解説を変えた。調整に使った例を含み、正式評価（N02）には使わない。",
        "",
        "固定応答では照合AIが全件を通すと仮定した。修正前は旧版（eb500fe）の再実行で確認した集計、修正後は保存集計と"
        "現行コードの再計算を照合した。実測は同じ20例の送信内容のハッシュを再計算し、保存済みの判定と使用量を再集計した。この日の実測では機械検査だけによる追加保留はなかった。",
        "",
        "## 原稿単位の保留",
        "",
        "| 条件 | 判定段階 | 誤りを保留 | 見逃し | 対照を誤保留 |",
        "| --- | --- | ---: | ---: | ---: |",
    ]
    for name, trial in trials:
        for key, label in (("judge", "AI単独"), ("automatic", "AI＋機械検査")):
            counts = trial[key]
            lines.append(
                f"| {name} | {label} | {counts['detected']['n']}/10 | "
                f"{counts['missed']}/10 | {counts['false_hold']['n']}/10 |"
            )
    lines += [
        "",
        "## 自動保留されなかった原稿への要注意表示",
        "",
        "分母は誤り・対照それぞれの全10件。表示は運営への確認依頼で、自動検出には含めない。",
        "",
        "| 条件 | 誤りに表示 | 保留も表示もない誤り | 対照に表示 |",
        "| --- | ---: | ---: | ---: |",
    ]
    for name, trial in trials:
        errors = trial["errors"].values()
        lines.append(
            f"| {name} | {sum(e['prompted'] for e in errors)}/10 | "
            f"{sum(e['neither'] for e in errors)}/10 | {trial['controls']['prompted']}/10 |"
        )
    lines += [
        "",
        "**人手確認後の見逃し・誤保留・確認時間は未測定。** "
        "固定応答での差は表示規則の変更による。実測から実論文での精度や改善幅は推定できない。",
        "",
        "## 実測の内訳と費用",
        "",
        f"照合AIが誤りのある文を指摘したのは{measured['judge_flagged_error_sentence']}/10件。"
        f"原稿の保留理由は矛盾{measured['hold_reasons']['CONTRADICTION']}件、"
        f"根拠不足{measured['hold_reasons']['EVIDENCE_REQUIRED']}件。",
        "",
        f"{ROUTE.model}（{ROUTE.effort}）を当時20回使用。入力{tokens['inputs']:,}、"
        f"出力{tokens['outputs']:,}トークン（うち推論{tokens['thinking']:,}）。"
        f"設定単価での推定費用は{live['known_micro_usd'] / 1_000_000:.6f}米ドル。"
        "AWS利用料は含まず、請求明細とは未照合。固定応答と今回の再集計ではモデル呼び出し0回。",
    ]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, exit_on_error=False)
    for option in ("--before", "--after", "--live"):
        parser.add_argument(option, type=Path, required=True)
    try:
        args = parser.parse_args()
        markdown = report(read(args.before), read(args.after), read(args.live))
    except Exception:
        raise SystemExit("JUDGE_REPORT_FAILED") from None
    print(markdown)


if __name__ == "__main__":
    main()
