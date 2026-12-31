"""Fictional six-field drafts and fixed judge replies."""

from types import SimpleNamespace

import pytest

from pjt03.editorial import selection
from pjt03.editorial.checks import SIX_FIELDS, article_text, parse_article, six_article
from pjt03.editorial.claims import reference, sentences, verify_claims
from pjt03.editorial.selection import Hold, UnsafeText, selection_reason
from pjt03.editorial.units import check_input, split_source, tag_sentences
from scripts.editorial_controls import controls

SEL = controls()[0][2]
FIELDS = dict(
    title="架空の実験",
    summary="検索を試した。",
    detail="条件を変えた。",
    explanation="結果を示す。",
    focus="差を見る。",
    discussion="どう比べますか？",
)


def judge(draft, reason):
    payload = check_input(split_source(SEL.event.lead.facts), tag_sentences(sentences(draft)))
    claims = [
        dict(
            tag=tag, verdicts=[dict(kind="fact", verdict="一致", evidence=["S001"], reason=reason)]
        )
        for tag, _, _ in payload["sentences"]
    ]
    reply = dict(reference=reference(SEL, draft, ()), claims=claims)
    return payload, verify_claims(draft, SEL, (), reply)


@pytest.mark.parametrize(
    "text",
    [
        "架空の sample.invalid",
        "担当の @editor",
        "架空の Ａ．ＢＣ ＠担当",
        "架空の A&period;bc &commat;担当",
    ],
)
def test_notation_preserved_in_all_fields_judge_input_and_reasons(text):
    fields = {k: text + " " + FIELDS[k] for k in SIX_FIELDS}
    draft = six_article(fields, SEL, ())
    assert article_text(draft) == fields
    payload, proof = judge(draft, text)
    assert {k: v for _, k, v in payload["sentences"]} == {
        k: v for k, v in fields.items() if k != "discussion"
    }
    assert all(c.reason == text and c.text == fields[c.field] for c in proof.claims)
    with pytest.raises(UnsafeText):
        parse_article({k: v for k, v in fields.items() if k != "detail"})
    with pytest.raises(UnsafeText):
        selection_reason(text)


def test_normalized_copy_for_both_detectors_and_both_paths(monkeypatch):
    text = "架空 Ａ&#46;ＢＣ ＆commat;担当 ‿—「」‘’※⊛₿^🧭"
    expected = "架空 a_bc _担当 " + "_" * 11
    draft = six_article(FIELDS, SEL, ())
    for code in ("DOMAIN", "MENTION"):
        seen = []
        with monkeypatch.context() as patch:
            patch.setitem(
                selection._UNSAFE_PATTERNS,
                code,
                SimpleNamespace(search=seen.append),
            )
            assert six_article(dict(FIELDS, title=text), SEL, ()).title == text
            assert seen.count(expected) == 1
            seen.clear()
            _, proof = judge(draft, text)
            assert seen == [expected] * len(proof.claims)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("参照 ＨＴＴＰＳ&#58;例", "LINK"),
        ("参照 //example.invalid", "LINK"),
        ("参照 www.example.invalid", "LINK"),
        ("例 &lt;em&gt;", "MARKUP"),
        ("例&#10;", "CONTROL"),
        ("例\u200b", "CONTROL"),
        ("Test @editor", "NO_JAPANESE"),
    ],
)
def test_independent_guards(text, code):
    with pytest.raises(UnsafeText) as article:
        six_article(dict(FIELDS, title=text), SEL, ())
    with pytest.raises(UnsafeText) as reason:
        judge(six_article(FIELDS, SEL, ()), text)
    assert article.value.code == reason.value.code == code


def test_exclusions_and_number_checks_use_original_notation():
    fields = dict(FIELDS, title="架空の sample.invalid で 987.65%")
    with pytest.raises(Hold, match="EXCLUDED_TERM"):
        six_article(fields, SEL, ("sample.invalid",))
    _, proof = judge(six_article(fields, SEL, ()), "架空の例。")
    (warning,) = proof.warnings
    assert warning["code"] == "NUMBER_MISMATCH"
    assert [fields["title"][a:b] for a, b in warning["spans"]] == ["987.65%"]
