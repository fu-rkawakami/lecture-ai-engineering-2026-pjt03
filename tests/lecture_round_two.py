"""Second comparison on fictional inputs only. Keep the first set unchanged."""

from dataclasses import replace

from lecture_cases import CASES

from pjt03.common.config import Hold
from pjt03.editorial import mechanisms

ORIGINAL = {case.name: case for case in CASES}

# Independent evidence for method, constraints and examples. Never send scoring labels.
_DETAIL = {
    "paper-a": (
        "同じ重みを16ビットと8ビットで保存し、8ビットの方で重み本体の保存量が小さかった。",
        "層ごとに値の範囲を決め、変換後も各層の重みの個数と並び順を変えなかった。",
        "範囲を記録する表と読み込み時の作業領域は測定に含めていない。",
    ),
    "paper-b": (
        "重複例を除いた後は除く前より全体の正答率が低くなった。",
        "同じ出力に対する採点結果を保存し、評価例に付けた識別子で採点対象を切り替えた。",
        "学習文と同じ意味でも表現が違う言い換えは調査していない。",
    ),
    "release-a": (
        "従来は倉庫番号を検査せず、照会先へ渡していた。新しい検査はツールごとに設定する。",
        "整数の下限と上限は管理者が指定する。上下限と同じ値も受け付ける。",
        "範囲外の場合は引数名を返し、呼び出し元が値を訂正して再送できる。",
    ),
    "release-b": (
        "従来は一括更新を要求した時点で台帳を書き換えていた。新設定は台帳ごとに選ぶ。",
        "承認者は更新対象の行ごとに変更前の値と更新案を並べて確認できる。",
        "一括更新の一部の行だけを承認することはできない。却下された案は書き込まれない。",
    ),
}

_BASE = "架空年報によると Iris の一括処理は入力上限を超えた文書を分割し、順に呼び出す"
_FEE = "各呼び出しに同じ額の固定料金（1回1ドル）がかかる"
# Keep a second fact for the selection contract, independent of the fee.
_SPLIT = "文書の分割単位は段落とする。"


def split_record(*, with_fee):
    return replace(
        ORIGINAL["record-b"],
        facts=(_BASE + ("仕組みで、" + _FEE if with_fee else "") + "。", _SPLIT),
    )


def revised(case):
    if case.name in _DETAIL:
        return replace(case, facts=case.facts + _DETAIL[case.name])
    if case.name == "bulletin-a":
        # The original describes filtering before ranking, not whether results are refilled.
        audit = (
            "For one fixed query the test used the same six relevant manuals. "
            "Without the filter, four of the eight returned manuals were relevant. "
            "The filter excluded four of those eight, including one relevant manual. "
            "In this test no replacements were returned."
        )
        return replace(case, facts=(*case.facts, audit))
    if case.name == "bulletin-b":
        return replace(
            case,
            facts=(
                "Orchid Agent",
                "Orchid Agent now lets users set a search call limit per task. "
                "On reaching that limit it stops searching even if the task is unfinished.",
            ),
        )
    if case.name == "record-a":
        return replace(
            case,
            facts=(
                "架空年報によると Iris の標準処理の料金は入力百万トークン当たり二ドル、出力百万トークン当たり八ドル。",
                "標準処理以外の単価はこの記録に記載されていない。",
            ),
        )
    if case.name == "record-b":
        return split_record(with_fee=True)
    return case


ROUND_TWO = tuple(revised(case) for case in CASES)


def paired_trials():
    """One baseline-first and one candidate-first trial per case, balanced by pass."""
    for run, cases in enumerate((ROUND_TWO, reversed(ROUND_TWO)), start=1):
        for case in cases:
            index = ROUND_TWO.index(case)
            order = ("baseline", "candidate")
            yield run, case, order if (index + run) % 2 else order[::-1]


def comparison_request(case, version, *, match, evidence):
    """Require a prior independent decision for both arms. No fallback or retries."""
    if case not in ROUND_TWO:
        raise Hold("TOPIC_REVIEW")
    selection = case.selection()
    if (
        not mechanisms.lookup(selection)
        or match != "一致"
        or not isinstance(evidence, tuple)
        or not evidence
        or any(type(i) is not int or not 0 <= i < len(case.facts) for i in evidence)
    ):
        raise Hold("TOPIC_REVIEW")
    if version == "candidate":
        return case.request(lesson_trial=selection)
    if version == "baseline":
        return case.request()
    raise ValueError(version)


def review_input(case):
    """Keep previous answers, scoring expectations and arm identity out of matching."""
    entry = mechanisms.lookup(case.selection())
    if not entry:
        raise Hold("TOPIC_REVIEW")
    return {
        "facts": case.facts,
        "topic": case.topic,
        "definition": {
            key: entry[key] for key in ("concept", "mechanism", "holds_when", "must_not_claim")
        },
    }


# Separate probes. These never supply substitute articles to paired_trials().
OTHER_CONCEPT = replace(
    ORIGINAL["paper-a"],
    title="重みの学習手順",
    facts=("学習中に更新する層を末尾の一層に限定した。", "他の層の重みは更新しない。"),
)

# (relevant before, total before, relevant removed, total removed), without replacement.
SEARCH_PROBES = (
    (0, 8, 0, 3),
    (4, 8, 1, 4),
    (4, 8, 2, 4),
    (4, 8, 3, 4),
    (4, 8, 4, 8),
)


def search_probe(counts):
    relevant, total, lost, excluded = counts
    original = ORIGINAL["bulletin-a"]
    example = (
        f"For one query {relevant} of {total} retrieved manuals were relevant. "
        f"The filter excluded {excluded} manuals, including {lost} relevant ones. "
        "No other manuals replaced the excluded ones."
    )
    return replace(original, facts=(*original.facts, example))


def search_limit_probes():
    """Separate #40 diagnostics. Change only topic guidance, source facts or brief format."""
    original = ORIGINAL["bulletin-b"]
    revised_case = next(c for c in ROUND_TWO if c.name == original.name)
    brief = "速報。title、summary、explanation、focus、discussion の5項目のみ。見出し以外は合計100〜200字を目安に各1文。"
    topic = "\n論点は探索の停止条件。資料中の事実に対応しない効果を補わない。"

    def inputs(case, arm):
        return case.request() if arm == "baseline" else case.request(lesson_trial=case.selection())

    for arm in ("baseline", "candidate"):
        prompt, payload = inputs(original, arm)
        if prompt.count(brief) != 1:
            raise Hold("UNSUPPORTED_TEMPLATE")
        yield arm, "original", (prompt, payload)
        yield arm, "topic", (prompt + topic, payload)
        yield arm, "facts", inputs(revised_case, arm)
        yield arm, "format", (prompt.replace(brief, ""), payload)
