"""Approving again a draft whose earlier approval no longer counts for the current run.

Fictional responses that follow the contract. They do not show that the real server finds the
right drafts or counts. Usage: verify_reapproval.py <operations build> [width ...]
"""

import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from shared_daily_reapproval_checks import _bucket_button
from verify_approval import CONFLICT, DAY, LATER, NEXT, UNSURE, A, B, Desk, six, warning
from verify_operations import DRAFT
from verify_run_aware import PAUSED, RUN_A, RUN_B, SWITCHED

C = "c" * 64
REASON = "現在の運転と掲載先に対するものと確認できないため、掲載に使えません。"
UNREADABLE = "再承認の情報の形式を確認できないため、再承認できません。"
DROPPED = "「記事のみ再承認」を選ぶと、設問の承認は外れます。"
QUESTION = dict(
    situation="状況",
    choices=["一", "二", "三"],
    reasons=["一", "二", "三"],
    conditions=["一", "二", "三"],
    rationale="解説",
    answer=[0, 1],
)


def terms(n=1, **values):
    return dict(
        dict(
            reason="TARGET_CHANGED",
            confirmation=f"{n:064x}",
            first_day=NEXT,
            last_day=LATER,
            approve_by=NEXT + "T06:45:00+09:00",
            valid_until="2027-01-31T23:59:58+09:00",
        ),
        **values,
    )


def lapsed(row, again=None, **values):
    """Approved under version 2. The same article, without an approval that counts now."""
    row = dict(row, date=NEXT, state="APPROVED", publication_day=None, flags=[], judge="pass")
    row.pop("approval_day", None)
    row["history"] = [
        dict(
            version=2,
            edition=1,
            action="approve",
            seconds=5,
            human="correct",
            fields=[],
            at=DAY + "T09:00:00+09:00",
        )
    ]
    return dict(row, reapproval=again or terms(), **values)


def warned(n=1, **values):
    found = [warning(1, "COUNT_UNIT"), warning(2, "FACT_SHORTAGE")]
    return lapsed(six(A, "架空の記事A"), terms(n, warnings=found, **values))


def legacy(key, title, **values):
    return lapsed(dict(DRAFT, id=key, title=title), **values)


class Server(Desk):
    """Accepts only what the contract allows, and records what was approved."""

    def __init__(self, browser, out, width, rows, **values):
        super().__init__(browser, out, width, rows, **values)
        self.business = self.real = DAY + "T18:03:00+09:00"

    def desk(self):
        desk = super().desk()
        desk["server_now"] = self.real
        if self.kind != "normal":
            desk["manual_now"] = self.business
        return desk

    def decide(self, body):
        row = next(d for d in self.rows if d["id"] == body["id"])
        assert row["version"] == body["version"]
        action, again = body["action"], row.get("reapproval")
        if action.startswith("approve"):
            assert body["confirmed"] is True
            assert body.get("reapproval_confirmation") == (again and again["confirmation"])
            asked = row["discussion"] and ("six" if "article_format" in row else "legacy")
            assert body.get("confirmed_article_format") == (asked or None)
            source = again or row
            ids = [w["id"] for w in source.get("warnings", [])]
            assert [w["id"] for w in body.get("warning_reviews", [])] == ids
            assert all(w["decision"] == "ok" for w in body.get("warning_reviews", []))
            assert not again or body["review"]["human"] == "unknown"
            row.update(
                publication_day=again["first_day"] if again else row["publication_day"],
                with_question=action == "approve_both",
                state="APPROVED",
            )
        else:
            assert "reapproval_confirmation" not in body
            row["state"] = dict(hide="HIDDEN", reject="REJECTED")[action]
        self.record(row, action)

    def record(self, row, action):
        entry = dict(seconds=1, human="unknown", fields=[], at=DAY + "T12:00:00+09:00")
        row["history"] = [*row["history"], dict(entry, version=row["version"], action=action)]
        row["version"] += 1
        row.pop("reapproval", None)
        row.pop("warnings", None)

    def count(self, bucket, number):
        expect(_bucket_button(self.page, bucket).locator("b")).to_have_text(str(number))

    def idle(self):
        expect(self.page.get_by_role("button", name="更新", exact=True)).to_be_enabled()

    def fits(self):
        assert self.page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def button(row, name):
    return row.get_by_role("button", name=name, exact=True)


def judge(row):
    for i in range(2):
        row.get_by_role("radio", name="問題なし").nth(i).check()
    row.get_by_role("checkbox").check()


def cleared(row):
    expect(row.get_by_role("region", name="警告の確認")).to_contain_text("確認済み 0 / 2件")
    expect(row.get_by_role("checkbox")).not_to_be_checked()
    expect(button(row, "この版を再承認")).to_be_disabled()


def check_display(browser, out, width):
    """The same form and list, with every term, and nothing that the server refuses."""
    first = six(B, "初回の記事B")
    gone = lapsed(six(C, "候補のない記事C"))
    del gone["reapproval"]
    s = Server(browser, out, width, [warned(), first, gone])
    s.login()
    s.manage()
    s.count("確認待ち", 2)
    s.count("掲載", 0)
    s.count("非掲載", 1)
    expect(s.page.get_by_label("掲載状態の集計").locator("div").first).to_contain_text(
        "掲載待ち0件"
    )
    titles = s.page.locator('details[name="active-draft"]:visible summary strong')
    expect(titles.nth(0)).to_have_text("初回の記事B")
    expect(titles.nth(1)).to_have_text("架空の記事A")

    row = s.draft("架空の記事A")
    summary = row.locator("summary").first
    for text in (
        "再承認待ち",
        f"掲載候補日　{NEXT}（予定）",
        "警告・未判断 2件（根拠・前提 1件、数値 1件）",
    ):
        expect(summary).to_contain_text(text)
    for text in ("もう一度承認が必要です。", REASON, "以前の警告の判断と確認は引き継ぎません。"):
        expect(row).to_contain_text(text)
    panel = row.get_by_role("region", name="承認する内容")
    for text in (
        "架空の記事A",
        "原稿 v3",
        "本人用・手動運転の読者画面",
        f"{NEXT}（予定）",
        f"最長で {LATER} の朝刊まで候補になります。",
        f"{NEXT} 6時45分まで（この運転の仮想時刻）",
        "2027-01-31 23:59:58（実時刻）",
        "未判断 2件（根拠・前提 1件、数値 1件）　要修正 0件",
    ):
        expect(panel).to_contain_text(text)
    expect(panel.locator("dt").filter(has_text="設問")).to_have_count(0)
    expect(row).not_to_contain_text("今の条件で掲載できる朝刊はありません。")
    names = [b for b in row.locator("button:visible").all_inner_texts() if "承認" in b or "却" in b]
    assert names == ["この版を再承認"], names
    for name in ("却下", "差し戻し", "設問を追加承認"):
        expect(button(row, name)).to_have_count(0)
    expect(row.get_by_role("combobox")).to_have_count(0)
    s.fits()

    # Keyboard only. Judgements alone, or the final check alone, are not enough.
    approve, check = button(row, "この版を再承認"), row.get_by_role("checkbox")
    check.focus()
    s.page.keyboard.press("Space")
    expect(approve).to_be_disabled()
    for i in range(2):
        row.get_by_role("radio", name="問題なし").nth(i).focus()
        s.page.keyboard.press("Space")
    expect(approve).to_be_enabled()
    s.page.keyboard.press("ArrowRight")
    expect(approve).to_be_disabled()
    expect(row).to_contain_text("再承認待ちの場合は取り下げ")
    s.page.keyboard.press("ArrowLeft")
    check.focus()
    s.page.keyboard.press("Space")
    expect(approve).to_be_disabled()
    s.page.keyboard.press("Space")
    approve.focus()
    s.page.keyboard.press("Enter")
    s.status_text("「架空の記事A」（原稿 v3）を再承認しました。")
    ((_, sent, body),) = s.posts
    assert sent == RUN_A and not s.dialogs
    seconds = body.pop("review")["seconds"]
    assert type(seconds) is int and seconds >= 0
    assert body == dict(
        id=A,
        version=3,
        action="approve",
        reason="",
        confirmed=True,
        confirmed_article_format="six",
        reapproval_confirmation=f"{1:064x}",
        warning_reviews=[dict(id=str(n) * 64, decision="ok") for n in (1, 2)],
    )
    s.count("確認待ち", 1)
    # The first approval of the next draft never carries the confirmation.
    row = s.draft("初回の記事B")
    expect(row).not_to_contain_text(REASON)
    row.get_by_role("checkbox").check()
    button(row, "この版を承認").click()
    s.status_text("「初回の記事B」（原稿 v3）を承認しました。")
    assert "reapproval_confirmation" not in s.posts[1][2]
    s.count("掲載", 2)
    # A draft without a morning is not under 掲載. It can still be withdrawn.
    row = s.draft("候補のない記事C", "非掲載")
    expect(row.locator('button:has-text("承認")')).to_have_count(0)
    row.get_by_label("判断の理由").fill("架空の理由")
    button(row, "取り下げ").click()
    s.status_text("更新しました。")
    assert s.posts[2][2]["action"] == "hide" and s.posts[2][2]["id"] == C
    expect(row.locator("summary span").first).to_have_text("取り下げ")
    s.count("非掲載", 1)
    expect(s.page.get_by_label("掲載状態の集計").locator("div").first).to_contain_text(
        "掲載待ち2件"
    )
    s.close()

    # Hiding needs no confirmation of the terms. Normal delivery has no virtual clock.
    s = Server(browser, out, width, [warned()], kind="normal")
    row = s.start("架空の記事A")
    expect(row).to_contain_text(f"{NEXT} 6時45分まで")
    expect(row).not_to_contain_text("仮想時刻")
    row.get_by_label("判断の理由").fill("架空の理由")
    button(row, "取り下げ").click()
    s.status_text("更新しました。")
    assert s.posts[0][2]["action"] == "hide" and len(s.dialogs) == 1
    s.count("非掲載", 1)
    s.close()


def check_question(browser, out, width):
    """Legacy drafts. The question is approved or dropped, and the format follows `discussion`."""
    for approved in (True, False):
        for name, action, note in (
            ("記事のみ再承認", "approve", "設問は承認していません。"),
            ("記事と設問を再承認", "approve_both", "設問も承認しました。"),
        ):
            draft = legacy(A, "設問つきの記事", question=QUESTION, with_question=approved)
            s = Server(browser, out, width, [draft])
            row = s.start("設問つきの記事")
            panel = row.get_by_role("region", name="承認する内容")
            expect(panel).to_contain_text(DROPPED if approved else "未承認です。")
            expect(panel.get_by_text(DROPPED)).to_have_count(int(approved))
            expect(button(row, "設問を追加承認")).to_have_count(0)
            expect(button(row, name)).to_be_disabled()
            row.get_by_role("checkbox").check()
            button(row, name).click()
            s.status_text("「設問つきの記事」（原稿 v3）を再承認しました。" + note)
            ((_, _, body),) = s.posts
            assert body["action"] == action and body["confirmed_article_format"] == "legacy"
            assert "warning_reviews" not in body and not s.dialogs
            # Once the approval counts again, the question can still join it.
            row = s.draft("設問つきの記事", "掲載")
            expect(button(row, "設問を追加承認")).to_have_count(int(action == "approve"))
            s.fits()
            s.close()

    # An older draft without a discussion sends no format. The question does not matter.
    for question in (None, QUESTION):
        draft = legacy(A, "問いのない記事", discussion="", question=question)
        s = Server(browser, out, width, [draft])
        row = s.start("問いのない記事")
        approve = button(row, "記事のみ再承認" if question else "記事を再承認")
        expect(approve).to_be_disabled()
        row.get_by_role("checkbox", name="原稿の内容を確認しました").check()
        approve.click()
        s.status_text("を再承認しました。")
        body = s.posts[0][2]
        assert body["confirmed"] is True and "confirmed_article_format" not in body
        s.close()

    # The text can be corrected, which ends the approval. The question cannot.
    draft = legacy(A, "設問つきの記事", question=QUESTION, with_question=True, editable=True)
    s = Server(browser, out, width, [draft])
    row = s.start("設問つきの記事")
    expect(row).to_contain_text("本文を保存すると承認が外れ、再照合に回ります。")
    expect(row.get_by_text("設問を編集")).to_have_count(0)
    row.get_by_role("checkbox").check()
    row.get_by_text("原稿を編集", exact=True).click()
    form = row.locator("form")
    form.get_by_label("要約").fill("直した要約")
    expect(button(row, "記事と設問を再承認")).to_be_disabled()
    form.get_by_label("変更理由").fill("架空の理由")
    button(form, "変更を保存").click()
    s.status_text("更新しました。")
    path, _, body = s.posts[0]
    assert (
        path.endswith("/edit")
        and body["kind"] == "article"
        and "要約" in body["changes"]["summary"]
    )
    assert "承認を解除し" in s.dialogs[0]
    s.close()


def check_changes(browser, out, width):
    """Anything changed after the page was shown stops the request and ends every judgement."""
    other = [warning(1, "COUNT_UNIT"), warning(3, "BARE_NUMBER")]
    for change, shown in (
        (warned(2, first_day=LATER), LATER + "（予定）"),
        (warned(2, last_day=NEXT), NEXT + "（予定）"),
        (warned(2, approve_by=DAY + "T06:45:00+09:00"), DAY + " 6時45分まで"),
        (warned(2, valid_until="2027-01-30T00:00:00+09:00"), "2027-01-30 00:00:00"),
        (dict(reapproval=terms(2, warnings=other)), "引用外の数値"),
        (dict(warned(2), version=4), "架空の記事A"),
    ):
        s = Server(browser, out, width, [warned()])
        s.business = DAY + "T05:00:00+09:00"
        row = s.start("架空の記事A")
        judge(row)
        s.rows[0].update(change)
        button(row, "この版を再承認").click()
        s.status_text("「架空の記事A」（原稿 v3）の再承認を送信していません。")
        assert not s.posts
        row = s.draft("架空の記事A")
        expect(row).to_contain_text(shown)
        cleared(row)
        s.close()

    # Somebody else approved or hid it, or it can no longer be approved.
    for action, bucket in (("approve", "掲載"), ("hide", "非掲載"), (None, "非掲載")):
        s = Server(browser, out, width, [warned()])
        row = s.start("架空の記事A")
        judge(row)
        if action == "hide":
            s.rows[0]["state"] = "HIDDEN"
        if action:
            s.record(s.rows[0], action)
            s.rows[0]["publication_day"] = NEXT
        else:
            del s.rows[0]["reapproval"]
        button(row, "この版を再承認").click()
        s.status_text("の再承認を送信していません。")
        assert not s.posts
        s.count("確認待ち", 0)
        s.count(bucket, 1)
        s.close()

    # The same confirmation keeps the judgements of this run, and never the final check.
    s = Server(browser, out, width, [warned(), six(B, "架空の記事B")])
    row = s.start("架空の記事A")
    judge(row)
    row.get_by_label("判断の理由").fill("残すメモ")
    s.rows[0] = warned()
    s.refresh()
    s.idle()
    row = s.draft("架空の記事A")
    expect(row.get_by_role("region", name="警告の確認")).to_contain_text("確認済み 2 / 2件")
    expect(row.get_by_role("checkbox")).not_to_be_checked()
    expect(row.get_by_label("判断の理由")).to_have_value("残すメモ")
    row.get_by_role("checkbox").check()
    s.draft("架空の記事B")
    row = s.draft("架空の記事A")
    expect(row.get_by_role("checkbox")).not_to_be_checked()
    expect(row.get_by_text("確認を解除しました")).to_be_visible()
    # A new confirmation ends both, even with the same warnings.
    judge(row)
    s.rows[0] = warned(2)
    s.refresh()
    s.idle()
    cleared(s.draft("架空の記事A"))
    # So does a pause for the check, and another run for everything.
    judge(s.draft("架空の記事A"))
    s.paused = True
    button(row, "この版を再承認").click()
    s.notice(PAUSED)
    s.paused = False
    s.page.get_by_role("button", name="状態を確認").click()
    expect(row.get_by_role("checkbox")).not_to_be_checked()
    row.get_by_role("checkbox").check()
    s.run = RUN_B
    button(row, "この版を再承認").click()
    s.notice(SWITCHED)
    s.page.get_by_role("button", name="切替後の運転を開く").click()
    cleared(s.draft("架空の記事A"))
    assert not s.posts
    s.close()

    # An approval judged as the first one is not one for the next run.
    first = six(A, "架空の記事A", warnings=[warning(1, "COUNT_UNIT"), warning(2, "FACT_SHORTAGE")])
    s = Server(browser, out, width, [first])
    row = s.start("架空の記事A")
    judge(row)
    button(row, "この版を承認").click()
    s.status_text("を承認しました。")
    s.rows[0] = dict(warned(), version=4)
    s.refresh()
    s.idle()
    cleared(s.draft("架空の記事A"))
    s.close()


def check_results(browser, out, width):
    """After a conflict or a lost reply only the history tells, by version and action."""
    both = legacy(A, "設問つきの記事", question=QUESTION, with_question=True)
    for status in (200, 409, 503):
        for done in ("approve_both", "approve", "hide", "again", None):
            s = Server(browser, out, width, [dict(both)])
            row = s.start("設問つきの記事")
            row.get_by_role("checkbox").check()
            approve = button(row, "記事と設問を再承認")
            s.hold = "/api/admin/decision"
            with s.page.expect_request("**/api/admin/decision"):
                # The second press finds everything locked.
                approve.evaluate("button => { button.click(); button.click(); }")
            expect(approve).to_be_disabled()
            assert len(s.posts) == 1
            stored = s.rows[0]
            if done in ("approve_both", "again"):
                s.decide(s.posts[0][2])
            elif done:
                stored["state"] = "HIDDEN" if done == "hide" else "APPROVED"
                s.record(stored, done)
            if done == "again":
                # The run changed once more before the page could read the result.
                stored.update(reapproval=terms(3), publication_day=None)
            # Approved, but no longer for any morning.
            ending = "現在は掲載候補なしです。" if status == 409 else ""
            if done == "approve_both" and ending:
                stored["publication_day"] = None
            if status == 200:
                s.held.pop().abort()
            else:
                s.release(status=status, json=dict(code="CHECK_REQUIRED"))
            s.status_text(CONFLICT if status == 409 else UNSURE.replace("承認", "再承認"))
            group = s.page.get_by_role("group", name="記事と配信の管理")
            expect(group).to_have_js_property("disabled", True)
            s.fail_desk = 1
            s.refresh()
            s.status_text("再取得できませんでした。")
            approve.evaluate("button => button.click()")
            assert len(s.posts) == 1
            s.refresh()
            s.status_text(
                "「設問つきの記事」（原稿 v3）"
                + {
                    "approve_both": "は再承認済みです。設問も承認されています。" + ending,
                    "again": "の再承認は記録されましたが、その後に状態が変わりました。",
                    None: "の再承認は、更新した時点で記録されていません。内容を",
                }.get(done, "の再承認は、更新した時点で記録されていません。同じ版に別の操作が")
            )
            s.count("確認待ち", int(done in ("again", None)))
            if done in ("again", None):
                row = s.draft("設問つきの記事")
                expect(row.get_by_role("checkbox")).not_to_be_checked()
                expect(button(row, "記事と設問を再承認")).to_be_disabled()
            s.close()

    s = Server(browser, out, width, [dict(both)])
    row = s.start("設問つきの記事")
    row.get_by_role("checkbox").check()
    s.status = 400
    button(row, "記事のみ再承認").click()
    s.status_text("入力内容を確認してください。")
    s.close()


def check_edits(browser, out, width):
    """A reload of the same version can end editing. What was typed can be read and discarded."""
    both = legacy(A, "設問つきの記事", question=QUESTION, with_question=True, editable=True)
    approved = dict(both, publication_day=NEXT)
    del approved["reapproval"]

    def start():
        s = Server(browser, out, width, [dict(approved), six(B, "架空の記事B")])
        s.login()
        s.manage()
        return s, s.draft("設問つきの記事", "掲載")

    def reload(s, change):
        s.rows[0] = dict(change)
        s.refresh()
        s.idle()
        return s.draft("設問つきの記事")

    for editor, field_name, typed, change in (
        ("設問を編集", "situation", "直した状況", both),
        ("原稿を編集", "summary", "直した要約", dict(both, editable=False)),
    ):
        for name, action in (("記事と設問を再承認", "approve_both"), ("取り下げ", "hide")):
            s, row = start()
            row.get_by_text(editor, exact=True).click()
            form = row.locator("form:visible")
            form.locator(f"textarea[name={field_name}]").fill(typed)
            form.locator("textarea[name=reason]").fill("架空の理由")
            row = reload(s, change)
            form = row.locator("form:visible")
            expect(form.get_by_role("alert")).to_contain_text("保存できません。")
            expect(row.get_by_text(editor + "（未保存・保存できません）")).to_be_visible()
            field = form.locator(f"textarea[name={field_name}]")
            expect(field).to_have_value(typed)
            expect(field).not_to_be_editable()
            # Only what was typed is left, and there is no way to send it.
            expect(form.locator("textarea")).to_have_count(2)
            expect(button(form, "変更を保存")).to_have_count(0)
            expect(row).to_contain_text("保存できない入力が残っています。")
            row.get_by_role("checkbox").check()
            row.get_by_label("判断の理由").fill("架空の理由")
            expect(button(row, name)).to_be_disabled()
            s.fits()
            discard = button(form, "入力を破棄")
            discard.focus()
            s.page.keyboard.press("Enter")
            expect(row.locator("form")).to_have_count(int(editor == "設問を編集"))
            expect(row.get_by_text("保存できない")).to_have_count(0)
            button(row, name).click()
            s.status_text("を再承認しました。" if action != "hide" else "更新しました。")
            assert [p[2]["action"] for p in s.posts] == [action]
            s.close()

        # The reason alone is kept as well. It stops nothing until the editor closes.
        for name, action in (("記事と設問を再承認", "approve_both"), ("取り下げ", "hide")):
            s, row = start()
            row.get_by_text(editor, exact=True).click()
            form = row.locator("form:visible")
            form.locator("textarea[name=reason]").fill("先に書いた理由")
            row.get_by_label("判断の理由").fill("架空の理由")
            expect(button(form, "変更を保存")).to_be_disabled()
            expect(button(row, "取り下げ")).to_be_enabled()
            expect(row.get_by_text("未保存")).to_have_count(0)
            row = reload(s, change)
            form = row.locator("form:visible")
            expect(form.get_by_role("alert")).to_contain_text("保存できません。")
            expect(row.get_by_text(editor + "（未保存・保存できません）")).to_be_visible()
            expect(form.locator("textarea")).to_have_count(1)
            kept = form.locator("textarea[name=reason]")
            expect(kept).to_have_value("先に書いた理由")
            expect(kept).not_to_be_editable()
            expect(button(form, "変更を保存")).to_have_count(0)
            row.get_by_role("checkbox").check()
            expect(row.get_by_label("判断の理由")).to_have_value("架空の理由")
            expect(button(row, name)).to_be_disabled()
            s.fits()
            button(form, "入力を破棄").click()
            expect(row.locator("form")).to_have_count(int(editor == "設問を編集"))
            expect(row.get_by_text("先に書いた理由")).to_have_count(0)
            button(row, name).click()
            s.status_text("を再承認しました。" if action != "hide" else "更新しました。")
            assert [(p[2]["action"], p[2]["reason"]) for p in s.posts] == [(action, "架空の理由")]
            s.close()

        # A change without a reason leaves no empty field for one.
        s, row = start()
        row.get_by_text(editor, exact=True).click()
        row.locator(f"form:visible textarea[name={field_name}]").fill(typed)
        row = reload(s, change)
        expect(row.locator("form:visible textarea")).to_have_count(1)
        s.close()

        # An editor without any input just closes. Another version takes nothing over.
        other = dict(change, version=4)
        for latest, name, text in (
            (change, None, ""),
            (change, "reason", " \n　"),
            (other, field_name, typed),
            (other, "reason", "先に書いた理由"),
        ):
            s, row = start()
            row.get_by_text(editor, exact=True).click()
            if name:
                row.locator(f"form:visible textarea[name={name}]").fill(text)
            row = reload(s, latest)
            expect(row.get_by_text("未保存")).to_have_count(0)
            expect(row.get_by_text("保存できない")).to_have_count(0)
            row.get_by_role("checkbox").check()
            expect(button(row, "記事と設問を再承認")).to_be_enabled()
            s.close()

    # Nor does another run. The text that can still be edited stays as it was.
    s, row = start()
    row.get_by_text("原稿を編集", exact=True).click()
    row.locator("form:visible textarea[name=summary]").fill("直した要約")
    row.locator("form:visible textarea[name=reason]").fill("先に書いた理由")
    row = reload(s, both)
    expect(row.get_by_text("原稿を編集（未保存）")).to_be_visible()
    expect(button(row, "変更を保存")).to_be_enabled()
    s.run = RUN_B
    s.refresh()
    s.notice(SWITCHED)
    s.page.get_by_role("button", name="切替後の運転を開く").click()
    row = s.draft("設問つきの記事")
    expect(row.get_by_text("未保存")).to_have_count(0)
    for field in row.locator("textarea[name=reason]").all():
        expect(field).to_have_value("")
    assert not s.posts
    s.close()


def check_invalid(browser, out, width):
    """Terms that this page cannot show in full are never confirmed. The rest still works."""
    good = terms()
    cases = [
        dict(reason="LATER_REASON"),
        dict(confirmation="F" * 64),
        dict(first_day="2026-02-30"),
        dict(first_day=LATER, last_day=NEXT),
        dict(approve_by=NEXT + "T07:00:00+09:00"),
        dict(valid_until=NEXT + "T07:00:00Z"),
        dict(warnings=[]),
        dict(warnings=[warning(1, "UNKNOWN")]),
        dict(another="項目"),
    ]
    values = [dict(good, **case) for case in cases]
    values += [{k: v for k, v in good.items() if k != key} for key in good] + [None, "文字", []]
    rows = [
        dict(lapsed(six(f"{n:064x}", f"不正な記事{n:02}")), reapproval=value, editable=True)
        for n, value in enumerate(values)
    ]
    s = Server(browser, out, width, rows)
    s.login()
    s.manage()
    s.count("確認待ち", 0)
    s.count("掲載", 0)
    s.count("非掲載", len(rows))
    search = s.page.get_by_role("searchbox", name="原稿を検索")
    for n in range(len(rows)):
        search.fill(f"不正な記事{n:02}")
        row = s.draft(f"不正な記事{n:02}", "非掲載")
        expect(row.locator("summary").first).to_contain_text("掲載候補なし")
        expect(row.get_by_role("alert")).to_contain_text(UNREADABLE)
        expect(row.locator('button:has-text("承認")')).to_have_count(0)
        expect(row.locator("form")).to_have_count(0)
    row.get_by_label("判断の理由").fill("架空の理由")
    button(row, "取り下げ").click()
    s.status_text("更新しました。")
    assert [p[2]["action"] for p in s.posts] == ["hide"]
    s.close()

    # On any other draft the terms mean nothing, and its own operations stay.
    cited = dict(warning(1, "COUNT_UNIT"), citations=[dict(tag="S001", fact=0, text="X")])
    broken = lapsed(six(A, ""), terms(warnings=[cited]))
    rows = [
        dict(six(A, "初回の記事A"), reapproval=good),
        dict(lapsed(six(B, "候補日のある記事B")), publication_day=NEXT),
        dict(lapsed(six(C, "掲載中の記事C")), state="PUBLISHED"),
        # The terms are fine, but the draft cannot be shown.
        dict(lapsed(six("d" * 64, "壊れた記事D")), claims=None),
        dict(broken, id="e" * 64, title="根拠がnullの記事E", facts=None),
        dict(broken, id="f" * 64, title="根拠のない記事F"),
    ]
    del rows[-1]["facts"]
    s = Server(browser, out, width, rows)
    row = s.start("初回の記事A")
    s.count("確認待ち", 1)
    expect(row.locator("summary").first).not_to_contain_text("再承認待ち")
    row.get_by_role("checkbox").check()
    del s.rows[0]["reapproval"]
    button(row, "この版を承認").click()
    s.status_text("の承認を送信していません。")
    row = s.draft("初回の記事A")
    row.get_by_role("checkbox").check()
    button(row, "この版を承認").click()
    s.status_text("「初回の記事A」（原稿 v3）を承認しました。")
    for name, bucket in (
        ("候補日のある記事B", "掲載"),
        ("掲載中の記事C", "掲載"),
        ("壊れた記事D", "非掲載"),
        ("根拠がnullの記事E", "非掲載"),
        ("根拠のない記事F", "非掲載"),
    ):
        row = s.draft(name, bucket)
        expect(row.locator('button:has-text("承認")')).to_have_count(0)
        row.get_by_label("判断の理由").fill("架空の理由")
        button(row, "取り下げ").click()
        s.idle()
    assert [p[2]["action"] for p in s.posts] == ["approve"] + ["hide"] * 5
    s.close()


def check_ends(browser, out, width):
    """The last moment of `approve_by` still counts. That of `valid_until` does not."""
    end = "2027-01-31T23:59:58+09:00"
    for business, real, waiting in (
        (NEXT + "T06:45:00+09:00", "2027-01-31T23:59:57.999999+09:00", True),
        (NEXT + "T06:45:00.001000+09:00", DAY + "T18:03:00+09:00", False),
        (DAY + "T18:03:00+09:00", end, False),
    ):
        s = Server(browser, out, width, [lapsed(six(A, "架空の記事A"))])
        s.business, s.real = business, real
        s.login()
        s.manage()
        s.count("確認待ち", int(waiting))
        row = s.draft("架空の記事A", "確認待ち" if waiting else "非掲載")
        if waiting:
            row.get_by_role("checkbox").check()
            button(row, "この版を再承認").click()
            s.status_text("を再承認しました。")
        else:
            expect(row.locator("summary").first).to_contain_text("掲載候補なし")
            expect(row.get_by_role("alert")).to_have_count(0)
            expect(button(row, "この版を再承認")).to_have_count(0)
        s.close()

    # It ended while the page was open.
    s = Server(browser, out, width, [lapsed(six(A, "架空の記事A"))])
    row = s.start("架空の記事A")
    row.get_by_role("checkbox").check()
    s.real = end
    button(row, "この版を再承認").click()
    s.status_text("の再承認を送信していません。")
    s.count("確認待ち", 0)
    assert not s.posts
    s.close()


CHECKS = (
    check_display,
    check_question,
    check_changes,
    check_results,
    check_edits,
    check_invalid,
    check_ends,
)

if __name__ == "__main__":
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome", headless=True)
        for width in map(int, sys.argv[2:] or ("320", "1180")):
            for verify in CHECKS:
                verify(chrome, Path(sys.argv[1]).resolve(), width)
                print("reapproval", verify.__name__, width, "OK", flush=True)
        chrome.close()
