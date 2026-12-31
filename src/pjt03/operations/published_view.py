"""Read-only owner access to approved published editions via CONTROL/PUBLISHED_VIEW_V1."""

import os
import re
from datetime import UTC, date, datetime

from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.approval import is_approved
from pjt03.daily.policy import OWNER_EXTENSION_STOP, OWNER_STOP
from pjt03.daily.publication import ISSUE, publication_metrics
from pjt03.editorial.selection import exact
from pjt03.operations.owner_window import active_extension, window

PUBLISHED_VIEW_KEY = ("CONTROL", "PUBLISHED_VIEW_V1")
PUBLISHED_VIEW_POLICY = "owner-published-view-v1"
PUBLISHED_VIEW_ISSUE_CUTOFF = datetime(2026, 12, 31, 18, 0, tzinfo=JST)

_RECORD_FIELDS = (
    "pk sk revision revoked policy_id owner run_id base_grant extension_grant "
    "issued_at_ms old_until_ms until_ms entries expires_at seal"
)
_ENTRY_FIELDS = (
    "event listed article_seal published_revision source_version rights_hash "
    "issue_hash source_basis license terms_hash source_cap_ms"
)
_ISSUE_HASH_FIELDS = ("grant", "sk", "at", "ids", "seals", "publication_snapshot")
_MAX_ENTRIES = 20


def _is_hex64(value: object) -> bool:
    return type(value) is str and bool(re.fullmatch(r"[a-f0-9]{64}", value))


def _is_nonempty_str(value: object) -> bool:
    return type(value) is str and bool(value.strip())


def _is_int(value: object) -> bool:
    return type(value) is int


def issue_digest(issue: dict) -> str:
    if not isinstance(issue, dict) or not all(k in issue for k in _ISSUE_HASH_FIELDS):
        raise ValueError("missing issue hash fields")
    return digest(encoded({k: issue[k] for k in _ISSUE_HASH_FIELDS}))


def record_seal(record: dict) -> str:
    if not isinstance(record, dict) or record.get("pk") != "CONTROL":
        raise ValueError("record must use logical pk CONTROL")
    payload = {k: v for k, v in record.items() if k != "seal"}
    return digest(encoded(payload))


def active_published_view(store) -> dict | None:
    """Strongly consistent, uncached read and strict validation of PUBLISHED_VIEW_V1."""
    from pjt03.operations.shared_run import Scoped

    win = window(store)
    if win is None or not isinstance(store, Scoped):
        return None
    try:
        setup = win.get("SETUP", "READY")
        marker = win.get("SETUP", "OWNER_RUN")
        ext = active_extension(win, setup=setup, marker=marker)
        if ext is None:
            return None
        rec = win.get(*PUBLISHED_VIEW_KEY)
        if not rec:
            return None
        if not isinstance(rec, dict):
            raise ValueError
        exact(rec, _RECORD_FIELDS)
        if not (
            rec["pk"] == PUBLISHED_VIEW_KEY[0]
            and rec["sk"] == PUBLISHED_VIEW_KEY[1]
            and _is_int(rec["revision"])
            and rec["revision"] == 1
            and rec["revoked"] is False
            and rec["policy_id"] == PUBLISHED_VIEW_POLICY
            and _is_hex64(rec["owner"])
            and rec["owner"] == marker.get("owner") == ext.owner
            and rec["run_id"] == win.run_id == marker.get("run_id") == ext.run_id
            and rec["base_grant"] == setup.get("grant") == marker.get("grant") == ext.base_grant
            and rec["extension_grant"] == ext.extension_grant
        ):
            raise ValueError
        owner_env = os.environ.get("OWNER_SUB")
        if owner_env and rec["owner"] != digest(encoded(owner_env)):
            raise ValueError
        old_until_ms = rec["old_until_ms"]
        until_ms = rec["until_ms"]
        issued_at_ms = rec["issued_at_ms"]
        expires_at = rec["expires_at"]
        base_stop_ms = millis(OWNER_STOP)
        max_stop_ms = millis(OWNER_EXTENSION_STOP)
        cutoff_ms = millis(PUBLISHED_VIEW_ISSUE_CUTOFF)
        if not (
            _is_int(old_until_ms)
            and _is_int(until_ms)
            and _is_int(issued_at_ms)
            and _is_int(expires_at)
            and old_until_ms == base_stop_ms == setup.get("until")
            and old_until_ms < until_ms <= max_stop_ms
            and until_ms == ext.until_ms
            and until_ms % 1000 == 0
            and expires_at == until_ms // 1000 == ext.expires_at
            and ext.activated_at_ms <= issued_at_ms < old_until_ms
            and issued_at_ms < cutoff_ms
            and _is_hex64(rec["seal"])
            and rec["seal"] == record_seal(rec)
        ):
            raise ValueError
        entries = rec["entries"]
        if type(entries) is not list or not (1 <= len(entries) <= _MAX_ENTRIES):
            raise ValueError
        by_event: dict[str, dict] = {}
        prev_event = None
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError
            exact(entry, _ENTRY_FIELDS)
            event = entry["event"]
            listed = entry["listed"]
            cap_ms = entry["source_cap_ms"]
            pub_rev = entry["published_revision"]
            if not (
                _is_nonempty_str(event)
                and (prev_event is None or prev_event < event)
                and _is_nonempty_str(listed)
                and date.fromisoformat(listed).isoformat() == listed
                and _is_hex64(entry["article_seal"])
                and _is_int(pub_rev)
                and pub_rev > 0
                and _is_nonempty_str(entry["source_version"])
                and _is_hex64(entry["rights_hash"])
                and _is_hex64(entry["issue_hash"])
                and _is_nonempty_str(entry["source_basis"])
                and _is_nonempty_str(entry["license"])
                and _is_hex64(entry["terms_hash"])
                and _is_int(cap_ms)
                and old_until_ms < cap_ms <= until_ms
            ):
                raise ValueError
            prev_event = event
            by_event[event] = entry
        return dict(
            record=rec,
            ext=ext,
            old_until_ms=old_until_ms,
            until_ms=until_ms,
            entries=by_event,
        )
    except (
        OSError,
        TypeError,
        ValueError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
        RuntimeError,
        Hold,
    ):
        return None


def allowed_published_view(desk, row, binding, real_now, *, at) -> bool:
    """Allow read-only display of one explicitly authorized, published edition after OWNER_STOP."""
    try:
        now_ms = millis(real_now)
        old_stop_ms = millis(OWNER_STOP)
        if now_ms < old_stop_ms:
            return False
        if (
            desk.permit.purpose != "early"
            or not binding
            or "paused" in binding
            or "revoked" in binding
            or binding.get("purpose") != "early"
            or binding.get("grant") != desk.permit.grant
        ):
            return False
        evidence = row.get("evidence")
        if not (
            row.get("state") == "PUBLISHED"
            and "archived_at" not in row
            and "release" in row
            and row.get("grant") == desk.permit.grant
            and row.get("sk") not in desk.permit.excluded
            and isinstance(evidence, dict)
            and "facts" in evidence
            and type(evidence["facts"]) is list
            and len(evidence["facts"]) == 0
            and evidence.get("original_title") == "審査期限終了"
            and _is_hex64(row.get("retired_hash"))
            and not any(
                k in row
                for k in ("lead_facts_binding", "discovery_source_ids", "rewrite_note", "previous")
            )
            and is_approved(row)
            and _is_int(row.get("published_revision"))
            and 0 < row["published_revision"] <= row.get("revision", 0)
            and _is_nonempty_str(row.get("listed"))
        ):
            return False
        if "retention_until" in row:
            ret = row["retention_until"]
            if not _is_int(ret) or now_ms >= ret * 1000:
                return False
        release = row["release"]
        rights = release["rights"]
        # The legacy viewing extension never extends a page-specific publication grant.
        if "document" in rights or "fulltext" in rights:
            return False
        if not (
            rights.get("event") == row["sk"]
            and rights.get("day") == row["due"]
            and rights.get("review_until") == row["review_until"]
            and release.get("version") == row["evidence"].get("source_version")
            and (
                not ("record_grant" in rights or "bulletin" in rights)
                or rights.get("version") == release["version"]
            )
            and rights.get("grant") == desk.permit.grant
            and rights.get("until") == old_stop_ms
            and binding.get("until") == old_stop_ms
            and binding.get("discovery_plan", {}).get("until") == old_stop_ms
        ):
            return False
        if "rule_id" in rights:
            from pjt03.operations.feed_rules import _expires

            rule = binding.get("feed_rules", {}).get(rights["rule_id"])
            if not isinstance(rule, dict) or _expires(rule["until"]) < old_stop_ms:
                return False
        if "bulletin" in rights:
            b_item = binding.get("bulletin_grants", {}).get(rights["bulletin"])
            b_until = b_item.get("rule", {}).get("until") if isinstance(b_item, dict) else None
            if not _is_int(b_until) or b_until < old_stop_ms:
                return False
        if "record_grant" in rights:
            r_rule = binding.get("record_grants", {}).get(rights["record_grant"])
            r_until = r_rule.get("until") if isinstance(r_rule, dict) else None
            if (
                not isinstance(r_rule, dict)
                or "revoked" in r_rule
                or not _is_int(r_until)
                or r_until < old_stop_ms
            ):
                return False
        pv = active_published_view(desk.store)
        if pv is None or pv["record"]["base_grant"] != desk.permit.grant:
            return False
        entry = pv["entries"].get(row["sk"])
        if entry is None:
            return False
        if not (
            pv["old_until_ms"]
            <= now_ms
            < min(pv["until_ms"], entry["source_cap_ms"], pv["ext"].until_ms)
        ):
            return False
        if not (
            entry["listed"] == row["listed"]
            and entry["article_seal"] == row["seal"]
            and entry["published_revision"] == row["published_revision"]
            and entry["source_version"] == row["evidence"]["source_version"]
            and entry["rights_hash"] == digest(encoded(rights))
        ):
            return False
        issue = desk.store.get(ISSUE, row["listed"])
        if not issue or issue.get("grant") != row["grant"] or issue.get("sk") != row["listed"]:
            return False
        issue_at = issue.get("at")
        if not _is_int(issue_at) or not (0 < issue_at < old_stop_ms):
            return False
        rank = row.get("rank")
        ids = issue.get("ids")
        seals = issue.get("seals")
        if not (
            _is_int(rank)
            and type(ids) is list
            and type(seals) is list
            and len(ids) == len(seals)
            and 0 < rank <= len(ids)
            and ids[rank - 1] == row["sk"]
            and seals[rank - 1] == row["seal"]
            and publication_metrics(issue).get("publication_integrity") == "OK"
            and entry["issue_hash"] == issue_digest(issue)
        ):
            return False
        from pjt03.operations.releases import allowed

        issue_at_dt = datetime.fromtimestamp(issue_at / 1000, UTC)
        return allowed(binding, rights, issue_at_dt) and allowed(binding, rights, at)
    except (
        OSError,
        TypeError,
        ValueError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
        RuntimeError,
        Hold,
    ):
        return False
