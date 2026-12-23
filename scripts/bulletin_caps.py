"""Development only. Compare two Helium output limits on the same Sol draft."""

from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from threading import Lock

from pjt03.common.config import Hold
from pjt03.run_control.costs import HELIUM
from scripts.bulletin_accuracy import paired_trials
from scripts.bulletin_roles import request_plan as roles
from scripts.compare_bulletins import _trial, judge_once

LIMITS = {"low": 8192, "high": 16384}  # Output tokens. Reasoning effort stays high.


def request_plan(*, control):
    base = roles(control=False)
    plan = (
        {}
        if control
        else {
            "select": base["select"],
            "article": base["swapped_article"],
            "initial_audit": base["swapped_initial_audit"],
        }
    )
    for arm, cap in LIMITS.items():
        plan[arm + "_check"] = (HELIUM, (12288, cap))
        if not control:
            plan[arm + "_repair_check"] = plan[arm + "_check"]
            for stage in ("repair_article", "repair_audit"):
                plan[arm + "_" + stage] = base["swapped_" + stage]
    return plan


def compare_controls(sel, draft, grant, edition, send):
    def check(arm):
        return judge_once(sel, draft, grant, edition, send, arm + "_check", False)

    with ThreadPoolExecutor(max_workers=2) as pool:
        return dict(zip(LIMITS, pool.map(check, LIMITS), strict=True))


def compare_limits(sel, grant, banned, edition, send):
    # Each case owns this cache. Never retry a failed shared call from its sibling.
    shared = {}
    lock = Lock()

    def dispatch(label, request):
        _, step = label.split("_", 1)
        if step not in {"article", "check", "initial_audit"}:
            return send(label, request)
        with lock:
            first = step not in shared
            original, future = shared.setdefault(step, (request, Future()))
            if request != original:
                raise Hold("UNMATCHED_INITIAL")
        if step == "check":
            return send(label, request)
        if first:
            try:
                future.set_result(send(step, request))
            except Exception as exc:
                future.set_exception(exc)
        return deepcopy(future.result())

    return paired_trials(sel, grant, banned, edition, dispatch, _trial, tuple(LIMITS))
