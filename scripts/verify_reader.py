"""Exercise the loopback reader without disclosing the papers or submitting to external APIs."""

import argparse
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def verify(browser, origin, width, height, pictures):
    page = browser.new_page(viewport={"width": width, "height": height})
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda _: errors.append("page"))
    page.on(
        "console",
        lambda msg: errors.append("script") if "Content Security Policy" in msg.text else None,
    )
    page.route(
        "**/*",
        lambda route: (
            route.continue_() if route.request.url.startswith(origin + "/") else route.abort()
        ),
    )

    def check(name):
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name
        if pictures:
            page.screenshot(path=pictures / f"{name}-{width}.png")

    def numbered(group):
        return page.get_by_role("radiogroup").nth(group).get_by_role("radio")

    page.goto(origin + "/")
    cards = page.locator(".story-card")
    cards.first.wait_for()
    n = cards.count()
    assert 1 <= n <= 3
    expect(cards.locator("img, picture")).to_have_count(0)
    check("news")
    page.locator(".save").first.click()
    page.locator("nav button").last.click()
    expect(cards).to_have_count(1)
    expect(cards.first.locator(".save")).to_have_attribute("aria-pressed", "true")
    page.get_by_role("button", name="記事一覧", exact=True).click()
    expect(cards).to_have_count(n)
    search = page.get_by_role("searchbox")
    search.fill("Zxy987___no_matches")
    expect(page.locator(".empty")).to_be_visible()
    page.get_by_role("button", name="検索条件をクリア").click()
    expect(cards).to_have_count(n)
    toggle = page.locator(".filter-toggle")
    if toggle.is_visible() and toggle.get_attribute("aria-expanded") == "false":
        toggle.click()
    page.get_by_role("button", name="期間を指定").click()
    page.locator("input[name=since]").fill("2027-01-05")
    page.locator("input[name=through]").fill("2027-01-02")
    page.get_by_role("button", name="適用する").click()
    expect(page.locator("dialog [role=alert]")).to_be_visible()
    page.get_by_role("button", name="指定を解除").click()
    expect(cards).to_have_count(n)
    for i in range(n):
        cards.nth(i).locator("h2 a").click()
        page.locator(".practice > summary").click()
        page.locator(".quiz").wait_for()
        assert urlsplit(page.url).query.startswith("entry=")
        if i == 0:
            check("article")
        expect(page.locator(".outcome, .notes")).to_have_count(0)
        expect(page.locator(".source a").first).to_have_attribute("rel", "noopener noreferrer")
        submit = page.locator('button[type="submit"]:visible')
        expect(submit).to_be_disabled()
        numbered(0).first.focus()
        page.keyboard.press("Space")
        expect(submit).to_be_disabled()
        numbered(1).nth(1).click()
        expect(submit).to_be_enabled()
        if width >= 1000 and i == 0:
            page.route("**/practice/*/answers", lambda route: route.abort(), times=1)
            submit.click()
            page.locator(".error").wait_for()
            saved = page.evaluate("JSON.parse(sessionStorage.getItem('pjt03.private.pending'))")
            assert set(saved) == {
                "entry_id",
                "entry_version",
                "question_version",
                "operation_id",
                "operation_expires_at",
            }
            page.reload()
            page.locator(".practice > summary").click()
            page.locator(".quiz").wait_for()
            expect(page.locator('[role=radio][aria-checked="true"]')).to_have_count(0)
            numbered(0).first.click()
            numbered(1).nth(1).click()
        with page.expect_response("**/practice/*/answers") as response:
            submit.click()
        event = response.value
        assert event.ok
        if width >= 1000 and i == 0:
            assert event.request.post_data_json["operation_id"] == saved["operation_id"]
        outcome = event.json()
        expect(page.locator(".outcome")).to_be_visible()
        expect(page.locator(".notes")).to_be_visible()
        expect(page.locator(".right")).to_have_count(
            sum([outcome["choice_correct"], outcome["reason_correct"]])
        )
        assert not page.evaluate("sessionStorage.getItem('pjt03.private.pending')")
        page.locator(".outcome summary").click()
        page.locator(".outcome").evaluate("(e)=>e.scrollIntoView({block:'start'})")
        if i == 0:
            check("result")
        page.get_by_role("button", name="もう一度解く").click()
        expect(page.locator(".outcome, .notes")).to_have_count(0)
        numbered(0).nth(outcome["solution"]["choice"]).click()
        numbered(1).nth(outcome["solution"]["reason"]).click()
        submit.click()
        expect(page.locator(".right")).to_have_count(2)
        page.locator(".back").first.click()
        expect(cards).to_have_count(n)
    assert not errors, errors
    print("PASS", width, "px", n, "articles")
    page.close()


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, default=8766)
    cli.add_argument("--screenshots", type=Path)
    args = cli.parse_args()
    if args.screenshots:
        if args.screenshots.resolve().is_relative_to(ROOT):
            cli.error("Store private screenshots outside the repository.")
        args.screenshots.mkdir(mode=0o700, parents=True, exist_ok=False)
    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-background-networking", "--disable-sync", "--no-first-run"],
        )
        for w, h in [(1330, 970), (390, 844), (320, 790)]:
            verify(browser, f"http://127.0.0.1:{args.port}", w, h, args.screenshots)
        browser.close()
