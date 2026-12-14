"""Run the sign-in shell in an isolated browser. All hosts, codes and JWTs are fixtures."""

import base64
import hashlib
import json
from pathlib import Path
from string import Template
from urllib.parse import parse_qs, urlencode, urlsplit
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "infra/preview/web"
ASSETS = ROOT / "src/pjt03/entrypoints"
HOME = "https://login.example.test/"
AUTH = "https://pool.example.test"
API = "https://api.example.test"


def sha(data):
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def shell():
    return Template((WEB / "index.html.tftpl").read_text()).substitute(
        client="public-client",
        login=AUTH,
        api=API,
        article_hash=sha((ASSETS / "preview_assets/preview.js").read_bytes()),
        sources_hash=sha((ASSETS / "source_assets/sources.js").read_bytes()),
    )


def verify(browser, width, height):
    page = browser.new_page(viewport={"width": width, "height": height}, offline=True)
    page.set_default_timeout(5000)
    errors, reads, exchanges, challenge = [], [], [], []
    allow = True
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.on(
        "console",
        lambda msg: (
            errors.append(msg.text)
            if "Content Security" in msg.text or "sandbox" in msg.text.lower()
            else None
        ),
    )

    def route_request(route, req):
        url = urlsplit(req.url)
        q = parse_qs(url.query)
        cors = {"Access-Control-Allow-Origin": HOME.rstrip("/")}
        if req.url.startswith(HOME) and url.path == "/":
            return route.fulfill(content_type="text/html; charset=utf-8", body=shell())
        if req.url in (HOME + "login.js", HOME + "login.css"):
            mime = "text/javascript" if url.path.endswith("js") else "text/css"
            return route.fulfill(content_type=mime, body=(WEB / url.path[1:]).read_text())
        if req.url.startswith(AUTH + "/oauth2/authorize?"):
            assert q["response_type"] == ["code"] and q["redirect_uri"] == [HOME]
            assert q["code_challenge_method"] == ["S256"] and q["scope"] == ["openid"]
            challenge.append(q["code_challenge"][0])
            target = HOME + "?" + urlencode({"code": "fixture-code", "state": q["state"][0]})
            return route.fulfill(content_type="text/html", body=f'<a href="{target}">Confirm</a>')
        if req.url == AUTH + "/oauth2/token":
            form = parse_qs(req.post_data)
            verifier = form["code_verifier"][0].encode()
            assert (
                base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).decode().rstrip("=")
                == challenge.pop()
            )
            assert form["code"] == ["fixture-code"] and form["redirect_uri"] == [HOME]
            exchanges.append("token")
            return route.fulfill(
                headers=cors,
                json={"token_type": "Bearer", "expires_in": 900, "access_token": "synthetic"},
            )
        if req.url.startswith(API + "/preview/"):
            if req.method == "OPTIONS":
                return route.fulfill(
                    status=204, headers={**cors, "Access-Control-Allow-Headers": "authorization"}
                )
            assert req.headers["authorization"] == "Bearer synthetic"
            assert "referer" not in req.headers
            name = url.path.rsplit("/", 1)[1]
            reads.append(name)
            if not allow:
                return route.fulfill(status=403, headers=cors)
            with ZipFile(ROOT / "preview/owner.zip") as archive:
                return route.fulfill(
                    content_type="text/plain; charset=utf-8",
                    headers=cors,
                    body=archive.read(name + ".html"),
                )
        if req.url.startswith(AUTH + "/logout?"):
            assert q["logout_uri"] == [HOME] and q["client_id"] == ["public-client"]
            return route.fulfill(content_type="text/html", body="Signed out")
        if url.path != "/favicon.ico":
            errors.append(url.path)
        return route.abort()

    page.route("**/*", route_request)
    page.goto(HOME + "?code=invalid&state=mismatch")
    expect(page.locator("#status")).to_contain_text("認証を確認")
    assert page.url == HOME and not reads and not exchanges
    page.goto(HOME)
    assert not page.locator("iframe").get_attribute("srcdoc") and "rationale" not in page.content()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    screens = ROOT / "preview/screenshots"
    screens.mkdir(exist_ok=True)
    page.screenshot(path=screens / f"login{width}.png")
    frame = page.frame_locator("iframe")

    def sign_in():
        page.locator("#login").click()
        page.get_by_text("Confirm").click()

    sign_in()
    expect(frame.locator(".entry")).to_have_count(3)
    assert page.url == HOME and reads == ["index"]
    assert page.evaluate("sessionStorage.length + localStorage.length") == 0
    assert "synthetic" not in json.dumps(page.context.cookies())
    page.screenshot(path=screens / f"owner{width}.png")
    frame.locator('article [data-do="quiz"]').first.click()
    for n in (0, 1):
        frame.locator("fieldset").nth(n).locator("label").first.click()
    frame.locator("#grade").press("Enter")
    expect(frame.locator("#result")).to_be_visible()
    frame.locator('[data-do="home"]').first.click()
    frame.locator("a.sourceNav").click()
    frame.locator(".heading [data-op=new]").click()
    frame.locator("[data-op=preset]").click()
    frame.locator("#saveSource").press("Space")
    expect(frame.locator("dialog .badge")).to_have_text("未テスト")
    frame.locator(".drawerhead [data-op=close]").click()
    frame.get_by_text("記事に戻る").click()
    expect(frame.locator(".entry")).to_have_count(3)
    assert reads == ["index", "sources", "index"]
    page.locator("#logout").click()
    expect(page.locator("body")).to_have_text("Signed out")
    page.goto(HOME)
    allow = False
    sign_in()
    expect(page.locator("#status")).to_contain_text("デモを開けません")
    assert not page.locator("iframe").get_attribute("srcdoc")
    assert not errors, errors
    page.close()
    print("PASS", width, "state, PKCE, owner, navigation, logout, rejection")


if __name__ == "__main__":
    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-background-networking", "--disable-sync", "--no-first-run"],
        )
        for size in [(1392, 950), (390, 844), (320, 790)]:
            verify(browser, *size)
        browser.close()
