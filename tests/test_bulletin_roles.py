"""Keep selection, evidence, prompts and auditing identical between arms."""

import json
from dataclasses import asdict

from test_bulletin_policy import EDITION, example, reply

from pjt03.run_control.costs import HELIUM, ROUTES
from scripts.bulletin_accuracy import compare
from scripts.bulletin_roles import ARMS, request_plan
from scripts.compare_bulletins import _trial


def test_budget_and_roles():
    plan = request_plan(control=False)
    checks = request_plan(control=True)
    assert set(checks) == {"current_check", "swapped_check", "control_audit"}
    assert len(plan) == 13
    assert plan["select"][0] == ROUTES["select"]
    for prefix in ("", "repair_"):
        assert plan[f"current_{prefix}article"][0] == HELIUM
        assert plan[f"swapped_{prefix}article"][0] == ROUTES["check"]
        assert plan[f"current_{prefix}check"][0] == ROUTES["check"]
        assert plan[f"swapped_{prefix}check"][0] == HELIUM
    assert all(plan[k] == v for k, v in checks.items() if k.endswith("check"))
    assert all(route == ROUTES["select"] for k, (route, _) in plan.items() if k.endswith("audit"))
    assert 12 * sum(r.micros(*lim) for p in (plan, checks) for r, lim in p.values()) == 14981544


def test_same_policy_without_response_sharing():
    sel, draft = example()
    calls = {}

    def send(label, request):
        assert label not in calls
        calls[label] = request
        data = json.loads(request[1])
        if label.endswith("article"):
            return dict(basis=[dict(ref=1, quote=sel.event.lead.facts[1])], draft=asdict(draft))
        if label.endswith("check"):
            return reply(data)
        assert set(data) == {"source", "sentences"}
        return dict(
            verdicts=[dict(sentence=s["sentence"], label="supported") for s in data["sentences"]]
        )

    result = compare(sel, "test", (), EDITION, send, _trial, compare_roles=True)
    assert set(result) == set(ARMS)
    for step in ("article", "check", "initial_audit"):
        assert calls["current_" + step] == calls["swapped_" + step]
    assert result["current"]["final"] == result["swapped"]["final"] == "REVIEW_REQUIRED"
    assert draft.title not in str(result)


def test_role_metrics_separate_billing_audit_and_missing_drafts():
    import pytest

    from scripts.bulletin_metrics import _truth
    from scripts.bulletin_role_metrics import summarize

    def meter(micros):
        return dict(inputs=1000, visible=900, thinking=100, micros=micros)

    rows = [
        dict(slot=i, status="ok", steps={"select": meter(600)}, result="EXCLUDED")
        for i in range(12)
    ]
    for i, (wrong, change) in enumerate(_truth()):
        ok = dict(reason="REVIEW_REQUIRED")
        fail = dict(reason="CONTRADICTION", field=change[0], sentence=change[1]) if wrong else ok
        rows.append(
            dict(
                slot=12 + i,
                status="ok",
                steps={
                    "current_check": meter(12000),
                    "swapped_check": meter(9000),
                    "control_audit": meter(600),
                },
                result=dict(current=fail, swapped=ok, audit={"invalid": True}),
            )
        )

    def passed(label):
        return dict(
            initial="REVIEW_REQUIRED",
            final="REVIEW_REQUIRED",
            last={"flags": [["summary", label]]} if label else None,
        )

    rows[0]["result"] = dict(current=passed("supported"), swapped=passed("unsupported"))
    rows[2]["result"] = dict(
        current={**passed(None), "final": "UNSAFE_TEXT"},
        swapped={**passed("unsupported"), "final": "OUTPUT_LIMIT"},
    )
    rows[2]["steps"]["swapped_check"] = dict(inputs=1000, visible=192, thinking=8000, micros=62940)
    rows[0]["steps"].update(
        current_article=meter(9000), swapped_article=meter(12000), current_initial_audit=meter(600)
    )
    rows[1]["result"] = dict(current=passed(None), swapped=passed("supported"))
    report = summarize(rows)
    assert report["costs"]["stages"]["current"]["article"]["calls"] == 1
    assert report["costs"]["stages"]["swapped"]["article"]["thinking"] == 100
    assert report["costs"]["stages"]["swapped"]["check"]["thinking_at_limit"] == 8000
    assert report["swapped"]["limit_audits"]["issues"] == {"unsupported": 1}
    assert report["current"]["unaudited_pass"] == 1
    assert report["swapped"]["flagged_pass"] == 1
    assert report["swapped"]["controls"]["miss"] == 6
    assert report["current"]["controls"]["detected"] == 6
    assert report["gained"] == report["lost"] == 1
    assert report["paired"]["current"]["n"] == 1
    assert report["costs"]["estimates"] == dict(
        current={"openai": 7200, "google": 9000}, swapped={"openai": 19200, "google": 62940}
    )
    assert sum(report["costs"]["total"].values()) == 7200 + 21000 + 600 + 12 * 21600 + 62940
    with pytest.raises(ValueError, match="incomplete"):
        summarize(rows[:-1])
    rows[0]["steps"]["select"]["micros"] += 1
    with pytest.raises(ValueError, match="billing"):
        summarize(rows)


def test_promote_only_with_grounded_gain_and_reliable_controls():
    from scripts.bulletin_role_metrics import qualify

    trial = dict(
        current=dict(controls=dict(detected=6, accepted=5), clean_pass=6, flagged_pass=1),
        swapped=dict(
            controls=dict(detected=6, accepted=5), clean_pass=7, flagged_pass=1, unaudited_pass=0
        ),
        audit_controls=dict(detected=6, accepted=5),
        paired=dict(current=dict(n=7, clean=5), swapped=dict(n=7, clean=5)),
        costs=dict(estimates=dict(current=dict(google=600), swapped=dict(openai=700))),
    )
    assert qualify(trial)["eligible"]
    for group, key, value in [
        (trial["swapped"], "unaudited_pass", 1),
        (trial["swapped"], "flagged_pass", 2),
        (trial["audit_controls"], "detected", 5),
        (trial["swapped"]["controls"], "accepted", 4),
        (trial["costs"]["estimates"]["swapped"], "openai", 701),
        (trial["paired"]["swapped"], "clean", 4),
    ]:
        before = group[key]
        group[key] = value
        assert not qualify(trial)["eligible"]
        group[key] = before


def test_prior_replay_reprices_only_daily_stages():
    from pjt03.common.config import digest, encoded
    from scripts.bulletin_role_metrics import replay
    from scripts.editorial_controls import controls

    pins = [str(i) for i in range(12)]
    for _, _, sel, draft in controls():
        lead = sel.event.lead
        pins.append(
            digest(
                encoded(
                    [
                        lead.title,
                        list(lead.facts),
                        lead.announcement.product,
                        sel.primary,
                        sel.topic,
                        sel.reason,
                        asdict(draft),
                    ]
                )
            )
        )
    rows = [dict(slot=i, steps={}) for i in range(24)]
    draft_meter = dict(inputs=1000, visible=500, thinking=500, micros=9000)
    rows[0]["steps"] = dict(
        basis_article=draft_meter,
        basis_repair_article=draft_meter,
        base_article=draft_meter,
        basis_initial_audit={},
    )
    record = dict(kind="bulletin-fidelity-20261223", pins=pins, rows=rows)
    record["sha256"] = digest(encoded(record))
    assert replay(record) == dict(current=dict(google=18000), swapped=dict(openai=24000))
