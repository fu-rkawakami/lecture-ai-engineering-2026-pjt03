"""Opt-in editorial path for one operator-matched release. No scheduled retries."""

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.calls import Calls, Pause
from pjt03.daily.desk import decision_key, minute
from pjt03.editorial.checks import copied
from pjt03.editorial.paper_pilot import edit_events


def grant_draft(binding, req, approval, plan, day, permit):
    # The URL-fetch grant still ends at the board deadline. Publication of the
    # derived work and temporary retention of facts require a second decision.
    until = min(plan["until"], permit.until)
    if until <= millis(minute(day, 7, 15)):
        raise Hold("INVALID_PERMISSION")
    rights = dict(
        approval=approval.fingerprint,
        event=approval.event_id,
        plan=digest(encoded(plan)),
        grant=permit.grant,
        day=day.isoformat(),
        basis=req["draft_basis"],
        review_until=millis(minute(day, 7, 15)) // 1000,
        until=until,
        routes=sorted({route for route, _ in approval.refs}),
    )
    req["rights"] = rights
    binding.setdefault("release_grants", {})[approval.fingerprint] = digest(encoded(rights))


def allowed(binding, rights, now):
    if not binding:
        return False
    plan = binding.get("discovery_plan", {})
    return bool(
        binding.get("purpose") == "daily"
        and "paused" not in binding
        and "revoked" not in binding
        and rights.get("grant") == binding.get("grant")
        and rights.get("plan") == digest(encoded(plan))
        and rights.get("approval") in binding.get("primary_approvals", [])
        and binding.get("release_grants", {}).get(rights.get("approval")) == digest(encoded(rights))
        and millis(now) < min(rights["until"], binding["until"], plan["until"])
    )


class ReleaseCalls(Calls):
    def __init__(self, desk, day, journal, approval, rights):
        super().__init__(desk, day)
        self.journal = journal
        self.approval = approval
        self.rights = rights

    def validate(self, event, now):
        if (
            self.desk.permit.purpose != "daily"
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


def draft_release(desk, day, journal, event, approval, req):
    rights = req["rights"]
    invoke = ReleaseCalls(desk, day, journal, approval, rights)
    try:
        if desk.store.get("NEWS", event.event_id):
            return "DRAFT_HELD"
        rows = edit_events(
            (event,),
            desk.permit.grant,
            minute(day, 7),
            invoke,
            refill=False,
            banned=desk.permit.banned,
        )
        row = rows[0]
        if row["status"] == "EXCLUDED":
            return "DRAFT_EXCLUDED"
        if row.get("reason") == "DRAFT_LIMIT":
            return "DRAFT_LIMIT"
        if row["status"] != "DRAFT" or copied(
            "\n".join(event.lead.facts), row["selection"]["reason"]
        ):
            return "DRAFT_HELD"
        invoke.validate(event, desk.now())
        release = dict(rights=rights, version=event.lead.version)
        if desk.enqueue(day, event, row, release=release):
            return "DRAFT_REVIEW"
    except Hold, Pause, Conflict:
        # Never replay an unknown or billable result via the evidence queue.
        pass
    return "DRAFT_HELD"


def revoke(desk, identifier, version):
    now = desk.now()
    desk.check(now)
    row = desk.store.get("NEWS", identifier)
    binding = desk.store.get("SETUP", "READY")
    if "release" not in row or row.get("revision") != version or not desk._usable(row, binding):
        raise Hold("REVISION_MISMATCH")
    fingerprint = row["release"]["rights"]["approval"]
    del binding["release_grants"][fingerprint]
    row.update(state="HIDDEN", hidden_at=millis(now))
    row["evidence"].update(facts=[], original_title="利用許可撤回")
    log = dict(
        **decision_key(desk.store, identifier, version),
        at=millis(now),
        grant=desk.permit.grant,
        action="revoke_release",
    )
    # SETUP's own CAS protects both the grant and the row from concurrent approval.
    desk.store.commit(binding, row, log)
