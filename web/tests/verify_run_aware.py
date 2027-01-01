"""Switching, pausing or missing a manual run, against a server that checks X-Manual-Run.

Fictional responses only. Usage: verify_run_aware.py <operations build> [width ...]
"""

import sys
from copy import deepcopy
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright
from shared_daily_reapproval_checks import AUTH, DAY, HOME, _bucket_button, _make_desk
from verify_operations import DRAFT
from verify_reader_commentary_40 import ID_LIMIT, ID_OVER, ID_SHORT, _cards, _detail

RUN_A, RUN_B = "0123456789abcdef0123456789abcdef", "f" * 32
OLD, NEW = "旧運転の内容", "新運転の内容"
HEADER = "x-manual-run"
SWITCHED = "手動運転が切り替わりました"
PAUSED = "停止中"
NONE = "手動運転は開始されていません"
HOLD = dict(
    release_granted=True,
    release_hold=True,
    findings=[dict(field="summary", position=1, category="VALUE_UNMATCHED", reason="数値")],
    correction=dict(
        phase="IDLE",
        blocked_reason=None,
        retry_at=None,
        proposal_set=None,
        proposal_count=0,
        manual_count=0,
        edit_until="2026-12-20T06:30:00+09:00",
        approval_until="2026-12-20T06:45:00+09:00",
    ),
)


class Server:
    """kind is normal, legacy (a manual run without run IDs) or run."""

    def __init__(self, browser, out, width, kind="run", role="operator"):
        self.kind, self.role, self.run, self.paused = kind, role, RUN_A, False
        self.out, self.calls, self.errors, self.posts = out, [], [], []
        self.session_status, self.fail_posts, self.refuse = 200, 0, None
        self.hold, self.held, self.switch_after = None, [], None
        self.page = page = browser.new_page(offline=True, viewport=dict(width=width, height=850))
        page.set_default_timeout(5000)
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.on("dialog", lambda d: d.accept())
        page.route("**/*", self.route)

    def mark(self):
        return NEW if self.run == RUN_B else OLD

    def session(self):
        if self.kind == "normal":
            return dict(role=self.role)
        flags = dict(role="operator", shared_daily=True, manual_day=DAY, private_features=True)
        if self.kind == "legacy":
            return flags
        if self.run is None:
            return dict(role="operator", run_id=None)
        now = DAY + "T18:03:00+09:00"
        return dict(flags, run_id=self.run, paused=self.paused, manual_now=now, early=True)

    def desk(self):
        # The same material has the same ID and version in every run.
        rows = [
            dict(DRAFT, date=DAY, flags=[], title=self.mark() + "・原稿"),
            dict(DRAFT, date=DAY, id="b" * 64, state="HELD", title=self.mark() + "・保留", **HOLD),
        ]
        desk = _make_desk(deepcopy(rows))
        if self.kind == "run":
            del desk["settings_snapshot"]["until"], desk["settings_snapshot"]["live"]
        elif self.kind == "legacy":
            desk["session_until"] = "2027-01-11T00:00:00+09:00"
        else:
            for key in ("shared_daily", "manual_day", "manual_now", "settings_snapshot"):
                del desk[key]
        return desk

    def reply(self, req, path):
        if path == "/api/admin/desk":
            return self.desk()
        if path == "/api/admin/pilot/status":
            return dict(until=None)
        if path == "/api/v1/news":
            cards = [dict(c, title=f"{self.mark()}・{i}") for i, c in enumerate(_cards())]
            extra = [dict(cards[0], entry_id=f"{n:064x}", title=f"{n}番") for n in range(1, 98)]
            if "cursor" in parse_qs(urlsplit(req.url).query):
                return dict(status="PUBLISHED", items=extra[47:], next_cursor=None, total=100)
            return dict(status="PUBLISHED", items=cards + extra[:47], next_cursor="n", total=100)
        if path.endswith("/interest"):
            entry = path.split("/")[-2]
            version = {ID_SHORT: "a", ID_LIMIT: "c", ID_OVER: "d"}[entry] * 64
            return dict(entry_id=entry, entry_version=version, interested=False)
        if path.startswith("/api/v1/news/"):
            item = _detail(path.split("/")[-1])
            item["article"]["title"] = self.mark() + "・詳細"
            if "operation" in item:
                item["operation"] = dict(
                    operation_id=("1" if self.run == RUN_A else "2") * 32,
                    operation_expires_at="2099-01-01T00:00:00+09:00",
                )
            return item
        return dict(ok=True)

    def route(self, r):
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
        if u.path == "/owner.json":
            return r.fulfill(json=dict(login=AUTH, client="synthetic"))
        if not u.path.startswith("/api/"):
            target = (self.out / (u.path.lstrip("/") or "index.html")).resolve()
            if target.is_relative_to(self.out) and target.is_file():
                return r.fulfill(path=target)
            self.errors.append("unexpected " + req.url)
            return r.abort()
        sent = req.headers.get(HEADER)
        self.calls.append((req.method, u.path, sent))
        if u.path == "/api/v1/session":
            if self.session_status != 200:
                return r.fulfill(status=self.session_status, json=dict(code="UNAVAILABLE"))
            return r.fulfill(json=self.session())
        if req.method == "POST":
            self.posts.append((u.path, sent, req.post_data_json))
            if self.fail_posts:
                self.fail_posts -= 1
                return r.abort()
        if u.path == self.hold:
            self.hold = None
            self.held.append(r)
            return
        if self.kind == "run":
            code = "RUN_CHANGED" if sent is None or sent != self.run else None
            code = code or ("CHECK_REQUIRED" if self.paused else self.refuse)
            if code:
                return r.fulfill(status=409, json=dict(code=code))
        body = self.reply(req, u.path)
        if u.path == self.switch_after:
            self.run = RUN_B
        return r.fulfill(json=body)

    def login(self):
        self.page.goto(HOME)
        self.page.get_by_role("button", name="ログイン →").click()
        self.page.get_by_role("link", name="Confirm").click()

    def manage(self):
        self.page.get_by_role("button", name="運営画面へ").click()
        expect(_bucket_button(self.page, "すべて").locator("b")).to_have_text("2")

    def draft(self, name="原稿", bucket="確認待ち"):
        _bucket_button(self.page, bucket).click()
        row = self.page.locator('details[name="active-draft"]:visible').filter(has_text=name).first
        row.locator("summary").first.click()
        return row

    def notice(self, title):
        expect(self.page.get_by_role("heading", name=title, exact=True)).to_be_visible()
        assert self.page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    def close(self):
        expected = {"normal": {None}, "legacy": {None}}.get(self.kind)
        for method, path, sent in self.calls:
            if path == "/api/v1/session":
                assert sent is None
            elif expected:
                assert sent in expected, (method, path, sent)
        assert not self.errors, self.errors
        self.page.close()


def check_forms(browser, out, width):
    for role in ("operator", "reader"):
        s = Server(browser, out, width, "normal", role)
        s.login()
        s.page.locator("#link-" + ID_SHORT).click()
        expect(s.page.locator("#article-title")).to_be_visible()
        if role == "operator":
            s.manage()
        s.close()

    for kind in ("legacy", "run"):
        s = Server(browser, out, width, kind)
        s.login()
        s.manage()
        menu = s.page.get_by_role("group", name="運営メニュー")
        menu.get_by_role("button", name="設定", exact=True).click()
        settings = s.page.get_by_role("region", name="この運転で参照する許可設定（実時刻基準）")
        expect(settings).to_contain_text("設定上の1日総上限　$3.500000")
        stop = settings.get_by_role("button")
        if kind == "legacy":
            expect(settings).to_contain_text("利用期限（実時刻）　2027-01-11 00:00:00 JST")
            expect(settings).to_contain_text("設定上の利用期限　2027-01-10 23:59:59 JST")
            expect(settings).not_to_contain_text("終了日")
            expect(stop).to_be_disabled()
        else:
            expect(settings).to_contain_text("終了日　なし")
            expect(settings).to_contain_text(RUN_A)
            expect(settings).to_contain_text("有効（停止・取消なし）")
            for gone in ("利用期限", "LIVE_ENABLED", "確認できません", "期限内"):
                expect(settings).not_to_contain_text(gone)
            expect(stop).to_have_count(0)
        assert s.page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        s.close()

    # No run: nothing but the session is requested. A started run opens directly.
    s = Server(browser, out, width)
    s.run = None
    s.login()
    s.notice(NONE)
    s.page.get_by_role("button", name="状態を確認").click()
    s.notice(NONE)
    assert {path for _, path, _ in s.calls} == {"/api/v1/session"}
    s.run = RUN_A
    s.page.get_by_role("button", name="状態を確認").click()
    expect(s.page.get_by_text(OLD + "・0")).to_be_visible()
    s.manage()
    s.page.get_by_role("button", name="設定", exact=True).click()
    expect(s.page.get_by_text("公開範囲　本人限定")).to_be_visible()
    s.close()

    # Paused at login.
    s = Server(browser, out, width)
    s.paused = True
    s.login()
    s.notice(PAUSED)
    assert {path for _, path, _ in s.calls} == {"/api/v1/session"}
    s.paused = False
    s.page.get_by_role("button", name="状態を確認").click()
    expect(s.page.get_by_text(OLD + "・0")).to_be_visible()
    s.close()


def act(s, name):
    """Open the old run, switch the server, then touch it. Return the expected POST count."""
    page = s.page
    if name == "list":
        s.run = RUN_B
        # Pages already fetched need no request. The next part of the list does.
        following = page.get_by_role("button", name="次へ")
        for _ in range(9):
            if page.get_by_role("heading", name=SWITCHED).count() or len(s.calls) > 2:
                break
            following.click()
            page.wait_for_timeout(50)
        return 0
    if name == "detail":
        s.run = RUN_B
        page.locator("#link-" + ID_SHORT).click()
        return 0
    if name == "interest":
        page.locator("#link-" + ID_SHORT).click()
        heart = page.get_by_role("button", name="興味あり", exact=True)
        expect(heart).to_be_visible()
        # The next-article link loads the list again. Let it finish under the old run.
        page.wait_for_load_state("networkidle")
        s.run = RUN_B
        heart.click()
        return 1
    if name == "answer":
        page.locator("#link-" + ID_OVER).click()
        page.locator("details.practice summary").first.click()
        page.get_by_role("radio").nth(0).click()
        page.get_by_role("radio").nth(3).click()
        submit = page.get_by_role("button", name="採点して解説を読む")
        # A lost reply leaves an unfinished answer in this tab.
        s.fail_posts = 1
        submit.click()
        expect(page.get_by_text("通信できませんでした", exact=False)).to_be_visible()
        assert page.evaluate("sessionStorage.length") == 1
        s.run = RUN_B
        submit.click()
        return 2
    s.manage()
    if name == "refresh":
        s.run = RUN_B
        page.get_by_role("button", name="更新", exact=True).click()
        return 0
    if name == "correction":
        row = s.draft("保留", "要修正")
        button = row.get_by_role("button", name="AIに修正案を作らせる")
    elif name == "edit":
        row = s.draft()
        row.get_by_text("原稿を編集", exact=True).click()
        row.locator('textarea[name="title"]').fill(OLD + "の変更")
        row.get_by_label("変更理由").first.fill("架空の理由")
        button = row.get_by_role("button", name="変更を保存").first
    else:
        row = s.draft()
        row.get_by_label("判断の理由").fill(OLD + "の理由")
        button = row.get_by_role("button", name="却下", exact=True)
    s.run = RUN_B
    button.click()
    return 1


def check_switch(browser, out, width):
    for name in (
        "list",
        "detail",
        "interest",
        "answer",
        "refresh",
        "decision",
        "edit",
        "correction",
    ):
        s = Server(browser, out, width)
        s.login()
        expect(s.page.get_by_text(OLD + "・0")).to_be_visible()
        count = act(s, name)
        s.notice(SWITCHED)
        if name == "interest":
            assert [m for m, path, _ in s.calls if path.endswith("/interest")] == ["GET", "POST"]
        # Nothing of the old run stays in the page, and nothing is sent again.
        assert OLD not in s.page.content(), name
        assert s.page.evaluate("sessionStorage.length") == 0, name
        assert urlsplit(s.page.url).query == "", name
        assert len(s.posts) == count and all(sent == RUN_A for _, sent, _ in s.posts), name
        before = len(s.calls)
        s.page.get_by_role("button", name="切替後の運転を開く").click()
        if name in ("refresh", "decision", "edit", "correction"):
            expect(_bucket_button(s.page, "すべて").locator("b")).to_have_text("2")
            s.draft()
            expect(s.page.get_by_label("判断の理由").filter(visible=True)).to_have_value("")
        else:
            expect(s.page.get_by_text(NEW + "・0")).to_be_visible()
        assert OLD not in s.page.content(), name
        assert all(sent == RUN_B for _, _, sent in s.calls[before:]), name
        assert len(s.posts) == count, name
        if name == "answer":
            s.page.locator("#link-" + ID_OVER).click()
            s.page.locator("details.practice summary").first.click()
            s.page.get_by_role("radio").nth(0).click()
            s.page.get_by_role("radio").nth(3).click()
            s.page.get_by_role("button", name="採点して解説を読む").click()
            expect(s.page.get_by_text("採点中…")).to_have_count(0)
            path, sent, body = s.posts[-1]
            assert len(s.posts) == 3 and sent == RUN_B and "run_id" not in body
            assert s.posts[0][2]["operation_id"] == "1" * 32 and body["operation_id"] == "2" * 32
        s.close()


def check_late_replies(browser, out, width):
    # A switch between the article and its first interest check. Never check it again.
    s = Server(browser, out, width)
    s.login()
    expect(s.page.get_by_text(OLD + "・0")).to_be_visible()
    s.switch_after = "/api/v1/news/" + ID_SHORT
    s.page.locator("#link-" + ID_SHORT).click()
    s.notice(SWITCHED)
    s.page.wait_for_load_state("networkidle")
    assert [m for m, path, _ in s.calls if path.endswith("/interest")] == ["GET"]
    assert all(sent != RUN_B for _, _, sent in s.calls)
    s.close()

    # An old decision succeeds after the switch was noticed. The desk reload that
    # follows must not read the new run before it is opened, and must not repeat.
    for opens in (True, False):
        s = Server(browser, out, width)
        s.login()
        s.manage()
        row = s.draft()
        row.get_by_label("判断の理由").fill("架空の理由")
        s.hold = "/api/admin/decision"
        with s.page.expect_request("**/api/admin/decision"):
            row.get_by_role("button", name="却下", exact=True).click()
        s.run, s.paused = RUN_B, not opens
        s.page.get_by_role("button", name="← 記事一覧へ").click()
        s.notice(SWITCHED if opens else PAUSED)
        before = len(s.calls)
        with s.page.expect_response("**/api/admin/desk") as late:
            s.held.pop().fulfill(json=dict(ok=True))
        assert late.value.status == 409
        s.page.wait_for_timeout(300)
        assert s.calls[before:] == [("GET", "/api/admin/desk", None)], s.calls[before:]
        if not opens:
            s.paused = False
            s.page.get_by_role("button", name="状態を確認").click()
        s.notice(SWITCHED)
        assert all(sent != RUN_B for _, _, sent in s.calls)
        s.page.get_by_role("button", name="切替後の運転を開く").click()
        expect(s.page.get_by_text(NEW + "・0")).to_be_visible()
        assert s.calls[-1][2] == RUN_B and len(s.posts) == 1
        s.close()


def check_pause_controls(browser, out, width):
    # Neither a refresh nor the cost table may drop an unsaved edit during a pause.
    for control in ("更新", "費用"):
        s = Server(browser, out, width)
        s.login()
        s.manage()
        row = s.draft()
        row.get_by_text("原稿を編集", exact=True).click()
        title = row.locator('textarea[name="title"]')
        title.fill("保存前の変更")
        s.paused = True
        if control == "更新":
            s.page.get_by_role("button", name="更新", exact=True).click()
        else:
            compact = s.page.get_by_role("button", name="集計・費用")
            if compact.is_visible() and compact.get_attribute("aria-expanded") == "false":
                compact.click()
            s.page.get_by_role("button", name="本日のAPI費用 · 内訳").click()
        s.notice(PAUSED)
        s.paused = False
        s.page.get_by_role("button", name="状態を確認").click()
        expect(title).to_be_visible()
        expect(title).to_have_value("保存前の変更")
        assert not s.posts
        s.close()

    # A dialog left open must not block the pause notice.
    for opener in ("使い方", "講義一覧", "期間を指定"):
        s = Server(browser, out, width)
        s.hold = "/api/v1/news"
        with s.page.expect_request("**/api/v1/news?*"):
            s.login()
        more = s.page.get_by_role("button", name="絞り込み")
        if opener == "期間を指定" and more.is_visible():
            more.click()
        s.page.get_by_role("button", name=opener).click()
        expect(s.page.get_by_role("dialog")).to_be_visible()
        s.paused = True
        s.held.pop().fulfill(status=409, json=dict(code="CHECK_REQUIRED"))
        s.notice(PAUSED)
        s.page.get_by_role("button", name="状態を確認").click()
        s.notice(PAUSED)
        s.paused = False
        s.page.get_by_role("button", name="状態を確認").click()
        expect(s.page.get_by_role("button", name=opener)).to_be_visible()
        expect(s.page.get_by_role("dialog")).to_have_count(0)
        s.close()


def check_transitions(browser, out, width):
    # The server starts to require run IDs while a manual desk is open.
    s = Server(browser, out, width, "legacy")
    s.login()
    s.manage()
    s.kind, s.run = "run", RUN_B
    s.page.get_by_role("button", name="更新", exact=True).click()
    s.notice(SWITCHED)
    s.page.get_by_role("button", name="切替後の運転を開く").click()
    expect(s.page.get_by_text(NEW + "・原稿").first).to_be_visible()

    # A failed check never brings the old page back.
    s.run, s.session_status = RUN_A, 503
    s.page.get_by_role("button", name="更新", exact=True).click()
    s.notice("手動運転の状態を確認できません")
    assert NEW not in s.page.content()
    s.session_status = 200
    s.run = None
    s.page.get_by_role("button", name="状態を確認").click()
    s.notice(NONE)
    s.close()

    # A pause hides the page, and an unsaved edit survives it.
    s = Server(browser, out, width)
    s.login()
    s.manage()
    row = s.draft()
    row.get_by_text("原稿を編集", exact=True).click()
    title = row.locator('textarea[name="title"]')
    title.fill("保存前の変更")
    row.get_by_label("変更理由").first.fill("架空の理由")
    save = row.get_by_role("button", name="変更を保存").first
    s.paused = True
    save.click()
    s.notice(PAUSED)
    expect(title).to_be_hidden()
    s.page.get_by_role("button", name="状態を確認").click()
    s.notice(PAUSED)
    s.paused = False
    s.page.get_by_role("button", name="状態を確認").click()
    expect(title).to_have_value("保存前の変更")
    assert len(s.posts) == 1

    # Expired or deleted material asks for a refresh and keeps the input.
    s.refuse = "CHECK_REQUIRED"
    save.click()
    expect(
        s.page.get_by_text("状態が変わりました。最新の情報に更新してから操作してください。")
    ).to_be_visible()
    expect(title).to_have_value("保存前の変更")
    assert len(s.posts) == 2
    s.refuse = None

    # A run replaced during the pause must not reveal the old page.
    s.paused = True
    s.page.get_by_role("button", name="更新", exact=True).click()
    s.notice(PAUSED)
    s.run, s.paused = RUN_B, False
    s.page.get_by_role("button", name="状態を確認").click()
    s.notice(SWITCHED)
    assert OLD not in s.page.content() and "保存前の変更" not in s.page.content()
    s.close()

    # The reader sees the same pause and returns to the same article.
    s = Server(browser, out, width)
    s.login()
    expect(s.page.get_by_text(OLD + "・0")).to_be_visible()
    s.paused = True
    s.page.locator("#link-" + ID_SHORT).click()
    s.notice(PAUSED)
    s.paused = False
    s.page.get_by_role("button", name="状態を確認").click()
    s.page.get_by_role("button", name="再読み込み").click()
    expect(s.page.get_by_text(OLD + "・詳細").first).to_be_visible()
    s.close()


CHECKS = (
    check_forms,
    check_switch,
    check_late_replies,
    check_pause_controls,
    check_transitions,
)

if __name__ == "__main__":
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome", headless=True)
        for width in map(int, sys.argv[2:] or ("320", "1180")):
            for verify in CHECKS:
                verify(chrome, Path(sys.argv[1]).resolve(), width)
                print("run-aware", verify.__name__, width, "OK")
        chrome.close()
