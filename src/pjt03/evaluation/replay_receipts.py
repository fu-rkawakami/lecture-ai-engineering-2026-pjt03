"""Separate the live review queue from the 23 December arrival metric."""

from datetime import timedelta

from pjt03.adapters.dynamo import pack
from pjt03.common.attribution import publisher_name
from pjt03.common.clock import millis
from pjt03.common.config import Hold, OperationsLedger, digest, encoded
from pjt03.daily import early
from pjt03.daily.approval import proof_binding
from pjt03.daily.calls import Calls
from pjt03.daily.desk import minute
from pjt03.editorial.paper_pilot import REWRITE_INPUT, edit_events
from pjt03.evaluation import seal
from pjt03.operations import fact_replay as replay
from pjt03.operations import feature_intake
from pjt03.operations.replay_cache import VerifiedFailure, confirmed_cache

PREFIX = "FACT_ARRIVAL#2026-12-23#"


def _require(ok):
    if not ok:
        raise Hold("REVISION_MISMATCH")


def _reproduce(desk, job, event, evidence, *, split_selection=False):
    """Rebuild each request locally. Never invoke a sender, even on a cache miss."""
    sender = replay.ReplayCalls(desk, job)
    missing = False

    def recalled(item, stage, **fields):
        nonlocal missing
        # edit_events converts even a missing quiz receipt into an optional issue.
        # Only a verified response may reach that validation path.
        missing = True
        phase = fields.pop("repair_phase", None)
        sender.targeted = phase == "targeted"
        limits = sender.limits(stage)
        if stage == "check":
            limits = limits[0], 12288 if sender.extended_replay_check else 8192
        if stage == "article" and phase == "repair":
            limits = REWRITE_INPUT, limits[1]
        prompt, data = sender.request(item, stage, fields)
        fingerprint = Calls.fingerprint(sender, item, stage, limits, prompt, data, phase)
        try:
            result = confirmed_cache(
                desk,
                job,
                stage,
                phase,
                fingerprint,
                limits=limits,
                evidence=evidence,
                split_selection=split_selection if stage == "select" else False,
            )
        except VerifiedFailure:
            if stage == "question":
                missing = False
            raise
        if stage == "select":
            _require(encoded(result) == encoded(job["selection"]))
        missing = False
        return result

    (result,) = edit_events(
        [event],
        desk.permit.grant,
        minute(replay.DAY, 7),
        recalled,
        refill=True,
        product_review=True,
        banned=desk.permit.banned,
        can_repair=lambda _: True,
    )
    if job.get("targeted"):
        _require(not missing and result.get("reason") in job["stops"])
        result = replay.targeted_edit(
            event, desk.permit.grant, desk.permit.banned, recalled, result
        )
    _require(
        not missing
        and result["status"] == "DRAFT"
        and job["repaired"] is ("auto_repair" in result)
        and bool(result["proof"]["claims"])
    )
    return result


def _anchor(desk, eid, spec_hash):
    return digest(encoded([desk.permit.grant, eid, spec_hash]))


def _expiry(desk):
    return min(desk.permit.until, millis(early.STOP)) // 1000


def _receipt(desk, job, result, evidence):
    spec = job["spec"]
    rights = spec["rights"]
    # A single insert-only slot per candidate. Do not copy URLs, IDs, model
    # output, source text or reasons into the longer-lived metric.
    return seal(
        dict(
            pk=replay.PK,
            sk=PREFIX + digest(encoded([spec["board"], rights["replay_id"]])),
            board=spec["board"],
            anchor=_anchor(desk, rights["event"], digest(encoded(spec))),
            original_revision=1,
            last_settled_at=max(a["finished_at"] for a, _ in evidence.values()),
            proof=digest(encoded([result, [a for a, _ in evidence.values()]])),
            expires_at=_expiry(desk),
        )
    )


def arrival_receipt(desk, job, event, draft):
    """Build the row for the same conditional transaction as the first NEWS version."""
    evidence = {}
    result = _reproduce(desk, job, event, evidence, split_selection=None)
    _require(encoded(draft) == encoded(result))
    board = replay._board(desk, desk.store.get("SETUP", "READY"))
    _require(digest(encoded(board["view"]["items"])) == job["spec"]["board"])
    return _receipt(desk, job, result, evidence)


def _confirmed(desk, binding, board, job, row, article, evidence, *, split_selection=False):
    spec = job["spec"]
    rights = spec["rights"]
    eid = row["sk"]
    _, _, event = replay._material(spec["source"], board, feature_intake.candidates(board, ()))
    _require(
        event.event_id == eid == rights["event"]
        and eid not in desk.permit.excluded
        and digest(encoded(spec)) == binding["fact_replay"][eid]
        and spec["board"] == digest(encoded(board["view"]["items"]))
        and row["state"] == article["state"] == "READY"
        and row["revision"] == article["version"] == 1
        and not article.get("expired")
        and not row.get("expired")
        and row["due"] == str(replay.DAY)
        and row["grant"] == desk.permit.grant
        and "operator_log" not in row
        and "approved_at" not in row
        and row["proof_binding"] == proof_binding(row)
        and row["release"] == dict(rights=rights, version=event.lead.version)
        and desk._usable(row, binding)
        and any(
            i["id"] == rights["replay_id"] and i["url"] == event.lead.url
            for i in board["view"]["items"]
        )
        and millis(minute(replay.DAY - timedelta(days=1), 18, 3))
        <= row["ready_at"]
        <= millis(desk.now())
    )
    result = _reproduce(desk, job, event, evidence, split_selection=split_selection)
    selection = result["selection"]
    item = dict(
        id=eid,
        **result["article"],
        url=event.lead.url,
        source=publisher_name(event.lead.announcement),
        **{k: selection[k] for k in ("primary", "related", "topic", "relation", "strength")},
        why=selection["reason"],
        question=result.get("question"),
    )
    proof = dict(
        facts=event.lead.facts,
        original_title=event.lead.title,
        claims=result["proof"]["claims"],
        reference=result["proof"]["reference"],
        source_version=event.lead.version,
    )
    _require(
        encoded(row["item"]) == encoded(item)
        and encoded(row["selection"]) == encoded(selection)
        and encoded(row["evidence"]) == encoded(proof)
        and all(encoded(article[k]) == encoded(v) for k, v in item.items())
        and all(
            encoded(row.get(k)) == encoded(result.get(k))
            for k in ("question_issue", "auto_repair", "previous", "repair_comparison")
        )
        and all(a["finished_at"] <= row["ready_at"] for a, _ in evidence.values())
    )
    return _receipt(desk, job, result, evidence)


def _snapshot(desk, articles, *, split_selection=False):
    binding = desk.store.get("SETUP", "READY")
    board = replay._board(desk, binding)
    visible = {a["id"]: a for a in articles if a.get("state") == "READY" and not a.get("expired")}
    confirmed = {}
    guards = [binding, board]
    for eid in binding.get("fact_replay", {}):
        if eid not in visible:
            continue
        job = desk.store.get(replay.PK, replay.PREFIX + eid)
        if job.get("state") != "READY":
            continue
        row = desk.store.get("NEWS", eid)
        evidence = {}
        try:
            receipt = _confirmed(
                desk,
                binding,
                board,
                job,
                row,
                visible[eid],
                evidence,
                split_selection=split_selection,
            )
        except KeyError, TypeError, ValueError:
            continue
        confirmed[receipt["sk"]] = receipt
        guards.extend((job, row))
        for attempt, cache in evidence.values():
            guards.extend((attempt, cache))
    replay._board(desk, binding)
    return board, confirmed, guards


def verified_funnel(desk, articles, *, split_selection=False):
    """Current, untouched READY versions only. No writes or model calls."""
    _require(type(split_selection) is bool)
    board, confirmed, _ = _snapshot(desk, articles, split_selection=split_selection)
    total = len(board["view"]["items"])
    return dict(total=total, ready=len(confirmed), target_met=len(confirmed) * 10 >= total)


def _insert_only(desk, receipts, guards):
    # Condition-check the snapshot without rewriting NEWS, jobs or paid attempts.
    # Even a concurrent approval must win over a stale backfill.
    store = desk.store
    actions = [
        dict(
            ConditionCheck=dict(
                TableName=store.table,
                Key=pack(dict(pk=store.partition(row["pk"]), sk=row["sk"])),
                ConditionExpression="#rev = :rev",
                ExpressionAttributeNames={"#rev": "revision"},
                ExpressionAttributeValues=pack({":rev": row["revision"]}),
            )
        )
        for row in guards
    ]
    actions.extend(
        dict(
            Put=dict(
                TableName=store.table,
                Item=pack(dict(row, pk=store.partition(row["pk"]), revision=1)),
                ConditionExpression="attribute_not_exists(pk)",
            )
        )
        for row in receipts
    )
    _require(len(actions) <= 100)
    now = desk.now()
    desk.check(now)
    _require(
        now < minute(replay.DAY, 6, 45)
        and all(row.get("expires_at", _expiry(desk)) * 1000 > millis(now) for row in guards)
    )
    store.client.transact_write_items(TransactItems=actions)


def backfill_arrivals(desk, articles, expected_board, *, apply=False, split_selection=False):
    """Offline only. Dry-run by default. Require all five originals in one transaction."""
    _require(type(apply) is bool and type(split_selection) is bool)
    board, confirmed, guards = _snapshot(desk, articles, split_selection=split_selection)
    _require(digest(encoded(board["view"]["items"])) == expected_board)
    missing = []
    for key, receipt in confirmed.items():
        current = desk.store.get(replay.PK, key)
        if current:
            _require(current == dict(receipt, revision=1))
            guards.append(current)
        else:
            missing.append(receipt)
    if apply:
        _require(len(confirmed) == 5)
        if missing:
            _insert_only(desk, missing, guards)
    return dict(
        verified=len(confirmed),
        existing=len(confirmed) - len(missing),
        created=len(missing) if apply else 0,
    )


def historical_funnel(desk, expected_board):
    """Count original arrivals even after decisions and source/cache deletion."""
    now = desk.now()
    desk.check(now)
    binding = desk.store.get("SETUP", "READY")
    _require(
        desk.store.settings == OperationsLedger("early")
        and "paused" not in binding
        and millis(now) < _expiry(desk) * 1000
        and binding.get("fact_replay")
    )
    anchors = {_anchor(desk, eid, value) for eid, value in binding["fact_replay"].items()}
    arrived = set()
    for row in desk.store.query(replay.PK, PREFIX):
        payload = {k: v for k, v in row.items() if k not in ("revision", "sha256")}
        _require(
            payload.keys()
            == {
                "pk",
                "sk",
                "board",
                "anchor",
                "proof",
                "expires_at",
                "original_revision",
                "last_settled_at",
            }
            and type(row["original_revision"]) is int
            and row["original_revision"] == 1
            and type(row["last_settled_at"]) is int
            and 0 < row["last_settled_at"] <= millis(now)
            and row == dict(seal(payload), revision=1)
            and row["board"] == expected_board
            and row["anchor"] in anchors
            and row["expires_at"] == _expiry(desk)
        )
        arrived.add(row["anchor"])
    desk.check(desk.now())
    return dict(total=50, arrived=len(arrived), target_met=len(arrived) >= 5)
