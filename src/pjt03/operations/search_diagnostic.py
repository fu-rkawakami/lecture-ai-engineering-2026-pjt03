"""One fixed owner-only search. No discovery runs, cached replies or candidate writes."""

from datetime import date

from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold, OperationsLedger
from pjt03.daily import early
from pjt03.discovery.parsers import citations
from pjt03.discovery.search import Recovered
from pjt03.discovery.types import Invalid

from .discovery import _journal, _plan

DAY = date(2026, 12, 20)
PK = f"PROBE#{DAY}"
SK = "TRY#WEB#DIAGNOSTIC#ONCE"
QUERY = "Google Cloud の Gemini に関する最新の公式発表を1件探し、発表元の引用リンクを添えて一文で紹介してください。"


def diagnose(store, clock, permit):
    now = clock.now().astimezone(JST)
    if store.settings != OperationsLedger("early") or permit.purpose != "early":
        raise Hold("PURPOSE_DENIED")
    plan = _plan(store.get("SETUP", "READY"), now)
    if not plan or "web_search" not in plan["routes"]:
        raise Hold("PERMISSION_DENIED")
    journal = _journal(store, clock, DAY, permit, plan)
    policy = next(p for p in journal.policies if p.route == "web_search")

    def guard():
        at = clock.now().astimezone(JST)
        if at.date() != date(2026, 12, 19) or at.time() < early.OPEN:
            raise Hold("WINDOW_CLOSED")
        journal._check()
        journal.runs.check_policy(policy)
        stop = store.get("DISCOVERY_STOP", "web_search")
        if stop.get("blocked") or millis(at) < stop.get("next_at", 0):
            raise Hold("ROUTE_BLOCKED")

    if store.get(PK, SK):
        return dict(state="ALREADY_CLAIMED")
    try:
        body = journal.runs.search._request(SK, QUERY, guard=guard)
    except Hold as exc:
        row = store.get(PK, SK)
        return dict(state="HELD", reason=exc.reason, diagnostics=row.get("diagnostics", {}))
    row = store.get(PK, SK)
    if isinstance(body, Recovered):
        return dict(state="PARTIAL", reason=body.reason, citations=len(body.items))
    try:
        count = len(citations(body))
    except Invalid:
        return dict(state="HELD", reason="INVALID_RESPONSE")
    return dict(
        state="DONE" if count else "EMPTY",
        citations=count,
        search_actions=row["search_actions"],
        actual_micro_usd=row["actual_micro_usd"],
        usage=row["usage"],
    )
