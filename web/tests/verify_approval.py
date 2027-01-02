"""Approving six-field drafts, warning and publication counts, and the manual reader's day.

Fictional responses only. Usage: verify_approval.py <operations build> [width ...]
"""

import sys
from copy import deepcopy
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from shared_daily_reapproval_checks import DAY, _bucket_button
from verify_operations import DRAFT
from verify_reader_commentary_40 import ID_SHORT
from verify_run_aware import PAUSED, RUN_A, RUN_B, SWITCHED, Server
from verify_six import SIX

NEXT, LATER = "2026-12-20", "2026-12-21"
A, B = "a" * 64, "b" * 64
CONFLICT = "状態が変わりました。最新の情報に更新してから操作してください。"
UNSENT = "承認を送信していません"
UNSURE = "承認できたか確認できません"


def warning(n, code, **values):
    return dict(
        id=str(n) * 64,
        code=code,
        field="summary",
        sentence=0,
        text=SIX["summary"],
        highlights=[SIX["summary"]],
        reason="確認の理由",
        citations=[],
        references=[],
        **values,
    )


def six(key, title, **values):
    values = dict(date=DAY, approval_day=NEXT, publication_day=NEXT, flags=[], **values)
    row = dict(DRAFT, **SIX, id=key, judge="pass", history=[], question=None)
    row.update(title=title, **values)
    return row


class Desk(Server):
    """Server whose decisions take effect, with a virtual day the test can move."""

    def __init__(self, browser, out, width, rows=(), kind="run"):
        super().__init__(browser, out, width, kind)
        self.rows, self.day, self.issue_day = list(rows), DAY, DAY
        self.status, self.lose, self.published = 200, False, 0
        self.enabled = True  # None: normal delivery without any setup
        self.fail_desk, self.dialogs = 0, []
        self.page.on("dialog", lambda d: self.dialogs.append(d.message))

    def session(self):
        value = super().session()
        if "manual_day" in value:
            value["manual_day"] = self.day
        return value

    def desk(self):
        desk = super().desk()
        desk["articles"] = deepcopy(self.rows)
        desk["metrics"]["published"] = self.published
        if self.kind == "normal":
            desk["control"] = (
                self.enabled is not None
                and dict(
                    enabled=self.enabled,
                    live=True,
                    revision=1,
                    source="架空",
                    until="2027-12-31",
                    limit_micro_usd=1,
                )
                or None
            )
        return desk

    def reply(self, req, path):
        body = super().reply(req, path)
        if path == "/api/v1/news":
            body["issue_day"] = self.issue_day
        return body

    def route(self, r):
        path = r.request.url.split("?")[0]
        if path.endswith("/api/admin/desk") and self.fail_desk:
            self.fail_desk -= 1
            self.calls.append(("GET", "/api/admin/desk", r.request.headers.get("x-manual-run")))
            return r.abort()
        if path.endswith("/api/admin/decision") and self.hold is None and not self.paused:
            body = r.request.post_data_json
            sent = r.request.headers.get("x-manual-run")
            if self.kind != "run" or sent == self.run:
                self.posts.append(("/api/admin/decision", sent, body))
                self.calls.append(("POST", "/api/admin/decision", sent))
                if self.status == 200 or self.lose:
                    self.decide(body)
                if self.lose:
                    return (
                        r.abort()
                        if self.status == 200
                        else r.fulfill(status=self.status, json=dict(code="CHECK_REQUIRED"))
                    )
                return r.fulfill(
                    status=self.status,
                    json=dict(ok=True) if self.status == 200 else dict(code="CHECK_REQUIRED"),
                )
        return super().route(r)

    def decide(self, body):
        row = next(d for d in self.rows if d["id"] == body["id"])
        assert row["version"] == body["version"]
        row["history"] = [
            dict(
                version=row["version"],
                action=body["action"],
                seconds=1,
                human="unknown",
                fields=[],
                at=DAY + "T12:00:00+09:00",
            )
        ]
        row.update(
            state="APPROVED" if body["action"].startswith("approve") else "REJECTED",
            version=row["version"] + 1,
        )
        row.pop("warnings", None)
        row.pop("approval_day", None)

    def manage(self):
        self.page.get_by_role("button", name="運営画面へ").click()
        expect(self.page.get_by_role("region", name="原稿の確認")).to_be_visible()

    def draft(self, name, bucket="確認待ち"):
        # A decision may already have opened the next draft.
        _bucket_button(self.page, bucket).click()
        row = self.page.locator('details[name="active-draft"]:visible').filter(has_text=name).first
        if row.get_attribute("open") is None:
            row.locator("summary").first.click()
        return row

    def start(self, name):
        self.login()
        self.manage()
        return self.draft(name)

    def release(self, **response):
        for _ in range(50):
            if self.held:
                break
            self.page.wait_for_timeout(20)
        self.held.pop().fulfill(**response)

    def refresh(self):
        self.page.get_by_role("button", name="更新", exact=True).click()

    def reads(self):
        return sum(path == "/api/admin/desk" for _, path, _ in self.calls)

    def status_text(self, text):
        expect(self.page.get_by_role("status").filter(has_text=text).first).to_be_visible()


def parts(row):
    return (
        row.get_by_role("region", name="承認する内容"),
        row.get_by_role("checkbox"),
        row.get_by_role("button", name="この版を承認", exact=True),
    )


def check_details(browser, out, width):
    warnings = [
        warning(1, "FACT_SHORTAGE"),
        warning(2, "PREMISE_SHORTAGE"),
        warning(3, "NUMBER_MISMATCH"),
        # Only the unit notation differs. It still needs a judgement.
        warning(4, "COUNT_UNIT"),
        warning(5, "BARE_NUMBER"),
    ]
    flags = [dict(claim=1, code="actor")]
    rows = [six(A, "架空の記事A", edition=2, warnings=warnings, carried=True)]
    rows[0]["flags"] = flags
    s = Desk(browser, out, width, rows)
    row = s.start("架空の記事A")
    summary = row.locator("summary").first
    panel, check, approve = parts(row)
    for text in ("架空の記事A", "原稿 v2", "本人用・手動運転の読者画面", NEXT + "（予定）"):
        expect(panel).to_contain_text(text)
    expect(panel).to_contain_text("当日の再判定によって変わる")
    expect(panel).to_contain_text("前回の締切から繰り越した原稿です。")
    for text in ("枠", "誤りあり"):
        expect(panel).not_to_contain_text(text)
    expect(summary).to_contain_text("要照合 1件")
    expect(summary).to_contain_text("警告・未判断 5件（根拠・前提 2件、数値 3件）")
    expect(panel).to_contain_text("未判断 5件（根拠・前提 2件、数値 3件）　要修正 0件")
    check.check()
    expect(approve).to_be_disabled()

    ok = row.get_by_role("radio", name="問題なし")
    fix = row.get_by_role("radio", name="要修正")
    # Keyboard only: Space selects, arrows move between the two judgements.
    for i in range(5):
        ok.nth(i).focus()
        s.page.keyboard.press("Space")
    expect(approve).to_be_enabled()
    s.page.keyboard.press("ArrowRight")
    expect(fix.nth(4)).to_be_checked()
    expect(summary).to_contain_text("警告・要修正 1件")
    expect(summary).not_to_contain_text("未判断")
    expect(panel).to_contain_text("未判断 0件（根拠・前提 0件、数値 0件）　要修正 1件")
    expect(panel).to_contain_text("すべて「問題なし」と判断するまで承認できません。")
    expect(approve).to_be_disabled()
    s.page.keyboard.press("ArrowLeft")
    expect(approve).to_be_enabled()

    # The evaluation stays optional, but changing it ends the confirmation.
    human = row.get_by_role("combobox")
    human.select_option("error")
    expect(check).not_to_be_checked()
    expect(approve).to_be_disabled()
    expect(panel).to_contain_text("事実確認の評価は「誤りあり」です。")
    expect(row.get_by_text("確認を解除しました")).to_be_visible()
    expect(ok.first).to_be_checked()
    human.select_option("unknown")
    expect(panel).not_to_contain_text("誤りあり")
    check.focus()
    s.page.keyboard.press("Space")
    expect(row.get_by_text("確認を解除しました")).to_have_count(0)
    assert approve.get_attribute("aria-describedby") == panel.get_attribute("id")
    assert s.page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    approve.focus()
    s.page.keyboard.press("Enter")
    s.status_text("「架空の記事A」（原稿 v2）を承認しました。")
    (_, sent, body) = s.posts.pop()
    assert not s.posts and not s.dialogs and sent == RUN_A
    assert body["action"] == "approve" and body["version"] == 3 and body["confirmed"] is True
    assert body["confirmed_article_format"] == "six" and "publication_day" not in body
    assert [w["decision"] for w in body["warning_reviews"]] == ["ok"] * 5
    s.close()


def check_changes(browser, out, width):
    """The server accepts all of these with 200, so the page has to notice them."""
    changes = (
        dict(publication_day=LATER),
        dict(publication_day=None),
        dict(carried=True),
        dict(slots=dict(day=NEXT, limit=5, approved=5)),
        dict(title="架空の記事A・改題"),
        dict(version=4),
        dict(edition=5),
        dict(warnings=[warning(7, "BARE_NUMBER")]),
    )
    # An approval without a morning stays possible, but the page says so.
    s = Desk(browser, out, width, [six(A, "架空の記事A")])
    s.rows[0]["publication_day"] = None
    row = s.start("架空の記事A")
    panel, check, approve = parts(row)
    expect(panel).to_contain_text("今承認しても、掲載できる朝刊はありません。")
    expect(row.locator("summary").first).to_contain_text("掲載候補なし")
    check.check()
    expect(approve).to_be_enabled()
    s.close()

    for change in changes:
        s = Desk(browser, out, width, [six(A, "架空の記事A", warnings=[warning(1, "COUNT_UNIT")])])
        row = s.start("架空の記事A")
        panel, check, approve = parts(row)
        row.get_by_role("radio", name="問題なし").check()
        check.check()
        s.rows[0].update(change)
        approve.click()
        s.status_text("内容または掲載の条件が変わったため、「架空の記事A」（原稿 v3）の" + UNSENT)
        assert not s.posts, change
        if row.get_attribute("open") is None:
            row.locator("summary").first.click()
        expect(check).not_to_be_checked()
        expect(approve).to_be_disabled()
        if "publication_day" in change:
            expect(panel).to_contain_text(
                f"{LATER}（予定）" if change["publication_day"] else "掲載候補なし"
            )
        s.close()

    # An unanswered check sends nothing. The confirmation stays for a second try.
    s = Desk(browser, out, width, [six(A, "架空の記事A")])
    row = s.start("架空の記事A")
    _, check, approve = parts(row)
    check.check()
    s.fail_desk = 1
    approve.click()
    s.status_text(UNSENT)
    assert not s.posts
    approve.click()
    s.status_text("を承認しました。")
    assert len(s.posts) == 1
    s.close()

    # Neither a pause nor another run keeps a confirmation.
    s = Desk(browser, out, width, [six(A, "架空の記事A")])
    row = s.start("架空の記事A")
    _, check, approve = parts(row)
    row.get_by_label("判断の理由").fill("残すメモ")
    check.check()
    s.paused = True
    approve.click()
    s.notice(PAUSED)
    s.paused = False
    s.page.get_by_role("button", name="状態を確認").click()
    expect(row.get_by_label("判断の理由")).to_have_value("残すメモ")
    expect(check).not_to_be_checked()
    expect(approve).to_be_disabled()
    check.check()
    s.run = RUN_B
    approve.click()
    s.notice(SWITCHED)
    s.page.get_by_role("button", name="切替後の運転を開く").click()
    row = s.draft("架空の記事A")
    expect(row.get_by_role("checkbox")).not_to_be_checked()
    assert not s.posts
    s.close()

    # A background poll keeps the same content and ends the confirmation of a new day.
    proposing = dict(
        DRAFT,
        id="c" * 64,
        state="HELD",
        title="修正案待ち",
        flags=[],
        claims=[],
        release_hold=True,
        release_granted=True,
        correction=dict(
            phase="PROPOSING",
            blocked_reason="IN_PROGRESS",
            retry_at=NEXT + "T06:06:00+09:00",
            edit_until=NEXT + "T06:30:00+09:00",
            approval_until=NEXT + "T06:45:00+09:00",
            proposal_count=1,
            manual_count=0,
            proposal_set=dict(
                id="e" * 64,
                base_version=3,
                state="PROPOSING",
                items=[],
                error_code=None,
                retry_at=NEXT + "T06:06:00+09:00",
                expires_at=NEXT + "T06:30:00+09:00",
            ),
        ),
    )
    rows = [six(A, "架空の記事A", warnings=[warning(1, "COUNT_UNIT")]), proposing]
    s = Desk(browser, out, width, rows, kind="normal")
    s.page.clock.install()
    row = s.start("架空の記事A")
    panel, check, approve = parts(row)
    ok = row.get_by_role("radio", name="問題なし")
    expect(panel).to_contain_text("日次配信の読者画面")
    expect(panel).to_contain_text("通常配信は1日3件までです。")
    expect(panel).to_contain_text("当日の再判定や掲載枠によって変わる")
    ok.check()
    check.check()
    for change, shown, kept in (
        (dict(last_reason="同じ内容"), "同じ内容", True),
        (dict(publication_day=LATER), LATER, False),
        (dict(edition=7), "原稿 v7", False),
    ):
        check.check()
        s.rows[0].update(change)
        with s.page.expect_response("**/api/admin/desk"):
            s.page.clock.fast_forward(31000)
        expect(row).to_contain_text(shown)
        expect(check).to_be_checked(checked=kept)
        expect(ok).to_be_checked()
        expect(approve).to_be_enabled(enabled=kept)
    s.close()


def check_kept(browser, out, width):
    """Judgements outlive a reload of the same material. The final check never does."""

    def rows():
        # New objects every time, as from a server.
        judged = six(
            A, "架空の記事A", warnings=[warning(1, "COUNT_UNIT"), warning(2, "FACT_SHORTAGE")]
        )
        others = [six(k * 64, f"架空の記事{k}", warnings=[warning(k, "BARE_NUMBER")]) for k in "de"]
        return [judged, *others]

    def judge(s):
        row = s.start("架空の記事A") if not s.calls else s.draft("架空の記事A")
        row.get_by_role("radio", name="問題なし").first.check()
        row.get_by_role("radio", name="要修正").last.check()
        row.get_by_label("判断の理由").fill("Aのメモ")
        row.get_by_role("checkbox").check()
        return row

    def kept(s, memo="Aのメモ"):
        row = s.draft("架空の記事A")
        expect(row.get_by_role("radio", name="問題なし").first).to_be_checked()
        expect(row.get_by_role("radio", name="要修正").last).to_be_checked()
        expect(row.locator("summary").first).to_contain_text("警告・要修正 1件")
        expect(row.get_by_role("checkbox")).not_to_be_checked()
        expect(row.get_by_label("判断の理由")).to_have_value(memo)
        return row

    s = Desk(browser, out, width, rows())
    judge(s)
    s.refresh()
    expect(s.page.get_by_role("button", name="更新", exact=True)).to_be_enabled()
    row = kept(s)
    row.get_by_role("checkbox").check()
    other = s.draft("架空の記事d")
    other.get_by_label("判断の理由").fill("架空の理由")
    other.get_by_role("button", name="却下", exact=True).click()
    expect(_bucket_button(s.page, "非掲載").locator("b")).to_have_text("1")
    kept(s)
    other = s.draft("架空の記事e")
    other.get_by_role("radio", name="問題なし").check()
    other.get_by_role("checkbox").check()
    parts(other)[2].click()
    s.status_text("「架空の記事e」（原稿 v3）を承認しました。")
    row = kept(s)
    # Once every warning is fine, one new check is enough.
    row.get_by_role("radio", name="問題なし").last.check()
    expect(parts(row)[2]).to_be_disabled()
    row.get_by_role("checkbox").check()
    expect(parts(row)[2]).to_be_enabled()

    # Any change to what was judged ends it, even under the same version.
    changes = (
        dict(version=4),
        dict(detail="書き換えた詳しい内容。"),
        dict(facts=["Another test."]),
        dict(claims=[dict(DRAFT["claims"][0], reason="別の判定理由")]),
        dict(source_version="v2"),
        dict(warnings=[warning(1, "NUMBER_MISMATCH"), warning(2, "FACT_SHORTAGE")]),
    )
    for change in changes:
        judge(s)
        s.rows[0].update(change)
        s.refresh()
        expect(s.page.get_by_role("button", name="更新", exact=True)).to_be_enabled()
        row = s.draft("架空の記事A")
        expect(row.get_by_role("region", name="警告の確認")).to_contain_text("確認済み 0 / 2件")
        expect(row.get_by_role("checkbox")).not_to_be_checked()

    # Another menu, and another run with the same material, start again.
    judge(s)
    menu = s.page.get_by_role("group", name="運営メニュー")
    menu.get_by_role("button", name="設定", exact=True).click()
    menu.get_by_role("button", name="原稿", exact=True).click()
    panel = s.draft("架空の記事A").get_by_role("region", name="警告の確認")
    expect(panel).to_contain_text("確認済み 0 / 2件")
    judge(s)
    s.run = RUN_B
    s.refresh()
    s.notice(SWITCHED)
    s.page.get_by_role("button", name="切替後の運転を開く").click()
    panel = s.draft("架空の記事A").get_by_role("region", name="警告の確認")
    expect(panel).to_contain_text("確認済み 0 / 2件")
    s.close()


def check_repeats(browser, out, width):
    # Opening another draft ends only the final check of this one.
    long = "架空の長い題名" * 200
    rows = [six(A, long, warnings=[warning(1, "COUNT_UNIT")]), six(B, "架空の記事B")]
    s = Desk(browser, out, width, rows)
    row_a = s.start(long)
    _, check, approve = parts(row_a)
    row_a.get_by_role("radio", name="問題なし").check()
    row_a.get_by_label("判断の理由").fill("Aのメモ")
    check.check()
    expect(approve).to_be_enabled()
    s.draft("架空の記事B")
    row_a = s.draft(long)
    expect(check).not_to_be_checked()
    expect(row_a.get_by_text("確認を解除しました")).to_be_visible()
    expect(row_a.get_by_role("radio", name="問題なし")).to_be_checked()
    expect(row_a.get_by_label("判断の理由")).to_have_value("Aのメモ")
    expect(approve).to_be_disabled()
    check.check()
    approve.click()
    # A long title must not cover the next draft, and the result can be closed.
    done = s.page.get_by_role("status").filter(has_text="…」（原稿 v3）を承認しました。")
    expect(done).to_be_visible()
    assert done.bounding_box()["height"] <= 110, done.bounding_box()
    s.page.get_by_role("button", name="結果の表示を閉じる").click()
    expect(s.page.get_by_text("を承認しました。")).to_have_count(0)
    following = s.page.locator('details[name="active-draft"][open]')
    expect(following).to_contain_text("架空の記事B")
    expect(following.locator("summary").first).to_be_focused()
    s.close()

    # B was confirmed first. A double press on A must not approve it.
    s = Desk(browser, out, width, [six(A, "架空の記事A"), six(B, "架空の記事B")])
    row_b = s.start("架空の記事B")
    row_b.get_by_label("判断の理由").fill("Bのメモ")
    row_b.get_by_role("checkbox").check()
    row_a = s.draft("架空の記事A")
    _, check, approve = parts(row_a)
    check.check()
    approve.evaluate("button => { button.click(); button.click(); }")
    s.status_text("「架空の記事A」（原稿 v3）を承認しました。")
    # The next draft opens below the result, and it needs its own confirmation.
    expect(row_b.locator("summary").first).to_be_focused()
    expect(row_b.get_by_label("判断の理由")).to_have_value("Bのメモ")
    expect(row_b.get_by_role("checkbox")).not_to_be_checked()
    expect(parts(row_b)[2]).to_be_disabled()
    notice = s.page.get_by_role("status").filter(has_text="を承認しました。").bounding_box()
    title = row_b.locator("summary").first.bounding_box()
    assert 0 <= notice["y"] and notice["y"] + notice["height"] <= title["y"] + 1, (notice, title)
    parts(row_b)[2].evaluate("button => { button.click(); button.click(); }")
    for _ in range(3):
        s.page.keyboard.press("Enter")
    assert len(s.posts) == 1 and s.posts[0][2]["id"] == A
    s.close()

    # Everything is locked while the request is on its way.
    s = Desk(browser, out, width, [six(A, "架空の記事A"), six(B, "架空の記事B")])
    row = s.start("架空の記事A")
    _, check, approve = parts(row)
    check.check()
    s.hold = "/api/admin/decision"
    with s.page.expect_request("**/api/admin/decision"):
        approve.click()
    expect(approve).to_be_disabled()
    expect(s.page.get_by_role("button", name="更新", exact=True)).to_be_disabled()
    approve.evaluate("button => button.click()")
    # The result names what was sent, not what the draft is called afterwards.
    s.decide(s.posts[0][2])
    s.rows[0].update(title="改題後", edition=9)
    s.release(json=dict(ok=True))
    s.status_text("「架空の記事A」（原稿 v3）を承認しました。")
    assert len(s.posts) == 1
    s.close()


def check_failures(browser, out, width):
    """A lost reply or a conflict may follow an approval that took effect."""
    for status in (200, 409, 503):
        for applied in (True, False):
            s = Desk(browser, out, width, [six(A, "架空の記事A"), six(B, "架空の記事B")])
            row = s.start("架空の記事A")
            _, check, approve = parts(row)
            check.check()
            s.status, s.lose = status, applied
            if status == 200 and not applied:
                s.status = 502
            approve.click()
            s.status_text(CONFLICT if status == 409 else UNSURE)
            s.status_text("「架空の記事A」（原稿 v3）")
            expect(s.page.get_by_text("承認されていません")).to_have_count(0)
            group = s.page.get_by_role("group", name="記事と配信の管理")
            expect(group).to_have_js_property("disabled", True)
            # A failed refresh keeps the lock.
            s.fail_desk = 1
            s.refresh()
            s.status_text("再取得できませんでした。")
            expect(group).to_have_js_property("disabled", True)
            approve.evaluate("button => button.click()")
            assert len(s.posts) == 1
            s.refresh()
            s.status_text("は承認済みです。" if applied else "更新した時点で記録されていません。")
            expect(group).to_have_js_property("disabled", False)
            expect(_bucket_button(s.page, "掲載").locator("b")).to_have_text(
                "1" if applied else "0"
            )
            if not applied:
                # Only a new confirmation can send it again.
                expect(check).not_to_be_checked()
                s.status, s.lose = 200, False
                check.check()
                approve.click()
                s.status_text("を承認しました。")
                assert len(s.posts) == 2
            s.close()

    for status, text in (
        (400, "入力内容を確認してください。"),
        (403, "操作権限を確認できません。"),
    ):
        s = Desk(browser, out, width, [six(A, "架空の記事A")])
        row = s.start("架空の記事A")
        _, check, approve = parts(row)
        check.check()
        s.status = status
        approve.click()
        s.status_text(text)
        expect(s.page.get_by_text(UNSURE)).to_have_count(0)
        s.close()

    # Saved, but the desk could not be read again.
    s = Desk(browser, out, width, [six(A, "架空の記事A")])
    row = s.start("架空の記事A")
    _, check, approve = parts(row)
    check.check()
    s.hold = "/api/admin/decision"
    with s.page.expect_request("**/api/admin/decision"):
        approve.click()
    s.fail_desk = 1
    s.release(json=dict(ok=True))
    s.status_text("「架空の記事A」（原稿 v3）を承認しましたが、表示は更新前です。")
    s.close()


def check_others(browser, out, width):
    """Other formats and decisions keep the browser's own confirmation."""
    legacy = dict(DRAFT, id=A, title="旧形式の記事", date=DAY, flags=[], history=[])
    asked = dict(
        legacy,
        id=B,
        title="設問つきの記事",
        question=dict(
            situation="状況",
            choices=["一", "二", "三"],
            reasons=["一", "二", "三"],
            conditions=["一", "二", "三"],
            rationale="解説",
            answer=[0, 1],
        ),
    )
    unknown = dict(six("c" * 64, "形式不明の記事"), article_format="seven")
    s = Desk(browser, out, width, [legacy, asked, unknown, six("d" * 64, "架空の記事D")])
    row = s.start("旧形式の記事")
    expect(row.get_by_role("region", name="承認する内容")).to_have_count(0)
    row.get_by_role("checkbox").check()
    row.get_by_role("button", name="記事を承認", exact=True).click()
    s.status_text("更新しました。")
    row = s.draft("設問つきの記事")
    row.get_by_role("checkbox").check()
    row.get_by_role("button", name="記事と設問を承認", exact=True).click()
    expect(_bucket_button(s.page, "掲載").locator("b")).to_have_text("2")
    row = s.draft("形式不明の記事")
    expect(row.get_by_role("alert")).to_be_visible()
    expect(row.get_by_role("button")).to_have_count(0)
    row = s.draft("架空の記事D")
    row.get_by_label("判断の理由").fill("架空の理由")
    row.get_by_role("button", name="却下", exact=True).click()
    expect(_bucket_button(s.page, "非掲載").locator("b")).to_have_text("1")
    assert [p[2]["action"] for p in s.posts] == ["approve", "approve_both", "reject"]
    assert len(s.dialogs) == 3 and "「旧形式の記事」を記事を承認しますか？" in s.dialogs[0]
    s.close()


def check_places(browser, out, width):
    def state(key, name, value, **values):
        return dict(six(key * 64, name), state=value, **values)

    rows = [
        state("1", "候補日のある稿", "APPROVED"),
        state("2", "候補のない稿", "APPROVED"),
        state("3", "掲載中の稿", "PUBLISHED"),
        state("4", "読者に出ない稿", "PUBLISHED"),
        state("5", "評価だけの稿", "AUDIT"),
        state("6", "期限切れの稿", "APPROVED", expired=True),
    ]
    rows[1]["publication_day"] = None
    s = Desk(browser, out, width, rows)
    s.published = 1
    s.login()
    s.manage()
    places = s.page.get_by_label("掲載状態の集計")
    expect(places.locator("div")).to_have_count(3)
    for i, text in enumerate(("掲載待ち1件", "掲載中1件", "評価専用1件")):
        expect(places.locator("div").nth(i)).to_contain_text(text)
    numbers = [places.locator("dd").nth(i).bounding_box() for i in range(3)]
    assert len({box["y"] for box in numbers}) == 1, numbers
    block = places.locator("..")
    assert block.bounding_box()["height"] <= 90, block.bounding_box()
    scope = s.page.locator("summary").filter(has_text="全件（絞り込み前）")
    expect(scope).not_to_contain_text("掲載されないものを含む")
    expect(block.get_by_text("読者画面に現在出ている記事です。", exact=False)).to_be_hidden()
    scope.click()
    expect(block.get_by_text("読者画面に現在出ている記事です。", exact=False)).to_be_visible()
    # The counts ignore the search.
    s.page.get_by_role("searchbox", name="原稿を検索").fill("該当なし")
    expect(_bucket_button(s.page, "すべて").locator("b")).to_have_text("0")
    expect(places.locator("div").first).to_contain_text("掲載待ち1件")
    s.page.get_by_role("button", name="条件をクリア").click()
    expect(s.page.get_by_role("group", name="原稿の状態").get_by_role("button")).to_have_count(5)
    expect(_bucket_button(s.page, "掲載").locator("b")).to_have_text("3")
    row = s.draft("候補のない稿", "非掲載")
    expect(s.page.get_by_text("掲載候補なし（承認済み）・掲載見送り")).to_be_visible()
    expect(row.locator("summary").first).to_contain_text("掲載候補なし")
    expect(row.locator("summary").first).not_to_contain_text("掲載待ち")
    row.get_by_label("判断の理由").fill("架空の理由")
    expect(row.get_by_role("button", name="取り下げ")).to_be_enabled()
    row = s.draft("候補日のある稿", "掲載")
    expect(row.locator("summary span").first).to_have_text("掲載待ち")
    expect(row.locator("summary").first).to_contain_text(NEXT + "（予定）")
    assert s.page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    # An older server omits the day. Never present that as "none".
    for item in s.rows:
        del item["publication_day"]
    s.refresh()
    expect(places.locator("div").first).to_contain_text("承認済み2件")
    expect(scope).to_contain_text("承認済みは掲載されないものを含む")
    expect(places).not_to_contain_text("掲載待ち")
    row = s.draft("候補のない稿", "掲載")
    expect(row.locator("summary").first).to_contain_text("掲載候補日　不明")
    expect(row.locator("summary span").first).to_have_text("承認済み")
    expect(row.locator("summary").first).not_to_contain_text("掲載待ち")
    expect(row).not_to_contain_text("掲載候補なし")
    s.rows[:] = [six(A, "架空の記事A")]
    del s.rows[0]["publication_day"]
    s.refresh()
    row = s.draft("架空の記事A")
    for label, value in (("元の配信予定日", DAY), ("掲載候補日", "不明")):
        line = parts(row)[0].locator("dl > div").filter(has_text=label)
        expect(line).to_contain_text(label + value)
    s.close()

    # A stopped delivery returns nothing. That is not zero. Without control it is not "stopped".
    for enabled in (False, None, True):
        s = Desk(browser, out, width, [], kind="normal")
        s.enabled = enabled
        s.login()
        s.manage()
        stopped = s.page.get_by_text("0件という意味ではありません。", exact=False)
        rail = s.page.locator("#metrics")
        if enabled is False:
            expect(stopped).to_be_visible()
            expect(places_of(s)).to_have_count(0)
            expect(rail).to_contain_text("現在公開中停止中")
        else:
            expect(places_of(s)).to_contain_text("掲載中0件")
            expect(stopped).to_have_count(0)
            expect(rail).to_contain_text("現在公開中0 件")
            unset = s.page.get_by_text("配信は未設定です。", exact=False)
            expect(unset).to_have_count(1 if enabled is None else 0)
        s.close()


def places_of(s):
    return s.page.get_by_label("掲載状態の集計")


def check_reader(browser, out, width):
    def shown(day):
        label = f"仮想日　2026年12月{day[8:]}日"
        expect(s.page.locator("header time")).to_contain_text(label)

    # Back from the first article after a login returns to the list, not to the login page.
    for kind in ("run", "normal"):
        s = Desk(browser, out, width, kind=kind)
        s.login()
        s.page.locator("#link-" + ID_SHORT).click()
        expect(s.page.locator("#article-title")).to_be_visible()
        s.page.go_back()
        expect(s.page.locator("#link-" + ID_SHORT)).to_be_visible()
        s.close()

    # Both virtual days differ from the real day and from the cards' own date.
    s = Desk(browser, out, width)
    s.login()
    expect(s.page.get_by_text("本人用・手動運転")).to_be_visible()
    expect(s.page.locator(".edition")).not_to_contain_text("日次配信")
    shown(DAY)
    s.issue_day = NEXT
    s.page.get_by_role("button", name="AIE Journal のトップへ").click()
    shown(NEXT)
    for back in (
        lambda: s.page.get_by_role("button", name="一覧に戻る").first.click(),
        s.page.go_back,
    ):
        s.page.locator("#link-" + ID_SHORT).click()
        expect(s.page.locator("#article-title")).to_be_visible()
        expect(s.page.get_by_text("本人用・手動運転")).to_be_visible()
        shown(NEXT)
        # The suggestion below the article reads the same list. Let it finish before the hold.
        expect(s.page.locator(".next-story")).to_be_visible()
        s.hold = "/api/v1/news"
        with s.page.expect_request("**/api/v1/news?*"):
            back()
        shown(NEXT)
        s.release(status=503, json=dict(code="UNAVAILABLE"))
        expect(s.page.locator("main").get_by_role("alert")).to_be_visible()
        shown(NEXT)
        s.page.get_by_role("button", name="再読み込み").click()
        expect(s.page.locator("#link-" + ID_SHORT)).to_be_visible()

    # A reply from before the day moved arrives after the newer list.
    s.hold = "/api/v1/news"
    with s.page.expect_request("**/api/v1/news?*"):
        s.page.get_by_role("button", name="AIE Journal のトップへ").click()
    s.issue_day = LATER
    s.page.get_by_role("button", name="AIE Journal のトップへ").click()
    shown(LATER)
    late = s.held.pop()
    try:
        late.fulfill(json=dict(status="PUBLISHED", items=[], next_cursor=None, issue_day=DAY))
    except Exception as error:  # The page has already dropped the request.
        assert "fulfill" in str(error)
    s.page.wait_for_timeout(200)
    shown(LATER)

    # Another run starts from its own day, even when that day is earlier.
    s.run, s.day, s.issue_day = RUN_B, DAY, DAY
    s.page.locator("#link-" + ID_SHORT).click()
    s.notice(SWITCHED)
    s.hold = "/api/v1/news"
    with s.page.expect_request("**/api/v1/news?*"):
        s.page.get_by_role("button", name="切替後の運転を開く").click()
    shown(DAY)
    s.release(status=503, json=dict(code="UNAVAILABLE"))
    s.close()

    # A direct link shows the session's day, without asking for a list.
    s = Desk(browser, out, width)
    s.day = NEXT
    s.login()
    shown(NEXT)
    # The day comes from the session, so it shows before the first list arrives.
    expect(s.page.locator("#link-" + ID_SHORT)).to_be_visible()
    s.page.evaluate(f"history.pushState(null, '', '/?entry={ID_SHORT}')")
    before = len(s.calls)
    s.page.evaluate("dispatchEvent(new PopStateEvent('popstate'))")
    expect(s.page.locator("#article-title")).to_be_visible()
    shown(NEXT)
    assert s.calls[before][1].endswith(ID_SHORT)
    # A pause may move the day. The reopened article follows the session.
    s.page.wait_for_load_state("networkidle")
    s.paused = True
    s.page.get_by_role("button", name="一覧に戻る").first.click()
    s.notice(PAUSED)
    s.paused, s.day = False, LATER
    s.page.get_by_role("button", name="状態を確認").click()
    shown(LATER)
    s.close()

    s = Desk(browser, out, width, kind="normal")
    s.login()
    expect(s.page.locator(".edition")).to_contain_text("日次配信")
    expect(s.page.get_by_text("本人用・手動運転")).to_have_count(0)
    expect(s.page.locator("header time")).not_to_contain_text("仮想日")
    s.close()


CHECKS = (
    check_details,
    check_changes,
    check_kept,
    check_repeats,
    check_failures,
    check_others,
    check_places,
    check_reader,
)

if __name__ == "__main__":
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome", headless=True)
        for width in map(int, sys.argv[2:] or ("320", "1180")):
            for verify in CHECKS:
                verify(chrome, Path(sys.argv[1]).resolve(), width)
                print("approval", verify.__name__, width, "OK", flush=True)
        chrome.close()
