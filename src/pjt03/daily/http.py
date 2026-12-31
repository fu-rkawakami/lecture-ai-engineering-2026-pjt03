"""Loopback daily news. Only operators authenticate, no access or exception logs."""

import base64
import re
import secrets
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

from pjt03.adapters.dynamo import Conflict
from pjt03.daily import pages
from pjt03.daily.revision import BODY_LABELS, FIELDS, QUIZ, SIX_LABELS, edit, fields_for
from pjt03.editorial.selection import Hold

PORT = 8765
_MAX_FORM = 16 * 1024
_FILTERS = ("q", "lecture", "since", "through")
_ACTIONS = {"approve", "approve_both", "approve_question", "reject", "hide"}


def _fields(raw: str, names: tuple[str, ...], *, optional=False, warnings=False) -> dict[str, str]:
    if re.search(r"%(?![0-9a-fA-F]{2})", raw):
        raise ValueError
    pairs = parse_qsl(
        raw,
        keep_blank_values=True,
        strict_parsing=True,
        errors="strict",
        max_num_fields=len(names) + (_MAX_FORM // 64 if warnings else 0),
    )
    values = dict(pairs)
    if warnings:
        names += tuple(k for k in values if re.fullmatch("warning_[a-f0-9]{64}", k))
    if len(pairs) != len(values) or values.keys() - set(names):
        raise ValueError
    if not optional and not all(values.get(k, "").strip() for k in names):
        raise ValueError
    if any("\x00" in v for v in values.values()):
        raise ValueError
    return values


def _filters(raw: str) -> tuple[str, ...]:
    args = _fields(raw, _FILTERS, optional=True)
    q, lecture, since, through = (args.get(k, "") for k in _FILTERS)
    if len(q) > 120 or (lecture and lecture not in {str(n) for n in range(1, 14)}):
        raise ValueError
    for value in (since, through):
        if value and date.fromisoformat(value).isoformat() != value:
            raise ValueError
    if since and through and since > through:
        raise ValueError
    return q, lecture, since, through


class _Loopback(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # Do not let socketserver log traceback data after a disconnected request.
        pass


def server(desk, password: str, port: int = PORT):
    if not isinstance(password, str) or not password.strip():
        raise ValueError("MISSING_PASSWORD")
    auth = b"Basic " + base64.b64encode(("admin:" + password).encode())
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *_):
            pass

        def send_error(self, code, message=None, explain=None):
            self.reply(code, pages.error("リクエストを処理できません。"))

        def reply(self, code, html="", *, location=None):
            data = html.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", pages.CSP + "; frame-ancestors 'none'")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            # Keep Origin on same-origin form posts while suppressing external referrers.
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            if code == 401:
                self.send_header("WWW-Authenticate", 'Basic realm="PJT03", charset="UTF-8"')
            if location:
                self.send_header("Location", location)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def single(self, name):
            values = self.headers.get_all(name, [])
            return values[0] if len(values) == 1 else ""

        def do_GET(self):
            self.route(False)

        def do_POST(self):
            self.route(True)

        def route(self, post):
            try:
                host = self.single("Host")
                port = self.server.server_port
                if host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
                    return self.send_error(403)
                if (post or "Origin" in self.headers) and self.single("Origin") != "http://" + host:
                    return self.send_error(403)
                url = urlsplit(self.path)
                if url.scheme or url.netloc or url.fragment or not self.path.startswith("/"):
                    return self.send_error(400)
                if url.path == "/admin":
                    if self.headers.get("Sec-Fetch-Site") not in (None, "none", "same-origin"):
                        return self.send_error(403)
                    if not secrets.compare_digest(self.single("Authorization").encode(), auth):
                        return self.reply(401, pages.error("運営用の認証が必要です。"))
                if url.path != "/" and url.query:
                    return self.send_error(400)
                if post:
                    return self.submit(url.path)
                if url.path == "/":
                    filters = _filters(url.query)
                    items, status = desk.listing(*filters)
                    return self.reply(200, pages.index(items, status, *filters))
                if url.path == "/admin":
                    return self.reply(200, pages.admin(desk.admin(), token, desk.reviews()))
                if re.fullmatch(r"/news/[^/]+", url.path):
                    item = desk.detail(unquote(url.path[6:], errors="strict"))
                    if item and item.get("state") == "PUBLISHED":
                        return self.reply(200, pages.detail(item))
                self.send_error(404)
            except Hold, Conflict:
                if not post:
                    return self.reply(404, pages.error("現在このページを表示できません。"))
                self.reply(
                    409, pages.error("処理できませんでした。最新の版を開いて確認してください。")
                )
            except ValueError:
                self.reply(400, pages.error("入力内容や日付の範囲を確認してください。"))
            except Exception:
                self.send_error(500)

        def submit(self, path):
            if path not in ("/answer", "/admin"):
                return self.send_error(404)
            if (
                "Transfer-Encoding" in self.headers
                or self.single("Content-Type").split(";")[0].strip().lower()
                != "application/x-www-form-urlencoded"
            ):
                return self.send_error(415)
            size = self.single("Content-Length")
            if not size.isdecimal() or not 0 < int(size) <= _MAX_FORM:
                return self.send_error(413)
            body = self.rfile.read(int(size))
            if len(body) != int(size):
                return self.send_error(400)
            keys = ("choice",) if path == "/answer" else ("action", "token")
            required = ("id", "version", "reason", *keys)
            if path == "/admin":
                raw = body.decode()
                meta = _fields(
                    raw,
                    (
                        *required,
                        *FIELDS,
                        *BODY_LABELS,
                        "related_note",
                        *QUIZ,
                        "confirmed",
                        "confirmed_article_format",
                    ),
                    optional=True,
                    warnings=True,
                )
                warning_fields = tuple(k for k in meta if k.startswith("warning_"))
                if warning_fields:
                    if meta.get("action") not in ("approve", "reject") or any(
                        meta[k] not in ("ok", "fix") for k in warning_fields
                    ):
                        raise ValueError
                    required += warning_fields
                if meta.get("action") in ("edit_article", "edit_question"):
                    labels = (
                        SIX_LABELS
                        if SIX_LABELS.keys() <= meta.keys() and "example" not in meta
                        else fields_for(meta)
                    )
                    required += tuple(labels if meta["action"] == "edit_article" else QUIZ)
                else:
                    if "confirmed_article_format" in meta:
                        required += ("confirmed_article_format",)
                        if (
                            meta.get("action") in ("approve", "approve_both")
                            and "confirmed" not in meta
                        ):
                            raise ValueError
                    if "confirmed" in meta:
                        if meta["confirmed"] != "yes":
                            raise ValueError
                        required += ("confirmed",)
            data = _fields(body.decode(), required)
            if not re.fullmatch(r"[0-9]{1,18}", data["version"]):
                return self.send_error(400)
            ident, version = data["id"], int(data["version"])
            if path == "/answer":
                if not all(data[k] in ("0", "1", "2") for k in ("choice", "reason")):
                    return self.send_error(400)
                item, result = desk.answer(ident, version, int(data["choice"]), int(data["reason"]))
                return self.reply(200, pages.detail(item, result))
            if not secrets.compare_digest(data["token"].encode(), token.encode()):
                return self.send_error(403)
            reason = " ".join(data["reason"].strip().splitlines())
            action = data["action"]
            if action in ("edit_article", "edit_question"):
                values = {k: data[k] for k in (labels if action == "edit_article" else QUIZ)}
                if action == "edit_question":
                    for k in ("choices", "conditions", "reasons", "answer"):
                        values[k] = values[k].splitlines()
                    values["answer"] = [int(x) - 1 for x in values["answer"]]
                edit(desk, ident, version, action[5:], values, reason)
            elif action not in _ACTIONS:
                return self.send_error(400)
            elif "confirmed" in data:
                if action in ("approve", "approve_both") and "confirmed_article_format" in data:
                    desk.decide(
                        ident,
                        version,
                        action,
                        reason,
                        confirmed=True,
                        confirmed_article_format=data["confirmed_article_format"],
                        **(
                            {
                                "warning_reviews": [
                                    dict(id=k.removeprefix("warning_"), decision=data[k])
                                    for k in warning_fields
                                ]
                            }
                            if warning_fields
                            else {}
                        ),
                    )
                else:
                    desk.decide(ident, version, action, reason, confirmed=True)
            else:
                desk.decide(ident, version, action, reason)
            self.reply(303, location="/admin")

    return _Loopback(("127.0.0.1", port), Handler)
