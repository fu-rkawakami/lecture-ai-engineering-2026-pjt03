"""Read-only checks for the exact paid model calls of the 23 December replay."""

from dataclasses import asdict

from pjt03.common.clock import millis
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.editorial.response import parse_response
from pjt03.run_control.costs import REPAIR_POLICY, ROUTES, Attempt, Usage, _repair_key


class VerifiedFailure(Hold):
    """A terminal model result reproduced from matching, settled ledger records."""


def run_key(job, stage, phase):
    """Mirror the distinct slots used by Budget.reserve, including paid retries."""
    eid = job["spec"]["rights"]["event"]
    if phase == "targeted":
        return digest(encoded(["targeted", eid, stage]))
    if phase == "repair":
        return _repair_key(eid, stage)
    if phase == "initial" and (
        (stage == "article" and job.get("retry_truncated"))
        or (stage == "check" and job.get("extended_replay_check"))
    ):
        return digest(encoded([f"replay-extended-{stage}", eid, stage]))
    if (stage == "select" and phase is None) or (stage != "select" and phase == "initial"):
        return digest(encoded([eid, stage, None]))
    raise Hold("RECOVERY_UNAVAILABLE")


def confirmed_cache(
    desk, job, stage, phase, fingerprint, *, limits, evidence=None, split_selection=False
):
    """Only accept the RUN's final, settled TRY with an intact, unexpired response."""
    from .fact_replay import DAY, PREFIX

    store = desk.store
    spec = job["spec"]
    eid = spec["rights"]["event"]
    if not (
        store.settings == OperationsLedger("early")
        and job["sk"] == PREFIX + eid
        and spec["rights"]["day"] == str(DAY)
        and spec["rights"]["grant"] == desk.permit.grant
        and type(spec["development"]) is bool
        and stage in ROUTES
    ):
        raise Hold("PERMISSION_CHANGED")
    pk = "PROBE#" + str(DAY)
    key = run_key(job, stage, phase)
    run = store.get(pk, "RUN#" + key)
    n = run.get("attempt_no")
    if type(n) is not int or not 1 <= n <= 3:
        raise Hold("RECOVERY_UNAVAILABLE")
    attempt = store.get(pk, Attempt(pk, key, n).sk)
    route = ROUTES[stage]
    # Dec 22: selection was paid by development before the signed switch to the
    # daily pool. Runtime permits this exact case. Audits default to a single pool.
    development = spec["development"]
    if split_selection is None:
        split_selection = (
            stage == "select" and not development and attempt.get("development") is True
        )
    if split_selection:
        if stage != "select" or development or attempt.get("cost_day") != "2026-12-22":
            raise Hold("RECOVERY_UNAVAILABLE")
        development = True
    # A known denial of an optional question must not discard a checked article.
    # WAITING, UNKNOWN, provider overrun and manual resolutions are not evidence.
    denied = (
        stage == "question"
        and run.get("status") == "STOPPED"
        and attempt.get("outcome") == "STOPPED"
        and attempt.get("reason") in ("AUTH_BLOCKED", "BILLING_BLOCKED")
        and attempt.get("actual_micro_usd") == attempt.get("overrun_micro_usd") == 0
        and "usage" not in attempt
        and not attempt.get("output_hash")
    )
    if not (
        attempt.get("status") == "SETTLED"
        and all(
            row.get("request_hash") == fingerprint
            and row.get("repair_phase") == phase
            and row.get("repair_policy") == (REPAIR_POLICY if phase else None)
            and row.get("route") == asdict(route)
            for row in (run, attempt)
        )
        and attempt.get("revision") == 2  # reservation followed by direct settlement
        and attempt.get("stage") == stage
        and attempt.get("event_id") == eid
        and attempt.get("development") is development
        and attempt.get("simulated") is False
        and (
            denied
            or (
                run.get("status") == "SETTLED"
                and attempt.get("outcome") == "DONE"
                and "reason" not in attempt
            )
        )
        and not any(k in attempt for k in ("comparison", "rewrite_version"))
        and "output_limit" not in run
        and attempt.get("max_output") == run.get("max_output") == limits[1]
        and attempt.get("reserved_micro_usd") == route.micros(*limits)
        and type(attempt.get("reserved_at")) is int
        and type(attempt.get("finished_at")) is int
        and 0 < attempt["reserved_at"] <= attempt["finished_at"] <= millis(desk.now())
    ):
        raise Hold("RECOVERY_UNAVAILABLE")
    cache = store.get("CACHE", fingerprint)

    def failure(reason):
        if cache:
            raise Hold("REVISION_MISMATCH")
        if evidence is not None:
            evidence[key] = (attempt, run)
        raise VerifiedFailure(reason)

    if denied:
        failure(attempt["reason"])
    try:
        usage = Usage(**attempt.get("usage", {}))
    except TypeError:
        raise Hold("RECOVERY_UNAVAILABLE") from None
    if not (
        all(type(v) is int and v >= 0 for v in asdict(usage).values())
        and not usage.cache_read
        and not usage.cache_write
        and usage.inputs > 0
        and usage.outputs <= attempt["max_output"]
        and attempt.get("actual_micro_usd") == route.micros(usage.inputs, usage.outputs)
        and attempt.get("overrun_micro_usd") == 0
        and attempt["actual_micro_usd"] <= attempt["reserved_micro_usd"]
    ):
        raise Hold("RECOVERY_UNAVAILABLE")
    if attempt.get("output_hash") == "" and usage.outputs == limits[1]:
        if stage == "question":
            failure("QUESTION_OUTPUT_LIMIT" if usage.visible == 0 else "INVALID_OUTPUT")
        if stage in ("article", "check") and phase == "initial":
            failure("INVALID_OUTPUT")
    if not (
        usage.visible > 0
        and cache.get("revision") == 1
        and type(cache.get("expires_at")) is int
        and cache["expires_at"] * 1000 > millis(desk.now())
        and isinstance(cache.get("text"), str)
        and attempt.get("output_hash") == cache.get("hash") == digest(cache["text"].encode())
    ):
        raise Hold("REVISION_MISMATCH")
    result = parse_response(cache["text"], stage)
    if evidence is not None:
        evidence[key] = (attempt, cache)
    return result
