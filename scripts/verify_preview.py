"""Optional offline UI smoke test. Start with make preview, then use a clean Chrome profile."""

from pathlib import Path

from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1]
preview = root / "preview"
screens = preview / "screenshots"


def verify(browser, w, h):
    url = (preview / "index.html").resolve(strict=True).as_uri()
    page = browser.new_page(viewport={"width": w, "height": h}, offline=True)
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on(
        "request",
        lambda req: errors.append(req.url) if not req.url.startswith("file:") else None,
    )
    page.goto(url)

    def click(s):
        page.locator(s).first.click()

    def see(s):
        return page.locator(s).first.is_visible()

    def check(name):
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            w,
            name,
        )
        if w in (1392, 390):
            page.screenshot(path=screens / f"{name}{w}.png", full_page=True)

    assert page.locator(".entry").count() == 3
    check("home")
    click('[data-do="source"]')
    assert page.locator("dialog section").count() == 2
    check("source")
    click('[data-do="close"]')
    page.locator("#search").fill("nothing")
    assert page.locator(".entry").count() == 0 and not see("#reader article")
    click('[data-do="clear"]')
    page.locator("#lecture").select_option("12")
    assert page.locator(".entry").count() == 1 and not see('#reader [data-do="quiz"]')
    click('[data-do="reset"]')
    click('article [data-do="quiz"]')
    check("quiz")
    click('button[type="submit"]')
    assert "両方" in page.locator("#validation").text_content()

    def respond(a, b):
        for f, num in enumerate((a, b)):
            page.locator("fieldset").nth(f).locator("label").nth(num).click()
        click('button[type="submit"]')
        assert see("#result")

    respond(0, 0)
    assert page.locator(".wrong").count() == 1
    check("response")
    click('nav [data-do="week"]')
    assert "分類モデル" in page.locator("article h2").text_content()
    check("week")
    click('[data-do="before"]')
    assert not see("article") and "1秒" in page.locator("main h2").text_content()
    click('[data-do="after"]')
    click('article [data-do="quiz"]')
    respond(2, 2)
    click('nav [data-do="week"]')
    assert "別の事例でも判断" in page.locator("main h2").text_content()
    click('nav [data-do="log"]')
    check("audit")
    assert page.locator(".item").count() == 6
    click('[data-do="withdraw"]')
    click('nav [data-do="home"]')
    assert page.locator(".entry").count() == 2 and not see('article [data-do="quiz"]')
    click('nav [data-do="week"]')
    assert "取り下げ" in page.locator("main h2").text_content()
    click('header [data-do="reset"]')
    click('article [data-do="quiz"]')
    respond(0, 1)
    click('nav [data-do="week"]')
    assert "両方正解" in page.locator("main h2").first.text_content()
    assert not errors, errors
    print("PASS", w, h, "desktop/mobile quiz, deadline, correction, filter, no external requests")
    page.close()


if __name__ == "__main__":
    screens.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-background-networking", "--disable-sync", "--no-first-run"],
        )
        for w, h in [(1392, 950), (390, 844), (320, 790), (830, 900), (1024, 768)]:
            verify(browser, w, h)
        browser.close()
