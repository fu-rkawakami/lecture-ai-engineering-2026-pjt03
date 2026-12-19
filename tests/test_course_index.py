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
