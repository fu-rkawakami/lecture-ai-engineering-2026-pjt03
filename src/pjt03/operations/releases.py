"""Opt-in editorial path for one operator-matched release. No scheduled retries."""

from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily import early
from pjt03.daily.calls import Calls
from pjt03.daily.desk import decision_key, minute

from .release_identity import announcement_key, coverage_key


def grant_draft(binding, req, approval, plan, day, permit):
    # The URL-fetch grant still ends at the board deadline. Publication of the
    # derived work and temporary retention of facts require a second decision.
    until = min(plan["until"], permit.until)
    if until <= millis(minute(day, 7, 15)):
        raise Hold("INVALID_PERMISSION")
    rights = dict(
        approval=approval.fingerprint,
        source_kind=approval.primary.source.source_id,
        source_date=approval.primary.announcement.day.isoformat(),
        event=approval.event_id,
        plan=digest(encoded(plan)),
        grant=permit.grant,
        day=day.isoformat(),
        basis=req["draft_basis"],
        review_until=millis(minute(day, 7, 15)) // 1000,
        until=until,
        routes=sorted({route for route, _ in approval.refs}),
    )
    if approval.primary.kind != "cloud_notes":
        if not (identity := announcement_key(req)):
            raise Hold("INVALID_PERMISSION")
        rights["announcement_key"] = identity
        if comparison := coverage_key(req):
            rights["coverage_key"] = comparison
    if permit.purpose == "early":
        rights["check_cap"] = 8192
    if approval.rule_id is not None:
        from .feed_rules import _expires

        rights["rule_id"] = approval.rule_id
        rights["until"] = min(until, _expires(binding["feed_rules"][approval.rule_id]["until"]))
    if extra := early.carry_limit(day, permit.purpose, rights["until"]):
        rights["carry_until"] = extra
    req["rights"] = rights
    binding.setdefault("release_grants", {})[approval.fingerprint] = digest(encoded(rights))


def _registered(binding, rights):
    if "press" in rights:
        return (
            rights["approval"] in binding.get("primary_approvals", ())
            and binding.get("press_grants", {}).get(rights["approval"]) == rights["basis"]
        )
    if "bulletin" in rights:
        from .bulletin_updates import active

        return active(binding, rights)
    if "garden_grant" in rights:
        from datetime import date

        from .cloud_updates import garden_enabled

        if not garden_enabled(
            binding, rights["rule_id"], date.fromisoformat(rights["day"])
        ) or rights["garden_grant"] != digest(encoded(binding["garden_grant"])):
            return False
    if "record_grant" in rights:
        from .record_updates import active as record_active

        return record_active(binding, rights)
    return rights.get("approval") in binding.get("primary_approvals", [])


def allowed(binding, rights, now):
    if not binding:
        return False
    from .feed_rules import active

    plan = binding.get("discovery_plan", {})
    return bool(
        bool(plan)
        and binding.get("purpose") in ("daily", "early")
        and "paused" not in binding
        and "revoked" not in binding
        and rights.get("grant") == binding.get("grant")
        and rights.get("plan") == digest(encoded(plan))
        and ("rule_id" not in rights or active(binding, rights["rule_id"], now))
        and _registered(binding, rights)
        and binding.get("release_grants", {}).get(rights.get("approval")) == digest(encoded(rights))
        and millis(now) < min(rights["until"], binding["until"], plan["until"])
    )


class ReleaseCalls(Calls):
    def __init__(self, desk, day, journal, approval, rights):
        super().__init__(desk, day)
        self.journal = journal
        self.approval = approval
        self.rights = rights
        self.publisher_check = rights.get("check_cap") == 8192

    def validate(self, event, now):
        if (
            self.desk.permit.purpose not in ("daily", "early")
            or self.journal.runs.store is not self.desk.store
            or self.journal.permit is not self.desk.permit
            or event.event_id in self.desk.permit.excluded
            or self.rights["event"] != event.event_id
            or self.rights["day"] != self.day.isoformat()
            or self.rights["approval"] != self.approval.fingerprint
            or not allowed(self.desk.store.get("SETUP", "READY"), self.rights, now)
        ):
            raise Hold("PERMISSION_CHANGED")
        # Reconfirm the immutable evidence and exact grant even on a cache hit.
        self.journal.editorial_inputs(event, "select", approval=self.approval)

    def request(self, event, stage, fields):
        return self.journal.editorial_inputs(event, stage, approval=self.approval, **fields)


def revoke(desk, identifier, version):
    now = desk.now()
    desk.check(now)
    row = desk.store.get("NEWS", identifier)
    binding = desk.store.get("SETUP", "READY")
    if "release" not in row or row.get("revision") != version or not desk._usable(row, binding):
        raise Hold("REVISION_MISMATCH")
    fingerprint = row["release"]["rights"]["approval"]
    del binding["release_grants"][fingerprint]
    changes = []
    if "press" in row["release"]["rights"]:
        del binding["press_grants"][fingerprint]
        binding["primary_approvals"].remove(fingerprint)
        edition = row["release"]["rights"]["day"]
        cache = desk.store.get("CACHE", "PRESS#" + edition)
        marker = desk.store.get("PRESS", edition)
        if cache and marker and digest(encoded(cache["rows"])) == marker["checksum"]:
            cache["rows"] = [r for r in cache["rows"] if r["rights"]["approval"] != fingerprint]
            marker["checksum"] = digest(encoded(cache["rows"]))
            changes.extend((cache, marker))
    row.pop("rewrite_note", None)
    row.pop("previous", None)
    row.update(state="HIDDEN", hidden_at=millis(now))
    row["evidence"].update(facts=[], original_title="利用許可撤回")
    log = dict(
        **decision_key(desk.store, identifier, version),
        at=millis(now),
        grant=desk.permit.grant,
        action="revoke_release",
    )
    # SETUP's own CAS protects both the grant and the row from concurrent approval.
    desk.store.commit(binding, row, log, *changes)
