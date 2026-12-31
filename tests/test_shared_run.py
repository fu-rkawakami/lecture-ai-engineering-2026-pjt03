"""Exercise the real daily worker and routes under a separately controlled clock."""

from datetime import timedelta

import pytest
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import call, mock_services
from test_operations import env as env

from pjt03.common.rehearsal import rehearsal
from pjt03.daily.desk import minute
from pjt03.operations import manual, shared_run
from pjt03.reader.contract import ApiError


def current(env):
    return manual.current(*env, "owner")


def test_daily_clock_cycle(isolated, monkeypatch):
    base, clock = isolated
    clock.advance(8 * 86400)
    shared_run.start(*isolated, "owner")
    day = manual.START
    shared_run.move(current(isolated), minute(day, 16))
    run = current(isolated)
    store, sim, _ = shared_run.session(run)
    calls = mock_services((store, sim), monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert shared_run.execute(run)["state"] == "DONE"
    assert shared_run.execute(run)["state"] == "DUPLICATE"
    assert calls == ["rss", "select", "article", "check", "question"]
    (draft,) = call(isolated, "admin/desk")["articles"]
    assert draft["question"]
    assert not call(isolated, "v1/news")["items"]
    call(
        isolated,
        "admin/decision",
        dict(
            id=draft["id"],
            version=draft["version"],
            action="approve_both",
            confirmed=True,
            confirmed_article_format="legacy",
            reason="照合済み",
        ),
    )
    assert not call(isolated, "v1/news")["items"]
    target = day + timedelta(days=1)
    assert manual.advance(*isolated, "owner", target)["state"] == "PUBLISHED"
    assert len(call(isolated, "v1/news")["items"]) == 1
    with pytest.raises(ApiError):
        manual.advance(*isolated, "owner", target)
    shared_run.move(current(isolated), minute(target, 7, 15))
    assert shared_run.execute(current(isolated))["state"] == "OK"
    assert not call(isolated, "admin/desk")["articles"][0]["facts"]
    assert not list(base.query("NEWS", ""))
    assert not list(base.query("ISSUE", ""))
    assert not list(base.query("MONITOR", ""))
    assert not rehearsal.get()


def test_legacy_cutover_requires_matching_revision_and_retains_marker(isolated):
    from pjt03.common.config import digest, encoded
    from pjt03.daily import early
    from pjt03.operations import runtime

    base, clock = isolated
    permit = runtime.active(base, clock.now())
    base.commit(
        dict(
            pk=manual.KEY[0],
            sk=manual.KEY[1],
            owner=digest(encoded("owner")),
            run_id="0" * 32,
            grant=permit.grant,
            day=manual.START.isoformat(),
            expires_at=min(permit.until // 1000, int(early.STOP.timestamp())),
        ),
        active_grant=permit.grant,
    )
    prior = base.get(*manual.KEY)
    for path in ("admin/desk", "admin/products/desk", "v1/session", "v1/news"):
        with pytest.raises(ApiError) as exc:
            call(isolated, path)
        assert exc.value.status == 403
    with pytest.raises(ApiError) as exc:
        manual.advance(*isolated, "owner", manual.START + timedelta(days=1))
    assert exc.value.status == 409
    for rev in (None, 0, True):
        with pytest.raises(ApiError):
            shared_run.start(*isolated, "owner", replace_revision=rev)
        assert base.get(*manual.KEY) == prior
    shared_run.start(*isolated, "owner", replace_revision=prior["revision"])
    assert base.get("OWNER_PRODUCTS", "ARCHIVE#" + prior["run_id"])["marker"] == prior
    assert call(isolated, "v1/session")["shared_daily"] is True
    assert call(isolated, "admin/desk")["shared_daily"] is True
    run = current(isolated)
    assert prior["run_id"] != run.marker["run_id"]
    assert run.marker["expires_at"] <= prior["expires_at"]
    with pytest.raises(ApiError):
        shared_run.move(run, minute(run.day + timedelta(days=1), 16))
    with pytest.raises(ApiError):
        manual.advance(*isolated, "owner", run.day + timedelta(days=2))
    store, _, _ = shared_run.session(run)
    shared_run.move(run, minute(run.day, 16))
    with pytest.raises(ApiError):
        store.commit(dict(pk="STATS", sk="late"))
    assert not base.get(store.partition("STATS"), "late")
    with pytest.raises(ApiError):
        shared_run.move(current(isolated), minute(run.day, 15))


def test_real_deadline_and_revocation_with_frozen_business_clock(isolated):
    from pjt03.daily.retention import expire

    base, clock = isolated
    clock.advance(8 * 86400)
    shared_run.start(*isolated, "owner")
    run = current(isolated)
    store, sim, _ = shared_run.session(run)
    expires = int(sim.now().timestamp()) + 1
    store.commit(dict(pk="CACHE", sk="sample", expires_at=expires))
    physical = base.get(store.partition("CACHE"), "sample")
    assert physical["expires_at"] == run.marker["expires_at"] > clock.now().timestamp() > expires
    assert store.get("CACHE", "sample")["expires_at"] == expires
    expire(store, minute(run.day, 1))
    assert not store.get("CACHE", "sample")
    setup = base.get("SETUP", "READY")
    setup["primary_approvals"] = ["live"]
    base.commit(setup)
    assert shared_run.session(run)[0].get("SETUP", "READY")["primary_approvals"] == []
    setup["bulletin_grants"] = {}
    base.commit(setup)
    with pytest.raises(ApiError):
        shared_run.session(run)
    clock.advance(3 * 86400)
    with pytest.raises(ApiError):
        current(isolated)


def test_missing_archives_and_auth_never_open_live_connections(isolated, monkeypatch):
    from test_daily_harvest import issue

    from pjt03.adapters import models
    from pjt03.common.config import Hold
    from pjt03.daily import early
    from pjt03.daily.harvest import HarvestError, fetch
    from pjt03.discovery.primary import Invalid, safe_get
    from pjt03.operations import runtime
    from pjt03.operations.shared_io import Inputs
    from pjt03.operations.shared_io import isolated as replay
    from pjt03.run_control.costs import ROUTES

    shared_run.start(*isolated, "owner")
    shared_run.move(current(isolated), minute(manual.START, 16))
    run = current(isolated)
    store, sim, _ = shared_run.session(run)
    at = sim.now()
    until = early.STOP

    def fail(*args, **kwargs):
        pytest.fail("live access")

    monkeypatch.setattr(runtime, "client", fail)
    url = "https://example.org/source"
    with replay(store, sim, None):
        with pytest.raises(Hold):
            runtime.credential("google")
        with pytest.raises(Invalid):
            safe_get(url, (url,))
        with pytest.raises(HarvestError):
            fetch(at, start=at - timedelta(days=1), end=at + timedelta(hours=8), purpose="early")
    assert rehearsal.get() is None
    with pytest.raises(Hold):
        shared_run.execute(run, inputs=Inputs(as_of=at + timedelta(seconds=1), until=until))
    assert not list(store.query("SCHEDULED", ""))
    inputs = Inputs(
        as_of=at,
        until=until,
        feeds={early.URL: issue(ir(at=at), at=at)},
        documents={url: b"fixture"},
        send=lambda r, b: models.WireReply(200, {}),
    )
    with replay(store, sim, inputs):
        assert safe_get(url, (url,)) == b"fixture"
        assert (
            len(
                fetch(
                    at, start=at - timedelta(days=1), end=at + timedelta(hours=8), purpose="early"
                )
            )
            == 1
        )
        assert runtime.credential("google") == "isolated-transport"
        assert models._send_http(ROUTES["select"], {}, b"{}", fail).status == 200
    assert rehearsal.get() is None
