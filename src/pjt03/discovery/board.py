"""Metadata-only projection for the operator. Never serialize a Story or a search response."""

from collections import Counter
from datetime import date

from pjt03.common.config import digest, encoded
from pjt03.daily.early import discovery_start

from .pipeline import Batch, reference

ORDER = ("arxiv", "durability", "hf_hub", "web_search")


def token(ref):
    return digest(encoded(ref))


def _status(rows):
    states = {r.status for r in rows}
    if not states or states == {"RUNNING"}:
        return "PENDING"
    # DONE on the run means hits were persisted. Cost uncertainty is still visible.
    if any(r.status == "DONE" and r.reason == "CALL_INCOMPLETE" for r in rows):
        return "PARTIAL"
    if states <= {"EMPTY", "DONE"}:
        return "DONE" if "DONE" in states else "EMPTY"
    return "PARTIAL" if states.intersection({"EMPTY", "DONE"}) else "HELD"


def project(batch: Batch, day: date, enabled: tuple[str, ...], *, limit: int | None = 100) -> dict:
    hits = {reference(h): h for r in batch.results for h in r.items}
    counts = Counter(h.route for h in hits.values())
    held = Counter(arxiv=batch.paper_holds)
    verified = set()
    items = []
    for event in batch.events:
        refs = batch.references[event.event_id]
        verified.update(refs)
        labels = sorted({hits[r].attribution for r in refs if r in hits and hits[r].attribution})
        items.append(
            dict(
                id=event.event_id,
                title=event.lead.title,
                routes=sorted({r for r, _ in refs}),
                url=event.lead.url,
                verified=True,
                reason="",
                attribution=" / ".join(labels),
            )
        )
    start = discovery_start(day).isoformat()
    for ref, h in sorted(
        hits.items(), key=lambda pair: (pair[1].route == "arxiv", pair[1].rank or 0, pair[0])
    ):
        if ref in verified or (
            h.route == "durability" and not start <= (h.day or "") <= day.isoformat()
        ):
            continue
        held[h.route] += 1
        items.append(
            dict(
                id=token(ref),
                title=h.title,
                routes=[h.route],
                url=h.url,
                verified=False,
                reason=batch.held.get(ref, "EVIDENCE_REQUIRED"),
                attribution=h.attribution,
            )
        )
    # Large arXiv issues must not crowd out the releases awaiting operator review.
    items.sort(key=lambda item: item["routes"] == ["arxiv"])
    routes = []
    for route in ORDER:
        rows = [r for r in batch.results if r.route == route]
        recent = {}
        if route == "durability" and _status(rows) in ("DONE", "EMPTY", "PARTIAL"):
            # A date-only discovery filter is not the publication-time check.
            recent["dated_count"] = sum(
                hit.route == route and start <= (hit.day or "") <= day.isoformat()
                for hit in hits.values()
            )
        routes.append(
            dict(
                **recent,
                id=route,
                status=_status(rows) if route == "arxiv" or route in enabled else "DISABLED",
                observed_at=max((r.observed_at for r in rows), default=None),
                data_through=max((r.data_through for r in rows), default=""),
                reason=next((r.reason for r in rows if r.reason), ""),
                count=counts[route],
                held=held[route],
            )
        )
    return dict(
        day=day.isoformat(),
        enabled=bool(enabled),
        routes=routes,
        items=items[:limit],
        total=len(items),
    )
