"""Fictional sentences only. A bar marks each expected cut."""

import pytest

from pjt03.editorial.checks import DetailedArticle
from pjt03.editorial.claims import sentences
from pjt03.editorial.selection import Hold
from pjt03.editorial.units import check_input, find, split_source, tag_sentences


def bodies(*facts):
    units = split_source(facts)
    for number, fact in enumerate(facts):
        own = [u for u in units if u.fact == number]
        assert "".join(u.text for u in own) == fact
        assert all(u.text == fact[u.start : u.end] and u.text.strip() for u in own)
    return [text for _, text in check_input(units, ())["facts"]]


@pytest.mark.parametrize(
    "marked",
    [
        "架空社は検索機能を公開した。|対象は法人のみ！|料金は未定？|詳細は後日",
        "Kairo released a tool. |It is free! |Is it fast? |2 teams tested it.",
        "Kairoは公開した。|The tool is free. |対象は法人。|“Beta” is over.",
        "• 検索を追加\n|• 上限を40件に変更。\n|• Fixed a bug",
        "一つ目の文。|二つ目の文\n|次の段落。\r\n|最後の行",
        "長い" * 3000 + "一文。|次の文。",
        "本当か！？|次の文。",
        "Run `f(「` now. |Then stop.",
        'He said "It works." |Then he left. |“It was late.” |Nobody replied.',
        "（注記を参照。） |次の文。",
    ],
)
def test_cut_at_line_and_sentence_ends(marked):
    assert bodies(marked.replace("|", "")) == [part.strip() for part in marked.split("|")]


@pytest.mark.parametrize(
    "whole",
    [
        "The score rose to 3.5 points",
        "Use v1.34.2 or later",
        "Open https://kairo.example.invalid/a.html?Q=A.B!C now",
        *(
            f"See {word} 5 Kairo"
            for word in (
                "e.g. i.e. etc. vs. cf. Fig. No. Dr. U.S. Inc. Ltd. approx. Dec. p.m.".split()
            )
        ),
        "Aoki et al. 2026 tested it",
        "J. Aoki tested it",
        "1. Kairo を開く",
        "• 2. Kairo を開く",
        "Run `a. B。C! D` now",
        "表示は「完了。次へ？」となる",
        "表示は『完了。次へ』となる",
        "上限（初期値。変更可）は40件",
        "The limit (default. Can change) is 40",
        'The label "Done. Next" appears',
        "The label “Done. Next” appears",
        "「本当か？」と担当者は聞いた",
        "「本当か？」 と担当者は聞いた",
        "速度（毎秒。）制限がある",
        "表示は「完了。次へ進む。また戻る。",
        "The label (Done. Next step. Then stop.",
        "It stopped. then resumed",
        "Kairo.次の版",
        "It stopped. (Nobody knew)",
    ],
)
def test_keep_uncertain_ends_whole(whole):
    assert bodies(whole) == [whole]


@pytest.mark.parametrize(
    "marked",
    [
        "It can run two tasks on two CPUs, or six\ntasks on those same CPUs. ¦Next one.",
        "It covers\n  40 tests\nand\n`x` or\n[docs](u)\n(a draft)\n**bold** text",
        "検索では、\n対象を法人に限る。¦次の文。",
        "For Kairo,\nSora is optional.\r\n¦Next",
        "It uses (the default. Can\nchange later) now. ¦Next one.",
        "- Kairo runs on\n  shared nodes\n¦- Sora runs\n¦* `x` works\n¦1. open\n¦2) close\n¦(3) end",
        "一覧は、\n¦・検索、\n¦①共有、\n¦1．削除、\n¦- 追加,\n¦* 変更,\n¦+ 取消",
        "| a |\n¦| b |\n¦b | c\n¦d | e\n¦lower\n¦f |\n¦lower\n¦f | g",
        "# head\n¦lower\n¦## head,\n¦Text,\n¦# head\n¦---\n¦lower",
        "Run\n¦```sh\n¦foo\n¦bar\n¦```\n¦lower\n¦~~~\n¦foo,\n¦bar",
        "Run\n\n¦lower,\n\n¦Text",
        "It has:\n¦lower;\n¦`x`.\n¦**It ends.**\n¦lower。\n¦2 teams",
        "Text\n¦Input and output\n¦Thinking\n¦Not supported\n¦Kairo Cloud\n¦Sora Cloud",
        "Context length\n128k tokens",  # A digit counts as a continuation, even after a label.
    ],
)
def test_join_only_a_sentence_wrapped_at_a_newline(marked):
    parts = marked.split("¦")
    assert [u.text.strip("\n") for u in split_source(["".join(parts)])] == [
        part.strip("\n") for part in parts
    ]


def test_newline_resets_an_unclosed_bracket():
    assert bodies("上限「40件。以上\n次の文。最後の文。") == [
        "上限「40件。以上",
        "次の文。",
        "最後の文。",
    ]


@pytest.mark.parametrize(
    "fact", ["  A fact.   Next fact.  ", "\n\n一文目。  二文目。\n \n\n三文目。\n\n", "一文。\t"]
)
def test_restore_every_space(fact):
    assert all(text == text.strip() for text in bodies(fact, "別の資料。"))


def test_blank_fact_is_rejected():
    with pytest.raises(Hold):
        split_source(["文。", " \n"])


def test_long_source_and_exact_tags():
    facts = ["架空の機能を説明する文章をここに書く。" * 30 + "Kairo works. It is free."] * 100
    assert len(bodies(*facts)) == 3200
    units = split_source(facts)
    assert len({u.tag for u in units}) == 3200
    assert [units[i].tag for i in (0, 11, 998, 999, 1199)] == "S001 S012 S999 S1000 S1200".split()
    assert find(units, "S012") is units[11]
    for tag in ("S12", "S0012", "s012", "S012 ", "S9999", "A01", "", None, 12, ["S012"]):
        assert find(units, tag) is None


def test_article_keeps_existing_sentence_numbers():
    draft = DetailedArticle(
        "架空の題名", "要約。続き。", "解説。", "着眼点。", "問い？", "詳細。", "意味。", "例。"
    )
    rows = sentences(draft)
    lines = tag_sentences(rows)
    assert [dict(sentence=x.sentence, field=x.field, text=x.text) for x in lines] == rows
    assert find(lines, "A03") is lines[2]
    assert find(lines, "A3") is find(lines, "A99") is None
    wire = check_input(split_source(["資料。 "]), lines)
    assert wire["facts"] == [["S001", "資料。"]]
    assert wire["sentences"][:2] == [["A01", "title", "架空の題名"], ["A02", "summary", "要約。"]]
    assert tag_sentences(rows * 20)[99].tag == "A100"
