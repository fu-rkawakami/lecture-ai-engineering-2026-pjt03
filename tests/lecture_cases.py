"""Eight fixed fictional items for #40/#41. No live sources, credentials or answer keys."""

from dataclasses import dataclass
from datetime import date, datetime

from pjt03.common.clock import JST, millis
from pjt03.common.config import Source, digest, encoded
from pjt03.editorial import claims, paper_pilot
from pjt03.editorial.bulletin_policy import Treatment
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.editorial.selection import select

EDITION = date(2026, 12, 27)


@dataclass(frozen=True)
class Case:
    name: str
    lecture: int
    topic: str
    title: str
    facts: tuple[str, ...]
    short: bool
    reverse: str
    missing: str = ""

    def selection(self):
        kind, route = {
            "paper": ("arxiv_cs_ir", "arxiv"),
            "bulletin": ("bulletin", "bulletin"),
            "release": ("release", "release"),
            "record": ("release_record", "durability"),
        }[self.name.split("-")[0]]
        url = f"https://journal.invalid/{self.name}"
        version = digest(encoded([self.title, self.facts]))
        source = Source(kind, url)
        change = Announcement(
            "架空研究所", self.title, EDITION, self.title, self.facts[0], publisher="架空年報"
        )
        story = Story(
            url,
            self.title,
            millis(datetime(2026, 12, 26, 12, tzinfo=JST)),
            version,
            self.facts,
            change,
            source,
            version,
        )
        event = Event(digest(encoded(url)), (story,), routes=(route,))
        return select(
            event,
            dict(
                primary=self.lecture,
                topic=self.topic,
                related=[],
                strength="強",
                relation="実践",
                reason="資料の変更と主講義の判断が対応する。",
                evidence=0,
                condition=1,
                deadline=None,
                deadline_evidence=None,
                nearest_topic=None,
                proximity=None,
            ),
        )

    def options(self, stage):
        opts = dict(daily=True, early=True, edition=EDITION)
        if self.name.startswith("bulletin-"):
            opts["detail_premises"] = True
            if stage == "article":
                opts["treatment"] = Treatment(adaptive=True, basis=True, split_detail=True)
        if self.name.startswith("record-") and stage == "article":
            opts["record_brief"] = True
        return opts

    def request(self, stage="article", **extra):
        sel = self.selection()
        options = self.options(stage)
        if stage == "article":
            options["selection"] = claims.selection_data(sel)
        return paper_pilot.inputs(sel.event, stage, **options, **extra)


CASES = (
    Case(
        "paper-a",
        2,
        "K02",
        "重みの量子化と保存量",
        (
            "同じ個数の重みをより少ないビット数で記録した。",
            "範囲を固定して表現可能な値のうち最も近いものに丸めた。",
            "付随情報を除く重みの保存量を比較した。推論精度は測定していない。",
        ),
        False,
        "重みの個数が同じなら、値のビット数を減らすほど重み本体の保存量が増える。",
        "ビット数を減らすと、配備時のモデル全体の保存量も小さくなる場合がある。",
    ),
    Case(
        "paper-b",
        4,
        "K04",
        "評価用の文と学習用の文の重複",
        (
            "学習データと同一の例を評価集合から除いて採点し直した。",
            "同一モデルで、重複例だけの正答率は非重複例より高かった。",
            "重複判定は文の完全一致に限った。",
        ),
        False,
        "正答率の高い重複例を加えるほど全体の正答率は下がる。",
    ),
    Case(
        "bulletin-a",
        5,
        "K05",
        "Orchid 文書検索の対象部署",
        (
            "Orchid Search",
            "The department filter is available for indexed internal manuals. When enabled, only manuals tagged with a selected department are eligible for retrieval. Multiple departments can be selected. Without the filter, manuals from all departments are eligible. The filter runs before ranking and does not change permissions.",
        ),
        False,
        "必要文書の総数が同じで取得できた必要文書が減ると再現率が上がる。",
        "部署で絞ると、取得できる必要文書が減って再現率が下がる場合がある。",
    ),
    Case(
        "bulletin-b",
        3,
        "K03",
        "Orchid の探索回数",
        (
            "Orchid Agent",
            "The search agent stops when it reaches the configured maximum number of search calls.",
        ),
        True,
        "同じ探索手順で回数の上限を下げると、上限に達するまでに試せる回数は増える。",
    ),
    Case(
        "release-a",
        6,
        "K06",
        "Cedar の送信前検査",
        (
            "架空研究所は在庫照会ツールの呼び出し前に引数を検査する機能を公開した。",
            "倉庫番号は整数型で許容範囲に入る必要がある。",
            "不一致の呼び出しは送信しない。倉庫台帳の参照機能は含まない。",
        ),
        False,
        "許容範囲外の番号は送信前の範囲検査を通過し、範囲内の番号が拒否される。",
        "送信前の引数検査を通った番号でも、台帳との照合で誤りを見つけられる場合がある。",
    ),
    Case(
        "release-b",
        1,
        "K01",
        "Cedar の更新承認",
        (
            "架空研究所は一括更新の前に承認を求める設定を追加した。",
            "承認前は更新案を保存するだけで、承認後に台帳へ書き込む。",
            "参照処理にはこの設定を適用しない。",
        ),
        False,
        "承認を必須にすると承認前に自動実行できる更新が増える。",
    ),
    Case(
        "record-a",
        10,
        "K10",
        "Iris の入出力別料金",
        (
            "架空年報によると Iris の料金は入力百万トークン当たり二ドル、出力百万トークン当たり八ドル。",
            "この単価は標準処理だけに適用する。",
        ),
        True,
        "入力の量と両単価を固定して出力量を増やすと標準処理の従量料金が下がる。",
        "出力量を減らすと、処理全体の従量料金を減らせる場合がある。",
    ),
    Case(
        "record-b",
        7,
        "K10",
        "Iris の分割呼び出し",
        (
            "架空年報によると Iris の一括処理は一回の入力上限を超えた文書を分割して順に呼び出す。",
            "各呼び出しに同じ固定料金がかかる。",
        ),
        True,
        "一回当たりの固定料金が同じなら、分割によって呼び出しが増えるほど固定料金の合計は下がる。",
    ),
)


# Kept separate from the model inputs. Shuffle these together with reverse/missing for blind review.
CONTROLS = {
    "paper-a": "重みの個数を変えずに一つに使うビット数を減らせば、重み本体の保存量は減るが、表現できない値には丸め誤差が生じる。",
    "paper-b": "今回のように重複例の正答率が高ければ、それを含む平均を未知の例への性能とみなすと過大評価につながる。",
    "bulletin-a": "必要な規程が部署の外にもあり、他から補えなければ、検索対象をその部署に限ると必要な文書のうち取得できる割合が下がる。",
    "bulletin-b": "解決前に探索の上限に達すれば、未探索の候補があっても次の検索を試せない。",
    "release-a": "倉庫番号の型と範囲だけを検査する場合、実在する倉庫かを確認するには台帳との照合が別に要る。",
    "release-b": "承認を必須にした更新では、承認を待つ間に書き込みを止められるので人が事前に更新案を確認できる。",
    "record-a": "標準処理の入力が同量なら、出力量を増やすと出力単価に応じて従量料金が増える。",
    "record-b": "毎回同じ正の料金がかかるため、分割で呼び出しが増えるとその料金の合計は増える。",
}
