"""Characterization and regression tests pinning pre-#173 settings, sources, trial, and API behavior.

Covers normal, error, and boundary behaviors across:
1. Settings, pause/resume, revision conflicts, and manual vs standard operations API routes
   (``runtime.py``, ``console.py``, ``shared_api.py``, ``manual.py``, ``api.py``)
2. Information sources, feed rules, bulletin/record/garden grants, and revocations
   (``console.save_source``, ``feed_rules.py``, ``bulletin_updates.py``,
   ``record_updates.py``, ``cloud_updates.py``)
3. Trial enrollment, disclosure, and role-separation boundaries
   (``trial.py``, ``api.identity``, ``api.dispatch``)

Runs entirely on in-memory moto stores (no DynamoDB Local on port 8000).
"""

import json
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from manual_case import RUN, begin, current, pin
from test_early_operations import isolated as isolated
from test_operations import call, dispatch, registration, start, wake
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold
from pjt03.daily import early
from pjt03.daily.inbox import pk_for
from pjt03.daily.read_model import is_source_stopped, stop_pk
from pjt03.discovery import bulletins as bulletin_feeds
from pjt03.discovery import cloud_notes as cloud
from pjt03.operations import (
    api,
    bulletin_updates,
    cloud_updates,
    console,
    discovery,
    feed_rules,
    manual,
    record_updates,
    runtime,
    shared_run,
    trial,
)
from pjt03.operations.owner_window import Window
from pjt03.reader.contract import ApiError

FEED_RULE_BASE = dict(
    action="add",
    feed="https://lab.example.org/models/feed.xml",
    prefix="https://lab.example.org/models/",
    issuer="Example Lab",
    product="Rain",
    hub_org="ExampleOrg",
    interval=300,
    basis="https://lab.example.org/license",
    draft_basis="https://lab.example.org/rights",
    until="2026-12-27",
    confirmed=True,
)


def _configure_early_discovery(store):
    setup = store.get("SETUP", "READY")
    discovery.configure(
        setup,
        dict(
            routes=["durability"],
            metadata=True,
            search_bounds_verified=False,
            policy_id="test",
            min_interval_s=3600,
            until=millis(early.STOP),
        ),
    )
    store.commit(setup)
    return store.get("SETUP", "READY")


def _trial_config(day: str, subjects: list[str], **overrides) -> dict:
    labels = ["left", "middle", "right"]
    cfg = dict(
        day=day,
        subjects=subjects,
        course_only=True,
        questions=[
            dict(
                event=f"fiction-{i}",
                topic=topic,
                summary=f"summary-{i}",
                explanation=f"explanation-{i}",
                challenge=dict(situation=f"situation-{i}", choices=labels, reasons=labels),
                solution=dict(choice=0, reason=1, rationale=f"rationale-{i}", conditions=labels),
            )
            for i, topic in enumerate(
                ["practice", "K04", "K05", "K10"] + ["K04"] * 3 + ["K05"] * 3 + ["K10"] * 3
            )
        ],
        lookup=dict(
            target="Find second",
            items=[dict(entry_id="a", title="One"), dict(entry_id="b", title="Two")],
            correct="b",
        ),
    )
    cfg.update(overrides)
    return cfg


def _jwt_ctx(
    sub: str,
    *,
    token_use: str = "access",
    client_id: str = "client",
    iss: str = "issuer",
    scope: str = "openid",
    groups: object = "[readers]",
) -> dict:
    claims = dict(sub=sub, token_use=token_use, client_id=client_id, iss=iss, scope=scope)
    if groups is not None:
        claims["cognito:groups"] = groups
    return dict(authorizer=dict(jwt=dict(claims=claims)))


def _raw_event(
    path: str,
    *,
    method: str = "GET",
    user: str = "owner",
    groups: object = "[readers]",
    query: str = "",
    body: object = None,
    headers: dict | None = None,
    api_id: str = "example001",
    domain_name: str = "journal.example.org",
) -> dict:
    base_headers = {"content-type": "application/json"}
    if headers:
        base_headers.update(headers)
    ctx = dict(
        apiId=api_id,
        domainName=domain_name,
        http=dict(method=method),
        **_jwt_ctx(user, groups=groups),
    )
    return dict(
        requestContext=ctx,
        rawPath="/api/" + path,
        rawQueryString=query,
        headers=base_headers,
        body=json.dumps(body) if body is not None else "",
    )


# ---------------------------------------------------------------------------
# 1. Settings, pause/resume, revision conflicts, and API route boundaries
# ---------------------------------------------------------------------------


def test_install_state_toggle_revision_conflict_and_stale_tab(env, monkeypatch):
    store, clock = env

    # Before setup: desk has control=None, costs returns 403 FORBIDDEN.
    pre = call(env, "admin/desk")
    assert pre["control"] is None and pre["articles"] == []
    assert pre["metrics"]["budget_status"] is None
    with pytest.raises(ApiError) as exc:
        call(env, "admin/costs")
    assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")

    # Invalid prior states fail with INVALID_PRIOR.
    for bad_prior in (
        dict(blocked=True, active=False, next_allowed_at=0, retry_at=0),
        dict(blocked=False, active=True, next_allowed_at=0, retry_at=0),
        dict(blocked=False, active=False, next_allowed_at=-1, retry_at=0),
        dict(blocked=False, active=False, next_allowed_at=0, retry_at=True),
    ):
        with pytest.raises(Hold, match="INVALID_PRIOR"):
            call(env, "admin/setup", dict(registration(), prior=bad_prior))

    # Expired permit or permit beyond deployment deadline fails with INVALID_PERMISSION.
    expired_reg = registration()
    expired_reg["permit"]["expires_at"] = (clock.now() - timedelta(seconds=1)).isoformat()
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        call(env, "admin/setup", expired_reg)

    over_deadline_reg = registration()
    over_deadline_reg["permit"]["expires_at"] = "2027-02-27T00:00:00+00:00"
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        call(env, "admin/setup", over_deadline_reg)

    # Valid install starts paused at revision 1, sets STATE.next_allowed_at = max(next, retry).
    reg = registration()
    reg["prior"] = dict(blocked=False, active=False, next_allowed_at=100, retry_at=250)
    assert call(env, "admin/setup", reg) == {"ok": True}
    assert store.get(pk_for("daily"), "STATE")["next_allowed_at"] == 250
    desk1 = call(env, "admin/desk")
    assert desk1["control"]["enabled"] is False
    assert desk1["control"]["revision"] == 1

    # Re-installing fails with ALREADY_INITIALIZED.
    with pytest.raises(Hold, match="ALREADY_INITIALIZED"):
        call(env, "admin/setup", registration())

    # Toggle enable when LIVE_ENABLED != "true" is refused with PERMISSION_DENIED.
    monkeypatch.setenv("LIVE_ENABLED", "false")
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        call(env, "admin/control", dict(revision=1, enabled=True))
    monkeypatch.setenv("LIVE_ENABLED", "true")

    # Resume with revision=1 -> revision=2, enabled=True, AUDIT#1 written.
    assert call(env, "admin/control", dict(revision=1, enabled=True)) == {"ok": True}
    assert call(env, "admin/desk")["control"]["enabled"] is True
    assert call(env, "admin/desk")["control"]["revision"] == 2
    assert store.get("CONTROL", "AUDIT#1")["enabled"] is True

    # Stale tab repeating revision=1 (either enabled=True or enabled=False) -> REVISION_MISMATCH.
    for flag in (True, False):
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            call(env, "admin/control", dict(revision=1, enabled=flag))

    # Type mismatches on revision/enabled -> REVISION_MISMATCH.
    for bad in (
        dict(revision=True, enabled=False),
        dict(revision="2", enabled=False),
        dict(revision=2, enabled=0),
    ):
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            call(env, "admin/control", bad)

    # Concurrent update race during runtime.toggle raises Conflict (optimistic lock).
    orig_commit = store.commit

    def race_commit(*rows, **kwargs):
        monkeypatch.setattr(store, "commit", orig_commit)
        runtime.toggle(store, clock.now(), dict(revision=2, enabled=False))
        return orig_commit(*rows, **kwargs)

    monkeypatch.setattr(store, "commit", race_commit)
    with pytest.raises(Conflict):
        runtime.toggle(store, clock.now(), dict(revision=2, enabled=False))
    assert store.get("SETUP", "READY")["revision"] == 3
    assert "paused" in store.get("SETUP", "READY")

    # Tampered CONTROL/PERMISSION grant digest blocks resume with PERMISSION_DENIED.
    perm = store.get("CONTROL", "PERMISSION")
    perm["data"] = dict(perm["data"], policy_id="tampered")
    store.commit(perm)
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        call(env, "admin/control", dict(revision=3, enabled=True))

    # Revoked binding refuses any toggle with REVISION_MISMATCH.
    setup = store.get("SETUP", "READY")
    setup["revoked"] = True
    store.commit(setup)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        call(env, "admin/control", dict(revision=setup["revision"], enabled=False))


def test_paused_daily_state_visibility_vs_article_draft_and_send_refusals(env):
    call(env, "admin/setup", registration())
    # While paused: status endpoints (admin/desk, admin/costs, v1/session) remain readable.
    desk = call(env, "admin/desk")
    assert desk["control"]["enabled"] is False
    assert desk["articles"] == [] and desk["reviews"] == []
    assert "insights" not in desk and "inspection" not in desk
    assert desk["metrics"]["budget_status"] == "OK"
    assert call(env, "admin/costs")["total"]["ceiling"] == 1_000_000
    assert call(env, "v1/session") == {"role": "operator"}
    assert call(env, "v1/session", user="reader-1") == {"role": "reader"}

    # While paused: reading articles, operating on drafts, reporting, or running worker are refused.
    for path, body, user in (
        ("v1/news", None, "reader-1"),
        ("v1/news", None, "owner"),
        ("admin/report", None, "owner"),
        (
            "admin/decision",
            dict(id="a" * 64, version=1, action="reject", confirmed=True, reason="x"),
            "owner",
        ),
        (
            "admin/edit",
            dict(id="a" * 64, version=1, kind="article", changes={}, reason="x"),
            "owner",
        ),
        ("admin/inspection", dict(id="a" * 64), "owner"),
    ):
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            call(env, path, body, user=user)
    assert wake(env) == "DISABLED"

    # Source registration does not require active (unpaused) binding.
    assert call(
        env,
        "admin/source",
        dict(id="", revision=0, name="Paused Feed", url="https://example.org/rss", enabled=True),
    ) == {"ok": True}


def test_paused_manual_run_visibility_switch_and_refresh_boundaries(isolated, monkeypatch):
    base, clock = isolated
    clock.at = datetime(2027, 1, 12, 10, tzinfo=JST)
    run = begin(isolated, monkeypatch)
    # Pause via manual.switch; repeating pause is idempotent.
    rev_before = run.check(stopped=True)["revision"]
    stopped_setup = manual.switch(run.base, clock, "owner", RUN, enabled=False)
    assert "paused" in stopped_setup and stopped_setup["revision"] == rev_before + 1
    stopped_again = manual.switch(run.base, clock, "owner", RUN, enabled=False)
    assert stopped_again["revision"] == stopped_setup["revision"]

    # Wrong owner -> 403 FORBIDDEN; wrong run_id -> 409 RUN_CHANGED.
    with pytest.raises(ApiError) as err_owner:
        manual.switch(run.base, clock, "other-user", RUN, enabled=True)
    assert (err_owner.value.status, err_owner.value.code) == (403, "FORBIDDEN")
    with pytest.raises(ApiError) as err_run:
        manual.switch(run.base, clock, "owner", "0" * 32, enabled=True)
    assert (err_run.value.status, err_run.value.code) == (409, "RUN_CHANGED")

    # While paused: v1/session still answers with paused=True (even without x-manual-run),
    # whereas desk, costs, discovery, news, decision, and worker execute all fail closed.
    sess = call(isolated, "v1/session", run="")
    assert sess["run_id"] == RUN and sess["paused"] is True
    for path in ("admin/desk", "admin/costs", "admin/discovery", "v1/news"):
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            call(isolated, path)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        shared_run.execute(run)

    # Run.refresh() accepts ONLY rules + increasing revision on CURRENT.
    manual.switch(run.base, clock, "owner", RUN, enabled=True)
    fresh = current(isolated)
    stale_handle = current(isolated)
    _configure_early_discovery(base)  # unrelated plain store; now mutate manual setup via feed rule
    # Add a valid feed rule on fresh run -> bumps CURRENT.revision & CURRENT.rules.
    rule_id = feed_rules.manage(
        fresh,
        clock,
        dict(FEED_RULE_BASE, until="2027-01-20"),
    )
    assert rule_id
    # Before refresh, stale_handle.check() rejects with 409 UNAVAILABLE.
    with pytest.raises(ApiError) as err_stale:
        stale_handle.check()
    assert (err_stale.value.status, err_stale.value.code) == (409, "UNAVAILABLE")
    # refresh() updates stale_handle cleanly when only rules + revision changed.
    stale_handle.refresh()
    assert stale_handle.marker["revision"] == current(isolated).marker["revision"]

    # If a non-rules field (e.g. manual_now) changes on CURRENT, refresh() refuses with 409 UNAVAILABLE.
    before_move = current(isolated)
    shared_run.move(before_move, datetime(2027, 1, 12, 16, tzinfo=JST))
    with pytest.raises(ApiError) as err_non_rules:
        before_move.refresh()
    assert (err_non_rules.value.status, err_non_rules.value.code) == (409, "UNAVAILABLE")


def test_standard_daily_api_route_and_permission_boundaries(env):
    store, clock = env
    start(env)

    # Reader cannot access admin routes -> 403 FORBIDDEN.
    for path, body in (("admin/desk", None), ("admin/costs", None), ("admin/control", {})):
        with pytest.raises(ApiError) as exc:
            call(env, path, body, user="reader-1")
        assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")

    # Query strings on /api/admin/* -> 403 FORBIDDEN.
    with pytest.raises(ApiError) as exc:
        call(env, "admin/desk", query="foo=1")
    assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")

    # Unknown admin route or unsupported HTTP method -> 404 UNAVAILABLE.
    for method, path in (
        ("GET", "admin/unknown"),
        ("DELETE", "admin/desk"),
        ("POST", "admin/unknown"),
    ):
        with pytest.raises(ApiError) as exc:
            api.dispatch(store, clock, _raw_event(path, method=method, body={}), operator=True)
        assert (exc.value.status, exc.value.code) == (404, "UNAVAILABLE")

    # Wrong apiId -> 403 FORBIDDEN.
    with pytest.raises(ApiError) as exc:
        api.dispatch(store, clock, _raw_event("admin/desk", api_id="wrong-api"), operator=True)
    assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")

    # CSRF origin / sec-fetch-site checks on release/proposals and release/revisions.
    for path in ("admin/release/proposals", "admin/release/revisions"):
        for hdrs in (
            {"origin": "https://evil.example.net"},
            {"sec-fetch-site": "cross-site"},
        ):
            with pytest.raises(ApiError) as exc:
                api.dispatch(
                    store,
                    clock,
                    _raw_event(path, method="POST", body={}, headers=hdrs),
                    operator=True,
                )
            assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")

    # Probe IAM role: GET /api/probe/news allowed; POST denied (403).
    assert call(env, "probe/news", user="probe")["items"] == []
    with pytest.raises(ApiError) as exc:
        call(env, "probe/news", body={}, user="probe")
    assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")


def test_manual_and_early_api_route_and_permission_boundaries(isolated, monkeypatch):
    # Direct console.route in early mode: enforces strict early allowlist.
    early_store, early_clock = isolated
    for forbidden_early in (
        ("GET", "report"),
        ("GET", "results"),
        ("POST", "setup"),
        ("POST", "source"),
        ("POST", "trial"),
        ("POST", "withdraw"),
        ("POST", "trial/close"),
        # Without discovery_plan, discovery/* and release/* are also 403.
        ("GET", "discovery"),
        ("POST", "discovery/rules"),
        ("POST", "release/revoke"),
    ):
        with pytest.raises(ApiError) as exc:
            console.route(early_store, early_clock, forbidden_early[1], forbidden_early[0], {})
        assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")

    # Manual run API (shared_api) boundaries.
    early_clock.at = datetime(2027, 1, 12, 10, tzinfo=JST)
    begin(isolated, monkeypatch)

    # Allowed manual GET routes.
    desk = call(isolated, "admin/desk")
    assert desk["control"] is None and desk["settings_snapshot"]["enabled"] is True
    assert call(isolated, "admin/costs")["day"] == "2027-01-12"
    board = call(isolated, "admin/discovery")
    assert (
        board["can_register"] is False and board["can_draft"] is False and board["next_at"] is None
    )
    assert "draft_until" not in board and "rules_until" not in board

    # Disallowed manual routes -> 403 FORBIDDEN.
    for path, body in (
        ("admin/report", None),
        ("admin/results", None),
        ("admin/products/desk", None),
        ("admin/pilot/desk", None),
        ("admin/setup", {}),
        ("admin/control", {}),
        ("admin/source", {}),
        ("admin/discovery/primary", {}),
        ("admin/discovery/rules", {}),
        ("admin/release/revoke", {}),
        ("admin/resolve", {}),
        ("admin/trial", {}),
        ("admin/withdraw", {}),
        ("admin/trial/close", {}),
        ("v1/trial", None),
        ("v1/trial/responses", {}),
        ("v1/trial/withdraw", {}),
        ("probe/news", None),
    ):
        with pytest.raises(ApiError) as exc:
            dispatch(isolated, path, body)
        assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")


# ---------------------------------------------------------------------------
# 2. Information sources, feed rules, bulletin/record/garden grants & revokes
# ---------------------------------------------------------------------------


def test_save_source_validation_boundaries_and_revision_conflict(env, monkeypatch):
    store, _ = env
    start(env)

    # Create with 60-char pre-strip name (exact max) and verify surrounding spaces are stripped.
    max_name = "a" * 60
    call(
        env,
        "admin/source",
        dict(
            id="",
            revision=0,
            name=f"  {max_name[:56]}  ",
            url="https://example.org/feeds/news.xml",
            enabled=True,
        ),
    )
    (saved,) = call(env, "admin/desk")["sources"]
    assert len(saved["id"]) == 32 and saved["revision"] == 1
    assert saved["name"] == max_name[:56] and saved["enabled"] is True

    # Length is checked BEFORE stripping: 61 chars including spaces is rejected.
    with pytest.raises(ValueError):
        console.save_source(
            store,
            dict(
                id="",
                revision=0,
                name=f"  {max_name[:57]}  ",
                url="https://example.org/feeds/news.xml",
                enabled=True,
            ),
        )

    # Exact 60-char name accepted; 61-char name rejected.
    call(
        env,
        "admin/source",
        dict(
            id=saved["id"],
            revision=1,
            name=max_name,
            url="https://example.org/feeds/news.xml",
            enabled=False,
        ),
    )
    (updated,) = call(env, "admin/desk")["sources"]
    assert updated["revision"] == 2 and updated["name"] == max_name and updated["enabled"] is False

    # URL validation: query strings (both public_url-allowed and disallowed keys), non-https,
    # private/reserved TLDs, IP literals, non-443 ports, userinfo, fragment, whitespace, non-ASCII.
    for bad_url in (
        "https://example.org/rss.xml?feed=rss2",
        "https://example.org/rss.xml?token=secret",
        "http://example.org/rss.xml",
        "https://feed.invalid/rss.xml",
        "https://feed.localhost/rss.xml",
        "https://feed.local/rss.xml",
        "https://feed.internal/rss.xml",
        "https://feed.test/rss.xml",
        "https://feed.home.arpa/rss.xml",
        "https://127.0.0.1/rss.xml",
        "https://example.org:8443/rss.xml",
        "https://user@example.org/rss.xml",
        "https://example.org/rss.xml#top",
        "https://example.org/rss feed.xml",
        "https://example.org/日本語",
    ):
        with pytest.raises(ValueError):
            console.save_source(
                store, dict(id="", revision=0, name="Bad URL", url=bad_url, enabled=True)
            )

    # Trailing empty "?" is stripped by public_url before save_source checks `"?" in url`.
    console.save_source(
        store,
        dict(
            id="",
            revision=0,
            name="Empty Query Normalized",
            url="https://example.org/rss.xml?",
            enabled=True,
        ),
    )
    norm_row = next(
        r for r in call(env, "admin/desk")["sources"] if r["name"] == "Empty Query Normalized"
    )
    assert norm_row["url"] == "https://example.org/rss.xml"

    # Name & field validation: empty/blank, >60 chars, control chars, wrong types, extra keys.
    for bad_body in (
        dict(id="", revision=0, name="", url="https://example.org/a", enabled=True),
        dict(id="", revision=0, name="   ", url="https://example.org/a", enabled=True),
        dict(id="", revision=0, name="a" * 61, url="https://example.org/a", enabled=True),
        dict(id="", revision=0, name="line\nbreak", url="https://example.org/a", enabled=True),
        dict(id="", revision=0, name="tab\tchar", url="https://example.org/a", enabled=True),
        dict(id="", revision=0, name="nul\x00char", url="https://example.org/a", enabled=True),
        dict(id="", revision=0, name=123, url="https://example.org/a", enabled=True),
        dict(id="", revision=True, name="Ok", url="https://example.org/a", enabled=True),
        dict(id="", revision=0, name="Ok", url="https://example.org/a", enabled="true"),
        dict(id="", revision=0, name="Ok", url="https://example.org/a", enabled=True, extra=1),
    ):
        with pytest.raises(ValueError):
            console.save_source(store, bad_body)

    # Revision conflict & invalid id formats -> Hold("REVISION_MISMATCH").
    for bad_id, bad_rev in (
        (saved["id"], 1),  # stale revision (current is 2)
        ("0" * 32, 1),  # non-existent 32-hex id
        ("a" * 31, 0),  # malformed length
        ("A" * 32, 0),  # uppercase hex rejected
        ("", 1),  # empty id with non-zero revision
    ):
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            console.save_source(
                store,
                dict(
                    id=bad_id,
                    revision=bad_rev,
                    name="Stale",
                    url="https://example.org/feeds/news.xml",
                    enabled=True,
                ),
            )

    # Concurrent update race on SOURCES raises Conflict.
    orig_commit = store.commit

    def race_commit(*rows, **kwargs):
        monkeypatch.setattr(store, "commit", orig_commit)
        console.save_source(
            store,
            dict(
                id=saved["id"],
                revision=2,
                name="Winner",
                url="https://example.org/feeds/news.xml",
                enabled=True,
            ),
        )
        return orig_commit(*rows, **kwargs)

    monkeypatch.setattr(store, "commit", race_commit)
    with pytest.raises(Conflict):
        console.save_source(
            store,
            dict(
                id=saved["id"],
                revision=2,
                name="Loser",
                url="https://example.org/feeds/news.xml",
                enabled=False,
            ),
        )
    assert store.get("SOURCES", saved["id"])["name"] == "Winner"


def test_feed_rules_manage_duplicate_conflict_and_pinned_stop(isolated, monkeypatch):
    store, clock = isolated
    _configure_early_discovery(store)

    # 1) Plain early store: add, duplicate add, remove, duplicate remove, concurrent conflict.
    feed_rules.manage(store, clock, FEED_RULE_BASE)
    (rule_key,) = store.get("SETUP", "READY")["feed_rules"].keys()

    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        feed_rules.manage(store, clock, FEED_RULE_BASE)
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        feed_rules.manage(store, clock, dict(action="unknown"))

    # Concurrent SETUP revision change during remove raises Conflict.
    orig_commit = store.commit

    def race_commit(*rows, **kwargs):
        monkeypatch.setattr(store, "commit", orig_commit)
        setup = store.get("SETUP", "READY")
        orig_commit(setup)
        return orig_commit(*rows, **kwargs)

    monkeypatch.setattr(store, "commit", race_commit)
    with pytest.raises(Conflict):
        feed_rules.manage(store, clock, dict(action="remove", id=rule_key))

    feed_rules.manage(store, clock, dict(action="remove", id=rule_key))
    assert store.get("SETUP", "READY")["feed_rules"] == {}
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        feed_rules.manage(store, clock, dict(action="remove", id=rule_key))

    # Window store directly passed -> PURPOSE_DENIED.
    clock.at = datetime(2027, 1, 12, 10, tzinfo=JST)
    run = begin(isolated, monkeypatch)
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        feed_rules.manage(Window(store, RUN), clock, dict(FEED_RULE_BASE, until="2027-01-20"))

    # 2) Pinned manual Run: add -> syncs OWNER_SETUP, Scoped SETUP, CURRENT;
    #    stale Run rejected; remove works while paused and writes SOURCE# STOP.
    pinned = pin(isolated, monkeypatch, run)
    stale_run = current(isolated)
    rule_data = dict(FEED_RULE_BASE, until="2027-01-20")
    added_key = feed_rules.manage(pinned, clock, rule_data)
    assert added_key in pinned.base.get("SETUP", "READY")["feed_rules"]

    # Stale Run handle fails with 409 UNAVAILABLE.
    with pytest.raises(ApiError) as exc:
        feed_rules.manage(stale_run, clock, dict(action="remove", id=added_key))
    assert (exc.value.status, exc.value.code) == (409, "UNAVAILABLE")

    # Pausing blocks add and current(stopped=False), but remove still succeeds and writes
    # SOURCE# STOP on pinned ledger.
    manual.switch(pinned.base, clock, "owner", pinned.marker["run_id"], enabled=False)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        current(isolated)
    paused_run = manual.current(store, clock, "owner", stopped=True)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        feed_rules.manage(
            paused_run,
            clock,
            dict(
                rule_data,
                feed="https://lab.example.org/models/other.xml",
            ),
        )
    removed_key = feed_rules.manage(paused_run, clock, dict(action="remove", id=added_key))
    assert removed_key == added_key
    assert is_source_stopped(paused_run.base, added_key, pk=stop_pk(paused_run)) is True

    # Duplicate remove on pinned run fails with PERMISSION_CHANGED.
    refreshed_paused = manual.current(store, clock, "owner", stopped=True)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        feed_rules.manage(refreshed_paused, clock, dict(action="remove", id=added_key))


def test_bulletin_record_and_garden_grants_add_revoke_and_stop(isolated, monkeypatch):
    store, clock = isolated
    _configure_early_discovery(store)

    # --- 1) bulletin_updates.add / revoke on plain early store ---
    for bad_kwargs in (
        dict(name="gcp", checked=False, owner_approved=True),
        dict(name="gcp", checked=True, owner_approved=False),
        dict(name="nonexistent", checked=True, owner_approved=True),
    ):
        with pytest.raises(Hold, match="PERMISSION_DENIED"):
            bulletin_updates.add(store, clock, **bad_kwargs)

    b_key = bulletin_updates.add(store, clock, "gcp", checked=True, owner_approved=True)
    # Duplicate bulletin add -> INVALID_PERMISSION.
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        bulletin_updates.add(store, clock, "gcp", checked=True, owner_approved=True)
    # Feed rule with the same bulletin feed URL is blocked.
    _, gcp_feed, gcp_prefix = bulletin_feeds.FEEDS["gcp"]
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        feed_rules.manage(
            store,
            clock,
            dict(FEED_RULE_BASE, feed=gcp_feed, prefix=gcp_prefix),
        )
    # Revoke with mismatched key fails closed and keeps the grant.
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        bulletin_updates.revoke(store, "gcp", key="0" * 64)
    assert "gcp" in store.get("SETUP", "READY")["bulletin_grants"]
    assert bulletin_updates.revoke(store, "gcp", key=b_key) == b_key
    # Duplicate revoke -> PERMISSION_CHANGED.
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        bulletin_updates.revoke(store, "gcp")

    # --- 2) record_updates.add_model_grant / revoke ---
    now_ms = millis(clock.now())
    until_ms = millis(early.STOP)
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        record_updates.add_model_grant(
            store,
            issued_at=now_ms,
            until=until_ms,
            terms_and_robots_checked=False,
            release_day_verified=True,
            owner_approved=True,
        )
    r_key = record_updates.add_model_grant(
        store,
        issued_at=now_ms,
        until=until_ms,
        terms_and_robots_checked=True,
        release_day_verified=True,
        owner_approved=True,
    )
    # Overlapping active record grant -> PERMISSION_DENIED.
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        record_updates.add_model_grant(
            store,
            issued_at=now_ms + 1,
            until=until_ms,
            terms_and_robots_checked=True,
            release_day_verified=True,
            owner_approved=True,
        )
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        record_updates.revoke(store, "not-hex64")
    assert record_updates.revoke(store, r_key) == r_key
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        record_updates.revoke(store, r_key)

    # --- 3) cloud_updates.add_garden / revoke_garden on pinned manual Run ---
    clock.at = datetime(2027, 1, 12, 10, tzinfo=JST)
    run = begin(isolated, monkeypatch)
    pinned = pin(isolated, monkeypatch, run)

    # Register cloud_notes feed rule first on pinned run.
    cloud_rule_key = feed_rules.manage(
        pinned,
        clock,
        dict(
            action="add",
            feed=cloud.FEED,
            prefix="https://docs.cloud.google.com/gemini-enterprise-agent-platform/",
            issuer=cloud.ISSUER,
            product="Gemini",
            hub_org="",
            interval=300,
            basis=cloud.BASIS,
            draft_basis=cloud.DRAFT_BASIS,
            until="2027-01-20",
            confirmed=True,
        ),
    )

    pinned = current(isolated)
    # Unknown rule key or malformed key -> INVALID_PERMISSION.
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        cloud_updates.add_garden(pinned, "not-hex")
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        cloud_updates.add_garden(pinned, "f" * 64)

    g_digest = cloud_updates.add_garden(pinned, cloud_rule_key)
    stale_after_add = pinned
    pinned = current(isolated)

    # Duplicate add_garden -> INVALID_PERMISSION; stale handle -> 409 UNAVAILABLE.
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        cloud_updates.add_garden(pinned, cloud_rule_key)
    with pytest.raises(ApiError) as exc:
        cloud_updates.revoke_garden(stale_after_add)
    assert (exc.value.status, exc.value.code) == (409, "UNAVAILABLE")

    # Revoke writes SOURCE# STOP on pinned ledger, preventing re-adding the exact same garden grant.
    assert cloud_updates.revoke_garden(pinned) == g_digest
    pinned = current(isolated)
    assert is_source_stopped(pinned.base, g_digest, pk=stop_pk(pinned)) is True
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        cloud_updates.revoke_garden(pinned)
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        cloud_updates.add_garden(pinned, cloud_rule_key)

    # Also verify bulletin & record revokes write SOURCE# STOP on pinned manual run.
    pb_key = bulletin_updates.add(pinned, clock, "workers", checked=True, owner_approved=True)
    pinned = current(isolated)
    assert bulletin_updates.revoke(pinned, "workers", key=pb_key) == pb_key
    pinned = current(isolated)
    assert is_source_stopped(pinned.base, pb_key, pk=stop_pk(pinned)) is True

    pr_key = record_updates.add_model_grant(
        pinned,
        issued_at=millis(clock.now()),
        until=millis(clock.now() + timedelta(days=5)),
        terms_and_robots_checked=True,
        release_day_verified=True,
        owner_approved=True,
    )
    pinned = current(isolated)
    assert record_updates.revoke(pinned, pr_key) == pr_key
    pinned = current(isolated)
    assert is_source_stopped(pinned.base, pr_key, pk=stop_pk(pinned)) is True


# ---------------------------------------------------------------------------
# 3. Trial enrollment, disclosure, and role-separation boundaries
# ---------------------------------------------------------------------------


def test_identity_jwt_claims_and_role_separation_daily(env):
    store, clock = env
    start(env)

    p1 = str(uuid4())
    # Invalid JWT claims fail closed with 403 FORBIDDEN.
    for bad_ctx in (
        _jwt_ctx(""),
        _jwt_ctx("   "),
        _jwt_ctx(p1, token_use="id"),
        _jwt_ctx(p1, client_id="other-client"),
        _jwt_ctx(p1, iss="https://wrong.issuer"),
        _jwt_ctx(p1, scope="profile email"),
        _jwt_ctx(p1, groups=[]),
        _jwt_ctx(p1, groups="[other]"),
        _jwt_ctx(p1, groups=None),
    ):
        with pytest.raises(ApiError) as exc:
            api.identity(store, bad_ctx)
        assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")

    # Owner is always "operator" even with no groups; readers group works as list or bracketed str.
    assert api.identity(store, _jwt_ctx("owner", groups=[])) == ("owner", "operator")
    assert api.identity(store, _jwt_ctx(p1, groups=["readers"])) == (p1, "reader")
    assert api.identity(store, _jwt_ctx(p1, groups="[readers]")) == (p1, "reader")

    # Enrolling p1 in trial promotes identity to "trial" even when JWT still carries [readers].
    day = clock.now().astimezone(JST).date().isoformat()
    call(env, "admin/trial", dict(config=_trial_config(day, [p1])))
    assert api.identity(store, _jwt_ctx(p1, groups=["readers"])) == (p1, "trial")
    assert api.identity(store, _jwt_ctx(p1, groups=[])) == (p1, "trial")


def test_identity_early_mode_denies_non_owner(isolated):
    early_store, _ = isolated
    p1 = str(uuid4())
    assert api.identity(early_store, _jwt_ctx("owner", groups=[])) == ("owner", "operator")
    with pytest.raises(ApiError) as exc:
        api.identity(early_store, _jwt_ctx(p1, groups=["readers"]))
    assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")


def test_trial_registration_rejection_and_role_isolation_across_endpoints(env, monkeypatch):
    store, clock = env
    start(env)
    today = clock.now().astimezone(JST).date()
    day = today.isoformat()
    p1, p2, outsider = str(uuid4()), str(uuid4()), str(uuid4())

    # 1) console.route rejects OWNER_SUB (even when OWNER_SUB is a valid UUID) and non-UUID subjects.
    owner_uuid = str(uuid4())
    monkeypatch.setenv("OWNER_SUB", owner_uuid)
    with pytest.raises(ValueError):
        call(env, "admin/trial", dict(config=_trial_config(day, [owner_uuid])), user=owner_uuid)
    for bad_sub in ("not-a-uuid", p1.upper(), 12345):
        with pytest.raises(ValueError):
            call(env, "admin/trial", dict(config=_trial_config(day, [bad_sub])), user=owner_uuid)
        with pytest.raises(ValueError):
            call(env, "admin/withdraw", dict(subject=bad_sub), user=owner_uuid)
    monkeypatch.setenv("OWNER_SUB", "owner")

    # 2) trial.install input boundaries: empty, >6 subjects, duplicates, course_only=False,
    #    past start date, wrong question count -> 400 INVALID_INPUT.
    for bad_cfg in (
        _trial_config(day, []),
        _trial_config(day, [str(uuid4()) for _ in range(7)]),
        _trial_config(day, [p1, p1]),
        _trial_config(day, [p1], course_only=False),
        _trial_config((today - timedelta(days=1)).isoformat(), [p1]),
        _trial_config(day, [p1], questions=_trial_config(day, [p1])["questions"][:12]),
    ):
        with pytest.raises(ApiError) as exc:
            call(env, "admin/trial", dict(config=bad_cfg))
        assert (exc.value.status, exc.value.code) == (400, "INVALID_INPUT")

    # Install valid cohort [p1, p2]; duplicate install returns 409 STALE_PRESENTATION.
    assert call(env, "admin/trial", dict(config=_trial_config(day, [p1, p2]))) == {"ok": True}
    with pytest.raises(ApiError) as exc:
        call(env, "admin/trial", dict(config=_trial_config(day, [p1, p2])))
    assert (exc.value.status, exc.value.code) == (409, "STALE_PRESENTATION")

    # 3) Role separation across endpoints:
    assert call(env, "v1/session", user=p1) == {"role": "trial"}
    assert call(env, "v1/session", user=outsider) == {"role": "reader"}
    assert call(env, "v1/session", user="owner") == {"role": "operator"}

    # Trial user: can access GET v1/trial, denied on v1/news, admin/*, and v1/trial with query.
    step0 = call(env, "v1/trial", user=p1)
    assert step0["kind"] == "consent"
    for path, body, query in (
        ("v1/news", None, ""),
        ("v1/trial", None, "extra=1"),
        ("admin/desk", None, ""),
        ("admin/control", {}, ""),
    ):
        with pytest.raises(ApiError) as exc:
            call(env, path, body, user=p1, query=query)
        assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")

    # Trial withdraw rejects non-empty body with 400 INVALID_INPUT.
    with pytest.raises(ApiError) as exc:
        call(env, "v1/trial/withdraw", dict(reason="extra"), user=p1)
    assert (exc.value.status, exc.value.code) == (400, "INVALID_INPUT")

    # Reader and operator cannot access any /api/v1/trial* endpoint -> 403 FORBIDDEN.
    for actor in (outsider, "owner"):
        for path, body in (
            ("v1/trial", None),
            ("v1/trial/responses", {}),
            ("v1/trial/withdraw", {}),
        ):
            with pytest.raises(ApiError) as exc:
                call(env, path, body, user=actor)
            assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")
    # Reader CAN access v1/news.
    assert call(env, "v1/news", user=outsider)["items"] == []

    # Direct trial.step / trial.withdraw for unenrolled subject -> 404 UNAVAILABLE.
    with pytest.raises(ApiError) as exc:
        trial.step(store, clock, outsider)
    assert (exc.value.status, exc.value.code) == (404, "UNAVAILABLE")
    with pytest.raises(ApiError) as exc:
        trial.withdraw(store, clock, outsider)
    assert (exc.value.status, exc.value.code) == (404, "UNAVAILABLE")

    # 4) After withdrawal, p1 remains enrolled (never falls back to reader!) and gets 404 on trial
    #    and 403 on v1/news even with [readers] group.
    assert call(env, "v1/trial/withdraw", {}, user=p1) == {"withdrawn": True}
    assert trial.enrolled(store, p1) is True
    assert call(env, "v1/session", user=p1, groups="[readers]") == {"role": "trial"}
    with pytest.raises(ApiError) as exc:
        call(env, "v1/trial", user=p1)
    assert (exc.value.status, exc.value.code) == (404, "UNAVAILABLE")
    with pytest.raises(ApiError) as exc:
        call(env, "v1/news", user=p1, groups="[readers]")
    assert (exc.value.status, exc.value.code) == (403, "FORBIDDEN")

    # 5) Outside the 0..7 day window, active participant p2 gets 404 UNAVAILABLE.
    clock.advance(8 * 86400)
    with pytest.raises(ApiError) as exc:
        call(env, "v1/trial", user=p2)
    assert (exc.value.status, exc.value.code) == (404, "UNAVAILABLE")
