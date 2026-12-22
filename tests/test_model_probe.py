"""Synthetic Moto tests for the single-request opt-in model probe."""

import json
from dataclasses import dataclass, replace
from datetime import datetime

import pytest

from pjt03.adapters import models
from pjt03.common.clock import JST, FixtureClock, millis
from pjt03.common.config import ConfigError
from pjt03.editorial import probe as probe_mod
from pjt03.editorial.probe import INPUT_BYTE_ENVELOPE, PINNED_SHA256, Report, probe
from pjt03.editorial.selection import ROOT, Hold
from pjt03.entrypoints import model_probe as cli
from pjt03.run_control import costs, model_policy
from pjt03.run_control.costs import ROUTES, Budget, Usage

AT = datetime(2026, 12, 14, 19, 0, tzinfo=JST)
DAY = AT.date()
USAGE = Usage(500, 120, 0, 0, 0)
SECRET = "sk-probe-secret-value"


@dataclass(frozen=True)
class _Decision:
    outcome: str
    reason: str
    retry_at: int = 0
    stop: bool = False


def _route_for(provider: str):
    return {"openai": ROUTES["select"], "google": ROUTES["article"], "bedrock": costs.NOVA_LITE}[
        provider
    ]


def _stage_for(provider: str) -> str:
    return "select" if provider == "openai" else "article"


def _creds(provider: str) -> dict:
    return {"bedrock_client": object()} if provider == "bedrock" else {"api_key": SECRET}


def _fixture_row() -> dict:
    return json.loads((ROOT / "tests/fixtures/news/synthetic.json").read_bytes())[0]


def _no_leaks(report: Report, budget: Budget, *forbidden: str) -> None:
    dumped = repr(report) + repr(report.public())
    saved = repr(budget.store.client.scan(TableName=budget.store.table)["Items"])
    for needle in ("support tickets", "Kairo", "検索の正答率", SECRET, *forbidden):
        assert needle not in dumped
        assert needle not in saved


@pytest.fixture
def env(make_run):
    run = make_run(purpose="dev", at=AT)
    return Budget(run.store, 1_000_000, INPUT_BYTE_ENVELOPE, 4096), run.clock


def test_paid_overrun_never_announces_success(env, monkeypatch):
    budget, clock = env
    reply = models.WireReply(200, {})
    monkeypatch.setattr(models, "send_once", lambda *a, **kw: reply)
    raw = json.dumps(_fixture_row()["responses"]["select"])
    usage = Usage(budget.max_inputs, budget.max_outputs + 2, 0, 0, 0)
    monkeypatch.setattr(models, "decode_reply", lambda *a: (raw, usage))
    result = probe("openai", budget, clock, live=True, api_key=SECRET)
    assert (result.status, result.reason) == ("STOPPED", "COST_OVERRUN")
    assert result.spent_micro_usd == ROUTES["select"].micros(usage.inputs, usage.outputs)
    assert budget.totals(DAY, simulated=False) == (result.spent_micro_usd, 0)


def test_offline_default_all_providers_and_duplicate_block(env, monkeypatch):
    budget, clock = env
    monkeypatch.setattr(models, "send_once", lambda *a, **k: pytest.fail("offline called send"))
    total_spent = 0
    for provider in ("openai", "google", "bedrock"):
        route, stage = _route_for(provider), _stage_for(provider)
        report = probe(provider, budget, clock)
        expected_usage = Usage(*costs.EXAMPLE_TOKENS[stage], 0, 0, 0)
        expected_cost = route.micros(expected_usage.inputs, expected_usage.outputs)
        assert report == Report("OK", stage, route, "OK", expected_usage, expected_cost, 0, True)
        total_spent += expected_cost
        with pytest.raises(Hold, match="ALREADY_SETTLED"):
            probe(provider, budget, clock)
        _no_leaks(report, budget)
    assert budget.totals(DAY) == (total_spent, 0)
    rows = list(budget.store.query("EDIT#" + DAY.isoformat(), "TRY#"))
    assert len(rows) == 3 and all(row["simulated"] is True for row in rows)


@pytest.mark.parametrize("provider", ["openai", "google", "bedrock"])
def test_live_success_payload_settlement_next_day_and_no_leaks(env, monkeypatch, provider):
    budget, clock = env
    route, stage = _route_for(provider), _stage_for(provider)
    row = _fixture_row()
    reply_text = json.dumps(row["responses"][stage], ensure_ascii=False)
    calls = []

    def fake_send(r, instruction, data, max_outputs, *, api_key=None, bedrock_client=None):
        calls.append((r, instruction, data, max_outputs, api_key, bedrock_client))
        return models.WireReply(status=200, body={"ok": True})

    monkeypatch.setattr(models, "send_once", fake_send)
    monkeypatch.setattr(models, "decode_reply", lambda r, rep: (reply_text, USAGE))

    creds = _creds(provider)
    report = probe(provider, budget, clock, live=True, **creds)
    expected_cost = route.micros(USAGE.inputs, USAGE.outputs)
    assert report == Report("OK", stage, route, "OK", USAGE, expected_cost, 0, False)
    assert budget.totals(DAY, simulated=False) == (expected_cost, 0)
    assert len(calls) == 1
    sent_route, instruction, data, max_out, sent_key, sent_client = calls[0]
    assert sent_route == route and max_out == 4096
    # Connectivity tests must replay the original v1 bytes, independent of daily editorial work.
    filename = "probe-select-v1.txt" if stage == "select" else "probe-article-v1.txt"
    assert instruction == (ROOT / "prompts" / filename).read_text(encoding="utf-8")
    payload = json.loads(data)
    assert payload["source_data"]["facts"] == row["facts"]
    if stage == "select":
        assert payload["lectures"] == list(range(1, 14)) and "topics" in payload
    else:
        assert payload["selection"]["topic"] == row["responses"]["select"]["topic"]
    assert (
        (sent_key == SECRET and sent_client is None)
        if provider != "bedrock"
        else (sent_key is None and sent_client is creds["bedrock_client"])
    )
    _no_leaks(report, budget)

    with pytest.raises(Hold, match="ALREADY_SETTLED"):
        probe(provider, budget, clock, live=True, **creds)
    assert len(calls) == 1

    clock.advance(86400)
    next_report = probe(provider, budget, clock, live=True, **creds)
    assert next_report.status == "OK" and len(calls) == 2


def test_offline_control_does_not_block_live_probe(env, monkeypatch):
    budget, clock = env
    reply_text = json.dumps(_fixture_row()["responses"]["select"], ensure_ascii=False)
    calls = []
    monkeypatch.setattr(
        models, "send_once", lambda *a, **k: calls.append(1) or models.WireReply(200, {})
    )
    monkeypatch.setattr(models, "decode_reply", lambda r, rep: (reply_text, USAGE))
    assert probe("openai", budget, clock).simulated is True
    assert not calls
    live_report = probe("openai", budget, clock, live=True, api_key=SECRET)
    assert live_report.status == "OK" and live_report.simulated is False and len(calls) == 1


@pytest.mark.parametrize("target", list(PINNED_SHA256))
def test_pinned_files_verified_before_reservation(env, tmp_path, monkeypatch, target):
    budget, clock = env
    for rel in PINNED_SHA256:
        dest = tmp_path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes((ROOT / rel).read_bytes())
    (tmp_path / target).write_bytes(b"tampered")
    monkeypatch.setattr(probe_mod, "ROOT", tmp_path)
    monkeypatch.setattr(models, "send_once", lambda *a, **k: pytest.fail("must not send"))
    with pytest.raises(ConfigError):
        probe("openai", budget, clock, live=True, api_key=SECRET)
    assert budget.totals(DAY, simulated=False) == (0, 0)
    for prefix in ("EDIT#", "PROBE#"):
        for row in ("TRY#", "RUN#"):
            assert not list(budget.store.query(prefix + DAY.isoformat(), row))

    (tmp_path / target).unlink()
    with pytest.raises(ConfigError):
        probe("openai", budget, clock)
    assert budget.totals(DAY, simulated=False) == (0, 0)


def test_reject_missing_config_and_insufficient_budget_or_max_inputs(env, monkeypatch):
    budget, clock = env
    monkeypatch.setattr(models, "send_once", lambda *a, **k: pytest.fail("must not send"))
    for args, kwargs in [
        (("unknown", budget, clock), {}),
        ((123, budget, clock), {}),
        (("openai", budget, clock), {"live": "true"}),
        (("openai", None, clock), {}),
        (("openai", budget, None), {}),
        (("openai", budget, FixtureClock(AT)), {"live": True}),
        (("openai", budget, clock), {"live": True, "api_key": ""}),
        (("openai", budget, clock), {"live": True, "api_key": "   "}),
        (("openai", budget, clock), {"live": True, "api_key": "bad\nkey"}),
        (("google", budget, clock), {"live": True, "api_key": SECRET, "bedrock_client": object()}),
        (("bedrock", budget, clock), {"live": True}),
        (("bedrock", budget, clock), {"live": True, "api_key": SECRET, "bedrock_client": object()}),
    ]:
        with pytest.raises(ConfigError):
            probe(*args, **kwargs)

    class _NaiveClock:
        def now(self):
            return datetime(2026, 12, 14, 19, 0)

    with pytest.raises(ConfigError):
        probe("openai", budget, _NaiveClock())

    for overrides in [
        {"max_inputs": INPUT_BYTE_ENVELOPE - 1},
        {"max_inputs": 1024},
        {"max_inputs": False},
        {"max_outputs": 0},
        {"limit_micro_usd": None},
        {"limit_micro_usd": 1},
    ]:
        with pytest.raises(Hold, match="BUDGET_BLOCKED"):
            probe("openai", replace(budget, **overrides), clock, live=True, api_key=SECRET)
    assert budget.totals(DAY, simulated=False) == (0, 0)


def test_day_reservation_enforced_across_midnight(make_run, monkeypatch):
    late = datetime(2026, 12, 14, 23, 59, 59, tzinfo=JST)
    run = make_run(purpose="dev", at=late)
    budget, clock = Budget(run.store, 1_000_000, INPUT_BYTE_ENVELOPE, 4096), run.clock
    orig_reserve = Budget.reserve

    def cross_midnight(self, *args, **kwargs):
        ticket = orig_reserve(self, *args, **kwargs)
        clock.advance(2)
        return ticket

    monkeypatch.setattr(Budget, "reserve", cross_midnight)
    monkeypatch.setattr(models, "send_once", lambda *a, **k: pytest.fail("must not send"))
    with pytest.raises(Hold, match="RESERVATION_DAY_CHANGED"):
        probe("openai", budget, clock, live=True, api_key=SECRET)
    assert budget.totals(late.date(), simulated=False) == (0, 0)


@pytest.mark.parametrize(
    ("provider", "bad_text", "expected_reason", "failed_check"),
    [
        ("openai", "not-json-secret-output", "INVALID_OUTPUT", "JSON"),
        ("bedrock", '{"sensitive-field":"other"}', "INVALID_OUTPUT", "FIELDS"),
        ("google", "{}", "MODEL_ABSTAINED", ""),
        (
            "google",
            json.dumps(
                {
                    "title": "<script>alert(1)</script>見出し",
                    "summary": "要約です。",
                    "explanation": "考察です。",
                    "focus": "着眼点です。",
                    "discussion": "問いです。",
                }
            ),
            "UNSAFE_TEXT",
            "VALUES",
        ),
        ("bedrock", None, "INVALID_OUTPUT", "ENVELOPE"),
    ],
)
def test_bad_schema_settles_known_usage_and_blocks_duplicate(
    env, monkeypatch, provider, bad_text, expected_reason, failed_check
):
    budget, clock = env
    route = _route_for(provider)
    calls = []
    monkeypatch.setattr(
        models, "send_once", lambda *a, **k: calls.append(1) or models.WireReply(200, {})
    )
    monkeypatch.setattr(models, "decode_reply", lambda r, rep: (bad_text, USAGE))
    creds = _creds(provider)
    report = probe(provider, budget, clock, live=True, **creds)
    expected_cost = route.micros(USAGE.inputs, USAGE.outputs)
    assert report.status == "HELD" and report.reason == expected_reason
    assert report.usage == USAGE
    assert report.spent_micro_usd == expected_cost and report.held_micro_usd == 0
    assert budget.totals(DAY, simulated=False) == (expected_cost, 0)
    assert report.failed_check == failed_check
    [attempt] = list(budget.store.query("PROBE#" + DAY.isoformat(), "TRY#"))
    assert attempt.get("failed_check", "") == failed_check
    _no_leaks(report, budget, "not-json-secret-output", "<script>", "sensitive-field")
    with pytest.raises(Hold, match="ALREADY_SETTLED"):
        probe(provider, budget, clock, live=True, **creds)
    assert len(calls) == 1


@pytest.mark.parametrize("case", ["send_error", "missing_usage", "cache_usage", "decode_hold"])
def test_send_errors_and_missing_usage_settle_unknown(env, monkeypatch, case):
    budget, clock = env
    route = ROUTES["select"]
    valid_text = json.dumps(_fixture_row()["responses"]["select"], ensure_ascii=False)
    calls = []

    def fake_send(*a, **k):
        calls.append(1)
        if case == "send_error":
            raise TimeoutError(f"leaked {SECRET} payload")
        return models.WireReply(200, {})

    def fake_decode(r, rep):
        if case == "missing_usage":
            return valid_text, None
        if case == "cache_usage":
            return valid_text, Usage(100, 50, 0, 5, 0)
        raise Hold("USAGE_UNKNOWN")

    monkeypatch.setattr(models, "send_once", fake_send)
    monkeypatch.setattr(models, "decode_reply", fake_decode)
    report = probe("openai", budget, clock, live=True, api_key=SECRET)
    reserved = route.micros(budget.max_inputs, budget.max_outputs)
    expected_reason = "OUTCOME_UNKNOWN" if case == "send_error" else "USAGE_UNKNOWN"
    assert report == Report("UNKNOWN", "select", route, expected_reason, None, 0, reserved, False)
    assert budget.totals(DAY, simulated=False) == (0, reserved)
    _no_leaks(report, budget, "leaked")
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        probe("openai", replace(budget, max_outputs=2048), clock, live=True, api_key=SECRET)
    clock.advance(86400)
    with pytest.raises(Hold, match="OUTCOME_UNKNOWN"):
        probe("openai", budget, clock, live=True, api_key=SECRET)
    assert budget.totals(DAY, simulated=False) == (0, reserved)
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("status", "code", "retry_after"),
    [(429, "rate_limit_exceeded", "60"), (401, "invalid_api_key", "")],
)
def test_non_success_uses_real_policy_without_retry(env, monkeypatch, status, code, retry_after):
    budget, clock = env
    calls = []
    monkeypatch.setattr(
        models,
        "send_once",
        lambda *a, **k: calls.append(1) or models.WireReply(status, {}, code, retry_after),
    )
    expected = model_policy.classify_failure("openai", status, code, retry_after, AT)
    report = probe("openai", budget, clock, live=True, api_key=SECRET)
    assert len(calls) == 1
    assert report.reason == (expected.reason or expected.outcome)
    if expected.outcome == "UNKNOWN":
        assert report.status == "UNKNOWN" and report.held_micro_usd > 0
        assert budget.totals(DAY, simulated=False) == (0, report.held_micro_usd)
    else:
        assert report.spent_micro_usd == 0 and report.held_micro_usd == 0
        assert budget.totals(DAY, simulated=False) == (0, 0)
    _no_leaks(report, budget)


@pytest.mark.parametrize(
    ("decision", "decoded_usage", "expected_status", "expected_held"),
    [
        (
            _Decision("TEMPORARY_FAILURE", "RATE_LIMITED", millis(AT) + 1_200_000, False),
            None,
            "WAITING",
            False,
        ),
        (_Decision("STOPPED", "AUTH_FAILED", 0, True), None, "STOPPED", False),
        (_Decision("CHARGED_FAILURE", "SERVER_ERROR", 0, False), USAGE, "FAILED", False),
        (_Decision("CHARGED_FAILURE", "SERVER_ERROR", 0, False), None, "UNKNOWN", True),
        (_Decision("UNKNOWN", "AMBIGUOUS_ERROR", 0, False), None, "UNKNOWN", True),
    ],
)
def test_non_success_settlement_outcomes(
    env, monkeypatch, decision, decoded_usage, expected_status, expected_held
):
    budget, clock = env
    route = ROUTES["article"]
    calls = []
    monkeypatch.setattr(
        models, "send_once", lambda *a, **k: calls.append(1) or models.WireReply(500, {}, "err", "")
    )
    monkeypatch.setattr(models, "decode_reply", lambda r, rep: (None, decoded_usage))
    monkeypatch.setattr(model_policy, "classify_failure", lambda *a: decision)
    report = probe("google", budget, clock, live=True, api_key=SECRET)
    assert len(calls) == 1
    assert report.status == expected_status
    reserved = route.micros(budget.max_inputs, budget.max_outputs)
    if expected_held:
        assert report.spent_micro_usd == 0 and report.held_micro_usd == reserved
        assert budget.totals(DAY, simulated=False) == (0, reserved)
    elif decision.outcome == "CHARGED_FAILURE":
        expected_cost = route.micros(USAGE.inputs, USAGE.outputs)
        assert report.spent_micro_usd == expected_cost and report.held_micro_usd == 0
        assert report.usage == USAGE and budget.totals(DAY, simulated=False) == (expected_cost, 0)
    else:
        assert report.spent_micro_usd == 0 and report.held_micro_usd == 0
        assert budget.totals(DAY, simulated=False) == (0, 0)
    with pytest.raises(Hold):
        probe("google", budget, clock, live=True, api_key=SECRET)
    assert len(calls) == 1


def test_deterministic_request_hash(make_run):
    def run_once(max_outputs: int) -> str:
        run = make_run(purpose="dev", at=AT)
        budget = Budget(run.store, 1_000_000, INPUT_BYTE_ENVELOPE, max_outputs)
        probe("openai", budget, run.clock)
        rows = list(run.store.query("EDIT#" + DAY.isoformat(), "TRY#"))
        assert len(rows) == 1
        return rows[0]["request_hash"]

    assert run_once(4096) == run_once(4096)
    assert run_once(4096) != run_once(2048)


def test_cli_offline_even_with_keys_and_invalid_switch(monkeypatch, capsys):
    monkeypatch.setattr(models, "send_once", lambda *a, **k: pytest.fail("unexpected model call"))
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    assert cli.main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3 and all(json.loads(line)["simulated"] for line in lines)
    assert cli.main(["--live", "openai", "extra"]) == 2
    assert cli.main(["--live", "all"]) == 2
    assert SECRET not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("PJT03_PURPOSE", "observe"),
        ("PJT03_PURPOSE", "candidate"),
        ("PJT03_ENV", "course"),
        ("PJT03_LOCAL_OBSERVE", "true"),
        ("PJT03_FETCH_ENABLED", "true"),
        ("PJT03_MATERIALS_POLICY", "private"),
        ("PJT03_DDB_ENDPOINT", "https://other.invalid"),
        ("PJT03_DAILY_LIMIT_MICRO_USD", ""),
        ("PJT03_DAILY_LIMIT_MICRO_USD", "0"),
        ("PJT03_DAILY_LIMIT_MICRO_USD", "1.5"),
        ("OPENAI_API_KEY", ""),
    ],
)
def test_cli_rejects_bad_settings_before_send(key, value, monkeypatch, capsys):
    monkeypatch.setattr(models, "send_once", lambda *a, **k: pytest.fail("must not send"))
    for k, v in {
        "PJT03_ENV": "local",
        "PJT03_PURPOSE": "dev",
        "PJT03_DDB_ENDPOINT": cli.LOCAL.endpoint,
        "PJT03_DAILY_LIMIT_MICRO_USD": "100000",
        "PJT03_FETCH_ENABLED": "false",
        "PJT03_LOCAL_OBSERVE": "false",
        "PJT03_MATERIALS_POLICY": "",
        "OPENAI_API_KEY": SECRET,
    }.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv(key, value)
    assert cli.main(["--live", "openai"]) == 1
    assert capsys.readouterr().out.strip() in {"CONFIG_INVALID", "BUDGET_BLOCKED"}


def test_cli_exception_does_not_expose_configuration(monkeypatch, capsys):
    def broken(provider):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(cli, "run_local", broken)
    assert cli.main(["--live", "google"]) == 1
    assert capsys.readouterr().out == "PROBE_UNAVAILABLE\n"
