"""Compare operator API responses from fictional ledgers with the generated client's contract."""

from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker
from manual_case import begin, current
from test_early_operations import isolated as isolated
from test_operations import call, start
from test_operations import env as env

from pjt03.daily.desk import minute
from pjt03.operations import shared_run
from pjt03.operations.candidate_view import progress
from pjt03.operations.insights import _DISCOVERY_STOPS
from pjt03.reader.contract import ApiError, Validator

START = date(2026, 12, 18)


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
    call(env, "admin/control", dict(enabled=False, revision=2))
    paused = call(env, "admin/desk")
    contract.validate(paused)
    assert not paused["control"]["enabled"] and paused["metrics"]["budget_status"] == "OK"
    del desk["insights"]["days"][0]["published"]
    assert not contract.is_valid(desk)


def test_manual_days_do_not_warn_before_start(isolated, contract, monkeypatch):
    _, clock = isolated
    clock.at += timedelta(days=8)
    regular = call(isolated, "admin/desk")
    contract.validate(regular)
    end = "2027-01-11T00:00:00+09:00"
    assert "session_until" not in regular
    assert not contract.is_valid(dict(regular, session_until=end))
    sample = deepcopy(regular)
    sample["settings_snapshot"] = dict(
        limit_micro_usd=3_500_000,
        enabled=True,
    )
    assert not contract.is_valid(sample)
    begin(isolated, monkeypatch, day=START)
    desk = call(isolated, "admin/desk")
    contract.validate(desk)
    assert [d["day"] for d in desk["insights"]["days"]] == [str(START)]
    assert "session_until" not in desk
    contract.validate(dict(desk, session_until=end))
    for bad in (None, "2027-01-11", "2027-01-10T15:00:00Z"):
        assert not contract.is_valid(dict(desk, session_until=bad))
    del desk["manual_now"]
    assert not contract.is_valid(desk)
    run = current(isolated)
    shared_run.move(run, minute(START, 16))
    desk = call(isolated, "admin/desk")
    contract.validate(desk)
    days = desk["insights"]["days"]
    assert [d["day"] for d in days] == [str(START), str(START + timedelta(days=1))]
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


def test_be1_fresh_desk_validation(env, contract):
    start(env)
    base = call(env, "admin/desk")
    contract.validate(base)
    enums = ("state", "monitor", "publication_integrity")
    counts = (
        "pending",
        "reviewed",
        "reviewed_edited",
        "approved_at_cutoff",
        "publishable_at_release",
        "publication_limit",
    )
    ok = deepcopy(base)
    ok["control"] = {"limit_micro_usd": 0, "enabled": False}
    ok["metrics"]["budget_status"] = None
    for k in (*enums, "updated_at", *counts):
        ok["insights"]["days"][0][k] = None
    contract.validate(ok)

    def reject(mutate):
        sample = deepcopy(base)
        mutate(sample)
        assert not contract.is_valid(sample)

    reject(lambda s: s["metrics"].update(budget_status="BAD"))
    for k in enums:
        reject(lambda s, k=k: s["insights"]["days"][0].update({k: "BAD"}))
    for k in ("server_now", "control"):
        reject(lambda s, k=k: s.pop(k))
    reject(lambda s: s["metrics"].pop("budget_status"))
    for k in (*enums, "updated_at", *counts):
        reject(lambda s, k=k: s["insights"]["days"][0].pop(k))
    for t in ("2026-12-23T07:00:00Z", "2026-12-23T07:00:00+00:00", "2026-12-23T07:00:00"):
        reject(lambda s, t=t: s.update(server_now=t))
        reject(lambda s, t=t: s["insights"]["days"][0].update(updated_at=t))
    for k in counts:
        for v in (-1, 1.5, "0", True):
            reject(lambda s, k=k, v=v: s["insights"]["days"][0].update({k: v}))
    for c in (
        {},
        {"limit_micro_usd": -1},
        {"limit_micro_usd": None},
        {"limit_micro_usd": "1"},
        {"limit_micro_usd": True},
    ):
        reject(lambda s, c=c: s.update(control=c))
    assert "settings_snapshot" not in base
    reject(
        lambda s: s.update(
            settings_snapshot=dict(
                until="2026-12-28T00:00:00+09:00",
                limit_micro_usd=3_500_000,
                enabled=True,
                live=True,
            )
        )
    )


def test_shared_daily_then_constraints(isolated, contract, monkeypatch):
    isolated[1].at += timedelta(days=8)
    begin(isolated, monkeypatch, day=START)
    base = call(isolated, "admin/desk")
    contract.validate(base)
    assert set(base["settings_snapshot"]) == {"limit_micro_usd", "enabled"}

    mutations = [
        lambda s: s.update(control={"limit_micro_usd": 1}),
        lambda s: s["metrics"].update(budget_status="OK"),
        lambda s: s.update(manual_now="2026-12-18T00:00:00Z"),
        lambda s: s.pop("manual_now"),
        lambda s: s.pop("manual_day"),
        lambda s: s.pop("settings_snapshot"),
        lambda s: s.update(settings_snapshot=None),
        lambda s: s["settings_snapshot"].update(revision=1),
        lambda s: s["settings_snapshot"].update(source="arXiv cs.IR"),
        lambda s: s["settings_snapshot"].pop("limit_micro_usd"),
        lambda s: s["settings_snapshot"].pop("enabled"),
        lambda s: s["settings_snapshot"].update(until="2026-12-28T00:00:00+09:00"),
        lambda s: s["settings_snapshot"].update(live=True),
        lambda s: s["settings_snapshot"].update(limit_micro_usd=-1),
        lambda s: s["settings_snapshot"].update(limit_micro_usd=1.5),
        lambda s: s["settings_snapshot"].update(limit_micro_usd="1"),
        lambda s: s["settings_snapshot"].update(limit_micro_usd=True),
        lambda s: s["settings_snapshot"].update(limit_micro_usd=None),
        lambda s: s["settings_snapshot"].update(enabled="true"),
        lambda s: s["settings_snapshot"].update(enabled=1),
    ]
    for mutate in mutations:
        sample = deepcopy(base)
        mutate(sample)
        assert not contract.is_valid(sample)


def test_sources_and_article_validation(env, contract):
    store, _ = env
    start(env)
    base = call(env, "admin/desk")
    day = base["insights"]["days"][-1]
    assert day["source_outcomes"] is None
    store.commit(
        dict(
            pk="NIGHT",
            sk=day["day"],
            grant=store.get("SETUP", "READY")["grant"],
            state="DONE",
            source_outcomes={
                "web_search.ja": dict(status="DONE", count=2),
                "web_search.en": dict(status="HELD", reason="untrusted detail"),
            },
            source_reached={"web_search.ja": 1},
        )
    )
    result = call(env, "admin/desk")
    ja, en = result["insights"]["days"][-1]["source_outcomes"]
    assert ja["reached"] == 1 and en["reason_code"] is None
    assert "untrusted detail" not in str(result)
    result["articles"] = [
        dict(
            id="a",
            facts=["f0", "f1"],
            discovery_source_ids=["web_search.ja"],
            evidence_sources=[dict(display_name="Source", url=None, fact_indices=[0, 1])],
        )
    ]
    contract.validate(result)
    for change in [
        lambda s: s.pop("articles"),
        lambda s: s["articles"][0].pop("discovery_source_ids"),
        lambda s: s["articles"][0].pop("evidence_sources"),
        lambda s: s["articles"][0]["evidence_sources"][0].update(fact_indices=[-1]),
        lambda s: s["insights"]["days"][-1].pop("source_outcomes"),
    ]:
        sample = deepcopy(result)
        change(sample)
        assert not contract.is_valid(sample)
    for bad in [
        dict(status="BAD"),
        dict(unit="ITEM"),
        dict(count=-1),
        dict(dated_count=1.5),
        dict(reached=True),
        dict(reason_code=1),
        dict(raw="hidden"),
    ]:
        sample = deepcopy(result)
        sample["insights"]["days"][-1]["source_outcomes"][0].update(bad)
        assert not contract.is_valid(sample)


_HEX_ID = "a" * 64
_HEX_SET_ID = "b" * 64
_HEX_PROP_ID = "c" * 64
_UUID4 = "12345678-1234-4123-8123-123456789abc"
_RETRY_AT = "2026-12-25T06:20:00+09:00"
_EDIT_UNTIL = "2026-12-25T06:30:00+09:00"
_APPROVAL_UNTIL = "2026-12-25T06:45:00+09:00"


def _validator(contract, fragment):
    return Validator({**contract.schema, **fragment}, format_checker=FormatChecker())


def _op_schema(contract, path, status=None):
    op = contract.schema["paths"][path]["post"]
    holder = op["requestBody"] if status is None else op["responses"][status]
    if "$ref" in holder:
        holder = contract.schema["components"]["responses"][holder["$ref"].split("/")[-1]]
    return holder["content"]["application/json"]["schema"]


def _proposal(**overrides):
    return {
        "proposal_id": _HEX_PROP_ID,
        "field": "title",
        "position": 1,
        "before": "元の文です。",
        "after": "修正後の文です。",
        "category": "矛盾",
        "reason": "",
        "fact_indices": [0],
        **overrides,
    }


def _pset(state, items, **overrides):
    return {
        "id": _HEX_SET_ID,
        "base_version": 1,
        "state": state,
        "items": items,
        "error_code": None,
        "retry_at": None,
        "expires_at": _EDIT_UNTIL,
        **overrides,
    }


def _corr(**overrides):
    return {
        "phase": "IDLE",
        "proposal_set": None,
        "blocked_reason": None,
        "retry_at": None,
        "edit_until": _EDIT_UNTIL,
        "approval_until": _APPROVAL_UNTIL,
        "proposal_count": 0,
        "manual_count": 0,
        **overrides,
    }


def test_proposal_request_validation(contract):
    v = _validator(contract, _op_schema(contract, "/release/proposals"))
    base = {"id": _HEX_ID, "version": 1, "idempotency_key": _UUID4}
    v.validate(base)
    for bad in (
        {**base, "id": "A" * 64},
        {**base, "id": "a" * 63},
        {**base, "version": 0},
        {**base, "version": True},
        {**base, "idempotency_key": "12345678-1234-1123-8123-123456789abc"},
        {**base, "idempotency_key": _UUID4.upper()},
        {**base, "extra": 1},
        {"id": _HEX_ID, "version": 1},
    ):
        assert not v.is_valid(bad)


def test_revision_request_validation(contract):
    v = _validator(contract, _op_schema(contract, "/release/revisions"))
    dec = {"proposal_id": _HEX_PROP_ID, "decision": "accept"}
    base = {
        "id": _HEX_ID,
        "version": 2,
        "idempotency_key": _UUID4,
        "proposal_set_id": _HEX_SET_ID,
        "decisions": [dec],
        "instruction": "",
    }
    many = [{"proposal_id": f"{i:064x}", "decision": "accept"} for i in range(32)]
    v.validate(base)
    v.validate(
        {
            **base,
            "decisions": [{"proposal_id": _HEX_PROP_ID, "decision": "skip"}],
            "instruction": "あ" * 300,
        }
    )
    v.validate({**base, "decisions": many})
    for bad in (
        {**base, "decisions": []},
        {**base, "decisions": [deepcopy(dec), deepcopy(dec)]},
        {**base, "decisions": many + [{"proposal_id": "f" * 64, "decision": "skip"}]},
        {**base, "decisions": [{"proposal_id": _HEX_PROP_ID, "decision": "reject"}]},
        {**base, "decisions": [{"proposal_id": "C" * 64, "decision": "accept"}]},
        {**base, "decisions": [{**dec, "extra": 1}]},
        {k: val for k, val in base.items() if k != "instruction"},
        {**base, "instruction": "あ" * 301},
        {**base, "proposal_set_id": "B" * 64},
        {**base, "extra": 1},
    ):
        assert not v.is_valid(bad)


def test_optional_freshness_hours(env, contract):
    start(env)
    op = contract.schema["paths"]["/discovery"]["get"]
    assert op["security"] == [{"Operator": []}]
    report = _validator(contract, op["responses"]["200"]["content"]["application/json"]["schema"])
    board = call(env, "admin/discovery")
    report.validate(board)
    assert board.pop("freshness_hours") == 168
    article = _validator(contract, {"$ref": "#/components/schemas/DeskArticle"})
    for schema, old in (
        (report, board),
        (article, dict(discovery_source_ids=None, evidence_sources=None)),
    ):
        schema.validate(old)
        for value in (72, 168):
            schema.validate(dict(old, freshness_hours=value))
        for bad in (None, "72", 7, 169, True):
            assert not schema.is_valid(dict(old, freshness_hours=bad))


def test_desk_article_legacy_and_correction_shapes(contract):
    v = _validator(contract, {"$ref": "#/components/schemas/DeskArticle"})
    legacy = {"discovery_source_ids": None, "evidence_sources": None}
    v.validate(legacy)
    v.validate({**legacy, "id": "a"})
    assert not v.is_valid({**legacy, "correction": _corr()})
    legacy.update(
        id=_HEX_ID,
        version=2,
        state="HELD",
        release_hold=True,
        title="元の文です。",
        summary="要約",
        explanation="解説",
        focus="着眼点",
        discussion="問い",
        facts=["根拠"],
        claims=[],
    )
    assert not v.is_valid(dict(legacy, state="RECHECK", correction=_corr()))
    item = _proposal()
    v.validate({**legacy, "correction": _corr()})
    v.validate(
        {
            **legacy,
            "correction": _corr(
                phase="PROPOSING", blocked_reason="IN_PROGRESS", proposal_set=_pset("PROPOSING", [])
            ),
        }
    )
    v.validate({**legacy, "correction": _corr(proposal_set=_pset("READY_TO_REVIEW", [item]))})
    v.validate({**legacy, "correction": _corr(proposal_set=_pset("EXPIRED", []))})
    v.validate(
        dict(
            legacy, state="RECHECK", correction=_corr(phase="RECHECK", blocked_reason="IN_PROGRESS")
        )
    )
    v.validate(
        dict(
            legacy,
            state="RECHECK",
            correction=_corr(phase="PAUSED", blocked_reason="PAUSED", retry_at=_RETRY_AT),
        )
    )
    v.validate(dict(legacy, correction=_corr(revision_error_code="TARGET_AMBIGUOUS")))
    failed = _pset("FAILED", [], error_code="VALIDATION_FAILED")
    v.validate(dict(legacy, correction=_corr(proposal_set=failed)))
    for bad in (
        _corr(proposal_count=4),
        _corr(phase="RECHECK", blocked_reason="IN_PROGRESS"),
        _corr(previous_hold_id=_HEX_ID),
        _corr(blocked_reason="WINDOW_CLOSED", proposal_set=_pset("READY_TO_REVIEW", [item])),
        _corr(blocked_reason="PERMISSION_CHANGED", proposal_set=_pset("READY_TO_REVIEW", [item])),
        _corr(manual_count=-1),
        _corr(phase="UNKNOWN"),
        _corr(manual_count=3),
        _corr(revision_error_code="internal error"),
        _corr(proposal_set=_pset("READY_TO_REVIEW", [item], error_code="GENERATION_FAILED")),
        _corr(edit_until="2026-12-25T06:30:00Z"),
        _corr(approval_until="2026-12-25T27:10:00+09:00"),
        _corr(retry_at="tomorrow"),
        _corr(phase="PROPOSING"),
        _corr(phase="RECHECK"),
        _corr(phase="PAUSED"),
        _corr(proposal_set=_pset("FAILED", [])),
        _corr(proposal_set=_pset("PROPOSING", [])),
        _corr(proposal_set=_pset("PROPOSING", [item])),
        _corr(proposal_set=_pset("FAILED", [item])),
        _corr(proposal_set=_pset("EXPIRED", [item])),
        _corr(proposal_set=_pset("READY_TO_REVIEW", [])),
        _corr(proposal_set=_pset("READY_TO_REVIEW", [_proposal(position=0)])),
        _corr(proposal_set=_pset("READY_TO_REVIEW", [_proposal(fact_indices=[0, 0])])),
        _corr(proposal_set=_pset("READY_TO_REVIEW", [_proposal(fact_indices=[-1])])),
        _corr(proposal_set=_pset("READY_TO_REVIEW", [_proposal(proposal_id="C" * 64)])),
        _corr(proposal_set=_pset("READY_TO_REVIEW", [_proposal(field="unknown_field")])),
        _corr(proposal_set=_pset("READY_TO_REVIEW", [item], base_version=0)),
    ):
        assert not v.is_valid({**legacy, "correction": bad})


@pytest.mark.parametrize("name, phase", [("proposals", "PROPOSING"), ("revisions", "RECHECK")])
def test_correction_post_outcomes(contract, name, phase):
    path = "/release/" + name
    op = contract.schema["paths"][path]["post"]
    assert op["security"] == [{"Operator": []}]
    assert op["x-implementation-status"] == "implemented"
    assert op["requestBody"]["required"]
    assert {"400", "401", "403", "409", "503"} <= op["responses"].keys()

    def response(status):
        return _validator(contract, _op_schema(contract, path, status))

    base = {"id": _HEX_ID, "version": 2}
    result = dict(base, outcome="queued", phase=phase)
    response("202").validate(result)
    assert not response("202").is_valid(
        dict(result, phase="RECHECK" if name == "proposals" else "PROPOSING")
    )
    unchanged = dict(base, outcome="unchanged")
    assert not response("202").is_valid(unchanged)
    if name == "revisions":
        response("200").validate(unchanged)
        assert not response("200").is_valid(result)
        response("400").validate({"code": "INVALID_INSTRUCTION"})
    else:
        assert "200" not in op["responses"]
    response("400").validate({"code": "INVALID_INPUT"})
    response("409").validate({"code": "REVISION_MISMATCH", "retry_at": _RETRY_AT})
    response("409").validate({"code": "IN_PROGRESS", "retry_at": None})
    assert not response("409").is_valid({"code": "UNKNOWN"})
    assert not response("409").is_valid({"code": "REVISION_MISMATCH", "retry_at": "tomorrow"})


def test_correction_promoted_article(contract):
    prior = dict(
        title="元の文です。", summary="要約", explanation="解説", focus="着眼点", discussion="問い"
    )
    history = dict(
        proposal_set_id=_HEX_SET_ID,
        base_version=1,
        revised_version=4,
        prior_body=prior,
        proposals=[_proposal()],
        decisions=[dict(proposal_id=_HEX_PROP_ID, decision="accept")],
        instruction="",
        comparison=dict(resolved=1, persisting=0, added=0),
    )
    current = dict(prior, title="修正後の文です。")
    corrected = dict(
        current,
        id="d" * 64,
        version=1,
        state="READY",
        release_hold=False,
        discovery_source_ids=None,
        evidence_sources=None,
        facts=["根拠"],
        claims=[dict(text=current["title"], verdict="一致", reason="確認済み", evidence=[0])],
        correction=_corr(
            previous_hold_id=_HEX_ID,
            last_revision=history,
            blocked_reason="INVALID_STATE",
            proposal_count=1,
            manual_count=1,
        ),
    )
    v = _validator(contract, {"$ref": "#/components/schemas/DeskArticle"})
    v.validate(corrected)
    for change in [
        lambda a: a.pop("claims"),
        lambda a: a.pop("release_hold"),
        lambda a: a.update(release_hold=True),
        lambda a: a["correction"].update(revision_error_code="WINDOW_CLOSED"),
        lambda a: a["correction"].pop("previous_hold_id"),
        lambda a: a["correction"].update(previous_hold_id="invalid"),
        lambda a: a["correction"].update(blocked_reason=None),
        lambda a: a["correction"]["last_revision"]["prior_body"].update(detail="詳細のみ"),
        lambda a: a["correction"]["last_revision"]["decisions"][0].update(decision="approve"),
    ]:
        bad = deepcopy(corrected)
        change(bad)
        assert not v.is_valid(bad)


def test_manual_run_header_and_conflicts():
    doc = yaml.safe_load(SPEC.read_text())
    for methods in doc["paths"].values():
        for op in methods.values():
            (header,) = [p for p in op["parameters"] if p["in"] == "header"]
            assert header["name"] == "X-Manual-Run"
            assert not header.get("required")
            assert op["responses"]["409"] == {"$ref": "#/components/responses/Conflict"}
    codes = doc["components"]["schemas"]["ConflictError"]["properties"]["code"]["enum"]
    assert {"RUN_CHANGED", "CHECK_REQUIRED", "UNAVAILABLE"} <= set(codes)


def test_reapproval_shapes(contract):
    def checker(name):
        return _validator(contract, {"$ref": "#/components/schemas/" + name})

    offer = dict(
        reason="TARGET_CHANGED",
        confirmation="a" * 64,
        first_day="2026-12-19",
        last_day="2026-12-20",
        approve_by="2026-12-19T06:45:00+09:00",
        valid_until="2027-01-20T12:00:00+09:00",
    )
    shape = checker("Reapproval")
    shape.validate(offer)
    bad = [{k: v for k, v in offer.items() if k != key} for key in offer]
    bad += [
        offer | changed
        for changed in (
            dict(reason="EXPIRED"),
            dict(confirmation="a" * 63),
            dict(approve_by="2026-12-20T07:00:00+09:00"),
            dict(valid_until="2027-01-20T12:00:00.000+09:00"),
            dict(warnings=[]),
            dict(target="owner"),
        )
    ]
    for item in bad:
        assert not shape.is_valid(item)
    article = dict(discovery_source_ids=None, evidence_sources=None, state="APPROVED")
    checker("DeskArticle").validate(dict(article, reapproval=offer))

    request = dict(id="a" * 64, version=1, action="approve", reason="", confirmed=True)
    for name, form in (("LegacyApproval", "legacy"), ("SixApproval", "six")):
        sent = dict(request, confirmed_article_format=form)
        form_checker = checker(name)
        form_checker.validate(sent)
        form_checker.validate(dict(sent, reapproval_confirmation="b" * 64))
        assert not form_checker.is_valid(dict(sent, reapproval_confirmation="B" * 64))
        assert not form_checker.is_valid(dict(sent, reapproval_confirmation=None))
