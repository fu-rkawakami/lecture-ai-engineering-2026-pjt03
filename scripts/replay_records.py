"""Replay one approved historical event through selection, drafting and claim checks.

The caller must supply a *separate* trial permission, pinned input and a budgeted
transport. No scheduling, recovery, draft persistence or publishing.
"""

from pjt03.common.config import Hold
from pjt03.discovery.record_replay import prepare_replay

if __package__:
    from .replay_cloud import evaluate
else:
    from replay_cloud import evaluate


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
            return invoke(event, stage, **fields)
        except Hold as exc:
            interrupted = exc
            raise

    report = evaluate(original.event, once, grant, banned)
    if interrupted is not None:
        raise interrupted
    if current() != original:
        raise Hold("EVIDENCE_CHANGED")
    return dict(report, trial_only=True, stages=stages, record_version=original.event.lead.version)
