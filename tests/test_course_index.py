"""F02/08. Fictional v2 blocks, no distributed index or real inference."""

import json
import sqlite3
from contextlib import closing

import pytest
from test_operations import EVENING, call, mock_services, start, wake
from test_operations import env as env

from pjt03.adapters import models
from pjt03.common.config import Hold, digest
from pjt03.editorial import course_index as index
from pjt03.evaluation.metrics import lecture_match


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    path = tmp_path / "index.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE index_meta(key TEXT, value TEXT);
        INSERT INTO index_meta VALUES ('schema_version','2');
        CREATE TABLE lectures(course_slug TEXT, slug TEXT);
        CREATE TABLE materials(id TEXT, course_slug TEXT, lecture_slug TEXT, visible INTEGER);
        CREATE TABLE blocks(id INTEGER PRIMARY KEY, material_id TEXT, content TEXT);
        """)
        for i in range(1, 10):
            slug = f"l{i}"
            db.execute("INSERT INTO lectures VALUES ('aie',?)", (slug,))
            db.execute("INSERT INTO materials VALUES (?,'aie',?,1)", (slug, slug))
            content = (
                "private-only-marker question search accuracy 検索精度"
                if i in (5, 9)
                else f"other topic{i}"
            )
            db.execute("INSERT INTO blocks(material_id,content) VALUES (?,?)", (slug, content))
        for course, visible in [("different", 1), ("aie", 0)]:
            key = f"hidden-{course}"
            db.execute("INSERT INTO lectures VALUES (?,'l1')", (course,))
            db.execute("INSERT INTO materials VALUES (?,?,'l1',?)", (key, course, visible))
            db.execute(
                "INSERT INTO blocks(material_id,content) VALUES (?,'invisible forbidden')", (key,)
            )
        db.commit()
    manifest = dict(
        course="aie",
        purpose="PJT03",
        lectures={f"l{i}": i for i in range(1, 9)},
        private=True,
        training_disabled=True,
        provider="openai",
        until="2027-02-15T00:00:00+09:00",
        sha256=digest(path.read_bytes()),
    )

    def write(**changes):
        (tmp_path / "policy.private.json").write_text(json.dumps(manifest | changes))

    write()
    monkeypatch.setenv("PJT03_COURSE_INDEX", "enabled")
    monkeypatch.setattr(index, "ROOT", tmp_path)
    return write


def test_scope_and_query_only(corpus, tmp_path):
    for query in ("question SEARCH", "検索精度"):
        hits = index.retrieve(tmp_path, query, EVENING)
        assert [r["lecture"] for r in hits] == [5]
        assert set(hits[0]) == {"lecture", "matched"}
        assert all(token in query.casefold() for token in hits[0]["matched"])
    assert not index.retrieve(tmp_path, "invisible forbidden", EVENING)
    assert not index.retrieve(tmp_path, "search", EVENING)
    assert not index.hints(None, "article", "google", EVENING)
    with pytest.raises(Hold):
        index.hints(None, "select", "other", EVENING)


@pytest.mark.parametrize(
    "update",
    [
        {"private": False},
        {"purpose": "PJT01"},
        {"training_disabled": False},
        {"training_disabled": 1},
        {"provider": "google"},
        {"course": "unknown"},
        {"until": EVENING.isoformat()},
        {"lectures": {"l9": 9}},
        {"sha256": "mismatch"},
    ],
)
def test_reject_invalid_grant(tmp_path, corpus, update):
    assert index.retrieve(tmp_path, "question search", EVENING)
    corpus(**update)
    with pytest.raises(Hold, match="COURSE_INDEX_UNAVAILABLE"):
        index.retrieve(tmp_path, "question search", EVENING)


def test_inference_sees_only_query_matches(env, corpus, monkeypatch):
    calls = mock_services(env, monkeypatch)
    send = models.send_once
    seen = []

    def capture(route, prompt, data, *args, **kwargs):
        assert "private-only-marker" not in prompt + data.decode()
        payload = json.loads(data)
        if "course_matches" in payload:
            assert route.provider == "openai" and "lectures" in payload
            seen.append(payload["course_matches"])
        return send(route, prompt, data, *args, **kwargs)

    monkeypatch.setattr(models, "send_once", capture)
    start(env)
    assert wake(env) == "DONE"
    assert calls == ["rss", "select", "article", "check", "question"]
    assert len(seen) == 1 and [r["lecture"] for r in seen[0]] == [5]
    assert "private-only-marker" not in str(call(env, "admin/desk"))


def test_unauthorized_before_inference(env, corpus, monkeypatch):
    calls = mock_services(env, monkeypatch)
    start(env)
    corpus(training_disabled=False)
    wake(env)
    assert calls == ["rss"]


def test_paired_scores():
    data = dict(
        reference="assisted",
        rows=[
            dict(event="a", expected=8, before=2, after=8),
            dict(event="b", expected=9, before=9, after=None),
            dict(event="c", expected=0, before=None, after=2),
        ],
    )
    scores = lecture_match(data)
    assert scores["reference"] == "assisted"
    assert scores["groups"]["indexed"]["gained"] == 1
    assert type(scores["groups"]["indexed"]["gained"]) is int
    assert type(scores["groups"]["unindexed"]["lost"]) is int
    assert scores["groups"]["unindexed"]["lost"] == 1
    assert scores["groups"]["unrelated"]["before"]["rate"] == 0
    with pytest.raises(ValueError):
        lecture_match(dict(data, rows=data["rows"] * 2))


@pytest.fixture
def diagnostic(monkeypatch):
    from importlib import import_module
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return import_module("check_course_retrieval")


def test_private_retrieval_preflight(diagnostic, corpus, tmp_path, monkeypatch):
    from test_paper_pilot import manifest, papers

    probe = diagnostic
    path = tmp_path / "index.sqlite"
    blocks = index._load(
        path, digest(path.read_bytes()), "aie", tuple((f"l{i}", i) for i in range(1, 9))
    )
    batch = papers()
    for paper in batch:
        paper.update(title="question search", abstract="terracotta")
    batch[-1]["title"] = "terracotta"
    ref = dict(
        batch_sha256=manifest(batch),
        reference="assisted",
        by_version={row["id"]: 5 for row in reversed(batch)},
    )
    ref["by_version"][batch[0]["id"]] = 9
    ref["by_version"][batch[1]["id"]] = 0
    catalog = {str(n): f"テーマ{n}" for n in range(1, 14)}
    metrics = probe.check(batch, ref, blocks, catalog)
    assert metrics["indexed_top1"] == metrics["indexed_top3"] == dict(n=7, d=8, rate=7 / 8)
    assert metrics["hints_fit"] == 9 and metrics["no_hits"] == 1
    assert metrics["indexed_usable_top3"] == metrics["indexed_top3"]
    assert all(v["rate"] == 1 for v in metrics["outside_hints_fit"].values())
    original = probe.inputs

    def shrink(*args, **kwargs):
        if "course_matches" in kwargs:
            raise Hold("INPUT_TOO_LARGE")
        return original(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(probe, "inputs", shrink)
        limited = probe.check(batch, ref, blocks, catalog)
    assert limited["indexed_top3"]["n"] == 7
    assert limited["indexed_usable_top3"]["n"] == 0
    assert limited["hints_too_large"] == 9
    assert all(v["n"] == 0 for v in limited["outside_hints_fit"].values())
    assert (
        probe.check(
            batch, dict(ref, by_version=dict.fromkeys(ref["by_version"], 0)), blocks, catalog
        )["indexed_top3"]["rate"]
        is None
    )
    assert "question" not in str(metrics) and "marker" not in str(metrics)
    with pytest.raises(ValueError):
        probe.check(batch, dict(ref, by_version={}), blocks, catalog)
    with pytest.raises(Hold):
        probe.check(batch, dict(ref, batch_sha256=""), blocks, catalog)
    with pytest.raises(ValueError):
        probe.check(
            batch, dict(ref, by_version=dict.fromkeys(ref["by_version"], True)), blocks, catalog
        )


def test_private_retrieval_rejects_ambiguous_files(
    diagnostic, corpus, tmp_path, monkeypatch, capsys
):
    from zipfile import ZipFile

    probe = diagnostic
    path = tmp_path / "index.sqlite"
    duplicate = tmp_path / "labels.private.json"
    duplicate.write_text('{"id": 5, "id": 8}')
    with pytest.raises(ValueError):
        probe.read(duplicate)
    with ZipFile(tmp_path / "index.zip", "w") as z:
        z.writestr("data/index.sqlite", b"mismatched")
    monkeypatch.setattr(
        "sys.argv",
        [
            "check",
            "--archive",
            str(tmp_path / "index.zip"),
            "--index",
            str(path),
            "--batch",
            "unused",
            "--reference",
            "unused",
            "--order-pdf",
            "unused",
        ],
    )
    with pytest.raises(SystemExit, match="preflight failed"):
        probe.main()
    assert capsys.readouterr() == ("", "")


def test_pairwise_accuracy_is_not_inflated_by_recovered_outputs():
    rows = [
        dict(event="recovered", expected=3, before=None, after=3),
        dict(event="downgrade", expected=5, before=5, after=0),
        dict(event="missing", expected=2, before=None, after=None),
        dict(event="rejected", expected=0, before=0, after=0),
    ]
    groups = lecture_match(dict(reference="assisted", rows=rows))["groups"]
    g = groups["indexed"]
    assert g["before"] == g["after"] == dict(n=1, d=3, rate=1 / 3)
    assert (g["gained"], g["lost"]) == (1, 1)
    assert (g["missing_before"], g["missing_after"]) == (2, 1)
    assert g["paired_before"] == dict(n=1, d=1, rate=1)
    assert g["paired_after"] == dict(n=0, d=1, rate=0)
    assert groups["unrelated"]["paired_before"]["n"] == 1
    assert groups["unindexed"]["paired_after"]["rate"] is None


def test_unrelated_is_distinct_from_missing_and_unindexed():
    rows = [
        dict(event="last", expected=13, before=12, after=13),
        dict(event="wrong", expected=0, before=0, after=1),
        dict(event="missing", expected=0, before=None, after=0),
    ]
    groups = lecture_match(dict(reference="human", rows=rows))["groups"]
    assert groups["unindexed"]["gained"] == 1
    g = groups["unrelated"]
    assert (g["gained"], g["lost"], g["missing_before"]) == (1, 1, 1)
    assert g["paired_before"]["rate"] == 1
    assert g["paired_after"]["rate"] == 0


@pytest.mark.parametrize("bad", [None, False, -1, 14, 1.0])
def test_invalid_reference_lecture(bad):
    with pytest.raises(ValueError):
        lecture_match(
            dict(reference="human", rows=[dict(event="bad", expected=bad, before=1, after=1)])
        )


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        dict(reference="other", rows=[{}]),
        dict(reference="human", rows=[]),
        dict(reference="assisted", rows=[None]),
    ],
)
def test_invalid_lecture_match_input(bad):
    with pytest.raises(ValueError):
        lecture_match(bad)
