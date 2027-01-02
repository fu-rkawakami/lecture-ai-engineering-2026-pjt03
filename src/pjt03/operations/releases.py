"""Opt-in editorial path for one operator-matched release. No scheduled retries."""

from pjt03.adapters.dynamo import Store
from pjt03.common.clock import closed, earliest, millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.common.rehearsal import material_end
from pjt03.daily import early
from pjt03.daily.calls import Calls
from pjt03.daily.desk import decision_key, minute, stored_ends
from pjt03.daily.read_model import (
    ReadModelArticle,
    any_source_stopped,
    article_stop_write,
    find_read_news_body_for_takedown,
    read_model_expiry_sec,
    real_now_ms,
    stop_pk,
    takedown_decision_key,
    takedown_versions,
)

from . import fulltext
from .release_identity import announcement_key, coverage_key
from .runtime import ends_at


def grant_draft(binding, req, approval, plan, day, permit):
    # The URL-fetch grant still ends at the board deadline. Publication of the
    # derived work and temporary retention of facts require a second decision.
    until = material_end(plan["until"], permit.until)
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
        return False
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
        and fulltext.permitted(binding, rights, now)
        and not closed(now, rights["until"], binding["until"], plan["until"])
    )


def publication_end(row, binding, permit, *, published=False):
    """The first real moment, in ms, that ends any permission or storage behind this article.

    Editing deadlines follow the business clock and are not read here. A source that should
    have an end but has none is refused. Only a scope may be granted without a closing date.

    A `published` article is shown while its own permissions last. A paper then outlives the
    plan that found it, and only a manual run gives every row an end of its own.
    """
    try:
        plan = binding.get("discovery_plan")
        if published and "release" not in row:
            plan = None
        scopes = [permit.until, binding["until"], *([plan["until"]] if plan else [])]
        manual = not published or permit.until is None
        ends = [end * 1000 for end in stored_ends(row, manual)]
        if "release" in row:
            rights = row["release"]["rights"]
            ends.append(rights["until"])
            if "document" in rights:
                rule = binding["fulltext_grants"][rights["event"]]
                ends += [rule["store"], rule["publish"]]
            if "record_grant" in rights:
                ends.append(binding["record_grants"][rights["record_grant"]]["until"])
        if any(type(end) is not int for end in ends):
            raise TypeError
    except KeyError, TypeError:
        raise Hold("PERMISSION_CHANGED") from None
    return earliest(*scopes, *ends)


def last_second(desk, binding, news):
    """From this second, no operation on this article is valid. It is never rounded up."""
    ends = [desk.permit.until, ends_at(desk.store)]
    if isinstance(news, ReadModelArticle):
        if not isinstance(binding, dict) or "until" not in binding:
            raise Hold("PERMISSION_CHANGED")
        binding_until = binding["until"]
        if binding_until is not None and type(binding_until) is not int:
            raise Hold("PERMISSION_CHANGED")
        ends.append(binding_until)
        ends.append(read_model_expiry_sec(news) * 1000)
    elif news is not None:
        ends.append(publication_end(news, binding, desk.permit, published=True))
    end = earliest(*ends)
    if type(end) is not int:
        raise Hold("PERMISSION_CHANGED")
    return end // 1000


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
            or any_source_stopped(self.desk.store, self.rights, is_rights=True)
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
    if not row and stop_pk(desk.store) is not None:
        read_body = find_read_news_body_for_takedown(
            desk.store, identifier, expected_grant=desk.permit.grant
        )
        if (
            read_body is None
            or read_body.get("item", {}).get("news_kind") != "product"
            or version not in takedown_versions(desk.store, identifier, read_body)
        ):
            raise Hold("REVISION_MISMATCH")
        phys_news = Store.get(desk.store, "NEWS", identifier)
        fingerprint = (
            phys_news.get("release", {}).get("rights", {}).get("approval")
            if isinstance(phys_news, dict)
            else None
        )
        rows = []
        if fingerprint and fingerprint in binding.get("release_grants", {}):
            del binding["release_grants"][fingerprint]
            rows.append(binding)
        key = takedown_decision_key(desk.store, identifier, version, now, suffix="REVOKE")
        log = dict(
            **key,
            at=millis(now),
            grant=desk.permit.grant,
            action="revoke_release",
            read_model_only=True,
        )
        extra, stop_checks = article_stop_write(
            desk.store, identifier, real_now_ms(desk.store, now)
        )
        conditions = dict(unchanged=stop_checks)
        if not rows:
            conditions.update(
                active_grant=desk.permit.grant,
                setup_revision=binding["revision"],
            )
        desk.store.commit(*rows, log, *extra, **conditions)
        return
    if (
        "release" not in row
        or row.get("revision") != version
        or not desk._known(row)
        or not desk._usable(row, binding)
    ):
        raise Hold("REVISION_MISMATCH")
    was_published = row["state"] == "PUBLISHED"
    fingerprint = row["release"]["rights"]["approval"]
    del binding["release_grants"][fingerprint]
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
    extra, stop_checks = (
        article_stop_write(desk.store, identifier, real_now_ms(desk.store, now))
        if was_published
        else ((), ())
    )
    # SETUP's own CAS protects both the grant and the row from concurrent approval.
    desk.store.commit(binding, row, log, *extra, unchanged=stop_checks)
