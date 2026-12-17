# tests/test_product_feeds.py
import json
from types import SimpleNamespace

from scripts import check_product_feeds as mod


def _h(i, day):
    return SimpleNamespace(title=f"t{i}", day=day, url=f"https://e/{i}", attribution="a", rank=i)


def _setup(monkeypatch, get_fn, dur_fn, hub_fn):
    sleeps = []
    monkeypatch.setattr(
        mod, "REQUESTS", {"durability": {"d": "ud"}, "hf_hub": {"s1": "u1", "s2": "u2"}}
    )
    monkeypatch.setattr(mod, "safe_get", get_fn)
    monkeypatch.setattr(mod, "durability", dur_fn)
    monkeypatch.setattr(mod, "hub", hub_fn)
    monkeypatch.setattr(mod.time, "sleep", sleeps.append)
    return sleeps


def test_dry_run_skips_network(monkeypatch):
    calls = []
    _setup(monkeypatch, lambda *a: calls.append(a), lambda d: ("t", []), lambda d, s: [])
    assert mod.main([]) == 0 and calls == []


def test_live_feeds_output_and_delay(monkeypatch, capsys):
    calls = []
    d_hits = [
        _h(i, d)
        for i, d in enumerate(
            ["2026-01-01", None, "2026-01-05", "2026-01-03", "2026-01-06", "2026-01-02"]
        )
    ]
    h_hits = [_h(i, "2026-01-01") for i in range(6)]
    sleeps = _setup(
        monkeypatch,
        lambda u, f: calls.append((u, f)) or "{}",
        lambda d: ("2026-01-06", d_hits),
        lambda d, s: h_hits,
    )
    assert mod.main(["--live"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert sleeps == [3] and calls == [("ud", ("ud",)), ("u1", ("u1",)), ("u2", ("u2",))]
    dur = out["durability"]["d"]
    assert dur["count"] == 6 and dur["through"] == "2026-01-06"
    assert [x["day"] for x in dur["latest5"]] == [
        "2026-01-06",
        "2026-01-05",
        "2026-01-03",
        "2026-01-02",
        "2026-01-01",
    ]
    assert dur["latest5"][0]["attribution"] == "a"
    assert out["hf_hub"]["s1"]["count"] == 6 and [
        x["rank"] for x in out["hf_hub"]["s2"]["first5"]
    ] == [0, 1, 2, 3, 4]


def test_abort_provider_no_echo_exit_1(monkeypatch, capsys):
    calls = []

    def get(u, f):
        calls.append(u)
        if u == "u1":
            raise RuntimeError("secret_err")
        return "{}"

    _setup(monkeypatch, get, lambda d: ("2026-01-06", [_h(0, "2026-01-06")]), lambda d, s: [])
    assert mod.main(["--live"]) == 1
    cap = capsys.readouterr()
    assert "secret_err" not in cap.out + cap.err and calls == ["ud", "u1"]
    assert json.loads(cap.out)["durability"]["d"]["count"] == 1
