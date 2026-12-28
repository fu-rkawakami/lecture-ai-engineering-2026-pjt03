"""Offline Playwright display verification for Issue #39 3-section rendering.

Verifies the real Reader detail view (4 separate approved published articles) and
Operator review queue (4 separate pre-approval daily READY drafts) across
320px, 390px, and 1180px using synthetic API responses from `web/out`.

Checks:
- Detailed 3-section order & heading <-> body mapping
- "架空の例" appears exactly once, ONLY on the 活用のイメージ heading
- Short (0-field) and partial-omission (1-field & 2-field) hide all 3 sections
  while keeping summary visible
- Review-only canary strings never leak into the Reader screen
- Strict network guard (no undefined requests, zero API writes, zero non-GET after login)
"""

from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

HOME = "https://journal.example.test/"
AUTH = "https://login.example.test"
DAY = "2026-12-28"

# Review-only canary strings that must NEVER appear on the Reader screen.
REVIEW_ONLY_CANARIES = (
    "REVIEW_ONLY_CANARY_WHY",
    "REVIEW_ONLY_CANARY_TITLE",
    "REVIEW_ONLY_CANARY_FACT",
)

# 4 separate approved published articles for the Reader detail screen.
READER_ARTICLES: list[dict[str, object]] = [
    {
        "key": "pub-full",
        "entry_id": f"{1:064x}",
        "title": "架空の公開記事：全3節そろい",
        "summary": "公開版要約：HarborFlow が並列実行の試験提供を開始した。",
        "body": {
            "detail": "公開版詳細：実行上限は同時4件で、対象は検証用プロジェクトのみである。",
            "example": "公開版活用例：仮に大量の夜間ジョブを流す場合、4件上限への影響を事前に確認する。",
            "significance": "公開版注意点：試験提供のため運用中の本番処理に適用する前に仕様変更の余地がある。",
        },
        "explanation": "公開版解説：第3回の処理制御の観点で、並列度の上限設計を読み解ける。",
        "discussion": "公開版問い：同時4件の上限下で優先ジョブをどう並べるか。",
        "focus": "公開版着眼点：処理時間だけでなく失敗時の再試行枠も見る。",
        "expected_mode": "full",
        "hidden_values": (),
    },
    {
        "key": "pub-short",
        "entry_id": f"{2:064x}",
        "title": "架空の公開記事：短報0項目",
        "summary": "公開短報要約：SoraIndex が東京リージョン限定で一般提供を開始した。",
        "body": None,
        "explanation": "公開短報解説：提供地域の限定条件を踏まえて利用計画を立てる。",
        "discussion": "公開短報問い：東京以外のデータ保管要件とどう整合させるか。",
        "focus": "公開短報着眼点：地域限定とデータ越境制約を分けて確認する。",
        "expected_mode": "empty",
        "hidden_values": (),
    },
    {
        "key": "pub-partial-1",
        "entry_id": f"{3:064x}",
        "title": "架空の公開記事：部分欠落1項目残り",
        "summary": "公開部分1要約：MoriStudio が監査ログ出力を上位プラン限定で追加した。",
        "body": {
            "detail": "公開部分1詳細：出力形式は JSON Lines で保持期間は 90 日である。",
        },
        "explanation": "公開部分1解説：契約プランごとの監視要件を確認する。",
        "discussion": "公開部分1問い：90日を超える監査保管をどう補うか。",
        "focus": "公開部分1着眼点：プラン条件と保持期間を同時に見る。",
        "expected_mode": "empty",
        "hidden_values": ("公開部分1詳細：出力形式は JSON Lines で保持期間は 90 日である。",),
    },
    {
        "key": "pub-partial-2",
        "entry_id": f"{4:064x}",
        "title": "架空の公開記事：部分欠落2項目残り",
        "summary": "公開部分2要約：TideAPI v1 の 2027年6月廃止予告が公表された。",
        "body": {
            "detail": "公開部分2詳細：移行先は v2 で認証方式が変更される。",
            "example": "公開部分2活用例：仮に社内ツールが v1 に依存するなら移行工数を見積もる。",
        },
        "explanation": "公開部分2解説：廃止予定日からの逆算で移行計画を組む。",
        "discussion": "公開部分2問い：最初に切り替えるべき連携先はどこか。",
        "focus": "公開部分2着眼点：認証変更の影響範囲を棚卸しする。",
        "expected_mode": "empty",
        "hidden_values": (
            "公開部分2詳細：移行先は v2 で認証方式が変更される。",
            "公開部分2活用例：仮に社内ツールが v1 に依存するなら移行工数を見積もる。",
        ),
    },
]

# 4 separate pre-approval daily READY drafts for the Operator review queue.
REVIEW_DRAFTS: list[dict[str, object]] = [
    {
        "key": "draft-full",
        "id": f"{101:064x}",
        "title": "REVIEW_ONLY_CANARY_TITLE 審査原稿：全3節そろい",
        "summary": "審査版要約：NamiSeg が少数言語の文書検索で精度改善を報告した。",
        "detail": "審査版詳細：対象は 12 言語の評価セットで、既存手法と比較条件を揃えて測定した。",
        "example": "審査版活用例：仮に少数言語のFAQ検索へ試す場合、評価語彙の偏りを先に確かめる。",
        "significance": "審査版注意点：公開データ上の結果であり、社内文書の言い回しでは同等の差が出る保証はない。",
        "explanation": "審査版解説：第4回の評価条件の観点で、比較対象とデータ構成を確認できる。",
        "discussion": "審査版問い：自社データで比較するとき最初に固定する指標は何か。",
        "focus": "審査版着眼点：対象言語ごとの件数の偏りを見落とさない。",
        "why": "REVIEW_ONLY_CANARY_WHY 審査用選定理由（全3節）",
        "facts": ["REVIEW_ONLY_CANARY_FACT 審査用根拠（全3節）"],
        "expected_mode": "full",
        "hidden_values": (),
    },
    {
        "key": "draft-short",
        "id": f"{102:064x}",
        "title": "REVIEW_ONLY_CANARY_TITLE 審査原稿：短報0項目",
        "summary": "審査短報要約：KiriCache が長文入力でのみ推論速度向上を確認した。",
        "explanation": "審査短報解説：入力長による効果差を前提に適用対象を選ぶ。",
        "discussion": "審査短報問い：短文中心の画面に導入する判断は妥当か。",
        "focus": "審査短報着眼点：平均値でなく入力長別の分布を見る。",
        "why": "REVIEW_ONLY_CANARY_WHY 審査用選定理由（短報）",
        "facts": ["REVIEW_ONLY_CANARY_FACT 審査用根拠（短報）"],
        "expected_mode": "empty",
        "hidden_values": (),
    },
    {
        "key": "draft-partial-1",
        "id": f"{103:064x}",
        "title": "REVIEW_ONLY_CANARY_TITLE 審査原稿：部分欠落1項目残り",
        "summary": "審査部分1要約：MinatoCloud で試験提供モデルが公開された。",
        "example": "審査部分1活用例：仮に検証環境で試すなら課金単価の改定有無を確認する。",
        "explanation": "審査部分1解説：試験提供段階の制約を分けて確認する。",
        "discussion": "審査部分1問い：本番利用の判断を保留する基準は何か。",
        "focus": "審査部分1着眼点：試験提供と一般提供の保証差を区別する。",
        "why": "REVIEW_ONLY_CANARY_WHY 審査用選定理由（部分1）",
        "facts": ["REVIEW_ONLY_CANARY_FACT 審査用根拠（部分1）"],
        "expected_mode": "empty",
        "hidden_values": ("審査部分1活用例：仮に検証環境で試すなら課金単価の改定有無を確認する。",),
    },
    {
        "key": "draft-partial-2",
        "id": f"{104:064x}",
        "title": "REVIEW_ONLY_CANARY_TITLE 審査原稿：部分欠落2項目残り",
        "summary": "審査部分2要約：AobaRuntime 2.4 の 2027年9月末サポート終了予告が出た。",
        "example": "審査部分2活用例：仮に2.4系で稼働中のバッチがあるなら検証日程を確保する。",
        "significance": "審査部分2注意点：期限を過ぎるとセキュリティ修正の提供が止まる。",
        "explanation": "審査部分2解説：運用中の依存バージョン管理の重要性を読み解ける。",
        "discussion": "審査部分2問い：移行先バージョンの回帰確認をどこまで自動化するか。",
        "focus": "審査部分2着眼点：サポート終了日と互換性変更を分けて確認する。",
        "why": "REVIEW_ONLY_CANARY_WHY 審査用選定理由（部分2）",
        "facts": ["REVIEW_ONLY_CANARY_FACT 審査用根拠（部分2）"],
        "expected_mode": "empty",
        "hidden_values": (
            "審査部分2活用例：仮に2.4系で稼働中のバッチがあるなら検証日程を確保する。",
            "審査部分2注意点：期限を過ぎるとセキュリティ修正の提供が止まる。",
        ),
    },
]


def make_reader_cards() -> list[dict[str, object]]:
    return [
        dict(
            entry_id=a["entry_id"],
            entry_version=f"{i + 1:064x}",
            news_kind="product",
            title=a["title"],
            summary=a["summary"],
            primary=4,
            related=[],
            date=DAY,
            source_names=["架空公式"],
        )
        for i, a in enumerate(READER_ARTICLES)
    ]


def make_reader_detail(a: dict[str, object], idx: int) -> dict[str, object]:
    payload: dict[str, object] = dict(
        kind="article",
        article=dict(
            entry_id=a["entry_id"],
            entry_version=f"{idx + 1:064x}",
            news_kind="product",
            title=a["title"],
            summary=a["summary"],
            primary=4,
            related=[],
            date=DAY,
        ),
        commentary=dict(
            relation="関連",
            explanation=a["explanation"],
            focus=a["focus"],
            discussion=a["discussion"],
        ),
        sources=[dict(issuer="架空公式", url=HOME + f"src/{idx + 1}")],
        record_events=False,
    )
    if a["body"] is not None:
        payload["body"] = a["body"]
    return payload


def make_desk_articles() -> list[dict[str, object]]:
    items: list[dict[str, object]] = []
    for d in REVIEW_DRAFTS:
        row: dict[str, object] = dict(
            id=d["id"],
            version=1,
            date=DAY,
            state="READY",
            editable=True,
            release_granted=False,
            title=d["title"],
            summary=d["summary"],
            explanation=d["explanation"],
            focus=d["focus"],
            discussion=d["discussion"],
            primary=4,
            related=[],
            topic="K04",
            why=d["why"],
            strength="強",
            original_title="Synthetic Daily Draft",
            url=HOME,
            facts=d["facts"],
            source_version="v1",
            discovery_source_ids=["arxiv"],
            evidence_sources=[dict(display_name="架空公式", url=HOME + "draft-src", fact_indices=[0])],
            claims=[dict(kind="fact", text="主張", verdict="一致", reason="確認済み", evidence=[0])],
            flags=[],
            judge="pass",
            with_question=False,
        )
        for field in ("detail", "example", "significance"):
            if field in d:
                row[field] = d[field]
        items.append(row)
    return items


def run_for_width(browser, out: Path, width: int) -> None:
    cards = make_reader_cards()
    details_by_path = {
        f"/api/v1/news/{a['entry_id']}": make_reader_detail(a, i)
        for i, a in enumerate(READER_ARTICLES)
    }
    desk = dict(
        server_now=f"{DAY}T08:00:00+09:00",
        articles=make_desk_articles(),
        control=dict(
            enabled=True,
            revision=1,
            source="synthetic",
            until="2027-03-01T00:00:00+09:00",
            limit_micro_usd=1_000_000,
            live=True,
        ),
        sources=[],
        reviews=[],
        metrics=dict(
            views=0,
            answers=0,
            published=len(cards),
            last_monitor="OK",
            monitor_day=DAY,
            spent_micro_usd=0,
            budget_status="OK",
        ),
        insights=None,
    )
    allowed_gets = {
        "/owner.json",
        "/api/v1/session",
        "/api/v1/news",
        "/api/admin/pilot/status",
        "/api/admin/desk",
        "/api/admin/products/desk",
        *details_by_path.keys(),
    }

    page = browser.new_page(offline=True, viewport={"width": width, "height": 800})
    page.set_default_timeout(5000)
    errors: list[str] = []
    unexpected_requests: list[str] = []
    api_writes: list[str] = []
    post_login_non_gets: list[str] = []
    logged_in = False

    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

    def handle_route(r):
        req = r.request
        u = urlsplit(req.url)
        if req.url.startswith(AUTH + "/oauth2/authorize?") and req.method == "GET":
            q = parse_qs(u.query)
            back = HOME + "?" + urlencode(dict(state=q["state"][0], code="ok"))
            return r.fulfill(content_type="text/html", body=f'<a href="{back}">Confirm</a>')
        if req.url == AUTH + "/oauth2/token" and req.method == "POST":
            if logged_in:
                unexpected_requests.append(f"{req.method} {req.url}")
                return r.abort()
            return r.fulfill(
                headers={"Access-Control-Allow-Origin": HOME.rstrip("/")},
                json=dict(token_type="Bearer", access_token="synthetic", expires_in=900),
            )
        if not req.url.startswith(HOME):
            unexpected_requests.append(f"{req.method} {req.url}")
            return r.abort()

        path = u.path
        if logged_in and req.method != "GET":
            post_login_non_gets.append(f"{req.method} {path}")
        if path.startswith("/api/"):
            if req.method != "GET":
                api_writes.append(f"{req.method} {path}")
                unexpected_requests.append(f"{req.method} {req.url}")
                return r.abort()
            if path not in allowed_gets:
                unexpected_requests.append(f"{req.method} {req.url}")
                return r.abort()
            if req.headers.get("authorization") != "Bearer synthetic":
                unexpected_requests.append(f"missing auth {path}")
                return r.abort()
            if path == "/api/v1/session":
                return r.fulfill(json=dict(role="operator", private_features=False))
            if path == "/api/v1/news":
                return r.fulfill(
                    json=dict(
                        status="PUBLISHED",
                        total=len(cards),
                        issue_day=DAY,
                        today_count=len(cards),
                        updated_at=f"{DAY}T07:00:00+09:00",
                        items=cards,
                        next_cursor=None,
                    )
                )
            if path in details_by_path:
                return r.fulfill(json=details_by_path[path])
            if path == "/api/admin/pilot/status":
                return r.fulfill(json=dict(until=None))
            if path == "/api/admin/desk":
                return r.fulfill(json=desk)
            if path == "/api/admin/products/desk":
                return r.fulfill(json=dict(version=1, items=[]))

        if path == "/owner.json" and req.method == "GET":
            return r.fulfill(json=dict(login=AUTH, client="synthetic"))

        if req.method != "GET":
            unexpected_requests.append(f"{req.method} {req.url}")
            return r.abort()

        target = (out / (path.lstrip("/") or "index.html")).resolve()
        if target.is_relative_to(out) and target.is_file():
            return r.fulfill(path=target)

        unexpected_requests.append(f"{req.method} {req.url}")
        return r.abort()

    page.route("**/*", handle_route)
    page.goto(HOME)
    page.get_by_role("button", name="ログイン →").click()
    page.get_by_role("link", name="Confirm").click()
    expect(page.locator(".story-card")).to_have_count(len(READER_ARTICLES))
    logged_in = True

    # Check Reader list has no review-only canary strings before entering details
    list_text = page.locator("body").inner_text()
    for canary in REVIEW_ONLY_CANARIES:
        assert canary not in list_text, f"{width}px reader_list leaked canary: {canary}"

    # 1. Reader detail verification (4 separate approved published articles)
    for article in READER_ARTICLES:
        page.locator(f'article.story-card h2 a[id="link-{article["entry_id"]}"]').click()
        title_el = page.locator("#article-title")
        abstract_el = page.locator(".abstract")
        connection_el = page.locator(".connection > p")
        expect(title_el).to_be_visible()
        expect(title_el).to_have_text(article["title"])
        expect(abstract_el).to_be_visible()
        expect(abstract_el).to_have_text(article["summary"])
        # Wait for detail API payload (unique explanation) BEFORE checking 3-section absence & leaks
        expect(connection_el).to_be_visible()
        expect(connection_el).to_contain_text(article["explanation"])

        body_text = page.locator("body").inner_text()
        for canary in REVIEW_ONLY_CANARIES:
            assert canary not in body_text, f"{width}px {article['key']} leaked canary: {canary}"

        if article["expected_mode"] == "full":
            body = article["body"]
            sections = page.locator(".story-body section")
            expect(sections).to_have_count(3)
            expected_pairs = [
                ("詳しい内容", body["detail"], False),
                ("活用のイメージ架空の例", body["example"], True),
                ("注目する理由と注意点", body["significance"], False),
            ]
            for sec_idx, (sec_heading, sec_text, has_badge) in enumerate(expected_pairs):
                sec = sections.nth(sec_idx)
                h2 = sec.locator("h2")
                p = sec.locator("p")
                expect(h2).to_be_visible()
                expect(h2).to_have_text(sec_heading)
                expect(p).to_be_visible()
                expect(p).to_have_text(sec_text)
                if has_badge:
                    badge = h2.locator("span")
                    expect(badge).to_be_visible()
                    expect(badge).to_have_text("架空の例")
                else:
                    expect(h2.locator("span")).to_have_count(0)
            expect(page.get_by_text("架空の例", exact=True)).to_have_count(1)
            expect(abstract_el).not_to_contain_text("架空の例")
            expect(page.get_by_role("heading", name="講義とのつながり")).to_be_visible()
            toggle = page.locator(".practice > summary")
            expect(toggle).to_contain_text("理解度チェック")
            toggle.click()
            expect(page.get_by_role("heading", name="自分の言葉で考える")).to_be_visible()
            reflection_summary = page.locator(".reflection details summary")
            expect(reflection_summary).to_be_visible()
            expect(reflection_summary).to_have_text("着眼点を見る")
        else:
            expect(page.locator(".story-body")).to_have_count(0)
            for heading in ("詳しい内容", "活用のイメージ", "注目する理由と注意点", "架空の例"):
                expect(page.get_by_text(heading, exact=False)).to_have_count(0)
            for hidden_val in article["hidden_values"]:
                assert hidden_val not in body_text, (
                    f"{width}px {article['key']} rendered partial field: {hidden_val}"
                )

        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            f"Reader horizontal overflow at {width}px on {article['key']}"
        )
        page.get_by_role("button", name="一覧に戻る").first.click()
        expect(page.locator(".story-card")).to_have_count(len(READER_ARTICLES))

    # 2. Operator review queue verification (4 separate pre-approval daily READY drafts)
    page.get_by_role("button", name="運営画面へ").click()
    draft_rows = page.locator('details[name="active-draft"]:visible')
    expect(draft_rows).to_have_count(len(REVIEW_DRAFTS))

    for slot_idx, draft in enumerate(REVIEW_DRAFTS):
        row = page.locator(f'div[data-slot="{slot_idx}"]:not([hidden]) > details[name="active-draft"]')
        row.locator("summary").first.click()
        expect(row).to_have_attribute("open", "")
        copy = row.get_by_role("heading", name="要約", exact=True).locator("..")
        headings = copy.get_by_role("heading", level=3)
        paragraphs = copy.locator("p")

        if draft["expected_mode"] == "full":
            expected_headings = [
                "要約",
                "詳しい内容",
                "活用のイメージ架空の例",
                "注目する理由と注意点",
                "解説",
                "議論の問い",
                "着眼点",
            ]
            expected_paragraphs = [
                draft["summary"],
                draft["detail"],
                draft["example"],
                draft["significance"],
                draft["explanation"],
                draft["discussion"],
                draft["focus"],
            ]
            expect(headings).to_have_text(expected_headings)
            expect(paragraphs).to_have_text(expected_paragraphs)
            for i in range(len(expected_headings)):
                expect(headings.nth(i)).to_be_visible()
                expect(paragraphs.nth(i)).to_be_visible()
            badge = copy.locator("h3 span")
            expect(badge).to_have_count(1)
            expect(badge).to_be_visible()
            expect(badge).to_have_text("架空の例")
            expect(copy.get_by_text("架空の例", exact=True)).to_have_count(1)
        else:
            expected_headings = ["要約", "解説", "議論の問い", "着眼点"]
            expected_paragraphs = [
                draft["summary"],
                draft["explanation"],
                draft["discussion"],
                draft["focus"],
            ]
            expect(headings).to_have_text(expected_headings)
            expect(paragraphs).to_have_text(expected_paragraphs)
            for i in range(len(expected_headings)):
                expect(headings.nth(i)).to_be_visible()
                expect(paragraphs.nth(i)).to_be_visible()
            expect(copy.get_by_text("架空の例", exact=False)).to_have_count(0)
            copy_text = copy.inner_text()
            for hidden_val in draft["hidden_values"]:
                assert hidden_val not in copy_text, (
                    f"{width}px {draft['key']} rendered partial field: {hidden_val}"
                )

        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            f"Review horizontal overflow at {width}px on {draft['key']}"
        )

    # 3. Return from Operator review back to Reader list & detail and confirm zero canary leakage
    page.get_by_role("button", name="← 記事一覧へ").click()
    expect(page.locator(".story-card")).to_have_count(len(READER_ARTICLES))
    returned_list_text = page.locator("body").inner_text()
    for canary in REVIEW_ONLY_CANARIES:
        assert canary not in returned_list_text, (
            f"{width}px reader_list after review leaked canary: {canary}"
        )
    first_article = READER_ARTICLES[0]
    page.locator(f'article.story-card h2 a[id="link-{first_article["entry_id"]}"]').click()
    returned_connection = page.locator(".connection > p")
    expect(returned_connection).to_be_visible()
    expect(returned_connection).to_contain_text(first_article["explanation"])
    returned_detail_text = page.locator("body").inner_text()
    for canary in REVIEW_ONLY_CANARIES:
        assert canary not in returned_detail_text, (
            f"{width}px reader_detail after review leaked canary: {canary}"
        )

    page.close()
    assert not errors, f"{width}px page errors: {errors}"
    assert not unexpected_requests, f"{width}px unexpected requests: {unexpected_requests}"
    assert not api_writes, f"{width}px api writes: {api_writes}"
    assert not post_login_non_gets, f"{width}px post-login non-GETs: {post_login_non_gets}"


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python web/tests/verify_sections_39.py <web/out>", file=sys.stderr)
        return 2
    out = Path(sys.argv[1]).resolve()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        for width in (320, 390, 1180):
            run_for_width(browser, out, width)
            print("sections39", width, "OK")
        browser.close()
    print("SECTIONS39_ALL_OK reader=4 review=4 widths=320,390,1180 PAGE_ERRORS=0 NETWORK_FAILURES=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
