import json
from pathlib import Path
from runpy import run_path
from zipfile import ZipFile

import pytest

from pjt03.entrypoints import owner_preview as app

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def owner(monkeypatch, tmp_path):
    for key, value in {
        "OWNER_SUB": "owner-test",
        "CLIENT_ID": "client-test",
        "ISSUER": "issuer-test",
        "API_ID": "api-test",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(app, "ROOT", tmp_path)
    for file in ("index.html", "sources.html"):
        (tmp_path / file).write_text("only " + file)
    return {
        "version": "2.0",
        "routeKey": app.ROUTE,
        "pathParameters": {"page": "index"},
        "requestContext": {
            "apiId": "api-test",
            "http": {"method": "GET"},
            "authorizer": {
                "jwt": {
                    "claims": {
                        "sub": "owner-test",
                        "token_use": "access",
                        "iss": "issuer-test",
                        "client_id": "client-test",
                        "exp": "4102444800",
                    },
                    "scopes": ["openid"],
                }
            },
        },
    }


def check(event, expected, body=""):
    result = app.handler(event, None)
    assert result["statusCode"] == expected
    assert result["body"] == body
    assert result["headers"]["cache-control"] == "private, no-store"


@pytest.mark.parametrize("page", ["index", "sources"])
def test_only_synthetic_pages(owner, page):
    owner["pathParameters"]["page"] = page
    check(owner, 200, "only " + page + ".html")


@pytest.mark.parametrize("page", ["../index", "admin", "sources.html", "trial", "index/.."])
def test_no_file_or_admin_access(owner, page):
    owner["pathParameters"]["page"] = page
    check(owner, 404)


@pytest.mark.parametrize(
    ("claim", "value"),
    [
        ("sub", "trial-user"),
        ("sub", ""),
        ("token_use", "id"),
        ("client_id", "another"),
        ("iss", "other-pool"),
        ("exp", "bad"),
        ("exp", "0"),
    ],
)
def test_reject_wrong_identity_or_token(owner, claim, value):
    owner["requestContext"]["authorizer"]["jwt"]["claims"][claim] = value
    check(owner, 403)


def test_only_gateway_authorized_requests(owner, monkeypatch):
    ctx = owner["requestContext"]
    check({}, 403)
    check(dict(owner, routeKey="POST /preview/{page}"), 403)
    check(dict(owner, requestContext=dict(ctx, apiId="other")), 403)
    check(dict(owner, requestContext=dict(ctx, http={"method": "POST"})), 403)
    monkeypatch.setenv("OWNER_SUB", "disabled")
    check(owner, 403)
    monkeypatch.delenv("OWNER_SUB")
    check(owner, 403)
    monkeypatch.setenv("OWNER_SUB", "owner-test")
    ctx["authorizer"]["jwt"]["scopes"] = []
    check(owner, 403)
    owner["headers"] = {"Authorization": "Bearer opaque-example", "sub": "owner-test"}
    owner["body"] = json.dumps(ctx.pop("authorizer"))
    check(owner, 403)


def test_no_detail_on_read_error(owner, monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise OSError("private-error")

    monkeypatch.setattr(Path, "read_text", fail)
    check(owner, 500)
    assert capsys.readouterr() == ("", "")


def test_zip_contains_only_fixed_examples(tmp_path):
    build = run_path(str(ROOT / "scripts/build_owner_preview.py"))["build"]
    archive = tmp_path / "owner.zip"
    (tmp_path / "index.html").write_text("untrusted-local-file")
    build(archive)
    with ZipFile(archive) as z:
        assert set(z.namelist()) == {"owner_preview.py", "index.html", "sources.html"}
        for name in ("index.html", "sources.html"):
            html = z.read(name).decode()
            assert "untrusted-local-file" not in html
            assert "connect-src 'none'" in html
            assert "架空" in html
