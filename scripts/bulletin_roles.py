"""Fixed release-note experiment only. No daily routing changes, keys or storage."""

from pjt03.common.config import Hold
from pjt03.run_control.costs import HELIUM, ROUTES

ARMS = ("current", "swapped")
SOL = ROUTES["check"]
LIMITS = {
    "select": (12288, 4096),
    "article": (8192, 16384),
    "repair_article": (16384, 16384),
    "check": (12288, 8192),
    "repair_check": (12288, 8192),
    "initial_audit": (12288, 8192),
    "repair_audit": (12288, 8192),
}


def request_plan(*, control):
    """One shared selection. Blind controls get neither selection nor generation."""
    luna = ROUTES["select"]
    if (
        (luna.model, SOL.model, HELIUM.model) != ("gpt-6-luna", "gpt-6.2-sol", "gemini-helium")
        or ROUTES["article"] != HELIUM
        or any(r.effort != "high" for r in (luna, SOL, HELIUM))
    ):
        raise Hold("ROUTE_DENIED")
    plan = {}
    if control:
        plan["control_audit"] = (luna, LIMITS["initial_audit"])
    else:
        plan["select"] = (luna, LIMITS["select"])
    for arm, writer, judge in (("current", HELIUM, SOL), ("swapped", SOL, HELIUM)):
        for step, limits in LIMITS.items():
            if step == "select" or (control and step != "check"):
                continue
            route = {"article": writer, "check": judge, "audit": luna}[step.split("_")[-1]]
            plan[arm + "_" + step] = (route, limits)
    return plan
