"""Use public fixtures and made-up per-call data. No archived responses are needed."""

import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest


@pytest.fixture
def script(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import judge_report

    return judge_report


@pytest.fixture
def records(script):
    from compare_judge import cases, fixed_reply, score, summarize

    rows = [score(c, fixed_reply(c)) for c in cases()]
    after = dict(verdict_source="fixed_all_pass", model_calls=0, **summarize(rows))
    before = deepcopy(after)
    for kind in ("actor", "comparison"):
        before["errors"][kind].update(prompted=1, neither=1)
    before["controls"].update(prompted=1, neither=9)

    # Invent an allocation of the published aggregate counts.
    reasons = iter(["CONTRADICTION"] * 8 + ["EVIDENCE_REQUIRED"] * 2)
    usage = []
    for i, row in enumerate(rows):
        if row["has_error"]:
            row.update(
                judge_held=True,
                judge_flagged_field=True,
                held=True,
                review_prompt=False,
                reason=next(reasons),
            )
        inputs, outputs = 887 + (i < 14), 498 + (i < 5)
        usage.append(
            dict(
                id=row["id"],
                inputs=inputs,
                outputs=outputs,
                thinking=54 + (i < 13),
                micro_usd=2 * inputs + 10 * outputs,
            )
        )
    live = dict(
        mode="development_only",
        verdict_source="openai",
        model="gpt-6.2-sol",
        effort="medium",
        reserved_per_call_micro_usd=49000,
        limit_micro_usd=1000000,
        known_micro_usd=135158,
        unresolved_micro_usd=0,
        model_calls=20,
        rows=rows,
        invalid=[],
        usage=usage[::-1],
        status="COMPLETE",
        request_set_sha256=script.request_set(),
        summary=summarize(rows),
    )
    return before, after, live


def test_aggregate_report(script, records, tmp_path, monkeypatch, capsys):
    args = ["judge_report.py"]
    for name, data in zip(("before", "after", "live"), records, strict=True):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        args.extend(["--" + name, str(path)])
    monkeypatch.setattr(sys, "argv", args)
    script.main()
    out = capsys.readouterr().out
    assert "| 固定・修正前 | AI単独 | 0/10 | 10/10 | 0/10 |" in out
    assert "| 固定・修正後 | AI＋機械検査 | 4/10 | 6/10 | 0/10 |" in out
    assert "| 実測 | AI単独 | 10/10 | 0/10 | 0/10 |" in out
    assert "| 固定・修正前 | 4/10 | 2/10 | 1/10 |" in out
    assert "| 固定・修正後 | 6/10 | 0/10 | 0/10 |" in out
    assert "人手確認後" in out and "未測定" in out and "正式評価（N02）には使わない" in out
    assert "0.135158米ドル" in out and "うち推論1,093" in out
    assert not any(r["id"] in out for r in records[2]["rows"])
    assert not any(
        value in out for value in (str(tmp_path), "a" * 64, "灯環", "claims", "has_error")
    )


def test_fixed_must_match_baseline_and_replay(script, records):
    before, after, live = records
    with pytest.raises(ValueError):
        script.report(after, before, live)
    before["controls"].update(prompted=0, neither=10)
    with pytest.raises(ValueError):
        script.report(before, after, live)


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda r: r.update(status="PARTIAL"),
        lambda r: r.update(request_set_sha256="b" * 64),
        lambda r: r.update(invalid=["unexpected"]),
        lambda r: r.update(model_calls=19),
        lambda r: r.update(known_micro_usd=135159),
        lambda r: r.update(unresolved_micro_usd=1),
        lambda r: r["summary"]["judge"].update(missed=False),
        lambda r: r["rows"][0].update(id=r["rows"][1]["id"]),
        lambda r: r["rows"][0].update(type="unknown"),
        lambda r: r["rows"][0].update(has_error=not r["rows"][0]["has_error"]),
        lambda r: r["rows"][0].update(review_prompt=0),
        lambda r: r["rows"][0].update(reason="unexpected"),
        lambda r: r["rows"][0].update(prompt="private"),
        lambda r: r["usage"].pop(),
        lambda r: r["usage"][0].update(id=r["usage"][1]["id"]),
        lambda r: r["usage"][0].update(inputs=True),
        lambda r: r["usage"][0].update(thinking=999),
        lambda r: r["usage"][0].update(thinking=2),
        lambda r: r["usage"][0].update(micro_usd=1),
    ],
)
def test_corrupt_archive_fails_closed(script, records, corrupt):
    corrupt(records[2])
    with pytest.raises(ValueError):
        script.report(*records)


@pytest.mark.parametrize("data", ['{"secret":1,"secret":1}', '{"secret":NaN}', "secret"])
def test_cli_does_not_disclose_invalid_input(script, tmp_path, monkeypatch, capsys, data):
    path = tmp_path / "secret.json"
    path.write_text(data, encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv", ["report", "--before", str(path), "--after", str(path), "--live", str(path)]
    )
    with pytest.raises(SystemExit) as exc:
        script.main()
    assert str(exc.value) == "JUDGE_REPORT_FAILED"
    assert capsys.readouterr() == ("", "")


def test_archived_medium_requests_stay_identical(script):
    assert (
        script.request_set() == "8e2f5bc41880413f981a2674aa96cf57f6d1c1d1ab173b1421e5c76a1a7d043c"
    )
