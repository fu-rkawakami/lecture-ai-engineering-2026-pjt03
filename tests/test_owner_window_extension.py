"""Offline tests for Issue #40 (1): single-use append-only Window session extension."""

from datetime import UTC, datetime, timedelta

import pytest
from test_daily_harvest import issue
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import call, mock_services
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict, pack
from pjt03.adapters.models import WireReply
from pjt03.common.clock import JST, millis, slot_id, utc
from pjt03.common.config import Hold, OperationsLedger, Source, digest, encoded
from pjt03.daily import early
from pjt03.daily.desk import Desk, minute
from pjt03.daily.policy import (
    OWNER_EXTENSION_POLICY,
    OWNER_EXTENSION_STOP,
    OWNER_POLICY,
    OWNER_STOP,
)
from pjt03.operations import discovery, manual, runtime, shared_io, shared_run, worker
from pjt03.operations.owner_window import (
    EXTENSION_KEY,
    Window,
    active_extension,
    deadline_for,
    extend_session,
    parse_extension_permit,
    prepare,
)
from pjt03.reader.contract import ApiError
from pjt03.run_control.costs import SOL, Budget, Usage, owner_window_supply

RUN_ID = "b" * 32


def _make_extension_permit(
    store: Window,
    *,
    owner: str = "owner",
    run_id: str | None = None,
    base_grant: str | None = None,
    base_expires_at: str | None = None,
    expires_at: str | None = None,
    issued_at: str | None = None,
    policy_id: str = OWNER_EXTENSION_POLICY,
    purpose: str = "early",
    scope: str = "owner_window_session",
) -> dict:
    setup = store.get("SETUP", "READY")
    return dict(
        policy_id=policy_id,
        purpose=purpose,
        scope=scope,
        owner=digest(encoded(owner)),
        run_id=store.run_id if run_id is None else run_id,
        base_grant=setup["grant"] if base_grant is None else base_grant,
        base_expires_at=OWNER_STOP.isoformat() if base_expires_at is None else base_expires_at,
        expires_at=OWNER_EXTENSION_STOP.isoformat() if expires_at is None else expires_at,
        issued_at=(OWNER_STOP - timedelta(days=3)).isoformat() if issued_at is None else issued_at,
    )


@pytest.fixture
def window_env(isolated, monkeypatch):
    base, clock = isolated
    clock.at = datetime(2026, 12, 29, 10, 0, tzinfo=JST)
    monkeypatch.setenv("OWNER_WINDOW_ID", RUN_ID)
    store = Window(base)
    data = dict(
        base.get("CONTROL", "PERMISSION")["data"],
        policy_id=OWNER_POLICY,
        expires_at=OWNER_STOP.isoformat(),
        limit_micro_usd=3_500_000,
        google_paid=False,
    )
    routes = dict(
        routes=["durability"],
        metadata=True,
        policy_id="test",
        until=millis(OWNER_STOP),
        min_interval_s=3600,
        search_bounds_verified=False,
    )
    prepare(store, clock, "owner", permit_data=data, routes=routes, bulletins=[])
    clock.at += timedelta(seconds=1)
    shared_run.start(store, clock, "owner")
    return store, clock


def _write_raw_extension(store: Window, item: dict) -> None:
    store.client.put_item(
        TableName=store.table,
        Item=pack(dict(item, pk=store.partition(EXTENSION_KEY[0]), sk=EXTENSION_KEY[1])),
    )


def _draft_and_approve(isolated, window_env, monkeypatch, *, approve: bool = True):
    store, clock = window_env
    day = manual.START
    shared_run.move(manual.current(store, clock, "owner"), minute(day, 18, 3))
    run = manual.current(store, clock, "owner")
    monkeypatch.setattr(discovery, "discover", lambda d, day_, papers: papers())
    monkeypatch.setattr(
        discovery,
        "collect_releases",
        lambda d, day_, events: ([], {}, {e.event_id: ["arxiv"] for e in events}),
    )
    monkeypatch.setattr(discovery, "finish_batch", lambda *a, **kw: 0)
    monkeypatch.setattr(discovery, "verify_pending", lambda *a, **kw: None)
    scoped, sim, _ = shared_run.session(run)
    mock_services((scoped, sim), monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert shared_run.execute(run)["state"] in ("DONE", "PARTIAL")
    (draft,) = call(isolated, "admin/desk")["articles"]
    if approve:
        call(
            isolated,
            "admin/decision",
            dict(
                id=draft["id"],
                version=draft["version"],
                action="approve_both",
                confirmed=True,
                confirmed_article_format="legacy",
                reason="ok",
            ),
        )
    return draft["id"]


def _migrate_five_rows(store: Window, ext) -> None:
    prefix = f"SIM#{store.run_id}#"
    migrated_base_setup = store.get("SETUP", "READY")
    migrated_base_setup["expires_at"] = ext.expires_at
    new_rules = digest(encoded(shared_run._rules(migrated_base_setup)))
    for pk, sk, extra in (
        (store.partition("SETUP"), "READY", {}),
        (store.partition("CONTROL"), "PERMISSION", {}),
        (prefix + "SETUP", "READY", {}),
        (prefix + "CONTROL", "PERMISSION", {}),
        (store.partition("SETUP"), "OWNER_RUN", {"rules": new_rules}),
    ):
        item = store.client.get_item(
            TableName=store.table, Key=pack(dict(pk=pk, sk=sk)), ConsistentRead=True
        )["Item"]
        item["expires_at"] = {"N": str(ext.expires_at)}
        for k, v in extra.items():
            item[k] = {"S": v}
        store.client.put_item(TableName=store.table, Item=item)


@pytest.mark.parametrize("delta", [timedelta(seconds=1), timedelta(milliseconds=1)])
def test_activation_before_old_expiry_succeeds_and_is_append_only(isolated, window_env, delta):
    base, _ = isolated
    store, clock = window_env
    setup_before = store.get("SETUP", "READY")
    marker_before = store.get("SETUP", "OWNER_RUN")
    control_before = store.get("CONTROL", "PERMISSION")
    base_setup_before = base.get("SETUP", "READY")

    clock.at = OWNER_STOP - delta
    permit = _make_extension_permit(store)
    ext = extend_session(store, clock, "owner", extension_permit=permit)
    assert ext.revision == 1
    assert ext.extended_until == utc(OWNER_EXTENSION_STOP)
    assert ext.expires_at == int(OWNER_EXTENSION_STOP.timestamp())
    assert ext.owner == digest(encoded("owner"))
    assert ext.run_id == RUN_ID
    assert ext.base_grant == setup_before["grant"]

    # Append-only: existing session/setup/control/scheduled rows stay untouched.
    assert store.get("SETUP", "READY") == setup_before
    assert store.get("SETUP", "OWNER_RUN") == marker_before
    assert store.get("CONTROL", "PERMISSION") == control_before
    assert base.get("SETUP", "READY") == base_setup_before

    # Stored physically under SIM#<run_id>#OWNER_CONTROL / SESSION_EXTENSION.
    raw = store.get(*EXTENSION_KEY)
    assert raw["revision"] == 1
    assert raw["expires_at"] == int(OWNER_EXTENSION_STOP.timestamp())
    assert raw["extended_until"] == "2027-01-10T15:00:00+00:00"
    assert raw["until_ms"] == millis(OWNER_EXTENSION_STOP)


@pytest.mark.parametrize("delta", [timedelta(0), timedelta(seconds=1)])
def test_activation_at_or_after_old_expiry_rejected_no_resurrection(window_env, delta):
    store, clock = window_env
    clock.at = OWNER_STOP + delta
    permit = _make_extension_permit(store)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        extend_session(store, clock, "owner", extension_permit=permit)
    assert not store.get(*EXTENSION_KEY)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        manual.current(store, clock, "owner")


def test_upper_bound_and_utc_comparison_strict(isolated, window_env):
    store, clock = window_env
    clock.at = OWNER_STOP - timedelta(hours=1)
    # Naive datetime rejected.
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        extend_session(
            store,
            clock,
            "owner",
            extension_permit=_make_extension_permit(store, expires_at="2027-01-10T15:00:00"),
        )
    # issued_at in the future rejected.
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        extend_session(
            store,
            clock,
            "owner",
            extension_permit=_make_extension_permit(
                store, issued_at=(clock.at + timedelta(seconds=1)).isoformat()
            ),
        )
    # issued_at at/after OWNER_STOP rejected.
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        extend_session(
            store,
            clock,
            "owner",
            extension_permit=_make_extension_permit(store, issued_at=OWNER_STOP.isoformat()),
        )
    # Beyond 2027-01-11 00:00 JST (even by 1 microsecond) rejected.
    for bad in (
        "2027-01-11T00:00:00.000001+09:00",
        "2027-01-10T15:00:00.000001+00:00",
        "2027-01-11T00:00:01+09:00",
        OWNER_STOP.isoformat(),
    ):
        with pytest.raises(Hold, match="INVALID_PERMISSION"):
            extend_session(
                store,
                clock,
                "owner",
                extension_permit=_make_extension_permit(store, expires_at=bad),
            )
    # Exact UTC equivalent of 2027-01-11 00:00:00 JST accepted.
    ext = extend_session(
        store,
        clock,
        "owner",
        extension_permit=_make_extension_permit(store, expires_at="2027-01-10T15:00:00Z"),
    )
    assert ext.extended_until == datetime(2027, 1, 10, 15, 0, tzinfo=UTC)

    # Active at 1 microsecond before 2027-01-11 00:00 JST; blocked AT and AFTER.
    clock.at = datetime(2027, 1, 10, 14, 59, 59, 999999, tzinfo=UTC)
    assert call(isolated, "v1/session")["manual_day"] == str(manual.START)
    assert manual.current(store, clock, "owner").session_until == utc(OWNER_EXTENSION_STOP)
    run_before = manual.current(store, clock, "owner")
    scoped_before, _, _ = shared_run.session(run_before)
    scoped_before.check()

    for stop_at in (
        datetime(2027, 1, 10, 15, 0, 0, tzinfo=UTC),
        datetime(2027, 1, 11, 0, 0, 1, tzinfo=JST),
    ):
        clock.at = stop_at
        with pytest.raises(ApiError):
            call(isolated, "v1/session")
        with pytest.raises(ApiError):
            call(isolated, "admin/desk")
        with pytest.raises(Hold):
            manual.current(store, clock, "owner")
        with pytest.raises(Hold):
            shared_run.session(run_before)
        with pytest.raises(Hold):
            shared_run.move(run_before, minute(manual.START, 1))
        with pytest.raises(Hold):
            shared_run.execute(run_before)
        with pytest.raises(Hold):
            scoped_before.commit(dict(pk="STATS", sk="late"))


def test_single_use_no_reextension(window_env):
    store, clock = window_env
    clock.at = OWNER_STOP - timedelta(hours=2)
    shorter = datetime(2027, 1, 5, 0, 0, tzinfo=JST)
    ext1 = extend_session(
        store,
        clock,
        "owner",
        extension_permit=_make_extension_permit(store, expires_at=shorter.isoformat()),
    )
    assert ext1.extended_until == utc(shorter)
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        extend_session(
            store,
            clock,
            "owner",
            extension_permit=_make_extension_permit(
                store, expires_at=OWNER_EXTENSION_STOP.isoformat()
            ),
        )
    # Original extension stays intact at revision 1.
    current_ext = active_extension(store)
    assert current_ext == ext1


def test_binding_mismatch_and_tampering_fail_closed(isolated, window_env, monkeypatch):
    base, _ = isolated
    store, clock = window_env
    clock.at = OWNER_STOP - timedelta(hours=1)
    # Wrong owner / run_id / base_grant rejected at activation.
    with pytest.raises(Hold):
        extend_session(
            store, clock, "other", extension_permit=_make_extension_permit(store, owner="other")
        )
    with pytest.raises(Hold):
        extend_session(
            store, clock, "owner", extension_permit=_make_extension_permit(store, owner="other")
        )
    with pytest.raises(Hold):
        extend_session(
            store, clock, "owner", extension_permit=_make_extension_permit(store, run_id="c" * 32)
        )
    with pytest.raises(Hold):
        extend_session(
            store,
            clock,
            "owner",
            extension_permit=_make_extension_permit(store, base_grant="0" * 64),
        )
    # parse_extension_permit also rejects mismatched policy/scope/purpose.
    owner_hash = digest(encoded("owner"))
    grant = store.get("SETUP", "READY")["grant"]
    with pytest.raises(Hold, match="INVALID_PERMISSION"):
        parse_extension_permit(
            _make_extension_permit(store, policy_id="wrong"),
            owner_hash=owner_hash,
            run_id=RUN_ID,
            base_grant=grant,
        )

    # Activate validly, then test tamper scenarios.
    extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    original_rec = store.get(*EXTENSION_KEY)
    clock.at = datetime(2027, 1, 3, 12, 0, tzinfo=JST)
    run = manual.current(store, clock, "owner")
    scoped, _, _ = shared_run.session(run)

    for mutate in (
        lambda r: r.update(extended_until="2027-01-10T14:59:59+00:00"),
        lambda r: r.update(until_ms=r["until_ms"] - 1000),
        lambda r: r.update(owner=digest(encoded("other"))),
        lambda r: r.update(run_id="c" * 32),
        lambda r: r.update(base_grant="f" * 64),
        lambda r: r.update(seal="0" * 64),
        lambda r: r.update(revision=2),
        lambda r: r.update(activated_at=OWNER_STOP.isoformat()),
        lambda r: r.update(extra="bad"),
    ):
        tampered = dict(original_rec)
        mutate(tampered)
        _write_raw_extension(store, tampered)
        with pytest.raises(ApiError):
            call(isolated, "v1/session")
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            manual.current(store, clock, "owner")
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            scoped.check()
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            scoped.commit(dict(pk="STATS", sk="tampered"))

    # Restore valid record, then test OWNER_WINDOW_ID switch fails closed.
    _write_raw_extension(store, original_rec)
    monkeypatch.setenv("OWNER_WINDOW_ID", "d" * 32)
    with pytest.raises(ApiError):
        call(isolated, "v1/session")
    monkeypatch.setenv("OWNER_WINDOW_ID", RUN_ID)

    # Atomic ConditionCheck rejects mid-flight extension deletion/mutation during move/commit.
    orig_check = run.check
    run.check = lambda: None
    try:
        store.client.delete_item(
            TableName=store.table,
            Key=pack(dict(pk=store.partition(EXTENSION_KEY[0]), sk=EXTENSION_KEY[1])),
        )
        with pytest.raises(Conflict):
            shared_run.move(run, minute(manual.START, 1))
        with pytest.raises(Conflict):
            scoped.commit(dict(pk="STATS", sk="deleted-ext"))
    finally:
        run.check = orig_check

    # Tampering OWNER_RUN.expires_at without SESSION_EXTENSION fails closed (before and after OWNER_STOP).
    marker = store.get("SETUP", "OWNER_RUN")
    tampered_marker = dict(marker, expires_at=int(OWNER_EXTENSION_STOP.timestamp()))
    store.client.put_item(
        TableName=store.table,
        Item=pack(dict(tampered_marker, pk=store.partition("SETUP"), sk="OWNER_RUN")),
    )
    with pytest.raises(ApiError):
        call(isolated, "v1/session")
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        manual.current(store, clock, "owner")
    clock.at = OWNER_STOP - timedelta(hours=1)
    with pytest.raises(ApiError):
        manual.current(store, clock, "owner")


def test_independent_shorter_deadlines_win_and_rechecked(isolated, window_env, monkeypatch):
    store, clock = window_env
    clock.at = OWNER_STOP - timedelta(hours=1)
    extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))

    # Before OWNER_STOP: shorter send_until wins over OWNER_STOP.
    clock.at = OWNER_STOP - timedelta(minutes=30)
    run = manual.current(store, clock, "owner")
    shared_run.move(run, minute(manual.START, 16))
    run = manual.current(store, clock, "owner")
    scoped, sim, permit = shared_run.session(run)
    at = sim.now()
    url = "https://example.org/doc"
    pre_send_end = OWNER_STOP - timedelta(minutes=25)
    pre_inputs = shared_io.Inputs(
        as_of=at,
        until=OWNER_STOP,
        send_until=pre_send_end,
        feeds={early.URL: issue(ir(at=at), at=at)},
        documents={url: b"ok"},
        send=lambda r, p: WireReply(200, {}),
    )
    with shared_io.isolated(scoped, sim, pre_inputs):
        from pjt03.common.rehearsal import rehearsal

        io = rehearsal.get()
        assert runtime.credential("google") == "isolated-transport"
        assert io.send(SOL, {}).status == 200
        clock.at = pre_send_end - timedelta(milliseconds=1)
        assert io.send(SOL, {}).status == 200
        clock.at = pre_send_end
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            io.send(SOL, {})
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            runtime.credential("google")

    # Move wall clock past OWNER_STOP (inside extended window).
    clock.at = datetime(2027, 1, 3, 12, 0, tzinfo=JST)
    run = manual.current(store, clock, "owner")
    scoped, sim, permit = shared_run.session(run)
    mat_end = datetime(2027, 1, 3, 12, 20, tzinfo=JST)
    ret_end = datetime(2027, 1, 3, 12, 10, tzinfo=JST)
    inputs = shared_io.Inputs(
        as_of=at,
        until=OWNER_EXTENSION_STOP,
        material_until=mat_end,
        send_until=OWNER_EXTENSION_STOP,
        retention_until=ret_end,
        feeds={early.URL: issue(ir(at=at), at=at)},
        documents={url: b"ok"},
        send=lambda r, p: WireReply(200, {}),
    )
    src = Source(
        source_id="arxiv",
        feed_url=early.URL,
        enabled=True,
        allow_fetch=True,
        allow_metadata=True,
        allow_model_input=True,
        allow_body_hash=False,
        allow_description_hash=True,
        policy_id="p",
        expires_at=None,
        reviewed_on="2026-12-18",
        min_interval_s=1,
    )
    with shared_io.isolated(scoped, sim, inputs):
        from pjt03.common.rehearsal import rehearsal

        io = rehearsal.get()
        # Existing send permission deadline (OWNER_STOP) is ALWAYS preserved after extension.
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            runtime.credential("google")
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            io.send(SOL, {})

        assert io.feed(src).status == 200
        assert io.document(url) == b"ok"
        scoped.commit(dict(pk="NEWS", sk="ret-item", state="READY", grant=permit.grant))
        # Stored row carries capped retention_until & expires_at.
        phys = store.client.get_item(
            TableName=store.table,
            Key=pack(dict(pk=scoped.partition("NEWS"), sk="ret-item")),
            ConsistentRead=True,
        )["Item"]
        assert int(phys["expires_at"]["N"]) == int(ret_end.timestamp())
        assert int(phys["retention_until"]["N"]) == int(ret_end.timestamp())
        # sim_expires stays capped at original permit expiry.
        assert int(phys["sim_expires"]["N"]) == int(OWNER_STOP.timestamp())

        # CACHE/DISCOVERY_BOARD/INBOX# cannot be written after OWNER_STOP.
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            scoped.commit(dict(pk="CACHE", sk="no-ext"))

        # Retention expires first while material & session remain valid -> swept from reads, writes rejected.
        clock.at = ret_end
        assert scoped.get("NEWS", "ret-item") == {}
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            scoped.commit(dict(pk="STATS", sk="after-ret"))

        # Material expires at mat_end (even without retention_until blocking feed/document).
        inputs_mat = shared_io.Inputs(
            as_of=at,
            until=OWNER_EXTENSION_STOP,
            material_until=mat_end,
            send_until=OWNER_EXTENSION_STOP,
            retention_until=OWNER_EXTENSION_STOP,
            feeds={early.URL: issue(ir(at=at), at=at)},
            documents={url: b"ok"},
            send=lambda r, p: WireReply(200, {}),
        )
        with shared_io.isolated(scoped, sim, inputs_mat):
            io_mat = rehearsal.get()
            clock.at = mat_end - timedelta(seconds=1)
            assert io_mat.feed(src).status == 200
            assert io_mat.document(url) == b"ok"
            clock.at = mat_end
            with pytest.raises(Hold, match="PERMISSION_CHANGED"):
                io_mat.feed(src)
            with pytest.raises(Hold, match="PERMISSION_CHANGED"):
                io_mat.document(url)

    # Release row with rights["until"] == OWNER_STOP is unusable after OWNER_STOP even if extended.
    clock.at = datetime(2027, 1, 3, 12, 0, tzinfo=JST)
    desk = Desk(scoped, sim, permit)
    assert (
        desk._usable(
            dict(
                pk="NEWS",
                sk="rel",
                due="2026-12-18",
                review_until=int(OWNER_STOP.timestamp()),
                evidence=dict(source_version="v1"),
                release=dict(
                    version="v1",
                    rights=dict(
                        event="rel",
                        day="2026-12-18",
                        review_until=int(OWNER_STOP.timestamp()),
                        grant=permit.grant,
                        until=millis(OWNER_STOP),
                    ),
                ),
            )
        )
        is False
    )

    # Pre-extension CACHE expires at OWNER_STOP -> invisible (no leak, no whole-page 409).
    cache_row = dict(
        pk=scoped.partition("CACHE"),
        sk="old",
        expires_at=int(OWNER_STOP.timestamp()),
        revision=1,
    )
    store.client.put_item(TableName=store.table, Item=pack(cache_row))
    assert scoped.get("CACHE", "old") == {}


def test_five_row_migration_real_clock_no_old_draft_leak_no_409(isolated, window_env, monkeypatch):
    store, clock = window_env
    # Before OWNER_STOP: create old approved + published draft and sidecar rows at old TTL.
    clock.at = OWNER_STOP - timedelta(hours=2)
    old_id = _draft_and_approve(isolated, window_env, monkeypatch)
    target = manual.START + timedelta(days=1)
    assert manual.advance(store, clock, "owner", target)["state"] == "PUBLISHED"
    assert len(call(isolated, "v1/news")["items"]) == 1
    run_pre = manual.current(store, clock, "owner")
    scoped_pre, _, _ = shared_run.session(run_pre)
    for pk, sk in (
        ("REVIEW", "old-rev"),
        ("CACHE", "old-cache"),
        ("QA_HOLD", "old-qa"),
        ("INSPECTION", "old-insp"),
    ):
        store.client.put_item(
            TableName=store.table,
            Item=pack(
                dict(
                    pk=scoped_pre.partition(pk),
                    sk=sk,
                    grant=run_pre.permit.grant,
                    expires_at=int(OWNER_STOP.timestamp()),
                    revision=1,
                )
            ),
        )

    # Activate append-only SESSION_EXTENSION before OWNER_STOP.
    ext = extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))

    # Simulate PM's exact 5-row migration (ONLY management rows TTL updated + OWNER_RUN.rules recalculated).
    prefix = f"SIM#{RUN_ID}#"
    migrated_base_setup = store.get("SETUP", "READY")
    migrated_base_setup["expires_at"] = ext.expires_at
    new_rules = digest(encoded(shared_run._rules(migrated_base_setup)))
    for pk, sk, extra in (
        (store.partition("SETUP"), "READY", {}),
        (store.partition("CONTROL"), "PERMISSION", {}),
        (prefix + "SETUP", "READY", {}),
        (prefix + "CONTROL", "PERMISSION", {}),
        (store.partition("SETUP"), "OWNER_RUN", {"rules": new_rules}),
    ):
        item = store.client.get_item(
            TableName=store.table, Key=pack(dict(pk=pk, sk=sk)), ConsistentRead=True
        )["Item"]
        item["expires_at"] = {"N": str(ext.expires_at)}
        for k, v in extra.items():
            item[k] = {"S": v}
        store.client.put_item(TableName=store.table, Item=item)

    # Advance real wall clock past OWNER_STOP (before DynamoDB TTL sweep completes).
    clock.at = datetime(2027, 1, 3, 12, 0, tzinfo=JST)
    assert call(isolated, "v1/session")["manual_day"] == str(target)
    desk_resp = call(isolated, "admin/desk")
    assert desk_resp["articles"] == []
    assert desk_resp["reviews"] == []
    assert desk_resp["session_until"] == "2027-01-11T00:00:00+09:00"
    assert desk_resp["settings_snapshot"]["until"] == "2027-01-01T00:00:00+09:00"
    for path in ("admin/costs", "admin/discovery", "v1/session", "v1/news"):
        assert "session_until" not in call(isolated, path)
    assert call(isolated, "v1/news")["items"] == []
    with pytest.raises(ApiError):
        call(isolated, f"v1/news/{old_id}")
    assert call(isolated, "admin/costs")["day"] == "2027-01-03"

    # Moving the session clock preserves OWNER_RUN's migrated expires_at.
    run_post = manual.current(store, clock, "owner")
    shared_run.move(run_post, minute(target, 16))
    assert store.get("SETUP", "OWNER_RUN")["expires_at"] == ext.expires_at

    # Newly written NEWS row inside extended window IS visible while old draft stays invisible.
    scoped_post, _, permit_post = shared_run.session(manual.current(store, clock, "owner"))
    old_raw = store.client.get_item(
        TableName=store.table,
        Key=pack(dict(pk=scoped_post.partition("NEWS"), sk=old_id)),
        ConsistentRead=True,
    )["Item"]
    assert int(old_raw["expires_at"]["N"]) == int(OWNER_STOP.timestamp())
    scoped_post.commit(
        dict(
            pk="NEWS",
            sk="fresh-ext-item",
            state="READY",
            grant=permit_post.grant,
            due=str(target),
            review_until=int(OWNER_STOP.timestamp()),
            published_at=millis(minute(target, 12)),
            with_question=False,
            item=dict(id="fresh-ext-item", title="new", summary="s", url="https://example.org/n"),
            evidence=dict(
                facts=[], original_title="new", claims=[], reference="", source_version="v1"
            ),
        )
    )
    assert [r["sk"] for r in scoped_post.query("NEWS", "")] == ["fresh-ext-item"]


def test_extended_publish_rechecks_deadline_and_retention_before_issue(
    isolated, window_env, monkeypatch
):
    store, clock = window_env
    clock.at = OWNER_STOP - timedelta(hours=2)
    article_id = _draft_and_approve(isolated, window_env, monkeypatch)
    ext_end = OWNER_STOP + timedelta(minutes=5)
    ext = extend_session(
        store,
        clock,
        "owner",
        extension_permit=_make_extension_permit(store, expires_at=ext_end.isoformat()),
    )
    # Keep newly approved article physically live in the extended window.
    run_pre = manual.current(store, clock, "owner")
    scoped_pre, _, _ = shared_run.session(run_pre)
    art_item = store.client.get_item(
        TableName=store.table,
        Key=pack(dict(pk=scoped_pre.partition("NEWS"), sk=article_id)),
        ConsistentRead=True,
    )["Item"]
    art_item["expires_at"] = {"N": str(ext.expires_at)}
    store.client.put_item(TableName=store.table, Item=art_item)

    # Advance virtual day to morning release (12/19 07:00), then hit wall-clock expiry right before commit.
    clock.at = OWNER_STOP - timedelta(minutes=2)
    run = manual.current(store, clock, "owner")
    target = manual.START + timedelta(days=1)
    scoped, sim, permit = shared_run.session(run)
    sim.at = minute(target, 7)
    desk = Desk(scoped, sim, permit)

    orig_commit = scoped.commit

    def expire_then_commit(*rows, **kwargs):
        pytest.fail("commit must not be reached after session expiry")

    monkeypatch.setattr(scoped, "commit", expire_then_commit)
    orig_usable = desk._usable

    def expire_mid_publish(row, binding=None, *, at=None, published_view=False):
        ok = orig_usable(row, binding, at=at, published_view=published_view)
        if row.get("sk") == article_id:
            clock.at = ext_end
        return ok

    monkeypatch.setattr(desk, "_usable", expire_mid_publish)
    with pytest.raises((ApiError, Hold)):
        desk.publish()
    monkeypatch.setattr(scoped, "commit", orig_commit)
    monkeypatch.setattr(desk, "_usable", orig_usable)
    clock.at = OWNER_STOP - timedelta(minutes=2)
    assert not scoped.get("ISSUE", str(target))
    assert scoped.get("NEWS", article_id)["state"] == "APPROVED"

    # Publish succeeds before OWNER_STOP, and OP receipt is capped at ext_end.
    assert manual.advance(store, clock, "owner", target)["state"] == "PUBLISHED"
    assert len(call(isolated, "v1/news")["items"]) == 1
    detail = call(isolated, f"v1/news/{article_id}")
    if op := detail.get("operation"):
        assert utc(datetime.fromisoformat(op["operation_expires_at"])) <= utc(ext_end)

    # After OWNER_STOP, old-permit paper rows are hidden even while physically live (#97).
    clock.at = OWNER_STOP
    assert call(isolated, "v1/news")["items"] == []
    with pytest.raises(ApiError):
        call(isolated, f"v1/news/{article_id}")
    assert call(isolated, "admin/desk")["articles"] == []


def test_default_and_scheduled_ledgers_unchanged(isolated, window_env, monkeypatch):
    base, clock = isolated
    store, _ = window_env
    # Non-Window early and daily stores reject extend_session.
    clock.at = OWNER_STOP - timedelta(hours=1)
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        extend_session(base, clock, "owner", extension_permit={})
    daily_store = type(base)(base.client, OperationsLedger("daily"))
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        extend_session(daily_store, clock, "owner", extension_permit={})
    # Scheduled deadline and runtime.deadline() remain unchanged even after extension.
    extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    assert runtime.deadline() == millis(early.STOP)
    assert deadline_for(store, millis(early.STOP)) == millis(OWNER_STOP)
    assert deadline_for(base, millis(early.STOP)) == millis(early.STOP)
    # Scheduled worker still reports EXPIRED after early.STOP.
    clock.at = early.STOP + timedelta(seconds=1)
    monkeypatch.setenv("LIVE_ENABLED", "false")
    assert worker.execute(base, clock, {}, lane="job")["state"] == "EXPIRED"


def test_b1_pre_extension_draft_approved_after_extension_never_extends_ttl(
    isolated, window_env, monkeypatch
):
    store, clock = window_env
    clock.at = datetime(2026, 12, 29, 22, 0, tzinfo=JST)
    draft_id = _draft_and_approve(isolated, window_env, monkeypatch, approve=False)
    ext = extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    _migrate_five_rows(store, ext)

    # Approve and publish the pre-extension draft on Dec 30 (after extension + migration).
    clock.at = datetime(2026, 12, 30, 12, 0, tzinfo=JST)
    (draft,) = call(isolated, "admin/desk")["articles"]
    assert draft["id"] == draft_id
    call(
        isolated,
        "admin/decision",
        dict(
            id=draft["id"],
            version=draft["version"],
            action="approve_both",
            confirmed=True,
            confirmed_article_format="legacy",
            reason="ok",
        ),
    )
    scoped_dec, _, _ = shared_run.session(manual.current(store, clock, "owner"))
    phys_after_approve = store.client.get_item(
        TableName=store.table,
        Key=pack(dict(pk=scoped_dec.partition("NEWS"), sk=draft_id)),
        ConsistentRead=True,
    )["Item"]
    assert int(phys_after_approve["expires_at"]["N"]) == int(OWNER_STOP.timestamp())
    assert int(phys_after_approve["retention_until"]["N"]) == int(OWNER_STOP.timestamp())

    target = manual.START + timedelta(days=1)
    assert manual.advance(store, clock, "owner", target)["state"] == "PUBLISHED"
    phys_after_pub = store.client.get_item(
        TableName=store.table,
        Key=pack(dict(pk=scoped_dec.partition("NEWS"), sk=draft_id)),
        ConsistentRead=True,
    )["Item"]
    assert int(phys_after_pub["expires_at"]["N"]) == int(OWNER_STOP.timestamp())
    assert len(call(isolated, "v1/news")["items"]) == 1

    # After OWNER_STOP, the pre-extension draft does NOT leak into reader or admin views.
    clock.at = datetime(2027, 1, 3, 12, 0, tzinfo=JST)
    assert call(isolated, "v1/news")["items"] == []
    assert call(isolated, "admin/desk")["articles"] == []
    with pytest.raises(ApiError):
        call(isolated, f"v1/news/{draft_id}")

    # Admin re-save (inputs=None) on a retention_until-bounded NEWS row cannot resurrect past expiry.
    ret_end = datetime(2027, 1, 3, 12, 10, tzinfo=JST)
    run_jan = manual.current(store, clock, "owner")
    scoped_jan, _, permit_jan = shared_run.session(run_jan)
    scoped_jan.commit(
        dict(
            pk="NEWS",
            sk="ret-resave",
            state="READY",
            grant=permit_jan.grant,
            retention_until=int(ret_end.timestamp()),
        )
    )
    loaded = scoped_jan.get("NEWS", "ret-resave")
    assert loaded["sk"] == "ret-resave"
    clock.at = ret_end
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        scoped_jan.commit(loaded)


def test_b2_post_migration_temp_material_ttl_capped_at_owner_stop(window_env):
    store, clock = window_env
    clock.at = datetime(2026, 12, 29, 22, 0, tzinfo=JST)
    ext = extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    _migrate_five_rows(store, ext)

    # After 5-row migration (OWNER_RUN.expires_at == ext.expires_at), temp materials stay capped at OWNER_STOP.
    clock.at = datetime(2026, 12, 30, 12, 0, tzinfo=JST)
    scoped, _, _ = shared_run.session(manual.current(store, clock, "owner"))
    scoped.commit(dict(pk="CACHE", sk="post-mig"))
    scoped.commit(dict(pk="INBOX#cs.IR", sk="STATE"))
    for pk, sk in (("CACHE", "post-mig"), ("INBOX#cs.IR", "STATE")):
        phys = store.client.get_item(
            TableName=store.table,
            Key=pack(dict(pk=scoped.partition(pk), sk=sk)),
            ConsistentRead=True,
        )["Item"]
        assert int(phys["expires_at"]["N"]) == int(OWNER_STOP.timestamp())

    # After OWNER_STOP, writing temp material rows is rejected.
    clock.at = datetime(2027, 1, 3, 12, 0, tzinfo=JST)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        scoped.commit(dict(pk="CACHE", sk="after-stop"))
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        scoped.commit(dict(pk="INBOX#cs.IR", sk="after-stop"))


def test_b3_inputs_until_does_not_cap_management_or_session_rows(isolated, window_env):
    store, clock = window_env
    clock.at = datetime(2026, 12, 29, 22, 0, tzinfo=JST)
    ext = extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    _migrate_five_rows(store, ext)

    clock.at = datetime(2026, 12, 30, 12, 0, tzinfo=JST)
    run = manual.current(store, clock, "owner")
    shared_run.move(run, minute(manual.START, 16))
    run = manual.current(store, clock, "owner")
    scoped, sim, permit = shared_run.session(run)
    at = sim.now()
    with shared_io.isolated(scoped, sim, shared_io.Inputs(as_of=at, until=OWNER_STOP)):
        sim_setup = scoped.get("SETUP", "READY")
        scoped.commit(sim_setup)
        scoped.commit(dict(pk="PROBE_DAY#2026-12-30", sk="TOTAL", spent_micro_usd=99))
        scoped.commit(dict(pk="STATS", sk="2026-12-18#LIST", lists=1))
        scoped.commit(dict(pk="NIGHT", sk="2026-12-19", grant=permit.grant, state="DONE"))
        scoped.commit(dict(pk="NEWS", sk="capped-news", grant=permit.grant, state="READY"))

    for pk, sk in (
        ("SETUP", "READY"),
        ("PROBE_DAY#2026-12-30", "TOTAL"),
        ("STATS", "2026-12-18#LIST"),
        ("NIGHT", "2026-12-19"),
    ):
        phys = store.client.get_item(
            TableName=store.table,
            Key=pack(dict(pk=scoped.partition(pk), sk=sk)),
            ConsistentRead=True,
        )["Item"]
        assert int(phys["expires_at"]["N"]) == ext.expires_at

    phys_news = store.client.get_item(
        TableName=store.table,
        Key=pack(dict(pk=scoped.partition("NEWS"), sk="capped-news")),
        ConsistentRead=True,
    )["Item"]
    assert int(phys_news["expires_at"]["N"]) == int(OWNER_STOP.timestamp())

    # After OWNER_STOP, management/session/cost rows remain alive; capped NEWS is hidden (no 409).
    clock.at = datetime(2027, 1, 3, 12, 0, tzinfo=JST)
    assert call(isolated, "v1/session")["manual_day"] == str(manual.START)
    assert call(isolated, "admin/desk")["articles"] == []
    assert call(isolated, "admin/costs")["day"] == "2027-01-03"
    scoped_jan, _, _ = shared_run.session(manual.current(store, clock, "owner"))
    assert scoped_jan.get("PROBE_DAY#2026-12-30", "TOTAL")["spent_micro_usd"] == 99
    assert scoped_jan.get("NEWS", "capped-news") == {}


def test_b3_non_extended_shorter_inputs_until_hides_material_without_409(isolated, window_env):
    store, clock = window_env
    clock.at = datetime(2026, 12, 29, 12, 0, tzinfo=JST)
    run = manual.current(store, clock, "owner")
    shared_run.move(run, minute(manual.START, 16))
    run = manual.current(store, clock, "owner")
    scoped, sim, permit = shared_run.session(run)
    short_end = datetime(2026, 12, 29, 12, 30, tzinfo=JST)
    with shared_io.isolated(scoped, sim, shared_io.Inputs(as_of=sim.now(), until=short_end)):
        scoped.commit(dict(pk="PROBE_DAY#2026-12-29", sk="TOTAL", spent_micro_usd=42))
        scoped.commit(dict(pk="NEWS", sk="short-news", grant=permit.grant, state="READY"))
    clock.at = short_end
    assert call(isolated, "v1/session")["manual_day"] == str(manual.START)
    assert call(isolated, "admin/desk")["articles"] == []
    assert scoped.get("NEWS", "short-news") == {}
    assert scoped.get("PROBE_DAY#2026-12-29", "TOTAL")["spent_micro_usd"] == 42


def test_s1_hidden_expired_session_rows_replaced_without_conflict(window_env):
    store, clock = window_env
    clock.at = datetime(2026, 12, 29, 22, 0, tzinfo=JST)
    ext = extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    _migrate_five_rows(store, ext)
    clock.at = datetime(2027, 1, 3, 12, 0, tzinfo=JST)
    scoped, _, permit = shared_run.session(manual.current(store, clock, "owner"))
    for pk, sk in (("STATS", "2026-12-18#LIST"), ("NIGHT", "2026-12-19")):
        store.client.put_item(
            TableName=store.table,
            Item=pack(
                dict(
                    pk=scoped.partition(pk),
                    sk=sk,
                    grant=permit.grant,
                    expires_at=int(OWNER_STOP.timestamp()),
                    revision=1,
                )
            ),
        )
    assert scoped.get("STATS", "2026-12-18#LIST") == {}
    new_stats = dict(pk="STATS", sk="2026-12-18#LIST", lists=1)
    scoped.commit(new_stats)
    assert new_stats["revision"] == 2
    assert scoped.get("STATS", "2026-12-18#LIST")["lists"] == 1

    assert scoped.get("NIGHT", "2026-12-19") == {}
    new_night = dict(pk="NIGHT", sk="2026-12-19", grant=permit.grant, state="RUNNING")
    scoped.commit(new_night)
    assert new_night["revision"] == 2
    assert scoped.get("NIGHT", "2026-12-19")["state"] == "RUNNING"


def test_n1_extend_session_rechecks_clock_right_before_commit(window_env, monkeypatch):
    store, clock = window_env
    clock.at = OWNER_STOP - timedelta(milliseconds=5)
    orig_get = store.get

    def expire_during_read(pk, sk):
        res = orig_get(pk, sk)
        if (pk, sk) == EXTENSION_KEY:
            clock.at = OWNER_STOP
        return res

    monkeypatch.setattr(store, "get", expire_during_read)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    monkeypatch.setattr(store, "get", orig_get)
    assert not store.get(*EXTENSION_KEY)


def test_b1_probe_pending_settles_after_material_until_expires(window_env):
    store, clock = window_env
    clock.at = datetime(2026, 12, 29, 22, 0, tzinfo=JST)
    ext = extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    _migrate_five_rows(store, ext)

    short_end = datetime(2026, 12, 30, 12, 10, tzinfo=JST)
    clock.at = short_end - timedelta(minutes=1)
    run = manual.current(store, clock, "owner")
    shared_run.move(run, minute(manual.START, 16))
    run = manual.current(store, clock, "owner")
    scoped, sim, permit = shared_run.session(run)
    due = manual.START + timedelta(days=1)
    event_id = "e" * 64
    req_hash = "r" * 64
    pending_sk = "PENDING#" + digest(encoded([event_id, "article"]))
    budget = Budget(scoped, permit.limit, 8192, 16384)
    inputs = shared_io.Inputs(
        as_of=sim.now(),
        until=OWNER_STOP,
        material_until=short_end,
        send_until=OWNER_STOP,
    )
    with shared_io.isolated(scoped, sim, inputs):
        with owner_window_supply(scoped, due, phase="initial"):
            ticket = budget.reserve(
                due,
                sim.now(),
                event_id,
                "article",
                req_hash,
                route=SOL,
                simulated=False,
                repair_phase="initial",
            )
    phys_pending = store.client.get_item(
        TableName=store.table,
        Key=pack(dict(pk=scoped.partition("PROBE_PENDING"), sk=pending_sk)),
        ConsistentRead=True,
    )["Item"]
    assert int(phys_pending["expires_at"]["N"]) == ext.expires_at

    # material_until has expired while send_until is still valid: settle() must succeed.
    clock.at = short_end + timedelta(seconds=1)
    with shared_io.isolated(scoped, sim, inputs):
        actual = budget.settle(
            ticket,
            sim.now(),
            "DONE",
            usage=Usage(inputs=100, visible=50, thinking=0, cache_read=0, cache_write=0),
            output_hash="o" * 64,
        )
    assert actual is not None and actual > 0
    total = scoped.get("PROBE_DAY#" + clock.at.date().isoformat(), "TOTAL")
    assert total["reserved_micro_usd"] == 0
    assert total["spent_micro_usd"] == actual
    assert not scoped.get("PROBE_PENDING", pending_sk).get("active")


def test_b1_unknown_send_settled_manually_after_owner_stop_with_resolution(window_env):
    store, clock = window_env
    clock.at = datetime(2026, 12, 29, 22, 0, tzinfo=JST)
    ext = extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    _migrate_five_rows(store, ext)

    clock.at = datetime(2026, 12, 30, 12, 0, tzinfo=JST)
    run = manual.current(store, clock, "owner")
    shared_run.move(run, minute(manual.START, 16))
    run = manual.current(store, clock, "owner")
    scoped, sim, permit = shared_run.session(run)
    due = manual.START + timedelta(days=1)
    event_id = "f" * 64
    req_hash = "h" * 64
    pending_sk = "PENDING#" + digest(encoded([event_id, "article"]))
    budget = Budget(scoped, permit.limit, 8192, 16384)
    inputs = shared_io.Inputs(as_of=sim.now(), until=OWNER_STOP)
    with shared_io.isolated(scoped, sim, inputs):
        with owner_window_supply(scoped, due, phase="initial"):
            ticket = budget.reserve(
                due,
                sim.now(),
                event_id,
                "article",
                req_hash,
                route=SOL,
                simulated=False,
                repair_phase="initial",
            )
        budget.settle(ticket, sim.now(), "UNKNOWN", reason="TIMEOUT")

    # After OWNER_STOP, PROBE_PENDING stays visible (including query used by recovery.py).
    clock.at = datetime(2027, 1, 3, 12, 0, tzinfo=JST)
    scoped_jan, sim_jan, permit_jan = shared_run.session(manual.current(store, clock, "owner"))
    assert scoped_jan.get("PROBE_PENDING", pending_sk).get("active") == ticket.key
    assert any(r.get("active") == ticket.key for r in scoped_jan.query("PROBE_PENDING", ""))

    resolution = dict(
        pk="RESOLUTION",
        sk="RES#1",
        at=millis(clock.at),
        action="no_charge",
        evidence="provider-log-absent",
    )
    budget_jan = Budget(scoped_jan, permit_jan.limit, 8192, 16384)
    actual = budget_jan.settle(
        ticket,
        sim_jan.now(),
        "CANCELLED",
        resolution=resolution,
    )
    assert actual == 0
    total = scoped_jan.get("PROBE_DAY#2026-12-30", "TOTAL")
    assert total["reserved_micro_usd"] == 0
    assert not scoped_jan.get("PROBE_PENDING", pending_sk).get("active")
    assert scoped_jan.get("RESOLUTION", "RES#1")["action"] == "no_charge"
    phys_res = store.client.get_item(
        TableName=store.table,
        Key=pack(dict(pk=scoped_jan.partition("RESOLUTION"), sk="RES#1")),
        ConsistentRead=True,
    )["Item"]
    assert int(phys_res["expires_at"]["N"]) == ext.expires_at


def test_s1_discovery_control_rows_persist_after_shorter_inputs_until(window_env):
    store, clock = window_env
    clock.at = datetime(2026, 12, 29, 22, 0, tzinfo=JST)
    ext = extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    _migrate_five_rows(store, ext)

    short_end = datetime(2026, 12, 30, 12, 30, tzinfo=JST)
    clock.at = datetime(2026, 12, 30, 12, 0, tzinfo=JST)
    run = manual.current(store, clock, "owner")
    shared_run.move(run, minute(manual.START, 16))
    run = manual.current(store, clock, "owner")
    scoped, sim, _ = shared_run.session(run)
    control_rows = (
        dict(pk="DISCOVERY_STOP", sk="official", blocked=True, reason="ROUTE_BLOCKED"),
        dict(pk="DISCOVERY_CURSOR", sk="official#slot1", next_at=millis(short_end) + 60_000),
        dict(pk="PRIMARY_CURSOR", sk="d" * 64, next_at=millis(short_end) + 120_000),
    )
    with shared_io.isolated(scoped, sim, shared_io.Inputs(as_of=sim.now(), until=short_end)):
        for row in control_rows:
            scoped.commit(dict(row))

    for row in control_rows:
        phys = store.client.get_item(
            TableName=store.table,
            Key=pack(dict(pk=scoped.partition(row["pk"]), sk=row["sk"])),
            ConsistentRead=True,
        )["Item"]
        assert int(phys["expires_at"]["N"]) == ext.expires_at

    # After short_end, another session must still observe blocked=True and next_at cursors.
    clock.at = short_end + timedelta(seconds=1)
    scoped_after, _, _ = shared_run.session(manual.current(store, clock, "owner"))
    assert scoped_after.get("DISCOVERY_STOP", "official")["blocked"] is True
    assert (
        scoped_after.get("DISCOVERY_CURSOR", "official#slot1")["next_at"]
        == millis(short_end) + 60_000
    )
    assert scoped_after.get("PRIMARY_CURSOR", "d" * 64)["next_at"] == millis(short_end) + 120_000


def test_s2_unread_expired_scheduled_replaced_and_live_conflicts(window_env, monkeypatch):
    store, clock = window_env
    clock.at = datetime(2026, 12, 29, 22, 0, tzinfo=JST)
    ext = extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    _migrate_five_rows(store, ext)

    clock.at = datetime(2027, 1, 3, 12, 0, tzinfo=JST)
    run = manual.current(store, clock, "owner")
    shared_run.move(run, minute(manual.START, 16))
    run = manual.current(store, clock, "owner")
    scoped, sim, permit = shared_run.session(run)
    sk = slot_id(sim.now())
    store.client.put_item(
        TableName=store.table,
        Item=pack(
            dict(
                pk=scoped.partition("SCHEDULED"),
                sk=sk,
                started=millis(sim.now()) - 60_000,
                state="DONE",
                expires_at=int(OWNER_STOP.timestamp()),
                revision=1,
            )
        ),
    )

    # Unread write with revision=0 replaces the expired pre-extension row via CAS.
    fresh = dict(pk="SCHEDULED", sk=sk, started=millis(sim.now()), state="RUNNING")
    scoped.commit(fresh)
    assert fresh["revision"] == 2
    phys = store.client.get_item(
        TableName=store.table,
        Key=pack(dict(pk=scoped.partition("SCHEDULED"), sk=sk)),
        ConsistentRead=True,
    )["Item"]
    assert int(phys["expires_at"]["N"]) == ext.expires_at
    assert phys["state"]["S"] == "RUNNING"

    # A live SCHEDULED row must still raise Conflict on unread revision=0 write and DUPLICATE in worker.
    with pytest.raises(Conflict):
        scoped.commit(dict(pk="SCHEDULED", sk=sk, started=millis(sim.now()), state="RUNNING"))
    monkeypatch.setenv("LIVE_ENABLED", "true")
    assert (
        worker.execute(
            scoped,
            sim,
            dict(scheduled_at=sim.now().isoformat()),
            lane="job",
        )["state"]
        == "DUPLICATE"
    )


def _confirm_continuity(run):
    from pjt03.operations.owner_window import confirm_owner_continuity

    confirm_owner_continuity(
        run,
        cost_day=run.clock.now().astimezone(JST).date().isoformat(),
        costs=True,
        stops=True,
        pending=True,
        replay=True,
        drafts=True,
    )


def test_owner_openai_requires_separate_live_grant(window_env):
    from dataclasses import replace

    from pjt03.operations.owner_window import SEND_KEY, authorize_owner_send

    store, clock = window_env
    ext = extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    _migrate_five_rows(store, ext)
    clock.at = OWNER_STOP
    run = manual.current(store, clock, "owner")
    scoped, sim, _ = shared_run.session(run)
    calls = []
    inputs = shared_io.Inputs(
        as_of=sim.now(),
        until=OWNER_EXTENSION_STOP,
        send_until=OWNER_EXTENSION_STOP,
        material_until=OWNER_EXTENSION_STOP,
        retention_until=OWNER_EXTENSION_STOP,
        newly_authorized=True,
        send=lambda r, p: calls.append(r) or WireReply(200, {}),
    )
    io = shared_io.Transport(scoped, sim, inputs)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        io.send(SOL, {})
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        authorize_owner_send(run, until=OWNER_EXTENSION_STOP + timedelta(seconds=1))
    authorize_owner_send(run, until=OWNER_EXTENSION_STOP)
    with pytest.raises(Conflict):
        authorize_owner_send(run, until=OWNER_EXTENSION_STOP)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        io.send(SOL, {})
    _confirm_continuity(run)
    assert store.get("SETUP", "OWNER_RUN") == run.marker
    assert run.permit.until == millis(OWNER_STOP)
    for key in ("material_until", "retention_until", "newly_authorized"):
        with pytest.raises(Hold):
            replace(io, inputs=replace(inputs, **{key: None})).send(SOL, {})
    with pytest.raises(Hold):
        replace(io, inputs=replace(inputs, send_until=None)).send(SOL, {})
    for key in ("until", "send_until", "material_until", "retention_until"):
        with pytest.raises(Hold):
            replace(io, inputs=replace(inputs, **{key: OWNER_STOP})).send(SOL, {})
    with pytest.raises(Hold, match="ROUTE_DENIED"):
        io.send("google", {})
    assert not calls
    clock.at = OWNER_EXTENSION_STOP - timedelta(seconds=190, milliseconds=1)
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        io.send(SOL, {})
    _confirm_continuity(run)
    assert io.send(SOL, {}).status == 200
    clock.advance(0.001)
    with pytest.raises(shared_io.SendRefused, match="PERMISSION_CHANGED"):
        io.send(SOL, {})
    clock.at = OWNER_EXTENSION_STOP
    with pytest.raises((Hold, ApiError)):
        io.send(SOL, {})
    clock.at = OWNER_STOP + timedelta(seconds=1)
    rec = store.get(*SEND_KEY)
    for field, value in (
        ("owner", "a" * 64),
        ("run_id", "a" * 32),
        ("session_seal", "wrong"),
        ("scope", "daily"),
        ("revision", 2),
        ("revision", True),
        ("expires_at", ext.expires_at + 1),
    ):
        store.client.put_item(
            TableName=store.table,
            Item=pack(dict(rec, pk=store.partition(SEND_KEY[0]), **{field: value})),
        )
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            io.send(SOL, {})
    assert calls == [SOL]


def test_new_owner_material_only_with_explicit_limits(window_env, monkeypatch):
    from dataclasses import replace

    from pjt03.operations.owner_window import authorize_owner_send

    store, clock = window_env
    shared_run.move(manual.current(store, clock, "owner"), minute(manual.START, 18, 3))
    ext = extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    _migrate_five_rows(store, ext)
    prior, _, _ = shared_run.session(manual.current(store, clock, "owner"))
    prior.commit(dict(pk="CACHE", sk="old"))
    old = prior.get("CACHE", "old")
    clock.at = OWNER_STOP + timedelta(days=1)
    run = manual.current(store, clock, "owner")
    authorize_owner_send(run, until=OWNER_EXTENSION_STOP)
    _confirm_continuity(run)
    scoped, sim, _ = shared_run.session(run)
    end = clock.at + timedelta(hours=2)
    inputs = shared_io.Inputs(
        as_of=sim.now(),
        until=OWNER_EXTENSION_STOP,
        send_until=OWNER_EXTENSION_STOP,
        material_until=end,
        retention_until=end + timedelta(hours=1),
        newly_authorized=True,
        send=lambda r, p: pytest.fail("no live request"),
    )
    with shared_io.isolated(scoped, sim, replace(inputs, newly_authorized=False)):
        with pytest.raises(Hold):
            scoped.commit(dict(pk="CACHE", sk="unauthorized"))
    with shared_io.isolated(scoped, sim, inputs):
        assert not scoped.get("CACHE", "old")
        with pytest.raises(Hold):
            scoped.commit(old)
        with pytest.raises(Hold):
            scoped.commit(dict(pk="EARLY_RECOVERY", sk="unrelated"))
    calls = mock_services((scoped, sim), monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert shared_run.execute(run, inputs=inputs)["state"] in ("DONE", "PARTIAL")
    assert "article" in calls
    with shared_io.isolated(scoped, sim, inputs):
        scoped.commit(dict(pk="QA_HOLD", sk="new-hold"))
    for pk in ("INBOX#cs.IR", "CACHE", "NEWS", "DISCOVERY_BOARD", "QA_HOLD"):
        rows = list(scoped.query(pk, ""))
        assert rows, pk
        for row in rows:
            phys = store.client.get_item(
                TableName=store.table,
                Key=pack(dict(pk=scoped.partition(pk), sk=row["sk"])),
                ConsistentRead=True,
            )["Item"]
            assert int(phys["expires_at"]["N"]) <= int(end.timestamp())
    clock.at = end
    for pk in ("INBOX#cs.IR", "CACHE", "NEWS", "DISCOVERY_BOARD", "QA_HOLD"):
        assert not list(scoped.query(pk, ""))


def test_owner_bulletin_expired_on_wall_clock_cannot_reserve(window_env, monkeypatch):
    from unittest.mock import Mock

    from test_bulletin_updates import DAY, NOW, rss

    from pjt03.operations import bulletin_updates, releases
    from pjt03.operations.owner_window import authorize_owner_send

    store, clock = window_env
    marker = store.get(*manual.KEY)
    store.commit(dict(marker, day=str(NOW.date()), manual_now=NOW.isoformat()))
    ext = extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    _migrate_five_rows(store, ext)
    run = manual.current(store, clock, "owner")
    scoped, sim, permit = shared_run.session(run)
    binding = scoped.get("SETUP", "READY")
    bulletin_updates.register(
        binding, "workers", clock.at - timedelta(seconds=2), checked=True, owner_approved=True
    )
    scoped.commit(binding)
    journal = discovery._journal(scoped, sim, DAY, permit, binding["discovery_plan"])
    journal.runs.get = Mock(return_value=rss())
    desk = Desk(scoped, sim, permit)
    with shared_io.isolated(scoped, sim, None):
        (event,), senders, _ = bulletin_updates.collect(desk, DAY, journal, [])
    sender = senders[event.event_id]
    clock.at = OWNER_STOP + timedelta(days=1)
    authorize_owner_send(run, until=OWNER_EXTENSION_STOP)
    _confirm_continuity(run)
    inputs = shared_io.Inputs(
        as_of=sim.now(),
        until=OWNER_EXTENSION_STOP,
        material_until=OWNER_EXTENSION_STOP,
        send_until=OWNER_EXTENSION_STOP,
        retention_until=OWNER_EXTENSION_STOP,
        newly_authorized=True,
        send=lambda r, p: pytest.fail("no model request"),
    )
    monkeypatch.setattr(Budget, "reserve", lambda *a, **k: pytest.fail("no cost reservation"))
    with shared_io.isolated(scoped, sim, inputs):
        binding = scoped.get("SETUP", "READY")
        assert releases.allowed(binding, sender.rights, sim.now())
        assert not releases.allowed(binding, sender.rights, clock.now())
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            sender(event, "select")


def test_owner_search_requires_current_plan_and_cannot_resend_old_paper(
    isolated, window_env, monkeypatch
):
    from pjt03.discovery import search
    from pjt03.operations.owner_window import authorize_owner_send

    store, clock = window_env
    ext = extend_session(store, clock, "owner", extension_permit=_make_extension_permit(store))
    _migrate_five_rows(store, ext)
    identifier = _draft_and_approve(isolated, window_env, monkeypatch, approve=False)
    (draft,) = call(isolated, "admin/desk")["articles"]
    call(
        isolated,
        "admin/decision",
        dict(
            id=identifier, version=draft["version"], action="rewrite", confirmed=True, reason="短く"
        ),
    )
    clock.at = OWNER_STOP + timedelta(days=1)
    authorize_owner_send(manual.current(store, clock, "owner"), until=OWNER_EXTENSION_STOP)
    _confirm_continuity(manual.current(store, clock, "owner"))
    shared_run.move(manual.current(store, clock, "owner"), minute(manual.START, 18, 33))
    run = manual.current(store, clock, "owner")
    scoped, sim, permit = shared_run.session(run)
    inp = shared_io.Inputs(
        as_of=sim.now(),
        until=OWNER_EXTENSION_STOP,
        send_until=OWNER_EXTENSION_STOP,
        material_until=OWNER_EXTENSION_STOP,
        retention_until=OWNER_EXTENSION_STOP,
        newly_authorized=True,
        send=lambda r, p: pytest.fail("no live request"),
    )
    monkeypatch.setattr(Budget, "reserve", lambda *a, **k: pytest.fail("no cost reservation"))
    shared_run.execute(run, inputs=inp)
    assert scoped.get("NEWS", identifier)["rewrite_issue"] == "PERMISSION_CHANGED"
    binding = scoped.get("SETUP", "READY")
    plan = binding["discovery_plan"]
    policy = search.SearchPolicy(131072, plan["until"], True)
    plan.update(routes=["web_search"], search_bounds_verified=True)
    binding["web_search"] = policy.fingerprint
    scoped.commit(binding)
    with shared_io.isolated(scoped, sim, inp):
        client = search.Search(
            scoped,
            sim,
            manual.START + timedelta(days=1),
            permit.grant,
            permit.limit,
            lambda: pytest.fail("no credentials"),
            policy=policy,
        )
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            client._check()


@pytest.fixture
def fresh_review(window_env, monkeypatch):
    from test_six_articles import script

    from pjt03.operations.owner_window import authorize_owner_send

    win, clock = window_env
    shared_run.move(manual.current(win, clock, "owner"), minute(manual.START, 18, 3))
    ext = extend_session(win, clock, "owner", extension_permit=_make_extension_permit(win))
    _migrate_five_rows(win, ext)
    clock.at = OWNER_STOP
    run = manual.current(win, clock, "owner")
    authorize_owner_send(run, until=OWNER_EXTENSION_STOP)
    _confirm_continuity(run)
    scoped, sim, permit = shared_run.session(run)
    end = clock.at + timedelta(hours=2)
    inputs = shared_io.Inputs(
        as_of=sim.now(),
        until=OWNER_EXTENSION_STOP,
        send_until=clock.at + timedelta(minutes=5),
        material_until=end,
        retention_until=end + timedelta(hours=1),
        newly_authorized=True,
        send=lambda *a: pytest.fail("unexpected transport"),
    )
    calls = mock_services(
        (scoped, sim), monkeypatch, lambda at, **kw: ir(at=at, **kw), legacy=False
    )
    script(monkeypatch, calls)
    assert shared_run.execute(run, inputs=inputs)["state"] in ("DONE", "PARTIAL")
    (row,) = scoped.query("NEWS", "")
    assert calls.count("article") == calls.count("check") == 1
    return Desk(scoped, sim, permit), row, end


def test_owner_only_fresh_paper_review(isolated, fresh_review):
    desk, row, end = fresh_review
    clock = desk.store.run.clock
    clock.at = end - timedelta(milliseconds=1)
    response = call(isolated, "admin/desk")
    (item,) = response["articles"]
    assert item["owner_review_until"] == end.isoformat()
    assert "freshness_hours" not in item
    assert item["id"] == row["sk"] and item["version"] == row["revision"]
    assert item["facts"] == row["evidence"]["facts"] and item["claims"]
    assert item["approval_closed"] and not item["editable"] and not item["returnable"]
    assert RUN_ID not in str(response) and "owner_review" not in item
    assert not desk._usable(row) and not desk.listing()[0]
    with pytest.raises(Hold):
        desk.detail(row["sk"])
    for action in ("approve", "approve_both", "approve_question", "rewrite"):
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            desk.decide(
                row["sk"],
                row["revision"],
                action,
                "確認",
                confirmed=True,
                confirmed_article_format="six",
            )
    clock.at = end
    assert not call(isolated, "admin/desk")["articles"]
    clock.at += timedelta(seconds=1)
    assert not call(isolated, "admin/desk")["articles"]


def test_owner_review_rechecks_scope_and_exact_revision(isolated, fresh_review, monkeypatch):
    from dataclasses import replace

    from pjt03.daily.revision import edit
    from pjt03.operations import owner_window

    desk, row, end = fresh_review
    run = desk.store.run
    verify = owner_window.paper_review_until
    assert verify(desk, row) == end.isoformat()
    for bad in (
        dict(row, revision=2),
        dict(row, grant="f" * 64),
        dict(row, state="PUBLISHED"),
        dict(row, item=dict(row["item"], title="変更")),
        dict(row, evidence=dict(row["evidence"], source_version="2612.12345v2")),
        dict(row, evidence=dict(row["evidence"], facts=["別の要旨"])),
        dict(row, retention_until=int(end.timestamp()) + 1),
        dict(row, release={}),
        dict(row, sk="0" * 64),
        dict(row, due="2026-12-21"),
    ):
        assert verify(desk, bad) is None
    with pytest.raises(Hold):
        edit(desk, row["sk"], 1, "article", {}, "変更")
    with pytest.raises(ApiError):
        call(isolated, "admin/desk", user="other")
    with monkeypatch.context() as m:
        m.setenv("OWNER_SUB", "other")
        assert verify(desk, row) is None
    with monkeypatch.context() as m:
        m.setattr(run, "extension", replace(run.extension, run_id="a" * 32))
        assert verify(desk, row) is None
    key = pack(dict(pk=run.base.partition("CONTROL"), sk=owner_window.SEND_KEY[1]))
    run.base.client.delete_item(TableName=run.base.table, Key=key)
    assert not call(isolated, "admin/desk")["articles"]


def test_owner_review_missing_receipt_or_deadline_is_not_legacy(isolated, fresh_review):
    desk, row, _ = fresh_review
    store = desk.store
    physical = dict(TableName=store.table, Key=pack(dict(pk=store.partition("NEWS"), sk=row["sk"])))
    original = store.client.get_item(**physical)["Item"]
    for field in ("retention_until", "owner_review"):
        damaged = dict(original)
        del damaged[field]
        store.client.put_item(TableName=store.table, Item=damaged)
        assert not call(isolated, "admin/desk")["articles"]
        with pytest.raises(Hold, match="PERMISSION_CHANGED"):
            desk.decide(
                row["sk"], 1, "approve", "確認", confirmed=True, confirmed_article_format="six"
            )


def test_owner_review_expires_during_dashboard(isolated, fresh_review, monkeypatch):
    from pjt03.operations import console

    desk, _, end = fresh_review
    original = console.dashboard

    def delayed(*args, **kw):
        result = original(*args, **kw)
        assert result["articles"]
        desk.store.run.clock.at = end
        return result

    monkeypatch.setattr(console, "dashboard", delayed)
    assert not call(isolated, "admin/desk")["articles"]
