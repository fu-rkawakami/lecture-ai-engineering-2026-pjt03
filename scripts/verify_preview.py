"""Optional offline UI smoke test. Start with make preview, then use a clean Chrome profile."""

import json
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
    data = json.loads(page.locator("#sample").text_content())
    first, *_, last = data["cards"]

    def hidden(card):
        text = page.locator("main").text_content()
        assert not see(".idea") and not see(".discussion")
        assert all(
            s not in text
            for s in (
                card["reason"],
                card["decision"],
                card["body"]["focus"],
                card["body"]["explanation"],
                card["quiz"]["rationale"],
            )
        )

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
    hidden(first)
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
    hidden(first)
    check("quiz")
    click('button[type="submit"]')
    assert "両方" in page.locator("#validation").text_content()

    def respond(a, b):
        for f, num in enumerate((a, b)):
            page.locator("fieldset").nth(f).locator("label").nth(num).click()
        click('button[type="submit"]')
        assert see("#result")

    a, b = first["quiz"]["answer"]
    respond(a, (b + 1) % 3)
    assert first["reason"] in page.locator("#result .idea").text_content()
    assert page.locator(".wrong").count() == 1
    check("response")
    click('nav [data-do="week"]')
    assert last["title"] == page.locator("article h2").text_content()
    hidden(last)
    check("week")
    click('[data-do="before"]')
    assert not see("article") and "1秒" in page.locator("main h2").text_content()
    click('[data-do="after"]')
    click('article [data-do="quiz"]')
    hidden(last)
    respond(*last["quiz"]["answer"])
    assert last["reason"] in page.locator("#result .idea").text_content()
    click('nav [data-do="week"]')
    assert "別の事例でも判断" in page.locator("main h2").text_content()
    click('nav [data-do="log"]')
    check("audit")
    assert page.locator(".spot").count() == 1
    click(".costs summary")
    assert "0.20194" in page.locator(".costs summary").text_content()
    assert page.locator(".costs div").count() == 4
    check("costs")
    click(".costs summary")
    click('[data-do="start"]')
    assert page.locator("div.evidence p").count() == len(first["sources"][0]["facts"])
    assert first["body"]["summary"] in page.locator(".approve").text_content()
    check("approval")
    click("details.evidence summary")
    assert page.locator("details.evidence p b").count() == len(first["claims"])
    assert "考察・妥当" in page.locator("details.evidence").text_content()
    check("claims")
    click('[data-do="approve"]')
    assert "秒" in page.locator(".seconds").text_content()
    click('[data-do="retry"]')
    click('[data-do="start"]')
    click('[data-do="revise"]')
    assert "修正を依頼しました" in page.locator(".approve").text_content()
    assert page.locator(".item").count() == 6
    click('[data-do="withdraw"]')
    click('nav [data-do="home"]')
    assert page.locator(".entry").count() == 2 and not see('article [data-do="quiz"]')
    click('nav [data-do="week"]')
    assert "取り下げ" in page.locator("main h2").text_content()
    click('header [data-do="reset"]')
    click('article [data-do="quiz"]')
    respond(a, b)
    click('nav [data-do="week"]')
    assert "両方正解" in page.locator("main h2").first.text_content()
    assert not errors, errors
    print(
        "PASS",
        w,
        h,
        "no answers before submission, quiz, deadline, approval, correction, filter, no external requests",
    )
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
