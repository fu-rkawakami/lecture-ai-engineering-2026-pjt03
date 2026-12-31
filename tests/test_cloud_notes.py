"""Fictional releases on the same pinned, day-grouped Atom format."""

from datetime import datetime, timedelta

import pytest

from pjt03.common.clock import JST
from pjt03.discovery import cloud_notes as cn
from pjt03.discovery.types import Invalid

NOW = datetime(2026, 12, 18, 18, tzinfo=JST)
ANNOUNCED = NOW.date()
DAY = ANNOUNCED + timedelta(days=1)
TITLE = "Gemini Marble (GA)"
ANCHOR = "#December_18_2026"
FEATURE = f"""<h3>Feature</h3>
    <p><strong>{TITLE}</strong></p>
    <p>Available as <code>gemini-marble</code> in one region.</p>
    <p>See <a href="https://example.invalid/">the release guide</a>.</p>"""


def feed(html=FEATURE):
    return f"""<feed xmlns="{cn.ATOM[1:-1]}"><id>{cn.IDENTITY}</id>
    <link rel="self" href="{cn.FEED}"/>
    <entry>
        <title>December 18, 2026</title>
        <id>{cn.IDENTITY}{ANCHOR}</id>
        <updated>2026-12-18T00:00:00-08:00</updated>
        <link rel="alternate" href="{cn.PAGE}{ANCHOR}"/>
        <content type="html"><![CDATA[{html}]]></content>
    </entry></feed>""".encode()


def test_only_one_model_section_and_no_other_product_evidence():
    sibling = "<h3>Feature</h3><p>Gemini Marble in Editor (Preview)</p><p>Free</p>"
    unrelated = "<h3>Security</h3><p>Different product</p>"
    data = feed(sibling + FEATURE + unrelated)
    (note,) = cn.notes(data, DAY, NOW)
    assert (note.title, note.product, note.release) == (TITLE, "Gemini Marble", "GA")
    assert note.when == NOW - timedelta(hours=1)
    assert note.url == cn.PAGE and note.anchor == ANCHOR
    assert note.facts == ("Available as gemini-marble in one region.", "See the release guide.")
    assert "Free" not in repr(note) and "release guide" not in repr(note)
    assert cn.resolve_note(data, note.product, note.release, ANNOUNCED, NOW) == (
        TITLE,
        note.when,
        note.facts,
    )
    assert cn.ISSUER in cn.ATTRIBUTION and cn.LICENSE in cn.ATTRIBUTION


def test_preview_is_not_a_general_release_even_on_the_same_day():
    preview = FEATURE.replace("Feature", "Announcement").replace("(GA)", "(Preview)")
    (note,) = cn.notes(feed(preview), DAY, NOW)
    assert note.release == "Preview"
    for product, release, announced in [
        ("Gemini Marble", "GA", ANNOUNCED),
        ("Gemini Marble", "Preview", DAY),
        ("Gemini Cloud", "Preview", ANNOUNCED),
    ]:
        with pytest.raises(Invalid):
            cn.resolve_note(feed(preview), product, release, announced, NOW)


def test_age_at_publication_and_time_of_read():
    assert not cn.notes(feed(), DAY, NOW - timedelta(hours=2))
    assert not cn.notes(feed(), ANNOUNCED, NOW)
    assert cn.notes(feed(), DAY + timedelta(days=2), NOW)
    assert not cn.notes(feed(), DAY + timedelta(days=3), NOW)
    assert not cn.notes(feed(), DAY, NOW + timedelta(days=3))
    with pytest.raises(Invalid):
        cn.resolve_note(feed(), "Gemini Marble", "GA", ANNOUNCED, NOW + timedelta(days=3))


@pytest.mark.parametrize(
    "data",
    [
        feed(FEATURE + FEATURE),
        feed(FEATURE.replace("gemini-marble", "gemini-marble-2")),
        feed(FEATURE.replace("<p>Available", '<p style="display:none">Available')),
        feed(FEATURE.replace("one", "<script>one</script>")),
        feed(FEATURE.replace("one", "a" * 3201)),
        feed(FEATURE.replace("</strong>", "")),
        feed(FEATURE + "<h3>Feature</h3>"),
        feed().replace(b"2026-12-18T00", b"2026-12-19T01"),
        feed().replace(cn.FEED.encode(), b"https://example.invalid/feed"),
        feed().replace(cn.PAGE.encode(), b"https://example.invalid/release"),
        feed().replace(b"#December_18", b"#December_17"),
        feed().replace(b'type="html"', b'type="html" src="https://example.invalid"'),
        b"<!DOCTYPE feed>" + feed(),
        b"<feed>",
        b"x" * (cn.LIMIT + 1),
    ],
)
def test_reject_ambiguous_or_unsafe_evidence(data):
    with pytest.raises(Invalid):
        cn.notes(data, DAY, NOW)


def test_intraday_update_retains_calendar_day():
    from pjt03.discovery.cloud_notes import entries

    assert entries(feed().replace(b"T00:00:00", b"T12:34:00")) == entries(feed())


def test_preview_id_requires_matching_status_and_exact_name():
    preview = FEATURE.replace("(GA)", "(Preview)").replace("gemini-marble", "gemini-marble-preview")
    (note,) = cn.notes(feed(preview), DAY, NOW)
    assert note.release == "Preview"
    assert (
        cn.resolve_note(feed(preview), note.product, note.release, ANNOUNCED, NOW)[2] == note.facts
    )
    for other in (
        preview.replace("(Preview)", "(GA)"),
        preview.replace("-preview", "-preview-1218"),
        preview.replace("-preview", "-preview2"),
        preview.replace("-preview", "-beta"),
        preview.replace("gemini-marble", "copy-gemini-marble"),
    ):
        with pytest.raises(Invalid):
            cn.notes(feed(other), DAY, NOW)


def test_ambiguous_product_is_held_even_if_one_body_is_unusable():
    other = FEATURE.replace("Marble", "Stone").replace("marble", "stone")
    duplicate = FEATURE.replace("one", "<script>one</script>")
    data = feed(FEATURE + other + duplicate)
    (only,), held = cn.screen(data, DAY, NOW)
    assert held == 2 and only.product == "Gemini Stone"
    with pytest.raises(Invalid):
        cn.resolve_note(data, "Gemini Marble", "GA", ANNOUNCED, NOW)
    with pytest.raises(Invalid):
        cn.notes(feed(other + duplicate.replace("<strong>", "<strong hidden='true'>")), DAY, NOW)


def test_integration_requires_tool_and_model_id_in_same_paragraph():
    title = "Gemini Marble in CodeMender (Preview)"
    html = FEATURE.replace(TITLE, title).replace("Available as", "CodeMender supports")
    (note,) = cn.notes(feed(html), DAY, NOW)
    assert cn.resolve_note(feed(html), note.product, "Preview", ANNOUNCED, NOW)[2] == note.facts
    assert cn.notes(feed(html.replace("CodeMender", "OtherTool")), DAY, NOW) == ()
    for rejected in (
        html.replace("CodeMender supports", "Another service supports"),
        html.replace("CodeMender supports", "CodeMenderX supports"),
        html.replace("CodeMender supports", "CodeMender</p><p>Another service supports"),
        html.replace("gemini-marble", "gemini-marble-next"),
        html + html,
    ):
        with pytest.raises(Invalid):
            cn.notes(feed(rejected), DAY, NOW)


def garden(model="Opus", version="8.7", stage="General Availability (GA) in ", fast=True):
    title = f"Claude {model} {version}"
    slug = title.lower().replace(" ", "-").replace(".", "-")
    option = ', including support for fast mode (<code>"speed": "fast"</code>)' if fast else ""
    return f"""<h3>Feature</h3><p><strong>Anthropic's {title}</strong></p>
    <p><a href="https://example.invalid/model">{title}</a> (<code>{slug}</code>) is available in
    {stage}Model Garden{option}.</p>"""


def test_garden_requires_explicit_scope_and_keeps_model_qualifiers_separate():
    data = feed(FEATURE + garden() + garden("Sonnet", stage="", fast=False))
    assert [n.product for n in cn.notes(data, DAY, NOW)] == ["Gemini Marble"]
    (old, opus, sonnet), held = cn.screen(data, DAY, NOW, include_claude=True, include_heading=True)
    assert held == 0 and old.product == "Gemini Marble"
    assert opus.release == "GA" and "fast mode" in opus.facts[0]
    assert sonnet.release == "Available"
    assert sonnet.facts == (
        "Claude Sonnet 8.7 (claude-sonnet-8-7) is available in Model Garden.",
        sonnet.title,
    )
    assert cn.screen(data, DAY + timedelta(days=3), NOW, include_claude=True) == ((), 0)


@pytest.mark.parametrize(
    "bad",
    [
        garden().replace("opus-8-7", "opus-8-70"),
        garden().replace("is available", "is not available"),
        garden() + "<p>Restricted to invited customers.</p>",
        garden() + garden(stage="Public Preview in "),
    ],
)
def test_unverified_or_ambiguous_garden_does_not_displace_gemini(bad):
    (note,), held = cn.screen(feed(bad + FEATURE), DAY, NOW, include_claude=True)
    assert held and note.title == TITLE
