import pytest

from pjt03.common.config import Hold, digest, encoded
from pjt03.discovery.record_replay import Group, resolve_group

SPEC = Group(
    "Mistral",
    "2026-12-17",
    "https://mistral.ai/news/fiction-test/",
    ("Example 5 Nano", "Example 5 Flash"),
)


def _release(
    release_id: str,
    model: str,
    *,
    day: str = "2026-12-17",
    lab: str = "Mistral AI",
    source: str = SPEC.url,
    note: str = "Adds native input",
    sourcing: str = "primary",
) -> dict:
    return dict(
        id=release_id,
        date="Dec 2026",
        day=day,
        lab=lab,
        model=model,
        source=source,
        note=note,
        sourcing=sourcing,
        frontier=False,
        tags=[],
    )


def _data(releases: list[dict]) -> dict:
    return dict(
        title="Fixture",
        url="https://example.org/chart/",
        license="CC BY 4.0",
        cite_as="Fixture",
        data_through="2026-12-19",
        releases=releases,
    )


def test_resolve_group_returns_ordered_tuple() -> None:
    data = _data(
        [
            _release("example-flash", "Example 5 Flash", note="Improves throughput"),
            _release("example-nano", "Example 5 Nano"),
        ]
    )
    result = resolve_group(data, SPEC, prior=set(), excluded=set())
    assert isinstance(result, tuple)
    assert [r["model"] for r in result] == ["Example 5 Nano", "Example 5 Flash"]
    assert [r["id"] for r in result] == ["example-nano", "example-flash"]


@pytest.mark.parametrize(
    "releases",
    [
        pytest.param([_release("example-nano", "Example 5 Nano")], id="missing"),
        pytest.param(
            [
                _release("example-nano", "Example 5 Nano"),
                _release("example-flash", "Example 5 Flash"),
                _release("example-pro", "Example 5 Pro"),
            ],
            id="extra",
        ),
        pytest.param(
            [
                _release("example-nano", "Example 5 Nano", day="2026-12-16"),
                _release("example-flash", "Example 5 Flash"),
            ],
            id="day-mismatch",
        ),
        pytest.param(
            [
                _release("example-nano", "Example 5 Nano", lab="Other AI"),
                _release("example-flash", "Example 5 Flash"),
            ],
            id="lab-mismatch",
        ),
        pytest.param(
            [
                _release("example-nano", "Example 5 Mini"),
                _release("example-flash", "Example 5 Flash"),
            ],
            id="model-mismatch",
        ),
        pytest.param(
            [
                _release("example-nano", "Example 5 Nano", sourcing="secondary"),
                _release("example-flash", "Example 5 Flash"),
            ],
            id="sourcing-mismatch",
        ),
        pytest.param(
            [
                _release("example-dup", "Example 5 Nano"),
                _release("example-dup", "Example 5 Flash"),
            ],
            id="duplicate-id",
        ),
        pytest.param(
            [
                _release("example-nano", "Example 5 Nano", note=""),
                _release("example-flash", "Example 5 Flash"),
            ],
            id="empty-note",
        ),
        pytest.param(
            [
                _release("example-nano", "Example 5 Nano"),
                _release("example-flash", "Example 5 Flash"),
                _release(
                    "example-other-url",
                    "Example 5 Nano",
                    source="https://mistral.ai/news/other-fiction/",
                ),
            ],
            id="same-model-day-other-url",
        ),
    ],
)
def test_resolve_group_holds_on_invalid_releases(releases: list[dict]) -> None:
    with pytest.raises(Hold):
        resolve_group(_data(releases), SPEC, prior=set(), excluded=set())


def test_resolve_group_holds_when_prior_contains_url() -> None:
    data = _data(
        [
            _release("example-nano", "Example 5 Nano"),
            _release("example-flash", "Example 5 Flash"),
        ]
    )
    with pytest.raises(Hold):
        resolve_group(data, SPEC, prior={SPEC.url}, excluded=set())


@pytest.mark.parametrize("excluded_url", [SPEC.url, SPEC.url.rstrip("/")])
def test_resolve_group_holds_when_excluded_contains_source_digest(excluded_url) -> None:
    data = _data(
        [
            _release("example-nano", "Example 5 Nano"),
            _release("example-flash", "Example 5 Flash"),
        ]
    )
    token = digest(encoded(("source", excluded_url)))
    with pytest.raises(Hold):
        resolve_group(data, SPEC, prior=set(), excluded={token})


def _replay(data, spec, pins):
    from pjt03.discovery.record_replay import prepare_replay

    return prepare_replay(data, spec, pins=pins, prior=set(), excluded=set(), run_id="test-2026")


@pytest.mark.parametrize("models", [SPEC.models[:1], SPEC.models])
def test_isolated_editor_input(models):
    from dataclasses import replace

    from pjt03.discovery.briefs import CURVE, LICENSE
    from pjt03.editorial.paper_pilot import inputs

    spec = replace(SPEC, models=models)
    rows = [_release(str(i), name) for i, name in enumerate(models)]
    data = _data(
        [*rows, _release("other", "Not selected", source="https://example.org/no", note="SECRET")]
    )
    data.update(
        url="https://durabilitycurve.com/chart/",
        license=f"CC BY 4.0 · {LICENSE}",
        cite_as="The Durability Curve",
    )
    pins = tuple((r["id"], digest(encoded(r["note"]))) for r in rows)
    item = _replay(data, spec, pins)
    assert LICENSE in item.attribution and CURVE in item.attribution
    event = item.event
    assert not event.lead.source.allow_model_input
    assert event.event_id != digest(encoded(("source", SPEC.url)))
    _, payload = inputs(event, "select", daily=True)
    assert all(name.encode() in payload for name in models)
    assert "公開記録".encode() in payload and b"SECRET" not in payload
    assert SPEC.url.encode() not in payload
    rows[0]["note"] += " correction"
    with pytest.raises(Hold, match="PERMISSION_CHANGED"):
        _replay(data, spec, pins)


@pytest.mark.parametrize(
    "mutate", [None, "select", "article", "check", "excluded", "revoked", "transient", "budget"]
)
def test_record_stages(monkeypatch, mutate):
    from test_paper_pilot import SAMPLE

    from pjt03.discovery.briefs import LICENSE
    from pjt03.editorial.selection import ROOT

    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from replay_records import evaluate_record

    data = _data([_release(str(i), m) for i, m in enumerate(SPEC.models)])
    data.update(url="https://durabilitycurve.com/chart/", license=f"CC BY 4.0 · {LICENSE}")
    opts = dict(
        pins=tuple((r["id"], digest(encoded(r["note"]))) for r in data["releases"]),
        prior=set(),
        excluded=set(),
        run_id="test",
    )
    calls = []

    reads = 0

    def read():
        nonlocal reads
        reads += 1
        if mutate == "transient" and reads == 2:
            return data, SPEC, dict(opts, prior={SPEC.url})
        return data, SPEC, opts

    def invoke(event, stage, **fields):
        calls.append(stage)
        if stage == mutate or mutate == "revoked":
            opts["prior"].add(SPEC.url)
        if mutate == "budget":
            raise Hold("BUDGET_BLOCKED")
        if mutate in ("excluded", "revoked"):
            return dict(
                SAMPLE["responses"]["select"],
                primary=None,
                related=[],
                topic=None,
                relation=None,
                strength="該当なし",
                evidence=None,
                condition=None,
                deadline=None,
                deadline_evidence=None,
                nearest_topic=None,
                proximity="低",
            )
        if stage == "check":
            return dict(SAMPLE["responses"][stage], reference=fields["reference"])
        return SAMPLE["responses"][stage]

    order = ["select", "article", "check"]
    if mutate == "excluded":
        report = evaluate_record(read, invoke, grant="test")
        assert report["state"] == "EXCLUDED" and calls == ["select"]
    elif mutate in ("transient", "budget"):
        with pytest.raises(
            Hold, match="BUDGET_BLOCKED" if mutate == "budget" else "EVIDENCE_REQUIRED"
        ):
            evaluate_record(read, invoke, grant="test")
        assert calls == ([] if mutate == "transient" else ["select"])
    elif mutate:
        with pytest.raises(Hold, match="EVIDENCE_REQUIRED"):
            evaluate_record(read, invoke, grant="test")
        assert calls == order[: order.index("select" if mutate == "revoked" else mutate) + 1]
    else:
        report = evaluate_record(read, invoke, grant="test")
        assert report["trial_only"] and report["stages"] == calls == order
        assert len(report["record_version"]) == 64
        assert report["state"] in ("HELD", "VERIFIED")
        assert not {"article", "reference", "question", "source_data"} & report.keys()


@pytest.mark.parametrize("url", [None, "http://example.com/invalid", SPEC.url.rstrip("/")])
def test_unresolved_same_lab_variant(url):
    rows = [_release(str(i), name) for i, name in enumerate(SPEC.models)]
    rows.append(_release("extra", "Example 5 Pro", source=url))
    with pytest.raises(Hold, match="EVIDENCE_REQUIRED"):
        resolve_group(_data(rows), SPEC, prior=set(), excluded=set())


@pytest.mark.parametrize(
    "change",
    [
        dict(issuer="Meta"),
        dict(day="2026-12-20"),
        dict(models=()),
        dict(models=("A", "B", "C")),
        dict(models=("Example 5 Nano", "Ｅxample 5 Nano")),
    ],
)
def test_invalid_group(change):
    from dataclasses import replace

    rows = [_release(str(i), name) for i, name in enumerate(SPEC.models)]
    with pytest.raises(Hold, match="EVIDENCE_REQUIRED"):
        resolve_group(_data(rows), replace(SPEC, **change), prior=set(), excluded=set())
