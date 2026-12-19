"""X01. One frozen trial per deployment; only the trial API may serve a step."""

import json
import secrets
from datetime import date, datetime, time, timedelta

from pjt03.adapters.dynamo import Conflict
from pjt03.common.clock import JST, millis
from pjt03.common.config import digest, encoded
from pjt03.evaluation import require, text
from pjt03.evaluation.metrics import ALLOCATION, TOPICS, trial
from pjt03.reader.contract import ApiError, validate

CONFIG = "TRIAL"
PROGRESS = "TRIAL_PROGRESS"
UNKNOWN = "UNAVAILABLE"
# Consent, survey, practice, A, B and C with an identical example after each. Then 9 cases and 3 closing steps.
FIRST_STEPS = 8
TOTAL_STEPS = FIRST_STEPS + 9 + 3


def _id(subject):
    validate("Id", subject, request=True)
    return "SUB#" + digest(encoded(["trial", subject]))


def enrolled(store, subject):
    # The marker remains after withdrawal or expiry. Never fall back to reader access.
    return bool(store.get(CONFIG, _id(subject)))


def install(store, clock, config):
    """Admin only. Freeze the material, cohort and allocation atomically."""
    try:
        require(config.keys() == {"day", "subjects", "questions", "lookup", "course_only"})
        require(config["course_only"] is True)
        start = date.fromisoformat(config["day"])
        require(start.isoformat() == config["day"] and start >= clock.now().astimezone(JST).date())
        subjects = config["subjects"]
        require(type(subjects) is list and 1 <= len(subjects) <= 6)
        ids = [_id(subject) for subject in subjects]
        require(len(set(ids)) == len(ids))
        questions = config["questions"]
        require(type(questions) is list and len(questions) == 13)
        for row in questions:
            require(
                row.keys() == {"event", "topic", "summary", "explanation", "challenge", "solution"}
            )
            text(row["summary"])
            text(row["explanation"])
            validate("Challenge", row["challenge"], request=True)
            validate("Solution", row["solution"], request=True)
        trial(dict(questions=_keys(questions), participants={}))
        lookup = config["lookup"]
        require(lookup.keys() == {"target", "items", "correct"})
        text(lookup["target"])
        validate("LookupItems", lookup["items"], request=True)
        entries = {r["entry_id"] for r in lookup["items"]}
        require(lookup["correct"] in entries and len(entries) == len(lookup["items"]) >= 2)
        material = dict(day=start.isoformat(), questions=questions, lookup=lookup, course_only=True)
        require(len(encoded(material)) <= 240_000)
        version = digest(encoded(material))
        expires = int(datetime.combine(start + timedelta(days=15), time.min, JST).timestamp())
    except ValueError, AttributeError, KeyError, TypeError, OverflowError:
        raise ApiError(400, "INVALID_INPUT") from None
    numbers = secrets.SystemRandom().sample(list(ALLOCATION), len(ids))
    records = [dict(pk=CONFIG, sk="INSTALLED", installed=True)]
    for key, number in zip(ids, numbers, strict=True):
        records.append(dict(pk=CONFIG, sk=key, member=True))
        records.append(
            dict(
                pk=PROGRESS,
                sk=key,
                number=number,
                version=version,
                position=0,
                answers={},
                expires_at=expires,
            )
        )
    try:
        store.commit(
            dict(pk=CONFIG, sk="MATERIAL", version=version, expires_at=expires, **material),
            *records,
        )
    except Conflict:
        raise ApiError(409, "STALE_PRESENTATION") from None
    return dict(version=version, registered=len(ids))


def withdraw(store, clock, subject):
    key = _id(subject)
    row = store.get(PROGRESS, key)
    if not row or row.get("closed") or millis(clock.now()) >= row["expires_at"] * 1000:
        raise ApiError(404, UNKNOWN)
    if not row.get("withdrawn"):
        store.commit(
            dict(
                pk=PROGRESS,
                sk=key,
                revision=row["revision"],
                withdrawn=True,
                expires_at=row["expires_at"],
            )
        )
    return dict(withdrawn=True)


def _keys(questions):
    return [
        dict(
            event=q["event"],
            topic=q["topic"],
            key=[q["solution"]["choice"], q["solution"]["reason"]],
        )
        for q in questions
    ]


def _plan(number):
    plan = [("consent", None), ("initial_survey", None), ("practice", 0)]
    delayed = []
    for condition, topic in ALLOCATION[number].split():
        offset = list(TOPICS).index(topic)
        for kind in {"A": ["summary"], "B": ["observe", "example"], "C": ["decision", "example"]}[
            condition
        ]:
            plan.append((kind, 1 + offset))
        delayed.extend(("delayed", 4 + 3 * offset + j) for j in range(3))
    return plan + delayed + [("final_survey", None), ("lookup", None), ("reuse", None)]


def _present(material, row, day):
    pos = row["position"]
    plan = _plan(row["number"])
    if pos == len(plan):
        return dict(kind="complete")
    if pos >= FIRST_STEPS and day != 7:
        return dict(kind="waiting")
    if pos < FIRST_STEPS and day != 0:
        raise ApiError(404, UNKNOWN)
    kind, index = plan[pos]
    view = dict(kind=kind, presentation_id=row["presentation"], operation_id=row["operation"])
    if index is not None:
        q = material["questions"][index]
        view["summary"] = q["summary"]
        if kind != "summary":
            view["challenge"] = q["challenge"]
        if kind == "example":
            view.update(explanation=q["explanation"], solution=q["solution"])
    if kind == "lookup":
        view.update(target=material["lookup"]["target"], items=material["lookup"]["items"])
    validate("TrialStep", view)
    return view


def _accept(material, row, day, body, now):
    view = _present(material, row, day)
    if any(body[k] != view.get(k) for k in ("presentation_id", "operation_id")):
        raise ApiError(409, "STALE_PRESENTATION")
    kind, index = _plan(row["number"])[row["position"]]
    action = body["kind"]
    record = dict(shown=row["shown"], answered=now)
    if kind == "consent" and action == "consent":
        # Closed TrialResponse schema requires both affirmations to be true.
        row["consented_at"] = now
    elif kind in ("summary", "observe", "example") and action == "continue":
        pass
    elif kind in ("practice", "decision", "delayed") and action == "select":
        record["answer"] = [body["choice"], body["reason"]]
    elif kind == "delayed" and action == "skip":
        record["answer"] = []
    elif kind in ("initial_survey", "final_survey") and action == "rate":
        record["ratings"] = body["ratings"]
    elif kind == "lookup" and action in ("lookup", "skip"):
        if action == "lookup":
            if body["entry_id"] not in {i["entry_id"] for i in view["items"]}:
                raise ApiError(400, "INVALID_INPUT")
            if body["entry_id"] != material["lookup"]["correct"]:
                row["operation"] = secrets.token_hex(16)
                return
            record["lookup_s"] = (max(now - row["shown"], 0) + 999) // 1000
    elif kind == "reuse" and action == "reuse":
        record.update(reuse=body["reuse"])
    else:
        raise ApiError(400, "INVALID_INPUT")
    if kind != "consent":
        row["answers"][kind if index is None else f"{kind}_{index}"] = record
    row["position"] += 1
    del row["presentation"]


def step(store, clock, subject, submission=None):
    """Submit once or resume. The first delayed item gets no token until day seven."""
    key = _id(subject)
    if submission is not None:
        validate("TrialResponse", submission, request=True)
    for _ in range(3):
        now = clock.now().astimezone(JST)
        material = store.get(CONFIG, "MATERIAL")
        row = store.get(PROGRESS, key)
        if (
            not material
            or material.get("closed")
            or material.get("course_only") is not True
            or not row
            or row.get("withdrawn")
            or row.get("version") != material["version"]
            or (row["position"] > 0 and "consented_at" not in row)
        ):
            raise ApiError(404, UNKNOWN)
        day = (now.date() - date.fromisoformat(material["day"])).days
        if not 0 <= day <= 7:
            raise ApiError(404, UNKNOWN)
        if day and 0 < row["position"] < FIRST_STEPS:
            # Day one was incomplete. Let a returning participant withdraw, never resume.
            if submission is not None:
                raise ApiError(409, "STALE_PRESENTATION")
            return dict(kind="missed")
        changed = False
        if submission is not None:
            fingerprint = digest(encoded(submission))
            if row.get("last") != fingerprint:
                if "presentation" not in row:
                    raise ApiError(409, "STALE_PRESENTATION")
                _accept(material, row, day, submission, millis(now))
                row["last"] = fingerprint
                changed = True
        if (
            "presentation" not in row
            and (row["position"] < FIRST_STEPS or day == 7)
            and row["position"] < TOTAL_STEPS
        ):
            row.update(
                presentation=secrets.token_hex(16),
                operation=secrets.token_hex(16),
                shown=millis(now),
            )
            changed = True
        response = _present(material, row, day)
        if changed:
            try:
                store.commit(row)
            except Conflict:
                continue
        return response
    raise ApiError(409, "STALE_PRESENTATION")


def _participant(answers):
    delayed = {
        topic: [answers.get(f"delayed_{4 + 3 * i + j}", {}).get("answer") for j in range(3)]
        for i, topic in enumerate(TOPICS)
    }
    intent = {}
    if "final_survey" in answers:
        for i, topic in enumerate(TOPICS):
            pair = [answers[k]["ratings"][i] for k in ("initial_survey", "final_survey")]
            if None not in pair:
                intent[topic] = pair
    return dict(
        delayed=delayed,
        intent=intent,
        lookup_s=answers.get("lookup", {}).get("lookup_s"),
        reuse=answers.get("reuse", {}).get("reuse"),
    )


def _snapshot(store, clock):
    m = store.get(CONFIG, "MATERIAL")
    now = clock.now().astimezone(JST)
    if not m:
        raise ApiError(404, UNKNOWN)
    if m.get("closed"):
        return m, [], json.loads(m["aggregate"])
    if int(now.timestamp()) >= m["expires_at"]:
        raise ApiError(404, UNKNOWN)
    if (now.date() - date.fromisoformat(m["day"])).days < 8:
        raise ApiError(409, "STALE_PRESENTATION")
    participants = {}
    rows = list(store.query(PROGRESS, "SUB#"))
    for r in rows:
        if (
            m.get("course_only") is True
            and r.get("version") == m["version"]
            and not r.get("withdrawn")
            and "consented_at" in r
            and r.get("answers")
        ):
            participants[r["number"]] = _participant(r["answers"])
    aggregate = trial(dict(questions=_keys(m["questions"]), participants=participants))
    # An intervening withdrawal invalidates an administrator's previous preview.
    aggregate["version"] = digest(encoded([m["version"], [(r["sk"], r["revision"]) for r in rows]]))
    return m, rows, aggregate


def results(store, clock):
    """Only aggregate after the final JST date. Never return raw answers or identifiers."""
    m, _, aggregate = _snapshot(store, clock)
    return dict(aggregate, closed=m.get("closed", False))


def close(store, clock, version):
    """Replace all responses and teaching material with a previously reviewed aggregate."""
    m, rows, aggregate = _snapshot(store, clock)
    if aggregate["version"] != version:
        raise ApiError(409, "STALE_PRESENTATION")
    if not m.get("closed"):
        try:
            store.commit(
                dict(
                    pk=CONFIG,
                    sk="MATERIAL",
                    revision=m["revision"],
                    closed=True,
                    aggregate=encoded(aggregate).decode(),
                ),
                *(
                    dict(
                        pk=PROGRESS,
                        sk=r["sk"],
                        revision=r["revision"],
                        closed=True,
                        expires_at=r["expires_at"],
                    )
                    for r in rows
                ),
            )
        except Conflict:
            raise ApiError(409, "STALE_PRESENTATION") from None
    return dict(version=version, closed=True)
