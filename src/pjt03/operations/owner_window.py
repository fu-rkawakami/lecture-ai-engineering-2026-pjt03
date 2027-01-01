"""Explicit, one-run owner access. No change to the scheduled ledger or its deadline."""

import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from pjt03.adapters.dynamo import Store, pack
from pjt03.common.clock import JST, millis, utc
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.daily.policy import OWNER_EXTENSION_POLICY, OWNER_EXTENSION_STOP, OWNER_STOP
from pjt03.editorial.selection import exact

EXTENSION_KEY = ("CONTROL", "SESSION_EXTENSION")
SEND_KEY = ("CONTROL", "OWNER_OPENAI_V1")
PERIOD_LOCK = ("CONTROL", "PERIOD_LOCK")
_CONTINUITY = "OWNER_CONTINUITY_V1#"
_EXTENSION_SCOPE = "owner_window_session"
_EXTENSION_SEAL_TAG = "owner-session-extension-v1"
_EXTENSION_FIELDS = (
    "pk sk revision policy_id purpose scope owner run_id base_grant base_until_ms "
    "extended_until until_ms extension_grant activated_at activated_at_ms permit seal expires_at"
)


@dataclass(frozen=True)
class SessionExtension:
    owner: str
    run_id: str
    base_grant: str
    extension_grant: str
    base_until: datetime
    extended_until: datetime
    until_ms: int
    expires_at: int
    activated_at: datetime
    activated_at_ms: int
    seal: str
    revision: int


def _is_hex(value: object, length: int) -> bool:
    return type(value) is str and bool(re.fullmatch(rf"[a-f0-9]{{{length}}}", value))


def _parse_utc_iso(value: object) -> datetime:
    if type(value) is not str:
        raise ValueError
    return utc(datetime.fromisoformat(value))


def _ttl_seconds(until_ms: int) -> int:
    if type(until_ms) is not int or until_ms <= 0:
        raise ValueError
    return (until_ms + 999) // 1000


def _extension_seal(
    *,
    owner: str,
    run_id: str,
    base_grant: str,
    base_until_ms: int,
    extended_until: str,
    until_ms: int,
    extension_grant: str,
    activated_at: str,
    activated_at_ms: int,
) -> str:
    return digest(
        encoded(
            [
                _EXTENSION_SEAL_TAG,
                owner,
                run_id,
                base_grant,
                base_until_ms,
                extended_until,
                until_ms,
                extension_grant,
                activated_at,
                activated_at_ms,
            ]
        )
    )


def parse_extension_permit(data, *, owner_hash: str, run_id: str, base_grant: str):
    """Validate one owner-signed session extension permit using strict UTC comparisons."""
    try:
        if not isinstance(data, dict) or len(encoded(data)) > 16_384:
            raise ValueError
        exact(
            data,
            "policy_id purpose scope owner run_id base_grant base_expires_at expires_at issued_at",
        )
        base_stop = utc(OWNER_STOP)
        max_stop = utc(OWNER_EXTENSION_STOP)
        if not (
            data["policy_id"] == OWNER_EXTENSION_POLICY
            and data["purpose"] == "early"
            and data["scope"] == _EXTENSION_SCOPE
            and _is_hex(owner_hash, 64)
            and _is_hex(run_id, 32)
            and _is_hex(base_grant, 64)
            and data["owner"] == owner_hash
            and data["run_id"] == run_id
            and data["base_grant"] == base_grant
        ):
            raise ValueError
        base_dt = _parse_utc_iso(data["base_expires_at"])
        ext_until = _parse_utc_iso(data["expires_at"])
        issued = _parse_utc_iso(data["issued_at"])
        if base_dt != base_stop or not (base_stop < ext_until <= max_stop) or issued >= base_stop:
            raise ValueError
        return digest(encoded(data)), ext_until, issued
    except OSError, TypeError, ValueError, OverflowError, RecursionError, RuntimeError, Hold:
        raise Hold("INVALID_PERMISSION") from None


class Window(Store):
    def __init__(self, store):
        super().__init__(store.client, store.settings)
        self.run_id = os.environ.get("OWNER_WINDOW_ID", "")
        if (
            type(store) is not Store
            or store.table != self.table
            or store.settings != OperationsLedger("early")
            or not re.fullmatch("[a-f0-9]{32}", self.run_id)
        ):
            raise Hold("PURPOSE_DENIED")
        self.prefix = "SIM#" + self.run_id + "#"
        self._pending_checks: tuple[dict, ...] = ()

    def partition(self, pk):
        if pk in ("SETUP", "CONTROL"):
            return self.prefix + "OWNER_" + pk
        if pk in (self.prefix + "SETUP", self.prefix + "CONTROL", self.prefix + "PERIOD"):
            return pk
        raise Hold("PURPOSE_DENIED")

    def _extra_checks(self):
        return list(self._pending_checks)

    def commit(self, *rows, extra_checks=(), **conditions):
        for row in rows:
            key = row["pk"], row["sk"]
            # The period mark is what keeps an old run closed. It cannot be added or removed.
            if key == PERIOD_LOCK or row["pk"] == self.prefix + "PERIOD":
                raise Hold("PERMISSION_DENIED")
            if key == ("SETUP", "OWNER_RUN") and row.get("period") != self.get(*key).get("period"):
                raise Hold("PERMISSION_DENIED")
            if row.get("pk") == "CONTROL" and row["sk"].startswith(_CONTINUITY):
                ext = active_extension(self)
                if self.get(*PERIOD_LOCK) or "period" in self.get("SETUP", "OWNER_RUN"):
                    raise Hold("PERMISSION_DENIED")
                if ext is None or row != _continuity_record(
                    ext, row["cost_day"], self.get("SETUP", "OWNER_RUN")["day"]
                ):
                    raise Hold("INVALID_PERMISSION")
                continue
            if (row.get("pk"), row.get("sk")) == SEND_KEY:
                ext = active_extension(self)
                if ext is None or row != _send_record(ext):
                    raise Hold("INVALID_PERMISSION")
                continue
            if (row.get("pk"), row.get("sk")) == EXTENSION_KEY:
                expiry = row.get("expires_at")
                if type(expiry) is not int or not int(OWNER_STOP.timestamp()) < expiry <= int(
                    OWNER_EXTENSION_STOP.timestamp()
                ):
                    raise Hold("INVALID_PERMISSION")
                continue
            if (row.get("pk"), row.get("sk")) == ("SETUP", "OWNER_RUN") and "expires_at" in row:
                ext = active_extension(self)
                if ext is not None and row["expires_at"] == ext.expires_at:
                    continue
            row["expires_at"] = int(OWNER_STOP.timestamp())
        self._pending_checks = tuple(extra_checks)
        try:
            super().commit(*rows, **conditions)
        finally:
            self._pending_checks = ()


def window(store):
    if isinstance(store, Window):
        return store
    from .shared_run import Scoped

    if isinstance(store, Scoped) and isinstance(store.run.base, Window):
        return store.run.base
    return None


def period_marked(store):
    """A run switched to the withdrawn verification period can never reserve or send again."""
    return "period" in getattr(getattr(store, "run", None), "marker", {})


def deadline_for(store, normal):
    return millis(OWNER_STOP) if window(store) else normal


def extension_check(win: Window, ext: SessionExtension) -> dict:
    return dict(
        ConditionCheck=dict(
            TableName=win.table,
            Key=pack(dict(pk=win.partition(EXTENSION_KEY[0]), sk=EXTENSION_KEY[1])),
            ConditionExpression="#rev = :one AND #seal = :seal",
            ExpressionAttributeNames={"#rev": "revision", "#seal": "seal"},
            ExpressionAttributeValues=pack({":one": 1, ":seal": ext.seal}),
        )
    )


def _marker_check(store, marker, owner_hash, permit):
    return dict(
        ConditionCheck=dict(
            TableName=store.table,
            Key=pack(dict(pk=store.partition("SETUP"), sk="OWNER_RUN")),
            ConditionExpression="#rev = :rev AND #owner = :owner AND #run = :run AND #grant = :grant",
            ExpressionAttributeNames={
                "#rev": "revision",
                "#owner": "owner",
                "#run": "run_id",
                "#grant": "grant",
            },
            ExpressionAttributeValues=pack(
                {
                    ":rev": marker["revision"],
                    ":owner": owner_hash,
                    ":run": store.run_id,
                    ":grant": permit.grant,
                }
            ),
        )
    )


def extend_session(store, clock, owner, *, extension_permit) -> SessionExtension:
    """Append one immutable extension record for the existing owner Window session."""
    from . import runtime

    if not isinstance(store, Window) or not owner or owner != os.environ.get("OWNER_SUB"):
        raise Hold("PERMISSION_DENIED")
    try:
        now = utc(clock.now())
    except AttributeError, TypeError, ValueError:
        raise Hold("PERMISSION_DENIED") from None
    base_stop = utc(OWNER_STOP)
    base_until_ms = millis(OWNER_STOP)
    base_ttl = int(OWNER_STOP.timestamp())
    setup = store.get("SETUP", "READY")
    marker = store.get("SETUP", "OWNER_RUN")
    control = store.get("CONTROL", "PERMISSION")
    owner_hash = digest(encoded(owner))
    if not (
        setup
        and marker
        and control
        and setup.get("owner_window") is True
        and setup.get("purpose") == "early"
        and "paused" not in setup
        and "revoked" not in setup
        and setup.get("until") == base_until_ms
        and type(setup.get("revision")) is int
        and marker.get("shared_daily") is True
        and marker.get("run_id") == store.run_id
        and marker.get("owner") == owner_hash
        and marker.get("grant") == setup.get("grant")
        and marker.get("expires_at") == base_ttl
        and type(marker.get("revision")) is int
    ):
        raise Hold("PERMISSION_CHANGED")
    permit = runtime.permit_for(store, control.get("data"))
    if permit.grant != setup["grant"] or permit.until != base_until_ms:
        raise Hold("PERMISSION_CHANGED")
    if now >= base_stop or millis(now) >= min(
        permit.until, setup["until"], marker["expires_at"] * 1000
    ):
        raise Hold("PERMISSION_CHANGED")
    if store.get(*EXTENSION_KEY):
        raise Hold("INVALID_PERMISSION")
    ext_grant, ext_until, issued = parse_extension_permit(
        extension_permit,
        owner_hash=owner_hash,
        run_id=store.run_id,
        base_grant=permit.grant,
    )
    if issued > now:
        raise Hold("INVALID_PERMISSION")
    extended_until_iso = ext_until.isoformat()
    until_ms = millis(ext_until)
    expires_at = _ttl_seconds(until_ms)
    activated_iso = now.isoformat()
    activated_ms = millis(now)
    seal = _extension_seal(
        owner=owner_hash,
        run_id=store.run_id,
        base_grant=permit.grant,
        base_until_ms=base_until_ms,
        extended_until=extended_until_iso,
        until_ms=until_ms,
        extension_grant=ext_grant,
        activated_at=activated_iso,
        activated_at_ms=activated_ms,
    )
    record = dict(
        pk=EXTENSION_KEY[0],
        sk=EXTENSION_KEY[1],
        policy_id=OWNER_EXTENSION_POLICY,
        purpose="early",
        scope=_EXTENSION_SCOPE,
        owner=owner_hash,
        run_id=store.run_id,
        base_grant=permit.grant,
        base_until_ms=base_until_ms,
        extended_until=extended_until_iso,
        until_ms=until_ms,
        extension_grant=ext_grant,
        activated_at=activated_iso,
        activated_at_ms=activated_ms,
        permit=extension_permit,
        seal=seal,
        expires_at=expires_at,
    )
    marker_check = _marker_check(store, marker, owner_hash, permit)
    if utc(clock.now()) >= base_stop:
        raise Hold("PERMISSION_CHANGED")
    store.commit(
        record,
        active_grant=permit.grant,
        setup_revision=setup["revision"],
        extra_checks=(marker_check,),
    )
    return SessionExtension(
        owner=owner_hash,
        run_id=store.run_id,
        base_grant=permit.grant,
        extension_grant=ext_grant,
        base_until=base_stop,
        extended_until=ext_until,
        until_ms=until_ms,
        expires_at=expires_at,
        activated_at=now,
        activated_at_ms=activated_ms,
        seal=seal,
        revision=record["revision"],
    )


def active_extension(store, *, owner=None, marker=None, setup=None) -> SessionExtension | None:
    """Return and strictly validate the append-only extension record, or None if absent."""
    win = window(store)
    if win is None:
        return None
    rec = win.get(*EXTENSION_KEY)
    if not rec:
        return None
    try:
        exact(rec, _EXTENSION_FIELDS)
        if setup is None:
            setup = win.get("SETUP", "READY")
        if marker is None:
            marker = win.get("SETUP", "OWNER_RUN")
        base_stop = utc(OWNER_STOP)
        max_stop = utc(OWNER_EXTENSION_STOP)
        base_until_ms = millis(OWNER_STOP)
        base_ttl = int(OWNER_STOP.timestamp())
        owner_env = os.environ.get("OWNER_SUB")
        if not (
            rec.get("revision") == 1
            and rec.get("policy_id") == OWNER_EXTENSION_POLICY
            and rec.get("purpose") == "early"
            and rec.get("scope") == _EXTENSION_SCOPE
            and setup
            and marker
            and setup.get("owner_window") is True
            and setup.get("purpose") == "early"
            and "paused" not in setup
            and "revoked" not in setup
            and setup.get("until") == base_until_ms
            and marker.get("shared_daily") is True
            and marker.get("run_id") == win.run_id
            and _is_hex(rec.get("owner"), 64)
            and rec["owner"] == marker.get("owner")
            and (owner is None or rec["owner"] == digest(encoded(owner)))
            and (not owner_env or rec["owner"] == digest(encoded(owner_env)))
            and rec.get("run_id") == win.run_id
            and rec.get("base_grant") == setup.get("grant") == marker.get("grant")
            and rec.get("base_until_ms") == base_until_ms
        ):
            raise ValueError
        ext_grant, ext_until, issued = parse_extension_permit(
            rec["permit"],
            owner_hash=rec["owner"],
            run_id=win.run_id,
            base_grant=rec["base_grant"],
        )
        activated_dt = _parse_utc_iso(rec["activated_at"])
        extended_dt = _parse_utc_iso(rec["extended_until"])
        if not (
            rec["extension_grant"] == ext_grant
            and issued <= activated_dt < base_stop
            and type(rec["activated_at_ms"]) is int
            and rec["activated_at_ms"] == millis(activated_dt)
            and extended_dt == ext_until
            and base_stop < extended_dt <= max_stop
            and type(rec["until_ms"]) is int
            and rec["until_ms"] == millis(extended_dt)
            and type(rec["expires_at"]) is int
            and rec["expires_at"] == _ttl_seconds(rec["until_ms"])
            and marker.get("expires_at") in (base_ttl, rec["expires_at"])
        ):
            raise ValueError
        expected_seal = _extension_seal(
            owner=rec["owner"],
            run_id=rec["run_id"],
            base_grant=rec["base_grant"],
            base_until_ms=rec["base_until_ms"],
            extended_until=rec["extended_until"],
            until_ms=rec["until_ms"],
            extension_grant=rec["extension_grant"],
            activated_at=rec["activated_at"],
            activated_at_ms=rec["activated_at_ms"],
        )
        if rec["seal"] != expected_seal:
            raise ValueError
        return SessionExtension(
            owner=rec["owner"],
            run_id=rec["run_id"],
            base_grant=rec["base_grant"],
            extension_grant=rec["extension_grant"],
            base_until=base_stop,
            extended_until=extended_dt,
            until_ms=rec["until_ms"],
            expires_at=rec["expires_at"],
            activated_at=activated_dt,
            activated_at_ms=rec["activated_at_ms"],
            seal=rec["seal"],
            revision=rec["revision"],
        )
    except OSError, TypeError, ValueError, OverflowError, RecursionError, RuntimeError, Hold:
        raise Hold("PERMISSION_CHANGED") from None


def _continuity_record(ext, cost_day, manual_day):
    day = date.fromisoformat(cost_day)
    midnight = datetime.combine(day + timedelta(days=1), datetime.min.time(), JST)
    return dict(
        pk="CONTROL",
        sk=_CONTINUITY + cost_day + "#" + manual_day,
        scope="costs-stops-pending-replay-drafts-v1",
        owner=ext.owner,
        run_id=ext.run_id,
        base_grant=ext.base_grant,
        extension_grant=ext.extension_grant,
        session_seal=ext.seal,
        cost_day=cost_day,
        manual_day=manual_day,
        expires_at=min(int(midnight.timestamp()), ext.expires_at),
    )


def confirm_owner_continuity(run, *, cost_day, costs, stops, pending, replay, drafts):
    """Operator only. Verify all five histories independently, including physically lost rows.

    Absence from this store cannot establish continuity. Do not confirm if any
    restriction, unresolved attempt or charge is missing from the active controls.
    """
    from .shared_run import session

    session(run)
    until = owner_send_deadline(run)
    now = utc(run.clock.now())
    if (
        "period" in run.marker
        or not utc(OWNER_STOP) <= now < until
        or cost_day != now.astimezone(JST).date().isoformat()
        or any(v is not True for v in (costs, stops, pending, replay, drafts))
    ):
        raise Hold("PERMISSION_DENIED")
    run.base.commit(
        _continuity_record(run.extension, cost_day, run.day.isoformat()),
        active_grant=run.permit.grant,
        extra_checks=(
            _marker_check(run.base, run.marker, run.extension.owner, run.permit),
            extension_check(run.base, run.extension),
        ),
    )


def check_owner_continuity(store, now):
    """After the normal send grant check, require today's independent attestation."""
    run = store.run
    if "period" in run.marker or run.base.get(*PERIOD_LOCK):
        raise Hold("PERMISSION_CHANGED")
    day = now.astimezone(JST).date().isoformat()
    expected = _continuity_record(run.extension, day, run.day.isoformat())
    record = run.base.get("CONTROL", expected["sk"])
    if (
        encoded(record) != encoded(dict(expected, revision=1))
        or run.clock.now().timestamp() >= expected["expires_at"]
    ):
        raise Hold("PERMISSION_CHANGED")


def _send_record(ext: SessionExtension) -> dict:
    return dict(
        pk=SEND_KEY[0],
        sk=SEND_KEY[1],
        owner=ext.owner,
        run_id=ext.run_id,
        base_grant=ext.base_grant,
        session_seal=ext.seal,
        scope="owner_manual_openai_v1",
        until_ms=ext.until_ms,
        expires_at=ext.expires_at,
    )


def authorize_owner_send(run, *, until: datetime) -> None:
    """Operator only. A separate, create-only grant for this exact extended session."""
    from .shared_run import session

    session(run)
    ext = run.extension
    owner = os.environ.get("OWNER_SUB")
    if (
        not isinstance(run.base, Window)
        or ext is None
        or not owner
        or digest(encoded(owner)) != ext.owner
        or utc(until) != ext.extended_until
        or not utc(OWNER_STOP) <= utc(run.clock.now()) < ext.extended_until
    ):
        raise Hold("PERMISSION_DENIED")
    run.base.commit(
        _send_record(ext),
        active_grant=ext.base_grant,
        extra_checks=(
            _marker_check(run.base, run.marker, ext.owner, run.permit),
            extension_check(run.base, ext),
        ),
    )


def owner_send_deadline(run) -> datetime:
    """Called after Scoped.check(). Re-read the independent grant on each send."""
    ext = run.extension
    if (
        not isinstance(run.base, Window)
        or ext is None
        or ext.base_grant != run.permit.grant
        or ext.owner != digest(encoded(os.environ.get("OWNER_SUB", "")))
        or encoded(run.base.get(*SEND_KEY)) != encoded(dict(_send_record(ext), revision=1))
    ):
        raise Hold("PERMISSION_CHANGED")
    return ext.extended_until


def _review_seal(run, row):
    # The session seal binds the owner, run and base grant. The send grant is create-only.
    draft = {
        k: v
        for k, v in row.items()
        if v is not None and k not in ("revision", "expires_at", "owner_review")
    }
    return digest(encoded(["owner-paper-review-v1", _send_record(run.extension), draft]))


def bind_paper_review(desk, day, event, row):
    """Only an initial NEWS write from the new, verified inbox can receive a review receipt."""
    from pjt03.common.rehearsal import rehearsal
    from pjt03.daily.calls import Calls

    store = desk.store
    if window(store) is None or utc(store.run.clock.now()) < utc(OWNER_STOP):
        return
    io = rehearsal.get()
    if not io or io.store is not store or not io.inputs or io.inputs.send_until is None:
        raise Hold("PERMISSION_CHANGED")
    sender = Calls(desk, day)
    sender.validate(event, desk.now())
    # The completed check already required a live send window. Saving and
    # reading the checked draft use the material and retention deadlines.
    end = io.new_material_deadline()
    sender._check_owner_paper(event, end)
    row["retention_until"] = int(end.timestamp())
    row["owner_review"] = _review_seal(store.run, row)


def paper_review_until(desk, row):
    """An admin projection only. Never confer publication, approval or model access."""
    from pjt03.common.clock import JST
    from pjt03.daily import early
    from pjt03.operations.shared_run import Scoped

    store = desk.store
    end = row.get("retention_until")
    if (
        not isinstance(store, Scoped)
        or window(store) is None
        or store.extension is None
        or desk.permit.purpose != "early"
        or row.get("grant") != store.extension.base_grant
        or row.get("state") != "READY"
        or "release" in row
        or type(row.get("revision")) is not int
        or row["revision"] != 1
        or type(end) is not int
        or not int(OWNER_STOP.timestamp()) < end <= store.extension.expires_at
        or row.get("owner_review") != _review_seal(store.run, row)
        or millis(desk.now()) // 1000 >= early.evidence_end(row)
    ):
        return None
    try:
        allowed_until = owner_send_deadline(store.run)
    except Hold:
        return None
    until = datetime.fromtimestamp(end, JST)
    if utc(OWNER_STOP) <= utc(store.run.clock.now()) < until <= allowed_until:
        return until.isoformat()
    return None


def session_deadline_utc(store, *, owner=None, marker=None, setup=None) -> datetime | None:
    """Return the validated UTC deadline for a Window session, or None for non-Window."""
    if window(store) is None:
        return None
    ext = active_extension(store, owner=owner, marker=marker, setup=setup)
    return ext.extended_until if ext is not None else utc(OWNER_STOP)


def prepare(store, clock, owner, *, permit_data, routes, bulletins):
    """Operator only. Admit fresh permissions, never import evidence or decisions."""
    from . import bulletin_updates, discovery, runtime

    if not isinstance(store, Window) or not owner or owner != os.environ.get("OWNER_SUB"):
        raise Hold("PERMISSION_DENIED")
    now = clock.now()
    permit = runtime.permit_for(store, permit_data)
    if millis(now) >= permit.until or store.get("SETUP", "READY"):
        raise Hold("INVALID_PERMISSION")
    binding = dict(
        pk="SETUP",
        sk="READY",
        grant=permit.grant,
        purpose=permit.purpose,
        until=permit.until,
        limit=permit.limit,
        owner_window=True,
        count=len(permit.excluded),
        extended=False,
    )
    discovery.configure(binding, routes)
    for name in bulletins:
        bulletin_updates.register(binding, name, now, checked=True, owner_approved=True)
    store.commit(binding, dict(pk="CONTROL", sk="PERMISSION", data=permit_data))
