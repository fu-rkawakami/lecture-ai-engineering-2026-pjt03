"""Operator measurements, isolated from publication decisions and reader DTOs."""

from dataclasses import asdict

from pjt03.common.clock import earliest, millis
from pjt03.common.config import digest
from pjt03.common.rehearsal import material_end, source_end
from pjt03.daily import early
from pjt03.editorial.paper_pilot import instruction
from pjt03.editorial.selection import Hold, exact, plain
from pjt03.run_control.costs import editorial_route

# A failed decoder, transport or deterministic numeric guard isn't a judge verdict.
HELD = {
    "EVIDENCE_REQUIRED": "根拠不足",
    "CONTRADICTION": "出典との矛盾",
    "INVALID_INFERENCE": "考察の飛躍",
    "PREMISE_REQUIRED": "考察の前提不足",
}


def profile(*, release=False, edition=None, source_kind=None, rights=None):
    from pjt03.common.attribution import SECONDARY
    from pjt03.editorial.bulletin_policy import uses_detail

    split = uses_detail(rights or {})
    route = editorial_route("check")
    prompt = instruction(
        "check",
        daily=True,
        release=release,
        edition=edition,
        secondary=source_kind in SECONDARY,
        early=split,
        detail_premises=split,
    )
    return f"{route.model} / {route.effort} / {digest(prompt.encode())}"


def judge(row):
    if (row.get("judge_hold") or row.get("state") == "AUDIT") and row.get("issue") in HELD:
        return "hold"
    if row.get("issue"):
        return "unknown"
    if row.get("evidence", {}).get("claims") and row["evidence"].get("reference"):
        return "pass"
    return "unknown"


def edition(row):
    return (
        1
        + int("auto_repair" in row or row.get("product_corrected", False))
        + sum(e["action"] in ("edit_article", "ai_rewrite") for e in row.get("operator_log", ()))
    )


def record(row, now, action, review, *, fields=()):
    seconds, human = None, "unknown"
    if review is not None:
        exact(review, "seconds human")
        seconds, human = review["seconds"], review["human"]
        if (
            type(seconds) is not int
            or not 0 <= seconds <= 7200
            or human not in ("unknown", "correct", "error")
            or (
                human != "unknown"
                and (
                    row["state"] not in ("READY", "HELD", "AUDIT")
                    or millis(now) // 1000 >= early.evidence_end(row)
                )
            )
        ):
            raise ValueError
    history = row.setdefault("operator_log", [])
    entry = dict(
        version=row["revision"],
        action=action,
        at=now.isoformat(),
        seconds=seconds,
        human=human,
        fields=sorted(fields),
        judge=judge(row),
        profile=row.get("judge_profile", ""),
        edition=edition(row) + int(action == "ai_rewrite"),
        round=edition(row) - 1,
    )
    history.append(entry)
    return entry


def first_draft_id(event_id):
    return digest(("first-draft:" + event_id).encode())


def save_hold(desk, day, event, draft, selection, reason, *, repairable=False):
    """Only fully validated drafts rejected by the semantic check can reach this queue."""
    from pjt03.daily.desk import minute

    if reason not in HELD:
        return
    until = earliest(desk.permit.until, millis(minute(day, 7, 15))) // 1000
    story = event.lead
    if desk.store.get("QA_HOLD", event.event_id) or desk.store.get("QA_SCORE", event.event_id):
        return
    sample_id = event.event_id
    if repairable and desk.permit.purpose == "early":
        # An assessed first draft and its corrected NEWS may both be version 1.
        # Distinct IDs prevent a stale audit form from ever approving the correction.
        sample_id = first_draft_id(event.event_id)
        if desk.store.get("QA_HOLD", sample_id) or desk.store.get("QA_SCORE", sample_id):
            return
    end = source_end(event.event_id)
    desk._commit(
        dict(
            pk="QA_HOLD",
            sk=sample_id,
            due=day.isoformat(),
            grant=desk.permit.grant,
            review_until=until,
            expires_at=until,
            **({"retention_until": end} if end is not None else {}),
            state="AUDIT",
            issue=reason,
            judge_profile=profile(),
            sample=dict(
                **asdict(draft),
                facts=list(story.facts),
                original_title=story.title,
                source_version=story.version,
                url=story.url,
                primary=selection.primary,
                **({"topic": selection.topic} if hasattr(selection, "topic") else {}),
                why=selection.reason,
                strength=selection.strength,
            ),
        )
    )


def samples(desk):
    now = desk.now()
    desk.check(now)
    result = []
    for row in desk.store.query("QA_HOLD", ""):
        if (
            row["grant"] == desk.permit.grant
            and row["state"] == "AUDIT"
            and millis(now) // 1000 < row["review_until"]
        ):
            result.append(
                dict(
                    **row["sample"],
                    id=row["sk"],
                    version=row["revision"],
                    date=row["due"],
                    state="AUDIT",
                    issue=HELD[row["issue"]],
                    flags=[],
                    claims=[],
                    editable=False,
                    with_question=False,
                    judge="hold",
                )
            )
    desk.check(desk.now())
    return result


def assess(desk, id, version, reason, review):
    row = desk.store.get("QA_HOLD", id)
    now = desk.now()
    if row.get("state") != "AUDIT" or row["revision"] != version:
        raise Hold("REVISION_MISMATCH")
    desk.check(now, row["grant"])
    if millis(now) // 1000 >= row.get("review_until", 0):
        raise Hold("WINDOW_CLOSED")
    entry = record(row, now, "assess", review)
    if entry["human"] == "unknown":
        raise ValueError
    row.update(state="ASSESSED", reason=plain(reason, jp=False))
    row.pop("sample")
    desk._commit(
        row,
        dict(
            pk="QA_SCORE",
            sk=id,
            due=row["due"],
            grant=row["grant"],
            operator_log=[entry],
            expires_at=material_end(desk.permit.until) // 1000,
            **({"retention_until": row["retention_until"]} if "retention_until" in row else {}),
        ),
    )
