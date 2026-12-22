"""Replay by release date, with no real clock, publication, grant or network."""

import json
import runpy
import subprocess
import sys
from datetime import date
from types import SimpleNamespace

import pytest
from test_discovery_pipeline import DATA, RELEASE

from pjt03.discovery.board import project
from pjt03.discovery.pipeline import Batch
from pjt03.discovery.runs import Result
from pjt03.discovery.types import Hit, Invalid
from pjt03.editorial.selection import ROOT
from pjt03.operations.candidate_view import mark_candidates, progress

SCRIPT = ROOT / "scripts/replay_discovery.py"
replay = runpy.run_path(str(SCRIPT))["replay"]
FIRST = date(2026, 12, 1)
URL = "https://mistral.ai/news/example-2"
HUB = "mistralai/Example-2.0"
MODEL = Hit("hf_hub", HUB, HUB, "https://huggingface.co/" + HUB)


def announcement(key, day, url=URL):
    return Hit("durability", key, "Example 2.0", url, kind="primary", day=day, signal="Mistral AI")


def test_current_snapshot_never_suggests_tomorrow_or_counts_repeats_as_new():
    hits = [
        announcement("a", "2026-11-30"),
        announcement("b", "2026-12-02"),
        announcement("c", "2026-12-02"),
        announcement("d", None),
    ]
    stats = replay(hits, date(2026, 12, 4), FIRST, date(2026, 12, 6))
    assert [row["candidates"] for row in stats["days"]] == [1, 3, 2, 2]
    assert [row["releases"] for row in stats["days"]] == [0, 2, 0, 0]
    assert stats["missing_days"] == 2 and stats["undated_in_snapshot"] == 1
    assert stats["official_links"] == 2 and stats["distinct_urls"] == 1
    assert replay([], FIRST, date(2026, 12, 4), date(2026, 12, 6))["missing_days"] == 3
    assert replay(hits, FIRST, FIRST, FIRST)["after_cutoff_in_snapshot"] == 2
    for invalid in ([announcement("bad", "20261202")], hits[:1] * 2, [MODEL]):
        with pytest.raises(Invalid):
            replay(invalid, FIRST, FIRST, FIRST)


def test_cli_outputs_counts_without_source_text():
    raw = dict(DATA, releases=[dict(RELEASE, source=URL, lab="Mistral AI", model="Example 2.0")])
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--start", "2027-02-07", "--end", "2027-02-08"],
        input=json.dumps(raw),
        text=True,
        capture_output=True,
        check=True,
    )
    assert json.loads(result.stdout)["official_links"] == 1
    assert "Example" not in result.stdout and URL not in result.stdout


@pytest.mark.parametrize("day,linked", [("2026-12-03", True), ("2026-11-30", False)])
def test_candidate_dashboard_has_only_same_issue_hints(day, linked):
    curve = announcement("a", day)
    batch = Batch(
        tuple(Result(h.route, "slot", "DONE", 1, (h,)) for h in (MODEL, curve)), (), {}, {}, 0
    )
    report = project(batch, date(2026, 12, 4), ("durability", "hf_hub"))
    mark_candidates(
        report["items"], batch, SimpleNamespace(), day=date.fromisoformat(report["day"])
    )
    hub = next(i for i in report["items"] if i["routes"] == ["hf_hub"])
    assert hub.get("publisher_reference") == (URL if linked else None)
    assert all(i["reason"] == "EVIDENCE_REQUIRED" and not i["verified"] for i in report["items"])
    result = progress({"view": report}, [], set(), set(), set())
    assert result["evidence"] == result["drafted"] == 0
    if linked:
        assert result["reasons"]["Hub・既出または初検出の対象外"] == 1
        hub["first_seen"] = True
        assert progress({"view": report}, [], set(), set(), set())["reasons"] == {
            "Hub・公式発表との対応を確認": 1,
            "公式リンク候補・資料の確認待ち": 1,
        }


@pytest.mark.parametrize("title,hint", [("Example 2.0", True), ("Llama 2.0", False)])
def test_web_citation_and_chart_on_same_url_keep_independent_origins(title, hint):
    search = Hit("web_search", URL, title, URL, position=(0, 2))
    release = announcement("latest", "2026-12-01")
    batch = Batch(
        tuple(Result(h.route, "slot", "DONE", 1, (h,)) for h in (search, release)), (), {}, {}, 0
    )
    report = project(batch, date(2026, 12, 2), ("durability", "web_search"))
    mark_candidates(
        report["items"], batch, SimpleNamespace(), day=date.fromisoformat(report["day"])
    )
    web = next(i for i in report["items"] if i["routes"] == ["web_search"])
    curve = next(i for i in report["items"] if i["routes"] == ["durability"])
    assert web["cited"] and bool(web.get("publisher_hint")) == hint
    assert "cited" not in curve and curve["publisher_hint"] == "Mistral"


@pytest.mark.parametrize(
    "path, issuer",
    [
        ("www.shopify.com/news/new-tool", "Shopify"),
        ("www.aboutamazon.com/news/retail/new-tool", "Amazon"),
        ("blog.github.com/changelog/new-tool", "GitHub"),
        ("news.cognizant.com/new-tool", "Cognizant"),
        ("openai.com/is-IS/index/new-tool/", "OpenAI"),
        ("www.anthropic.com/claude-opus-5-6-and-sonnet-5-6", "Anthropic"),
        ("www.shopify.com/newsroom/new-tool", None),
        ("news.cognizant.com.example.org/new-tool", None),
        ("www.anthropic.com/claude-opus", None),
        ("huggingface.co/google/new-tool", None),
    ],
)
def test_review_hosts_are_cited_hints_only(path, issuer):
    from pjt03.discovery.publishers import recognized_issuer

    url = "https://" + path
    hit = Hit("web_search", url, "New tool", url, position=(0, 2))
    batch = Batch((Result("web_search", "slot", "DONE", 1, (hit,)),), (), {}, {}, 0)
    report = project(batch, date(2026, 12, 2), ("web_search",))
    mark_candidates(
        report["items"], batch, SimpleNamespace(), day=date.fromisoformat(report["day"])
    )
    (row,) = report["items"]
    assert row.get("publisher_hint") == issuer
    assert not row["verified"] and row["reason"] == "EVIDENCE_REQUIRED"
    if issuer:
        assert not recognized_issuer(url)
    assert progress({"view": report}, [], set(), set(), set())["evidence"] == 0


@pytest.mark.parametrize(
    "routes,cited",
    [(["web_search"], False), (["hf_hub"], True), (["durability", "web_search"], True)],
)
def test_review_issuer_requires_single_origin_and_current_citation(routes, cited):
    from pjt03.operations.candidate_view import cited_web_issuer

    row = dict(url="https://news.cognizant.com/sample", title="Sample", routes=routes, cited=cited)
    assert not cited_web_issuer(row)
