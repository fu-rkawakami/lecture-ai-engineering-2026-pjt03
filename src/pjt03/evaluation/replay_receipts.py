"""Reconstruct review-ready drafts from paid, settled receipts. No writes or model client."""

from dataclasses import asdict

from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.desk import minute
from pjt03.editorial.paper_pilot import edit_events
from pjt03.editorial.response import parse_response
from pjt03.operations import fact_replay, feature_intake
from pjt03.run_control.costs import ROUTES


def _confirmed(desk, board, job, event_id, attempts):
    # Recreate the original, frozen input. Today's publication list cannot supply evidence.
    _, _, event = fact_replay._material(
        job["spec"]["source"], board, feature_intake.candidates(board, ())
    )
    if event.event_id != event_id:
        return False
    row = desk.store.get("NEWS", event_id)
    if row.get("state") != "READY" or row.get("evidence", {}).get("facts") != list(
        event.lead.facts
    ):
        return False

    def recalled(item, stage, **fields):
        phase = fields.get("repair_phase")
        results = [
            a
            for a in attempts
            if a.get("event_id") == item.event_id
            and a.get("stage") == stage
            and a.get("repair_phase") == phase
            and a.get("status") == "SETTLED"
            and a.get("simulated") is False
            and a.get("outcome") == "DONE"
            and a.get("route") == asdict(ROUTES[stage])
            and a.get("output_hash")
        ]
        if len(results) != 1:
            raise Hold("RECOVERY_UNAVAILABLE")
        receipt = results[0]
        cache = desk.store.get("CACHE", receipt["request_hash"])
        if not (
            cache.get("expires_at", 0) * 1000 > millis(desk.now())
            and isinstance(cache.get("text"), str)
            and receipt["output_hash"] == cache.get("hash") == digest(cache["text"].encode())
        ):
            raise Hold("REVISION_MISMATCH")
        return parse_response(cache["text"], stage)

    (result,) = edit_events(
        [event],
        desk.permit.grant,
        minute(fact_replay.DAY, 7),
        recalled,
        refill=True,
        product_review=True,
        banned=desk.permit.banned,
        can_repair=lambda _: True,
    )
    if job.get("targeted"):
        try:
            result = fact_replay.targeted_edit(
                event, desk.permit.grant, desk.permit.banned, recalled, result
            )
        except Hold:
            return False
    return (
        result["status"] == "DRAFT"
        and job["repaired"] == ("auto_repair" in result)
        and encoded(result["selection"]) == encoded(row["selection"])
        and all(encoded(row["item"].get(k)) == encoded(v) for k, v in result["article"].items())
        and encoded(result["proof"]["claims"]) == encoded(row["evidence"]["claims"])
        and encoded(result["proof"]["reference"]) == encoded(row["evidence"]["reference"])
    )


def verified_funnel(desk, articles):
    """Restrict the admin snapshot to drafts independently reproduced from TTL caches."""
    binding = desk.store.get("SETUP", "READY")
    board = fact_replay._board(desk, binding)
    attempts = list(desk.store.query("PROBE#" + str(fact_replay.DAY), "TRY#"))
    confirmed = set()
    for eid in binding.get("fact_replay", {}):
        job = desk.store.get(fact_replay.PK, fact_replay.PREFIX + eid)
        if job.get("state") == "READY" and _confirmed(desk, board, job, eid, attempts):
            confirmed.add(eid)
    return fact_replay.audit(desk, [a for a in articles if a.get("id") in confirmed])
