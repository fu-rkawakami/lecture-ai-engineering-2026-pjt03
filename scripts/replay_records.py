"""Replay one approved historical event through selection, drafting and claim checks.

The caller must supply a *separate* trial permission, pinned input and a budgeted
transport. No scheduling, recovery, draft persistence or publishing.
"""

from pjt03.common.config import Hold
from pjt03.discovery.record_replay import prepare_replay
from pjt03.editorial.checks import ARTICLE_FIELDS
from pjt03.editorial.paper_pilot import LIMITS
from pjt03.run_control.costs import Usage

if __package__:
    from .replay_cloud import evaluate
else:
    from replay_cloud import evaluate


def record_limits(stage: str) -> tuple[int, int]:
    """One historical run. Use the same bounds for reservation, fingerprint and send."""
    outputs = {"select": 4096, "article": 16384, "check": 8192}
    if stage not in outputs:
        raise Hold("PURPOSE_DENIED")
    return LIMITS[stage][0], outputs[stage]


def selection_failure(reason: str, usage: Usage | None, limit: int, has_text: bool) -> str:
    """Classify a settled call using its original cap. Never infer a reason for a retry."""
    if (
        reason == "INVALID_OUTPUT"
        and usage is not None
        and not has_text
        and usage.outputs == limit
        and limit > 0
    ):
        return "SELECT_OUTPUT_LIMIT"
    return reason


def evaluate_record(read, invoke, *, grant, banned=()):
    """Read locally per stage. The original dataset must never be sent to the provider."""

    def current():
        data, spec, options = read()
        return prepare_replay(data, spec, **options)

    original = current()
    stages = []

    # The shared evaluator turns any Hold into a content result. Environment and
    # authorization failures must instead abort this run, even if a reread succeeds.
    interrupted = None

    def once(event, stage, **fields):
        nonlocal interrupted
        try:
            if event != original.event or current() != original:
                raise Hold("EVIDENCE_CHANGED")
            if len(stages) >= 3 or stage != ("select", "article", "check")[len(stages)]:
                raise Hold("PURPOSE_DENIED")
            stages.append(stage)
            if stage == "article":
                fields["record_brief"] = True
            output = invoke(event, stage, **fields)
        except Hold as exc:
            interrupted = exc
            raise

        # A format failure is a held draft, not a permission failure or a retry.
        if stage == "article" and (
            type(output) is not dict or output.keys() != set(ARTICLE_FIELDS)
        ):
            raise Hold("INVALID_OUTPUT")
        return output

    report = evaluate(original.event, once, grant, banned)
    if interrupted is not None:
        raise interrupted
    if current() != original:
        raise Hold("EVIDENCE_CHANGED")
    return dict(report, trial_only=True, stages=stages, record_version=original.event.lead.version)
