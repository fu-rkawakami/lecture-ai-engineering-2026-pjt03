"""Keep the full title, evidence, and selection in the daily paper request."""

import json

import pytest
from test_paper_pilot import SAMPLE, manifest, papers

from pjt03.editorial import paper_pilot as pilot
from pjt03.editorial.selection import Hold


def test_daily_prompt_fits_long_paper_without_trimming_evidence():
    rows = papers()
    rows[0].update(title="T" * 512, abstract="A" * 1598 + ". " + "B" * 1600)
    event = pilot.load_batch(rows, manifest(rows))[0]
    selection = SAMPLE["responses"]["select"]
    prompt, payload = pilot.inputs(event, "article", daily=True, selection=selection)
    assert prompt.startswith((pilot.ROOT / "prompts/daily-article.txt").read_text())
    assert "related_note" in prompt
    assert len(prompt.encode()) + len(payload) + 512 <= 8192
    data = json.loads(payload)
    assert data["source_data"]["title"] == rows[0]["title"]
    assert data["source_data"]["facts"] == ["A" * 1598 + ".", "B" * 1600]
    assert data["selection"] == selection
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        pilot.inputs(event, "article", daily=True, selection=dict(selection, reason="長" * 1900))


def test_paper_requires_core_fields_and_all_or_none_of_the_details():
    from pjt03.editorial.checks import parse_article

    core = dict(
        title="架空の研究を発表",
        summary="要約",
        focus="焦点",
        explanation="説明",
        discussion="問い",
    )
    assert parse_article(core).summary == "要約"
    for malformed in (
        {},
        dict(core, detail="詳細"),
        {k: v for k, v in core.items() if k != "focus"},
    ):
        with pytest.raises(Hold):
            parse_article(malformed)


def test_optional_angle_yields_to_complete_evidence_when_request_is_full(monkeypatch):
    rows = papers()
    event = pilot.load_batch(rows, manifest(rows))[0]
    select = SAMPLE["responses"]["select"]
    main = dict(select, related=[])
    original, wire = pilot.inputs(event, "article", daily=True, selection=main)
    monkeypatch.setitem(pilot.LIMITS, "article", (len(original.encode()) + len(wire) + 512, 100))
    prompt, data = pilot.inputs(event, "article", daily=True, selection=select)
    assert (prompt, data) == (original, wire)
    assert select["related"]


def test_daily_paper_prompt_switch_preserves_payload():
    from datetime import date

    event = pilot.load_batch(papers(), manifest(papers()))[0]

    def request(day):
        return pilot.inputs(
            event,
            "article",
            daily=True,
            edition=date(2026, 12, day),
            selection=SAMPLE["responses"]["select"],
        )

    old, payload = request(22)
    new, same = request(23)
    assert old.startswith((pilot.ROOT / "prompts/daily-article-v1.txt").read_text())
    assert new.startswith((pilot.ROOT / "prompts/daily-article.txt").read_text())
    assert old != new and payload == same


@pytest.mark.parametrize(
    "text,limit,reason",
    [
        (None, True, "ARTICLE_OUTPUT_LIMIT"),
        (" ", False, "ARTICLE_EMPTY"),
        ('{"title":', True, "ARTICLE_OUTPUT_LIMIT"),
        ('{"title":', False, "ARTICLE_JSON_INVALID"),
        ('{"title":"a","title":"b"}', False, "ARTICLE_JSON_INVALID"),
        ('{"title":null}', False, "ARTICLE_FIELDS_INVALID"),
        ("{}", True, "MODEL_ABSTAINED"),
    ],
)
def test_daily_paper_rejects_invalid_response(text, limit, reason):
    from pjt03.editorial.response import parse_paper_response

    with pytest.raises(Hold, match=reason):
        parse_paper_response(text, at_limit=limit)


def test_daily_paper_requires_complete_fields_even_at_limit():
    from pjt03.editorial.response import parse_paper_response

    core = dict(title="題", summary="要約", focus="焦点", explanation="説明", discussion="問い")
    assert parse_paper_response(json.dumps(core), at_limit=True) == core
    for extra in (dict(unknown="x"), dict(detail="x"), dict(focus=" "), dict(summary=42)):
        with pytest.raises(Hold, match="ARTICLE_FIELDS_INVALID"):
            parse_paper_response(json.dumps(core | extra))


@pytest.mark.parametrize("release,secondary", [(False, False), (True, False), (True, True)])
def test_focused_verification_is_owner_only_and_fits_old_budget(release, secondary):
    from datetime import date

    def check(day, *, early=True):
        return pilot.instruction(
            "check",
            daily=True,
            release=release,
            secondary=secondary,
            early=early,
            edition=date(2026, 12, day),
        )

    before, after = check(23), check(24)
    assert before == check(24, early=False)
    assert len(after.encode()) < len(before.encode())
    assert "理由を短くしても主張や参照を省かない" in after
    assert "札はそのまま書き写し" in after
    for prompt in (before, after):
        assert "一致と判定した事実の文のAの札に限る" in prompt and "一致にしない" in prompt
    if release:
        assert "節見出し" in after and "提供" in after
    if secondary:
        assert "提供元と媒体を区別" in after


@pytest.mark.parametrize("detail_premises", [True, False])
def test_daily_release_check_requires_a_fact_tag_for_valid_inferences(detail_premises):
    from datetime import date

    prompt = pilot.instruction(
        "check",
        daily=True,
        release=True,
        early=True,
        edition=date(2026, 12, 25),
        detail_premises=detail_premises,
    )
    assert ("本文からの提案" if detail_premises else "要約からの提案") in prompt
    assert "一致と判定した事実の文のAの札に限る" in prompt
    assert "妥当とし、根拠の札を必ず1つ以上挙げる" in prompt
    assert "札がないか未確認の事実に依存すれば前提不足" in prompt
    assert "無関係な前提で補わない" in prompt
    assert len(prompt.encode()) <= 2774  # Preserve the space available for the full draft.


def test_check_preserves_original_evidence_and_complete_long_draft():
    from datetime import date

    event = pilot.load_batch(papers(), manifest(papers()))[0]
    sentences = [
        dict(sentence=0, field="summary", text="架空の要約。"),
        dict(sentence=1, field="related_note", text="別の視点。"),
    ]

    def check(day):
        return pilot.inputs(
            event,
            "check",
            daily=True,
            early=True,
            edition=date(2026, 12, day),
            reference="x" * 64,
            sentences=sentences,
            criteria=[],
        )

    old, payload = check(23)
    new, same = check(24)
    assert same == payload and "related_noteは考察" in new
    assert json.loads(same)["source_data"]["facts"] == [
        [f"S{i:03}", fact] for i, fact in enumerate(event.lead.facts, 1)
    ]
    fmt = len(pilot.encoded(pilot.response_format(pilot.ROUTES["check"])))
    extra = 12288 - 512 - fmt - len(new.encode()) - len(same)
    sentences[0]["text"] += "A" * extra
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        check(23)
    assert json.loads(check(24)[1])["sentences"][0] == ["A01", "summary", sentences[0]["text"]]
    sentences[0]["text"] += "B"
    with pytest.raises(Hold, match="INPUT_TOO_LARGE"):
        check(24)
