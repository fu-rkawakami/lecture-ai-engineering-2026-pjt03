"""Compare operator API responses from fictional ledgers with the generated client's contract."""

from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker
from test_early_operations import isolated as isolated
from test_operations import call, start
from test_operations import env as env

from pjt03.daily.desk import minute
from pjt03.operations import manual, shared_run
from pjt03.operations.candidate_view import progress
from pjt03.operations.insights import _DISCOVERY_STOPS
from pjt03.reader.contract import ApiError, Validator

SPEC = Path(__file__).resolve().parents[1] / "contracts/admin-openapi.yaml"


@pytest.fixture(scope="module")
def contract():
    doc = yaml.safe_load(SPEC.read_text())
    assert doc["openapi"].startswith("3.1.")
    assert doc["servers"] == [{"url": "/api/admin"}]
    op = doc["paths"]["/desk"]["get"]
    assert op["security"] == [{"Operator": []}]
    assert {"401", "403", "409"} <= op["responses"].keys()
    for schema in doc["components"]["schemas"].values():
        Draft202012Validator.check_schema(schema)
    response = op["responses"]["200"]["content"]["application/json"]["schema"]
    return Validator({**doc, **response}, format_checker=FormatChecker())


def test_desk_initial_and_active(env, contract):
    desk = call(env, "admin/desk")
    contract.validate(desk)
    assert "insights" not in desk
    with pytest.raises(ApiError) as exc:
        call(env, "admin/desk", user="reader")
    assert exc.value.status == 403
    start(env)
    desk = call(env, "admin/desk")
    contract.validate(desk)
    assert len(desk["insights"]["days"]) == 7
    del desk["insights"]["days"][0]["published"]
    assert not contract.is_valid(desk)


@pytest.mark.parametrize("shared", [False, True])
def test_manual_days_do_not_warn_before_start(isolated, shared, contract):
    _, clock = isolated
    clock.at += timedelta(days=8)
    contract.validate(call(isolated, "admin/desk"))
    (shared_run if shared else manual).start(*isolated, "owner")
    desk = call(isolated, "admin/desk")
    contract.validate(desk)
    if not shared:
        assert "insights" not in desk
        return
    assert [d["day"] for d in desk["insights"]["days"]] == [str(manual.START)]
    del desk["manual_now"]
    assert not contract.is_valid(desk)
    run = manual.current(*isolated, "owner")
    shared_run.move(run, minute(manual.START, 16))
    desk = call(isolated, "admin/desk")
    contract.validate(desk)
    days = desk["insights"]["days"]
    assert [d["day"] for d in days] == [str(manual.START), str(manual.START + timedelta(days=1))]
    assert all(d["published"] is None and d["monitor"] is None for d in days)


def test_all_initial_stop_categories_reach_desk(env, contract):
    store, _ = env
    start(env)
    day = call(env, "admin/desk")["insights"]["days"][-1]["day"]
    items = [
        dict(verified=False, reason=reason)
        for reason in (
            "PERMISSION_DENIED",
            "REVIEW_OVERLAP",
            "AUTO_LIMIT",
            "AUTO_AMBIGUOUS",
            "AUTO_UNMATCHED",
            "AUTO_DUPLICATE",
            "UNKNOWN",
        )
    ]
    lead = dict(verified=False, reason="EVIDENCE_REQUIRED", routes=["hf_hub"])
    items += [
        lead,
        dict(lead, routes=["durability"]),
        dict(lead, routes=["web_search"], publisher_hint="example"),
        dict(lead, first_seen=True, publisher_hint="example"),
        dict(lead, first_seen=True, title="apple/demo", url="https://huggingface.co/apple/demo"),
        dict(lead, first_seen=True),
    ]
    rows = [
        dict(event_id=reason, reason=reason)
        for reason in (
            "DRAFT_LIMIT",
            "SELECT_OUTPUT_LIMIT",
            "INPUT_TOO_LARGE",
            "ARTICLE_OUTPUT_LIMIT",
            "CHECK_OUTPUT_LIMIT",
            "OTHER",
        )
    ]
    rows += [dict(event_id="judge", check_origin="judge"), dict(event_id="out", status="EXCLUDED")]
    view = dict(day=day, items=items, total=len(items) + 1)
    snapshot = progress(dict(view=view), rows, set(), {"stale"}, {"excluded"})
    # Every event in the current loop has an outcome row. Exercise the no-row
    # fallback separately as a stored count, without inventing a selection result.
    assert len(snapshot["reasons"]) == 24
    reasons = {**snapshot["reasons"], "選定に進まず": 1}
    assert len(reasons) == len(_DISCOVERY_STOPS) == 25
    assert set(reasons) == set(_DISCOVERY_STOPS)
    schema = contract.schema["components"]["schemas"]["DiscoveryStops"]
    assert reasons.keys() == schema["properties"].keys()
    grant = store.get("SETUP", "READY")["grant"]
    store.commit(
        dict(
            pk="NIGHT",
            sk=day,
            grant=grant,
            state="DONE",
            discovery_progress=dict(snapshot, reasons={**reasons, "private": 1}),
        )
    )
    desk = call(env, "admin/desk")
    contract.validate(desk)
    stops = desk["insights"]["days"][-1]["discovery_stops"]
    assert stops == reasons
    stops["選定の入力上限"] = 0
    assert not contract.is_valid(desk)
    stops["選定の入力上限"] = 1
    stops["private"] = 1
    assert not contract.is_valid(desk)
