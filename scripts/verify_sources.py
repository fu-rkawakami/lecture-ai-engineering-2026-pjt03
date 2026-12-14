"""Browser checks for A04, with isolated settings, a loopback server and fake RSS only."""

import json
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from playwright.sync_api import expect, sync_playwright

from pjt03.adapters.feed_http import FixtureTransport, Reply
from pjt03.administration.registry import Registry
from pjt03.common.clock import JST, FixtureClock
from pjt03.entrypoints.sources import server

ROOT = Path(__file__).resolve().parents[1]
SCREENS = ROOT / "preview" / "screenshots"
RSS = b"""<rss><channel><item><link>https://feed.example.org/a</link><title>&lt;b&gt;example&lt;/b&gt;</title>
<pubDate>Wed, 02 Dec 2026 01:00:00 GMT</pubDate></item><item><link>https://feed.example.org/b</link><title>HIDDEN_TITLE</title>
<pubDate>Mon, 14 Dec 2026 01:00:00 GMT</pubDate></item></channel></rss>"""


@contextmanager
def local_admin():
    with TemporaryDirectory() as root:
        transport = FixtureTransport(Reply(200, RSS))
        registry = Registry(
            Path(root) / "sources.local.json",
            FixtureClock(datetime(2026, 12, 14, 12, tzinfo=JST)),
            transport,
        )
        with server(registry, 0) as srv:
            thread = Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{srv.server_port}", registry
            finally:
                srv.shutdown()
                thread.join(3)


def page_for(browser, width, base=None):
    page = browser.new_page(viewport={"width": width, "height": 880}, offline=not base)
    page.set_default_timeout(4500)
    issues = []
    page.on("pageerror", lambda ex: issues.append(str(ex)))

    def isolate(route):
        url = route.request.url
        if (base and url.startswith(base + "/")) or (not base and url.startswith("file:")):
            route.continue_()
        else:
            issues.append("unexpected request")
            route.abort()

    page.route("**/*", isolate)
    page.on("console", lambda c: issues.append(c.text[:75]) if c.type == "error" else None)
    return page, issues


def check(page, w, name):
    assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth"), (w, name)
    assert page.evaluate(
        "!document.querySelector('dialog[open]')||document.querySelector('dialog').scrollWidth<=document.querySelector('dialog').clientWidth"
    ), (w, name)
    if w in (1392, 390):
        page.screenshot(
            path=SCREENS / f"{name}{w}.png", full_page=not page.locator("dialog[open]").count()
        )


def test_file(browser, w):
    page, issues = page_for(browser, w)
    page.goto((ROOT / "preview" / "index.html").as_uri())
    page.locator(".sourceNav").click()
    assert not issues, issues
    assert page.locator(".entry").count() == 4
    assert "100%" in page.locator('[data-row="rehearsal"]').inner_text()
    assert "50%" in page.locator('[data-row="rehearsal"]').inner_text()
    check(page, w, "sources")
    page.locator("#query").fill("kairo")
    assert page.locator(".entry").count() == 1
    page.locator(".entry [data-op=pause]").click()
    page.locator("#filter").select_option("PAUSED")
    page.locator(".entry [data-op=enable]").click()
    assert not page.locator(".entry").count()
    page.locator("[data-op=clear]").click()
    page.locator(".heading [data-op=new]").click()
    page.locator("[data-op=preset]").click()
    check(page, w, "sources-form")
    page.locator("#editor button[type=submit]").click()
    page.locator("dialog [data-op=test]").click()
    expect(page.locator("#sample")).to_contain_text("テスト成功")
    check(page, w, "sources-preview")
    page.locator("dialog [data-op=enable]").click()
    expect(page.locator("dialog .badge")).to_have_text("有効")
    page.locator("dialog [data-op=edit]").click()
    page.locator('[name="hours_jst"]').fill("6,18")
    page.locator("#editor button[type=submit]").click()
    expect(page.locator("dialog .badge")).to_have_text("未テスト")
    page.locator(".drawerhead [data-op=close]").click()
    assert page.locator(".entry").count() == 5
    page.reload()
    assert page.locator(".entry").count() == 4
    assert not issues, issues
    page.close()
    print("PASS simulated sources", w)


def test_admin(browser, w):
    with local_admin() as (base, registry):
        page, issues = page_for(browser, w, base)
        page.goto(base)
        assert not issues, issues
        page.locator(".heading [data-op=new]").click()
        page.locator('[name="name"]').fill("架空の情報源")
        page.locator('[name="feed_url"]').fill("https://feed.example.org/rss")
        page.locator("#editor button[type=submit]").click()
        expect(page.locator("dialog .badge")).to_have_text("許可待ち")
        assert not registry.transport.requests
        page.locator("dialog [data-op=edit]").click()
        page.locator('[name="terms"]').fill("https://feed.example.org/policy")
        page.locator('[name="reviewed_on"]').fill("2026-12-01")
        page.locator('[name="allow_fetch"]').check()
        page.locator('[name="allow_metadata"]').check()
        page.locator("#editor button[type=submit]").click()
        page.locator("dialog [data-op=test]").click()
        expect(page.locator("#sample")).to_contain_text("<b>example</b>")
        assert "HIDDEN_TITLE" not in page.content() and len(registry.transport.requests) == 1
        assert "HIDDEN_TITLE" not in registry.path.read_text()
        page.locator("dialog [data-op=enable]").click()
        expect(page.locator("dialog .badge")).to_have_text("有効")
        page.reload()
        assert len(registry.active()) == 1
        page.locator(".entry [data-op=pause]").click()
        expect(page.locator(".entry .badge")).to_have_text("停止中")
        page.reload()
        assert not registry.active()
        check(page, w, "sources-local")
        assert page.request.post(base + "/sources", data=json.dumps({})).status == 403
        assert not issues, issues
        page.close()
    print("PASS local controls, persistence, no live networks", w)


if __name__ == "__main__":
    SCREENS.mkdir(exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-background-networking", "--disable-sync", "--no-first-run"],
        )
        for width in (1392, 390, 320, 830, 1024):
            test_file(browser, width)
            test_admin(browser, width)
        browser.close()
