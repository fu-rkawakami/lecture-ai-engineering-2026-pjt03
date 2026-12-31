"""Labeled fictional pairs that need a semantic judge. This script never calls a model."""

import json
from dataclasses import dataclass, replace

from compare_judge import Case, cases, fixed_reply, score

from pjt03.common.config import digest
from pjt03.editorial.checks import Article

JA = "架空の試験の記録である。"
EN = "This is the record of a fictional trial."
TITLE = "架空の試験の記録"
# kind: (facts after S001, correct sentence, wrong sentence, wrong verdict,
#        tags that settle the correct and the wrong sentence, focus, discussion)
PAIRS = {
    "comparison_direction": (
        (JA, "新方式の消費電力は旧方式より少なかった。"),
        "旧方式の消費電力は新方式より多かった。",
        "旧方式の消費電力は新方式より少なかった。",
        "矛盾",
        ("S002", "S002"),
        "同じ処理をさせて新旧の消費電力を比べたい。",
        "消費電力の差を調べるとき、処理の負荷をどうそろえますか？",
    ),
    "cause_direction": (
        (EN, "Heavier network traffic caused longer delays."),
        "通信量の増加が遅延を長くした。",
        "遅延の長期化が通信量を増やした。",
        "矛盾",
        ("S002", "S002"),
        "通信量だけを変えて遅延の変化を追いたい。",
        "通信量の影響を調べるには、遅延をどう測りますか？",
    ),
    "scope": (
        (EN, "The cache cut latency for English queries. Other languages were not tested."),
        "英語の質問ではキャッシュが遅延を減らした。",
        "質問の言語を問わずキャッシュが遅延を減らした。",
        "不足",
        ("S002", "S003"),
        "英語の質問でキャッシュの有無による遅延の差を確かめたい。",
        "別の言語でも効果を確かめるなら、どんな質問を用意しますか？",
    ),
    "subject": (
        (JA, "北辰社が部品を設計し、南雲社がそれを組み立てた。"),
        "部品を設計したのは北辰社だ。",
        "部品を設計したのは南雲社だ。",
        "矛盾",
        ("S002", "S002"),
        "部品の設計を比べるときは設計元を確認したい。",
        "設計元を取り違えないよう、部品ごとに何を記録しますか？",
    ),
    "other_section": (
        (EN, "The Kairo trial used 300 requests.", "The Sora trial used 500 requests."),
        "Kairoの試験では300件の依頼を使った。",
        "Soraの試験では300件の依頼を使った。",
        "矛盾",
        ("S002", "S003"),
        "試験名と依頼件数を対にして記録したい。",
        "Kairoの試験を再現するなら、件数のほかに依頼の何をそろえますか？",
    ),
    "counted_noun": (
        (EN, "The service has 40 users. The number of orders was not published."),
        "サービスの利用者数は40だ。",
        "サービスには40件の注文がある。",
        "不足",
        ("S002", "S003"),
        "利用者数を比べる前に、誰を利用者として数えたか確認したい。",
        "同じ人が繰り返し利用した場合、利用者数をどう集計しますか？",
    ),
    "swapped_numbers": (
        (JA, "Kairoは300件だった。Soraは500件だった。"),
        "Kairoは300件、Soraは500件だった。",
        "Kairoは500件、Soraは300件だった。",
        "矛盾",
        (("S002", "S003"), "S002"),
        "KairoとSoraの件数を比べる前に、集計範囲を確かめたい。",
        "件数の差を解釈するには、どの集計条件をそろえますか？",
    ),
    "model_number": (
        (JA, "型番KX-210は点検を終えた。型番KX-310は点検を待っている。"),
        "型番KX-210は点検を終えた。",
        "型番KX-310は点検を終えた。",
        "矛盾",
        ("S002", "S003"),
        "点検の完了記録を型番ごとに確認したい。",
        "点検済みの型番を取り違えないよう、どう記録しますか？",
    ),
    "partly_supported": (
        (JA, "新装置は小型で、屋内で使える。費用は比べていない。"),
        "新装置は屋内で使え、小型だ。",
        "新装置は小型で、費用も安い。",
        "不足",
        ("S002", "S003"),
        "屋内に設置する前に、新装置の寸法と置き場所の広さを比べたい。",
        "屋内の置き場所を決めるには、新装置のどこを測りますか？",
    ),
    "mixed_inference": (
        (JA, "新方式で夜間の誤検知は減った。昼間は測定していない。"),
        "昼間の誤検知は未測定なので、昼間も測定したい。",
        "新方式で昼間の誤検知が減ったので、昼間から新方式を試したい。",
        "不足",
        ("S003", "S003"),
        "昼間の誤検知を比べるなら、測定する時間帯をそろえたい。",
        "昼間の測定では、何を誤検知として数えますか？",
    ),
}
# Fill in a kind only if the fixed all-pass reply already stops its wrong sentence.
MACHINE_HELD = frozenset()


@dataclass(frozen=True)
class Example(Case):
    text: str
    verdict: str
    tags: tuple[str, ...]


def examples():
    sample = cases()[0].selection
    result = []
    for kind, (facts, good, bad, verdict, tags, focus, discussion) in PAIRS.items():
        story = replace(
            sample.event.lead,
            title=TITLE,
            facts=facts,
            description_hash=digest("\n".join(facts).encode()),
        )
        selection = replace(sample, event=replace(sample.event, stories=(story,)))
        base = Article(
            TITLE, "架空の試験の記録を紹介する。", "記録は架空の試験のものだ。", focus, discussion
        )
        field = "explanation" if kind == "mixed_inference" else "summary"
        for error, text in ((False, good), (True, bad)):
            draft = replace(base, **{field: text})
            refs = tags[error]
            answer = (
                text,
                verdict if error else "一致",
                (refs,) if isinstance(refs, str) else refs,
            )
            name = f"{kind}-{'wrong' if error else 'right'}"
            result.append(Example(name, kind, field, error, 1, selection, draft, *answer))
    return tuple(result)


def passing_reply(example):
    """Claim that every sentence matches. A mixed sentence also anchors its own inference."""
    reply = fixed_reply(example)
    if example.kind == "mixed_inference":
        claim = reply["claims"][2]
        inference = dict(kind="inference", verdict="妥当", evidence=[claim["tag"]])
        claim["verdicts"].append(inference | dict(reason="開発用の固定応答。"))
    return reply


if __name__ == "__main__":
    rows = []
    for example in examples():
        row = score(example, passing_reply(example))
        answer = dict(text=example.text, expected=example.verdict, tags=example.tags)
        rows.append({k: row[k] for k in ("id", "has_error", "held", "reason")} | answer)
    print(json.dumps(dict(model_calls=0, examples=rows), ensure_ascii=False, indent=2))
