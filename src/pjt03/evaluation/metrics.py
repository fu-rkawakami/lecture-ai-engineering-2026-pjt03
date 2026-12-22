"""Aggregate private operator records without returning raw responses or articles."""

from collections import Counter
from datetime import datetime, time, timedelta
from statistics import mean, median

from pjt03.common.clock import JST
from pjt03.evaluation import OPERATION, WEB_DAYS, flag, integer, ratio, require, text, unseal
from pjt03.evaluation.sampling import QUOTAS

# Evaluation only. Request admission uses the independent reservation ledger.
DAILY_API_TARGET_MICRO_USD = 2_000_000
INDEXED_THROUGH = 8
LAST_LECTURE = 13

ALLOCATION = {
    "01": "AX BY CZ",
    "02": "AY CX BZ",
    "03": "BX AZ CY",
    "04": "BZ CX AY",
    "05": "CY AZ BX",
    "06": "CZ BY AX",
}
TOPICS = {"X": "K04", "Y": "K05", "Z": "K10"}


def trial(data):
    """Only delayed questions enter the score. None = missing, [] = declined."""
    rows = data["participants"]
    require(rows.keys() <= ALLOCATION.keys())
    keys = data["questions"]
    require(len(keys) == 13 and len({text(q["event"]) for q in keys}) == 13)

    def answer(pair):
        require(type(pair) is list and len(pair) == 2 and all(integer(x) < 3 for x in pair))

    for q in keys:
        answer(q["key"])
    require(text(keys[0]["topic"]) not in TOPICS.values())
    tests = {}
    for i, (topic, code) in enumerate(TOPICS.items()):
        tests[topic] = keys[4 + 3 * i : 7 + 3 * i]
        require(keys[i + 1]["topic"] == code and all(q["topic"] == code for q in tests[topic]))
    topic_hits = Counter()
    topic_shown = Counter()
    hits = Counter()
    shown = Counter()
    complete = []
    intent = {k: [] for k in TOPICS}
    found = reuse = skipped = lookup_total = reuse_total = 0
    for number, row in rows.items():
        scores = {}
        answers = row["delayed"]
        require(answers.keys() == TOPICS.keys())
        for condition, topic in ALLOCATION[number].split():
            pairs = answers[topic]
            require(len(pairs) == 3)
            score = 0
            for pair, question in zip(pairs, tests[topic], strict=True):
                if pair is None:
                    continue
                shown[condition] += 1
                topic_shown[topic] += 1
                if pair == []:
                    skipped += 1
                    continue
                answer(pair)
                if pair == question["key"]:
                    hits[condition] += 1
                    topic_hits[topic] += 1
                    score += 1
            if None not in pairs:
                scores[condition] = score
        complete.append(scores)
        if row.get("lookup_s") is not None:
            lookup_total += 1
            found += integer(row["lookup_s"]) <= 60
        if row.get("reuse") is not None:
            reuse_total += 1
            reuse += flag(row["reuse"])
        for key, values in row.get("intent", {}).items():
            require(key in TOPICS and len(values) == 2 and all(integer(x, 1) <= 5 for x in values))
            intent[key].append(values[1] - values[0])

    def diff(a, b):
        points = [r[a] - r[b] for r in complete if a in r and b in r]
        return dict(
            n=len(points),
            mean_pp=mean(points) * 100 / 3 if points else None,
            higher=sum(x > 0 for x in points),
            tied=points.count(0),
            lower=sum(x < 0 for x in points),
        )

    return dict(
        participants=len(rows),
        absent=6 - len(rows),
        skipped=skipped,
        missing=9 * len(rows) - sum(shown.values()),
        scores={k: ratio(hits[k], shown[k]) for k in "ABC"},
        C_minus_B=diff("C", "B"),
        B_minus_A=diff("B", "A"),
        by_topic={k: ratio(topic_hits[k], topic_shown[k]) for k in TOPICS},
        found=ratio(found, lookup_total),
        reuse=ratio(reuse, reuse_total),
        intent={k: dict(n=len(v), change=mean(v) if v else None) for k, v in intent.items()},
    )


def accuracy(data):
    fixed = unseal(data["split"], "split")
    require(fixed["state"] == "fixed")
    text(data["settings_version"])
    require(integer(data["settings_fixed_at"]) <= integer(data["first_run_at"]))
    judgments = data["results"]
    require(judgments.keys() <= {x["id"] for x in fixed["final"]})
    counts = Counter()
    questions = Counter()
    for rec in fixed["final"]:
        label = rec["label"]
        kind = label["class"]
        counts[kind] += 1
        result = judgments.get(rec["id"])
        if rec["id"] not in judgments:
            counts["missing_" + kind] += 1
            continue
        require(result["version_id"] == rec["version_id"])
        prediction = result["primary"]  # null is an explicit rejection, 0 means no decision.
        if prediction is not None:
            require(integer(prediction) <= 13)
        if prediction == 0:
            counts["undecided"] += 1
        if kind != "related":
            counts["false_" + kind] += prediction not in (0, None)
            counts["undecided_out"] += prediction == 0
            continue
        counts["match"] += prediction in label["lectures"]
        correct = result["draft_correct"]
        if correct is None:
            counts["generation_failed"] += 1
        elif flag(correct):
            counts["accurate"] += 1
            counts["false_hold"] += flag(result["held"])
        else:
            counts["errors"] += 1
            counts["reversals"] += flag(result["reversed"])
            counts["detected"] += flag(result["held"]) and flag(result["same_error"])
        if result["approved_correct"] is not None:
            counts["approved"] += 1
            counts["remaining_errors"] += not flag(result["approved_correct"])
        q = result["question"]
        require(q in ("as_is", "revise", "reject", "unavailable"))
        questions["reject" if q == "unavailable" else q] += 1
    n = counts["related"]
    false = counts["false_ai"] + counts["false_other"]
    full = not any(fixed["missing"]["final"].values()) and len(judgments) == 40
    return dict(
        n={k: counts[k] for k in QUOTAS["final"]},
        missing=len(fixed["final"]) - len(judgments),
        undecided=counts["undecided"],
        lecture=ratio(counts["match"], n),
        false_accept={k: ratio(counts["false_" + k], counts[k]) for k in ("ai", "other")},
        false_accept_total=ratio(false, counts["ai"] + counts["other"]),
        first=ratio(counts["accurate"], n),
        generation_failed=counts["generation_failed"],
        reversed=counts["reversals"],
        detected=ratio(counts["detected"], counts["errors"]),
        false_hold=ratio(counts["false_hold"], counts["accurate"]),
        unapproved=n - counts["approved"],
        approved_errors=ratio(counts["remaining_errors"], counts["approved"]),
        questions={k: ratio(questions[k], n) for k in ("as_is", "revise", "reject")},
        complete=full,
        targets=dict(
            approved=(counts["remaining_errors"] == 0) if counts["approved"] else None,
            lecture=counts["match"] >= 24,
            false_accept=false + counts["undecided_out"] <= 1,
            first=counts["accurate"] >= 29 and counts["reversals"] == 0,
            questions=questions["as_is"] >= 24,
        )
        if full
        else None,
    )


def _verdicts(rows, field):
    counts = Counter()
    for r in rows:
        bad = flag(r["has_error"])
        held = flag(r[field])
        counts["errors"] += bad
        counts["detected"] += bad and held
        counts["false"] += not bad and held
    n = counts["errors"]
    detected = counts["detected"]
    false = counts["false"]
    return dict(
        agreement=ratio(len(rows) - n + detected - false, len(rows)),
        detected=ratio(detected, n),
        missed=n - detected,
        false_hold=ratio(false, len(rows) - n),
        target=(detected >= 9 and false <= 1) if len(rows) == 20 else None,
    )


def artificial(rows):
    require(len(rows) <= 20 and len({text(r["id"]) for r in rows}) == len(rows))
    errors = Counter()
    for row in rows:
        bad = flag(row["has_error"])
        if bad:
            require(row["type"] in ("number", "unit", "actor", "comparison", "cause"))
            errors[row["type"]] += 1
    require(len(rows) - errors.total() <= 10 and all(n <= 2 for n in errors.values()))
    result = _verdicts(rows, "held")
    # Keep the existing N02 target tied to automatic holds. An alert alone is
    # neither a machine hold nor proof of a correct human decision.
    stages = {"judge_held", "review_prompt", "operator_held"}
    if any(stages.intersection(r) for r in rows):
        require(all(stages <= r.keys() for r in rows))
        for row in rows:
            require(not flag(row["judge_held"]) or row["held"])
            require(not flag(row["review_prompt"]) or not row["held"])
        result["judge"] = _verdicts(rows, "judge_held")
        result["operator"] = _verdicts(rows, "operator_held")
        result["prompts"] = sum(r["review_prompt"] for r in rows)
        result["caught_after_prompt"] = sum(
            r["review_prompt"] and r["has_error"] and r["operator_held"] for r in rows
        )
        result["new_false_holds"] = sum(
            not r["has_error"] and not r["held"] and r["operator_held"] for r in rows
        )
        result["automatic_by_error"] = {
            kind: ratio(sum(r["held"] for r in rows if r["has_error"] and r["type"] == kind), n)
            for kind, n in errors.items()
        }
    return result


def operations(data):
    days = data["days"]
    require(days.keys() <= set(OPERATION))
    missing_counts = []
    web_only = flag(data["web_only"])
    successes = eligible = deliveries = published = duplicates = errors = reviewed = 0
    causes = Counter()
    internal = charged_days = 0
    for date, item in days.items():
        if item["completed_at"] is None:
            timely = False
        else:
            at = datetime.fromisoformat(text(item["completed_at"]))
            require(at.utcoffset() is not None)
            local = at.astimezone(JST)
            timely = local.date().isoformat() == date and time(7) <= local.time() <= time(7, 15)
        count = integer(item["published"])
        require(count <= 3 and count <= integer(item["candidates"]))
        posted = flag(item["notified"])
        notification_ok = posted == (bool(count) and not web_only)
        # Older local exports only establish a DB write, never HTTP availability.
        web_ok = not web_only or (flag(item.get("web_confirmed", False)) and timely)
        charged_days += bool(count) and (web_ok if web_only else posted)
        if not flag(item.get("candidate_count_known", True)):
            missing_counts.append(date)
        due = item["candidates"] > 0
        eligible += due
        delivered = bool(count) and timely and web_ok and notification_ok
        deliveries += delivered
        published += count
        if item.get("errors") is not None:
            require(integer(item["errors"]) <= count)
            errors += item["errors"]
            reviewed += count
        repeat = flag(item["duplicate"])
        duplicates += repeat
        failures = item["failures"]
        require(type(failures) is list and set(failures) <= {"internal", "external", "unknown"})
        if timely and web_ok and not repeat and notification_ok and not failures:
            successes += 1
        else:
            codes = set(failures) or {"unknown"}
            internal += "internal" in codes
            causes[
                "unknown"
                if "unknown" in codes
                else ("both" if len(codes) == 2 else next(iter(codes)))
            ] += 1
    # Costs attach to release date even if reserved the night before.
    charges = data["charges"]
    require(len({text(r["id"]) for r in charges}) == len(charges))
    pending = actual = unknown = 0
    for charge in charges:
        require(charge["delivery_day"] in days)
        reserved = integer(charge["reserved_micro_usd"])
        if charge["actual_micro_usd"] is None:
            pending += reserved
            unknown += 1
        else:
            actual += integer(charge["actual_micro_usd"])
    complete = len(days) == len(OPERATION)
    known = flag(data["ledger_complete"]) and complete and not unknown
    infrastructure = data.get("infrastructure_micro_usd")
    if infrastructure is not None:
        integer(infrastructure)
    return dict(
        missing_days=sorted(set(OPERATION) - days.keys()),
        success=ratio(successes, 14),
        success_target=(successes >= 13 and not duplicates) if complete else None,
        delivered=ratio(deliveries, eligible) if not missing_counts else ratio(0, 0),
        unknown_candidate_days=sorted(missing_counts),
        failures=dict(causes),
        internal_days=internal,
        release_days=ratio(charged_days, 14),
        duplicates=duplicates,
        published=published,
        published_errors=ratio(errors, reviewed),
        unreviewed=published - reviewed,
        costs=dict(
            infrastructure_micro_usd=infrastructure,
            total_micro_usd=actual + infrastructure
            if infrastructure is not None and known
            else None,
            actual_micro_usd=actual,
            pending_micro_usd=pending,
            pending_calls=unknown,
            per_day=actual / len(OPERATION) if known else None,
            per_delivery=actual / charged_days if known and charged_days else None,
            per_article=actual / published if known and published else None,
            target=actual <= DAILY_API_TARGET_MICRO_USD * len(OPERATION) if known else None,
        ),
    )


def work(data):
    groups = unseal(data["compare"], "compare")["groups"]
    measurements = data["measurements"]
    require(measurements.keys() <= {g["day"] for g in groups})
    output = []
    pairs = {}
    for g in groups:
        day = g["day"]
        if day not in measurements:
            continue
        result = measurements[day]
        chosen = integer(result["selected"])
        require(chosen <= min(3, g["count"]))
        selection = integer(result["selection_s"])
        active = result["active_s"]
        if active is not None:
            require(integer(active, 1) >= selection)
        record = dict(
            day=day,
            mode=g["mode"],
            pair=g["pair"],
            selected=chosen,
            count=g["count"],
            selection_s=selection,
            per_candidate_s=selection / g["count"],
            active_s=active,
            wait_s=integer(result["wait_s"]),
        )
        output.append(record)
        if chosen == 3 and active is not None and flag(result["same_policy"]):
            pairs.setdefault(g["pair"], {})[g["mode"]] = active
    totals = [v for v in pairs.values() if len(v) == 2]
    manual = median(v["manual"] for v in totals) if totals else None
    tool = median(v["tool"] for v in totals) if totals else None
    if "post" in data:
        require(len(groups) == len(measurements) == 6 and flag(data["timing_locked"]))
        text(data["judge_version"])
        require(data["post"].keys() == measurements.keys())
        for r in output:
            out, unknown = data["post"][r["day"]]
            require(integer(out) + integer(unknown) <= r["count"])
            r.update(outside=ratio(out, r["count"]), unknown=unknown)
    return dict(
        days=output,
        complete_pairs=len(totals),
        manual_s=manual,
        tool_s=tool,
        target=(2 * tool <= manual and tool <= 900) if len(totals) == 3 else None,
    )


def engagement(data):
    """D04: reader detail requests by JST date. Missing observation is not zero."""
    require(data.keys() == {"web_days"})
    days = data["web_days"]
    require(days.keys() <= set(WEB_DAYS))
    views = [integer(v) for v in days.values() if v is not None]
    return dict(
        days_recorded=len(views),
        viewed=ratio(sum(v > 0 for v in views), len(views)),
        views=sum(views) if views else None,
    )


def recommendation(rows):
    """D03: one hypothetical mistake per released exercise; never include a later retry."""
    require(len({text(r["id"]) for r in rows}) == len(rows))
    valid = Counter()
    hits = Counter()
    reasons = Counter()
    for r in rows:
        topic = r["topic"]
        require(topic in {f"K{i:02}" for i in range(1, 16)})
        at = datetime.fromisoformat(text(r["published_at"]))
        require(at.utcoffset() is not None)
        day = at.astimezone(JST).date().isoformat()
        require(day in OPERATION)
        if day in OPERATION[7:]:
            reasons["after_window"] += 1
            continue
        require(datetime.fromisoformat(text(r["checked_at"])) == at + timedelta(days=7))
        result = r["result"]
        require(result in ("hit", "withdrawn", "none", "same_event", "unapproved"))
        reasons[result] += 1
        if result != "withdrawn":
            valid[topic] += 1
            hits[topic] += result == "hit"
    return dict(
        coverage=ratio(hits.total(), valid.total()),
        counts=dict(reasons),
        topics={k: ratio(hits[k], v) for k, v in valid.items()},
    )


def lecture_match(data):
    """Paired F02 accuracy. Keep unindexed lectures and negatives visible."""
    require(type(data) is dict and data.keys() == {"reference", "rows"})
    require(data["reference"] in ("human", "assisted"))
    require(type(data["rows"]) is list and data["rows"])
    seen = set()
    counts = {key: Counter() for key in ("indexed", "unindexed", "unrelated")}
    for row in data["rows"]:
        require(type(row) is dict and row.keys() == {"event", "expected", "before", "after"})
        key = text(row["event"])
        require(key not in seen)
        seen.add(key)
        for field in ("expected", "before", "after"):
            # 0 = explicitly unrelated, null = no prediction (always a miss).
            if row[field] is None and field != "expected":
                continue
            require(integer(row[field]) <= LAST_LECTURE)
        expected = row["expected"]
        if expected == 0:
            group = counts["unrelated"]
        else:
            group = counts["indexed" if expected <= INDEXED_THROUGH else "unindexed"]
        before, after = (int(row[k] == expected) for k in ("before", "after"))
        paired = row["before"] is not None and row["after"] is not None
        group.update(
            dict(
                n=1,
                missing_before=int(row["before"] is None),
                missing_after=int(row["after"] is None),
                pairs=int(paired),
                paired_before=before * paired,
                paired_after=after * paired,
                before=before,
                after=after,
                gained=int(after and not before),
                lost=int(before and not after),
            )
        )
    return dict(
        reference=data["reference"],
        groups={
            name: dict(
                before=ratio(c["before"], c["n"]),
                after=ratio(c["after"], c["n"]),
                gained=c["gained"],
                lost=c["lost"],
                missing_before=c["missing_before"],
                missing_after=c["missing_after"],
                paired_before=ratio(c["paired_before"], c["pairs"]),
                paired_after=ratio(c["paired_after"], c["pairs"]),
            )
            for name, c in counts.items()
        },
    )


def lecture_sets(data):
    """Score one primary against preassigned alternatives and audit displayed notes separately."""
    require(
        type(data) is dict
        and data.keys() == {"reference", "labels_fixed_at", "first_run_at", "rows"}
    )
    require(data["reference"] in ("human", "assisted"))
    require(integer(data["labels_fixed_at"]) < integer(data["first_run_at"]))
    rows = data["rows"]
    require(type(rows) is list and rows)
    seen = set()
    in_scope = hits = false = undecided = undecided_out = 0
    shown = judged = valid = 0
    for row in rows:
        require(
            type(row) is dict
            and row.keys() == {"event", "accepted", "primary", "related", "related_valid"}
        )
        event = text(row["event"])
        require(event not in seen)
        seen.add(event)
        accepted, primary, related = row["accepted"], row["primary"], row["related"]
        require(type(accepted) is list and type(related) is list and len(related) <= 1)
        require(all(integer(n, 1) <= LAST_LECTURE for n in (*accepted, *related)))
        require(len(set(accepted)) == len(accepted))
        # Use the formal accuracy conventions, including for an unknown negative.
        if primary is not None:
            require(integer(primary) <= LAST_LECTURE)
        undecided += primary == 0
        if accepted:
            in_scope += 1
            hits += primary in accepted
        else:
            false += primary not in (None, 0)
            undecided_out += primary == 0

        judgment = row["related_valid"]
        if related:
            require(primary not in (None, 0) and primary not in related)
            shown += 1
            if judgment is not None:
                judged += 1
                valid += flag(judgment)
        else:
            require(judgment is None)

    return dict(
        reference=data["reference"],
        primary_hit=ratio(hits, in_scope),
        false_accept=ratio(false, len(rows) - in_scope),
        undecided=undecided,
        undecided_out=undecided_out,
        related_shown=ratio(shown, len(rows)),
        related_judged=ratio(judged, shown),
        related_precision=ratio(valid, judged),
        related_unjudged=shown - judged,
    )
