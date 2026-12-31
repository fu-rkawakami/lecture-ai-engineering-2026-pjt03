"""A discovery link is not evidence. Approved secondary sources keep their own attribution."""

import json

import pytest
from test_discovery_pipeline import FEED, URL
from test_early_discovery import services
from test_early_operations import isolated as isolated
from test_feed_rules import PATH, RULE
from test_operations import call, wake
from test_operations import env as env
from test_operations_discovery import proposal

from pjt03.common.attribution import SECONDARY
from pjt03.common.config import Hold
from pjt03.daily import early, quality
from pjt03.discovery.cloud_notes import FEED as ATOM
from pjt03.operations import discovery
from pjt03.operations.release_identity import covered

MEDIA = "架空の技術通信"


@pytest.mark.parametrize(
    "kind, recurring",
    [("report", False), ("model_card", False), ("release_record", False), ("report", True)],
)
def test_secondary_to_publication(isolated, monkeypatch, kind, recurring):
    store, clock = isolated
    _, get, _ = services(isolated, monkeypatch)
    if recurring:
        reply = get.side_effect

        def decorated(url, allowed, **kwargs):
            body = reply(url, allowed, **kwargs)
            if url == FEED:
                return body.replace(
                    b"Rain 1.0", b"Lab launches Rain Cloud 1.0 with new features"
                ).replace(
                    b"<![CDATA[",
                    b'<![CDATA[<p><img src="https://media.example.org/photo" alt="IGNORE_THUMB" /></p>',
                )
            return body

        get.side_effect = decorated
    seen = set()
    request = discovery.Journal.editorial_inputs

    def inspect(self, event, stage, **kwargs):
        prompt, payload = request(self, event, stage, **kwargs)
        if event.lead.url == URL:
            assert "発表元が公開した単独の発表" not in prompt
            assert "出所を示す" in prompt
            data = json.loads(payload)["source_data"]
            assert (data["kind"], data["publisher"]) == (SECONDARY[kind], MEDIA)
            assert data["vendor"] == ("Lab" if recurring else "Example")
            if stage == "article":
                assert "短報" not in prompt and "450〜600" in prompt
                assert ("課金単位を補わない" in prompt) == (kind == "release_record")
            if recurring:
                assert data["title"].startswith("Lab launches Rain Cloud 1.0")
                assert b"IGNORE_THUMB" not in payload
                if stage == "select":
                    assert "新規性" in prompt
            seen.add(stage)
        return prompt, payload

    monkeypatch.setattr(discovery.Journal, "editorial_inputs", inspect)
    assert wake(isolated) == "WAITING"
    view = call(isolated, "admin/discovery")
    fields = dict(source_name=MEDIA, source_kind=kind)
    if recurring:
        call(
            isolated,
            PATH,
            dict(RULE, product="Rain Cloud", hub_org="", report_headlines=True, **fields),
        )
        (rule,) = call(isolated, "admin/discovery")["rules"]
        assert rule["source_kind"] == kind and rule["source_name"] == MEDIA
    else:
        data = dict(
            proposal(view),
            date="2026-12-16",
            feed="",
            draft=True,
            draft_basis=RULE["draft_basis"],
            **fields,
        )
        call(isolated, "admin/discovery/primary", data)
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    assert get.call_count == 4 and get.call_args.args[0] == (FEED if recurring else URL)
    (article,) = [a for a in call(isolated, "admin/desk")["articles"] if a.get("source") == MEDIA]
    assert {"select", "article", "check"} <= seen
    assert article["source_kind"] == kind
    assert not call(isolated, "v1/news")["items"]
    row = store.get("NEWS", article["id"])
    rights = row["release"]["rights"]
    assert rights["source_kind"] == kind
    assert row["judge_profile"] == quality.profile(
        release=True, source_kind=kind, edition=clock.at.date()
    )
    call(
        isolated,
        "admin/decision",
        dict(
            id=article["id"],
            version=article["version"],
            action="approve_both",
            confirmed=True,
            confirmed_article_format="legacy",
            reason="資料の照合済み",
        ),
    )
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "PUBLISHED"
    (card,) = call(isolated, "v1/news")["items"]
    assert card["source_names"] == [MEDIA]
    detail = call(isolated, "v1/news/" + card["entry_id"])
    assert detail["article"] == card
    assert detail["sources"] == [dict(issuer=MEDIA, kind=kind, published="2026-12-16", url=URL)]
    if recurring:
        call(isolated, PATH, dict(action="remove", id=rule["id"]))
        assert not call(isolated, "v1/news")["items"]


def test_binding_and_rejection(isolated, monkeypatch):
    services(isolated, monkeypatch)
    assert wake(isolated) == "WAITING"
    view = call(isolated, "admin/discovery")
    data = dict(proposal(view), date="2026-12-16")
    for fields in (
        dict(source_kind="report", source_name=MEDIA, feed="https://huggingface.co/models"),
        dict(source_kind="report", source_name=MEDIA, feed="https://example.org/search"),
        dict(source_kind="report"),
        dict(source_name=MEDIA),
        dict(source_kind="official", source_name=MEDIA),
        dict(source_kind="search", source_name=MEDIA),
        dict(source_kind="report", source_name=" "),
        dict(source_kind="report", source_name=MEDIA, feed=ATOM),
    ):
        with pytest.raises(Hold):
            call(isolated, "admin/discovery/primary", {**data, **fields})
        with pytest.raises(Hold):
            call(isolated, PATH, {**RULE, **fields})
    report = dict(data, source_kind="report", source_name=MEDIA, draft=True)
    official = dict(data, official="https://vendor.example/news", draft=True)
    assert covered(report, set(), [official])
    assert not covered(dict(report, issuer="Other"), set(), [official])
    refs = {key: ("web_search", key) for key in data["ids"]}
    req = dict(data, reviewed="2026-12-16", expires=1893456000000)
    assert (
        len(
            {
                discovery._approval({**req, **fields}, refs).fingerprint
                for fields in (
                    {},
                    dict(source_kind="report", source_name=MEDIA),
                    dict(source_kind="report", source_name="別の媒体"),
                    dict(source_kind="model_card", source_name=MEDIA),
                )
            }
        )
        == 4
    )
