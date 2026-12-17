"""Exercise the daily Next.js UI against the live approval queue, on loopback only."""

import re
from secrets import token_hex
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from pjt03.daily import web_check
from pjt03.daily.demo import demo
from pjt03.daily.http import server
from pjt03.editorial.selection import ROOT
from pjt03.entrypoints.reader import server as reader_server
from pjt03.reader.daily import DailyShelf


def local_page(browser, origin, path="", **kwargs):
    page = browser.new_page(**kwargs)
    page.set_default_timeout(6000)
    page.route(
        "**/*",
        lambda route: (
            route.continue_() if route.request.url.startswith(origin + "/") else route.abort()
        ),
    )
    page.goto(origin + path)
    return page


def open_check(page):
    expect(page.locator(".story-body section p")).to_have_count(3)
    expect(page.locator(".story-body span")).to_have_text("架空の例")
    expect(page.locator(".connection")).to_contain_text("講義とのつながり")
    expect(page.locator(".practice[open], .outcome, .notes")).to_have_count(0)
    page.locator(".practice > summary").click()
    expect(page.locator(".quiz")).to_be_visible()


def choose(page):
    page.get_by_role("radiogroup").nth(0).get_by_role("radio").first.click()
    page.get_by_role("radiogroup").nth(1).get_by_role("radio").first.click()
    return page.get_by_role("button", name="採点して解説を読む")


def inspect(browser, origin, admin_origin, password, desk):
    issue = desk.store.get("ISSUE", desk.now().date().isoformat())
    assert web_check.verify_reader(desk, issue)
    latest = desk.detail(issue["ids"][0])
    page = local_page(browser, origin, viewport={"width": 390, "height": 844})
    expect(page.locator(".story-card")).to_have_count(4)
    expect(page.locator(".mast-title")).to_have_text("AIE Journal")
    expect(page).to_have_title("記事一覧 | AIE Journal")
    expect(page.locator(".result-bar")).to_contain_text("本日配信済み")
    assert not page.get_by_text("端末内・未承認").count()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    expect(page.locator(".stories img, .stories picture")).to_have_count(0)
    expect(page.locator(".story-card h2 a")).to_have_count(4)
    expect(page.locator(".story-card .card-copy p")).to_have_count(4)
    for width in (1185, 961, 960, 320, 390):
        page.set_viewport_size({"width": width, "height": 844})
        assert page.locator(".bar > *").evaluate_all(
            """items => {
                const [label, title, date] = items.map(i => {
                    const text = document.createRange();
                    text.selectNodeContents(i);
                    return text.getBoundingClientRect();
                });
                return label.right < date.left && (title.top >= Math.max(label.bottom, date.bottom)
                    || (title.left > label.right && title.right < date.left));
            }"""
        ), width
        assert page.locator(".meta .lecture, .meta time").evaluate_all(
            "(items) => items.length === 8 && items.every(el => el.offsetHeight <= 34)"
        )
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator(".search input, .lecture-select select").evaluate_all(
        "(nodes) => nodes.length === 2 && nodes.every(n => parseFloat(getComputedStyle(n).fontSize) >= 16)"
    )
    page.locator(".story-card .save").first.click()
    page.get_by_role("navigation").get_by_role("button", name="あとで読む").click()
    expect(page.locator(".story-card")).to_have_count(1)
    expect(page).to_have_title("あとで読む | AIE Journal")
    expect(page.get_by_role("heading", level=1)).to_have_text("あとで読む")
    expect(page.locator(".story-card .save")).to_have_attribute("aria-pressed", "true")
    page.locator(".story-card .save").click()
    expect(page.get_by_role("heading", name="保存した記事はありません")).to_be_visible()
    page.get_by_role("button", name="講義一覧").click()
    page.get_by_role("dialog").get_by_role("button", name=re.compile(r"^第4回\s*評価$")).click()
    toggle = page.locator(".filter-toggle")
    if toggle.is_visible() and toggle.get_attribute("aria-expanded") == "false":
        toggle.click()
    expect(page.get_by_label("講義回で絞り込む")).to_have_value("4")
    # Two primary matches and one related lecture.
    expect(page.locator(".story-card")).to_have_count(3)
    page.get_by_label("記事を検索").fill("正答率")
    page.get_by_label("講義回で絞り込む").select_option("4")
    page.get_by_role("button", name="期間を指定").click()
    page.get_by_label("開始日").fill("2026-12-02")
    page.get_by_label("終了日").fill("2026-12-02")
    page.get_by_role("button", name="適用する").click()
    expect(page.locator(".story-card")).to_have_count(1)
    page.get_by_role("button", name="講義一覧").click()
    page.get_by_role("dialog").get_by_role("button", name=re.compile(r"^第4回\s*評価$")).click()
    expect(page.get_by_label("記事を検索")).to_have_value("正答率")
    expect(page.get_by_role("button", name="期間指定中")).to_be_visible()
    expect(page.locator(".story-card")).to_have_count(1)
    expect(page.locator(".applied")).to_contain_text("2026-12-02")
    dates = page.get_by_role("button", name="期間指定中")
    dates.click()
    page.get_by_label("開始日").fill("2026-12-01")
    page.keyboard.press("Escape")
    dates.click()
    expect(page.get_by_label("開始日")).to_have_value("2026-12-02")
    page.get_by_label("開始日").fill("")
    page.get_by_role("button", name="適用する").click()
    expect(page.locator(".applied")).to_contain_text("2026-12-02 以前")
    dates.click()
    page.get_by_label("開始日").fill("2026-12-02")
    page.get_by_label("終了日").fill("")
    page.get_by_role("button", name="適用する").click()
    expect(page.locator(".applied")).to_contain_text("2026-12-02 以降")
    page.get_by_role("button", name="講義の絞り込みを解除").click()
    expect(page.get_by_label("講義回で絞り込む")).to_have_value("")
    expect(page.get_by_role("button", name="期間指定中")).to_be_visible()
    page.get_by_role("button", name="期間の絞り込みを解除").click()
    expect(page.get_by_label("記事を検索")).to_have_value("正答率")
    expect(page.get_by_role("button", name="期間を指定")).to_be_visible()
    page.get_by_role("button", name="検索語を消す").click()
    expect(page.get_by_label("記事を検索")).to_be_focused()
    expect(page.locator(".story-card")).to_have_count(4)
    page.get_by_label("記事を検索").fill("正答率")
    expect(page.locator(".story-card")).to_have_count(1)
    page.locator(".story-card a").click()
    expect(page).to_have_title("記事を読む | AIE Journal")
    open_check(page)
    expect(page.locator(".outcome, .notes")).to_have_count(0)
    choose(page).click()
    expect(page.locator(".outcome")).to_be_visible()
    expect(page.locator(".notes")).to_be_visible()
    page.get_by_role("button", name="AIE Journal のトップへ").click()
    expect(page.get_by_label("記事を検索")).to_have_value("")
    expect(page.locator(".story-card")).to_have_count(4)
    page.get_by_role("link", name=latest["title"]).click()
    open_check(page)
    submit = choose(page)
    link = page.url
    operator = local_page(
        browser,
        admin_origin,
        "/admin",
        http_credentials={"username": "admin", "password": password, "origin": admin_origin},
    )
    row = operator.locator(".review").filter(has_text=latest["title"])
    row.locator(":scope > summary").click()
    row.locator("textarea").fill("端末内テストのため取り下げ")
    row.get_by_role("button", name="取り下げ").click()
    expect(row.locator("summary .tag")).to_have_text("取り下げ")
    with page.expect_response("**/answers") as sent:
        submit.click()
    assert sent.value.status == 404
    expect(page.locator(".quiz, .notes, .outcome")).to_have_count(0)
    page.goto(link)
    expect(page.locator("main [role=alert]")).to_contain_text("閲覧できません")
    page.goto(origin)
    expect(page.locator(".story-card")).to_have_count(3)
    assert not web_check.verify_reader(desk, issue)
    print("PASS: Next.js daily search, approved editions, scoring and live withdrawal")


def with_browser(desk, inspect_page):
    password = token_hex(16)
    with (
        server(desk, password, 0) as admin,
        reader_server(DailyShelf(desk), ROOT / "web/out", 0) as reader,
        patch.object(web_check, "PORT", admin.server_port),
        patch.object(web_check, "READER_PORT", reader.server_port),
    ):
        servers = [admin, reader]
        workers = [Thread(target=http.serve_forever, daemon=True) for http in servers]
        for worker in workers:
            worker.start()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    channel="chrome", headless=True, args=["--disable-background-networking"]
                )
                try:
                    inspect_page(
                        browser,
                        f"http://127.0.0.1:{reader.server_port}",
                        f"http://127.0.0.1:{admin.server_port}",
                        password,
                        desk,
                    )
                finally:
                    browser.close()
        finally:
            for http, worker in zip(servers, workers, strict=True):
                http.shutdown()
                worker.join()


if __name__ == "__main__":
    demo(lambda desk: with_browser(desk, inspect))
