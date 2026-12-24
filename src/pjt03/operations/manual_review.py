"""Owner-only review for a frozen day. Never copy an earlier decision or call a model."""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from pjt03.common.config import Hold, digest, encoded
from pjt03.discovery import bulletins
from pjt03.operations import bulletin_updates, retrospective
from pjt03.operations import replay_report as replay
from pjt03.operations.manual_collection import BULLETINS, _key

LIMIT = 20
FILTERS = {
    "discovery": "原稿に使える根拠が未確認",
    "restricted": "利用条件・再送制限で除外",
    "prior": "既出・重複",
    "version": "収集時の版を確認できず",
    "capacity": "選定対象の上限に到達",
    "outside_sample": "今回の比較対象外",
}


def require(condition):
    if not condition:
        raise Hold("REVIEW_REQUIRED")


def _row(run):
    return dict(
        pk="OWNER_PRODUCTS",
        sk="2026-12",
        owner=run.marker["owner"],
        grant=run.permit.grant,
        records={},
    )


def _review_key(run, day):
    return f"RUN#{run.marker['run_id']}#FRESH#{day}"


def partition(run):
    """One independent set of model requests for this frozen day only."""
    prefix = f"REPLAY#MANUAL#{run.marker['run_id']}#{run.day}"
    attempt = run.marker.get("review_attempts", {}).get(str(run.day))
    if attempt is None:
        return prefix
    require(type(attempt) is int and 0 < attempt <= run.marker["revision"])
    return f"{prefix}#RESTART#{attempt}"


def restart(run):
    """Explicit owner operation. Keep the frozen inputs and isolate all prior results."""
    run.check()
    day = str(run.day)
    entry = run.marker.get("reviews", {}).get(day)
    require(entry and day in run.marker["collected_days"])
    require(all(d["state"] == "READY" for d in entry["decisions"].values()))
    source = run.base.get("OWNER_PRODUCTS", _review_key(run, run.day))
    require(source and source["owner"] == run.marker["owner"] and source["day"] == day)
    require(source["grant"] == run.permit.grant and source["expires_at"] == entry["until"])
    require(run.clock.now().timestamp() < entry["until"] <= run.marker["expires_at"])
    require(set(entry["decisions"]) == set(source["copies"]) == set(entry["order"]))
    version = run.marker["revision"] + 1
    archive = dict(
        source,
        sk=f"{source['sk']}#ARCHIVE#{version}",
        review=entry,
        ledger=partition(run),
    )
    archive.pop("revision")
    require(len(encoded(archive)) <= 360000)
    binding = run.base.get("SETUP", "READY")
    require(binding["grant"] == run.permit.grant)
    reviews = dict(run.marker["reviews"])
    del reviews[day]
    attempts = {**run.marker.get("review_attempts", {}), day: version}
    run.check()
    run.base.commit(
        dict(run.marker, reviews=reviews, review_attempts=attempts),
        archive,
        dict(source, copies={}, restart=version),
        active_grant=run.permit.grant,
        setup_revision=binding["revision"],
    )


def _same_version(collected, name, event, evidence):
    return name in BULLETINS and any(
        item["ref"] == event
        and item["version"] == digest(encoded(evidence["facts"]))
        and all(item[k] == evidence[k] for k in ("url", "day", "when", "title"))
        for item in collected["groups"][name]["items"]
    )


def shortlist(collected, sources, excluded, permitted, *, denied=None):
    """Reconcile a frozen collection against fresh inputs without consulting past drafts."""
    groups = {name: [] for name in bulletins.FEEDS if name in sources}
    seen = set()
    counts = Counter()
    for name, group in collected["groups"].items():
        if name not in groups:
            counts["discovery" if name not in BULLETINS else "restricted"] += len(group["items"])
            continue
        versions = defaultdict(list)
        wanted = {item["ref"] for item in group["items"]}
        for row in sources[name]:
            event = bulletins.identity(row)
            if event in wanted:
                versions[event].append(row)
        for item in group["items"]:
            event = item["ref"]
            rows = versions[event]
            # Same section can occur twice at different positions in the feed.
            # Both must match the frozen version and pass the source policy.
            if event in (denied or {}).get(name, ()):
                counts["restricted"] += 1
            elif not rows or not all(_same_version(collected, name, event, r) for r in rows):
                counts["version"] += 1
            elif event in seen or event in excluded:
                counts["prior"] += 1
            elif not all(r["eligible"] and permitted(name, r) for r in rows):
                counts["restricted"] += 1
            else:
                seen.add(event)
                groups[name].append(rows[0])
    for batch in groups.values():
        batch.sort(
            key=lambda r: (-datetime.fromisoformat(r["when"]).timestamp(), bulletins.identity(r))
        )
    picked = bulletin_updates.shortlist(
        groups, excluded.__contains__, limit=bulletin_updates.DAILY_TARGET
    )
    counts["capacity"] = len(seen) - len(picked)
    issue = str(date.fromisoformat(collected["day"]) + timedelta(days=1))
    return [dict(name=k, row=row, issue=issue) for k, row in picked], dict(counts)


def _reason(slot):
    if slot["result"] == "EXCLUDED":
        return "選定で対象外"
    if slot["result"] == "INTERRUPTED":
        return "処理中断で保留"
    if slot["result"] == "BUDGET":
        return "予算枠の不足で未生成"
    if slot["result"] == "DETAIL_NOT_DISTINCT":
        return "詳細が要約以下の長さ・要約の繰り返し"
    if slot["result"] == "DRAFT_LIMIT":
        return "確認待ちの上限に到達"
    if not slot.get("decision"):
        return "選定結果を確定できず"
    if "initial_check" not in slot["steps"]:
        return "原稿の生成・形式確認で保留"
    return "出典との照合・修正で保留"


def _results(run, collected, binding):
    """Validate the entire batch before staging, including failed and skipped slots."""
    pk = partition(run)
    now = run.clock.now().timestamp()
    # A closed trial has no further writers. Load its paginated ledger once, then
    # reject any orphan ticket, slot or candidate before committing a review.
    records = {r["sk"]: r for r in run.base.query(pk, "") if not r["sk"].startswith("INPUT#")}

    def read(sk):
        record = records.pop(sk, None)
        require(record and record["grant"] == run.permit.grant)
        require(now < record["expires_at"] <= min(collected["expires_at"], replay.DEADLINE))
        return record

    plan = read("PLAN")
    cost = read("COST")
    issue = str(run.day + timedelta(days=1))
    require("STOP" not in records and not cost["reserved"] and not cost.get("pending_drafts"))
    require(plan["snapshot"] == digest(encoded(collected)))
    require(plan["version"] == run.marker["revision"] and plan["run"] == run.marker["run_id"])
    events = plan["events"]
    n = len(events)
    require(n == len(set(events)) == len(plan["pins"]) <= bulletin_updates.DAILY_TARGET)
    require(plan["issues"] == [issue] * n and 0 <= cost["spent"] <= plan["limit"])
    previous = {e for r in run.marker.get("reviews", {}).values() for e in r["events"]}
    require(not previous.intersection(events))
    scopes = bulletin_updates.scopes(binding, replay.EDITION)
    reasons = Counter()
    for code, count in plan["filters"].items():
        require(code in FILTERS)
        require(type(count) is int and count >= 0)
        reasons[FILTERS[code]] += count
    eligible = n + plan["filters"].get("capacity", 0)
    total = sum(len(g["items"]) for g in collected["groups"].values())
    require(sum(reasons.values()) + n == total)
    until = min(cost["expires_at"], plan["expires_at"], run.permit.until // 1000)
    drafts = {}
    spent = selected = generated = 0
    for i, event in enumerate(events):
        slot = read(f"ITEM#{i:03d}")
        require(slot["state"] == "DONE" and slot["event"] == event and slot["issue"] == issue)
        require(not slot["reserved"] and slot["expires_at"] >= until)
        steps = slot["steps"]
        require("initial_select" in steps)
        for step, usage in steps.items():
            ticket = read(f"TRY#{i}#{step}")
            require(
                ticket["state"] == "SETTLED" and not ticket["reserved"] and ticket["usage"] == usage
            )
        require(slot["spent"] == sum(u["micros"] for u in steps.values()))
        spent += slot["spent"]
        # A check request means the generated article already passed structural validation.
        selected += bool(slot.get("decision"))
        generated += "initial_check" in steps
        if slot["result"] != "REVIEW_REQUIRED":
            reasons[_reason(slot)] += 1
            continue
        require(slot.get("decision") and {"initial_article", "initial_check"} <= steps.keys())
        candidate = read(f"CANDIDATE#{i:03d}")
        require(candidate["expires_at"] >= until and candidate["checksum"] == slot.get("candidate"))
        draft = replay._draft(candidate, slot, plan, scopes, i, issue, True)
        require(_same_version(collected, draft["bulletin"], event, candidate["body"]["evidence"]))
        retrospective.validate_draft(draft, issue)
        drafts[digest(encoded(draft))] = draft
    require(not records and spent == cost["spent"] and len(drafts) <= LIMIT)
    require(cost.get("passed", len(drafts)) == len(drafts))
    require(run.base.get(pk, "COST") == cost and not run.base.get(pk, "STOP"))
    require(
        len(drafts) <= generated <= selected <= n and sum(reasons.values()) + len(drafts) == total
    )
    stats = dict(
        eligible=eligible,
        evaluated=n,
        selected=selected,
        generated=generated,
        staged=len(drafts),
        reasons=[dict(label=k, count=v) for k, v in reasons.most_common() if v],
    )
    return drafts, stats, until


def stage(run, day: date):
    """No model calls on read. Never import a draft or decision from another run."""
    run.check()
    days = run.marker.get("reviews", {})
    require(
        day == run.day and str(day) in run.marker.get("collected_days", []) and str(day) not in days
    )
    collected = run.base.get("OWNER_PRODUCTS", _key(run, day))
    require(collected and collected["grant"] == run.permit.grant and collected["day"] == str(day))
    require(run.clock.now().timestamp() < collected["expires_at"] <= run.marker["expires_at"])
    binding = run.base.get("SETUP", "READY")
    require(binding["grant"] == run.permit.grant)
    drafts, stats, until = _results(run, collected, binding)
    require(len(encoded(drafts)) <= 320000)
    sidecar = dict(
        pk="OWNER_PRODUCTS",
        sk=_review_key(run, day),
        day=str(day),
        owner=run.marker["owner"],
        grant=run.permit.grant,
        expires_at=until,
        copies=drafts,
    )
    attempt = run.marker.get("review_attempts", {}).get(str(day))
    if attempt is not None:
        empty = run.base.get(sidecar["pk"], sidecar["sk"])
        require(empty and empty.get("restart") == attempt and empty["copies"] == {})
        require(empty["owner"] == sidecar["owner"] and empty["grant"] == sidecar["grant"])
        require(empty["day"] == str(day) and until <= empty["expires_at"])
        sidecar["revision"] = empty["revision"]
    entry = dict(
        events=[d["event"] for d in drafts.values()],
        order=list(drafts),
        decisions={k: dict(state="READY") for k in drafts},
        stats=stats,
        until=until,
    )
    if drafts:
        records, revision = retrospective.available(
            run.base, run.clock, dict(_row(run), retrospective=entry["decisions"]), sidecar
        )
        require(records.keys() == drafts.keys() and revision == binding["revision"])
    run.check()
    require(run.clock.now().timestamp() < until)
    run.base.commit(
        dict(run.marker, reviews={**days, str(day): entry}),
        sidecar,
        active_grant=run.permit.grant,
        setup_revision=binding["revision"],
    )
    return stats


def _load(run, day=None):
    day = day or run.day
    entry = run.marker.get("reviews", {}).get(str(day))
    if not entry or run.clock.now().timestamp() >= entry["until"]:
        return {}, None
    copy = run.base.get("OWNER_PRODUCTS", _review_key(run, day))
    require(copy and copy["day"] == str(day) and copy["expires_at"] == entry["until"])
    row = dict(_row(run), retrospective=entry["decisions"])
    records, revision = retrospective.available(run.base, run.clock, row, copy)
    run.check()
    return {k: records[k] for k in entry["order"] if k in records}, revision


def _id(run, key, day=None):
    return digest(encoded([run.marker["run_id"], str(day or run.day), key]))


def close_day(run, target):
    """Bind the next private edition to immutable approved copies, without copying text."""
    reviews = run.marker.get("reviews", {})
    entry = reviews.get(str(run.day))
    if not entry:
        return {}, None
    require("issued" not in entry and target == run.day + timedelta(days=1))
    records, revision = _load(run)
    issued = [
        key
        for key, rec in records.items()
        if rec["state"] == "APPROVED" and rec["issue"] == str(target)
    ]
    require(len(set(issued)) == len(issued) <= LIMIT)
    return {**reviews, str(run.day): dict(entry, issued=issued)}, revision


def _previous(run):
    for label, entry in sorted(run.marker.get("reviews", {}).items(), reverse=True):
        day = date.fromisoformat(label)
        if day >= run.day or not entry.get("issued"):
            continue
        records, revision = _load(run, day)
        issue = str(day + timedelta(days=1))
        for key in entry["issued"]:
            rec = records.get(key)
            if rec and rec.get("issue") == issue and rec["state"] in ("APPROVED", "HIDDEN"):
                yield day, key, rec, revision


def published(run):
    from pjt03.daily.desk import minute

    records = {}
    for day, key, rec, _ in _previous(run):
        if rec["state"] == "APPROVED":
            at = minute(day + timedelta(days=1), 7).isoformat()
            records[_id(run, key, day)] = dict(rec, state="PUBLISHED", at=at)
    run.check()
    return records


def batch(run):
    records, _ = _load(run)
    issue = str(run.day + timedelta(days=1))
    items = [
        dict(
            rec["item"],
            id=_id(run, key),
            state=rec["state"],
            issue=issue,
            manual=True,
            route="公式フィード",
        )
        for key, rec in records.items()
    ]
    for day, key, rec, _ in _previous(run):
        items.append(
            dict(
                rec["item"],
                id=_id(run, key, day),
                state="PUBLISHED" if rec["state"] == "APPROVED" else "HIDDEN",
                issue=rec["issue"],
                manual=True,
                route="公式フィード",
            )
        )
    run.check()
    return dict(version=run.marker["revision"], items=items)


def _withdraw(run, article_id):
    for day, key, rec, revision in _previous(run):
        if rec["state"] != "APPROVED" or _id(run, key, day) != article_id:
            continue
        reviews = run.marker["reviews"]
        entry = reviews[str(day)]
        decision = dict(
            entry["decisions"][key], state="HIDDEN", hidden_at=run.clock.now().isoformat()
        )
        updated = dict(entry, decisions={**entry["decisions"], key: decision})
        run.check()
        run.base.commit(
            dict(run.marker, reviews={**reviews, str(day): updated}),
            active_grant=run.permit.grant,
            setup_revision=revision,
        )
        return dict(ok=True)
    raise Hold("REVIEW_REQUIRED")


def decide(run, body):
    """Only reserve for the next virtual morning. No publish or advance path here."""
    require(set(body) == {"id", "action", "confirmed", "version"} and body["confirmed"] is True)
    require(type(body["version"]) is int and body["version"] == run.marker["revision"])
    if body["action"] == "withdraw":
        return _withdraw(run, body["id"])
    require(body["action"] in ("approve", "reject"))
    records, revision = _load(run)
    key = next((k for k in records if _id(run, k) == body["id"]), None)
    require(key and records[key]["state"] == "READY")
    entry = run.marker["reviews"][str(run.day)]
    decision = dict(
        state="APPROVED" if body["action"] == "approve" else "REJECTED",
        at=run.clock.now().isoformat(),
        issue=str(run.day + timedelta(days=1)),
    )
    updated = dict(entry, decisions={**entry["decisions"], key: decision})
    days = {**run.marker["reviews"], str(run.day): updated}
    run.check()
    require(run.clock.now().timestamp() < entry["until"])
    run.base.commit(
        dict(run.marker, reviews=days), active_grant=run.permit.grant, setup_revision=revision
    )
    return dict(ok=True)
