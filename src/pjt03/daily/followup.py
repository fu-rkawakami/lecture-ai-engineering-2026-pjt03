"""One operator-requested rewrite or one ranked replacement per scheduled wake."""

from dataclasses import asdict
from datetime import date

from pjt03.common.clock import earliest, millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.common.rehearsal import bind_source_end, policy_day, source_end
from pjt03.daily import early, policy, quality, warnings
from pjt03.daily.approval import bind_draft, proof_binding
from pjt03.daily.calls import Calls, Pause
from pjt03.daily.desk import NEWS, check_news_version, minute, occupied
from pjt03.daily.read_model import any_source_stopped, is_article_stopped, is_legacy_article_id
from pjt03.daily.revision import _context, fields_for
from pjt03.editorial.events import Event, Story
from pjt03.editorial.paper_pilot import GROUNDED_EDITION, generate_selected
from pjt03.editorial.selection import Selection, check_exclusions, legacy_fields, saved_selection
from pjt03.run_control.costs import (
    MAX_DRAFT_EVENTS,
    budget_purpose_for_store,
    budgeted_supply,
    can_repair,
    owner_window_supply,
    real_now_ms,
    retry_waiting,
    started_draft_events,
)


def _capacity(desk, key, until):
    """Serialize concurrent reopen/refill decisions for the last free slot."""
    sk = "CAPACITY#" + key
    return desk.store.get("CACHE", sk) or dict(
        pk="CACHE", sk=sk, grant=desk.permit.grant, expires_at=until
    )


def request_rewrite(desk, row, note, confirmed):
    if not confirmed or len(note) > 300 or not desk.can_return(row):
        raise Hold("INVALID_ACTION")
    related = ()
    if row["state"] == "REJECTED":
        related = (_capacity(desk, row["due"], row["review_until"]),)
        if desk.taken(row["due"]) >= desk.review_limit(date.fromisoformat(row["due"])):
            raise Hold("DRAFT_LIMIT")
    check_exclusions(note, desk.permit.banned)
    row.update(
        rewrite_from=row["state"],
        state="REWRITE",
        rewrite_used=True,
        rewrite_note=note,
        rewrite_version=row["revision"] + 1,
        with_question=False,
        retry_at=0,
    )
    return related


INLINE_SPARES_BYTES = 240_000


def save_spares(desk, day, rows, eligible, calls):
    """Freeze only the unattempted shortlist. Never rerun discovery or selection."""
    if desk.permit.purpose not in ("daily", "early"):
        return
    store = desk.store
    started = started_draft_events(store, day, purpose=budget_purpose_for_store(store))
    remaining = (
        None if budgeted_supply(store.settings, day) else max(0, MAX_DRAFT_EVENTS - len(started))
    )
    candidates = sorted(
        (r for r in rows if r["status"] == "DEFERRED" and r["event_id"] not in started),
        key=lambda r: r["rank"],
    )
    entries = []
    for result in candidates[:remaining]:
        eid = result["event_id"]
        story = eligible[eid].lead
        row = dict(
            sk=eid,
            due=day.isoformat(),
            grant=desk.permit.grant,
            review_until=millis(minute(day, 7, 15)) // 1000,
            selection=result["selection"],
            published_at=story.published_at,
            description_hash=story.description_hash,
            item={"url": story.url},
            evidence=dict(
                facts=list(story.facts), original_title=story.title, source_version=story.version
            ),
        )
        if eid in calls:
            row["release"] = dict(rights=calls[eid].rights, version=story.version)
        end = source_end(eid)
        if end is not None:
            row["retention_until"] = end
        entries.append(row)
    if entries:
        key = f"SPARES#{day}"
        previous = store.get("CACHE", key)
        if not previous:
            expires = earliest(desk.permit.until, millis(minute(day, 6, 45))) // 1000
            ends = [e["retention_until"] for e in entries if "retention_until" in e]
            batch_end = min(ends) if ends else None
            # Do not put an entire day's source texts in one DynamoDB item.
            # Publish the queue only after all immutable source rows exist.
            if len(encoded(entries)) > INLINE_SPARES_BYTES:
                refs = []
                for entry in entries:
                    ref = f"SPARE#{day}#" + digest(encoded(entry))
                    entry_end = entry.get("retention_until")
                    if not store.get("CACHE", ref):
                        store.commit(
                            dict(
                                pk="CACHE",
                                sk=ref,
                                grant=desk.permit.grant,
                                expires_at=expires,
                                **({"retention_until": entry_end} if entry_end is not None else {}),
                                entry=entry,
                            ),
                            active_grant=desk.permit.grant,
                        )
                    refs.append(dict(sk=entry["sk"], ref=ref))
                entries = refs
            store.commit(
                dict(
                    pk="CACHE",
                    sk=key,
                    entries=entries,
                    grant=desk.permit.grant,
                    expires_at=expires,
                    **({"retention_until": batch_end} if batch_end is not None else {}),
                ),
                active_grant=desk.permit.grant,
            )


def _source(desk, day, row):
    bind_source_end(row["sk"], row.get("retention_until"))
    if "release" not in row:
        return _context(desk, row), Calls(desk, day)
    from pjt03.operations import cloud_updates, discovery, fulltext
    from pjt03.operations.releases import ReleaseCalls

    binding = desk.store.get("SETUP", "READY")
    if not desk.readable(row, binding):
        raise Hold("PERMISSION_CHANGED")
    stored = row["release"]["rights"]
    rights = fulltext.original(stored)
    eid = row["sk"]
    ev = row["evidence"]
    if "record_grant" in rights:
        from pjt03.operations.record_updates import resume

        event, sender = resume(desk, day, binding, rights)
    elif "bulletin" in rights:
        from pjt03.operations.bulletin_updates import resume as restore_bulletin

        event, sender = restore_bulletin(desk, day, binding, rights)
    elif rights["routes"] == ["cloud_notes"]:
        scope = cloud_updates.scope(binding, day)
        if not scope:
            raise Hold("PERMISSION_CHANGED")
        for pk in ("CLOUD_NOTES", "CLOUD_RECOVERY"):
            marker = desk.store.get(pk, day.isoformat())
            if eid not in marker.get("ids", ()):
                continue
            events, senders = cloud_updates._resume(desk, day, *scope, marker, comparison=True)
            sender = senders.get(eid)
            if not sender or sender.rights != rights:
                raise Hold("EVIDENCE_CHANGED")
            event = next(e for e in events if e.event_id == eid)
            break
        else:
            raise Hold("EVIDENCE_REQUIRED")
    else:
        board = desk.store.get(discovery.BOARD, day.isoformat())
        bind_source_end(eid, board.get("retention_until"))
        req = next((r for r in board.get("requests", ()) if r.get("rights") == rights), None)
        if not req or not discovery._current(board, binding, binding["discovery_plan"], desk.now()):
            raise Hold("PERMISSION_CHANGED")
        approval = discovery._approval(req, board["refs"])
        journal = discovery._journal(
            desk.store, desk.clock, day, desk.permit, binding["discovery_plan"]
        )
        primary = approval.primary
        story = Story(
            row["item"]["url"],
            ev["original_title"],
            row["published_at"],
            ev["source_version"],
            tuple(ev["facts"]),
            primary.announcement,
            primary.source,
            row["description_hash"],
        )
        event = Event(eid, (story,), routes=tuple(rights["routes"]))
        sender = ReleaseCalls(desk, day, journal, approval, rights)
    if "fulltext" in stored:
        event = fulltext.prepare(sender, event, restore=stored)
    sender.validate(event, desk.now())
    if (
        event.lead.version != ev["source_version"]
        or event.lead.facts != tuple(ev["facts"])
        or event.lead.title != ev["original_title"]
        or event.lead.url != row["item"]["url"]
    ):
        raise Hold("EVIDENCE_CHANGED")
    return saved_selection(event, row["selection"]), sender


def _generate(desk, day, row, *, rewrite):
    desk.check(desk.now(), row["grant"])
    sel, sender = _source(desk, day, row)
    if not rewrite and "document" in getattr(sender, "rights", {}):
        from pjt03.operations.fulltext import prepare

        event = prepare(sender, sel.event)
        sel = saved_selection(event, row["selection"])
        row["release"] = dict(rights=sender.rights, version=event.lead.version)
    sender.guard(sel.event)
    draft = dict(
        event_id=row["sk"], status="DEFERRED", reason="DRAFT_LIMIT", selection=row["selection"]
    )

    def invoke(event, stage, **fields):
        if rewrite:
            fields["rewrite_version"] = row["rewrite_version"]
            if stage == "article":
                fields["revision_request"] = dict(
                    previous={k: row["item"][k] for k in fields_for(row["item"])},
                    feedback=row["rewrite_note"],
                )
        result = sender(event, stage, **fields)
        if rewrite and stage == "article":
            previous = fields["revision_request"]["previous"]
            # The optional lecture angle may disappear, or be added for a selected lecture.
            optional = (
                {"related_note"}
                if not six
                and isinstance(sel, Selection)
                and (len(sel.related) == 1 or "related_note" in previous)
                else set()
            )
            if not isinstance(result, dict) or (result.keys() ^ previous.keys()) - optional:
                raise Hold("INVALID_OUTPUT")
            if result == previous:
                raise Hold("UNCHANGED")
        return result

    def held(event, article, selection, reason):
        if rewrite:
            draft["article"] = asdict(article)
        elif "release" not in row:
            quality.save_hold(
                desk,
                day,
                event,
                article,
                selection,
                reason,
                repairable=can_repair(desk.store, day, event, sender),
            )

    six = (
        row["item"].get("article_format") == "six"
        if rewrite
        else policy.NEW_ARTICLE_FORMAT == "six"
    )
    try:
        generate_selected(
            sel,
            draft,
            row["grant"],
            invoke,
            desk.permit.banned,
            on_hold=held,
            product_review=policy_day(day) >= GROUNDED_EDITION,
            detail_premises=getattr(sender, "detail_premises", False),
            six=six,
            with_question=policy.NEW_ARTICLE_FORMAT != "six",
            allow_brief=not six and not rewrite and budgeted_supply(desk.store.settings, day),
            auto_repair=not rewrite and can_repair(desk.store, day, sel.event, sender),
        )
    except Pause:
        # A quiz is optional. Never resubmit a checked article just for its quiz.
        if draft["status"] != "DRAFT":
            raise
    sender.guard(sel.event)
    if "held_article" in draft:
        from pjt03.operations.release_edit import save_hold

        if not getattr(sender, "short_record", False):
            save_hold(desk, day, sel.event, draft, sender)
        draft.pop("held_article")
        draft.pop("held_findings")
    return draft, sel.event


def _rewrite(desk, day, row):
    try:
        check_news_version(desk.store, row)
    except Hold:
        row.update(state="HELD", issue="REVISION_MISMATCH")
        desk._commit(row)
        return dict(state="HELD")
    bind_draft(row)
    try:
        result, _ = _generate(desk, day, row, rewrite=True)
    except Pause as exc:
        if exc.real_clock:
            if millis(desk.now()) < millis(minute(day, 6, 45)):
                row.update(
                    retry_at=max(exc.retry_at, real_now_ms(desk.store, desk.now())),
                    retry_at_clock="real",
                )
                desk._commit(row)
                return dict(state="WAITING")
            result = dict(status="HELD", reason=exc.reason)
        else:
            retry = max(exc.retry_at, millis(desk.now()) + 900_000)
            if retry < millis(minute(day, 6, 45)):
                row.pop("retry_at_clock", None)
                row.update(retry_at=retry)
                desk._commit(row)
                return dict(state="WAITING")
            result = dict(status="HELD", reason=exc.reason)
    except Hold as exc:
        result = dict(status="HELD", reason=exc.reason)
    row.pop("rewrite_note", None)
    prior = row.pop("rewrite_from")
    if "article" not in result:
        # No replacement was produced. Keep the original proof and decision.
        row.update(state=prior, rewrite_issue=result["reason"])
        desk._commit(row)
        return dict(state=prior)
    row.pop("proof_binding", None)
    row.update(state="HELD", issue=result["reason"], with_question=False)
    warnings.set_proof(row["evidence"])
    row.pop("judge_hold", None)
    item = row["item"]
    changed = [k for k, v in result["article"].items() if item.get(k) != v]
    quality.record(row, desk.now(), "ai_rewrite", None, fields=changed)
    row["previous"] = {k: item[k] for k in fields_for(item)}
    if "article_format" in item:
        row["previous"]["article_format"] = item["article_format"]
    for k in fields_for(item):
        item.pop(k, None)
    row.pop("question_issue", None)
    if not result.get("question") and result.get("question_issue"):
        row["question_issue"] = result["question_issue"]
    row["selection"] = result["selection"]
    item.update(
        result["article"], question=result.get("question"), **legacy_fields(result["selection"])
    )
    bind_draft(row)
    row.update(
        judge_profile=quality.profile(
            release="release" in row,
            edition=day,
            source_kind=row.get("release", {}).get("rights", {}).get("source_kind"),
            rights=row.get("release", {}).get("rights"),
        ),
        judge_hold=result.get("check_origin") == "judge",
    )
    if result["status"] == "DRAFT":
        warnings.set_proof(row["evidence"], result["proof"])
        row.update(state="READY", ready_at=millis(desk.now()), issue="")
        row["proof_binding"] = proof_binding(row)
    desk._commit(row)
    return dict(state=row["state"])


def _refill(desk, day, rows):
    key = day.isoformat()
    limit = desk.review_limit(day)
    # A one-off replay is not a request to start the next routine generation.
    rejected = any(r["state"] == "REJECTED" and not early.is_fact_replay(r) for r in rows)
    if not rejected or occupied(rows, key) >= limit:
        return None
    store = desk.store
    batch = store.get("CACHE", f"SPARES#{day}")
    if (
        batch.get("grant") != desk.permit.grant
        or not batch.get("entries")
        or batch["expires_at"] * 1000 <= millis(desk.now())
        or retry_waiting(store, desk.now(), batch)
    ):
        return None
    while batch["entries"]:
        item = batch["entries"].pop(0)
        eid = item["sk"]
        if (
            store.get(NEWS, eid)
            or is_article_stopped(store, eid)
            or is_legacy_article_id(store, eid)
        ):
            continue
        # A paused refill must retain its original, lightweight selection receipt.
        row = dict(item)
        retained = batch.get("retention_until")
        if "ref" in item:
            snapshot = store.get("CACHE", item["ref"])
            row = snapshot.get("entry", {})
            retained = snapshot.get("retention_until", retained)
            if (
                snapshot.get("grant") != desk.permit.grant
                or snapshot.get("expires_at", 0) * 1000 <= millis(desk.now())
                or row.get("sk") != eid
                or item["ref"] != f"SPARE#{day}#" + digest(encoded(row))
            ):
                continue
        if any_source_stopped(store, row):
            continue
        bind_source_end(eid, row.get("retention_until", retained))
        try:
            with owner_window_supply(store, day, phase="refill"):
                result, event = _generate(desk, day, row, rewrite=False)
        except Hold as exc:
            result = dict(status="HELD", reason=exc.reason)
        except Pause as exc:
            batch["entries"].insert(0, item)
            if exc.real_clock:
                batch.update(
                    retry_at=max(exc.retry_at, real_now_ms(store, desk.now())),
                    retry_at_clock="real",
                )
            else:
                batch.pop("retry_at_clock", None)
                batch.update(retry_at=max(exc.retry_at, millis(desk.now()) + 900_000))
            store.commit(batch, active_grant=desk.permit.grant)
            return dict(state="WAITING")
        related = [batch]
        if "release" in row:
            from pjt03.operations import discovery

            board = store.get(discovery.BOARD, key)
            if board.get("grant") == desk.permit.grant:
                for req in [*board.get("requests", ()), *board.get("record_drafts", {}).values()]:
                    if (
                        req["status"] == "DRAFT_LIMIT"
                        and req.get("rights") == row["release"]["rights"]
                    ):
                        status = "DRAFT_REVIEW" if result["status"] == "DRAFT" else "DRAFT_HELD"
                        discovery._outcome(board, req, status, result)
                        related.append(board)
                        break
        review = store.get("REVIEW", eid)
        if review and review["day"] == key and review["grant"] == desk.permit.grant:
            review.update(state=result["status"], reason=result["reason"])
            for name in (
                "unsafe_text",
                "number_check",
                "check_origin",
                "auto_repair",
                "evidence_gap",
                "premise_check",
            ):
                review.pop(name, None)
                if name in result:
                    review[name] = result[name]
            related.append(review)
        if result["status"] == "DRAFT":
            end = source_end(eid)
            if end is not None:
                result["retention_until"] = end
            related.append(_capacity(desk, key, batch["expires_at"]))
            if occupied(desk.rows(), key) >= limit:
                return None
            desk.enqueue(day, event, result, release=row.get("release"), related=related)
        else:
            desk._commit(*related)
        return dict(state="DONE")
    if batch.get("revision"):
        # Skip missing, stale and already-consumed entries permanently.
        store.commit(batch, active_grant=desk.permit.grant)
    return None


def follow_up(desk, day):
    if desk.permit.purpose not in ("daily", "early"):
        return None
    night = desk.store.get("NIGHT", day.isoformat())
    if night.get("state") not in ("DONE", "PARTIAL") and (
        night.get("reason") != "AWAITING_PRIMARY" or night.get("retry_at", 0) <= millis(desk.now())
    ):
        return None
    rows = [r for r in desk.rows() if r["due"] == day.isoformat()]
    for row in rows:
        if row["state"] == "REWRITE" and not retry_waiting(desk.store, desk.now(), row):
            return _rewrite(desk, day, row)
    if night.get("state") in ("DONE", "PARTIAL"):
        if desk.permit.purpose == "early":
            from pjt03.operations import release_edit

            if held := release_edit.recheck(desk, day):
                return held
        return _refill(desk, day, rows)
    return None
