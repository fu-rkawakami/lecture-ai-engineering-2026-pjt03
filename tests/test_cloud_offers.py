"""Synthetic Atom headings. No captured release text."""

import pytest
from test_cloud_notes import DAY, NOW, feed

from pjt03.discovery import cloud_notes as cloud
from pjt03.discovery.types import Invalid

JOINT = """<h3>Feature</h3><p>Decisions API and Gemini Pebble 9 (Preview)</p>
<p>The <a href="https://example.invalid/">Decisions API</a> and Gemini Pebble 9
(<code>gemini-pebble-9</code>) are available in Preview on the Gemini platform.</p>
<ul><li>Subject to regional restrictions.</li></ul>"""
INLINE = """<h3>Announcement</h3><p>Gemini Pebble 9 (<code>gemini-pebble-9</code>)
is available in General Availability (GA) on the Gemini platform
on the global endpoint (<code>locations/global</code>).</p>
<p>Gemini Pebble 9 supports the new output format.</p>"""


def read(html):
    return cloud.notes(feed(html), DAY, NOW, include_heading=True)


def test_separate_stages_and_preserve_qualifiers():
    assert not cloud.notes(feed(JOINT + INLINE), DAY, NOW)
    one, two = read(JOINT + INLINE)
    assert one.product == two.product == "Gemini Pebble 9"
    assert (one.release, two.release) == ("Preview", "GA")
    assert one.facts[1].endswith("regional restrictions.")
    assert one.title == one.facts[-1] and "global" not in " ".join(one.facts)
    assert two.title == two.facts[0] and "locations/global" in two.title
    assert len(two.facts) == 2


@pytest.mark.parametrize(
    "invalid",
    [
        JOINT.replace("pebble-9", "pebble-91"),
        JOINT.replace("in Preview", "in GA"),
        JOINT.replace("The <a", "Not the <a"),
        JOINT.replace(" and Gemini Pebble 9\n", "</p><p>Gemini Pebble 9\n"),
        JOINT.replace("<li>", "<li><img/>"),
        INLINE.replace("pebble-9", "pebble-99"),
        INLINE.replace("9 supports", "90 supports"),
        INLINE.replace("supports", "does not support"),
        INLINE + "<p>" + "x" * 3200 + "</p>",
        INLINE + "<h3>Feature</h3><p>Gemini Pebble 9 (GA)</p><p>Try gemini-pebble-9.</p>",
    ],
)
def test_reject_mismatch_hidden_scope_or_overlapping_alias(invalid):
    with pytest.raises(Invalid):
        read(invalid)
