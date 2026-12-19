"""Fictional placeholders exercise X01 across independent Lambda invocations."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from moto import mock_aws
from test_operations import call as api_call
from test_operations import env as env

from pjt03.adapters.dynamo import Conflict, Store, create_fixture_table
from pjt03.adapters.dynamo import test_client as fixture_client
from pjt03.common.clock import JST, FixtureClock
from pjt03.common.config import LOCAL_ENDPOINT, Settings
from pjt03.operations import trial
from pjt03.reader.contract import ApiError, validate

FIRST = datetime(2027, 2, 8, 9, tzinfo=JST)


@pytest.fixture
def db():
    with mock_aws():
        client = fixture_client()
        store = Store(client, Settings("local", "dev", LOCAL_ENDPOINT))
        create_fixture_table(client, store.table)
        yield store


@pytest.fixture
def config():
    labels = ["left", "middle", "right"]
    return dict(
        day=FIRST.date().isoformat(),
        subjects=["p1", "p2"],
        course_only=True,
        questions=[
            dict(
                event=f"fiction-{i}",
                topic=key,
                summary=f"summary-{i}",
                explanation=f"explanation-{i}",
                challenge=dict(situation=f"situation-{i}", choices=labels, reasons=labels),
                solution=dict(choice=0, reason=1, rationale=f"rationale-{i}", conditions=labels),
            )
            for i, key in enumerate(
                ["practice", "K04", "K05", "K10"] + ["K04"] * 3 + ["K05"] * 3 + ["K10"] * 3
            )
        ],
        lookup=dict(
            target="Find second",
            items=[dict(entry_id="a", title="One"), dict(entry_id="b", title="Two")],
            correct="b",
        ),
    )


def submission(view, kind, **fields):
    return dict(
        kind=kind,
        presentation_id=view["presentation_id"],
        operation_id=view["operation_id"],
        **fields,
    )


def start(db, clock, config):
    with patch("secrets.SystemRandom.sample", return_value=["01", "06"]):
        trial.install(db, clock, config)


def test_allocation_time_and_disclosure(db, config):
    clock = FixtureClock(FIRST)
    start(db, clock, config)
    assert "p1" not in str(list(db.query("TRIAL", "")))
    assert trial.enrolled(db, "p1") and not trial.enrolled(db, "reader")
    with pytest.raises(ApiError):
        trial.step(db, clock, "reader")
    with pytest.raises(ApiError):
        trial.install(db, clock, config)
    with pytest.raises(ApiError):
        trial.results(db, clock)
    participants = {}
    for subject, order in (("p1", [1, 2, 3]), ("p2", [3, 2, 1])):

        def call(body=None, subject=subject):
            step = trial.step(db, clock, subject, body)
            validate("TrialStep", step)
            return step

        first = call(submission(call(), "consent", enrolled=True, agree=True))
        assert first["kind"] == "initial_survey"
        assert call() == first
        with pytest.raises(ApiError):
            call(submission(first, "continue"))
        other = trial.step(db, clock, "p1" if subject == "p2" else "p2")
        if "presentation_id" in other:
            with pytest.raises(ApiError):
                call(submission(other, "rate", ratings=[1, 1, 1]))
        rate = submission(first, "rate", ratings=[1, 2, None])
        view = call(rate)
        assert view == call(rate)
        with pytest.raises(ApiError):
            call(dict(rate, ratings=[1, 1, 1]))
        assert view["kind"] == "practice" and "solution" not in view
        view = call(submission(view, "select", choice=0, reason=0))
        for i in order:
            assert view["summary"] == f"summary-{i}"
            if i == 1:
                assert view["kind"] == "summary" and "challenge" not in view
            if i == 2:
                assert view["kind"] == "observe"
                assert "solution" not in view and "explanation" not in view
                assert view["challenge"] == config["questions"][i]["challenge"]
                with pytest.raises(ApiError):
                    call(submission(view, "select", choice=1, reason=0))
                view = call(submission(view, "continue"))
            if i == 3:
                assert view["kind"] == "decision" and "solution" not in view
                view = call(submission(view, "select", choice=0, reason=1))
            if i in (2, 3):
                assert view["kind"] == "example"
                assert view["solution"]["rationale"] == f"rationale-{i}"
            view = call(submission(view, "continue"))
        assert view == {"kind": "waiting"}
        participants[subject] = order
    clock.at = FIRST + timedelta(days=6)
    assert trial.step(db, clock, "p1") == {"kind": "waiting"}
    clock.at = FIRST + timedelta(days=7)
    for subject, order in participants.items():
        view = trial.step(db, clock, subject)
        for i in order:
            for j in range(3):
                assert view["kind"] == "delayed"
                assert view["summary"] == f"summary-{4 + 3 * (i - 1) + j}"
                assert "solution" not in view and "explanation" not in view
                body = (
                    submission(view, "skip")
                    if i == 3 and j == 2
                    else submission(view, "select", choice=0, reason=1)
                )
                view = trial.step(db, clock, subject, body)
        assert view["kind"] == "final_survey"
        view = trial.step(db, clock, subject, submission(view, "rate", ratings=[4, 3, 4]))
        assert view["kind"] == "lookup" and "correct" not in view
        wrong = submission(view, "lookup", entry_id="a")
        view = trial.step(db, clock, subject, wrong)
        assert view == trial.step(db, clock, subject, wrong)
        clock.at += timedelta(seconds=60, milliseconds=int(subject == "p1"))
        view = trial.step(db, clock, subject, submission(view, "lookup", entry_id="b"))
        assert view["kind"] == "reuse"
        assert trial.step(db, clock, subject, submission(view, "reuse", reuse=True)) == dict(
            kind="complete"
        )
    clock.at = FIRST + timedelta(days=8)
    with pytest.raises(ApiError):
        trial.step(db, clock, "p1")
    scores = trial.results(db, clock)
    assert scores["participants"] == 2 and scores["skipped"] == 2
    assert scores["scores"]["C"]["n"] == 4 and scores["scores"]["C"]["d"] == 6
    assert scores["found"]["rate"] == 0.5 and scores["reuse"]["rate"] == 1
    assert scores["intent"]["X"]["change"] == 3 and scores["intent"]["Z"]["n"] == 0
    assert "private" not in str(scores)
    trial.withdraw(db, clock, "p1")
    removed = db.get("TRIAL_PROGRESS", trial._id("p1"))
    assert removed["withdrawn"] and not {"answers", "number", "consented_at"} & removed.keys()
    final = trial.results(db, clock)
    assert final["participants"] == 1
    with pytest.raises(ApiError):
        trial.close(db, clock, scores["version"])
    assert trial.close(db, clock, final["version"])["closed"]
    assert trial.close(db, clock, final["version"])["closed"]
    assert "questions" not in db.get("TRIAL", "MATERIAL")
    assert all(
        "answers" not in row and "number" not in row for row in db.query("TRIAL_PROGRESS", "")
    )
    clock.at = FIRST + timedelta(days=15)
    assert trial.results(db, clock) == dict(final, closed=True)
    assert trial.enrolled(db, "p2")


def test_conflict_withdrawal_and_expiry(db, config):
    clock = FixtureClock(FIRST - timedelta(days=1))
    start(db, clock, config)
    with pytest.raises(ApiError):
        trial.step(db, clock, "p1")
    clock.at = FIRST
    prompt = trial.step(db, clock, "p1")
    first = trial.step(db, clock, "p1", submission(prompt, "consent", enrolled=True, agree=True))
    real = db.commit

    def after_write(*rows):
        real(*rows)
        raise Conflict

    with patch.object(db, "commit", side_effect=after_write):
        assert (
            trial.step(db, clock, "p1", submission(first, "rate", ratings=[1, 2, 3]))["kind"]
            == "practice"
        )
    trial.withdraw(db, clock, "p1")
    assert trial.enrolled(db, "p1")
    with pytest.raises(ApiError):
        trial.step(db, clock, "p1")
    clock.at = FIRST + timedelta(days=7)
    with pytest.raises(ApiError):
        trial.step(db, clock, "p2")


def test_config_rejected(db, config):
    clock = FixtureClock(FIRST)
    for malformed in [
        dict(config, subjects=["p1", "p1"]),
        dict(config, questions=config["questions"][:-1]),
        dict(config, day="2027-02-07"),
        dict(config, lookup=dict(config["lookup"], correct="c")),
    ]:
        with pytest.raises(ApiError):
            trial.install(db, clock, malformed)
    assert not list(db.query("TRIAL", ""))


def test_expiry_without_close(db, config):
    clock = FixtureClock(FIRST)
    start(db, clock, config)
    clock.at = FIRST + timedelta(days=15)
    with pytest.raises(ApiError):
        trial.results(db, clock)
    assert trial.enrolled(db, "p1")


def test_admin_verification_required(db, config):
    clock = FixtureClock(FIRST)
    for bad in (
        {k: v for k, v in config.items() if k != "course_only"},
        *(dict(config, course_only=v) for v in (False, None, 1, "true")),
    ):
        with pytest.raises(ApiError):
            trial.install(db, clock, bad)
    assert not list(db.query("TRIAL", ""))


def test_consent_forgery_replay_and_withdrawal(db, config):
    clock = FixtureClock(FIRST)
    start(db, clock, config)

    def call(subject, body=None):
        step = trial.step(db, clock, subject, body)
        validate("TrialStep", step)
        return step

    first = call("p1")
    other = call("p2")
    assert first["kind"] == "consent" and call("p1") == first
    ok = submission(first, "consent", enrolled=True, agree=True)
    for bad in (
        submission(first, "continue"),
        submission(first, "rate", ratings=[1, 2, 3]),
        submission(first, "consent"),
        submission(first, "consent", enrolled=True),
        submission(first, "consent", agree=True),
        submission(first, "consent", enrolled=False, agree=True),
        submission(first, "consent", enrolled=True, agree=False),
        submission(first, "consent", enrolled=False, agree=False),
        submission(first, "consent", enrolled=1, agree=True),
        submission(first, "consent", enrolled=True, agree="yes"),
        submission(other, "consent", enrolled=True, agree=True),
        dict(ok, presentation_id="forged"),
        dict(ok, operation_id="forged"),
    ):
        with pytest.raises(ApiError):
            trial.step(db, clock, "p1", bad)
    with pytest.raises(ApiError):
        trial.step(db, clock, "reader", ok)
    assert call("p1") == first
    survey = call("p1", ok)
    assert survey["kind"] == "initial_survey" and call("p1", ok) == survey
    with pytest.raises(ApiError):
        trial.step(db, clock, "p1", dict(ok, agree=False))
    assert call("p1", submission(survey, "rate", ratings=[1, 2, None]))["kind"] == "practice"
    with pytest.raises(ApiError):
        trial.step(db, clock, "p1", ok)
    for day in (1, 7):
        clock.at = FIRST + timedelta(days=day)
        assert call("p1") == {"kind": "missed"}
        with pytest.raises(ApiError):
            call("p1", ok)
    trial.withdraw(db, clock, "p1")
    assert trial.enrolled(db, "p1")
    for body in (None, ok):
        with pytest.raises(ApiError):
            trial.step(db, clock, "p1", body)


def test_final_reuse_rejects_free_text(db, config):
    clock = FixtureClock(FIRST)
    start(db, clock, config)
    trial.withdraw(db, clock, "p1")

    def call(body=None):
        step = trial.step(db, clock, "p2", body)
        validate("TrialStep", step)
        return step

    view = call()
    assert view["kind"] == "consent"
    view = call(submission(view, "consent", enrolled=True, agree=True))
    assert view["kind"] == "initial_survey"
    view = call(submission(view, "rate", ratings=[1, 2, None]))
    for _ in range(6):
        view = call(
            submission(view, "select", choice=0, reason=1)
            if view["kind"] in ("practice", "decision")
            else submission(view, "continue")
        )
    clock.at = FIRST + timedelta(days=7)
    view = call()
    for _ in range(9):
        view = call(submission(view, "select", choice=0, reason=1))
    assert view["kind"] == "final_survey"
    view = call(submission(view, "rate", ratings=[4, 3, 4]))
    assert view["kind"] == "lookup"
    view = call(submission(view, "lookup", entry_id="b"))
    assert view["kind"] == "reuse"
    with pytest.raises(ApiError):
        trial.step(db, clock, "p2", submission(view, "reuse", reuse=True, reason="private"))
    assert call(submission(view, "reuse", reuse=True)) == {"kind": "complete"}
    clock.at = FIRST + timedelta(days=8)
    scores = trial.results(db, clock)
    assert scores["participants"] == 1 and scores["reuse"]["rate"] == 1
    assert "private" not in str(scores)


def test_course_web_membership_and_withdrawal(env, config):
    store, clock = env
    sub = "00000000-0000-4000-8000-000000000001"
    with pytest.raises(ValueError):
        api_call(env, "admin/trial", dict(config=config))
    api_call(env, "admin/trial", dict(config=dict(config, subjects=[sub])))
    clock.at = FIRST
    for role in ["reader", "owner"]:
        with pytest.raises(ApiError):
            api_call(env, "v1/trial", user=role)
    first = api_call(env, "v1/trial", user=sub)
    assert first["kind"] == "consent"
    with pytest.raises(ApiError):
        api_call(env, "v1/news", user=sub)
    with pytest.raises(ApiError):
        api_call(env, "v1/trial/withdraw", dict(subject="other"), user=sub)
    assert api_call(env, "v1/trial/withdraw", {}, user=sub) == dict(withdrawn=True)
    for route in ("v1/trial", "v1/news"):
        with pytest.raises(ApiError):
            api_call(env, route, user=sub)
    assert not list(store.query("STATS", ""))


def test_only_aggregate_reader_days(env):
    store, clock = env
    clock.at = FIRST.replace(day=19)
    store.commit(
        dict(pk="STATS", sk="2027-02-16#one", views=2),
        dict(pk="STATS", sk="2027-02-16#two", views=3),
        dict(pk="STATS", sk="2027-02-18#LIST", lists=1),
        dict(pk="STATS", sk="2027-02-15#other", views=1),
    )
    assert api_call(env, "admin/desk")["metrics"]["web_days"] == {
        "2027-02-16": 5,
        "2027-02-17": None,
        "2027-02-18": 0,
    }
