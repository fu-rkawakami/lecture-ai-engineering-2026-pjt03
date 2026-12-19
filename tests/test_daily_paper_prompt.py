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
    assert prompt == (pilot.ROOT / "prompts/daily-article.txt").read_text()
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
