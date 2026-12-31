"""Offline regression checks for Issue #40 manual re-approval and stale 409 conflict.

Verifies existing FE behavior without adding or assuming client-side button locks:
1. Same article ID transitions APPROVED(version=2, edition=1) -> READY(version=3, edition=2)
   -> re-approved APPROVED(version=5/4, edition=2) in shared_daily manual review:
   - `version` (Store.commit revision) increments on every successful decision (approve/hide)
   - `edition` (`原稿 vN` display) tracks editorial revision count separately
   - Updates badge counts, version labels, previous diff, and history while hiding unapproved
     v2 from the Reader screen.
2. Stale decision POSTs return the real contract `409 {"code": "CHECK_REQUIRED"}`:
   - Shows the conflict error notice (never shows false success notice)
   - Performs zero automatic retries
   - Leaves bucket counts unchanged and does not auto-switch buckets on refresh
   - Resets old inputs (checkbox/reason) after manual refresh reloads a newer `version`
     even when `edition` (`原稿 v2`) stays unchanged.
"""

from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

HOME = "https://journal.example.test/"
AUTH = "https://login.example.test"
DAY = "2026-12-19"
NEXT_DAY = "2026-12-20"

ID_A = "1" * 64
ID_B = "2" * 64
CANARY_V2_A = "UNAPPROVED_V2_CANARY_ALPHA"
CANARY_V2_B = "UNAPPROVED_V2_CANARY_BETA"

EXP_A_V1 = "旧版A解説：第4回の評価基準に沿って判定指標を先に決めます。【旧A解説末尾】"
EXP_A_V2 = (
    f"新版A解説（{CANARY_V2_A}）：比較する指標と除外条件を明記してから差を解釈します。"
    "【新A解説末尾】"
)
EXP_B_V1 = "旧版B解説：第5回の検索拡張では絞り込み条件の前提を確認します。【旧B解説末尾】"
EXP_B_V2 = (
    f"新版B解説（{CANARY_V2_B}）：出典の仕様と仮定を区別して適合率と再現率を読みます。"
    "【新B解説末尾】"
)

BUCKET_TONES = {
    "確認待ち": "ready",
    "要修正": "held",
    "掲載": "published",
    "非掲載": "history",
    "すべて": "all",
}


def _bucket_button(page, label: str):
    return page.get_by_role("group", name="原稿の状態").locator(
        f'button[data-tone="{BUCKET_TONES[label]}"]'
    )


def _bucket_counts(page) -> dict[str, int]:
    return {
        label: int(_bucket_button(page, label).locator("b").inner_text().strip())
        for label in BUCKET_TONES
    }


def _make_draft(
    draft_id: str,
    title: str,
    version: int,
    state: str,
    explanation: str,
    *,
    edition: int | None = None,
    previous: dict[str, str] | None = None,
    history: list[dict[str, object]] | None = None,
    flags: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    shown_edition = version if edition is None else edition
    row: dict[str, object] = dict(
        id=draft_id,
        version=version,
        edition=shown_edition,
        date=NEXT_DAY,
        state=state,
        editable=False,
        returnable=False,
        release_granted=True,
        title=title,
        summary="架空のニュース要約：再承認と版不一致の回帰検証用。",
        detail="架空の詳細：対象件数100件と除外ルール3種類を固定しました。",
        example="架空の活用例：仮に社内FAQ検索へ適用する場合は母数の偏りを先に確認します。",
        significance="架空の注意点：試験環境での確認値です。",
        explanation=explanation,
        focus="比較条件と母数・期間を分けて確認します。",
        discussion="仮定と出典仕様が混ざりやすい箇所はどこでしょうか。",
        primary=5,
        related=[4],
        topic="K05",
        why="架空の選定理由",
        strength="強",
        original_title=f"Synthetic Announcement v{shown_edition}",
        source="架空公式ブログ",
        source_kind="official",
        source_date=DAY,
        url=HOME + "source/" + draft_id[:8],
        facts=["出典に記載された事実1（架空）。"],
        source_version=f"src-v{shown_edition}",
        discovery_source_ids=["web_search.ja"],
        evidence_sources=[
            dict(
                display_name="架空公式ブログ",
                url=HOME + "source/" + draft_id[:8],
                fact_indices=[0],
            )
        ],
        claims=[
            dict(
                field="explanation",
                kind="fact",
                text="出典の仕様と仮定を区別する。",
                verdict="一致",
                reason="架空照合で確認済み",
                evidence=[0],
                premise_ids=[],
            )
        ],
        flags=flags if flags is not None else [],
        judge="pass",
        with_question=False,
    )
    if previous is not None:
        row["previous"] = previous
    if history is not None:
        row["history"] = history
    return row


def _make_desk(articles: list[dict[str, object]]) -> dict[str, object]:
    return dict(
        server_now=f"{DAY}T18:03:00+09:00",
        manual_now=f"{DAY}T18:03:00+09:00",
        manual_day=DAY,
        shared_daily=True,
        private_features=True,
        control=None,
        settings_snapshot=dict(
            until="2027-01-10T23:59:59+09:00",
            limit_micro_usd=3_500_000,
            enabled=True,
            live=True,
        ),
        articles=articles,
        sources=[],
        reviews=[],
        metrics=dict(
            views=0,
            answers=0,
            published=0,
            last_monitor="OK",
            monitor_day=DAY,
            spent_micro_usd=0,
            budget_status=None,
        ),
        insights=None,
    )


def check_shared_daily_reapproval_40(browser, out: Path, width: int) -> None:
    history_v2 = [
        dict(
            version=1,
            edition=1,
            action="approve",
            seconds=18,
            human="correct",
            fields=[],
            at=f"{DAY}T12:00:00+09:00",
        )
    ]
    state: dict[str, object] = dict(
        articles=[
            _make_draft(ID_A, "再承認テストA（旧版）", 2, "APPROVED", EXP_A_V1, edition=1),
            _make_draft(ID_B, "再承認テストB（旧版）", 2, "APPROVED", EXP_B_V1, edition=1),
        ],
        decision_posts=[],
    )
    errors: list[str] = []
    unexpected: list[str] = []
    confirmations: list[str] = []

    page = browser.new_page(offline=True, viewport={"width": width, "height": 844})
    page.set_default_timeout(6000)
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    page.on("dialog", lambda d: (confirmations.append(d.message), d.accept()))

    def handle_route(r):
        req = r.request
        u = urlsplit(req.url)
        if req.url.startswith(AUTH + "/oauth2/authorize?") and req.method == "GET":
            q = parse_qs(u.query)
            back = HOME + "?" + urlencode(dict(state=q["state"][0], code="ok"))
            return r.fulfill(content_type="text/html", body=f'<a href="{back}">Confirm</a>')
        if req.url == AUTH + "/oauth2/token" and req.method == "POST":
            return r.fulfill(
                headers={"Access-Control-Allow-Origin": HOME.rstrip("/")},
                json=dict(token_type="Bearer", access_token="synthetic", expires_in=900),
            )
        if not req.url.startswith(HOME):
            unexpected.append(f"{req.method} {req.url}")
            return r.abort()

        path = u.path
        if path == "/owner.json" and req.method == "GET":
            return r.fulfill(json=dict(login=AUTH, client="synthetic"))
        if path == "/api/v1/session" and req.method == "GET":
            return r.fulfill(
                json=dict(
                    role="operator",
                    manual_day=DAY,
                    shared_daily=True,
                    private_features=True,
                )
            )
        if path == "/api/admin/desk" and req.method == "GET":
            return r.fulfill(json=_make_desk(deepcopy(state["articles"])))
        if path == "/api/admin/decision" and req.method == "POST":
            body = req.post_data_json
            state["decision_posts"].append(body)
            target = next((a for a in state["articles"] if a["id"] == body["id"]), None)
            if target is None or target["version"] != body["version"]:
                # Match backend api.handle(): Hold/Conflict maps to 409 CHECK_REQUIRED.
                return r.fulfill(status=409, json=dict(code="CHECK_REQUIRED"))
            if body["action"] in ("approve", "approve_both"):
                assert body["confirmed"] is True and body["confirmed_article_format"] == "legacy"
                # Real backend Store.commit increments revision (`version`) on every
                # successful decision, while `edition` stays revision-count based.
                target["state"] = "APPROVED"
                target["version"] += 1
                return r.fulfill(json=dict(ok=True))
            if body["action"] == "hide":
                target["state"] = "HIDDEN"
                target["version"] += 1
                return r.fulfill(json=dict(ok=True))
            return r.fulfill(status=400, json=dict(code="INVALID_INPUT"))
        if path == "/api/v1/news" and req.method == "GET":
            return r.fulfill(
                json=dict(
                    status="PENDING",
                    total=0,
                    issue_day=DAY,
                    today_count=0,
                    updated_at=None,
                    items=[],
                    next_cursor=None,
                )
            )
        if path.startswith("/api/v1/news/") and req.method == "GET":
            # Match contracts/openapi.yaml responses.Unavailable (404 UNAVAILABLE).
            return r.fulfill(status=404, json=dict(code="UNAVAILABLE"))
        if path.startswith("/api/"):
            unexpected.append(f"{req.method} {path}")
            return r.abort()

        target = (out / (path.lstrip("/") or "index.html")).resolve()
        if target.is_relative_to(out) and target.is_file():
            return r.fulfill(path=target)
        unexpected.append(f"{req.method} {req.url}")
        return r.abort()

    page.route("**/*", handle_route)
    page.goto(HOME)
    page.get_by_role("button", name="ログイン →").click()
    page.get_by_role("link", name="Confirm").click()
    expect(page.get_by_text("掲載中の記事はありません")).to_be_visible()

    # Phase 1: APPROVED v1 visible under 掲載 bucket.
    page.get_by_role("button", name="運営画面へ").click()
    expect(page.get_by_text(f"手動運転　仮想日 {DAY} 18:03", exact=False)).to_be_visible()
    assert _bucket_counts(page) == {
        "確認待ち": 0,
        "要修正": 0,
        "掲載": 2,
        "非掲載": 0,
        "すべて": 2,
    }
    _bucket_button(page, "掲載").click()
    rows = page.locator('details[name="active-draft"]:visible')
    expect(rows).to_have_count(2)
    row_a = rows.nth(0)
    row_a.locator("summary").first.click()
    expect(row_a).to_contain_text("掲載待ち")
    expect(row_a).to_contain_text("原稿 v1")
    expect(row_a).to_contain_text("【旧A解説末尾】")
    expect(row_a.get_by_role("button", name="記事を承認")).to_have_count(0)

    # Server moves both IDs from APPROVED(version=2, edition=1) to READY(version=3, edition=2).
    state["articles"] = [
        _make_draft(
            ID_A,
            "再承認テストA（新版）",
            3,
            "READY",
            EXP_A_V2,
            edition=2,
            previous=dict(explanation=EXP_A_V1),
            history=history_v2,
            flags=[dict(claim=1, code="comparison")],
        ),
        _make_draft(
            ID_B,
            "再承認テストB（新版）",
            3,
            "READY",
            EXP_B_V2,
            edition=2,
            previous=dict(explanation=EXP_B_V1),
            history=history_v2,
        ),
    ]

    # Stale hide on APPROVED(version=2, edition=1) -> real contract 409 CHECK_REQUIRED.
    before_posts = len(state["decision_posts"])
    row_a.get_by_label("判断の理由").fill("旧版取り下げ試行")
    row_a.get_by_role("button", name="取り下げ").click()
    expect(
        page.get_by_text("状態が変わりました。最新の情報に更新してから操作してください。")
    ).to_be_visible()
    expect(page.get_by_text("更新しました。")).to_have_count(0)
    page.wait_for_timeout(300)
    expect(page.get_by_text("更新しました。")).to_have_count(0)
    assert len(state["decision_posts"]) == before_posts + 1
    assert {
        k: state["decision_posts"][-1][k]
        for k in ("id", "version", "action", "reason", "confirmed")
    } == dict(id=ID_A, version=2, action="hide", reason="旧版取り下げ試行", confirmed=False)
    assert _bucket_counts(page) == {
        "確認待ち": 0,
        "要修正": 0,
        "掲載": 2,
        "非掲載": 0,
        "すべて": 2,
    }

    # Manual refresh updates badge counts without auto-switching away from 掲載.
    page.get_by_role("button", name="更新", exact=True).click()
    expect(_bucket_button(page, "確認待ち").locator("b")).to_have_text("2")
    assert _bucket_counts(page) == {
        "確認待ち": 2,
        "要修正": 0,
        "掲載": 0,
        "非掲載": 0,
        "すべて": 2,
    }
    assert _bucket_button(page, "掲載").get_attribute("aria-pressed") == "true"

    # Switch to 確認待ち and verify v2 label, diff, and prior approval history.
    _bucket_button(page, "確認待ち").click()
    expect(rows).to_have_count(2)
    row_a = rows.nth(0)
    row_a.locator("summary").first.click()
    expect(row_a).to_contain_text("確認待ち")
    expect(row_a).to_contain_text("原稿 v2")
    expect(row_a).to_contain_text("【新A解説末尾】")
    diff_summary = row_a.locator("summary", has_text="改稿前の原稿と比較")
    diff_summary.click()
    diff_details = diff_summary.locator("xpath=..")
    expect(diff_details).to_have_attribute("open", "")
    expect(diff_details).to_contain_text("【旧A解説末尾】")
    hist_summary = row_a.locator("summary", has_text="判断の履歴")
    hist_summary.click()
    hist_details = hist_summary.locator("xpath=..")
    expect(hist_details).to_have_attribute("open", "")
    expect(hist_details).to_contain_text("v1")
    expect(hist_details).to_contain_text("承認")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    # Phase 2: Same-edition version-only bump (3 -> 4, edition stays 2 / 原稿 v2)
    # -> 409 CHECK_REQUIRED, no auto-retry, inputs reset on manual refresh.
    row_a.get_by_role("checkbox").check()
    row_a.get_by_label("判断の理由").fill("旧versionへの承認メモ")

    # Server updates ID_A to READY(version=4, edition=2) while keeping displayed edition=2.
    state["articles"][0] = _make_draft(
        ID_A,
        "再承認テストA（新版）",
        4,
        "READY",
        EXP_A_V2,
        edition=2,
        previous=dict(explanation=EXP_A_V1),
        history=history_v2,
        flags=[dict(claim=1, code="comparison")],
    )
    before_posts = len(state["decision_posts"])
    row_a.get_by_role("button", name="記事を承認").click()
    expect(
        page.get_by_text("状態が変わりました。最新の情報に更新してから操作してください。")
    ).to_be_visible()
    expect(page.get_by_text("更新しました。")).to_have_count(0)
    page.wait_for_timeout(300)
    expect(page.get_by_text("更新しました。")).to_have_count(0)
    assert len(state["decision_posts"]) == before_posts + 1
    assert {
        k: state["decision_posts"][-1][k]
        for k in ("id", "version", "action", "reason", "confirmed")
    } == dict(id=ID_A, version=3, action="approve", reason="旧versionへの承認メモ", confirmed=True)
    assert _bucket_counts(page) == {
        "確認待ち": 2,
        "要修正": 0,
        "掲載": 0,
        "非掲載": 0,
        "すべて": 2,
    }

    # Manual refresh remounts daily:<id>:4 and clears old checkbox and reason inputs,
    # even though displayed edition (`原稿 v2`) did not change.
    with page.expect_response(
        lambda res: urlsplit(res.url).path == "/api/admin/desk" and res.status == 200
    ):
        page.get_by_role("button", name="更新", exact=True).click()
    row_a = rows.nth(0)
    expect(row_a).not_to_have_attribute("open", "")
    row_a.locator("summary").first.click()
    expect(row_a).to_have_attribute("open", "")
    expect(row_a).to_contain_text("原稿 v2")
    expect(row_a).to_contain_text("【新A解説末尾】")
    expect(row_a.get_by_role("checkbox")).not_to_be_checked()
    expect(row_a.get_by_label("判断の理由")).to_have_value("")
    expect(row_a.get_by_role("button", name="記事を承認")).to_be_disabled()

    # Unapproved v2 must not appear in Reader screen.
    page.get_by_role("button", name="← 記事一覧へ").click()
    expect(page.get_by_text("掲載中の記事はありません")).to_be_visible()
    body_text = page.locator("body").inner_text()
    assert CANARY_V2_A not in body_text and CANARY_V2_B not in body_text

    # Phase 3: Re-approve both drafts (version increments, edition stays 2).
    page.get_by_role("button", name="運営画面へ").click()
    expect(rows).to_have_count(2)
    row_a = rows.nth(0)
    row_a.locator("summary").first.click()
    row_a.get_by_role("checkbox").check()
    row_a.get_by_label("判断の理由").fill("新版v2を確認して再承認")
    row_a.get_by_role("button", name="記事を承認").click()
    expect(page.get_by_text("更新しました。")).to_be_visible()
    assert {
        k: state["decision_posts"][-1][k]
        for k in ("id", "version", "action", "reason", "confirmed")
    } == dict(id=ID_A, version=4, action="approve", reason="新版v2を確認して再承認", confirmed=True)
    assert state["articles"][0]["version"] == 5 and state["articles"][0]["edition"] == 2
    assert _bucket_counts(page) == {
        "確認待ち": 1,
        "要修正": 0,
        "掲載": 1,
        "非掲載": 0,
        "すべて": 2,
    }
    expect(rows.nth(0)).to_have_attribute("open", "")
    expect(rows.nth(0)).to_contain_text("再承認テストB（新版）")

    expect(rows.nth(0).get_by_role("button", name="記事を承認")).to_be_disabled()
    rows.nth(0).get_by_role("checkbox", name="議論の問いを確認しました").check()
    rows.nth(0).get_by_role("button", name="記事を承認").click()
    expect(page.get_by_text("確認待ちの原稿はありません")).to_be_visible()
    expect(page.get_by_role("button", name="掲載の2件を見る")).to_be_visible()
    assert {
        k: state["decision_posts"][-1][k]
        for k in ("id", "version", "action", "reason", "confirmed")
    } == dict(id=ID_B, version=3, action="approve", reason="", confirmed=True)
    assert state["articles"][1]["version"] == 4 and state["articles"][1]["edition"] == 2
    assert _bucket_counts(page) == {
        "確認待ち": 0,
        "要修正": 0,
        "掲載": 2,
        "非掲載": 0,
        "すべて": 2,
    }
    _bucket_button(page, "掲載").click()
    expect(rows).to_have_count(2)
    expect(rows.nth(0)).to_contain_text("掲載待ち")
    expect(rows.nth(0)).to_contain_text("原稿 v2")
    expect(rows.nth(1)).to_contain_text("掲載待ち")
    expect(rows.nth(1)).to_contain_text("原稿 v2")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    page.close()
    assert not errors, f"{width}px page errors: {errors}"
    assert not unexpected, f"{width}px unexpected requests: {unexpected}"
    assert len(state["decision_posts"]) == 4, (
        f"{width}px unexpected retries: {state['decision_posts']}"
    )
    assert len(confirmations) == 4, f"{width}px unexpected confirmations: {confirmations}"


def main() -> int:
    if len(sys.argv) != 2:
        print(
            "Usage: python web/tests/shared_daily_reapproval_checks.py <web/out>", file=sys.stderr
        )
        return 2
    out = Path(sys.argv[1]).resolve()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        for width in (320, 390, 1180):
            check_shared_daily_reapproval_40(browser, out, width)
            print("reapproval40", width, "OK")
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
