"""The sealed test inventory never contains real sources or expected model replies."""

import pytest
from test_cloud_notes import TITLE, feed
from test_development_regression import case
from test_discovery_pipeline import DATA, RELEASE

from pjt03.common.config import digest, encoded
from pjt03.discovery import cloud_notes
from pjt03.discovery.briefs import CHART, CHART_LICENSE, FIELDS, LISTINGS
from pjt03.evaluation.regression import inventory
from scripts import measure_supply_set as trial

DAY = "2026-12-04"


def _redate(raw):
    return (
        raw.replace(b"December 18", b"December 04")
        .replace(b"December_18", b"December_04")
        .replace(b"12-18T", b"12-04T")
    )


CLOUD = _redate(feed())
PRIMARY = "The new image model now accepts Japanese text input from all regions."
WEAK = "Routine operating system maintenance has finished this morning."
GENERAL = f"""<h2>Cloud AI</h2><h3>Feature</h3><p>{PRIMARY}</p>
<h2>Storage</h2><h3>Change</h3><p>{WEAK}</p>"""
GCP = (
    _redate(feed(GENERAL))
    .replace(cloud_notes.PAGE.encode(), b"https://docs.cloud.google.com/release-notes")
    .replace(cloud_notes.NAME.encode(), b"gcp-release-notes")
)
ROW = dict(
    RELEASE,
    day=DAY,
    lab="Mistral",
    source="https://mistral.ai/news/fiction-orchid/",
    note="Added a document import option",
    model="Orchid 1.1",
)
RULE = {"updates": ["a document import option"]}


def fixed():
    checksum = digest(
        encoded(
            [TITLE, "Available as gemini-marble in one region.", "See the release guide.", TITLE]
        )
    )
    product = dict(
        case(1, "product"), source="cloud", ref="Gemini Marble GA", input_sha256=checksum
    )
    record = dict(
        case(2, "product"),
        source="curve",
        ref=ROW["id"],
        input_sha256=digest(encoded({k: ROW[k] for k in FIELDS})),
    )
    general = dict(
        case(0, "product"), event="fixture-a", input_sha256=digest(encoded("Feature " + PRIMARY))
    )
    weak = dict(
        case(1, "product"),
        group="weak",
        event="fixture-b",
        input_sha256=digest(encoded("Change " + WEAK)),
    )
    items = [case(0), product, record, general, weak]
    return inventory(dict(cases=items, excluded=[]))


def run(*, manifest=None, cloud=CLOUD, curve=(ROW,), rule=RULE):
    return trial.measure(
        manifest or fixed(),
        gcp=GCP,
        cloud=cloud,
        curve=encoded(dict(DATA, releases=curve)),
        curve_rule=rule,
    )


def test_unchanged_source_required_before_counting():
    report = run()
    assert report["inventory"] == 5 and report["arxiv_out_of_scope"] == 1
    assert report["product_sources"] == dict(
        total=4, matched=4, missing=0, ambiguous=0, changed=0, before=1, after=3
    )
    assert report["by_group"]["product"]["after"] == 3
    assert report["by_group"]["weak"]["matched"] == 1
    assert report["by_group"]["weak"]["after"] == 0
    assert report["by_source"]["curve"]["after"] == 1
    assert all(s not in str(report) for s in ("demo-", TITLE, ROW["id"], ROW["note"]))


def test_invalid_manifest_fails_closed():
    modified = fixed()
    modified["cases"][0]["group"] = "weak"
    with pytest.raises(ValueError):
        run(manifest=modified)


def test_changes_are_visible_and_stay_in_denominator():
    report = run(
        cloud=CLOUD.replace(b"one region", b"two regions"),
        curve=[dict(ROW, id="other")],
    )
    assert report["by_source"]["cloud"]["changed"] == 1
    assert report["by_source"]["curve"]["missing"] == 1
    assert report["product_sources"]["total"] == 4
    assert report["product_sources"]["before"] == 0
    assert report["product_sources"]["after"] == 1


@pytest.mark.parametrize("rule", [None, {}, {**RULE, "revoked": True}])
def test_curve_requires_specific_rule(rule):
    counts = run(rule=rule)["by_source"]["curve"]
    assert counts["matched"] == 1 and counts["after"] == 0


def test_duplicate_curve_record_excluded():
    counts = run(curve=[ROW, ROW])["by_source"]["curve"]
    assert counts["ambiguous"] == 1 and counts["after"] == 0


def test_shared_source_link_is_not_a_standalone_record():
    other = dict(ROW, id="second-id", source=ROW["source"].rstrip("/"))
    counts = run(curve=[ROW, other])["by_source"]["curve"]
    assert counts["matched"] == 1 and counts["after"] == 0


def test_chart_listing_rule_requires_recognized_dataset():
    with pytest.raises(ValueError):
        run(rule={"format": LISTINGS})


@pytest.mark.parametrize(
    "note,expected",
    [
        ("A new image model with two available sizes.", True),
        ("A new image model is reportedly available.", False),
    ],
)
def test_chart_listing_uses_the_live_matcher(note, expected):
    data = dict(DATA, url=CHART, license=CHART_LICENSE, releases=[dict(ROW, note=note)])
    ((key, (_, eligible)),) = trial._records(encoded(data), {"format": LISTINGS}, {ROW["id"]})
    assert key == ("curve", DAY, ROW["id"])
    assert eligible is expected


def paper_data():
    papers = [case(0), dict(case(1, "weak"), primary="cs.CV")]
    manifest = inventory(dict(cases=[*papers, case(2, "product")], excluded=[]))
    sources = {
        row["event"]: dict(
            url="https://arxiv.org/abs/" + row["ref"],
            eligible_for_model=False,
            source_rechecked=row["primary"] == "cs.CV",
        )
        for row in papers
    }
    sources["demo-2"] = {}
    aliases = [
        dict(event=r["event"], canonical_url=sources[r["event"]]["url"][:-2]) for r in papers
    ]
    previous = [{key: case(9)[key] for key in ("event", "ref", "source", "input_sha256")}]
    receipt = trial.separation_check(dict(manifest=manifest, records=previous))
    return dict(
        manifest=manifest,
        sources=sources,
        development_papers=aliases,
        previous_records=previous,
        previous_check=receipt,
        baseline=trial._early_exclusion,
    )


def test_paper_category_comparison_never_implies_freshness():
    data = paper_data()
    report = trial.measure_papers(**data)
    assert report["rss_eligible"] is None
    assert report["subject_filter_only"] == dict(
        total=2,
        initial_only=1,
        previously_rechecked=1,
        before=1,
        after=1,
        changed=0,
        rechecked_before=0,
        rechecked_after=0,
    )
    assert report["by_group"]["weak"]["after"] == 0
    assert "demo-" not in str(report)
    # Test that a change in the previous rule is detected rather than copying a count.
    data["baseline"] = lambda *_: "excluded"
    compared = trial.measure_papers(**data)["subject_filter_only"]
    assert (compared["before"], compared["after"], compared["changed"]) == (0, 1, 1)


@pytest.mark.parametrize("bad", ["pin", "overlap", "permission", "lookup", "alias", "missing"])
def test_paper_comparison_checks_scope(bad):
    data = paper_data()
    if bad == "pin":
        data["previous_check"]["checked"] += 1
    elif bad == "overlap":
        data["previous_records"][0]["ref"] = case(0)["ref"]
    elif bad == "permission":
        data["sources"]["demo-0"]["eligible_for_model"] = True
    elif bad == "lookup":
        data["sources"]["demo-0"]["source_rechecked"] = "false"
    elif bad == "alias":
        data["development_papers"][0]["canonical_url"] += "v1"
    else:
        data["sources"].pop("demo-0")
    with pytest.raises(ValueError):
        trial.measure_papers(**data)
