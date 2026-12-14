"""Reproducible public-demo boundaries, independent of browser UI tooling."""

import json
from pathlib import Path
from re import findall, search

import pytest

from pjt03.common.config import ConfigError
from pjt03.editorial.selection import ROOT, TOPICS
from pjt03.entrypoints.preview import build, preview_data, render


def test_demo_runs_from_beginning_and_matches_python():
    page = build()
    found = search(r'<script id="sample" type="application/json">(.*?)</script>', page)
    data = json.loads(found[1])
    assert data["received"] == 7 and len(data["log"]) == 6 and len(data["first"]) == 3
    primary, deadline, other, later = data["cards"]
    assert [primary["topic"], deadline["topic"], other["topic"], later["topic"]] == [
        "K04",
        "K15",
        "K05",
        "K04",
    ]
    assert "quiz" not in deadline and "quiz" not in other
    assert len(primary["matrix"]) == 9
    assert len(primary["sources"]) == 2 and primary["matrix"]["01"]["after"] == "CLEARED"
    for key, row in primary["matrix"].items():
        if key != "01":
            assert (row["before"], row["after"], row["target"]) == (
                "WAITING",
                "READY",
                later["key"],
            )
    assert data["correction"] == dict(
        key=primary["key"], visible=[deadline["key"], other["key"]], direct=False, plan="NONE"
    )
    assert "connect-src 'none'" in page and not search(
        r"<(?:img|iframe|link|script)\s+[^>]*(?:href|src)=", page
    )
    assert "pjt03-private" not in page and "localStorage" not in page
    assert page == build()


def test_script_payload_stays_text():
    hostile = "</script><p id='untrusted'>data</p>"
    page = render({"value": hostile})
    assert hostile not in page
    assert (
        json.loads(search(r'<script id="sample" type="application/json">(.*?)</script>', page)[1])[
            "value"
        ]
        == hostile
    )


@pytest.mark.parametrize("purpose", ["candidate", "observe"])
def test_refuse_non_dev_even_for_export(make_run, purpose):
    r = make_run(purpose=purpose)
    with pytest.raises(ConfigError):
        preview_data(r.store)


def test_decision_definitions_follow_requirements():
    content = (Path(ROOT) / "docs" / "requirements.md").read_text()
    rows = findall(r"\| (K\d+) \| ([^|]+?) \| ([^|]+?) \| ([^|]+?) \|", content)
    assert len(rows) == 15
    for topic, lectures, decision, question in rows:
        assert TOPICS[topic] == {
            "lectures": [int(n) for n in findall(r"\d+", lectures)],
            "decision": decision,
            "question": question,
        }
