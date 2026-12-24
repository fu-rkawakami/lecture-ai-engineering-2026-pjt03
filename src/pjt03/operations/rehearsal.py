"""A read-only week on the owner desk. Virtual time never controls data access."""

from collections import Counter

from pjt03.common.config import OperationsLedger, digest, encoded
from pjt03.operations import replay_report as replay
from pjt03.operations import retrospective
from pjt03.operations.runtime import active
from pjt03.reader.contract import ApiError

WEEK = replay.ISSUES[-7:]


def week(store, clock, owner, permit, row):
    if (
        store.settings != OperationsLedger("early")
        or row["owner"] != digest(encoded(owner))
        or row["grant"] != permit.grant
        or not row.get("archived_retrospective")
    ):
        raise ApiError(404, "UNAVAILABLE")
    saved = row["archived_retrospective"]["decisions"]
    # Bind each text to the exact reviewed copy as well as the original signed source.
    sidecar = store.get(row["pk"], retrospective.SK)
    if not sidecar:
        raise ApiError(404, "UNAVAILABLE")
    allowed, revision = retrospective.available(
        store, clock, dict(row, retrospective=saved), sidecar
    )
    report = replay.report(store, clock, review=True)
    nights = {
        n["sk"]
        for n in store.query("NIGHT", "")
        if n["grant"] == permit.grant and n["state"] in ("DONE", "PARTIAL")
    }
    # The paper evidence has its own deadline. Count the arrivals, never reopen it.
    papers = Counter(
        n["due"]
        for n in store.query("NEWS", "")
        if n["grant"] == permit.grant and not n.get("release") and n.get("ready_at")
    )
    seen = set()
    days = []
    for day in report["rows"][-7:]:
        issue = day["issue"]
        group = day.get("expanded")
        if not group or group["pending"] or group["untried"]:
            raise ApiError(409, "UNAVAILABLE")
        drafts = []
        for d in group["drafts"]:
            key = digest(encoded(d))
            if key not in allowed or d["event"] in seen or saved[key]["state"] != "READY":
                raise ApiError(409, "UNAVAILABLE")
            seen.add(d["event"])
            drafts.append(
                dict(
                    title=d["article"]["title"],
                    summary=d["article"]["summary"],
                    issuer=d["issuer"],
                    url=d["url"],
                    date=d["date"],
                    license=d["license"],
                    explanation=d["article"]["explanation"],
                    primary=d["primary"],
                    **{
                        k: d["article"][k]
                        for k in ("detail", "example", "significance")
                        if k in d["article"]
                    },
                )
            )
        if len(drafts) != group["passed"]:
            raise ApiError(409, "UNAVAILABLE")
        days.append(
            dict(
                issue=issue,
                candidates=day["week"],
                tested=group["tested"],
                excluded=group["excluded"],
                held=group["held"],
                drafts=drafts,
                papers=papers[issue] if issue in nights else None,
            )
        )
    until = min(report["until"], sidecar["expires_at"], row["expires_at"])
    if (
        tuple(d["issue"] for d in days) != WEEK
        or not revision
        or store.get("SETUP", "READY")["revision"] != revision
        or store.get(row["pk"], row["sk"])["revision"] != row["revision"]
        or active(store, clock.now()).grant != permit.grant
        or clock.now().timestamp() >= until
    ):
        raise ApiError(409, "UNAVAILABLE")
    return dict(days=days, until=until)
