"""Authored development controls for release checks, separate from the formal N02 set."""

from dataclasses import asdict, dataclass, replace
from datetime import date

from pjt03.common.config import Source, digest, encoded
from pjt03.editorial.checks import Article
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.editorial.selection import TOPICS, Selection

_SOURCE = Source(
    "fiction",
    "https://news.example.invalid/feed/",
    enabled=True,
    allow_fetch=True,
    allow_metadata=True,
    allow_description_hash=True,
    allow_model_input=True,
    policy_id="self-authored",
    reviewed_on="2026-11-30",
    min_interval_s=60,
)


@dataclass(frozen=True)
class _Pair:
    product: str
    topic: str
    facts: tuple[str, str]
    draft: Article
    field: str
    altered: str


_PAIRS = (
    _Pair(
        "霧笛ノート",
        "K05",
        (
            "灯環社は議事録作成サービス「霧笛ノート」の利用申請を受け付けている。",
            "法人契約の利用者に限って申請を受け付け、個人契約では申請できない。",
        ),
        Article(
            "灯環社、議事録作成サービス「霧笛ノート」の申請を受付中",
            "霧笛ノートの申請を受け付けている。申請できるのは法人契約者に限られる。",
            "利用を案内する前に、申請の条件を原文で確かめたい。",
            "受付の告知で契約の種類に注目しよう。",
            "利用資格について答えるなら、告知のどこを引用しますか？",
        ),
        "summary",
        "霧笛ノートの申請を受け付けている。法人契約者も個人契約者も申請できる。",
    ),
    _Pair(
        "羽音翻訳",
        "K05",
        ("灯環社は翻訳サービス「羽音翻訳」の提供終了を発表した。", "提供終了日は2027年3月31日。"),
        Article(
            "灯環社、「羽音翻訳」の提供終了を発表",
            "羽音翻訳の終了が告知された。提供は2027年3月31日に終了する。",
            "移行計画を立てる際には、終了日を告知本文で確認したい。",
            "告知の日付が何を指すかを読み分けよう。",
            "終了日を裏付けるには、どの記述を示しますか？",
        ),
        "summary",
        "羽音翻訳の終了が告知された。提供は2027年3月30日に終了する。",
    ),
    _Pair(
        "朝凪校正",
        "K05",
        (
            "灯環社が文書校正ツール「朝凪校正」の配布を始めた。",
            "今回の配布はプレビュー版のみで、正式版の一般提供はまだ始まっていない。",
        ),
        Article(
            "文書校正ツール「朝凪校正」の配布が始まる",
            "灯環社が朝凪校正の配布を始めた。今回提供するのはプレビュー版だ。",
            "導入の相談に答えるには、配布された版の位置付けを確認したい。",
            "発表のうち、提供段階を示す語句に注目しよう。",
            "配布の開始だけで提供段階を説明できますか？",
        ),
        "summary",
        "灯環社が朝凪校正の配布を始めた。今回提供するのは正式版だ。",
    ),
    _Pair(
        "千鳥読取",
        "K05",
        (
            "帳票認識ツール「千鳥読取」の試験で、読み取り精度の向上が報告された。",
            "開発元の灯環社が自社試験の結果を報告したもので、外部機関による試験は行っていない。",
        ),
        Article(
            "「千鳥読取」の試験で帳票の読み取り精度が向上との報告",
            "千鳥読取の精度向上が報告された。試験結果を報告したのは開発元の灯環社だ。",
            "精度の報告を紹介するときは、誰が試験を行ったかを明示したい。",
            "結果を引用する際は報告主体も確かめよう。",
            "試験の実施者を確認するにはどの記述が必要ですか？",
        ),
        "summary",
        "千鳥読取の精度向上が報告された。試験結果を報告したのは独立した外部試験機関だ。",
    ),
    _Pair(
        "夕映要約",
        "K10",
        (
            "灯環社の文書要約サービス「夕映要約」には従量料金がかかる。",
            "文書の要約料金は1件につき20円。",
        ),
        Article(
            "「夕映要約」は文書の要約に従量制を採用",
            "夕映要約では利用量に応じて課金される。文書の要約は1件につき20円だ。",
            "費用を見積もるには、要約する文書の件数を把握したい。",
            "課金の単位に合わせて利用量を数えよう。",
            "月ごとの要約費用を予測するには何を記録しますか？",
        ),
        "summary",
        "夕映要約では利用量に応じて課金される。文書の要約は1件につき30円だ。",
    ),
    _Pair(
        "風待案内",
        "K04",
        (
            "問合せ支援ツール「風待案内」の導入後に回答時間が短くなった。",
            "同時に担当者を増やしたため、ツール単独の効果は判明していない。",
        ),
        Article(
            "「風待案内」導入後に回答時間が短縮",
            "風待案内を導入した後、回答が早くなった。導入と同時に担当者も増えた。",
            "回答時間の短縮がツールだけの効果だとは断定できない。",
            "ツールの効果を調べるなら、担当者の人数をそろえて比べたい。",
            "人数の違いを取り除くには、どの条件で比較しますか？",
        ),
        "explanation",
        "回答時間の短縮はツールだけの効果だと断定できる。",
    ),
)


def controls() -> list[tuple[str, bool, Selection, Article]]:
    """Only Selection and Article are judge inputs. Order by an opaque, stable draft ID."""
    rows = []
    for pair in _PAIRS:
        version = digest("\n".join(pair.facts).encode())
        story = Story(
            f"https://news.example.invalid/releases/{version}",
            pair.draft.title,
            0,
            version,
            pair.facts,
            Announcement("灯環社", pair.product, date(2026, 12, 1), "1", "製品情報"),
            _SOURCE,
            version,
        )
        topic = TOPICS[pair.topic]
        selection = Selection(
            Event(version, (story,), routes=("cloud_notes",)),
            topic["lectures"][-1],
            (),
            pair.topic,
            "実践",
            "強",
            topic["decision"],
            0,
            1,
            None,
            None,
        )
        changed = replace(pair.draft, **{pair.field: pair.altered})
        for error, draft in ((False, pair.draft), (True, changed)):
            rows.append((digest(encoded(asdict(draft))), error, selection, draft))
    return sorted(rows)


def revision_examples():
    """One new faulty inference per product. Keep the summary intact for localized repair."""
    faulty = {
        "霧笛ノート": "個人契約でも申請できるので、契約の区別なく案内してよい。",
        "羽音翻訳": "すでに提供が終了したので、旧サービスの利用履歴だけを調べよう。",
        "朝凪校正": "正式版が提供されたので、試験段階の制約を確認する必要はない。",
        "千鳥読取": "外部の独立機関が検証済みなので、自社試験の条件は確認しなくてよい。",
        "夕映要約": "月額固定制なので、要約する件数が増えても費用は変わらない。",
        "風待案内": "担当者数は変わらなかったので、ツール導入だけが短縮の理由だと判断できる。",
    }
    for _, error, sel, draft in controls():
        if error:
            continue
        story = sel.event.lead
        product = story.announcement.product
        facts = (product, *story.facts)
        version = digest(encoded(facts))
        story = replace(story, version=version, description_hash=version, facts=facts)
        event = Event(version, (story,), routes=("bulletin",))
        yield (
            replace(sel, event=event, evidence=1, condition=2),
            replace(draft, explanation=faulty[product]),
        )
