"""Serve the exported Next.js reader and private development papers on loopback."""

import argparse
import base64
import hashlib
import json
import mimetypes
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from pjt03.common.clock import Clock
from pjt03.common.config import Hold, encoded
from pjt03.reader.contract import ApiError
from pjt03.reader.daily import DailyShelf
from pjt03.reader.drafts import DraftShelf
from pjt03.reader.service import Reader, Role

PREFIX = "/api/v1"
IDENTIFIER = r"([A-Za-z0-9_-]{1,128})"


def _pairs(items):
    data = dict(items)
    if len(data) != len(items):
        raise ValueError
    return data


def _query(query):
    if re.search(r"%(?![0-9a-fA-F]{2})", query):
        raise ValueError
    return _pairs(
        parse_qsl(
            query, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=5
        )
    )


def list_query(query):
    if "lecture_no" in query:
        if not re.fullmatch(r"[1-9][0-9]?", query["lecture_no"]):
            raise ValueError
        query["lecture_no"] = int(query["lecture_no"])
    return query


def _policy(html: bytes) -> str:
    # Static export embeds React bootstrapping data in inline scripts.
    scripts = re.findall(rb"<script\b[^>]*>(.*?)</script>", html, re.S)
    hashes = " ".join(
        sorted(
            {
                "'sha256-" + base64.b64encode(hashlib.sha256(script).digest()).decode() + "'"
                for script in scripts
                if script
            }
        )
    )
    return (
        "default-src 'none'; script-src 'self' " + hashes + "; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'; font-src 'self'; base-uri 'none'; "
        "frame-ancestors 'none'; form-action 'self'; object-src 'none'"
    )


class LocalServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # no request URLs, submitted answers or payloads in logs


def server(shelf: DraftShelf | DailyShelf, static: Path, port: int):
    api = Reader(shelf, Clock(), lambda: Role.READER)
    root = static.resolve(strict=True)
    html = (root / "index.html").read_bytes()
    if isinstance(shelf, DailyShelf):
        mode = "daily" if shelf.desk.permit.purpose == "daily" else "rehearsal"
        marker = f'<meta name="pjt03-edition" content="{mode}">'.encode()
        if b"</head>" not in html:
            raise ValueError("INVALID_BUILD")
        html = html.replace(b"</head>", marker + b"</head>", 1)
    policy = _policy(html)

    class Handler(BaseHTTPRequestHandler):
        timeout = 8
        server_version = "Reader"
        sys_version = ""

        def log_message(self, *_):
            pass

        def send_error(self, code, message=None, explain=None):
            self._reply(code, b"", "text/plain")

        def _reply(self, code, data, media="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header(
                "Content-Security-Policy",
                policy
                if media.startswith("text/html")
                else "default-src 'none'; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(data)

        def _file(self, path):
            if path == "/":
                return self._reply(200, html, "text/html; charset=utf-8")
            if path != "/icon.svg" and not path.startswith("/_next/static/"):
                return self.send_error(404)
            asset = (root / path[1:]).resolve()
            if (
                not asset.is_file()
                or not asset.is_relative_to(root)
                or (path != "/icon.svg" and not asset.is_relative_to(root / "_next/static"))
                or asset.suffix not in {".js", ".css", ".svg", ".woff2", ".png", ".webp"}
            ):
                return self.send_error(404)
            self._reply(
                200,
                asset.read_bytes(),
                mimetypes.guess_type(str(asset))[0] or "application/octet-stream",
            )

        def _body(self):
            if (
                self.headers.get_all("Content-Type") != ["application/json"]
                or "Transfer-Encoding" in self.headers
            ):
                raise ValueError
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or not lengths[0].isdigit() or not 0 < int(lengths[0]) <= 4096:
                raise ValueError
            return json.loads(self.rfile.read(int(lengths[0])).decode(), object_pairs_hook=_pairs)

        def _dispatch(self, post):
            host = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get_all("Host") != [host]:
                raise ApiError(403, "FORBIDDEN")
            if post or "Origin" in self.headers:
                if self.headers.get_all("Origin") != ["http://" + host]:
                    raise ApiError(403, "FORBIDDEN")
            url = urlsplit(self.path)
            if url.scheme or url.netloc or url.fragment or len(self.path) > 4096:
                raise ValueError
            if not post and not url.path.startswith(PREFIX + "/"):
                return self._file(url.path)
            if (
                self.headers.get_all("X-PJT03-Reader") != ["local"]
                or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
            ):
                raise ApiError(403, "FORBIDDEN")
            query = _query(url.query)
            if not post and url.path == PREFIX + "/news":
                result = api.news(**list_query(query))
            elif not post and (detail := re.fullmatch(PREFIX + "/news/" + IDENTIFIER, url.path)):
                if query.keys() - {"via"}:
                    raise ValueError
                result = api.detail(detail[1], **query)
            elif post and (
                answer := re.fullmatch(PREFIX + "/practice/" + IDENTIFIER + "/answers", url.path)
            ):
                if query:
                    raise ValueError
                result = api.answer(answer[1], self._body())
            else:
                raise ApiError(404, "UNAVAILABLE")
            return self._reply(200, encoded(result))

        def _request(self, post):
            try:
                self._dispatch(post)
            except ApiError as error:
                self._reply(error.status, encoded({"code": error.code}))
            except ValueError, RecursionError:
                self._reply(400, b'{"code":"INVALID_INPUT"}')
            except Exception:
                self._reply(500, b'{"code":"INTERNAL_ERROR"}')

        def do_GET(self):
            self._request(False)

        def do_POST(self):
            self._request(True)

    return LocalServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--static", type=Path, default=Path("web/out"))
    parser.add_argument("--papers", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    try:
        shelf = DraftShelf(args.papers, args.report)
        http = server(shelf, args.static, args.port)
    except Hold as error:
        parser.error("開発用原稿を確認できません。" + error.reason)
    except OSError, ValueError, TypeError, KeyError, OverflowError:
        parser.error("入力、ビルド済みの画面、ポートを確認してください。")
    with http:
        print(
            f"開発用・未承認  {len(shelf.entries)}件  http://127.0.0.1:{http.server_port}/",
            flush=True,
        )
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
