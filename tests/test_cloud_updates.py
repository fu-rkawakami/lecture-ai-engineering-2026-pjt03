"""Fictional entries, no network or real releases."""

import json
from datetime import date

import pytest
from defusedxml.common import DefusedXmlException

from scripts import check_cloud_updates as check

DAY = date(2026, 12, 18)
ANCHOR = "#December_15_2026"
ITEM = f"""<entry>
    <title>December 15, 2026</title>
    <id>{check.IDENTITY}{ANCHOR}</id>
    <updated>2026-12-15T00:00:00-08:00</updated>
    <link rel="alternate" href="{check.PAGE}{ANCHOR}"/>
    <content type="html"><![CDATA[
      <h3>Feature</h3><p>A <strong>fictional</strong> model</p>
      <h3>Security</h3><p>Unrelated note</p>
      <h3>Announcement</h3><p>Example product</p>
      <h3>Feature</h3><p hidden>Internal</p><table><tr><td><p>Other</p></td></tr></table>
    ]]></content>
</entry>"""


def feed(item):
    return f"""<feed xmlns="{check.ATOM[1:-1]}"><id>{check.IDENTITY}</id>
      <link rel="self" href="{check.FEED}"/>{item}</feed>""".encode()


def test_daily_group_is_split_and_text_never_exported():
    result = check.inspect(feed(ITEM), DAY)
    assert result["entries"] == 1 and result["eligible_sections"] == 2
    assert result["recent"] == [dict(day="2026-12-15", sections=2, url=check.PAGE + ANCHOR)]
    assert "fictional" not in json.dumps(result)
    assert check.inspect(feed(ITEM), date(2026, 12, 19))["recent"] == []
    assert check.inspect(feed(ITEM), date(2026, 12, 15))["recent"] == []


@pytest.mark.parametrize(
    "data",
    [
        feed(ITEM + ITEM),
        feed(ITEM.replace(check.PAGE, "https://example.invalid")),
        feed(ITEM.replace("December 15", "December 13")),
        feed(ITEM.replace("-08:00", "")),
        feed(ITEM).replace(check.FEED.encode(), b"https://other.invalid"),
        b" " * (check.LIMIT + 1),
        b"<!DOCTYPE feed>" + feed(ITEM),
    ],
)
def test_bad_input_cannot_count_as_empty(data):
    with pytest.raises((ValueError, DefusedXmlException)):
        check.inspect(data, DAY)
