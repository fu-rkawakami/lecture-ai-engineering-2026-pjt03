"""Deny untrusted configuration and preserve the privacy boundary at the entry point."""

from dataclasses import replace
from pathlib import Path

import pytest

from pjt03.adapters.feed_http import HttpsFeed
from pjt03.common.config import LOCAL_ENDPOINT, ConfigError, Settings, load_sources
from pjt03.entrypoints.collect import dispatch


def test_zero_live_sources():
    assert load_sources(Path("config/sources.json").read_bytes()) == ()


@pytest.mark.parametrize("raw", [b"{}", b"[{}]", b"[null]", b"[false]", b"not-json"])
def test_invalid_config(raw):
    with pytest.raises(ConfigError):
        load_sources(raw)


@pytest.mark.parametrize(
    "changes",
    [
        {"feed_url": "http://example.invalid"},
        {"feed_url": "https://user@example.invalid/rss"},
        {"source_id": "#SRC"},
        {"enabled": "true"},
        {"hours_jst": (0, 0)},
        {"hours_jst": (18, 0), "min_interval_s": 21601},
        {"min_interval_s": 0},
        {"reviewed_on": "2026-02-30"},
        {"allow_body": True},
        {"allow_description": True},
    ],
)
def test_source_rejects_permissive_defaults(source, changes):
    with pytest.raises(ConfigError):
        replace(source, **changes)


@pytest.mark.parametrize(
    "delta",
    [
        {"enabled": False},
        {"allow_fetch": False},
        {"allow_metadata": False},
        {"policy_id": None},
        {"expires_at": 1},
        {"reviewed_on": "2030-01-01"},
    ],
)
def test_unauthorized_source_no_connection(make_run, delta, monkeypatch):
    r = make_run()
    r.source = replace(r.source, **delta)
    monkeypatch.setattr(r.store, "get", lambda *args: pytest.fail("unexpected DB call"))
    assert r.tick().reason == "SOURCE_DISABLED"
    assert not r.transport.requests


def test_environment_is_explicit():
    env = {"PJT03_ENV": "local", "PJT03_PURPOSE": "observe", "PJT03_DDB_ENDPOINT": LOCAL_ENDPOINT}
    assert not Settings.from_env(env).fetch_enabled
    with pytest.raises(ConfigError):
        Settings.from_env(dict(env, PJT03_ENV="course"))
    with pytest.raises(ConfigError):
        Settings.from_env(dict(env, PJT03_DDB_ENDPOINT="https://example.invalid"))
    with pytest.raises(ConfigError):
        Settings.from_env(dict(env, PJT03_FETCH_ENABLED="true"))
    flags = dict(env, PJT03_FETCH_ENABLED="true", PJT03_LOCAL_OBSERVE="true")
    assert Settings.from_env(flags).fetch_enabled
    with pytest.raises(ConfigError):
        Settings.from_env(dict(flags, PJT03_PURPOSE="candidate"))
    with pytest.raises(ConfigError):
        Settings.from_env(dict(env, PJT03_PURPOSE="compare"))


def test_policy_binds_url_and_permissions(source):
    transport = HttpsFeed({source.policy_id: source.fingerprint})
    for change in ({"feed_url": "https://other.example.invalid"}, {"allow_body_hash": True}):
        with pytest.raises(ConfigError):
            transport.get(replace(source, **change), {})


@pytest.mark.parametrize(
    "event",
    [
        {},
        None,
        [],
        {"scheduled_at": None},
        {"scheduled_at": "2026-12-29T18:00"},
        {"scheduled_at": "2026-12-29T09:00:00Z", "feed_url": "private"},
        {"scheduled_at": "2026-12-29T09:05:00Z"},
    ],
)
def test_invalid_event(event, make_run):
    r = make_run()
    result = dispatch(event, r.collector, (r.source,))
    assert result["reason"] == "INVALID_EVENT"
    assert not r.transport.requests


def test_do_not_expose_errors(make_run, monkeypatch, capsys, caplog):
    r = make_run()
    secret = "DO_NOT_DISPLAY_FIXTURE_999"

    def unexpected(*args):
        raise RuntimeError(secret)

    monkeypatch.setattr(r.transport, "get", unexpected)
    output = dispatch({"scheduled_at": "2026-12-29T09:00:00Z"}, r.collector, (r.source,))
    assert output["results"][0]["reason"] == "UNEXPECTED"
    logs = capsys.readouterr()
    assert secret not in repr(output) + logs.err + logs.out + caplog.text


def test_untrusted_body_not_in_dynamo_or_result(make_run, xml):
    from pjt03.adapters.feed_http import Reply

    marker = "DO_NOT_STORE_THIS_ARTICLE"
    payload = xml.replace(b"<item>", b"<item><description>" + marker.encode() + b"</description>")
    r = make_run(Reply(200, payload))
    result = dispatch({"scheduled_at": "2026-12-29T09:00:00Z"}, r.collector, (r.source,))
    stored = r.store.client.scan(TableName=r.store.table)["Items"]
    assert marker not in repr(stored) + repr(result)
    assert ".invalid" not in repr(result)
    assert all("CONTENT" not in record["pk"]["S"] for record in stored)
