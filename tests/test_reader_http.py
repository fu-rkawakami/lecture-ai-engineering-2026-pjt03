"""The real handler, synthetic papers and a memory socket. No network or private files."""

import json
from http.client import HTTPResponse
from io import BytesIO
from unittest.mock import Mock

import pytest
from test_paper_pilot import env as env
from test_paper_pilot import papers

from pjt03.common.clock import Clock, FixtureClock
from pjt03.common.config import Hold, digest, encoded
from pjt03.editorial import paper_pilot
from pjt03.editorial.checks import article
from pjt03.editorial.claims import reference_for_catalog
from pjt03.editorial.selection import TOPIC_BYTES, select
from pjt03.entrypoints import reader
from pjt03.reader.drafts import DraftShelf
from pjt03.reader.service import Reader, Role

HOST = "127.0.0.1:8766"


@pytest.fixture
def files(env, tmp_path):
    batch, report = tmp_path / "papers.json", tmp_path / "report.json"
    batch.write_bytes(encoded(papers()))
    report.write_bytes(encoded(env.invoke()))
    return batch, report


def test_archived_discussion_claim_still_reads_with_its_original_number(files):
    _, report = files
    data = json.loads(report.read_bytes())
    row = data["rows"][0]
    claims = row["proof"]["claims"]
    text = row["article"]["discussion"]
    assert all(c["field"] != "discussion" for c in claims)
    claims.append(dict(claims[-1], field="discussion", sentence=len(claims), text=text))
    report.write_bytes(encoded(data))
    assert DraftShelf(*files).entries[0].report.article.discussion == text
    claims[-1]["text"] = "別の問い？"
    report.write_bytes(encoded(data))
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        DraftShelf(*files)


def test_archive_cannot_overwrite_a_bad_first_sentence_group(files):
    _, report = files
    data = json.loads(report.read_bytes())
    rows = data["rows"][0]["proof"]["claims"]
    first, second = rows[:2]
    rows[:2] = [dict(first, text="本文と違う先頭行。"), second, first]
    for row in rows:
        row["premise_ids"] = [i + int(i >= 2) for i in row["premise_ids"]]
    report.write_bytes(encoded(data))
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        DraftShelf(*files)


def test_archive_version_must_match_both_catalog_and_each_proof(files):
    batch, report = files
    result = json.loads(report.read_bytes())
    policy = result["policy"]
    policy["topic_hash"] = digest(TOPIC_BYTES)
    report.write_bytes(encoded(result))
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        DraftShelf(*files)
    events = paper_pilot.load_batch(json.loads(batch.read_bytes()), policy["manifest"])
    for event, row in zip(events, result["rows"], strict=True):
        if row["status"] == "DRAFT":
            selected = select(event, row["selection"])
            draft = article(row["article"], selected, ())
            row["proof"]["reference"] = reference_for_catalog(
                selected, draft, (digest(encoded(policy)),), policy["topic_hash"]
            )
    report.write_bytes(encoded(result))
    assert len(DraftShelf(*files).entries) == 3
    proof = next(r for r in result["rows"] if r["status"] == "DRAFT")["proof"]
    for name in ("source_id", "version"):
        saved, proof[name] = proof[name], "0" * 64
        report.write_bytes(encoded(result))
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            DraftShelf(*files)
        proof[name] = saved
    head = proof["claims"][0]
    saved_text = head["text"]
    head["text"] = "改" * len(saved_text)
    report.write_bytes(encoded(result))
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        DraftShelf(*files)
    head["text"] = saved_text
    good = dict(head)
    wrong = {"evidence": 0, "premise_ids": None, "sentence": "0", "text": 1, "reason": 1}
    for change in (
        *({k: v for k, v in good.items() if k != name} for name in good),
        good | {"end": None},
        *(good | {name: value} for name, value in wrong.items()),
        good | {"sentence": False, "field": None},
    ):
        proof["claims"][0] = change
        report.write_bytes(encoded(result))
        with pytest.raises(Hold, match="INVALID_OUTPUT"):
            DraftShelf(*files)
    proof["claims"][0] = head
    report.write_bytes(encoded(result))
    policy["topic_hash"] = "0" * 64
    report.write_bytes(encoded(result))
    with pytest.raises(Hold, match="PERMISSION_DENIED"):
        DraftShelf(*files)


def test_shelf_keeps_only_complete_drafts_and_never_counts_answers(files):
    _, report = files
    data = json.loads(report.read_bytes())
    data["rows"][0]["status"] = "HELD"
    del data["rows"][1]["question"]
    report.write_bytes(encoded(data))
    shelf = DraftShelf(*files)
    clock = FixtureClock(Clock().now())
    api = Reader(shelf, clock, lambda: Role.READER)
    [card] = api.news()["items"]
    detail = api.detail(card["entry_id"])
    draft = shelf.entries[0].report
    assert draft.selection.event == draft.event
    assert detail["sources"][0]["url"] == "https://arxiv.org/abs/" + draft.event.lead.version
    q = detail["question"]
    body = dict(
        entry_id=card["entry_id"],
        entry_version=card["entry_version"],
        question_version=q["question_version"],
        operation_id=detail["operation"]["operation_id"],
        choice=0,
        reason=0,
    )
    api.answer(q["question_id"], body)
    assert not api.counter.counts and not api.counter.receipts and not api._tickets
    clock.advance(900)
    with pytest.raises(reader.ApiError, match="OPERATION_EXPIRED"):
        api.answer(q["question_id"], body)
    body["operation_id"] = api.detail(card["entry_id"])["operation"]["operation_id"]
    assert "event_token" not in detail and not detail["record_events"]
    with pytest.raises(reader.ApiError, match="FORBIDDEN"):
        Reader(shelf, Clock(), lambda: Role.MONITOR).news()
    report.write_text("{}")
    with pytest.raises(reader.ApiError, match="UNAVAILABLE"):
        api.answer(q["question_id"], body)


@pytest.fixture
def http(files, tmp_path, monkeypatch):
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html><script>boot()</script></html>")
    js = static / "_next/static/page.js"
    js.parent.mkdir(parents=True)
    js.write_text("boot()")
    monkeypatch.setattr(reader.LocalServer, "server_bind", lambda self: None)
    monkeypatch.setattr(reader.LocalServer, "server_activate", lambda self: None)
    with reader.server(DraftShelf(*files), static, 8766) as listener:
        assert listener.server_address == ("127.0.0.1", 8766)
        listener.server_port = 8766

        def request(path, body=None, **headers):
            method = "GET" if body is None else "POST"
            fields = {"Host": HOST, "X-PJT03-Reader": "local", "Sec-Fetch-Site": "same-origin"}
            data = b""
            if body is not None:
                data = body if isinstance(body, bytes) else encoded(body)
                fields.update(
                    {
                        "Content-Type": "application/json",
                        "Content-Length": str(len(data)),
                        "Origin": "http://" + HOST,
                    }
                )
            fields.update(headers)
            head = "".join(f"{k}: {v}\r\n" for k, v in fields.items() if v is not None)
            sent, sock = BytesIO(), Mock()
            sock.makefile.return_value = BytesIO(
                f"{method} {path} HTTP/1.1\r\n{head}\r\n".encode() + data
            )
            sock.sendall.side_effect = sent.write
            listener.finish_request(sock, ("127.0.0.1", 50001))
            sent.seek(0)
            sock.makefile.return_value = sent
            res = HTTPResponse(sock)
            res.begin()
            assert res.getheader("Cache-Control") == "private, no-store"
            assert res.getheader("Referrer-Policy") == "no-referrer"
            return res.status, res.headers, res.read()

        yield request


def test_only_local_same_origin_can_read(http, capsys):
    code, headers, body = http("/")
    assert code == 200 and b"boot()" in body and "sha256-" in headers["Content-Security-Policy"]
    assert http("/_next/static/page.js")[0] == 200
    assert http("/_next/static/../../../report.json")[0] == http("/report.json")[0] == 404
    for fields in (
        {"Host": "other.invalid"},
        {"X-PJT03-Reader": None},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        assert http("/api/v1/news", **fields)[0] == 403
    for suffix in ("?q=a&q=b", "?lecture_no=999", "?q=%xz", "?self=a", "?entry_id=x"):
        assert http("/api/v1/news" + suffix)[0] == 400
    assert http("/api/v1/news?q=never_log_this")[0] == 200
    assert "never_log_this" not in repr(capsys.readouterr())


def test_local_preview_has_no_authenticated_interests(http):
    card = json.loads(http("/api/v1/news")[2])["items"][0]
    path = "/api/v1/news/" + card["entry_id"] + "/interest"
    version = card["entry_version"]
    assert http(path + "?entry_version=" + version)[0] == 404
    assert http(path, dict(entry_version=version, interested=True))[0] == 404


def test_submit_both_indices_via_http(http):
    page = json.loads(http("/api/v1/news")[2])
    assert len(page["items"]) == 3
    card = page["items"][0]
    code, _, raw = http("/api/v1/news/" + card["entry_id"])
    assert code == 200
    detail = json.loads(raw)
    assert all(
        key not in raw for key in (b'"answer"', b'"conditions"', b'"rationale"', b'"commentary"')
    )
    q = detail["question"]
    body = dict(
        entry_id=card["entry_id"],
        entry_version=card["entry_version"],
        question_version=q["question_version"],
        operation_id=detail["operation"]["operation_id"],
        choice=0,
        reason=0,
    )
    path = "/api/v1/practice/" + q["question_id"] + "/answers"
    assert http(path, body, Origin=None)[0] == 403
    assert http(path, body, Origin="http://other.invalid")[0] == 403
    assert http(path, b'{"choice":0,"choice":1}')[0] == 400
    assert http(path, body | {"choice": True})[0] == 400
    assert http(path, body | {"question_version": "other"})[0] == 409
    assert http(path, b"x" * 4097)[0] == 400
    verdicts = []
    for i in range(3):
        for j in range(3):
            code, _, raw = http(path, body | {"choice": i, "reason": j})
            assert code == 200
            result = json.loads(raw)
            assert result["commentary"]["explanation"] and result["solution"]["rationale"]
            verdicts.append(result["correct"])
    assert sum(verdicts) == 1
