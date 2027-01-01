"""Offline checks for personal interest and isolated operator counts, using fictional data."""

import sys
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright
from shared_daily_reapproval_checks import AUTH, DAY, HOME, _make_desk
from verify_reader_commentary_40 import (
    ID_LIMIT,
    ID_OVER,
    ID_SHORT,
    _cards,
    _detail,
    _open_direct_entry,
)

NEWS = "/api/v1/news"
VERSION = "a" * 64


def verify(browser, out, mode, width):
    manual = mode == "manual"
    page = browser.new_page(offline=True, viewport=dict(width=width, height=820))
    page.set_default_timeout(5000)
    errors, views, calls, held = [], [], [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    session = dict(role="reader" if mode == "reader" else "operator")
    desk = _make_desk([])
    if manual:
        session.update(manual_day=DAY, private_features=True, shared_daily=True)
    else:
        for key in ("shared_daily", "manual_day", "manual_now"):
            del desk[key]
    desk["metrics"]["views"] = 1
    version = VERSION
    interested = False
    action = "hold"
    read_only = False

    def route(r):
        nonlocal action, interested
        req = r.request
        u = urlsplit(req.url)
        path = u.path
        if req.url.startswith(AUTH + "/oauth2/authorize?"):
            back = HOME + "?" + urlencode(dict(state=parse_qs(u.query)["state"][0], code="ok"))
            return r.fulfill(content_type="text/html", body=f'<a href="{back}">Confirm</a>')
        if req.url == AUTH + "/oauth2/token":
            return r.fulfill(
                headers={"Access-Control-Allow-Origin": HOME.rstrip("/")},
                json=dict(token_type="Bearer", access_token="synthetic", expires_in=900),
            )
        assert req.url.startswith(HOME)
        if path == "/owner.json":
            return r.fulfill(json=dict(login=AUTH, client="synthetic"))
        if path == "/api/v1/session":
            return r.fulfill(json=session)
        if path.startswith(("/api/admin/pilot/", "/api/admin/products/")):
            raise AssertionError(f"retired endpoint called: {path}")
        if path == "/api/admin/desk":
            return r.fulfill(json=desk)
        if path == NEWS:
            return r.fulfill(json=dict(status="PUBLISHED", items=_cards(), next_cursor=None))
        if path.endswith("/interest"):
            assert req.headers["authorization"] == "Bearer synthetic"
            entry = path.split("/")[-2]
            assert path == f"{NEWS}/{entry}/interest" and mode != "daily" and not read_only
            expected = version if entry == ID_SHORT else "c" * 64
            calls.append(req.method)
            response = dict(entry_id=entry, entry_version=expected, interested=interested)
            if req.method == "GET":
                assert parse_qs(u.query) == {"entry_version": [expected]} and not req.post_data
            else:
                assert req.method == "POST" and not u.query
                assert req.post_data_json == dict(entry_version=expected, interested=not interested)
                response["interested"] = not interested
            scenario, action = action, None
            if scenario == "hold":
                held.append((r, response))
                return
            if scenario == 409:
                return r.fulfill(status=409)
            if scenario == "unconfirmed":
                action = 503
                return r.abort()
            if isinstance(scenario, int):
                return r.fulfill(status=scenario, json=dict(code="UNAVAILABLE"))
            if scenario == "wrong":
                return r.fulfill(json=dict(response, entry_version="f" * 64))
            interested = response["interested"]
            if scenario == "lost":
                return r.abort()
            return r.fulfill(json=response)
        if path.startswith(NEWS + "/"):
            entry = path.split("/")[-1]
            views.append(entry)
            item = _detail(entry)
            if entry == ID_SHORT:
                item["article"]["entry_version"] = version
            if read_only:
                item.update(kind="read_only", question=_detail(ID_OVER)["question"])
                del item["commentary"]
            return r.fulfill(json=item)
        target = (out / (path.lstrip("/") or "index.html")).resolve()
        if target.is_relative_to(out) and target.is_file():
            return r.fulfill(path=target)
        errors.append(path)
        return r.abort()

    page.route("**/*", route)
    page.goto(HOME)
    page.get_by_role("button", name="ログイン →").click()
    page.get_by_role("link", name="Confirm").click()
    heart = page.get_by_role("button", name="興味あり", exact=True)
    link = page.locator("#link-" + ID_SHORT)
    expect(link).to_be_visible()
    expect(heart).to_have_count(0)

    def pressed(value):
        expect(heart).to_have_attribute("aria-pressed", str(value).lower())
        expect(heart.locator("svg")).to_have_attribute("fill", "currentColor" if value else "none")

    def release():
        request, response = held.pop()
        request.fulfill(json=response)

    if mode == "daily":
        link.click()
        expect(page.locator(".reading")).to_be_visible()
        expect(heart).to_have_count(0)
    else:
        with page.expect_request("**/interest?*"):
            link.click()
        expect(heart).to_have_count(0)
        release()
        pressed(False)
        heart.focus()
        action = "hold"
        with page.expect_request("**/interest"):
            page.keyboard.press("Space")
        expect(heart).to_be_focused()
        expect(heart).to_have_attribute("aria-disabled", "true")
        page.keyboard.press("Enter")
        heart.evaluate("el => el.click()")
        interested = True
        release()
        pressed(True)
        expect(heart).to_be_focused()
        assert calls == ["GET", "POST"] and views == [ID_SHORT]
        expect(page.locator(".save")).to_have_attribute("aria-pressed", "false")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.locator(".back").first.click()
        link.click()
        pressed(True)
        heart.press("Enter")
        pressed(False)
        expect(heart).to_be_focused()
        assert calls == ["GET", "POST", "GET", "POST"] and len(views) == 2

    if mode == "reader":
        for failure, saved in [(409, False), ("lost", True), ("wrong", True)]:
            before = len(calls)
            action = failure
            heart.click()
            expect(page.locator(".interest [role=status]")).to_have_text(
                "変更が反映されました。" if failure == "lost" else "変更は反映されていません。"
            )
            pressed(saved)
            assert calls[before:] == ["POST", "GET"] and len(views) == 2
        # A late write for an old version must not toggle the newly opened version.
        action = "hold"
        with page.expect_request("**/interest"):
            heart.click()
        version = "b" * 64
        with page.expect_response("**/interest?entry_version=" + version):
            _open_direct_entry(page, ID_SHORT)
        pressed(True)
        release()
        pressed(True)
        # A slow initial read must not follow the user to a different article.
        action = "hold"
        with page.expect_request("**/interest?*"):
            _open_direct_entry(page, ID_SHORT)
        interested = False
        _open_direct_entry(page, ID_LIMIT)
        pressed(False)
        release()
        pressed(False)
        action = 403
        heart.click()
        expect(heart).to_have_count(0)
        assert calls[-1] == "POST"
        for failure in (404, 403, "wrong"):
            action = failure
            with page.expect_response("**/interest?*"):
                _open_direct_entry(page, ID_SHORT)
            expect(page.locator(".reading")).to_be_visible()
            expect(heart).to_have_count(0)
        action = 409
        before = len(calls)
        _open_direct_entry(page, ID_SHORT)
        pressed(False)
        assert calls[before:] == ["GET", "GET"]
        action = "unconfirmed"
        heart.click()
        expect(page.get_by_role("status").filter(has_text="状態を確認できません")).to_be_visible()
        expect(heart).to_have_count(0)
        assert calls[before:] == ["GET", "GET", "POST", "GET"]
        read_only = True
        _open_direct_entry(page, ID_LIMIT)
        expect(page.locator("h1#article-title")).to_have_text(_cards()[1]["title"])
        expect(heart).to_have_count(0)
    else:
        page.get_by_role("button", name="運営画面へ").click()
        page.get_by_role("button", name="運転実績", exact=True).click()
        expect(page.locator("#reader-usage")).to_be_visible()
        summary = page.get_by_role("region", name="興味あり")
        expect(summary).to_have_count(0)
        refresh = page.get_by_role("button", name="更新", exact=True)
        desk["interests"] = dict(scope=mode, articles=[], lectures=[])
        refresh.click()
        expect(summary).to_contain_text("本人の手動運転" if manual else "通常配信")
        expect(summary).to_contain_text("0 件")
        other_count = 1 if manual else 3
        desk["interests"].update(
            articles=[
                dict(
                    entry_id=ID_LIMIT,
                    entry_version="c" * 64,
                    primary=5,
                    title="架空例乙",
                    count=other_count,
                ),
                dict(
                    entry_id=ID_SHORT, entry_version=VERSION, primary=4, title="架空例甲", count=1
                ),
            ],
            lectures=[dict(primary=5, count=other_count), dict(primary=4, count=1)],
        )
        refresh.click()
        expect(summary.locator("h4")).to_have_text("主講義別")
        expect(summary.locator("dl").first.locator("dt")).to_have_text(
            ["第4回　評価", "第5回　検索とデータ"]
        )
        summary.locator("summary").click()
        expect(summary.locator("details dt")).to_have_text(["第4回　架空例甲", "第5回　架空例乙"])
        expect(summary.locator("dd")).to_have_text(["1 件", f"{other_count} 件"] * 2)
        expect(summary).not_to_contain_text(ID_SHORT)
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        desk["interests"]["scope"] = "daily" if manual else "manual"
        refresh.click()
        expect(summary).to_have_count(0)
        if mode == "daily":
            assert calls == []
    assert not errors and not held, errors
    page.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome", headless=True)
        for mode in ("reader", "daily", "manual"):
            for width in (320, 1180):
                verify(chrome, Path(sys.argv[1]).resolve(), mode, width)
                print("interest", mode, width, "OK")
        chrome.close()
