"""Synthetic fixtures for bounded revisions and the subsequent full check."""

from dataclasses import asdict

import pytest
from test_paper_pilot import SAMPLE, manifest, papers

from pjt03.common.config import Hold
from pjt03.editorial import paper_pilot
from pjt03.editorial.checks import generated_article, parse_article
from pjt03.editorial.claims import reference, sentences, verify_claims
from pjt03.editorial.field_repair import fields_for, merge_fields

BASE = SAMPLE["responses"]["article"]
TITLE = "検索結果の順位付けと評価用の質問を変更"
SUMMARY = "評価の質問には、問い合わせ記録と短い質問を使った。"
NOTE = "データの選び方が評価に及ぼす影響を考える。"
DETAILS = dict(
    detail="旧方式には問い合わせ記録を用いた。",
    significance="評価用の質問の違いが結果に影響しうる。",
    example="同じ質問を使った場合を考えてみよう。",
)
FINDING = dict(field="summary", position=2, category="不足")


def test_multiple_claims_on_one_sentence_do_not_expand_scope():
    findings = [FINDING, dict(FINDING, kind="fact", category="矛盾")]
    assert fields_for("summary", findings) == ("summary",)
    assert fields_for("title", findings) == ("title", "summary")
    draft = parse_article(BASE)
    reply = dict(BASE, title=TITLE, summary=SUMMARY, focus="無関係な変更。")
    result = merge_fields(draft, reply, "title", findings)
    assert result == dict(BASE, title=TITLE, summary=SUMMARY)
    assert asdict(draft) == BASE and reply["focus"] != result["focus"]


@pytest.mark.parametrize("name", list(DETAILS))
def test_only_the_named_long_form_field_changes(name):
    previous = dict(BASE, **DETAILS, related_note=NOTE)
    draft = parse_article(previous)
    output = {name: "質問票の選び方をそろえた再比較が必要だ。"}
    assert merge_fields(draft, output, name, []) == previous | output


def test_optional_note_can_be_revised_but_not_added_or_lost():
    draft = parse_article(dict(BASE, related_note=NOTE))
    new_note = "質問の長さが測定結果に与える影響も検討できる。"
    result = merge_fields(draft, {"related_note": new_note}, "related_note", [])
    assert result == dict(BASE, related_note=new_note)
    assert merge_fields(draft, {"title": TITLE}, "title", [])["related_note"] == NOTE
    with pytest.raises(Hold, match="BAD_REFERENCE"):
        merge_fields(parse_article(BASE), {"related_note": NOTE}, "related_note", [])
    with pytest.raises(Hold):
        merge_fields(draft, {"summary": NOTE}, "summary", [])
    with pytest.raises(Hold):
        merge_fields(draft, {"related_note": "これは二文。もう一文。"}, "related_note", [])
    with pytest.raises(Hold):
        merge_fields(draft, {}, "related_note", [])


@pytest.mark.parametrize(
    "field,findings",
    [
        (None, []),
        ("claims", []),
        ("title", None),
        ("title", [None]),
        ("title", [dict(FINDING, field="reference")]),
        ("title", [dict(FINDING, field=["title"])]),
        ("title", [dict(FINDING, position=0)]),
        ("title", [dict(FINDING, position=True)]),
        ("title", [FINDING, dict(FINDING, field="focus")]),
    ],
)
def test_invalid_or_large_scope_is_never_partially_applied(field, findings):
    assert fields_for(field, findings) == ()
    with pytest.raises(Hold):
        merge_fields(parse_article(BASE), dict(BASE, title=TITLE), field, findings)


@pytest.mark.parametrize(
    "output",
    [
        None,
        [],
        {},
        {"title": ["未検証"]},
        {"title": "<script>不正</script>"},
        {"title": TITLE, "reference": "old"},
        {"title": TITLE, "claims": []},
        {"title": TITLE, "related_note": NOTE},
    ],
)
def test_unsafe_edits_and_injected_references_are_rejected(output):
    with pytest.raises(Hold):
        merge_fields(parse_article(BASE), output, "title", [])


def test_each_target_must_change_and_exist_in_the_original():
    draft = parse_article(BASE)
    with pytest.raises(Hold, match="UNCHANGED"):
        merge_fields(
            draft, dict(BASE, title=TITLE, summary=" " + BASE["summary"]), "title", [FINDING]
        )
    with pytest.raises(Hold, match="BAD_REFERENCE"):
        merge_fields(
            draft, dict(BASE, title=TITLE, summary=SUMMARY), "title", [dict(FINDING, position=3)]
        )
    with pytest.raises(Hold, match="BAD_REFERENCE"):
        merge_fields(draft, DETAILS, "detail", [])


def test_revision_requires_fresh_sentence_indices_and_claims():
    rows = papers()
    event = paper_pilot.load_batch(rows, manifest(rows))[0]
    selection = paper_pilot.checked_selection(event, SAMPLE["responses"]["select"])
    draft = generated_article(BASE, selection, ())
    result = merge_fields(draft, {"summary": SUMMARY}, "summary", [FINDING])
    revised = generated_article(result, selection, ())
    assert len(sentences(revised)) == len(sentences(draft)) - 1
    grants = ("test",)
    prior = dict(SAMPLE["responses"]["check"], reference=reference(selection, draft, grants))
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        verify_claims(revised, selection, grants, prior)
    with pytest.raises(Hold, match="EXCLUDED_TERM"):
        generated_article(result, selection, ("評価の質問",))
