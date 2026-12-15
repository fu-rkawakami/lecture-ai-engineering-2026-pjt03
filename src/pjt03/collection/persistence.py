"""Crash-safe pages for one attempt followed by one transaction per article."""

from collections.abc import Callable
from dataclasses import dataclass

from pjt03.adapters.dynamo import Conflict, Row, Store
from pjt03.adapters.feed_http import Reply
from pjt03.collection.feed import Batch, in_window, validate_material_ref, version_id, zero_counts
from pjt03.collection.snapshot import coverage, daily_status, manifest, pages
from pjt03.common.config import ConfigError, digest, encoded
from pjt03.common.result import Result
from pjt03.run_control.job import Job
from pjt03.run_control.policy import Failure


def _read_parts(store: Store, pk: str, attempt: Row) -> list[dict] | None:
    if "manifest_hash" not in attempt:
        return None
    number = attempt["sk"].split("#")[-1]
    prefix = f"PART#{number}#"
    parts = []
    for i, row in enumerate(store.query(pk, prefix)):
        part = {k: row[k] for k in ("items", "url_hashes")}
        if row["sk"] != f"{prefix}{i:06d}" or row["digest"] != digest(encoded(part)):
            raise Conflict()
        parts.append(part)
    if len(parts) != attempt["part_count"]:
        return None
    if manifest(parts) != attempt["manifest_hash"]:
        raise Conflict()
    return parts


def _settled_items(store: Store, source_id: str, slot: str, run: Row) -> list[Row]:
    """Both readers require the same completed attempt, pages and item identities."""
    if run.get("status") != "DONE":
        raise Conflict()
    if run.get("reason") == "NOT_MODIFIED":
        return []
    number = run.get("staged_attempt")
    if type(number) is not int or number < 1:
        raise Conflict()
    pk = f"JOB#{source_id}#{slot}"
    attempt = store.get(pk, f"TRY#{number}")
    if (
        attempt.get("status") != "SETTLED"
        or attempt.get("manifest_hash") != run.get("manifest_hash")
        or attempt.get("part_count") != run.get("part_count")
    ):
        raise Conflict()
    parts = _read_parts(store, pk, attempt)
    if parts is None:
        raise Conflict()
    items = [item for page in parts for item in page["items"]]
    if type(run.get("next_item")) is not int or len(items) != run["next_item"]:
        raise Conflict()
    for item in items:
        _verify_item(store, item)
    return items


def _verify_item(store: Store, item: Row) -> None:
    if (
        not isinstance(item, dict)
        or not isinstance(item.get("canonical_url"), str)
        or not isinstance(item.get("article_id"), str)
        or not isinstance(item.get("version_id"), str)
        or not isinstance(item.get("title"), str)
        or type(item.get("published_at")) is not int
        or not isinstance(item.get("categories"), list)
    ):
        raise Conflict()
    aid = digest(item["canonical_url"].encode())
    vid = version_id(
        aid, item["title"], item["published_at"], item["categories"], item.get("source_version")
    )
    if aid != item["article_id"] or vid != item["version_id"]:
        raise Conflict()
    if not in_window(store.settings.purpose, item["published_at"]):
        raise ConfigError("PURPOSE_DENIED")


def completed_items(store: Store, source_id: str, slot: str) -> list[Row]:
    """Only finished, consistent development batches can enter the editorial demo."""
    settings = store.settings
    if settings.env != "local" or settings.purpose != "dev" or settings.fetch_enabled:
        raise ConfigError("PURPOSE_DENIED")
    run = store.get(f"SRC#{source_id}", f"RUN#{slot}")
    return _settled_items(store, source_id, slot, run)


@dataclass(frozen=True, slots=True, repr=False)
class ObservedItem:
    """Internal metadata only. Do not serialize this record into a public report."""

    article_id: str
    version_id: str
    published_at: int
    canonical_url: str
    title: str
    categories: list[str]
    announce_type: str | None
    material_kind: str | None


def observed_items(store: Store, source_id: str, slot: str, run: Row) -> list[ObservedItem]:
    """Read the verified metadata of a confirmed observation without loading any abstracts."""
    if store.settings.purpose != "observe" or store.settings.fetch_enabled:
        raise ConfigError("PURPOSE_DENIED")
    items = []
    for row in _settled_items(store, source_id, slot, run):
        kind = None
        if row.get("material") is not None:
            try:
                kind = validate_material_ref(row["material"])["kind"]
            except ValueError:
                raise Conflict() from None
        items.append(
            ObservedItem(
                article_id=row["article_id"],
                version_id=row["version_id"],
                published_at=row["published_at"],
                canonical_url=row["canonical_url"],
                title=row["title"],
                categories=row["categories"],
                announce_type=row.get("announce_type"),
                material_kind=kind,
            )
        )
    return items


def _snapshot(job: Job) -> tuple[Row, set[str]]:
    slot = job.state.get("snapshot_slot")
    if not slot:
        return {}, set()
    prior = job.store.get(job.state["pk"], f"RUN#{slot}")
    pk = f"JOB#{job.source_id}#{slot}"
    attempt = job.store.get(pk, f"TRY#{prior['staged_attempt']}")
    parts = _read_parts(job.store, pk, attempt)
    if parts is None:
        raise Conflict()
    return prior, {h for p in parts for h in p["url_hashes"]}


def _promote(job: Job, attempt: Row) -> None:
    attempt["status"] = "SETTLED"
    job.run.update(
        status="STAGED",
        staged_attempt=job.attempt,
        manifest_hash=attempt["manifest_hash"],
        part_count=attempt["part_count"],
        next_item=0,
    )
    job.save(attempt)


def stage(
    job: Job,
    attempt: Row,
    batch: Batch,
    response: Reply,
    start: int,
    *,
    material_saved: int | None = None,
    material_unavailable: int | None = None,
) -> list[Row]:
    material_fields: dict[str, int] = {}
    if material_saved is not None or material_unavailable is not None:
        if (
            type(material_saved) is not int
            or type(material_unavailable) is not int
            or material_saved < 0
            or material_unavailable < 0
            or material_saved + material_unavailable != len(batch.items)
        ):
            raise Conflict()
        if sum("material" in item for item in batch.items) != material_saved:
            raise Conflict()
        material_fields = {
            "material_saved": material_saved,
            "material_unavailable": material_unavailable,
        }
    elif any("material" in item for item in batch.items):
        raise Conflict()
    if batch.channel_at is not None:
        previous = {
            "channel_at": job.state.get("last_channel_at"),
            "fetched_at": job.state.get("last_success_at", start),
        }
        urls = set()
    else:
        previous, urls = _snapshot(job)
    overlap, gap = coverage(batch, previous, urls, start, job.clock.now())
    issue_state = daily_status(batch, job.clock.now(), gap)
    parts = list(pages(batch))
    attempt.update(
        part_count=len(parts),
        manifest_hash=manifest(parts),
        finished_at=job.now(),
        status="SETTLED",
        reason="OK",
    )
    job.run.update(
        fetched_at=attempt["received_at"],
        oldest_at=batch.oldest_at,
        newest_at=batch.newest_at,
        channel_at=batch.channel_at,
        channel_built_at=batch.channel_built_at,
        issue_state=issue_state,
        counts=batch.counts,
        overlap_count=overlap,
        gap=gap,
        gap_from=previous.get("fetched_at", start),
        etag=response.header("etag"),
        last_modified=response.header("last-modified"),
        **material_fields,
    )
    job.save(job.state, attempt)
    for i, part in enumerate(parts):
        job.save(
            dict(pk=job.pk, sk=f"PART#{job.attempt}#{i:06d}", digest=digest(encoded(part)), **part)
        )
    rows = restore(job, attempt)
    if rows is None:
        raise Conflict()
    return rows


def restore(job: Job, attempt: Row) -> list[Row] | None:
    parts = _read_parts(job.store, job.pk, attempt)
    if parts is None:
        return None
    if job.run["status"] == "CALLING":
        _promote(job, attempt)
    if (
        job.run["manifest_hash"] != attempt["manifest_hash"]
        or job.run["staged_attempt"] != job.attempt
    ):
        raise Conflict()
    return [item for part in parts for item in part["items"]]


def recover(job: Job) -> list[Row] | Result:
    attempt = job.store.get(job.pk, f"TRY#{job.attempt}")
    if not attempt:
        raise Conflict()
    rows = restore(job, attempt)
    if rows is not None:
        return rows
    if job.run["status"] == "STAGED":
        raise Conflict()
    # A partial successful response is known, a reservation with no response is not.
    failure = (
        Failure("TEMPORARY_FAILURE", temporary=True, cause="internal")
        if attempt["status"] == "SETTLED"
        else Failure("OUTCOME_UNKNOWN", temporary=True, unknown=True)
    )
    for key in (
        "fetched_at",
        "oldest_at",
        "newest_at",
        "channel_at",
        "channel_built_at",
        "issue_state",
        "counts",
        "material_saved",
        "material_unavailable",
        "overlap_count",
        "gap",
        "gap_from",
        "etag",
        "last_modified",
    ):
        job.run.pop(key, None)
    if job.run.get("block_after_finish"):
        failure = Failure(job.run["block_after_finish"], block=True)
    return job.fail(attempt, failure)


def _write_one(job: Job, item: Row) -> None:
    if not in_window(job.store.settings.purpose, item["published_at"]):
        raise ConfigError("PURPOSE_DENIED")
    pk = f"ARTICLE#{item['article_id']}"
    ver = f"VER#{item['version_id']}"
    meta = job.store.get(pk, "META")
    existing = job.store.get(pk, ver)
    additions = []
    if not meta:
        if existing:
            raise Conflict()
        additions.append(
            dict(
                pk=pk,
                sk="META",
                canonical_url=item["canonical_url"],
                first_seen_at=job.run["fetched_at"],
            )
        )
    elif meta["canonical_url"] != item["canonical_url"]:
        raise Conflict()
    fields = {k: item[k] for k in ("title", "published_at", "categories")}
    if "source_version" in item:
        fields["source_version"] = item["source_version"]
    if not existing:
        metadata = {k: item[k] for k in ("announce_type", "date_kind", "updated_at") if k in item}
        additions.append(
            dict(
                pk=pk,
                sk=ver,
                source_id=job.source_id,
                first_slot=job.slot,
                fetched_at=job.run["fetched_at"],
                **fields,
                **metadata,
            )
        )
    elif any(existing.get(k) != v for k, v in fields.items()) or (
        "source_version" in existing and "source_version" not in fields
    ):
        raise Conflict()
    status = "known" if existing else ("updated" if meta else "created")
    job.run["counts"][status] += 1
    job.run["next_item"] += 1
    job.save(*additions)


def publish_progress(job: Job, items: list[Row], out_of_time: Callable[[], bool]) -> Result:
    while job.run["next_item"] < len(items):
        if out_of_time():
            return job.pause("TIME_SLICE")
        _write_one(job, items[job.run["next_item"]])
    counts = job.run["counts"]
    if counts["received"] != sum(value for key, value in counts.items() if key != "received"):
        raise Conflict()
    if "material_saved" in job.run or "material_unavailable" in job.run:
        saved_refs = sum("material" in item for item in items)
        if (
            type(job.run.get("material_saved")) is not int
            or type(job.run.get("material_unavailable")) is not int
            or job.run["material_saved"] != saved_refs
            or job.run["material_unavailable"] != len(items) - saved_refs
        ):
            raise Conflict()
    rows = []
    if job.run["gap"]:
        rows.append(
            dict(
                pk=job.state["pk"],
                sk=f"GAP#{job.slot}",
                from_at=job.run["gap_from"],
                to_at=job.run["fetched_at"],
                reason="GAP_SUSPECTED",
                status="OPEN",
            )
        )
    if counts["received"] and job.run.get("oldest_at") is not None:
        job.state.update(
            snapshot_slot=job.slot,
            etag=job.run.get("etag"),
            last_modified=job.run.get("last_modified"),
            force_unconditional=False,
        )
        job.state.pop("unobserved_since", None)
    else:
        job.state["force_unconditional"] = True
    if job.run.get("channel_at") is not None:
        job.state["last_channel_at"] = job.run["channel_at"]
    job.state.update(last_success_slot=job.slot, last_success_at=job.run["fetched_at"])
    return job.finish("DONE", "GAP_SUSPECTED" if rows else "OK", *rows)


def unchanged(job: Job, attempt: Row) -> Result:
    when = attempt["received_at"]
    attempt.update(status="SETTLED", reason="NOT_MODIFIED", finished_at=job.now())
    job.run.update(counts=zero_counts(), fetched_at=when)
    job.state.update(last_success_slot=job.slot, last_success_at=when)
    return job.finish("DONE", "NOT_MODIFIED", attempt)


def resolve_gap(
    store: Store, source_id: str, slot: str, evidence_id: str, resolved_at: int
) -> bool:
    """Operator only. Require an opaque evidence reference for this exact interval."""
    row = store.get(f"SRC#{source_id}", f"GAP#{slot}")
    if not row or row["status"] != "OPEN" or not evidence_id.strip() or resolved_at < row["to_at"]:
        return False
    row.update(status="RESOLVED", evidence_id=evidence_id, resolved_at=resolved_at)
    store.commit(row)
    return True
