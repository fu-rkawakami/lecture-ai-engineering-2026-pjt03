"""M-4 to M-6: exercise the local daily Web and its delivery check, with authored inputs."""

from secrets import token_hex
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from pjt03.daily import web_check
from pjt03.daily.demo import demo
from pjt03.daily.http import server


def inspect_edition(browser, origin, password, desk):
    issue = desk.store.get("ISSUE", desk.now().date().isoformat())
    assert not web_check.verify(desk, issue, include_reader=False)
    latest = desk.detail(issue["ids"][0])
    page = browser.new_page(viewport={"width": 390, "height": 844})
    admin = browser.new_page(
        http_credentials={"username": "admin", "password": password, "origin": origin}
    )
    for viewer in (page, admin):
        viewer.set_default_timeout(5000)
        viewer.route(
            "**/*",
            lambda route: (
                route.continue_() if route.request.url.startswith(origin + "/") else route.abort()
            ),
        )
    page.goto(origin)
    expect(page.locator(".card")).to_have_count(4)
    page.locator('[name="q"]').fill("正答率")
    page.locator('[name="lecture"]').select_option("4")
    page.locator('[name="since"]').fill("2026-12-02")
    page.locator('[name="through"]').fill("2026-12-02")
    page.get_by_role("button", name="検索する").click()
    expect(page.locator(".card")).to_have_count(1)
    page.locator(".card h2 a").click()
    expect(page.locator(".feedback, .commentary")).to_have_count(0)
    page.locator('[name="choice"]').first.check()
    page.locator('[name="reason"]').first.check()
    page.get_by_role("button", name="回答して解説を読む").click()
    expect(page.locator(".commentary")).to_contain_text("講義とのつながり")

    page.goto(origin)
    page.get_by_role("link", name=latest["title"]).click()
    link = page.url
    expect(page.locator(".by a")).to_have_attribute("href", latest["url"])
    page.locator('[name="choice"]').first.check()
    page.locator('[name="reason"]').first.check()
    admin.goto(origin + "/admin")
    row = admin.locator(".review").filter(has_text=latest["title"])
    row.locator(":scope > summary").click()
    row.locator("textarea").fill("動作確認のため取り下げ")
    row.get_by_role("button", name="取り下げ").click()
    expect(row.locator("summary .tag")).to_have_text("取り下げ")
    with page.expect_response(origin + "/answer") as response:
        page.get_by_role("button", name="回答して解説を読む").click()
    assert response.value.status == 409
    assert page.goto(link).status == 404
    page.goto(origin)
    expect(page.locator(".card")).to_have_count(3)
    expect(page.get_by_role("link", name=latest["title"])).to_have_count(0)
    assert web_check.verify(desk, issue, include_reader=False) == "ISSUE_CHANGED"
    print("PASS: published issue, date/lecture/text search, source, grading, withdrawal")


def verify(desk):
    password = token_hex(16)
    with server(desk, password, 0) as httpd, patch.object(web_check, "PORT", httpd.server_port):
        thread = Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    channel="chrome", headless=True, args=["--disable-background-networking"]
                )
                try:
                    inspect_edition(
                        browser, f"http://127.0.0.1:{httpd.server_port}", password, desk
                    )
                finally:
                    browser.close()
        finally:
            httpd.shutdown()
            thread.join()


if __name__ == "__main__":
    demo(verify)
