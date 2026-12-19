"""Exercise all six X01 allocations with private material and simulated answers, offline."""

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path

from moto import mock_aws

from pjt03.adapters.dynamo import Store, create_fixture_table, test_client
from pjt03.common.clock import JST, FixtureClock
from pjt03.common.config import LOCAL_ENDPOINT, Settings
from pjt03.editorial.selection import ROOT
from pjt03.evaluation import require
from pjt03.operations import trial
from pjt03.reader.contract import validate


def verify(material):
    require(material.keys() == {"questions", "lookup"})
    first = datetime(2027, 2, 8, 9, tzinfo=JST)
    clock = FixtureClock(first)
    subjects = [f"synthetic{i}" for i in range(6)]
    questions = {q["summary"]: q for q in material["questions"]}
    require(len(questions) == 13)
    with mock_aws():
        store = Store(test_client(), Settings("local", "dev", LOCAL_ENDPOINT))
        create_fixture_table(store.client, store.table)
        trial.install(
            store,
            clock,
            dict(day=first.date().isoformat(), subjects=subjects, course_only=True, **material),
        )
        for day, count in ((0, 8), (7, 12)):
            clock.at = first + timedelta(days=day)
            for subject in subjects:
                step = trial.step(store, clock, subject)
                kinds = []
                for _ in range(count):
                    require(step == trial.step(store, clock, subject))
                    validate("TrialStep", step)
                    kind = step["kind"]
                    kinds.append(kind)
                    if kind != "example":
                        require("solution" not in step and "explanation" not in step)
                    if kind == "consent":
                        response = dict(kind="consent", enrolled=True, agree=True)
                    elif kind in ("initial_survey", "final_survey"):
                        response = dict(kind="rate", ratings=[None] * 3)
                    elif kind == "reuse":
                        response = dict(kind="reuse", reuse=None)
                    elif kind == "lookup":
                        require("correct" not in step)
                        response = dict(kind="lookup", entry_id=material["lookup"]["correct"])
                    else:
                        q = questions[step["summary"]]
                        if kind != "summary":
                            require(step["challenge"] == q["challenge"])
                        if kind == "example":
                            require(step["solution"] == q["solution"])
                            require(step["explanation"] == q["explanation"])
                        if kind in ("practice", "decision", "delayed"):
                            sol = q["solution"]
                            response = dict(
                                kind="select", choice=sol["choice"], reason=sol["reason"]
                            )
                        else:
                            response = dict(kind="continue")
                    response.update(
                        presentation_id=step["presentation_id"], operation_id=step["operation_id"]
                    )
                    validate("TrialResponse", response, request=True)
                    step = trial.step(store, clock, subject, response)
                    require(step == trial.step(store, clock, subject, response))
                if day == 0:
                    require(kinds.count("practice") == kinds.count("summary") == 1)
                    for mode in ("observe", "decision"):
                        require(
                            kinds.count(mode) == 1 and kinds[kinds.index(mode) + 1] == "example"
                        )
                    require(step == {"kind": "waiting"})
                else:
                    require(kinds[:9] == ["delayed"] * 9 and step == {"kind": "complete"})
            if day == 0:
                clock.at = first + timedelta(days=6)
                for subject in subjects:
                    require(trial.step(store, clock, subject) == {"kind": "waiting"})
        clock.at = first + timedelta(days=8)
        results = trial.results(store, clock)
        require(results["participants"] == 6 and results["missing"] == 0)
        require(all(results["scores"][group] == dict(n=18, d=18, rate=1) for group in "ABC"))
        require(trial.close(store, clock, results["version"])["closed"])
        require("questions" not in store.get("TRIAL", "MATERIAL"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("material", type=Path)
    args = parser.parse_args()
    try:
        path = args.material.resolve(strict=True)
        require(
            not path.is_relative_to(ROOT) and path.is_file() and path.stat().st_size <= 1_000_000
        )
        verify(json.loads(path.read_bytes()))
    except Exception:
        raise SystemExit("TRIAL_DRY_RUN_FAILED") from None
    print("X01 OK: simulated responses only, 6 allocations, 54 delayed answers, material removed")
