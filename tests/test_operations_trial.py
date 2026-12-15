"""Fictional placeholders exercise X01 across independent Lambda invocations."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from moto import mock_aws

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

        first = call()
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
        assert trial.step(
            db, clock, subject, submission(view, "reuse", reuse=True, reason="private")
        ) == dict(kind="complete")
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
    first = trial.step(db, clock, "p1")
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
