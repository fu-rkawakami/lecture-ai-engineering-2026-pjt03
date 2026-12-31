"""Reproducible public-demo boundaries, independent of browser UI tooling."""

import json
from re import search

import pytest

from pjt03.common.config import ConfigError
from pjt03.editorial.selection import LECTURES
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
    assert len(primary["sources"]) == 2
    assert primary["announced"] == "12月1日" and later["announced"] == "12月8日"
    assert data["clock"]["week"] == "12月9日（水）"
    (mismatch,) = (x for x in data["log"] if x["reason"] == "NUMBER_MISMATCH")
    assert "20件" in mismatch["detail"] and "200件" in mismatch["detail"]
    assert sum(f["micros"] for f in data["fees"]) == 124690
    assert sum(r["inspect"] for r in data["log"]) == 1
    assert primary["proof"] == [[0, 1], [0, 1]] and primary["approved"]
    for card in (primary, later):
        a, b = card["quiz"]["answer"]
        for pair, result in card["matrix"].items():
            assert (result["choice"], result["reason"]) == (pair[0] == str(a), pair[1] == str(b))
        assert card["matrix"][f"{a}{b}"]["after"] == "CLEARED"
        assert sum("同じ" in c for c in card["quiz"]["choices"]) >= 2
    for row in primary["matrix"].values():
        if not (row["choice"] and row["reason"]):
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


def test_daily_selection_uses_only_thirteen_lectures():
    from test_paper_pilot import manifest, papers

    from pjt03.editorial.paper_pilot import edit_events, inputs, load_batch

    rows = papers()
    event = load_batch(rows, manifest(rows))[0]
    sent = []

    def invoke(source, stage, **fields):
        assert stage == "select"
        prompt, data = inputs(source, stage, daily=True, **fields)
        sent.append(json.loads(data))
        assert "複数工程の判断の関係自体が主題" in prompt
        return dict(
            primary=None,
            relation=None,
            strength="該当なし",
            reason="接点がない。",
            evidence=None,
            condition=None,
            deadline=None,
            deadline_evidence=None,
            proximity="低",
        )

    (result,) = edit_events([event], "fixture", None, invoke, refill=False, six=True)
    assert result["status"] == "EXCLUDED"
    (payload,) = sent
    assert set(payload) == {"source_data", "lectures"}
    assert payload["lectures"] == LECTURES
    assert set(LECTURES) == {str(n) for n in range(1, 14)}
