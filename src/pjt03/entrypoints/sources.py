"""A04 local-only UI. No remote administration and no network requests on startup."""

import argparse
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pjt03.administration.policy import DEFAULTS, Invalid
from pjt03.administration.registry import Registry
from pjt03.common.config import encoded
from pjt03.entrypoints.observe import SETTINGS_PATH

ASSETS = Path(__file__).parent / "source_assets"
MAX_POST = 16 * 1024


def render(state: dict, *, token: str = "", demo: dict | None = None) -> str:
    if not token and not demo:
        raise ValueError("MISSING_SESSION")
    nonce = token or "localdemo"
    data = encoded(dict(state=state, defaults=DEFAULTS, demo=demo)).decode()
    safe = data.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    return (
        (ASSETS / "sources.html")
        .read_text()
        .replace("__CONNECT__", "'none'" if demo else "'self'")
        .replace("__NONCE__", nonce)
        .replace("/* STYLE */", (ASSETS / "sources.css").read_text())
        .replace("/* SCRIPT */", (ASSETS / "sources.js").read_text())
        .replace("__SEED__", safe)
    )


def server(catalog: Registry, port: int = 8765):
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            # Neither accidental URLs nor denial details go into access logs.
            pass

        def reply(self, code, body, mime="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.end_headers()
            self.wfile.write(body)

        def valid_host(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def error(self, code, error):
            self.reply(code, encoded(dict(error=error)))

        def do_GET(self):
            if not self.valid_host() or self.path != "/":
                return self.error(404, "MISSING")
            try:
                body = render(catalog.view(), token=token)
            except Exception:
                return self.reply(
                    500,
                    "設定ファイルを読み込めません。内容を確認してください。".encode(),
                    "text/plain",
                )
            self.reply(200, body.encode(), "text/html")

        def do_POST(self):
            if not (
                self.valid_host()
                and self.path == "/sources"
                and self.headers.get("Origin") == f"http://127.0.0.1:{self.server.server_port}"
                and self.headers.get("Content-Type") == "application/json"
                and self.headers.get("X-PJT03-Session") == token
                and not self.headers.get("Transfer-Encoding")
            ):
                return self.error(403, "DENIED")
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= MAX_POST:
                    return self.error(413, "CONFIG")
                req = json.loads(self.rfile.read(length))
                result = catalog.command(req)
                self.reply(200, encoded(dict(result=result, state=catalog.view())))
            except Invalid as e:
                return self.error(409 if str(e) == "CONFLICT" else 400, str(e))
            except ValueError, RecursionError:
                return self.error(400, "CONFIG")
            except Exception:
                return self.error(500, "UNEXPECTED")

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    with server(Registry(SETTINGS_PATH), args.port) as http:
        print(f"情報源の管理　http://127.0.0.1:{http.server_port}/　終了は Ctrl+C", flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
