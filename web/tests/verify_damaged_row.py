"""One malformed draft must not take down the review list. Fictional responses only."""

import sys
from copy import deepcopy
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright
from shared_daily_reapproval_checks import (
    AUTH,
    DAY,
    HOME,
    _bucket_button,
    _bucket_counts,
    _make_desk,
)
from verify_operations import DRAFT

BROKEN = {"text": "架空の原題"}
GOOD = dict(DRAFT, date=DAY, flags=[], discussion="")


def draft(n, title, **fields):
    return dict(GOOD, id=f"{n:064x}", title=title, **fields)


def open_desk(browser, out, width, rows):
    page = browser.new_page(offline=True, viewport=dict(width=width, height=850))
    page.set_default_timeout(5000)
    errors, posts = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: d.accept())

    def route(r):
        req = r.request
        u = urlsplit(req.url)
        if req.url.startswith(AUTH + "/oauth2/authorize?"):
            back = HOME + "?" + urlencode(dict(state=parse_qs(u.query)["state"][0], code="ok"))
            return r.fulfill(content_type="text/html", body=f'<a href="{back}">Confirm</a>')
        if req.url == AUTH + "/oauth2/token":
            return r.fulfill(
                headers={"Access-Control-Allow-Origin": HOME.rstrip("/")},
                json=dict(token_type="Bearer", access_token="synthetic", expires_in=900),
            )
        if u.path == "/api/admin/decision":
            body = req.post_data_json
            posts.append(body)
            row = next(d for d in rows if d and d["id"] == body["id"])
            assert row["version"] == body["version"]
            row.update(
                version=row["version"] + 1,
                state={"approve": "APPROVED", "reject": "REJECTED"}[body["action"]],
            )
            return r.fulfill(json=dict(ok=True))
        replies = {
            "/owner.json": dict(login=AUTH, client="synthetic"),
            "/api/v1/session": dict(
                role="operator", manual_day=DAY, shared_daily=True, private_features=True
            ),
            "/api/v1/news": dict(
                status="PENDING",
                total=0,
                issue_day=DAY,
                today_count=0,
                updated_at=None,
                items=[],
                next_cursor=None,
            ),
            "/api/admin/desk": _make_desk(deepcopy(rows)),
        }
        if u.path in replies:
            return r.fulfill(json=replies[u.path])
        target = (out / (u.path.lstrip("/") or "index.html")).resolve()
        if target.is_relative_to(out) and target.is_file():
            return r.fulfill(path=target)
        errors.append("unexpected " + req.url)
        return r.abort()

    page.route("**/*", route)
    page.goto(HOME)
    page.get_by_role("button", name="ログイン →").click()
    page.get_by_role("link", name="Confirm").click()
    page.get_by_role("button", name="運営画面へ").click()
    return page, errors, posts


def active(page):
    return page.locator('details[name="active-draft"]:visible')


def refresh(page):
    with page.expect_response(HOME + "api/admin/desk"):
        page.get_by_role("button", name="更新", exact=True).click()


def expect_isolated(page, item):
    """Only the identity and a warning remain: nothing to approve, edit, return or reject."""
    row = active(page).filter(has_text=item["title"])
    expect(row).to_have_count(1)
    if row.get_attribute("open") is None:
        row.locator("summary").first.click()
    expect(row.get_by_role("alert")).to_contain_text("操作を停止しています")
    expect(row).to_contain_text(f"記事ID {item['id']}")
    expect(row).to_contain_text(f"版 {item['version']}")
    expect(row.locator("button, input, textarea, select, a")).to_have_count(0)
    expect(row).not_to_contain_text(BROKEN["text"])
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def check_all_filter(page, rows, posts):
    held, rejected, ready, good_held = rows
    assert _bucket_counts(page) == {
        "確認待ち": 1,
        "要修正": 2,
        "掲載": 0,
        "非掲載": 1,
        "すべて": 4,
    }
    _bucket_button(page, "すべて").click()
    expect(active(page)).to_have_count(4)
    for item in (held, rejected):
        expect_isolated(page, item)
    _bucket_button(page, "非掲載").click()
    expect_isolated(page, rejected)
    _bucket_button(page, "要修正").click()
    expect_isolated(page, held)
    # Normal drafts beside the damaged ones keep every action.
    row = active(page).filter(has_text=good_held["title"])
    row.locator("summary").first.click()
    row.get_by_label("判断の理由").fill("架空の理由")
    row.get_by_role("button", name="却下", exact=True).click()
    expect(_bucket_button(page, "非掲載").locator("b")).to_have_text("2")
    _bucket_button(page, "すべて").click()
    row = active(page).filter(has_text=ready["title"])
    row.locator("summary").first.click()
    row.get_by_role("button", name="記事を承認", exact=True).click()
    expect(_bucket_button(page, "掲載").locator("b")).to_have_text("1")
    assert [(p["id"], p["action"]) for p in posts] == [
        (good_held["id"], "reject"),
        (ready["id"], "approve"),
    ]
    expect(_bucket_button(page, "すべて").locator("b")).to_have_text("4")


def check_second_page(page, rows, posts):
    _bucket_button(page, "要修正").click()
    expect(active(page)).to_have_count(10)
    first = active(page).first
    first.locator("summary").first.click()
    first.get_by_label("判断の理由").fill("入力途中")
    nav = page.get_by_role("navigation", name="原稿のページ送り")
    nav.get_by_role("button", name="次へ").click()
    expect(page.get_by_text("11–11 / 11件")).to_be_visible()
    expect_isolated(page, rows[10])
    # A refresh keeps the page, and the note on page 1 is still there.
    refresh(page)
    expect(page.get_by_text("11–11 / 11件")).to_be_visible()
    nav.get_by_role("button", name="前へ").click()
    expect(active(page)).to_have_count(10)
    first.locator("summary").first.click()
    expect(first.get_by_label("判断の理由")).to_have_value("入力途中")
    assert not posts


def check_retained(page, rows, posts):
    target, other, published = rows
    for item in (target, other):
        row = active(page).filter(has_text=item["title"])
        row.locator("summary").first.click()
        row.get_by_label("判断の理由").fill("入力途中 " + item["title"])
    _bucket_button(page, "掲載").click()
    expect(active(page)).to_have_count(1)
    # The hidden row being edited turns malformed at the same ID and version.
    target["original_title"] = BROKEN
    refresh(page)
    expect(active(page)).to_have_count(1)
    expect(active(page)).to_contain_text(published["title"])
    _bucket_button(page, "確認待ち").click()
    expect(active(page)).to_have_count(2)
    expect_isolated(page, target)
    row = active(page).filter(has_text=other["title"])
    row.locator("summary").first.click()
    expect(row.get_by_label("判断の理由")).to_have_value("入力途中 " + other["title"])
    expect(row.get_by_role("button", name="記事を承認", exact=True)).to_be_enabled()
    assert not posts


def check_failed_reload(page, rows, posts):
    _, target, other = rows
    row = active(page).filter(has_text=target["title"])
    row.locator("summary").first.click()
    row.get_by_label("判断の理由").fill("架空の理由")
    page.route("**/api/admin/desk", lambda r: r.fulfill(status=503), times=1)
    row.get_by_role("button", name="却下", exact=True).click()
    expect(page.get_by_text("保存しましたが、表示は更新前です。", exact=False)).to_be_visible()
    assert _bucket_counts(page)["すべて"] == 2
    expect(active(page)).to_contain_text(other["title"])
    assert [p["action"] for p in posts] == ["reject"]


CASES = {
    "all": (
        check_all_filter,
        lambda: [
            draft(1, "架空の異常保留稿", state="HELD", original_title=BROKEN),
            draft(2, "架空の異常却下稿", state="REJECTED", original_title=BROKEN, returnable=True),
            draft(3, "架空の正常審査稿"),
            draft(4, "架空の正常保留稿", state="HELD"),
        ],
    ),
    "page2": (
        check_second_page,
        lambda: (
            [draft(i, f"架空の正常稿 {i:02}", state="HELD") for i in range(1, 11)]
            + [draft(11, "架空の異常稿 11", state="HELD", original_title=BROKEN)]
        ),
    ),
    "retained": (
        check_retained,
        lambda: [
            draft(1, "架空の編集中原稿"),
            draft(2, "架空の別原稿"),
            draft(3, "架空の掲載原稿", state="PUBLISHED"),
        ],
    ),
    "failed_reload": (
        check_failed_reload,
        lambda: [None, draft(1, "架空の却下対象"), draft(2, "架空の別原稿")],
    ),
}


if __name__ == "__main__":
    failed = []
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome", headless=True)
        for name, (check, make) in CASES.items():
            for width in (320, 390, 1180):
                rows = make()
                page, errors, posts = open_desk(chrome, Path(sys.argv[1]).resolve(), width, rows)
                try:
                    check(page, rows, posts)
                    assert not errors, errors
                    print("damaged", name, width, "OK")
                except AssertionError as e:
                    failed.append((name, width))
                    print("damaged", name, width, "FAILED", errors[:1] or str(e)[:300])
                page.close()
        chrome.close()
    sys.exit(bool(failed))
