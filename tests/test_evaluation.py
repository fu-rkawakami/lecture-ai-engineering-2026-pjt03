import json
from hashlib import sha256
from pathlib import Path

import pytest

from pjt03.common.clock import CANDIDATE_END, OBSERVE_AFTER, millis
from pjt03.evaluation import OBSERVATION, OPERATION
from pjt03.evaluation.__main__ import main
from pjt03.evaluation.demo import labeled, observation, records, selection
from pjt03.evaluation.metrics import (
    accuracy,
    artificial,
    engagement,
    operations,
    recommendation,
    trial,
    work,
)
from pjt03.evaluation.sampling import comparison, sample_order, split


def test_day_boundaries_and_no_display():
    d = observation()
    d["observe"][0]["published_at"] = millis(OBSERVE_AFTER)
    with pytest.raises(ValueError):
        comparison(d)
    d["observe"][0]["published_at"] += 1
    groups = comparison(d)
    assert groups["groups"][0]["day"] == OBSERVATION[0]
    assert "example.invalid" not in json.dumps(groups)
    assert [g["mode"] for g in groups["groups"]] == [
        "manual",
        "tool",
        "tool",
        "manual",
        "manual",
        "tool",
    ]
    d["observe"].reverse()
    assert comparison(d) == groups
    d["closed"] = False
    with pytest.raises(ValueError):
        comparison(d)


def test_used_gap_zero_and_overlap():
    d = observation()
    d["development"] = [d["observe"][0]]
    d["observe"][3]["seen"] = True
    d["complete_days"].remove(OBSERVATION[2])
    d["observe"][12]["event"] = d["observe"][15]["event"]
    d["observe"][9:12] = []
    result = comparison(d)
    assert [result["skipped"][k] for k in OBSERVATION[:4]] == ["used", "used", "incomplete", "zero"]
    assert result["skipped"][OBSERVATION[5]] == "overlap"
    assert len(result["groups"]) == 6
    d["observe"] = []
    assert comparison(d)["median_candidates"] == 0
    assert comparison(d)["missing"] == 6


def test_deterministic_order_and_no_skipping():
    d = selection()
    order = sample_order(d)
    d["candidates"].reverse()
    assert order == sample_order(d)
    assert [r["id"] for r in order["rows"]] == sorted(
        sha256(("PJT03|" + r["canonical_url"]).encode()).hexdigest() for r in d["candidates"]
    )
    data = labeled(order)
    fixed = split(data)
    assert [len(fixed[k]) for k in ("final", "tune")] == [40, 20]
    assert not {r["id"] for r in fixed["final"]} & {r["id"] for r in fixed["tune"]}
    del data["labels"][order["rows"][0]["id"]]
    with pytest.raises(KeyError):
        split(data)
    order["rows"].reverse()
    with pytest.raises(ValueError):
        split(data)


def test_transitive_alias_development_and_comparison():
    d = selection()
    rows = d["candidates"]
    rows[0]["official"] = rows[1]["canonical_url"]
    rows[2]["event"] = rows[1]["event"]
    rows[3]["primary"] = False
    rows[3]["event"] = rows[4]["event"]
    rows[5]["event"] = observation()["observe"][0]["event"]
    d["development"] = [rows[2]]
    result = sample_order(d)
    assert result["exclusions"]["overlap"] == 4
    assert result["exclusions"]["duplicate"] == 1
    assert rows[4]["canonical_url"] in {r["canonical_url"] for r in result["rows"]}
    rows[0]["model_used"] = True
    with pytest.raises(ValueError):
        sample_order(d)


def test_shortage_and_one_extension():
    d = selection()
    last = d["candidates"].pop()
    prior = split(labeled(sample_order(d)))
    assert prior["state"] == "extend" and prior["final"] == []
    last["published_at"] = last["fetched_at"] = millis(CANDIDATE_END)
    d["candidates"].append(last)
    with pytest.raises(ValueError):
        sample_order(d)
    d["extended"] = True
    data = dict(labeled(sample_order(d)), prior=prior)
    assert split(data)["state"] == "fixed"
    d["candidates"].pop()
    result = split(dict(labeled(sample_order(d)), prior=prior))
    assert result["missing"]["tune"]["other"] == 1
    assert len(result["tune"]) == 19
    d["candidates"].pop()
    with pytest.raises(ValueError):
        split(dict(labeled(sample_order(d)), prior=prior))


def test_scoring_and_missing():
    d = records()["accuracy"]
    score = accuracy(d)
    assert score["false_accept"]["ai"]["n"] == score["false_accept"]["other"]["n"] == 5
    assert score["approved_errors"]["rate"] is None
    assert score["detected"]["rate"] == 1
    d["results"].popitem()
    assert accuracy(d)["targets"] is None
    d["first_run_at"] = 9
    with pytest.raises(ValueError):
        accuracy(d)
    cases = records()["artificial"]
    assert artificial(cases)["detected"]["rate"] == 0.8
    assert artificial(cases[:-1])["target"] is None


def test_operations_unsettled_failure_and_missing():
    d = records()["operations"]
    r = operations(d)
    assert r["success"]["n"] == 13 and r["success"]["d"] == 14
    assert r["delivered"]["n"] == 12 and r["delivered"]["d"] == 13
    assert r["costs"]["per_day"] == 70000
    assert r["costs"]["per_article"] == r["costs"]["per_delivery"] == 980000 / 12
    d["charges"][0]["actual_micro_usd"] = None
    assert operations(d)["costs"]["target"] is None
    assert operations(d)["costs"]["pending_micro_usd"] == 100000
    d.update(days={}, charges=[])
    assert operations(d)["delivered"]["rate"] is None and operations(d)["success_target"] is None


@pytest.mark.parametrize("delta, met", [(-1, True), (0, True), (1, False)])
def test_daily_api_cost_goal_uses_exact_period_total(delta, met):
    data = records()["operations"]
    # A single expensive day may be offset by a cheaper day. Exclude infrastructure.
    data["infrastructure_micro_usd"] = 1_000_000
    for charge in data["charges"]:
        charge.update(actual_micro_usd=2_000_000, reserved_micro_usd=3_000_000)
    data["charges"][0]["actual_micro_usd"] += 500_000 + delta
    data["charges"][1]["actual_micro_usd"] -= 500_000
    costs = operations(data)["costs"]
    assert costs["actual_micro_usd"] == 28_000_000 + delta
    assert costs["total_micro_usd"] == 29_000_000 + delta
    assert costs["per_day"] == (28_000_000 + delta) / 14
    assert costs["target"] is met


def test_daily_api_cost_goal_requires_complete_days_and_ledger():
    data = records()["operations"]
    data["ledger_complete"] = False
    assert operations(data)["costs"]["target"] is None
    data["ledger_complete"] = True
    del data["days"][OPERATION[-1]]
    data["charges"] = [c for c in data["charges"] if c["delivery_day"] in data["days"]]
    assert operations(data)["costs"]["target"] is None


def test_work_and_post_timing():
    data = records()["work"]
    assert work(data)["target"] is False
    data["measurements"][OBSERVATION[0]]["active_s"] = None
    assert work(data)["target"] is None
    data.update(
        timing_locked=True, judge_version="test", post={d: [1, 0] for d in data["measurements"]}
    )
    assert work(data)["days"][0]["outside"]["rate"] == 1 / 3
    data["measurements"].popitem()
    with pytest.raises(ValueError):
        work(data)


def test_trial_missed_vs_declined():
    d = records()["trial"]
    d["participants"]["01"]["delayed"]["Z"] = [None, [], [0, 1]]
    r = trial(d)
    assert r["missing"] == 1 and r["skipped"] == 18
    assert r["C_minus_B"]["n"] == 5 and r["B_minus_A"]["n"] == 6
    assert r["scores"]["C"]["d"] == 17
    d["participants"] = {}
    assert trial(d)["C_minus_B"]["mean_pp"] is None
    d["questions"][1]["event"] = d["questions"][0]["event"]
    with pytest.raises(ValueError):
        trial(d)


def test_web_days_distinguish_unobserved_from_zero_and_seven_day_cutoff():
    days = {"2027-02-16": None}
    assert engagement(dict(web_days=days))["viewed"]["rate"] is None
    days.update({"2027-02-17": 0, "2027-02-18": 2})
    assert engagement(dict(web_days=days)) == dict(
        days_recorded=2, views=2, viewed=dict(n=1, d=2, rate=0.5)
    )
    with pytest.raises(ValueError):
        engagement(dict(days=days, volunteers=1))
    with pytest.raises(ValueError):
        engagement(dict(web_days={"2027-02-15": 1}))
    row = dict(
        id="1",
        topic="K04",
        published_at=OPERATION[0] + "T07:00:00+09:00",
        checked_at=OPERATION[7] + "T07:00:00+09:00",
        result="none",
    )
    assert recommendation([row, dict(row, id="2", result="withdrawn")])["coverage"]["d"] == 1
    row["checked_at"] = OPERATION[8] + "T07:00:00+09:00"
    with pytest.raises(ValueError):
        recommendation([row])


def test_cli_files_and_redaction(tmp_path, capsys):
    src = tmp_path / "in.json"
    dst = tmp_path / "out.json"
    src.write_text(json.dumps(records()))
    assert main(["report", src, dst]) == 0
    assert dst.stat().st_mode & 0o777 == 0o600
    assert json.loads(dst.read_text())["mode"] == "synthetic"
    assert main(["report", src, dst]) == 1
    assert main(["report", src, Path(__file__).with_suffix(".json")]) == 1
    src.write_text('{"mode":"measurement","mode":"do-not-print"}')
    assert main(["report", src, tmp_path / "new.json"]) == 1
    assert "do-not-print" not in capsys.readouterr().err
    assert main(["demo"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["mode"] == "synthetic"
    assert "example.invalid" not in out


def test_preexisting_and_late_development_cannot_disappear_or_overlap():
    d = selection()
    d["development"] = [observation()["observe"][0]]
    with pytest.raises(ValueError):
        sample_order(d)
    o = observation()
    o["development"] = [d["candidates"][0]]
    d.update(compare=comparison(o), development=[])
    with pytest.raises(ValueError):
        sample_order(d)


def test_all_labels_and_early_stop_produce_same_selection():
    d = selection()
    d["candidates"] += [
        dict(
            d["candidates"][0],
            event=f"demo-test-{i}",
            canonical_url=f"https://example.invalid/item{i}",
        )
        for i in range(60, 150)
    ]
    order = sample_order(d)
    data = labeled(order)
    full = split(data)
    last = max(r["id"] for key in ("final", "tune") for r in full[key])
    data["labels"] = {k: v for k, v in data["labels"].items() if k <= last}
    assert len(data["labels"]) < len(order["rows"])
    assert split(data) == full
