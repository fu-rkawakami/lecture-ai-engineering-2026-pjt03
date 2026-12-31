"""Six fields in the real FE export, with fictional API responses and a simulated approval gate."""

import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright
from shared_daily_reapproval_checks import AUTH, DAY, HOME, ID_A, ID_B, _bucket_button, _make_desk
from verify_operations import CANDIDATES, DESK, DRAFT, expand_filters
from verify_reader_commentary_40 import _open_direct_entry

# Fictional library and fictional lecture 4 on search evaluation.
FIELDS = dict(
    title="架空市立図書館、利用案内の検索を試行",
    summary="質問に合わせて利用案内の該当箇所を示す機能を試した。",
    detail="「予約が入った本はいつまで借りられますか。延長もできますか」と入力すると、"
    "貸出期間は表示されたが、別ページの延長条件は表示されなかった。",
    explanation="検索結果の評価で扱う再現率は、必要な資料をどれだけ拾えたかを表す。",
    focus="回答が正しくても、必要な条件が抜けていないか？",
    discussion="予約が入った本について、利用者が返却期限と延長の可否を判断できるよう、検索結果をどう見せますか？",
)
HEADINGS = ["詳しい内容", "講義とのつながり", "着目ポイント", "考える問い"]
MEMO = "考えをメモする（任意）"
SECRET = "FICTIONAL_MEMO_78"
SIX = dict(article_format="six", **FIELDS)
PUBLISHED = ("c" * 64, "d" * 64)


def verify(browser, out, width):
    page = browser.new_page(offline=True, viewport=dict(width=width, height=850))
    page.set_default_timeout(5000)
    errors, posts, requests = [], [], []
    hide_dialogs = []

    def confirm(dialog):
        if "取り下げ" in dialog.message:
            hide_dialogs.append(dialog.message)
            if len(hide_dialogs) == 1:
                return dialog.dismiss()
        dialog.accept()

    page.on("dialog", confirm)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if SECRET in m.text else None)
    page.add_init_script("""
        const old = Storage.prototype.setItem;
        Storage.prototype.setItem = function(k,v) {
          if ((k+v).includes('FICTIONAL_MEMO_78')) console.error('FICTIONAL_MEMO_78');
          return old.call(this,k,v);
        };
    """)
    claim = dict(DRAFT["claims"][0], field="focus", text=FIELDS["focus"], premise_ids=[])
    draft = dict(DRAFT, **SIX, claims=[claim], flags=[], question=None)
    del draft["related"], draft["topic"]
    rows = [draft]
    manual = True
    # The stored format is independent of the GET projection.
    stored = {draft["id"]: "six", ID_A: "legacy", ID_B: "six"}
    edition = "1" * 64

    def card(entry):
        return dict(
            entry_id=entry,
            entry_version=edition,
            date=DAY,
            primary=4,
            related=[],
            title=FIELDS["title"],
            summary=FIELDS["summary"],
            news_kind="paper" if entry == PUBLISHED[0] else "product",
        )

    def route(r):
        req = r.request
        u = urlsplit(req.url)
        requests.append(req.method + " " + req.url + (req.post_data or ""))
        if req.url.startswith(AUTH + "/oauth2/authorize?"):
            back = HOME + "?" + urlencode(dict(state=parse_qs(u.query)["state"][0], code="ok"))
            return r.fulfill(content_type="text/html", body=f'<a href="{back}">Confirm</a>')
        if req.url == AUTH + "/oauth2/token":
            return r.fulfill(
                headers={"Access-Control-Allow-Origin": HOME.rstrip("/")},
                json=dict(token_type="Bearer", access_token="synthetic", expires_in=900),
            )
        if not req.url.startswith(HOME):
            errors.append(req.url)
            return r.abort()
        path = u.path
        if path == "/owner.json":
            return r.fulfill(json=dict(login=AUTH, client="synthetic"))
        if path == "/api/admin/pilot/status":
            return r.fulfill(json=dict(until=None))
        if path == "/api/v1/session":
            if not manual:
                return r.fulfill(json=dict(role="operator"))
            return r.fulfill(
                json=dict(role="operator", manual_day=DAY, shared_daily=True, private_features=True)
            )
        if path == "/api/v1/news":
            lecture = parse_qs(u.query).get("lecture_no")
            items = [card(entry) for entry in PUBLISHED]
            if lecture:
                items = [item for item in items if lecture == [str(item["primary"])]]
            return r.fulfill(
                json=dict(
                    status="PUBLISHED",
                    total=len(items),
                    issue_day=DAY,
                    today_count=len(items),
                    updated_at=DAY + "T00:00:00Z",
                    items=items,
                    next_cursor=None,
                )
            )
        if path.endswith("/interest"):
            assert req.method == "GET" and parse_qs(u.query) == {"entry_version": [edition]}
            return r.fulfill(
                json=dict(entry_id=path.split("/")[-2], entry_version=edition, interested=False)
            )
        if path.startswith("/api/v1/news/"):
            entry = path.split("/")[-1]
            if entry not in PUBLISHED:
                return r.fulfill(status=404, json=dict(code="NOT_FOUND"))
            notes = {k: FIELDS[k] for k in ("explanation", "focus", "discussion")}
            return r.fulfill(
                json=dict(
                    kind="article",
                    article_format="six",
                    article=card(entry),
                    record_events=False,
                    body=dict(detail=FIELDS["detail"]),
                    commentary=dict(relation="評価", **notes),
                    sources=[dict(issuer="架空図書館", url=HOME + "source")],
                )
            )
        if path == "/api/admin/desk":
            desk = _make_desk(rows)
            if not manual:
                for key in ("manual_day", "manual_now", "shared_daily", "settings_snapshot"):
                    del desk[key]
            return r.fulfill(json=desk)
        if path == "/api/admin/edit":
            body = req.post_data_json
            assert "warning_reviews" not in body
            posts.append(body)
            edited = next(d for d in rows if d["id"] == body["id"])
            edited.pop("warnings", None)
            edited.update(
                body["changes"],
                version=edited["version"] + 1,
                state="RECHECK",
                claims=[],
                flags=[],
                editable=False,
            )
            return r.fulfill(json=dict(ok=True))
        if path == "/api/admin/decision":
            body = req.post_data_json
            posts.append(body)
            row = next(d for d in rows if d.get("id") == body["id"])
            if "warnings" not in row or body["action"] != "approve":
                assert "warning_reviews" not in body
            if body["action"] == "hide":
                assert row["state"] in ("APPROVED", "PUBLISHED")
                if row["version"] != body["version"]:
                    return r.fulfill(status=409, json=dict(code="CHECK_REQUIRED"))
                row.update(state="HIDDEN", version=row["version"] + 1)
                return r.fulfill(json=dict(ok=True))
            if body["action"] == "reject":
                assert (
                    row["state"] == "HELD" and body["reason"] and body["version"] == row["version"]
                )
                assert "confirmed_article_format" not in body
                row.update(state="REJECTED", version=row["version"] + 1)
                return r.fulfill(json=dict(ok=True))
            expected = stored[row["id"]]
            if "warnings" in row:
                assert body["warning_reviews"] == [
                    dict(id=w["id"], decision="ok") for w in row["warnings"]
                ]
            if (
                body.get("confirmed_article_format") != expected
                or body.get("confirmed") is not True
                or body["version"] != row["version"]
            ):
                return r.fulfill(status=409, json=dict(code="CHECK_REQUIRED"))
            row.pop("warnings", None)
            row.update(state="APPROVED", version=row["version"] + 1)
            return r.fulfill(json=dict(ok=True))
        target = (out / (path.lstrip("/") or "index.html")).resolve()
        if target.is_relative_to(out) and target.is_file():
            return r.fulfill(path=target)
        errors.append(path)
        return r.abort()

    page.route("**/*", route)
    page.goto(HOME)
    page.get_by_role("button", name="ログイン →").click()
    page.get_by_role("link", name="Confirm").click()
    labels = page.locator(".story-card .lecture")
    expect(labels).to_have_count(2)
    expand_filters(page)
    lecture = page.get_by_label("講義回で絞り込む")
    lecture.select_option("5")
    expect(page.get_by_role("heading", name="条件に合う記事がありません")).to_be_visible()
    with page.expect_response(HOME + "api/v1/news?lecture_no=4"):
        lecture.select_option("4")
    expect(labels).to_have_text(["第4回評価", "第4回評価"])
    article = page.locator("article.reading")
    memo = article.get_by_role("textbox", name=MEMO)
    for entry, version in [
        (PUBLISHED[0], "1" * 64),
        (PUBLISHED[1], "1" * 64),
        (PUBLISHED[1], "2" * 64),
    ]:
        edition = version
        with page.expect_response(HOME + "api/v1/news/" + entry):
            if entry == PUBLISHED[0]:
                page.locator(".story-card h2 a").first.click()
            else:
                _open_direct_entry(page, entry)
        expect(article.locator(".story-body h2")).to_have_text(HEADINGS)
        expect(page.get_by_role("region", name="警告の確認")).to_have_count(0)
        expect(article).not_to_contain_text("引用原文")
        expect(article).not_to_contain_text("機械検査の指摘")
        expect(article).not_to_contain_text("照合AIの判定")
        expect(article.get_by_role("button", name="興味あり")).to_have_attribute(
            "aria-pressed", "false"
        )
        expect(article.locator(".article-related, .other-perspective")).to_have_count(0)
        expect(article).to_contain_text("第4回　" + FIELDS["explanation"])
        expect(article).to_contain_text(FIELDS["discussion"])
        expect(article).not_to_contain_text("理解度チェック")
        expect(article.locator("form")).to_have_count(0)
        if entry == PUBLISHED[0]:
            article.locator(".back").last.scroll_into_view_if_needed()
            next_story = article.locator(".next-story")
            expect(next_story).to_contain_text("同じ講義から、もう1本")
            expect(next_story).to_have_attribute("href", "/?entry=" + PUBLISHED[1])
        expect(memo).to_be_hidden()
        before = len(requests)
        article.locator("summary", has_text=MEMO).click()
        expect(article.get_by_text("送信・保存されません。記事を離れると消えます")).to_be_visible()
        expect(memo).to_have_value("")
        save_button = article.get_by_role("button", name="あとで読む", exact=True)
        memo.fill(SECRET)
        save_button.click()
        expect(memo).to_have_value(SECRET)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert SECRET not in page.evaluate(
            "JSON.stringify([localStorage,sessionStorage,history.state,document.cookie])"
        )
        # Scrolling near the footer can load NextStory, a fixed, body-free GET.
        assert all(req == "GET " + HOME + "api/v1/news?" for req in requests[before:])
    article.get_by_role("button", name="一覧に戻る").first.click()
    expect(labels).to_have_count(2)
    _open_direct_entry(page, entry)
    expect(memo).to_be_hidden()
    article.locator("summary", has_text=MEMO).click()
    expect(memo).to_have_value("")
    memo.fill(SECRET)
    assert (
        memo.evaluate("""node => {
        dispatchEvent(new PageTransitionEvent('pagehide', {persisted:true}));
        return node.value;
    }""")
        == ""
    )
    page.goto(HOME)
    page.get_by_role("button", name="ログイン →").click()
    page.get_by_role("link", name="Confirm").click()
    assert not any("/api/admin/" in req for req in requests)
    page.get_by_role("button", name="運営画面へ").click()
    active = page.locator('details[name="active-draft"]:visible')
    row = active.first
    approve = row.get_by_role("button", name="記事を承認", exact=True)
    check = row.get_by_role("checkbox")
    refresh = page.get_by_role("button", name="更新", exact=True)
    row.locator("summary").first.click()
    expect(row.get_by_role("heading", name="主講義")).to_be_visible()
    expect(row.get_by_text("第4回　評価", exact=True)).to_be_visible()
    expect(row).not_to_contain_text("論点")
    expect(row).not_to_contain_text("関連講義")
    expect(row).to_contain_text("選定理由")
    expect(row.get_by_text("自動照合の対象外・掲載前に人が確認")).to_be_visible()
    expect(row.get_by_role("heading").filter(has_text="考える問い")).to_have_count(1)
    expect(row).not_to_contain_text("設問")
    expect(approve).to_be_disabled()
    check.check()
    approve.click()
    expect(_bucket_button(page, "掲載").locator("b")).to_have_text("1")
    assert posts[-1]["confirmed"] is True and posts[-1]["confirmed_article_format"] == "six"
    assert posts[-1]["action"] == "approve"
    _bucket_button(page, "掲載").click()
    row.locator("summary").first.click()
    row.locator("summary", has_text="原稿を編集").click()
    assert row.locator("form textarea").evaluate_all("els=>els.map(e=>e.name)") == [
        *FIELDS,
        "reason",
    ]
    changed = dict(FIELDS, discussion="どのような順で情報を示しますか？")
    row.locator('textarea[name="discussion"]').fill(changed["discussion"])
    row.get_by_label("変更理由").fill("問いを短く")
    row.get_by_role("button", name="変更を保存").click()
    expect(_bucket_button(page, "要修正").locator("b")).to_have_text("1")
    assert posts[-1]["changes"] == changed and posts[-1]["kind"] == "article"
    assert "confirmed_article_format" not in posts[-1]
    _bucket_button(page, "要修正").click()
    row.locator("summary").first.click()
    expect(approve).to_have_count(0)
    draft.update(
        state="READY", version=6, flags=[dict(claim=1, code="actor")], claims=[claim], previous=SIX
    )
    refresh.click()
    expect(_bucket_button(page, "確認待ち").locator("b")).to_have_text("1")
    _bucket_button(page, "確認待ち").click()
    row.locator("summary").first.click()
    expect(approve).to_be_disabled()
    expect(check).not_to_be_checked()
    row.get_by_role("button", name="主張 1 を開く").click()
    expect(row.get_by_role("button", name="主張 1", exact=True)).to_contain_text(FIELDS["focus"])
    row.locator("summary", has_text="改稿前").click()
    expect(row).to_contain_text(FIELDS["discussion"])
    expect(row).not_to_contain_text("article_format")
    row.get_by_label("指摘された主張を出典と照合し、考える問いを確認しました").check()
    approve.click()
    expect(_bucket_button(page, "掲載").locator("b")).to_have_text("1")
    assert posts[-1]["version"] == 6 and posts[-1]["confirmed_article_format"] == "six"

    # Same projection, but only the genuine brief accepts the legacy confirmation.
    brief = {k: v for k, v in FIELDS.items() if k != "detail"}
    rows[:] = [dict(DRAFT, **brief, id=i, claims=[claim]) for i in (ID_A, ID_B)] + [
        dict(draft, state="READY", example="混在")
    ]
    refresh.click()
    expect(active).to_have_count(3)
    broken = active.last
    broken.locator("summary").first.click()
    expect(broken.get_by_role("alert")).to_be_visible()
    expect(broken.get_by_role("button", name="記事を承認")).to_have_count(0)
    for entry in (ID_A, ID_B):
        if row.get_attribute("open") is None:
            row.locator("summary").first.click()
        check.check()
        with page.expect_response(lambda res: res.url.endswith("/decision")) as result:
            approve.click()
        assert posts[-1]["id"] == entry and posts[-1]["confirmed_article_format"] == "legacy"
        assert posts[-1]["confirmed"] is True
        assert result.value.status == (200 if entry == ID_A else 409)
        if entry == ID_A:
            expect(active).to_have_count(2)
    expect(
        page.get_by_text("状態が変わりました。最新の情報に更新してから操作してください。")
    ).to_be_visible()
    assert rows[0]["state"] == "APPROVED" and rows[1]["state"] == "READY"
    # Restoring the marker and detail on the same version needs a fresh confirmation.
    rows[1].update(article_format="six", detail=FIELDS["detail"])
    refresh.click()
    expect(row.get_by_text("自動照合の対象外・掲載前に人が確認")).to_be_visible()
    expect(check).not_to_be_checked()
    expect(approve).to_be_disabled()
    check.check()
    rows[1].update(discussion="ほかにどんな条件を表示しますか？")
    refresh.click()
    expect(row.locator("p", has_text=rows[1]["discussion"])).to_be_visible()
    expect(check).not_to_be_checked()
    expect(approve).to_be_disabled()
    assert len(posts) == 5

    # Both formats, with and without warnings, must lose confirmation on every change.
    for fmt in ("legacy", "six"):
        current = dict(DRAFT, **brief, id=ID_A, flags=[])
        if fmt == "six":
            current.update(SIX)
        rows[:] = [current]
        for seq, change in enumerate(
            [
                dict(version=10),
                dict(version=11),
                dict(id=ID_B),
                dict(discussion="どこが不明ですか？"),
                dict(flags=DRAFT["flags"]),
                dict(version=12),
                dict(id=ID_A),
                dict(flags=[dict(claim=1, code="cause")]),
                dict(flags=[]),
            ]
        ):
            current.update(change, date=f"2027-02-{seq + 1:02d}")
            refresh.click()
            expect(active).to_have_count(1)
            expect(row.locator("time").first).to_have_text(current["date"])
            if row.get_attribute("open") is None:
                row.locator("summary").first.click()
            if seq == 0:
                # Both stored formats can carry the old selection fields.
                expect(row).to_contain_text("第5回　検索とデータ")
                expect(row).to_contain_text("比較条件をそろえる")
            expect(check).not_to_be_checked()
            expect(approve).to_be_disabled()
            check.check()
            expect(approve).to_be_enabled()
    # Missing discussion plus a warning: checking only the warning must never attest the question.
    rows[:] = [dict(DRAFT, id=ID_A, version=13)]
    del rows[0]["discussion"]
    refresh.click()
    expect(row.locator("summary").first).to_contain_text("v13")
    row.locator("summary").first.click()
    row.get_by_label("指摘された主張を出典と照合しました").check()
    with page.expect_response(lambda res: res.url.endswith("/decision")) as missing:
        approve.click()
    assert missing.value.status == 409 and rows[0]["state"] == "READY"
    assert posts[-1]["confirmed"] and "confirmed_article_format" not in posts[-1]

    # A broken row cannot write or displace the server's slot counts or the valid hold.
    held = dict(DRAFT, state="HELD", version=14, flags=[], claims=[])
    rows[:] = []
    for i, key in enumerate(("facts", "version", "id", "claims", "detail")):
        damaged = dict(held | SIX, id=str(i + 3) * 64, title=f"破損例{i}")
        del damaged[key]
        rows.append(damaged)
    rows[0]["slots"] = dict(day=DAY, limit=5, approved=4)
    rows.extend([dict(held, id=ID_A, title="正常な旧保留稿"), dict(held | SIX, id=ID_B)])
    rows[-1]["claims"] = [
        dict(DRAFT["claims"][0], field="focus", text=SIX["focus"], verdict=verdict)
        for verdict in ("不足", "矛盾")
    ]
    refresh.click()
    expect(_bucket_button(page, "要修正").locator("b")).to_have_text("7")
    _bucket_button(page, "要修正").click()
    expect(page.get_by_role("status").filter(has_text="承認済みの掲載候補 4件")).to_be_visible()
    for bad in active.all()[:-2]:
        bad.locator("summary").first.click()
        expect(bad.get_by_role("alert")).to_be_visible()
        expect(bad.locator("button, input, textarea, select")).to_have_count(0)
    for expected_id, remaining in [(ID_B, 6), (ID_A, 5)]:
        good = active.last
        good.locator("summary").first.click()
        if expected_id == ID_B:
            expect(good.get_by_role("button", name="記事を承認")).to_have_count(0)
            expect(good.get_by_role("region", name="警告の確認")).to_have_count(0)
            expect(good).to_contain_text("事実・不足")
            expect(good).to_contain_text("事実・矛盾")
        reject = good.get_by_role("button", name="却下", exact=True)
        expect(reject).to_be_disabled()
        good.get_by_label("判断の理由").fill("架空例を却下")
        reject.click()
        expect(active).to_have_count(remaining)
        assert posts[-1]["id"] == expected_id and posts[-1]["action"] == "reject"
    assert len(posts) == 8
    verify_withdrawal(page, rows, posts, hide_dialogs)
    verify_warnings(page, rows, posts)
    manual = False
    verify_warning_poll(page, rows)
    manual = True
    page.remove_listener("dialog", confirm)
    verify_manual_paper(page, requests)
    assert not errors and not any(SECRET in req for req in requests), errors
    page.close()


def verify_manual_paper(page, requests):
    # The server chooses the visible papers. The virtual day stays in December.
    start = len(requests)
    paper = dict(
        DRAFT | SIX,
        date=DAY,
        title="架空論文・検索精度の比較",
        detail="架空の比較結果を記録した。",
        facts=["Fictional paper evidence."],
        discovery_source_ids=["arxiv"],
        approval_closed=True,
        editable=False,
        returnable=False,
        owner_review_until="2027-01-01T10:00:00+09:00",
        question=None,
    )
    other = dict(
        paper,
        id=ID_A,
        title="別の論文",
        detail="別の本文",
        facts=["Other evidence."],
        owner_review_until="2027-01-01T10:01:00+09:00",
    )
    invalid = dict(
        paper, id=ID_B, title="不正な期限", owner_review_until="2027-02-30T09:00:00+09:00"
    )
    desk = _make_desk([paper, other, invalid])
    desk["server_now"] = "2027-01-01T09:59:45+09:00"
    page.clock.set_system_time(datetime.fromisoformat(desk["server_now"]))
    delayed = []
    pause = False
    endpoint = HOME + "api/admin/desk"

    def load(route):
        assert route.request.method == "GET"
        if pause:
            delayed.append(route)
        else:
            route.fulfill(json=desk)

    page.route(endpoint, load)
    queue = page.get_by_role("region", name="原稿の確認")
    rows = queue.locator('details[name="active-draft"]')
    row = rows.filter(has_text=paper["title"])
    refresh = page.get_by_role("button", name="更新", exact=True)

    def reopen(count):
        page.reload()
        page.get_by_role("button", name="ログイン →").click()
        page.get_by_role("link", name="Confirm").click()
        page.get_by_role("button", name="運営画面へ").click()
        expect(_bucket_button(page, "すべて").locator("b")).to_have_text(str(count))

    def inspect_paper(bucket):
        expect(_bucket_button(page, "確認待ち")).to_have_attribute("aria-pressed", "true")
        expect(_bucket_button(page, "確認待ち").locator("b")).to_have_text("0")
        expect(_bucket_button(page, "非掲載").locator("b")).to_have_text("2")
        expect(row).to_have_count(0)
        _bucket_button(page, bucket).click()
        queue.get_by_label("原稿の種類").select_option("paper")
        expect(queue).not_to_contain_text(invalid["title"])
        summary = row.locator("summary").first
        expect(summary).to_contain_text("承認不可")
        expect(summary).to_contain_text("閲覧期限 2027年1月1日 10:00:00（日本時間）")
        expect(summary).not_to_contain_text("期限切れ")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(summary).to_contain_text("論文")
        expect(summary).to_contain_text(paper["title"])
        summary.click()
        for text in (paper["detail"], paper["facts"][0]):
            expect(row.get_by_text(text, exact=True)).to_be_visible()
        expect(row.get_by_role("button", name="記事を承認")).to_have_count(0)
        expect(row.get_by_role("button", name="差し戻し")).to_have_count(0)
        expect(row.locator("summary", has_text="原稿を編集")).to_have_count(0)
        reject = row.get_by_role("button", name="却下", exact=True)
        expect(reject).to_be_disabled()
        row.get_by_label("判断の理由").fill("架空の理由")
        expect(reject).to_be_enabled()

    reopen(2)
    inspect_paper("非掲載")
    native = []

    def cancel(dialog):
        native.append(dialog.message)
        dialog.dismiss()

    page.on("dialog", cancel)
    dialog = page.get_by_role("dialog", name="操作の確認")
    confirm = dialog.get_by_role("button", name="確定", exact=True)
    dismiss = dialog.get_by_role("button", name="キャンセル")
    row.get_by_role("button", name="却下", exact=True).click()
    expect(dialog.locator("p")).to_have_text("この論文原稿を却下しますか？ 記事は掲載されません。")
    expect(dismiss).to_be_focused()
    dismiss.click()
    expect(dialog).to_have_count(0)
    reopen(2)
    inspect_paper("すべて")

    # Even a pending GET cannot keep the opened draft or bring it back.
    pause = True
    with page.expect_request(endpoint):
        refresh.click()
    page.clock.fast_forward(15000)
    expect(row).to_have_count(0)
    expect(rows).to_have_count(1)
    expect(queue).not_to_contain_text(paper["detail"])
    delayed.pop().fulfill(json=desk)
    expect(refresh).to_be_enabled()
    expect(_bucket_button(page, "すべて").locator("b")).to_have_text("1")
    expect(row).to_have_count(0)
    expect(rows).to_contain_text(other["title"])

    # Simulate resuming after sleep without firing the scheduled timer.
    rows.locator("summary").first.click()
    with page.expect_request(endpoint):
        refresh.click()
    page.clock.set_system_time(datetime.fromisoformat("2027-01-01T10:01:10+09:00"))
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(rows).to_have_count(0)
    expect(_bucket_button(page, "すべて").locator("b")).to_have_text("0")
    delayed.pop().fulfill(status=500)
    expect(refresh).to_be_enabled()
    expect(rows).to_have_count(0)
    pause = False
    desk.update(server_now=other["owner_review_until"], articles=[])
    reopen(0)
    expect(rows).to_have_count(0)

    # Foreground sleep: only wall time advances. No focus, pageshow or visibility event.
    sleeping = dict(paper, id="e" * 64, owner_review_until="2027-01-01T10:07:05+09:00")
    desk.update(server_now="2027-01-01T10:02:00+09:00", articles=[sleeping])
    page.clock.pause_at(datetime.fromisoformat(desk["server_now"]))
    refresh.click()
    expect(_bucket_button(page, "非掲載").locator("b")).to_have_text("1")
    _bucket_button(page, "非掲載").click()
    row.locator("summary").first.click()
    expect(row.get_by_text(paper["detail"], exact=True)).to_be_visible()
    row.get_by_label("判断の理由").fill("架空の理由")
    row.get_by_role("button", name="却下", exact=True).click()
    expect(dialog).to_be_visible()
    before = page.evaluate("performance.now()")
    page.clock.set_system_time(datetime.fromisoformat(sleeping["owner_review_until"]))
    assert page.evaluate("performance.now()") == before
    assert row.count() == 1
    page.clock.fast_forward(1000)
    expect(dialog).to_have_count(0)
    expect(rows).to_have_count(0)
    expect(queue).not_to_contain_text(paper["detail"])
    expect(_bucket_button(page, "すべて").locator("b")).to_have_text("0")

    # A closer deadline must not be rounded up to a full second.
    desk.update(
        server_now="2027-01-01T10:07:06.750+09:00",
        articles=[dict(paper, id="f" * 64, owner_review_until="2027-01-01T10:07:07+09:00")],
    )
    refresh.click()
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("閲覧期限 2027年1月1日 10:07:07（日本時間）")
    page.clock.fast_forward(249)
    assert rows.count() == 1
    page.clock.fast_forward(1)
    expect(rows).to_have_count(0)

    # A wall clock jump just before confirmation must stop the POST, even before a timer.
    def reject(target):
        target.locator("summary").first.click()
        target.get_by_label("判断の理由").fill("架空の理由")
        target.get_by_role("button", name="却下", exact=True).click()
        expect(dialog).to_be_visible()

    desk.update(
        server_now="2027-01-01T10:08:00+09:00",
        articles=[dict(paper, owner_review_until="2027-01-01T10:09:00+09:00")],
    )
    refresh.click()
    reject(row)
    page.clock.set_system_time(datetime.fromisoformat("2027-01-01T10:09:10+09:00"))
    confirm.click()
    expect(dialog).to_have_count(0)
    expect(rows).to_have_count(0)

    # Confirm a different valid draft while the last time-limited row disappears.
    posts = []

    def decide(route):
        body = route.request.post_data_json
        posts.append(body)
        desk.update(articles=[])
        route.fulfill(json=dict(ok=True))

    page.route(HOME + "api/admin/decision", decide)
    regular = dict(DRAFT | SIX, id=ID_B, title="通常の論文", date=DAY, question=None)
    limited = dict(paper, owner_review_until="2027-01-01T10:10:00+09:00")
    desk.update(server_now="2027-01-01T10:09:50+09:00", articles=[regular, limited])
    refresh.click()
    _bucket_button(page, "すべて").click()
    reject(rows.filter(has_text=regular["title"]))
    expect(dialog).to_contain_text(regular["title"])
    page.clock.fast_forward(10000)
    expect(row).to_have_count(0)
    expect(dialog).to_be_visible()
    assert not posts
    confirm.click()
    expect(_bucket_button(page, "すべて").locator("b")).to_have_text("0")
    assert len(posts) == 1 and posts[0]["id"] == ID_B and posts[0]["action"] == "reject"
    assert posts[0]["version"] == regular["version"]

    # Try other confirmations with a time-limited draft still in the desk.
    limited = dict(paper, version=10, owner_review_until="2027-01-01T11:00:00+09:00")
    verify_other_confirmations(page, desk, limited, regular, dialog)

    # Force a refresh behind the modal to simulate invalidation during confirmation.
    desk.update(server_now="2027-01-01T10:10:00+09:00", articles=[limited])
    refresh.click()
    reject(row)
    limited["version"] += 1
    refresh.evaluate("button => button.click()")
    expect(dialog).to_have_count(0)
    expect(row.locator("summary").first).to_contain_text("v11")
    reject(row)
    pause = True
    with page.expect_request(endpoint):
        refresh.evaluate("button => button.click()")
    delayed.pop().fulfill(status=500)
    expect(dialog).to_have_count(0)
    expect(refresh).to_be_enabled()
    expect(rows).to_have_count(0)
    pause = False
    refresh.click()
    _bucket_button(page, "非掲載").click()
    reject(row)
    confirm.click()
    expect(_bucket_button(page, "すべて").locator("b")).to_have_text("0")
    assert len(posts) == 2 and posts[1]["id"] == limited["id"] and posts[1]["version"] == 11
    assert posts[1]["action"] == "reject" and posts[1]["reason"] == "架空の理由"
    desk.update(articles=[dict(limited, id=ID_A)])
    refresh.click()
    reject(row)
    page.route(AUTH + "/logout?*", lambda r: r.fulfill(content_type="text/html", body="Signed out"))
    page.clock.fast_forward(901000)
    expect(page.get_by_text("Signed out", exact=True)).to_be_visible()
    expect(dialog).to_have_count(0)
    assert not native and len(posts) == 2
    assert not any("/api/admin/" in req for req in requests[start:])


def verify_other_confirmations(page, desk, limited, regular, dialog):
    hold = dict(
        DRAFT,
        id=ID_A,
        state="HELD",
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
            edit_until="2027-01-02T06:30:00+09:00",
            approval_until="2027-01-02T06:45:00+09:00",
        ),
    )
    item = dict(id=ID_B, version=1, title="架空の点検", url=HOME, reason="架空", priority=False)
    desk.update(
        articles=[limited, regular, hold],
        insights=DESK["insights"],
        discovery_enabled=True,
        inspection=dict(entries=[dict(day=DAY, item=item, result=None)]),
    )
    page.get_by_role("button", name="更新", exact=True).click()
    page.locator("summary").filter(has_text=hold["title"]).first.click()
    page.get_by_role("button", name="AIに修正案を作らせる").click()
    expect(dialog).to_contain_text("推論費用")
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    page.locator("summary").filter(has_text=regular["title"]).first.click()
    page.locator("summary:visible").filter(has_text="原稿を編集").click()
    page.locator('textarea[name="title"]:visible').fill("架空の変更")
    page.get_by_label("変更理由").filter(visible=True).fill("架空の理由")
    page.get_by_role("button", name="変更を保存").click()
    expect(dialog).to_contain_text("再照合")
    page.keyboard.press("Escape")
    page.get_by_role("button", name="AI評価", exact=True).click()
    page.locator("summary").filter(has_text=item["title"]).click()
    page.get_by_role("button", name="見送りでよい").click()
    expect(dialog).to_contain_text("記録しますか")
    page.keyboard.press("Escape")
    page.route(HOME + "api/admin/discovery", lambda r: r.fulfill(json=CANDIDATES))
    page.get_by_role("button", name="情報源", exact=True).click()
    panel = page.get_by_role("region", name="ニュースの発見経路")
    chosen = panel.get_by_role("checkbox", name="出典未確認のモデルを選択")
    chosen.check()
    panel.get_by_role("form").locator('input[name="product"]').fill("架空")
    chosen.click()
    expect(dialog).to_contain_text("解除しますか")
    page.keyboard.press("Escape")
    expect(chosen).to_be_checked()
    page.get_by_role("button", name="原稿", exact=True).click()
    _bucket_button(page, "すべて").click()


def verify_warnings(page, rows, posts):
    start = len(posts)
    original = "One <b>test</b> returned 12."
    source = dict(tag="S007", fact=0, text=original)
    text = "試行では12件、再試行でも12件を得た。"
    count = dict(
        id="1" * 64,
        code="COUNT_UNIT",
        field="summary",
        sentence=1,
        text=text,
        highlights=["12件"],
        reason="数え方の確認",
        citations=[source],
        references=[],
    )
    premise = dict(
        id="2" * 64,
        code="PREMISE_SHORTAGE",
        field="focus",
        sentence=6,
        text=SIX["focus"],
        highlights=[SIX["focus"]],
        reason="前提の確認",
        citations=[],
        references=[source],
    )
    draft = dict(
        DRAFT | SIX,
        id=ID_B,
        version=31,
        summary=text,
        facts=[original],
        warnings=[count, premise],
        question=None,
    )
    rows[:] = [draft]
    refresh = page.get_by_role("button", name="更新", exact=True)
    ready = _bucket_button(page, "確認待ち")
    active = page.locator('details[name="active-draft"]:visible')
    row = active.first
    panel = row.get_by_role("region", name="警告の確認")
    approve = row.get_by_role("button", name="記事を承認", exact=True)
    check = row.get_by_label("指摘された主張を出典と照合し、考える問いを確認しました")
    ok = panel.get_by_role("radio", name="問題なし")
    fix = panel.get_by_role("radio", name="要修正")
    refresh.click()
    expect(ready.locator("b")).to_have_text("1")
    ready.click()
    row.locator("summary").first.click()
    expect(panel).to_contain_text("確認済み 0 / 2件")
    expect(panel).to_contain_text("第7文")
    expect(panel.locator("mark")).to_have_text(["12件", "12件", SIX["focus"]])
    expect(panel).not_to_contain_text("照合AIの判定")
    expect(panel).to_contain_text(original)
    expect(panel.locator("p b")).to_have_count(0)
    expect(panel.get_by_text("引用なし", exact=True)).to_be_visible()
    expect(panel.get_by_text("参考（引用外）", exact=True)).to_be_visible()
    expect(panel.get_by_text("S007（出典 1）", exact=False)).to_have_count(2)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    check.check()
    expect(approve).to_be_disabled()
    ok.first.check()
    expect(panel).to_contain_text("確認済み 1 / 2件")
    expect(approve).to_be_disabled()
    fix.last.check()
    expect(panel).to_contain_text("確認済み 2 / 2件　要修正 1件")
    expect(approve).to_be_disabled()
    row.locator("summary", has_text="原稿を編集").click()
    row.locator('textarea[name="summary"]').fill("試行で得た値は12。")
    row.get_by_label("変更理由").fill("単位を修正")
    row.get_by_role("button", name="変更を保存").click()
    expect(ready.locator("b")).to_have_text("0")
    assert len(posts) == start + 1 and posts[-1]["version"] == 31
    # Simulate a completed recheck, then refresh the same revision and switch articles.
    bare = dict(count, id="3" * 64, code="BARE_NUMBER", text=draft["summary"], highlights=["12"])
    draft.update(state="READY", claims=DRAFT["claims"], flags=DRAFT["flags"], warnings=[bare])
    refresh.click()
    expect(ready.locator("b")).to_have_text("1")
    row.locator("summary").first.click()
    expect(panel).to_contain_text("確認済み 0 / 1件")
    expect(panel).to_contain_text("引用外の数値")
    ok.check()
    expect(approve).to_be_disabled()
    check.check()
    expect(approve).to_be_enabled()
    refresh.click()
    expect(ok).not_to_be_checked()
    expect(check).not_to_be_checked()
    expect(approve).to_be_disabled()
    draft.update(warnings=[bare, premise])
    rows.append(dict(draft, id=DRAFT["id"], title="別の架空記事"))
    refresh.click()
    expect(active).to_have_count(2)
    ok.first.check()
    active.last.locator("summary").first.click()
    expect(active.last).to_contain_text("確認済み 0 / 2件")
    row.locator("summary").first.click()
    expect(panel).to_contain_text("確認済み 1 / 2件")
    # One sentence, two AI findings and two separate machine concerns.
    focus = "月額12ドルで容量が10 GBなら、費用を抑えられる。"
    original = "Monthly fee: $15 for 10 MB."
    source = dict(tag="S007", fact=0, text=original)
    fact = dict(
        premise,
        id="4" * 64,
        sentence=0,
        code="FACT_SHORTAGE",
        text=focus,
        highlights=[focus],
        references=[source],
        verdict="不足",
        reason="料金の引用がない",
    )
    inference = dict(
        fact,
        id="5" * 64,
        code="PREMISE_SHORTAGE",
        verdict="前提不足",
        reason="比較の前提がない",
        references=[],
    )
    price = dict(
        fact,
        id="6" * 64,
        code="NUMBER_MISMATCH",
        highlights=["12ドル"],
        machine_reason="金額を確認",
        references=[dict(source, highlights=["$15"])],
    )
    unit = dict(
        price,
        id="7" * 64,
        verdict="一致",
        reason="容量の記述がある",
        machine_reason="容量の単位を確認",
        highlights=["10 GB"],
        citations=[dict(source, highlights=["10 MB"])],
        references=[],
    )
    claims = [
        dict(
            field="focus",
            text=focus,
            kind=kind,
            evidence=evidence,
            premise_ids=[],
            verdict=w["verdict"],
            reason=w["reason"],
        )
        for w, kind, evidence in [
            (unit, "fact", [0]),
            (fact, "fact", []),
            (inference, "inference", []),
        ]
    ]
    draft.update(
        version=33,
        focus=focus,
        facts=[original],
        claims=claims,
        warnings=[fact, inference, price, unit],
    )
    refresh.click()
    expect(row.locator("summary").first).to_contain_text("v33")
    row.locator("summary").first.click()
    expect(panel).to_contain_text("確認済み 0 / 4件")
    expect(panel).to_contain_text("照合AI・事実の根拠不足")
    expect(panel).to_contain_text("照合AI・考察の前提不足")
    expect(panel.get_by_text("機械検査・数値や単位の不一致")).to_have_count(2)
    expect(panel.get_by_text("引用なし", exact=True)).to_have_count(3)
    expect(panel.get_by_text("参考（引用外）", exact=True)).to_have_count(2)
    expect(panel.locator("mark")).to_have_text([focus, focus, "12ドル", "$15", "10 GB", "10 MB"])
    for i, w in enumerate(draft["warnings"]):
        card = panel.locator("fieldset").nth(i).locator("xpath=../..")
        expect(card).to_contain_text(f"照合AIの判定「{w['verdict']}」　{w['reason']}")
        if "machine_reason" in w:
            expect(card).to_contain_text("機械検査の指摘　" + w["machine_reason"])
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    ok.first.check()
    check.check()
    expect(panel).to_contain_text("確認済み 1 / 4件")
    expect(approve).to_be_disabled()
    for choice in ok.all()[1:]:
        choice.check()
    fix.last.check()
    expect(approve).to_be_disabled()
    ok.last.check()
    draft.update(version=34)
    with page.expect_response(lambda res: res.url.endswith("/decision")) as stale:
        approve.click()
    assert stale.value.status == 409 and draft["state"] == "READY"
    refresh.click()
    expect(row.locator("summary").first).to_contain_text("v34")
    row.locator("summary").first.click()
    expect(panel).to_contain_text("確認済み 0 / 4件")
    for choice in ok.all():
        choice.check()
    expect(approve).to_be_disabled()
    check.check()
    approve.click()
    expect(ready.locator("b")).to_have_text("1")
    assert len(posts) == start + 3
    assert posts[-1]["id"] == ID_B and posts[-1]["version"] == 34
    assert posts[-1]["confirmed"] and posts[-1]["confirmed_article_format"] == "six"


def verify_warning_poll(page, rows):
    cases = [
        ("1台の環境でrate10は1.2%。", "1", "1 in 10, 12.1 or 1.2%", ["1", "1"]),
        ("17件と7件。", "7件", "17, 7 and 70", ["7件", "7"]),
        ("2 Nodeを試行。", "2 Node", "two nodes or 2", ["2 Node", "two", "2"]),
        ("Orion 3を評価。", "Orion 3", "Orion 30 vs Orion 3", ["Orion 3", "Orion 3"]),
        ("月額$25.50。", "$25.50", "Monthly: $18.75.", ["$25.50", "$18.75"]),
        (
            "開始は2026年4月3日。",
            "2026年4月3日",
            "Starts 2026-04-05.",
            ["2026年4月3日", "2026-04-05"],
        ),
        ("容量は5〜8 GB。", "5〜8 GB", "Capacity: 3–8 GB", ["5〜8 GB", "3–8 GB"]),
        (
            "twoとtwosomeを比較。",
            "two",
            "2 12 2.5 two twosome atwo _two two_ 3two two3 two-device",
            ["two", "2", "two", "two"],
        ),
        ("容量は12 MB。", "12 MB", "12 MB or 12 GB", ["12 MB"]),
    ]
    warnings = []
    for i, (text, part, original, expected) in enumerate(cases):
        source = dict(
            tag=f"S{i + 1:03}", fact=i, text=original, highlights=list(dict.fromkeys(expected[1:]))
        )
        ref = i in (3, 6)
        warnings.append(
            dict(
                id=str(i + 1) * 64,
                code="NUMBER_MISMATCH",
                verdict="一致",
                machine_reason="数値と単位を確認",
                field="detail",
                sentence=i + 2,
                text=text,
                highlights=[part],
                reason="照合候補",
                citations=[] if ref else [source],
                references=[source] if ref else [],
            )
        )
    draft = dict(
        DRAFT | SIX,
        warnings=warnings,
        facts=[c[2] for c in cases],
        detail="".join(c[0] for c in cases),
        question=None,
    )
    until = "2027-02-09T06:30:00+09:00"
    retry = "2027-02-09T06:06:00+09:00"
    pending = dict(
        DRAFT,
        id=ID_A,
        state="HELD",
        release_hold=True,
        release_granted=True,
        title="別記事の修正案待ち",
        flags=[],
        claims=[],
        correction=dict(
            phase="PROPOSING",
            blocked_reason="IN_PROGRESS",
            retry_at=retry,
            edit_until=until,
            approval_until="2027-02-09T06:45:00+09:00",
            proposal_count=1,
            manual_count=0,
            proposal_set=dict(
                id="e" * 64,
                base_version=2,
                state="PROPOSING",
                items=[],
                error_code=None,
                retry_at=retry,
                expires_at=until,
            ),
        ),
    )
    rows[:] = [draft, pending]
    page.clock.install()
    page.goto(HOME)
    page.get_by_role("button", name="ログイン →").click()
    page.get_by_role("link", name="Confirm").click()
    page.get_by_role("button", name="運営画面へ").click()
    row = page.locator('details[name="active-draft"]:visible').first
    row.locator("summary").first.click()
    panel = row.get_by_role("region", name="警告の確認")
    expect(panel.locator("mark")).to_have_text([value for case in cases for value in case[3]])
    expect(panel).to_contain_text("Orion 30 vs Orion 3")
    for _, _, original, _ in cases:
        expect(panel).to_contain_text(original)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    check = row.get_by_role("checkbox")
    approve = row.get_by_role("button", name="記事を承認", exact=True)
    ok = panel.get_by_role("radio", name="問題なし")

    def poll(label):
        draft["last_reason"] = label
        with page.expect_response(HOME + "api/admin/desk"):
            page.clock.fast_forward(31000)
        expect(row).to_contain_text(label)

    check.check()
    for choice in ok.all():
        choice.check()
    expect(approve).to_be_enabled()
    poll("同一版の自動更新")
    expect(check).to_be_checked()
    expect(panel).to_contain_text(f"確認済み {len(cases)} / {len(cases)}件")
    expect(approve).to_be_enabled()
    warnings[0]["reason"] = "理由が変わった"
    poll("内容変更")
    expect(panel).to_contain_text(f"確認済み 0 / {len(cases)}件")
    expect(check).not_to_be_checked()
    expect(approve).to_be_disabled()
    for obj, key, value in [
        (warnings[0], "id", "f" * 64),
        (warnings[0], "machine_reason", "単位を確認"),
        (warnings[0], "verdict", "不足"),
        (warnings[-1]["citations"][0], "highlights", ["12 GB"]),
    ]:
        ok.first.check()
        check.check()
        obj[key] = value
        poll(key + "変更")
        expect(ok.first).not_to_be_checked()
        expect(check).not_to_be_checked()
        expect(approve).to_be_disabled()


def verify_withdrawal(page, rows, posts, dialogs):
    refresh = page.get_by_role("button", name="更新", exact=True)
    active = page.locator('details[name="active-draft"]:visible')
    published = _bucket_button(page, "掲載")
    start = len(posts)
    bad = dict(
        DRAFT, state="PUBLISHED", version=21, judge="pass", history=[dict(at="invalid", fields=[])]
    )
    waiting = dict(DRAFT | SIX, id=ID_A, state="APPROVED", version=24, edition=2)
    del waiting["facts"]
    expired = dict(
        DRAFT,
        id=ID_B,
        state="PUBLISHED",
        editable=False,
        facts=[],
        original_title="審査期限終了",
        discovery_source_ids=None,
        evidence_sources=None,
    )
    rows[:] = [bad, waiting, expired]
    refresh.click()
    expect(published.locator("b")).to_have_text("3")
    published.click()
    normal = active.filter(has_text="審査期限終了")
    normal.locator("summary").first.click()
    expect(normal.get_by_role("alert")).to_have_count(0)
    expect(normal.get_by_role("button", name="取り下げ")).to_be_visible()
    for remaining, target in [(2, waiting), (1, bad)]:
        damaged = active.filter(has_text=target["id"])
        damaged.locator("summary").first.click()
        expect(damaged.get_by_role("alert")).to_contain_text("取り下げのみ可能")
        expect(damaged.get_by_role("button")).to_have_count(1)
        hide = damaged.get_by_role("button", name="取り下げ")
        reason = damaged.get_by_label("判断の理由")
        expect(hide).to_be_disabled()
        reason.fill("　 ")
        expect(hide).to_be_disabled()
        reason.fill("  掲載を停止  ")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if target is waiting:
            hide.click()
            assert len(posts) == start and len(dialogs) == 1
            # Another change landed after the last GET. The stale request must
            # stop at 409 and a refreshed version must not inherit its reason.
            target["version"] += 1
            with page.expect_response(lambda res: res.url.endswith("/decision")) as stale:
                hide.click()
            assert stale.value.status == 409 and posts[-1]["version"] == 24
            expect(
                page.get_by_text("状態が変わりました。最新の情報に更新してから操作してください。")
            ).to_be_visible()
            refresh.click()
            expect(damaged.locator("summary").first).to_be_visible()
            expect(reason).to_have_value("")
            damaged.locator("summary").first.click()
            expect(hide).to_be_disabled()
            reason.fill("掲載を停止")
        expected = dict(
            id=target["id"],
            version=target["version"],
            action="hide",
            reason="掲載を停止",
            confirmed=False,
        )
        hide.click()
        expect(active).to_have_count(remaining)
        sent = posts[-1].copy()
        if target is bad:
            review = sent.pop("review")
            assert review["human"] == "unknown" and 0 <= review["seconds"] <= 7200
        assert sent == expected and target["state"] == "HIDDEN"
        assert target["id"] in dialogs[-1] and f"版 {expected['version']}" in dialogs[-1]

    # Duplicates count even when another version is hidden by the active tab.
    rows[:] = [
        dict(bad, state="PUBLISHED", id="not-an-id"),
        dict(bad, state="PUBLISHED", id="3" * 64, version=0),
        dict(bad, state="PUBLISHED", id="4" * 64, version=2**53),
        dict(bad, state="PUBLISHED", id="5" * 64),
        dict(DRAFT, state="APPROVED", id="5" * 64, version=22),
        dict(bad, state="PUBLISHED", id="6" * 64),
        dict(DRAFT, state="HIDDEN", id="6" * 64, version=23),
        dict(bad, state="APPROVED", id="7" * 64),
        dict(bad, state="APPROVED", id="8" * 64),
    ]
    del rows[-2]["id"]
    del rows[-1]["version"]
    refresh.click()
    expect(active).to_have_count(8)
    for row in active.all():
        row.locator("summary").first.click()
        expect(row.get_by_role("alert")).to_contain_text("操作を停止")
        expect(row.locator("button, input, textarea, select")).to_have_count(0)
    assert len(posts) == start + 3 and len(dialogs) == 4


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        for width in (320, 390, 1180):
            verify(browser, Path(sys.argv[1]).resolve(), width)
            print("six", width, "OK")
        browser.close()
