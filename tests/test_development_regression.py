"""No network calls, news text or actual model results in these examples."""

import json
from copy import deepcopy

import pytest

from pjt03.common.config import digest, encoded
from pjt03.evaluation.__main__ import main
from pjt03.evaluation.regression import cap_report, inventory, separation_check


def case(i, group="paper"):
    row = dict(event=f"demo-{i}", group=group, day="2026-12-04", input_sha256=digest(encoded(i)))
    if group == "product":
        return dict(row, source="gcprss", ref=f"gcp/2026-12-04/{i}")
    return dict(row, source="arxiv", ref=f"2612.{i:05d}v1", primary="cs.IR", includes_cl=False)


def attempt(i, result="pass"):
    return dict(
        event=f"demo-{i}",
        input_sha256=case(i)["input_sha256"],
        draft_sha256=digest(encoded(["draft", i])),
        result=result,
        visible=100,
        thinking=3996,
        micro_usd=44000,
    )


def pair():
    rows = [case(i) for i in range(4)] + [case(4, "weak"), case(5, "product")]
    a = [attempt(0, "output_limit"), attempt(1), attempt(2)]
    b = [
        attempt(0),
        attempt(1, "judge_hold"),
        dict(attempt(3, "unknown"), visible=None, thinking=None, micro_usd=None),
    ]

    def arm(cap, attempts):
        return dict(cap=cap, settings_sha256="a" * 64, attempts=attempts)

    return dict(
        mode="synthetic",
        availability={f"demo-{i}": "ready" for i in range(4)},
        manifest=inventory(dict(cases=rows, excluded=[])),
        before=arm(4096, a),
        after=arm(8192, b),
    )


def test_fixed_private_inventory(tmp_path, capsys):
    src = tmp_path / "in.json"
    dst = tmp_path / "out.json"
    rows = [case(0), case(1, "weak"), case(2, "product")]
    src.write_bytes(encoded(dict(cases=rows, excluded=[case(3)])))
    assert main(["regression", str(src), str(dst)]) == 0
    result = json.loads(dst.read_bytes())
    assert dst.stat().st_mode & 0o077 == 0
    assert result == inventory(dict(cases=rows[::-1], excluded=[case(3)]))
    assert result["shortfall"] == {"paper": 19, "weak": 9, "product": 19}
    assert main(["regression", str(src), str(dst)]) == 1
    src.write_bytes(encoded(pair()))
    assert main(["caps", str(src), str(tmp_path / "paired.json")]) == 0
    assert "demo-0" not in str(capsys.readouterr())


@pytest.mark.parametrize(
    "change",
    [
        {"day": "2026-12-13"},
        {"day": "2026-11-30"},
        {"primary": "cs.CL"},
        {"includes_cl": True},
        {"includes_cl": 0},
        {"ref": "2612.00001v2"},
        {"group": "product"},
        {"input_sha256": "forged"},
        {"abstract": "not allowed"},
    ],
)
def test_scope(change):
    with pytest.raises(ValueError):
        inventory(dict(cases=[case(0) | change], excluded=[]))


@pytest.mark.parametrize("key", ["event", "ref", "input_sha256"])
def test_alias_or_reused_input(key):
    other = case(1)
    other[key] = case(0)[key]
    for rows, blocked in [([case(0), other], []), ([case(0)], [other])]:
        with pytest.raises(ValueError):
            inventory(dict(cases=rows, excluded=blocked))


def test_capacity_and_missing_cases():
    rows = [case(i) for i in range(21)]
    with pytest.raises(ValueError):
        inventory(dict(cases=rows, excluded=[]))
    data = pair()
    data["before"]["attempts"] = []
    report = cap_report(data)
    assert report["paired"] == 0
    assert report["after"]["paired"]["completed"]["rate"] is None
    assert report["before"]["overall"]["completed"]["rate"] is None


def test_common_denominator_and_costs():
    report = cap_report(pair())
    assert report["paired"] == 2 and report["newly_completed"] == 1
    assert report["lost_passes"] == report["gained_passes"] == 1
    assert report["after"]["reached"]["rate"] == 0.75
    assert report["before"]["paired"]["completed"]["rate"] == 0.5
    assert report["after"]["paired"]["completed"]["rate"] == 1
    assert report["after"]["overall"]["outcomes"]["unknown"] == 1
    assert report["after"]["overall"]["settled"] == 2
    assert report["after"]["overall"]["settled_micro_usd"] == 88000
    assert report["after"]["overall"]["completed"]["rate"] == 2 / 3
    assert "demo-" not in str(report)


@pytest.mark.parametrize(
    "change",
    [
        {"input_sha256": "0" * 64},
        {"draft_sha256": "0" * 64},
        {"event": "demo-4"},
        {"event": "demo-5"},
        {"result": "unknown"},
        {"result": "timeout"},
        {"visible": False},
        {"micro_usd": -1},
        {"thinking": 8200},
    ],
)
def test_invalid_pair(change):
    data = pair()
    data["after"]["attempts"][0].update(change)
    with pytest.raises(ValueError):
        cap_report(data)


def test_tampering_duplicates_and_setting_drift():
    for i in range(4):
        data = pair()
        arm = data["after"]
        if i == 0:
            arm["attempts"].append(deepcopy(arm["attempts"][0]))
        elif i == 1:
            arm["settings_sha256"] = "b" * 64
        elif i == 2:
            arm["cap"] = 4096
        else:
            data["manifest"]["shortfall"]["paper"] = 0
        with pytest.raises(ValueError):
            cap_report(data)


@pytest.mark.parametrize("side", ["before", "after"])
def test_unknown_never_changes_verdict_or_completion(side):
    data = pair()
    data["before"]["attempts"][0] = attempt(0)
    data[side]["attempts"][0].update(result="unknown", visible=None, thinking=None, micro_usd=None)
    report = cap_report(data)
    assert report["paired"] == 1 and report["unresolved_pairs"] == 1
    assert report["unmatched"] == 2
    assert report["lost_passes"] == 1 and report["gained_passes"] == 0
    assert report["newly_completed"] == report["no_longer_completed"] == 0
    assert report["paper_target"] == 20 and report["shortfall"]["paper"] == 16
    assert report["provisional_groups"] and not report["full_coverage"]


def test_no_overlap_with_later_uses():
    data = dict(manifest=pair()["manifest"], records=[])
    with pytest.raises(ValueError):
        separation_check(data)
    row = {k: case(6)[k] for k in ("event", "source", "ref", "input_sha256")}
    data["records"] = [row]
    assert separation_check(data)["checked"] == 1
    for change in [
        dict(event="demo-1"),
        dict(ref="2612.00001v2"),
        dict(ref="2612.00001"),
        dict(input_sha256=case(4)["input_sha256"]),
        dict(ref="unrecognized"),
    ]:
        data["records"] = [row | change]
        with pytest.raises(ValueError):
            separation_check(data)


def test_full_paper_set_and_third_cap():
    data = pair()
    data["manifest"] = inventory(dict(cases=[case(i) for i in range(20)], excluded=[]))
    data["availability"] = {f"demo-{i}": "ready" for i in range(20)}
    for arm in ("before", "after"):
        data[arm]["attempts"] = [attempt(i) for i in range(20)]
    data["after"]["cap"] = 12288
    report = cap_report(data)
    assert report["full_coverage"] and report["paired"] == 20
    assert report["shortfall"]["product"] == 20


def test_reported_limit_may_precede_cap_and_equality_does_not_imply_it():
    data = pair()
    data["before"]["attempts"][0]["thinking"] -= 3
    counts = cap_report(data)["before"]["overall"]["outcomes"]
    assert counts["output_limit"] == 1 and counts["pass"] == 2


def test_inventory_is_not_eligibility():
    data = pair()
    del data["availability"]["demo-3"]
    with pytest.raises(ValueError):
        cap_report(data)
    data["availability"]["demo-3"] = "policy"
    with pytest.raises(ValueError):
        cap_report(data)
    data["after"]["attempts"].pop()
    report = cap_report(data)
    assert report["eligible"] == dict(n=3, d=4, rate=0.75)
    assert report["unavailable"] == {"policy": 1}
    assert report["after"]["eligible_untried"] == 1
    assert report["before"]["eligible_untried"] == 0
