"""Private, one-edition replay of reviewed facts. No HTML fetch or client-supplied draft."""

import re
from datetime import date, datetime, time, timedelta, timezone

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import millis
from pjt03.common.config import Hold, digest, encoded
from pjt03.daily.calls import Calls, Pause
from pjt03.daily.desk import Desk, minute
from pjt03.discovery.board import token
from pjt03.discovery.primary import evidence_hash, evidence_version
from pjt03.editorial.checks import read_article
from pjt03.editorial.claims import sentences
from pjt03.editorial.events import Event, Story
from pjt03.editorial.paper_pilot import REWRITE_INPUT, checked_selection, edit_events
from pjt03.editorial.selection import LECTURES, TOPICS, exact, plain, priority
from pjt03.run_control.costs import (
    MAX_DRAFT_EVENTS,
    ROUTES,
    can_repair,
    exhausted_article,
    exhausted_replay,
)

from . import discovery, feature_intake
from .releases import allowed, grant_draft
from .replay_cache import VerifiedFailure, confirmed_cache, run_key

DAY = date(2026, 12, 23)
PK = "CACHE"
PREFIX = "FACT_REPLAY#"
PROBE = "PROBE#" + str(DAY)
LEASE_MS = 780_000  # Longer than the 720 s job timeout.
RECOVERIES = ("resume", "restore", "extend_article", "extend_check", "targeted")
ISSUERS = {"Shopify", "GitHub", "Amazon", "Cognizant", "OpenAI", "Anthropic"}


def _board(desk, binding):
    now = desk.now()
    desk.check(now)
    plan = discovery._plan(binding, now)
    board = desk.store.get(discovery.BOARD, str(DAY))
    if not (
        desk.permit.purpose == "early"
        and plan
        and minute(DAY - timedelta(days=1), 18, 3) <= now < minute(DAY, 6, 45)
        and discovery._current(board, binding, plan, now)
        and board.get("ranked") is True
        and len(board["view"]["items"]) == 50
        and len({x["id"] for x in board["view"]["items"]}) == 50
    ):
        raise Hold("PERMISSION_CHANGED")
    return board


def _material(data, board, available):
    exact(data, "url date product change facts basis")
    url = data["url"]
    if url not in available:
        raise Hold("INVALID_SOURCE")
    ident, issuer = available[url]
    ref = board["refs"].get(ident)
    if issuer not in ISSUERS or not ref or ref[0] != "web_search" or token(ref) != ident:
        raise Hold("INVALID_SOURCE")
    when = datetime.combine(
        date.fromisoformat(data["date"]), time.min, timezone(timedelta(hours=14))
    )
    # Unknown timezone: use the earliest possible instant for the 72-hour check.
    if not timedelta() <= minute(DAY, 7) - when < timedelta(hours=72) or when.date() >= DAY:
        raise Hold("WINDOW_CLOSED")
    if type(data["facts"]) is not list or not 2 <= len(data["facts"]) <= 8:
        raise Hold("INVALID_SOURCE")
    facts = tuple(plain(v, jp=False) for v in data["facts"])
    if len(set(facts)) != len(facts) or sum(map(len, facts)) > 850:
        raise Hold("INVALID_SOURCE")
    req = dict(
        official=url,
        feed="",
        issuer=issuer,
        product=plain(data["product"], jp=False),
        release="発表",
        date=data["date"],
        change=plain(data["change"], jp=False),
        ids=[ident],
        basis=plain(data["basis"], jp=False),
        draft_basis=digest(encoded(data)),
        reviewed=str(DAY - timedelta(days=1)),
        interval=86400,
        expires=board["expires_at"] * 1000,
    )
    auth = discovery._approval(req, board["refs"])
    published = millis(when)
    checksum = evidence_hash(facts)
    version = evidence_version(auth.primary, req["change"], published, checksum)
    story = Story(
        url,
        req["change"],
        published,
        version,
        facts,
        auth.primary.announcement,
        auth.primary.source,
        checksum,
    )
    return req, auth, Event(auth.event_id, (story,), routes=("web_search",))


def _available(desk, board):
    return feature_intake.candidates(board, discovery._prior_publications(desk.store, desk.permit))


def install(desk, expected_board, sources, *, development=True):
    """Offline owner operation. Atomically pin the exact sources, cost pool and versions."""
    binding = desk.store.get("SETUP", "READY")
    board = _board(desk, binding)
    if (
        "fact_replay" in binding
        or type(development) is not bool
        or digest(encoded(board["view"]["items"])) != expected_board
        or not 1 <= len(sources) <= 9
    ):
        raise Hold("INVALID_PERMISSION")
    available = _available(desk, board)
    jobs = []
    anchors = {}
    for data in sources:
        req, auth, event = _material(data, board, available)
        eid = event.event_id
        if (
            eid in desk.permit.excluded
            or eid in anchors
            or desk.store.get("NEWS", eid)
            or auth.fingerprint in binding["primary_approvals"]
        ):
            raise Hold("DUPLICATE")
        grant_draft(binding, req, auth, binding["discovery_plan"], DAY, desk.permit)
        rights = req["rights"]
        rights.pop("carry_until", None)
        rights.update(version=event.lead.version, replay_id=req["ids"][0])
        binding["release_grants"][auth.fingerprint] = digest(encoded(rights))
        binding["primary_approvals"].append(auth.fingerprint)
        spec = dict(source=data, rights=rights, development=development, board=expected_board)
        anchors[eid] = digest(encoded(spec))
        jobs.append(
            dict(pk=PK, sk=PREFIX + eid, spec=spec, state="PENDING", expires_at=board["expires_at"])
        )
    binding["fact_replay"] = anchors
    desk.check(desk.now())
    desk.store.commit(binding, *jobs)
    return list(anchors)


class ReplayCalls(Calls):
    publisher_check = True

    def __init__(self, desk, job, recovery_kind=None):
        super().__init__(desk, DAY)
        self.job = job
        self.recovery_kind = recovery_kind
        self.development = job["spec"]["development"]
        self.extended_replay_check = job.get("extended_replay_check", False)
        self.retry_truncated = job.get("retry_truncated", False)

    def limits(self, stage):
        inputs, outputs = super().limits(stage)
        if stage == "article" and self.retry_truncated and not getattr(self, "targeted", False):
            return inputs, 24576
        return inputs, outputs

    def request(self, event, stage, fields):
        prompt, data = super().request(event, stage, fields)
        if stage == "article" and getattr(self, "targeted", False):
            prompt += (
                "\n部分修正です。指摘のある項目だけを書き換え、その他は一字も変えずに全文を返してください。"
                "発表にない具体的な比較基準や条件を仮定しないでください。"
                "問いは要約で明示した事実から直接導ける対象・範囲に絞ってください。"
            )
            if len(prompt.encode()) + len(data) + 512 > REWRITE_INPUT:
                raise Hold("INPUT_TOO_LARGE")
        return prompt, data

    def verify_selection(self, event):
        prompt, data = self.request(event, "select", dict(lectures=LECTURES, topics=TOPICS))
        limits = self.limits("select")
        key = self.fingerprint(event, "select", limits, prompt, data)
        paid = confirmed_cache(
            self.desk, self.job, "select", None, key, limits=limits, split_selection=None
        )
        if encoded(paid) != encoded(self.job["selection"]):
            raise Hold("REVISION_MISMATCH")

    def cached(self, stage, phase, fingerprint, limits, *, paper, require_live):
        if self.recovery_kind is None:
            return super().cached(
                stage, phase, fingerprint, limits, paper=paper, require_live=require_live
            )
        store = self.desk.store
        key = run_key(self.job, stage, phase)
        if store.get(PROBE, "RUN#" + key):
            try:
                return confirmed_cache(
                    self.desk,
                    self.job,
                    stage,
                    phase,
                    fingerprint,
                    limits=limits,
                    split_selection=None,
                )
            except VerifiedFailure:
                raise
            except Hold as exc:
                # Even an optional quiz with an unverifiable receipt blocks recovery.
                raise Pause(exc.reason) from None
        if (
            store.get("CACHE", fingerprint)
            or next(store.query(PROBE, "TRY#" + key + "#"), None)
            or (stage == "select" and "selection" in self.job)
            or (self.recovery_kind == "extend_check" and stage == "article" and phase == "initial")
            or getattr(self, "cache_only", False)
        ):
            raise Pause("RECOVERY_UNAVAILABLE")
        if self.recovery_kind == "restore":
            # This is a new, unsent stage. Restoration never authorizes a reservation.
            raise Pause("RESUME_REQUIRED")
        return None

    def validate(self, event, now):
        binding = self.desk.store.get("SETUP", "READY")
        board = _board(self.desk, binding)
        job = self.job
        spec = job["spec"]
        rights = spec["rights"]
        if not (
            binding.get("fact_replay", {}).get(event.event_id) == digest(encoded(spec))
            and digest(encoded(board["view"]["items"])) == spec["board"]
            and job["sk"] == PREFIX + event.event_id
            and rights["event"] == event.event_id
            and rights["day"] == str(DAY)
            and job["expires_at"] * 1000 > millis(now)
            and event.event_id not in self.desk.permit.excluded
            and rights["grant"] == self.desk.permit.grant
            and rights["version"] == event.lead.version
            and allowed(binding, rights, now)
            and event.lead.source.permitted(millis(now), now.date())
            and self.desk.store.get(PK, PREFIX + event.event_id) == job
            and not self.desk.store.get("NEWS", event.event_id)
            and _material(spec["source"], board, _available(self.desk, board))[2] == event
        ):
            raise Hold("PERMISSION_CHANGED")


TARGET_REASONS = {"PREMISE_REQUIRED", "EVIDENCE_REQUIRED", "CONTRADICTION", "INVALID_INFERENCE"}


def target_fields(row):
    issues = row.get("held_findings", [])
    if (
        row.get("status") != "HELD"
        or row.get("reason") not in TARGET_REASONS
        or row.get("check_origin") != "judge"
        or not row.get("repair_comparison")
        or not issues
        or not row.get("held_article")
    ):
        raise Hold("RECOVERY_UNAVAILABLE")
    fields = {i["field"] for i in issues}
    if not fields <= row["held_article"].keys() or len(fields) > 2:
        raise Hold("RECOVERY_UNAVAILABLE")
    return fields


def targeted_edit(event, grant, banned, invoke, held):
    """One bounded replacement of flagged fields, then normal whole-draft validation."""
    fields = target_fields(held)
    prior = held["held_article"]
    issues = [
        {k: i[k] for k in ("field", "position", "kind", "category")} for i in held["held_findings"]
    ]
    parts = [x for x in sentences(read_article(prior)) if x["field"] == issues[0]["field"]]
    part = parts[issues[0]["position"] - 1]
    feedback = dict(issues[0], reason=held["reason"], **part)

    def restricted(item, stage, **kwargs):
        if stage == "select":
            return invoke(item, stage, **kwargs)
        kwargs["repair_phase"] = "targeted"
        if stage == "article":
            kwargs["repair_request"] = dict(
                previous=prior, feedback=feedback, other_findings=issues[1:]
            )
            output = invoke(item, stage, **kwargs)
            if not fields <= output.keys() or any(output[k] == prior[k] for k in fields):
                raise Hold("UNCHANGED")
            return {k: output[k] if k in fields else v for k, v in prior.items()}
        return invoke(item, stage, **kwargs)

    (result,) = edit_events(
        [event], grant, minute(DAY, 7), restricted, refill=True, product_review=True, banned=banned
    )
    if result["status"] == "DRAFT":
        if result["article"].keys() != prior.keys() or any(
            result["article"][k] != v for k, v in prior.items() if k not in fields
        ):
            raise Hold("REVISION_MISMATCH")
        result.update(
            previous=prior,
            auto_repair=dict(
                sentence=part["sentence"],
                reason=held["reason"],
                **{k: feedback[k] for k in ("field", "kind", "category")},
            ),
        )
    return result


def _recovery(desk, job, request):
    """Bind a one-time operation to this edition and this exact job revision."""
    kind = request["recovery_kind"]
    operation = request["operation_id"]
    revision = request["target_revision"]
    if not (
        request["edition"] == str(DAY)
        and type(revision) is int
        and revision > 0
        and kind in RECOVERIES
        and type(operation) is str
        and re.fullmatch(r"[A-Za-z0-9_-]{16,64}", operation)
    ):
        raise Hold("INVALID_PERMISSION")
    eid = request["event_id"]
    store = desk.store
    key = "FACT_RECOVERY#" + digest(operation.encode())
    if job.get("revision") != revision or store.get(PK, key):
        return None
    state = job["state"]
    reason = job.get("reason")
    interrupted = state in ("SELECTING", "STARTED") and (
        0 < job.get("lease_until", 0) <= millis(desk.now())
    )
    if kind == "resume":
        eligible = state == "STOPPED" and reason in ("BUDGET_BLOCKED", "RESUME_REQUIRED")
        if interrupted:
            stage, phase = ("select", None) if state == "SELECTING" else ("article", "initial")
            eligible = not store.get(PROBE, "RUN#" + run_key(job, stage, phase))
    elif kind == "restore":
        eligible = interrupted
    elif kind == "targeted":
        eligible = (
            state == "HELD"
            and reason in TARGET_REASONS
            and job["spec"]["development"] is False
            and not job.get("targeted")
        )
    else:
        article = kind == "extend_article"
        eligible = (
            state == "HELD"
            and reason == "INVALID_OUTPUT"
            and not job.get("targeted")
            and not job.get("retry_truncated" if article else "extended_replay_check")
            and (
                exhausted_article(store, DAY, eid)
                if article
                else exhausted_replay(store, DAY, eid, "check")
            )
        )
    if not eligible:
        return None
    if (state == "SELECTING" and "selection" in job) or (
        state in ("STARTED", "HELD") and "selection" not in job
    ):
        raise Hold("REVISION_MISMATCH")
    for stage in ROUTES:
        pending = store.get("PROBE_PENDING", "PENDING#" + digest(encoded([eid, stage])))
        if pending.get("active"):
            raise Hold("OUTCOME_UNKNOWN")
    return dict(
        pk=PK,
        sk=key,
        event_id=eid,
        edition=str(DAY),
        target_revision=revision,
        recovery_kind=kind,
        expires_at=job["expires_at"],
    )


def run(store, clock, permit, eid, *, select_only, recovery=None):
    desk = Desk(store, clock, permit)
    binding = store.get("SETUP", "READY")
    board = _board(desk, binding)
    if not isinstance(eid, str) or eid not in binding.get("fact_replay", {}):
        raise Hold("INVALID_PERMISSION")
    job = store.get(PK, PREFIX + eid)
    claims = []
    kind = None
    if recovery is not None:
        if recovery["event_id"] != eid:
            raise Hold("INVALID_PERMISSION")
        claim = _recovery(desk, job, recovery)
        if not claim:
            return dict(state="ALREADY_CLAIMED")
        claims.append(claim)
        kind = claim["recovery_kind"]
        select_only = "selection" not in job
    elif job.get("state") != ("PENDING" if select_only else "SELECTED"):
        return dict(state="ALREADY_CLAIMED")
    _, _, event = _material(job["spec"]["source"], board, _available(desk, board))
    sender = ReplayCalls(desk, job, kind)
    try:
        sender.validate(event, desk.now())
        # Verify the paid selection before buying any output or consuming a recovery ID.
        if not select_only:
            try:
                sender.verify_selection(event)
            except Hold as exc:
                if not kind:
                    raise
                # Record this operation without consuming any paid extension.
                # A held draft retains its reason so a later validated request
                # can still use the one permitted targeted edit.
                if job["state"] != "HELD":
                    job.update(state="STOPPED", reason=exc.reason)
                try:
                    store.commit(
                        job, *claims, active_grant=permit.grant, setup_revision=binding["revision"]
                    )
                except Conflict:
                    return dict(state="ALREADY_CLAIMED")
                return dict(state="STOPPED", reason=exc.reason)
    except Hold:
        if store.get(PK, PREFIX + eid).get("revision") != job["revision"]:
            return dict(state="ALREADY_CLAIMED")
        raise
    if "reason" in job:
        job.setdefault("stops", []).append(job.pop("reason"))
    if kind == "targeted":
        job["targeted"] = True
    if kind == "extend_check":
        job["extended_replay_check"] = sender.extended_replay_check = True
    if kind == "extend_article":
        job["retry_truncated"] = sender.retry_truncated = True
    job.update(
        state="SELECTING" if select_only else "STARTED",
        lease_until=millis(desk.now()) + LEASE_MS,
    )
    try:
        store.commit(job, *claims, active_grant=permit.grant, setup_revision=binding["revision"])
    except Conflict:
        if store.get(PK, PREFIX + eid).get("revision") != job["revision"] or (
            claims and store.get(PK, claims[0]["sk"])
        ):
            return dict(state="ALREADY_CLAIMED")
        raise

    if select_only:
        try:
            output = sender(event, "select", lectures=LECTURES, topics=TOPICS)
            selection = checked_selection(event, output)
            if selection.included:
                priority(selection, minute(DAY, 7))
                job.update(state="SELECTED", selection=output)
            else:
                job.update(state="EXCLUDED", reason="NOT_RELEVANT")
        except (Pause, Hold) as exc:
            job.update(state="STOPPED", reason=exc.reason)
        store.commit(job, active_grant=permit.grant, setup_revision=binding["revision"])
        return dict(state=job["state"], reason=job.get("reason", ""))

    def invoke(item, stage, **fields):
        if stage == "select":
            sender.guard(item)
            return job["selection"]
        return sender(item, stage, **fields)

    try:
        sender.cache_only = job.get("targeted", False)
        (row,) = edit_events(
            [event],
            permit.grant,
            minute(DAY, 7),
            invoke,
            refill=True,
            draft_limit=MAX_DRAFT_EVENTS,
            product_review=True,
            banned=permit.banned,
            can_repair=lambda item: can_repair(store, DAY, item, sender),
        )
        if job.get("targeted"):
            if row.get("reason") not in job["stops"]:
                raise Hold("REVISION_MISMATCH")
            sender.cache_only = False
            sender.targeted = True
            row = targeted_edit(event, permit.grant, permit.banned, invoke, row)
        if row["status"] == "DRAFT":
            sender.validate(event, desk.now())
            release = dict(rights=job["spec"]["rights"], version=event.lead.version)
            job.update(state="READY", repaired="auto_repair" in row)
            from pjt03.evaluation.replay_receipts import arrival_receipt

            receipt = arrival_receipt(desk, job, event, row)
            if not desk.enqueue(DAY, event, row, release=release, related=(job, receipt)):
                raise Hold("REVISION_MISMATCH")
            return dict(state="READY", repaired=job["repaired"])
        job.update(state=row["status"], reason=row["reason"])
    except (Pause, Hold) as exc:
        job.update(state="STOPPED", reason=exc.reason)
    store.commit(job, active_grant=permit.grant)
    return dict(state=job["state"], reason=job["reason"])


def audit(desk, articles):
    """Intersect actual admin responses with the frozen board and checked original versions."""
    from pjt03.daily.approval import proof_binding

    binding = desk.store.get("SETUP", "READY")
    board = _board(desk, binding)
    items = board["view"]["items"]
    board_id = digest(encoded(items))
    submitted = {a["id"]: a for a in articles if a.get("state") == "READY" and not a.get("expired")}
    counted = set()
    for eid, anchor in binding.get("fact_replay", {}).items():
        if eid not in submitted:
            continue
        job = desk.store.get(PK, PREFIX + eid)
        row = desk.store.get("NEWS", eid)
        if job.get("state") != "READY" or row.get("state") != "READY":
            continue
        rights = job["spec"]["rights"]
        ident = rights["replay_id"]
        if (
            job["spec"]["board"] == board_id
            and digest(encoded(job["spec"])) == anchor
            and row["revision"] == submitted[eid]["version"]
            and row["due"] == str(DAY)
            and row["grant"] == desk.permit.grant
            and "operator_log" not in row
            and "approved_at" not in row
            and row["evidence"]["claims"]
            and row["proof_binding"] == proof_binding(row)
            and row["release"]["rights"] == rights
            and row["release"]["version"] == rights["version"]
            and desk._usable(row, binding)
            and any(i["id"] == ident and i["url"] == row["item"]["url"] for i in items)
        ):
            counted.add(ident)
    return dict(total=len(items), ready=len(counted), target_met=len(counted) * 10 >= len(items))
