"""An overlap can suppress a second draft but never grants source rights."""

import pytest

from pjt03.operations.release_identity import announcement_key, coverage_key, covered

REPORT = dict(
    draft=True,
    official="https://weekly.example.org/rain",
    source_kind="report",
    source_name="Weekly",
    issuer="Lab",
    product="Rain Cloud",
    release="1.0",
    date="2026-12-18",
    change="Lab launches Rain Cloud 1.0",
)
OTHER = dict(
    REPORT,
    official="https://press.example.org/release",
    source_name="Press",
    date="2026-12-19",
    change="Lab、Rain Cloud 1を発表",
    release="1",
)
OFFICIAL = dict(
    draft=True,
    official="https://lab.example.org/cloud",
    issuer="Lab",
    product="Rain Cloud",
    release="1.0",
    date="2026-12-17",
    change="Introducing Rain Cloud 1.0",
)


@pytest.mark.parametrize("first,second", [(REPORT, OTHER), (REPORT, OFFICIAL), (OFFICIAL, REPORT)])
def test_report_overlap_without_transferring_approval(first, second):
    assert announcement_key(first) != announcement_key(second)
    assert covered(second, set(), [first])
    assert covered(second, {coverage_key(first)})
    assert not covered(dict(second, draft=False), {coverage_key(first)}, [first])
    assert not covered(second, {announcement_key(first)})
    assert not covered(second, set(), [dict(first, draft=False)])


@pytest.mark.parametrize(
    "patch",
    [
        dict(issuer="Other"),
        dict(product="Rain Cloud Pro"),
        dict(release="1.01"),
        dict(release="GA"),
        dict(release="Preview"),
        dict(release="Introducing Rain Cloud"),
        dict(change=""),
    ],
)
def test_version_overlap_needs_a_declared_numeric_match(patch):
    assert not covered(dict(OTHER, **patch), {coverage_key(REPORT)}, [REPORT])


def test_preserve_distinct_first_party_updates_and_ignore_incomplete_records():
    next_update = dict(OFFICIAL, official=OFFICIAL["official"] + "-update", date="2026-12-20")
    assert not covered(next_update, {coverage_key(OFFICIAL)}, [OFFICIAL])
    assert coverage_key(dict(OFFICIAL, release="Preview")) is None
    assert not covered(REPORT, set(), [dict(official=OFFICIAL["official"], draft=True)])
