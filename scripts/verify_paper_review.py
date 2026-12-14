"""Check a developer-only paper review offline, with an optional local screenshot."""

import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def verify(browser, path, width, height, save):
    page = browser.new_page(viewport={"width": width, "height": height}, offline=True)
    page.set_default_timeout(3500)
    errors = []
    page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
    page.on(
        "request",
        lambda req: errors.append("external") if not req.url.startswith("file:") else None,
    )
    page.goto(path.as_uri())
    expect(page.locator("section details")).to_have_count(10)
    cards = page.locator("article")
    count = cards.count()
    assert 1 <= count <= 3
    if save:
        dest = path.with_name(f"{path.stem}-{width}.png")
        assert not dest.exists() and not dest.is_symlink()
        page.screenshot(path=dest)

    def layout():
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    layout()
    for proof in page.locator(".proof").all():
        proof.locator("summary").click()
        expect(proof.locator("ol").last).to_be_visible()
        layout()
        proof.locator("summary").click()
    for box in page.locator(".exercise").all():
        box.locator("summary").click()
        form = box.locator("form")
        correct = form.get_attribute("data-correct")
        for name, i in zip(["choice", "reason"], correct, strict=True):
            form.locator(f"input[name={name}]").nth(int(i)).check()
        form.locator("button[type=submit]").click()
        expect(form.locator("output")).to_contain_text("判断は正解　／　理由は正解")
        form.locator("input[name=reason]").nth((int(correct[1]) + 1) % 3).check()
        expect(form.locator(".feedback")).to_be_hidden()
        form.locator("button[type=submit]").click()
        expect(form.locator("output")).to_contain_text("理由はもう一度")
        layout()
        form.locator("button[type=reset]").click()
        expect(form.locator(".feedback")).to_be_hidden()
        expect(form.locator("input:checked")).to_have_count(0)
    assert not errors
    print("PASS", width, count, "cards", page.locator("form").count(), "exercises")
    page.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("page", type=Path)
    parser.add_argument("--screenshots", action="store_true")
    args = parser.parse_args()
    path = args.page.resolve(strict=True)
    if path.is_relative_to(ROOT) or path.suffix != ".html":
        parser.error("Choose an offline report outside the repository.")
    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-background-networking", "--disable-sync", "--no-first-run"],
        )
        for w, h in [(1280, 960), (390, 844), (320, 790)]:
            verify(browser, path, w, h, args.screenshots)
        browser.close()
