"""Real HTTP handler and HTML over an in-memory socket, without binding a port."""

import base64
import re
from http.client import HTTPResponse
from io import BytesIO
from unittest.mock import Mock
from urllib.parse import urlencode

import pytest
from test_daily_pages import sample

from pjt03.adapters.dynamo import Conflict
from pjt03.daily import http
from pjt03.editorial.selection import Hold
from pjt03.learning.scoring import feedback

_HOST = "127.0.0.1:8765"
_AUTH = "Basic " + base64.b64encode(b"admin:test-pass").decode()
_ANSWER = {"id": "abc", "version": "3", "choice": "1", "reason": "2"}


@pytest.fixture
def app(monkeypatch):
    desk = Mock()
    desk.reviews.return_value = []
    desk.listing.return_value = ([sample(version=3)], "配信しました")
    desk.admin.return_value = [sample(version=3, state="READY")]
    desk.answer.return_value = (sample(version=3), feedback(sample()["question"], 1, 2))
    desk.detail.return_value = sample(version=3)
    monkeypatch.setattr(http._Loopback, "server_bind", lambda self: None)
    monkeypatch.setattr(http._Loopback, "server_activate", lambda self: None)
    with http.server(desk, "test-pass") as listener:
        assert listener.server_address == ("127.0.0.1", 8765)
        listener.server_port = 8765

        def request(path, data=None, *, auth=False, headers=None):
            method = "GET" if data is None else "POST"
            body = urlencode(data, doseq=True) if data is not None else ""
            fields = {"Host": _HOST}
            if auth:
                fields["Authorization"] = _AUTH
            if data is not None:
                fields.update(
                    {
                        "Content-Length": str(len(body)),
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Origin": "http://" + _HOST,
                    }
                )
            fields.update(headers or {})
            head = "".join(f"{k}: {v}\r\n" for k, v in fields.items() if v is not None)
            raw = f"{method} {path} HTTP/1.1\r\n{head}\r\n{body}".encode()
            sent = BytesIO()
            sock = Mock()
            sock.makefile.return_value = BytesIO(raw)
            sock.sendall.side_effect = sent.write
            listener.finish_request(sock, ("127.0.0.1", 50000))
            sent.seek(0)
            sock.makefile.return_value = sent
            response = HTTPResponse(sock)
            response.begin()
            html = response.read().decode()
            assert response.getheader("Cache-Control") == "no-store"
            assert "frame-ancestors 'none'" in response.getheader("Content-Security-Policy")
            assert response.getheader("Referrer-Policy") == "same-origin"
            assert response.getheader("X-Content-Type-Options") == "nosniff"
            return response.status, response.headers, html

        yield desk, request


def test_reader(app):
    desk, req = app
    status, _, html = req("/?q=AI+Lab&lecture=4&since=2027-02-08&through=")
    assert status == 200 and "配信しました" in html and 'href="/news/abc"' in html
    desk.listing.assert_called_once_with("AI Lab", "4", "2027-02-08", "")
    status, _, html = req("/news/abc")
    assert status == 200 and "正答の根拠" not in html
    desk.detail.assert_called_once_with("abc")
    status, _, html = req("/answer", _ANSWER)
    desk.answer.assert_called_once_with("abc", 3, 1, 2)
    assert status == 200 and "正答の根拠" in html
    desk.detail.return_value = sample(state="HIDDEN")
    assert req("/news/abc")[0] == 404


def test_host_origin_and_body_limits_before_post(app):
    desk, req = app
    assert req("/", headers={"Host": "other.example"})[0] == 403
    for bad in (None, "null", "http://localhost:8765", "http://127.0.0.1:9999"):
        assert req("/answer", _ANSWER, headers={"Origin": bad})[0] == 403
    assert req("/answer", _ANSWER, headers={"Transfer-Encoding": "chunked"})[0] == 415
    assert req("/answer", _ANSWER, headers={"Content-Type": "text/plain"})[0] == 415
    assert req("/answer", _ANSWER, headers={"Content-Length": "100000"})[0] == 413
    assert req("/answer", _ANSWER, headers={"Content-Length": "12\r\nContent-Length: 12"})[0] == 413
    assert not desk.mock_calls


def test_bad_parameters_do_not_reach_desk(app):
    desk, req = app
    for change in (
        {"version": "2.1"},
        {"choice": "3"},
        {"reason": "-1"},
        {"reason": ["0", "1"]},
        {"extra": "y"},
    ):
        assert req("/answer", _ANSWER | change)[0] == 400
    for query in (
        "lecture=14",
        "q=a&q=b",
        "since=2027-02-30",
        "since=2027-02-02&through=2027-02-01",
        "q=%FF",
        "q=%GH",
    ):
        assert req("/?" + query)[0] == 400
    assert not desk.mock_calls


def test_admin_needs_both_authentication_and_form_token(app):
    desk, req = app
    status, headers, html = req("/admin")
    assert status == 401 and "Basic" in headers["WWW-Authenticate"] and "原文の抜粋" not in html
    assert req("/admin", headers={"Authorization": "Basic bad"})[0] == 401
    assert req("/admin", auth=True, headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    desk.admin.assert_not_called()
    status, _, html = req("/admin", auth=True)
    assert status == 200 and "原文の抜粋" in html
    token = re.search(r'name="token" value="([^"]+)"', html).group(1)
    decision = {
        "id": "abc",
        "version": "3",
        "reason": " 確認済 ",
        "action": "approve_both",
        "confirmed": "yes",
        "confirmed_article_format": "legacy",
        "token": token,
    }
    assert 'name="confirmed_article_format" value="legacy"' in html and 'autocomplete="off"' in html
    assert req("/admin", decision)[0] == 401
    assert req("/admin", decision | {"token": "invalid"}, auth=True)[0] == 403
    assert req("/admin", decision | {"action": "publish"}, auth=True)[0] == 400
    assert req("/admin", decision | {"reason": "  "}, auth=True)[0] == 400
    desk.decide.assert_not_called()
    status, headers, _ = req("/admin", decision, auth=True)
    assert status == 303 and headers["Location"] == "/admin"
    desk.decide.assert_called_once_with(
        "abc", 3, "approve_both", "確認済", confirmed=True, confirmed_article_format="legacy"
    )


def test_failed_requests_do_not_disclose_errors_or_appear_in_logs(app, capsys):
    desk, req = app
    desk.detail.side_effect = Hold("private-record")
    desk.answer.side_effect = Conflict("private-conflict")
    desk.admin.side_effect = RuntimeError("private-token")
    responses = [req("/news/private-id"), req("/answer", _ANSWER), req("/admin", auth=True)]
    assert [r[0] for r in responses] == [404, 409, 500]
    assert all("private-" not in html for _, _, html in responses)
    assert capsys.readouterr() == ("", "")


def test_blank_admin_password_not_allowed():
    with pytest.raises(ValueError):
        http.server(Mock(), "  ")


def test_edit_is_strictly_scoped_and_requires_token(app, monkeypatch):
    desk, req = app
    desk.admin.return_value[0]["editable"] = True
    _, _, html = req("/admin", auth=True)
    assert "原稿を編集" in html and "設問を編集" in html
    token = re.search(r'name="token" value="([^"]+)"', html).group(1)
    values = {k: sample()[k] for k in http.FIELDS}
    form = dict(id="abc", version="3", reason="修正", action="edit_article", token=token, **values)
    edit = Mock()
    monkeypatch.setattr(http, "edit", edit)
    assert req("/admin", form)[0] == 401
    assert req("/admin", form | {"token": "wrong"}, auth=True)[0] == 403
    assert req("/admin", form | {"state": "APPROVED"}, auth=True)[0] == 400
    assert req("/admin", form, auth=True)[0] == 303
    edit.assert_called_once_with(desk, "abc", 3, "article", values, "修正")
    desk.decide.assert_not_called()


def test_six_confirmation_is_required_only_to_approve(app):
    desk, req = app
    desk.admin.return_value = [
        sample(version=3, state="READY", article_format="six", question=None, detail="詳しい内容。")
    ]
    status, _, html = req("/admin", auth=True)
    assert status == 200 and "自動照合の対象外" in html
    assert 'name="confirmed_article_format" value="six"' in html
    token = re.search(r'name="token" value="([^"]+)"', html).group(1)
    form = dict(
        id="abc",
        version=3,
        reason="確認済",
        action="approve",
        token=token,
        confirmed_article_format="six",
    )
    assert req("/admin", form, auth=True)[0] == 400
    desk.decide.assert_not_called()
    assert req("/admin", dict(form, confirmed="yes"), auth=True)[0] == 303
    desk.decide.assert_called_once_with(
        "abc", 3, "approve", "確認済", confirmed=True, confirmed_article_format="six"
    )
    assert req("/admin", dict(form, action="reject"), auth=True)[0] == 303
    desk.decide.assert_called_with("abc", 3, "reject", "確認済")
