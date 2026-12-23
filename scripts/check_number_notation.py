"""Offline diagnostic for numeric holds, never an alternative publication check."""

import re
from collections import Counter
from dataclasses import dataclass

from pjt03.editorial.checks import unmatched_facts


@dataclass(frozen=True)
class Pair:
    kind: str
    source: str
    faithful: str
    changed: str


# Each source is synthetic. Only the number, its sign, unit or role changes within a pair.
PAIRS = (
    Pair("range", "Score range: 0.40--0.62.", "範囲は0.40〜0.62。", "範囲は0.40〜0.63。"),
    Pair("range", "Accuracy range: 81--92%.", "精度は81〜92%。", "精度は81〜-92%。"),
    Pair("sign", "Difference: $-$0.34.", "差は-0.34。", "差は0.34。"),
    Pair("sign", "Difference: −0.31.", "差は-0.31。", "差は0.31。"),
    Pair("sign", "Difference: 0.26.", "差は0.26。", "差は−0.26。"),
    Pair("precision", "The score was 0.80.", "スコアは0.8。", "スコアは0.08。"),
    Pair(
        "count",
        "We examined 12,346 index entries.",
        "索引の項目は12,346件。",
        "索引の項目は12,347件。",
    ),
    Pair("count", "We checked 57 PDFs.", "PDFを57件調べた。", "PDFを75件調べた。"),
    Pair(
        "count",
        "We compared three retention policies.",
        "3つの保持方針を比較。",
        "4つの保持方針を比較。",
    ),
    Pair("count", "We ran eight cases.", "8件の事例を試した。", "9件の事例を試した。"),
    Pair("count", "We sent a single response.", "応答を1回返した。", "応答を2回返した。"),
    Pair("control", "Accuracy was 85%.", "精度は８５％。", "精度は８６％。"),
    Pair("control", "Latency was 35 milliseconds.", "遅延は35ミリ秒。", "遅延は35秒。"),
    Pair("control", "It rose by 7 percentage points.", "7ポイント上昇。", "7%上昇。"),
    Pair("control", "We processed 4,216 cases.", "4216件処理。", "4215件処理。"),
    Pair(
        "control",
        "We compared 3 methods and 5 datasets.",
        "3つの手法と5つのデータセットで比較。",
        "5つの手法と3つのデータセットで比較。",
    ),
)

# Test the sign / range hypothesis in isolation. Ambiguous dashes outside these
# fixtures (subtraction, identifiers, negative endpoints) still require review.
_DASH = re.compile(r"(?<=\d)--(?=\d)")
_MINUS = re.compile(r"(?:\$-\$|−)(?=\d)")


def probe(text):
    return _MINUS.sub("-", _DASH.sub("〜", text))


def measure(normalize=lambda s: s):
    counts = Counter()
    for p in PAIRS:
        source = normalize(p.source)
        counts[p.kind, "pairs"] += 1
        counts[p.kind, "false_hold"] += bool(unmatched_facts(normalize(p.faithful), source))
        counts[p.kind, "miss"] += not unmatched_facts(normalize(p.changed), source)
    return counts


if __name__ == "__main__":
    print("group pairs false_hold miss probe_false_hold probe_miss")
    original, trial = measure(), measure(probe)
    for kind in sorted({p.kind for p in PAIRS}):
        print(
            kind,
            original[kind, "pairs"],
            *(c[kind, key] for c in (original, trial) for key in ("false_hold", "miss")),
        )
