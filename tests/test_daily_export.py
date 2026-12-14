"""T11: private metadata only, with a real inbox backed by Moto and a fixture feed."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest
from moto import mock_aws
from test_daily_harvest import issue, item

from pjt03.adapters.dynamo import Store, create_fixture_table
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.adapters.feed_http import HttpsFeed
from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START
from pjt03.common.config import DailyLedger, digest, encoded
from pjt03.daily.export import candidate_input
from pjt03.daily.harvest import EXTENDED_END, HarvestError
from pjt03.daily.inbox import collect
from pjt03.daily.policy import read_permit
from pjt03.editorial.paper_pilot import TERMS
from pjt03.editorial.selection import Hold
from pjt03.evaluation.demo import observation
from pjt03.evaluation.sampling import comparison, sample_order

START = CANDIDATE_START + timedelta(hours=18)
EXCLUDED = digest(encoded(("source", "https://arxiv.org/abs/2612.00002")))


@pytest.fixture
def inbox(monkeypatch):
    monkeypatch.setattr(DailyLedger, "fetch_enabled", False)
    with mock_aws():
        client = fixture_client()
        store = Store(client, DailyLedger("candidate"))
        create_fixture_table(client, store.table)
        yield store


def grant(tmp_path, extended=False):
    path = tmp_path / "test-policy.json"
    path.write_bytes(
        encoded(
            dict(
                policy_id="mock",
                purpose="candidate",
                source="arxiv_cs_cl",
                basis=TERMS,
                expires_at=(EXTENDED_END + timedelta(days=3)).isoformat(),
                fetch=True,
                metadata=True,
                extended=extended,
                excluded_event_ids=[EXCLUDED],
            )
        )
    )
    return read_permit(path, "candidate")


def test_candidate_projection_and_versioned_exclusions(tmp_path, inbox, monkeypatch):
    permit = grant(tmp_path)

    def feed(self, source, headers):
        return issue(
            *(
                item(START, paper=paper, version=v)
                for paper in ("2612.00001", "2612.00002")
                for v in (1, 2)
            ),
            at=START,
        )

    monkeypatch.setattr(HttpsFeed, "get", feed)
    collect(inbox, START, purpose="candidate", grant=permit.grant)
    data = candidate_input(inbox, permit, CANDIDATE_END)
    assert data["excluded_count"] == 2
    assert [r["version_id"] for r in data["candidates"]] == ["2612.00001v1", "2612.00001v2"]
    serial = json.dumps(data)
    for token in (
        "Fictional",
        "description_hash",
        "facts",
        "title",
        "2612.00002",
        EXCLUDED,
        permit.grant,
    ):
        assert token not in serial
    assert "compare" not in data
    order = sample_order(dict(data, compare=comparison(observation())))
    assert order["exclusions"]["duplicate"] == 1
    assert order["rows"][0]["canonical_url"] == "https://arxiv.org/abs/2612.00001"
    data["development"] = data["candidates"][:1]
    assert not sample_order(dict(data, compare=comparison(observation())))["rows"]


def test_export_fails_closed_on_misuse_revocation_or_expiry(tmp_path, inbox):
    permit = grant(tmp_path)
    with pytest.raises(HarvestError, match="PURPOSE_DENIED"):
        candidate_input(inbox, replace(permit, purpose="daily"), START)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        candidate_input(inbox, permit, EXTENDED_END + timedelta(days=3))
    permit.path.write_text("{}")
    with pytest.raises(Hold):
        candidate_input(inbox, permit, START)


def test_extended_candidates_and_recheck(tmp_path, inbox, monkeypatch):
    permit = grant(tmp_path, extended=True)
    at = CANDIDATE_END + timedelta(hours=18)
    monkeypatch.setattr(HttpsFeed, "get", lambda *a: issue(item(at), at=at))
    collect(inbox, at, purpose="candidate", grant=permit.grant, extended=True)
    data = candidate_input(inbox, permit, EXTENDED_END)
    assert data["extended"] and len(data["candidates"]) == 1
    with pytest.raises(HarvestError):
        candidate_input(inbox, permit, START)

    def revoke(*a):
        permit.path.write_text("{}")
        return []

    monkeypatch.setattr("pjt03.daily.export.candidate_metadata", revoke)
    with pytest.raises(Hold):
        candidate_input(inbox, permit, EXTENDED_END)
