"""Offline smoke test of the operations export with synthetic Cognito and API responses."""

import re
import sys
from pathlib import Path
from time import time
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

HOME = "https://journal.example.test/"
AUTH = "https://login.example.test"
CLOUD_PAGE = "https://docs.cloud.google.com/gemini-enterprise-agent-platform/release-notes"
CLOUD_ATOM = (
    "https://docs.cloud.google.com/feeds/gemini-enterprise-agent-platform-release-notes.xml"
)
LICENSE = "https://creativecommons.org/licenses/by/4.0/"


def check_attribution(container, source):
    license_link = container.get_by_role("link", name="CC BY 4.0")
    if source == CLOUD_PAGE:
        expect(container).to_contain_text(
            "Google Cloud「Gemini platform release notes」を日本語で要約・編集"
        )
        expect(license_link).to_have_attribute("href", LICENSE)
        expect(license_link).to_have_attribute("rel", "noopener noreferrer")
    else:
        expect(license_link).to_have_count(0)


STORY = dict(
    detail="写真と文章の組み合わせを分類しました。",
    example="仮に、写真から荷物の状態を確認するとします。",
    significance="写真に写っていない箇所の扱いも決めておきます。",
)
DRAFT = dict(
    id="a" * 64,
    version=3,
    date="2027-02-09",
    state="READY",
    editable=True,
    title="架空の検証記事",
    summary="要約",
    explanation="解説",
    focus="着眼点",
    discussion="問い",
    primary=4,
    related=[5],
    topic="K04",
    why="理由",
    strength="強",
    original_title="Test",
    url=HOME,
    facts=["A test."],
    source_version="v1",
    discovery_source_ids=["arxiv", "web_search.ja"],
    evidence_sources=[dict(display_name="公式リリース", url=HOME + "release", fact_indices=[0])],
    claims=[dict(kind="fact", text="主張", verdict="一致", reason="出典で確認", evidence=[0])],
    flags=[dict(claim=1, code="actor")],
    with_question=False,
)
DESK = dict(
    server_now="2027-02-09T08:00:00+09:00",
    articles=[dict(DRAFT, judge="pass")],
    insights=dict(
        visible_total=14,
        days=[
            dict(
                day=f"2027-02-{i + 3:02d}",
                state="WAITING" if i == 6 else "DONE",
                awaiting_primary=i == 6,
                updated_at=f"2027-02-{i + 3:02d}T07:16:00+09:00",
                pipeline=dict(
                    excluded=2,
                    selection_hold=1,
                    deferred=1,
                    generation_hold=0,
                    judge_hold=1,
                    validation_hold=1,
                    check_error=1,
                    passed=1,
                    repaired=2,
                    repaired_passed=1,
                    previous=0,
                )
                if i == 5
                else None,
                search_counts={"ja": dict(reported=9, completed=8, requested=8, cap=10)}
                if i == 6
                else None,
                check_error_summary="照合の出力上限 1件" if i == 5 else None,
                validation_summary="日付の用途 1件" if i == 5 else None,
                discovery_stops={"利用許可・資料の確認待ち": 38, "鮮度切れ": 1} if i == 5 else None,
                discovery=dict(merged=41, fresh=3, evidence=2, drafted=2) if i == 5 else None,
                durability_dated_count=1 if i == 5 else 0 if i == 4 else None,
                route_outcomes=dict(
                    durability=dict(status="DONE", count=222, reason=""),
                    hf_hub=dict(status="DONE", count=3, reason=""),
                    web_search=dict(status="EMPTY", count=0, reason=""),
                )
                if i == 5
                else dict(
                    durability=dict(status="DONE", count=222, reason=""),
                )
                if i == 4
                else dict(
                    hf_hub=dict(status="PARTIAL", count=2, reason="TEMPORARY_FAILURE"),
                    web_search=dict(status="EMPTY", count=0, reason=""),
                )
                if i == 6
                else None,
                source_outcomes=[
                    dict(
                        source_id="arxiv",
                        display_name="arXiv",
                        status="DONE",
                        count=5,
                        unit="PAPER",
                        reached=2,
                        dated_count=5,
                        reason_code=None,
                    ),
                    dict(
                        source_id="hf_hub",
                        display_name="Hugging Face Hub",
                        status="PARTIAL",
                        count=2,
                        unit="MODEL",
                        reached=1,
                        dated_count=None,
                        reason_code="TEMPORARY_FAILURE",
                    ),
                    dict(
                        source_id="web_search.ja",
                        display_name="Web検索（日本語）",
                        status="EMPTY",
                        count=0,
                        unit="SEARCH_RESULT",
                        reached=0,
                        dated_count=None,
                        reason_code=None,
                    ),
                    dict(
                        source_id="web_search.en",
                        display_name="Web検索（英語）",
                        status="FAILED",
                        count=None,
                        unit="SEARCH_RESULT",
                        reached=None,
                        dated_count=None,
                        reason_code="TIMEOUT",
                    ),
                    dict(
                        source_id="gcp_all",
                        display_name="Google Cloud 全製品",
                        status="HELD",
                        count=None,
                        unit="UPDATE",
                        reached=None,
                        dated_count=None,
                        reason_code=None,
                    ),
                    dict(
                        source_id="cf",
                        display_name="Cloudflare",
                        status="PENDING",
                        count=None,
                        unit="UPDATE",
                        reached=None,
                        dated_count=None,
                        reason_code=None,
                    ),
                    dict(
                        source_id="k8s",
                        display_name="Kubernetes",
                        status="NOT_RUN",
                        count=None,
                        unit="UPDATE",
                        reached=None,
                        dated_count=None,
                        reason_code=None,
                    ),
                    dict(
                        source_id="dc",
                        display_name="The Durability Curve",
                        status="UNRECORDED",
                        count=None,
                        unit="UPDATE",
                        reached=None,
                        dated_count=None,
                        reason_code=None,
                    ),
                ]
                if i == 6
                else None,
                monitor="OK",
                received=12 + i,
                eligible=8,
                related=4,
                drafts=3,
                approved=2,
                pending=1 if i == 6 else 0,
                reviewed=0 if i == 6 else 2,
                reviewed_edited=0 if i == 6 else 1,
                approved_at_cutoff=2,
                publishable_at_release=2,
                publication_limit=3,
                publication_integrity="OK",
                published=2,
                visible=2,
                features=0,
                edited=1,
                held=1,
                questions=2,
                approved_questions=1,
                seconds=93,
                cost=None if i == 6 else 95000,
            )
            for i in range(7)
        ],
        quality=dict(
            paired=dict(count=0, fixed=0, introduced=0, persistent=0),
            tp=3,
            fn=1,
            fp=2,
            tn=4,
            seconds=651,
            measured=7,
            edits=3,
            field_counts=dict(title=2, summary=1),
            before=dict(tp=3, fn=1, fp=2, tn=4),
            after=dict(tp=0, fn=0, fp=0, tn=0),
            profiles={"fixture": dict(tp=3, fn=1, fp=2, tn=4)},
        ),
    ),
    product_holds=[
        dict(
            day="2026-12-17",
            title="製品例",
            state="HELD",
            reason="PREMISE_REQUIRED",
            premise_summary="解説（考察を裏付ける事実が不足）",
            check_origin="judge",
        ),
    ],
    reviews=[
        dict(
            day="2026-12-17",
            title="照合例",
            state="HELD",
            reason="EVIDENCE_REQUIRED",
            check_origin="judge",
        ),
        dict(
            day="2026-12-17",
            title="検査例",
            state="HELD",
            reason="PREMISE_REQUIRED",
            premise_summary="関連講義の視点（別の考察を根拠に指定）",
            check_origin="validation",
        ),
        dict(day="2026-12-16", title="過去の記録", state="HELD", reason="PREMISE_REQUIRED"),
    ],
    sources=[],
    metrics=dict(
        published=1,
        answers=2,
        views=5,
        last_monitor="OK",
        spent_micro_usd=500,
        budget_status="OK",
    ),
    control=dict(
        enabled=True,
        revision=4,
        source="arXiv cs.CL",
        until="2027-03-01",
        limit_micro_usd=10000,
        live=True,
    ),
)


COSTS = {
    "day": "2026-12-17",
    "incomplete": False,
    "allocation": {
        name: dict(
            daily=dict(spent=spent, reserved=0),
            development=dict(spent=0, reserved=held),
            unallocated=dict(spent=0, reserved=0),
            development_limit=cap // 5,
            daily_available=cap - spent - held,
            development_available=cap // 5 - held,
        )
        for name, spent, held, cap in [("openai", 300, 0, 3000000), ("google", 200, 500, 1000000)]
    },
    "providers": {
        "openai": dict(today=300, reserved=0, ceiling=3000000, month=2010300, month_reserved=0),
        "google": dict(today=200, reserved=500, ceiling=1000000, month=200, month_reserved=500),
    },
    "total": dict(today=500, reserved=500, ceiling=4000000, month=2010500, month_reserved=500),
}
DISCOVERY = "/api/admin/discovery"
MATCH = dict(
    id="1",
    title="架空のモデル発表",
    routes=["web_search", "durability"],
    url=HOME + "release",
    verified=True,
    reviewable=False,
    reason="DRAFT_REVIEW",
    attribution="Example Chart 2027",
)
CANDIDATES = dict(
    window_open=True,
    rules_until="2027-02-21",
    rules=[],
    day="2026-02-09",
    enabled=True,
    can_register=True,
    can_draft=True,
    draft_until="2026-02-08T19:00:00+09:00",
    routes=[
        dict(
            id=route,
            status=status,
            observed_at=1802106000000 if status != "DISABLED" else None,
            data_through="2027-02-07" if route == "durability" else "",
            **(
                dict(
                    dated_count=1,
                    last_outcome=dict(day="2026-02-08", count=218, dated_count=0, status="DONE"),
                )
                if route == "durability"
                else {}
            ),
            count=count,
            held=held,
            reason="INVALID_RESPONSE" if status == "PARTIAL" else "",
        )
        for route, status, count, held in [
            ("web_search", "PARTIAL", 1, 0),
            ("durability", "DONE", 220, 0),
            ("hf_hub", "DONE", 6, 6),
            ("arxiv", "DISABLED", 0, 0),
        ]
    ],
    total=9,
    active_stops=dict(dev_web_search="COST_OVERRUN"),
    processing=dict(
        day="2026-02-09",
        state="WAITING",
        reason="BUDGET_BLOCKED",
        reason_label="利用枠の残りが次の処理の予約額に不足",
        retry_at=1770562800000,
        counts=dict(fetched=66, in_window=48, duplicates=5, merged=43),
    ),
    funnel=dict(
        day="2026-02-08",
        counts=dict(
            merged=43,
            evidence=1,
            fresh=1,
            generated=1,
            checked=1,
            drafted=0,
            judge_hold=0,
            validation_hold=1,
        ),
    ),
    progress=dict(
        day="2026-02-08", merged=None, fresh=0, evidence=0, drafted=0, reasons={"鮮度切れ": 2}
    ),
    items=[
        MATCH,
        dict(
            MATCH,
            id="2",
            title="出典未確認のモデル",
            routes=["hf_hub"],
            url=HOME + "unverified/" + "z" * 100,
            verified=False,
            reason="EVIDENCE_REQUIRED",
            reviewable=True,
            attribution="",
        ),
        *[
            dict(
                MATCH,
                id=str(i),
                title="apple/Example" if i == 4 else f"架空の候補{i}",
                routes=["durability"] if i == 7 else ["hf_hub"],
                verified=False,
                url={4: "https://huggingface.co/apple/Example", 7: HOME + "sample-release"}.get(i),
                hub_publisher="Apple" if i == 4 else None,
                publisher_hint="架空研究所" if i in (5, 6, 7) else None,
                publisher_reference=HOME + "official-" + str(i) if i in (5, 6) else None,
                publisher_source={5: "catalog", 6: "web_search"}.get(i),
                reason="EVIDENCE_REQUIRED",
                reviewable=True,
                attribution="",
            )
            for i in range(3, 8)
        ],
        dict(
            MATCH,
            id="cited",
            title="架空の更新",
            priority=1,
            cited=True,
            verified=False,
            routes=["web_search"],
            url="https://news.example.test/story",
            reason="EVIDENCE_REQUIRED",
        ),
        dict(
            MATCH,
            id="unsafe",
            title="非表示タイトル",
            cited=True,
            verified=False,
            routes=["web_search"],
            url="https://localhost/",
            reason="EVIDENCE_REQUIRED",
        ),
    ],
)


def check_registration(panel, posts):
    choose = panel.get_by_role("checkbox")
    expect(choose).to_have_count(6)
    for i in range(5):
        choose.nth(i).check()
    expect(choose.nth(5)).to_be_disabled()
    for i in range(2, 5):
        choose.nth(i).uncheck()
    form = panel.get_by_role("form", name="出典の登録")
    form.get_by_label("出典の種類").select_option("report")
    expect(form.get_by_label("出典名（記事")).to_be_visible()
    form.get_by_label("出典の種類").select_option("official")
    expect(form.locator('input[name="source_name"]')).to_have_count(0)
    expected = dict(
        official=HOME + "announcement",
        feed=HOME + "feed",
        issuer="架空の研究所",
        product="Sky",
        release="1.0",
        change="一般公開",
        date="2026-02-08",
        basis=HOME + "terms",
        interval=3600,
    )
    for key, value in expected.items():
        form.locator(f'input[name="{key}"]').fill(str(value))
    form.locator("summary").filter(has_text="事前確認").click()
    heading = form.get_by_label("出典の見出し")
    published = form.get_by_label("公開時刻（時差付き）")
    result = form.get_by_role("status")
    heading.fill("Sky 1.0.1")
    expect(result).to_contain_text("「1.0」が見つかりません")
    heading.fill("Sky 1.0 release")
    expect(result).to_contain_text("製品名と版があります")
    published.fill("2026-02-05T22:00:00Z")
    expect(result).to_contain_text("公開日が違います")
    form.locator('input[name="date"]').fill("2026-02-05")
    expect(result).to_contain_text("72時間以内")
    published.fill("2026-02-05T21:59:59Z")
    expect(result).to_contain_text("72時間を超えます")
    published.fill("2026-02-30T11:00:00Z")
    expect(result).to_contain_text("時差を含めてください")
    form.locator('input[name="date"]').fill(expected["date"])
    published.fill("2026-02-08T11:00:00+09:00")
    expect(result).to_contain_text("72時間以内")
    assert panel.page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    assert form.evaluate("form=>!form.checkValidity()")
    form.locator('input[name="confirmed"]').check()
    draft = form.locator('input[name="draft"]')
    licence = form.locator('input[name="draft_basis"]')
    expect(draft).not_to_be_checked()
    expect(licence).to_have_count(0)
    assert form.evaluate("form=>form.checkValidity()")
    expect(form).to_contain_text("午前7時15分")
    expect(form).to_contain_text("OpenAI・Gemini")
    draft.check()
    assert form.evaluate("form=>!form.checkValidity()")
    licence.fill("http://journal.example.test/licence")
    assert form.evaluate("form=>!form.checkValidity()")
    licence.fill(HOME + "licence")
    assert form.evaluate("form=>form.checkValidity()")
    if panel.page.viewport_size["width"] == 1180:
        expected.update(draft=True, draft_basis=HOME + "licence")
    else:
        draft.uncheck()
        expect(licence).to_have_count(0)
    expect(form).to_contain_text("2026-02-09 の午前6時45分")
    assert panel.page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    form.get_by_role("button", name="出典を登録する").click()
    expect(panel).to_contain_text("照合待ち")
    assert posts[-1] == (
        DISCOVERY + "/primary",
        dict(expected, day=CANDIDATES["day"], ids=["2", "3"], confirmed=True),
    )
    expect(panel.get_by_role("checkbox")).to_have_count(0)


def check_discovery(page, reads, posts):
    assert DISCOVERY not in reads
    page.get_by_role("button", name="情報源").click()
    panel = page.get_by_role("region", name="ニュースの発見経路")
    expect(panel.get_by_role("alert")).to_have_text("取得記録を読み込めませんでした。")
    panel.get_by_role("button", name="再読み込み").click()
    durability_route = panel.locator("dl > div").filter(has_text="The Durability Curve")
    expect(durability_route.locator("dd").nth(1).locator("span")).to_contain_text("候補 1件")
    expect(durability_route.locator("dd").nth(2).locator("span")).to_have_text("候補 0件")
    expect(durability_route).not_to_contain_text("全期間")
    expect(durability_route).not_to_contain_text("直近 ")
    expect(durability_route).not_to_contain_text("220")
    expect(durability_route).not_to_contain_text("218")
    toggle = panel.locator("summary").filter(has_text="出典の継続許可")
    toggle.click()
    form = panel.get_by_role("form", name="出典の継続許可を登録")
    for name, value in dict(
        feed=HOME + "rss",
        prefix=HOME + "news/",
        issuer="架空",
        product="Rain",
        interval="300",
        until="2027-02-18",
        basis=HOME + "terms",
        draft_basis=HOME + "terms",
    ).items():
        form.locator(f'input[name="{name}"]').fill(value)
    assert form.evaluate("form=>!form.checkValidity()")
    form.locator('input[name="confirmed"]').check()
    assert form.evaluate("form=>form.checkValidity()")
    hub = form.locator('input[name="hub_org"]')
    page_option = form.locator('input[name="page"]')
    page_option.check()
    expect(hub).to_be_disabled()
    expect(form.get_by_label("ページのURL")).to_be_visible()
    page_option.uncheck()
    unversioned = form.locator('input[name="unversioned"]')
    unversioned.check()
    expect(hub).to_be_disabled()
    product_name = form.locator('input[name="product"]')
    product_name.fill("Rain Cloud-X")
    assert form.evaluate("form=>form.checkValidity()")
    product_name.fill("Rain / Cloud")
    assert form.evaluate("form=>!form.checkValidity()")
    product_name.fill("Rain")
    unversioned.uncheck()
    expect(hub).to_be_enabled()
    product_name.fill("Rain Cloud")
    assert not form.evaluate("form=>form.checkValidity()")
    form.get_by_label("出典の種類").select_option("report")
    form.locator('input[name="source_name"]').fill("架空の通信社")
    expect(hub).to_be_disabled()
    expect(form).to_contain_text("Lab、Rain Cloud 3を発表")
    direct = form.get_by_label("検索結果になくても")
    expect(direct).not_to_be_checked()
    direct.check()
    assert not form.evaluate("form=>form.checkValidity()")
    form.get_by_label("追加の提供元").fill("Example Labs | Cloud One")
    form.get_by_label("媒体の発行元と編集責任").check()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    assert form.evaluate("form=>form.checkValidity()")
    form.get_by_label("追加の提供元").fill("missing separator")
    form.get_by_role("button", name="継続許可を登録する").click()
    expect(form.get_by_role("alert")).to_contain_text("提供元 | 製品名")
    direct.uncheck()
    expect(form.get_by_label("追加の提供元")).to_have_count(0)
    assert form.evaluate("form=>form.checkValidity()")
    product_name.fill("Rain")
    form.get_by_label("出典の種類").select_option("official")
    expect(hub).to_be_enabled()
    feed = form.locator('input[name="feed"]')
    feed.fill(CLOUD_ATOM)
    expect(form.get_by_label("公式AtomのURL")).to_be_visible()
    expect(hub).to_be_disabled()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    feed.fill(HOME + "rss")
    expect(hub).to_be_enabled()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    form.locator('input[name="prefix"]').fill("https://other.example.test/news/")
    form.get_by_role("button", name="継続許可を登録する").click()
    expect(form.get_by_role("alert")).to_contain_text("同じサイト")
    assert not any(url == DISCOVERY + "/rules" for url, _ in posts)
    toggle.click()
    expect(panel).to_contain_text("一部取得")
    expect(panel).to_contain_text("基準日 2027-02-07")
    expect(panel).to_contain_text("Example Chart 2027")
    expect(panel).to_contain_text("原稿を作成しました。")
    expect(panel).to_contain_text("一次資料の確認が必要です。")
    links = panel.get_by_role("list").get_by_role("link")
    expect(links).to_have_count(6)
    expect(links.nth(1)).to_have_attribute("href", "https://huggingface.co/apple/Example")
    expect(links.nth(1)).to_contain_text("Appleのモデルカードを見る")
    expect(links.nth(2)).to_have_attribute("href", HOME + "official-5")
    expect(links.nth(3)).to_have_attribute("href", HOME + "official-6")
    expect(links.nth(2)).to_have_attribute("referrerpolicy", "no-referrer")
    expect(panel).to_contain_text("Web検索の引用とモデル名が一致")
    expect(panel).to_contain_text("確認済みの対応表")
    expect(links.nth(4)).to_have_attribute("href", HOME + "sample-release")
    expect(links.nth(4)).to_contain_text("架空研究所の公式発表候補")
    expect(links.first).to_have_attribute("href", MATCH["url"])
    expect(links.first).to_have_attribute("rel", "noopener noreferrer")
    expect(links.last).to_have_attribute("href", "https://news.example.test/story")
    expect(links.last).to_have_attribute("referrerpolicy", "no-referrer")
    expect(panel).to_contain_text("確認候補 1")
    expect(panel).to_contain_text("記事化の根拠は未確認")
    expect(panel).not_to_contain_text("非表示タイトル")
    progress = panel.get_by_role("region", name="原稿作成の内訳")
    for label in (
        "未計測",
        "0件",
        "鮮度切れ 2件",
        "2026-02-09",
        "待機中",
        "予約額に不足",
        "再開可能",
        "重複除外 5件",
        "AI判定 0件 ／ 機械検査 1件",
    ):
        expect(progress).to_contain_text(label)
    expect(progress).to_contain_text("現在停止中　検証用Web検索")
    expect(panel).to_contain_text(CANDIDATES["items"][1]["url"])
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    selector = panel.get_by_label("発見経路で絞り込む")
    search = panel.get_by_role("searchbox", name="候補名・URLで検索")
    search.fill("  ＵＮＶＥＲＩＦＩＥＤ/  ")
    expect(panel.get_by_role("status")).to_have_text("1件が該当")
    expect(links).to_have_count(0)
    chosen = panel.get_by_role("checkbox", name="出典未確認のモデルを選択")
    chosen.check()
    search.fill("架空のモデル発表")
    selector.select_option("hf_hub")
    expect(panel).to_contain_text("検索条件に合う候補はありません。")
    expect(panel).to_contain_text("選択中 1件")
    expect(panel.get_by_role("form")).to_contain_text("出典未確認のモデル")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    panel.get_by_role("button", name="絞り込みを解除").click()
    expect(chosen).to_be_checked()
    chosen.uncheck()
    expect(panel.get_by_role("status")).to_have_text("8件が該当")
    expect(selector).to_have_value("")
    expect(search).to_have_value("")
    assert not any(url == DISCOVERY + "/primary" for url, _ in posts)
    selector.select_option("hf_hub")
    expect(panel.get_by_text(MATCH["title"])).to_have_count(0)
    expect(panel.get_by_text("出典未確認のモデル")).to_be_visible()
    selector.select_option("arxiv")
    expect(panel).to_contain_text("表示範囲にこの経路の候補はありません。")
    selector.select_option("")
    check_registration(panel, posts)
    page.get_by_role("button", name="更新", exact=True).click()
    expect(panel).to_contain_text("表示できる候補はありません。")
    expect(durability_route.locator("dd").nth(1).locator("span")).to_contain_text(
        "期間内件数は未記録"
    )
    expect(durability_route).not_to_contain_text("220")
    expect(durability_route.locator("dd").nth(2).locator("span")).to_have_text("候補 0件")
    assert reads.count(DISCOVERY) == 4


def check_optional(page):
    expect(page.locator(".story-body section p")).to_have_text(list(STORY.values()))
    expect(page.locator(".story-body span")).to_have_text("架空の例")
    expect(page.locator(".abstract")).not_to_contain_text(STORY["detail"])
    expect(page.get_by_role("heading", name="講義とのつながり")).to_be_visible()
    expect(page.locator(".source a").first).to_be_visible()
    expect(page.locator(".back")).to_have_count(2)
    toggle = page.locator(".practice > summary")
    expect(toggle).to_contain_text("理解度チェック")
    expect(toggle).to_contain_text("任意")
    expect(page.locator(".practice[open], .outcome, .notes")).to_have_count(0)
    expect(page.locator(".practice > section")).not_to_be_visible()
    toggle.press("Enter")
    expect(page.locator(".practice > section")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")


def expand_filters(page):
    toggle = page.locator(".filter-toggle")
    if toggle.is_visible() and toggle.get_attribute("aria-expanded") == "false":
        expect(page.locator("#lecture-filter")).to_be_hidden()
        toggle.press("Enter")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(page.locator("#lecture-filter")).to_be_visible()


def check_empty_reader(page, empty):
    results = page.locator(".result-count")
    titles = page.locator(".story-card h2 a")
    pager = page.get_by_role("navigation", name="記事のページ送り")
    expect(results).to_contain_text("全0 件")
    expect(results).not_to_contain_text("ダミー")
    expect(page.get_by_role("heading", name="掲載中の記事はありません")).to_be_visible()
    expect(titles).to_have_count(0)
    expect(pager).to_have_count(0)
    expect(page.get_by_role("button", name="運営画面へ")).to_be_visible()
    for entry in ("product-sample-001", "sample-100"):
        page.evaluate(
            """entry => {
            history.pushState({}, "", "/?entry=" + entry);
            dispatchEvent(new PopStateEvent("popstate"));
        }""",
            entry,
        )
        expect(page.locator("main [role=alert]")).to_contain_text("現在この記事は閲覧できません。")
        expect(page.locator(".reading")).to_have_count(0)
        page.get_by_role("button", name="記事一覧へ", exact=True).click()
        expect(results).to_contain_text("全0 件")
    empty["status"] = "FAILED"
    expand_filters(page)
    page.get_by_label("講義回で絞り込む").select_option("4")
    expect(page.get_by_text("本日の更新は未完了です")).to_be_visible()
    expect(page.get_by_role("heading", name="条件に合う記事がありません")).to_be_visible()
    expect(titles).to_have_count(0)
    expect(pager).to_have_count(0)
    empty["status"] = "PARTIAL"
    page.get_by_role("button", name="条件をクリア", exact=True).click()
    expect(page.get_by_text("一部の情報源を未確認")).to_be_visible()
    empty["status"] = "EMPTY"
    expect(results).to_contain_text("全0 件")


def check_paging(page, width, cursors):
    pager = page.get_by_role("navigation", name="記事のページ送り")
    prev_button = pager.get_by_role("button", name="前へ")
    next_button = pager.get_by_role("button", name="次へ")
    titles = page.locator(".story-card h2 a")
    results = page.locator(".result-count")
    expected = [f"研究記事 {n:02d}" for n in range(1, 22)]
    expected.insert(10, "製品の特集例")
    expect(results).to_contain_text("1–10 / 22 件")
    expect(titles).to_have_text(expected[:10])
    expect(prev_button).to_be_disabled()
    assert cursors == [None]
    if width > 600:
        pager.get_by_role("button", name="2ページ目").click()
    else:
        expect(pager.locator(".page-position")).to_have_text("1 / 3")
        next_button.click()
    expect(titles).to_have_text(expected[10:20])
    expect(results).to_contain_text("11–20 / 22 件")
    assert cursors == [None]
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    titles.first.click()
    page.get_by_role("button", name="一覧に戻る").first.click()
    expect(titles).to_have_text(expected[10:20])
    expect(titles.first).to_be_focused()
    next_button.click()
    expect(titles).to_have_text(expected[20:])
    expect(results).to_contain_text("21–22 / 22 件")
    expect(next_button).to_be_disabled()
    assert cursors == [None, None, [f"{20:064x}"]]
    page.go_back()
    expect(titles).to_have_text(expected[10:20])
    page.go_forward()
    expect(titles.nth(1)).to_have_text(expected[21])
    prev_button.click()
    expect(titles).to_have_text(expected[10:20])
    if width == 1180:
        # The product was saved before pagination. Add nine papers and one on the last page.
        saves = page.locator(".story-card .save")
        for i in range(1, 10):
            saves.nth(i).click()
        next_button.click()
        expect(titles.nth(1)).to_have_text(expected[21])
        saves.nth(1).click()
        page.get_by_role("navigation", name="記事の表示").get_by_role(
            "button", name="あとで読む"
        ).click()
        expect(results).to_contain_text("1–10 / 11 件")
        next_button.click()
        expect(titles).to_have_text(["研究記事 21"])
        saves.first.click()
        expect(titles).to_have_text(expected[10:20])
        expect(pager).to_have_count(0)
        page.get_by_role("button", name="記事一覧", exact=True).click()
        expect(titles).to_have_text(expected[:10])
        next_button.click()
        expect(titles).to_have_text(expected[10:20])
    page.get_by_role("searchbox", name="記事を検索").fill("記事 21")
    expect(titles).to_have_text(["研究記事 21"])
    expect(pager).to_have_count(0)


def check_long_list(page, page_papers, paper):
    page_papers.extend(
        dict(paper, entry_id=f"{n:064x}", title=f"研究記事 {n:02d}") for n in range(22, 182)
    )
    page.get_by_role("button", name="条件をクリア", exact=True).click()
    pager = page.get_by_role("navigation", name="記事のページ送り")
    next_button = pager.get_by_role("button", name="次へ")
    expect(page.locator(".result-count")).to_contain_text("1–10 / 182 件")
    left = next_button.bounding_box()["x"]
    pager.get_by_role("button", name="19ページ目").click()
    expect(page.locator(".result-count")).to_contain_text("181–182 / 182 件")
    prev_button = pager.get_by_role("button", name="前へ")
    for index in (18, 17, 16, 15):
        prev_button.click()
        expect(pager.locator("[aria-current=page]")).to_have_text(str(index))
    assert left == next_button.bounding_box()["x"]
    search = page.get_by_role("searchbox", name="記事を検索")
    search.fill("記事 21")
    expect(pager).to_have_count(0)
    page.go_back()
    expect(search).to_have_value("")
    expect(page.locator(".result-count")).to_contain_text("151–160 / 182 件")
    search.fill("記事 21")
    expect(page.locator(".story-card h2 a")).to_have_text(["研究記事 21"])


def check_filters(page):
    search = page.get_by_role("searchbox", name="記事を検索")
    search.fill("架空例")
    expect(page.get_by_role("heading", name="条件に合う記事がありません")).to_be_visible()
    page.get_by_role("button", name="検索条件をクリア").press("Enter")
    expect(search).to_be_focused()
    expect(search).to_have_value("")
    expect(page.get_by_role("heading", name="掲載中の記事はありません")).to_be_visible()

    expand_filters(page)
    lecture = page.get_by_label("講義回で絞り込む")
    lecture.select_option("4")
    toggle = page.locator(".filter-toggle")
    if toggle.is_visible():
        lecture.press("Escape")
        expect(toggle).to_be_focused()
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(toggle).to_contain_text("1件適用中")
        expand_filters(page)
    page.get_by_role("button", name="講義の絞り込みを解除").press("Enter")
    expect(lecture).to_be_focused()
    expect(lecture).to_have_value("")

    page.get_by_role("button", name="期間を指定").press("Enter")
    page.get_by_label("開始日").fill("2026-12-17")
    end = page.get_by_label("終了日")
    end.fill("2026-12-16")
    apply = page.get_by_role("button", name="適用する")
    apply.press("Enter")
    expect(end).to_be_focused()
    expect(end).to_have_attribute("aria-invalid", "true")
    expect(end).to_have_accessible_description("終了日は開始日以降にしてください。")
    apply.press("Enter")
    expect(end).to_be_focused()
    end.fill("2026-12-18")
    expect(page.locator("#period-error")).to_have_count(0)
    apply.press("Enter")
    page.get_by_role("button", name="期間の絞り込みを解除").press("Enter")
    expect(page.get_by_role("button", name="期間を指定")).to_be_focused()
    expect(page.get_by_label("講義回で絞り込む")).to_have_value("")


def check_past_announcements(page, inbox, confirmations):
    desk = "**/api/admin/products/desk"
    submit = "**/api/admin/products/decision"
    items = [
        dict(
            id=f"{i:064x}",
            state="READY",
            retrospective=True,
            issue="2026-12-02",
            date="2026-12-01",
            until=int(time()) + 120,
            primary=None,
            related=[5] if i == 10 else [],
            route="公式発表",
            sources={"Google Cloud": CLOUD_PAGE},
            license=LICENSE,
            facts=["Original evidence", "x" * 300],
            article=dict(
                **STORY, title=f"発表の例 {i:02d}", summary="製品の概要", explanation="背景"
            ),
            q=None,
        )
        for i in range(12)
    ]
    actions = []

    def decide(route):
        data = route.request.post_data_json
        action = data["action"]
        item = items[11 if action == "reject" else 10]
        assert data == dict(id=item["id"], action=action, version=10 + len(actions), confirmed=True)
        item["state"] = {"approve": "PUBLISHED", "withdraw": "HIDDEN", "reject": "REJECTED"}[action]
        actions.append(action)
        route.fulfill(json=dict(ok=True))

    page.route(desk, lambda r: r.fulfill(json=dict(items=items, version=10 + len(actions))))
    page.route(submit, decide)
    refresh = page.get_by_role("button", name="更新", exact=True)
    refresh.click()
    kind = inbox.get_by_role("combobox", name="原稿の種類")
    kind.select_option("retrospective")
    expect(inbox).to_contain_text("1–10 / 12件")
    inbox.get_by_role("navigation", name="原稿のページ送り").get_by_role(
        "button", name="次へ"
    ).click()
    # The daily draft retains an unsaved note off the filtered page.
    rows = inbox.locator('details[name="active-draft"]:visible')
    expect(rows).to_have_count(2)
    row = rows.filter(has_text="発表の例 10")
    summary = row.locator("summary").first
    for label in ("過去の発表", "発表日 2026-12-01", "設問なし", "承認後すぐ"):
        expect(summary).to_contain_text(label)
    summary.click()
    expect(row).not_to_contain_text("設問と解答")
    expect(row).not_to_contain_text("第回")
    for label in ("第5回　検索とデータ", "元の根拠", "Original evidence", "利用期限", "日本時間"):
        expect(row.get_by_text(label)).to_be_visible()
    check_attribution(row, CLOUD_PAGE)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    row.get_by_role("button", name="承認してすぐ掲載").click()
    expect(rows).to_have_count(1)
    expect(rows.first.locator("summary").first).to_be_focused()
    assert "本人用" in confirmations[-1] and "設問" not in confirmations[-1]
    expect(rows.first.get_by_text("関連する講義回")).to_have_count(0)
    rows.first.get_by_role("button", name="却下").click()
    expect(rows).to_have_count(10)
    assert "設問" not in confirmations[-1]
    state_button(inbox, "published").click()
    summary.click()
    row.get_by_role("button", name="取り下げ").click()
    expect(rows).to_have_count(0)
    assert "設問" not in confirmations[-1]
    state_button(inbox, "history").click()
    expect(rows).to_have_count(2)
    assert actions == ["approve", "reject", "withdraw"]
    state_button(inbox, "ready").click()
    items[0].update(until=int(time()) + 2)
    items[1].update(license="unknown")
    refresh.click()
    expect(inbox.get_by_role("alert")).to_contain_text("利用条件")
    expect(inbox).not_to_contain_text("発表の例 01")
    expect(inbox).not_to_contain_text("発表の例 00")
    page.unroute(submit)
    page.unroute(desk)
    kind.select_option("all")
    refresh.click()
    expect(rows).to_have_count(1)


def check_monitor_jump(page, *, early):
    headers = page.locator("#metrics dt")
    expect(headers).to_have_count(4)
    expect(headers).to_contain_text(["現在公開中", "定期実行", "本日の日次処理", "本日のAPI費用"])
    jump = page.get_by_role("button", name="日次処理 一部失敗", exact=False)
    expect(jump).to_have_count(1)
    menu = page.get_by_role("group", name="運営メニュー")
    day = page.get_by_label("配信日", exact=True)
    notice = page.get_by_role("region", name="2027-02-08 日次処理の詳細")
    for action in ("click", "keyboard"):
        if action == "click":
            jump.click()
        else:
            day.select_option("2027-02-09")
            expect(notice).to_have_count(0)
            jump.press("Enter")
        expect(menu.get_by_role("button", name="運転実績")).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(day).to_have_value("2027-02-08")
        expect(notice).to_be_focused()
        expect(notice).to_be_in_viewport()
        expect(notice).to_contain_text("選定・原稿作成の一部が完了しませんでした。")
        expect(notice).to_contain_text("照合・再修正が完了せず 1 件")
        usage = page.get_by_role("region", name="読者の利用状況（全期間）")
        expect(usage.locator("dt")).to_have_text(["記事詳細の閲覧", "理解度チェックの回答"])
        expect(usage.locator("dd")).to_have_text(["0 回", "0 回"] if early else ["5 回", "2 回"])
        expect(usage).to_contain_text("本人限定" if early else "管理者の操作は集計に含みません")
        expect(day.locator("option")).to_have_count(7)
        expect(page.get_by_role("heading", name="直近の7配信日")).to_be_visible()
        expect(page.get_by_role("region", name="7日推移")).to_be_visible()
        expect(page.get_by_role("list", name="現在公開中の7日推移").locator("li")).to_have_count(7)
        expect(page.locator("#insights-discovery-stops")).to_have_count(1)
        expect(page.locator("#insights-discovery-stops")).not_to_have_attribute("open", "")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if page.viewport_size["width"] <= 700:
        expect(page.get_by_role("button", name="集計・費用")).to_have_attribute(
            "aria-expanded", "false"
        )


def check_menu(page):
    expect(page.get_by_role("heading", level=1)).to_be_focused()
    expect(page.get_by_text("日次処理が有効", exact=False)).to_have_count(0)
    expect(page.get_by_text("定期実行　有効", exact=True)).to_have_count(0)
    expect(page.get_by_role("region", name="読者の利用状況（全期間）")).to_have_count(0)
    queue = page.get_by_role("region", name="原稿の確認")
    expect(queue.get_by_role("heading", name="原稿管理")).to_be_visible()
    labels = queue.get_by_role("group", name="原稿の状態").locator("button span")
    expect(labels).to_have_text(
        ["確認待ち", "要修正", "掲載", "非掲載", "すべて"]
    )
    expect(queue).not_to_contain_text("日次原稿は6時45分まで")
    expect(queue).not_to_contain_text("出典と照合して承認してください。")
    expect(queue.locator(":scope > h2 + p")).to_have_count(0)
    menu = page.get_by_role("group", name="運営メニュー")
    draft = menu.get_by_role("button", name="原稿", exact=True)
    perf = menu.get_by_role("button", name="運転実績", exact=True)
    settings = menu.get_by_role("button", name="設定", exact=True)
    draft.press("ArrowLeft")
    expect(settings).to_be_focused()
    page.keyboard.press("Home")
    expect(draft).to_be_focused()
    page.keyboard.press("End")
    expect(settings).to_be_focused()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    expect(perf).to_be_focused()
    expect(draft).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Enter")
    expect(perf).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#metrics").get_by_text("定期実行", exact=True)).to_have_count(1)
    expect(page.get_by_text("定期実行　有効", exact=True)).to_have_count(0)


def state_button(inbox, key):
    return inbox.get_by_role("group", name="原稿の状態").locator(f'button[data-tone="{key}"]')


def check_desktop_layout(page, inbox):
    original = page.viewport_size
    menu = page.get_by_role("group", name="運営メニュー")
    metrics = page.locator("#metrics")
    draft = menu.get_by_role("button", name="原稿", exact=True)
    try:
        for width in (1159, 1160, 1280, 1439, 1440, 1600, 1920):
            page.set_viewport_size({"width": width, "height": 740})
            page.evaluate("window.scrollTo(0,0)")
            left, center, stats = (el.bounding_box() for el in (menu, inbox, metrics))
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert center["width"] >= 910
            if width < 1160:
                assert left["y"] + left["height"] <= center["y"]
                continue
            assert left["x"] + left["width"] <= center["x"]
            if width < 1440:
                assert stats["y"] + stats["height"] <= center["y"]
            else:
                assert center["x"] + center["width"] <= stats["x"]
            page.evaluate("window.scrollTo(0,400)")
            expect(menu).to_be_in_viewport(ratio=1)
            if width >= 1440:
                expect(metrics).to_be_in_viewport(ratio=1)
        draft.press("ArrowDown")
        expect(menu.get_by_role("button", name="運転実績", exact=True)).to_be_focused()
        expect(draft).to_have_attribute("aria-pressed", "true")
        page.keyboard.press("ArrowUp")
        expect(draft).to_be_focused()
        page.set_viewport_size({"width": 1440, "height": 430})
        for el in (menu, metrics):
            expect(el).to_have_css("position", "static")
    finally:
        page.set_viewport_size(original)
        page.evaluate("window.scrollTo(0,0)")


def check_long_queue(page, inbox):
    """Exercise pagination and automatic continuation with 100 fictional drafts."""
    desk_path = "**/api/admin/desk"
    post_path = "**/api/admin/decision"
    items = [
        dict(
            DRAFT,
            id=f"{i:064x}",
            title=f"架空の原稿 {i:03}",
            flags=[],
            state="READY" if i < 12 else ["PUBLISHED", "HELD", "APPROVED", "REJECTED"][i % 4],
            date="2027-02-09" if i % 2 == 0 else "2027-02-08",
            release_granted=i % 2 == 0,
            summary="検索の評価" if i == 10 else "比較の条件",
        )
        for i in range(100)
    ]

    def approve(route):
        data = route.request.post_data_json
        assert data["action"] == "approve" and data["id"] == items[10]["id"]
        items[10].update(version=4, state="APPROVED")
        route.fulfill(json={"ok": True})

    page.route(desk_path, lambda r: r.fulfill(json=dict(DESK, articles=items)))
    page.route(post_path, approve)
    refresh = page.get_by_role("button", name="更新", exact=True)
    refresh.click()
    rows = inbox.locator('details[name="active-draft"]:visible')
    expect(rows).to_have_count(10)
    expect(state_button(inbox, "ready")).to_contain_text("12")
    expect(state_button(inbox, "all")).to_contain_text("100")
    if page.viewport_size["width"] == 1180:
        check_desktop_layout(page, inbox)
        expect(rows).to_have_count(10)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    nav = inbox.get_by_role("navigation", name="原稿のページ送り")
    nav.get_by_role("button", name="次へ").click()
    expect(rows).to_have_count(2)
    rows.first.locator("summary").first.click()
    rows.first.get_by_label("判断の理由").fill("編集中")
    original = page.viewport_size
    if original["width"] == 1180:
        for size in (1440, 390, 1180):
            page.set_viewport_size(dict(original, width=size))
            expect(rows).to_have_count(2)
            reason = rows.first.get_by_label("判断の理由")
            expect(reason).to_be_visible()
            expect(reason).to_have_value("編集中")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    state_button(inbox, "all").click()
    expect(rows).to_have_count(10)
    nav.get_by_role("button", name="次へ").click()
    expect(rows.first).to_contain_text("架空の原稿 010")
    inbox.get_by_role("combobox", name="原稿の種類").select_option("product")
    expect(inbox).to_contain_text("1–10 / 50件")
    inbox.get_by_role("button", name="期間を指定").click()
    inbox.get_by_label("開始日").fill("2027-02-09")
    inbox.get_by_label("終了日").fill("2027-02-08")
    expect(inbox.get_by_role("alert")).to_be_visible()
    inbox.get_by_label("終了日").fill("2027-02-09")
    inbox.get_by_role("searchbox").fill("０１０ 検索")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("架空の原稿 010")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    inbox.get_by_role("button", name="条件をクリア").click()
    state_button(inbox, "published").click()
    expect(inbox).to_contain_text("承認済みの掲載待ちと、現在掲載中の原稿です。")
    expect(rows.first.locator("summary span").first).to_have_text("掲載待ち")
    expect(rows.first.locator("summary span").first).to_have_attribute("data-tone", "approved")
    nav.get_by_role("button", name="次へ").click()
    nav.get_by_role("button", name="次へ").click()
    badges = [b.get_attribute("data-tone") for b in rows.locator("summary > span:first-child").all()]
    assert "approved" in badges and "published" in badges
    assert badges.index("approved") < badges.index("published")
    state_button(inbox, "ready").click()
    nav.get_by_role("button", name="次へ").click()
    rows.first.locator("summary").first.click()
    expect(rows.first.get_by_label("判断の理由")).to_have_value("編集中")
    rows.first.get_by_role("button", name="記事を承認", exact=True).click()
    expect(rows).to_have_count(1)
    expect(rows.first.locator("summary").first).to_be_focused()
    expect(rows.first).to_contain_text("架空の原稿 011")
    expect(rows.first.get_by_label("判断の理由")).to_be_empty()
    page.unroute(post_path)
    # A confirmed decision and a failed reload must not discard other notes or
    # permit a second submission against the old page.
    rows.first.get_by_label("判断の理由").fill("確認途中")
    nav.get_by_role("button", name="前へ").click()
    rows.first.locator("summary").first.click()
    rows.first.get_by_label("判断の理由").fill("対象外")
    failures = []

    def reject(route):
        failures.append(route.request.post_data_json["action"])
        items[0].update(version=4, state="REJECTED")
        route.fulfill(json={"ok": True})

    page.route(post_path, reject)
    page.route(desk_path, lambda r: r.fulfill(status=503), times=1)
    rows.first.get_by_role("button", name="却下", exact=True).click()
    expect(page.get_by_text("保存しましたが、表示は更新前です。", exact=False)).to_be_visible()
    expect(state_button(inbox, "all")).to_be_disabled()
    refresh.click()
    expect(state_button(inbox, "all")).to_be_enabled()
    expect(rows).to_have_count(10)
    rows.last.locator("summary").first.click()
    expect(rows.last.get_by_label("判断の理由")).to_have_value("確認途中")
    assert failures == ["reject"]
    page.unroute(desk_path)
    page.unroute(post_path)
    refresh.click()
    expect(inbox).to_contain_text(DRAFT["title"])


def check_product_held(page, inbox):
    desk_path = "**/api/admin/desk"
    edit_path = "**/api/admin/edit"
    item = dict(
        DRAFT,
        id="8" * 64,
        title="架空の製品発表",
        state="HELD",
        release_granted=True,
        release_hold=True,
        judge="hold",
        flags=[],
        claims=[],
        findings=[
            dict(field="title", position=1, category="矛盾", reason="発表と対象者が異なります。")
        ],
        repair_comparison=dict(resolved=1, persisting=1, added=0),
    )

    def edit(route):
        data = route.request.post_data_json
        assert data["kind"] == "release_hold" and data["id"] == item["id"]
        assert data["changes"]["title"] == "修正した見出し"
        item.update(
            version=4, title=data["changes"]["title"], state="RECHECK", editable=False, findings=[]
        )
        route.fulfill(json={"ok": True})

    page.route(desk_path, lambda r: r.fulfill(json=dict(DESK, articles=[item])))
    page.route(edit_path, edit)
    refresh = page.get_by_role("button", name="更新", exact=True)
    refresh.click()
    expect(state_button(inbox, "all")).to_contain_text("1")
    state_button(inbox, "held").click()
    row = inbox.locator('details[name="active-draft"]:visible').first
    expect(row).to_contain_text(item["title"])
    row.locator("summary").first.click()
    expect(row.get_by_role("region", name="製品原稿の再照合")).to_have_attribute(
        "data-tone", "stop"
    )
    expect(row.get_by_text("見出しの第1文", exact=False)).to_be_visible()
    expect(row).to_contain_text("対象者が異なります")
    expect(row).to_contain_text("種類別の推定")
    for name in ("却下", "記事を承認", "差し戻し"):
        expect(row.get_by_role("button", name=name)).to_have_count(0)
    row.get_by_text("原稿を編集", exact=True).click()
    row.locator('textarea[name="title"]').fill("修正した見出し")
    row.get_by_label("変更理由").fill("対象者を修正")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    row.get_by_role("button", name="修正して再照合を依頼").click()
    expect(row).to_contain_text("修正した見出し")
    expect(row.get_by_text("原稿を編集", exact=True)).to_have_count(0)
    page.unroute(desk_path)
    page.unroute(edit_path)
    returnable = dict(DRAFT, id="7" * 64, title="差し戻し確認記事", returnable=True, flags=[])
    page.route(desk_path, lambda r: r.fulfill(json=dict(DESK, articles=[returnable])))
    refresh.click()
    state_button(inbox, "ready").click()
    rrow = inbox.locator('details[name="active-draft"]:visible').first
    expect(rrow).to_contain_text("差し戻し確認記事")
    rrow.locator("summary").first.click()
    counter = rrow.get_by_text("差し戻し用の文字数（300字以内）").locator("..")
    expect(counter).to_contain_text("0 / 300字")
    reason_box = rrow.get_by_role("textbox", name="判断の理由・修正指示（承認時は任意）")
    reason_box.fill("あ" * 301)
    expect(counter).to_contain_text("301 / 300字")
    expect(counter).to_have_attribute("data-over", "true")
    expect(rrow.get_by_role("button", name="差し戻し", exact=True)).to_be_disabled()
    page.unroute(desk_path)
    refresh.click()
    state_button(inbox, "all").click()
    expect(inbox).to_contain_text(DRAFT["title"])


def check_review_failures(page, feature, lesson, marks):
    inbox = page.get_by_role("region", name="原稿の確認")
    daily = inbox.locator('details[name="active-draft"]').filter(has_text=DRAFT["title"])
    special = inbox.locator('details[name="active-draft"]').filter(
        has_text=feature["article"]["title"]
    )
    refresh = page.get_by_role("button", name="更新", exact=True)
    path = "**/api/admin/products/desk"
    daily_path = "**/api/admin/desk"

    page.route(path, lambda r: r.fulfill(status=503))
    refresh.click()
    expect(inbox.get_by_role("alert")).to_contain_text("製品特集")
    expect(special).to_have_count(0)
    expect(daily).to_be_visible()
    expect(inbox).to_contain_text("一部のみ")
    expect(state_button(inbox, "ready")).to_contain_text("1")
    page.unroute(path)
    page.route(daily_path, lambda r: r.fulfill(status=503))
    refresh.click()
    expect(inbox.get_by_role("alert")).to_contain_text("日次原稿")
    expect(daily).to_have_count(0)
    state_button(inbox, "published").click()
    expect(special).to_be_visible()
    page.unroute(daily_path)

    record = dict(
        feature,
        article={**feature["article"], **lesson, **STORY},
        q={**feature["q"], **marks},
        state="PUBLISHED",
    )
    version = 8
    actions = []

    def decision(route):
        nonlocal version
        data = route.request.post_data_json
        action = data["action"]
        assert data == dict(id=record["id"], action=action, version=version, confirmed=True)
        actions.append(action)
        version += 1
        if len(actions) == 2:
            return route.fulfill(status=409)
        record["state"] = {"withdraw": "HIDDEN", "reject": "REJECTED"}[action]
        route.fulfill(json=dict(ok=True))

    write_path = "**/api/admin/products/decision"
    page.route(path, lambda r: r.fulfill(json=dict(items=[record], version=version)))
    page.route(write_path, decision)
    refresh.click()
    expect(daily).to_be_visible()
    state_button(inbox, "all").click()
    special.locator("summary").first.click()
    special.get_by_role("button", name="取り下げ").click()
    expect(special.locator("summary").first).to_contain_text("取り下げ")
    record["state"] = "READY"
    refresh.click()
    expect(special.locator("summary").first).to_contain_text("確認待ち")
    special.locator("summary").first.click()
    special.get_by_role("button", name="却下").click()
    expect(page.get_by_text("状態が変わりました。", exact=False)).to_be_visible()
    expect(special).to_have_count(0)
    expect(daily).to_be_visible()
    refresh.click()
    special.locator("summary").first.click()
    special.get_by_role("button", name="却下").click()
    expect(special.locator("summary").first).to_contain_text("却下")
    assert actions == ["withdraw", "reject", "reject"]
    page.unroute(write_path)
    page.unroute(path)
    page.route(path, lambda r: r.fulfill(status=403))
    refresh.click()
    expect(page.get_by_text("ログインし直してください。", exact=False)).to_be_visible()
    expect(inbox).to_have_count(0)
    page.unroute(path)
    refresh.click()
    expect(inbox).to_be_visible()


def empty_shared_day(day, **overrides):
    base = dict(
        day=day,
        state=None,
        monitor=None,
        updated_at=None,
        received=None,
        eligible=None,
        related=None,
        held=None,
        drafts=None,
        approved=None,
        pending=None,
        reviewed=None,
        reviewed_edited=None,
        approved_at_cutoff=None,
        publishable_at_release=None,
        publication_limit=None,
        publication_integrity=None,
        published=None,
        visible=None,
        features=0,
        edited=None,
        questions=None,
        approved_questions=None,
        seconds=None,
        cost=None,
        source_outcomes=None,
    )
    base.update(overrides)
    return base


def check_shared_daily_insights(page, early_desk, posts=None):
    posts_before = len(posts) if posts is not None else None
    menu = page.get_by_role("group", name="運営メニュー")
    refresh = page.get_by_role("button", name="更新", exact=True)
    orig_day = early_desk["manual_day"]
    orig_now = early_desk["manual_now"]
    orig_insights = early_desk["insights"]
    try:
        # 1. 初日空状態・1日のみ全 null・掲載前・空グラフ非表示
        menu.get_by_text("AI評価").click()
        early_desk.update(
            manual_day="2026-12-18",
            manual_now="2026-12-18T06:30:00+09:00",
            insights={**orig_insights, "visible_total": 0, "days": [empty_shared_day("2026-12-18")]},
        )
        refresh.click()
        menu.get_by_text("運転実績").click()
        picker = page.get_by_label("配信日", exact=True)
        expect(picker).to_have_value("2026-12-18")
        expect(picker.locator("option")).to_have_text(["2026-12-18 配信分"])
        result = page.get_by_role("region", name="配信の状況")
        expect(result).to_have_attribute("data-tone", "normal")
        for text in (
            "2026-12-18 配信分",
            "初日の実績はまだありません",
            "初回の収集・選定や掲載が実行されると、ここに結果が表示されます。",
            "掲載前",
            "確認前",
        ):
            expect(result).to_contain_text(text)
        expect(result).not_to_contain_text("朝の掲載結果を確認できません")
        expect(page.get_by_role("region", name="配信日の推移")).to_have_count(0)
        expect(page.get_by_role("region", name="7日推移")).to_have_count(0)
        expect(page.get_by_role("heading", name="直近の7配信日")).to_have_count(0)
        expect(page.get_by_text("初回で確認待ちに到達")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        # 2. 初日1件のみで朝の確認時刻超過（missing=true, 07:18:00 境界）
        early_desk.update(
            manual_day="2026-12-18",
            manual_now="2026-12-18T07:18:00+09:00",
            insights={**orig_insights, "visible_total": 0, "days": [empty_shared_day("2026-12-18")]},
        )
        refresh.click()
        expect(picker).to_have_value("2026-12-18")
        expect(result).to_have_attribute("data-tone", "warn")
        for text in ("朝の掲載結果を確認できません", "朝の記録が揃っていません。"):
            expect(result).to_contain_text(text)
        expect(page.get_by_role("region", name="掲載と監視")).to_contain_text("記録なし")
        expect(result).not_to_contain_text("初日の実績はまだありません")
        expect(page.get_by_role("region", name="配信日の推移")).to_have_count(0)
        expect(page.get_by_role("region", name="7日推移")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        # 3. 初日の収集済み・掲載前（データのある指標を初期選択し、空指標は空状態表示）
        early_desk.update(
            manual_day="2026-12-18",
            manual_now="2026-12-18T06:30:00+09:00",
            insights={
                **orig_insights,
                "visible_total": 0,
                "days": [
                    empty_shared_day(
                        "2026-12-18", state="DONE", received=5, eligible=3, drafts=1, approved=0
                    )
                ],
            },
        )
        refresh.click()
        expect(result).to_have_attribute("data-tone", "normal")
        expect(result).to_contain_text("日次原稿1件のうち、承認済みは0件です")
        expect(page.get_by_role("region", name="掲載と監視")).to_contain_text("掲載前")
        trend = page.get_by_role("region", name="配信日の推移")
        expect(trend).to_be_visible()
        received_btn = trend.get_by_role("button", name="選定前の素材", exact=True)
        visible_btn = trend.get_by_role("button", name="現在公開中", exact=True)
        expect(received_btn).to_have_attribute("aria-pressed", "true")
        expect(visible_btn).to_have_attribute("aria-pressed", "false")
        expect(trend.get_by_role("list", name="選定前の素材の推移").locator("li")).to_have_count(1)
        visible_btn.click()
        expect(trend.locator("ol")).to_have_count(0)
        expect(trend.locator('[aria-live="polite"]')).to_contain_text(
            "現在公開中の記録はまだありません。"
        )
        received_btn.click()
        expect(trend.get_by_role("list", name="選定前の素材の推移").locator("li")).to_have_count(1)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        # 4. days: [] の空状態
        early_desk.update(
            manual_day="2026-12-18",
            manual_now="2026-12-18T06:30:00+09:00",
            insights={**orig_insights, "visible_total": 0, "days": []},
        )
        refresh.click()
        empty_state = page.get_by_role("region", name="配信実績の空状態")
        expect(empty_state).to_be_visible()
        expect(empty_state).to_contain_text(
            "配信日の記録はまだありません。初回の収集・選定や掲載が実行されると表示されます。"
        )
        expect(page.get_by_label("配信日", exact=True)).to_have_count(0)
        expect(page.get_by_role("region", name="配信日の推移")).to_have_count(0)
        expect(page.get_by_role("region", name="7日推移")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        # 5. 実績1日＋新構造（情報源別先出し・Web検索折りたたみ・指標分離の厳密な値検証）
        early_desk.update(
            manual_day="2026-12-19",
            manual_now="2026-12-19T08:00:00+09:00",
            insights={
                **orig_insights,
                "visible_total": 1,
                "days": [
                    empty_shared_day(
                        "2026-12-19",
                        state="DONE",
                        monitor="OK",
                        received=6,
                        eligible=5,
                        related=4,
                        held=0,
                        drafts=5,
                        approved=4,
                        pending=1,
                        reviewed=4,
                        reviewed_edited=0,
                        approved_at_cutoff=2,
                        publishable_at_release=2,
                        publication_limit=3,
                        publication_integrity="OK",
                        published=2,
                        visible=1,
                        edited=0,
                        questions=1,
                        approved_questions=1,
                        seconds=45,
                        cost=12000,
                        funnel=dict(
                            fetched=10,
                            in_window=10,
                            duplicates=0,
                            merged=8,
                            evidence=6,
                            fresh=5,
                            generated=4,
                            checked=4,
                            drafted=3,
                            judge_hold=0,
                            validation_hold=0,
                        ),
                        route_outcomes=dict(
                            hf_hub=dict(status="DONE", count=6, reason=""),
                            web_search=dict(status="EMPTY", count=0, reason=""),
                        ),
                        source_outcomes=[
                            dict(
                                source_id="durability",
                                display_name="Durability Curve",
                                status="DONE",
                                count=222,
                                unit="MODEL",
                                reached=0,
                                dated_count=1,
                                reason_code=None,
                            ),
                            dict(
                                source_id="hf_hub",
                                display_name="Hugging Face Hub",
                                status="DONE",
                                count=6,
                                unit="MODEL",
                                reached=3,
                                dated_count=None,
                                reason_code=None,
                            ),
                            dict(
                                source_id="web_search.ja",
                                display_name="Web検索（日本語）",
                                status="EMPTY",
                                count=0,
                                unit="SEARCH_RESULT",
                                reached=0,
                                dated_count=None,
                                reason_code=None,
                            ),
                        ],
                        search_counts={"ja": dict(reported=4, completed=4, requested=4, cap=5)},
                    )
                ],
            },
        )
        refresh.click()
        expect(picker).to_have_value("2026-12-19")
        expect(result).to_have_attribute("data-tone", "success")
        expect(result).to_contain_text("朝に2件掲載しました")
        expect(page.locator("dl[aria-label='当日の主要指標']")).to_have_count(0)
        expect(result.get_by_role("button", name=re.compile("原稿一覧へ|情報源へ"))).to_have_count(0)
        timeline = page.get_by_role("region", name="掲載と監視")
        expect(timeline.locator("dl dt")).to_have_text(
            ["06:45 締切時の承認", "07:00 朝の掲載", "07:15 日次監視", "現在公開中"]
        )
        expect(
            timeline.locator("dl div").filter(has_text="06:45 締切時の承認").locator("dd")
        ).to_have_text("承認 2 件")
        expect(
            timeline.locator("dl div").filter(has_text="07:00 朝の掲載").locator("dd")
        ).to_have_text("2 件（上限 3 件・承認記録と一致）")
        expect(timeline.locator("dl div").filter(has_text="現在公開中").locator("dd")).to_have_text(
            "1 件"
        )
        review_stage = page.get_by_role("region", name="確認・承認の状況")
        expect(review_stage.locator("dl div").filter(has_text="確認待ち").locator("dd")).to_have_text("1 件")
        expect(
            review_stage.locator("dl div").filter(has_text="承認済み（掲載済みを含む）").locator("dd")
        ).to_have_text("4 件")
        expect(review_stage).to_contain_text("06:45 締切時の承認（2 件）と現在の承認済み（4 件）に差があります")
        stages = page.get_by_role("region", name="② 選定・生成・照合（AI）")
        sources = page.locator("#insights-sources")
        expect(stages).to_be_visible()
        expect(sources).not_to_have_attribute("open", "")
        expect(sources.locator(":scope > summary")).to_have_text("情報源の取得状況")
        expect(page.locator("#insights-stage-collect")).not_to_contain_text("情報源：")
        assert sources.bounding_box()["y"] < stages.bounding_box()["y"]
        assert stages.bounding_box()["y"] < review_stage.bounding_box()["y"]
        assert review_stage.bounding_box()["y"] < timeline.bounding_box()["y"]
        expect(page.get_by_text("参考：製品ニュース探索の詳細（別集計）")).to_have_count(0)
        sources.locator(":scope > summary").click()
        expect(sources).to_have_attribute("open", "")
        expect(sources).to_contain_text("モデル 6 件")
        expect(sources).to_contain_text("モデル 期間内 1 件")
        expect(sources).not_to_contain_text("222")
        expect(sources.locator("ul")).not_to_contain_text("日付確認済み")
        expect(sources.locator("li").filter(has_text="Hugging Face Hub")).to_contain_text(
            "日付確認 未測定"
        )
        expect(sources).not_to_contain_text("この情報源が関わった原稿")
        expect(sources).not_to_contain_text("各情報源で取得した素材から")
        reached_block = review_stage.locator("#insights-initial-reached")
        expect(reached_block).to_contain_text("初回に確認待ちになった原稿の情報源（重複あり）")
        expect(reached_block.locator("li")).to_have_count(1)
        expect(reached_block.locator("li").first).to_contain_text("Hugging Face Hub")
        expect(reached_block.locator("li").first).to_contain_text("3 件")
        expect(reached_block).not_to_contain_text("一部未測定")
        expect(sources.get_by_text("報告 4 件、完了 4 件", exact=False)).to_be_hidden()
        sources.get_by_text("Web検索の操作詳細", exact=True).click()
        expect(sources.get_by_text("報告 4 件、完了 4 件", exact=False)).to_contain_text(
            "API指定 4 回、予約 5 回分"
        )
        expect(page.get_by_role("heading", name="開始からの配信日（1日）")).to_be_visible()
        trend = page.get_by_role("region", name="配信日の推移")
        expect(trend).to_be_visible()
        expect(trend.get_by_role("list", name="現在公開中の推移").locator("li")).to_have_count(1)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        # 6. 開始後の欠測・監視警告・掲載0件・掲載前の区別 ＋ 追加3分類表示・未知キー/0除外
        early_desk.update(
            manual_day="2026-12-21",
            manual_now="2026-12-21T18:03:00+09:00",
            insights={
                **orig_insights,
                "visible_total": 1,
                "days": [
                    empty_shared_day("2026-12-18"),
                    empty_shared_day(
                        "2026-12-19",
                        state="PARTIAL",
                        monitor="CHECK_REQUIRED",
                        monitor_note="選定・原稿作成の一部が完了しませんでした。",
                        published=1,
                        visible=1,
                        drafts=2,
                        approved=1,
                        pipeline=dict(
                            excluded=0,
                            selection_hold=0,
                            deferred=0,
                            generation_hold=1,
                            judge_hold=0,
                            validation_hold=0,
                            check_error=2,
                            passed=1,
                            repaired=0,
                            repaired_passed=0,
                            previous=0,
                        ),
                        fact_replay=dict(drafts=1, approved=1, published=1),
                    ),
                    empty_shared_day(
                        "2026-12-20",
                        state="DONE",
                        monitor="OK",
                        published=0,
                        visible=0,
                        drafts=0,
                        approved=0,
                        zero_reason="承認済みの原稿がありませんでした。",
                        funnel=dict(
                            fetched=25,
                            in_window=20,
                            duplicates=2,
                            merged=18,
                            evidence=10,
                            fresh=8,
                            generated=4,
                            checked=4,
                            drafted=0,
                            judge_hold=0,
                            validation_hold=0,
                        ),
                        source_outcomes=[
                            dict(
                                source_id="durability",
                                display_name="Durability Curve",
                                status="DONE",
                                count=222,
                                unit="MODEL",
                                reached=0,
                                dated_count=None,
                                reason_code=None,
                            )
                        ],
                        discovery_stops={
                            "選定の入力上限": 5,
                            "選定の出力上限": 4,
                            "Hub・既出または初検出の対象外": 4,
                            "照合の出力上限": 3,
                            "鮮度切れ": 2,
                            "作成枠の上限": 0,
                            "未知の停止理由": 9,
                            "出典未確定": -1,
                            "照合不通過": 1.5,
                        },
                    ),
                    empty_shared_day(
                        "2026-12-22",
                        state="DONE",
                        monitor=None,
                        published=None,
                        visible=None,
                        drafts=2,
                        approved=1,
                    ),
                ],
            },
        )
        refresh.click()
        expect(picker).to_have_value("2026-12-22")
        expect(page.get_by_role("heading", name="開始からの配信日（4日）")).to_be_visible()
        expect(result).to_have_attribute("data-tone", "normal")
        expect(result.locator("h3")).to_have_text("次回配信の収集・選定が完了しました")
        expect(result.get_by_role("button", name=re.compile("本日分|原稿一覧へ|情報源へ"))).to_have_count(0)
        expect(result).not_to_contain_text("に要対応が")
        expect(result).to_contain_text("次回配信の準備")
        for text in ("掲載前", "確認前"):
            expect(timeline).to_contain_text(text)
        expect(result).not_to_contain_text("朝の掲載結果を確認できません")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        picker.select_option("2026-12-20")
        expect(result).to_have_attribute("data-tone", "normal")
        for text in (
            "朝の掲載はありませんでした",
            "承認済みの原稿がありませんでした。",
        ):
            expect(result).to_contain_text(text)
        expect(timeline).to_contain_text("正常終了")
        expect(
            timeline.locator("dl div").filter(has_text="07:00 朝の掲載").locator("dd")
        ).to_have_text("0 件")
        expect(sources).to_have_attribute("open", "")
        missing_durability = sources.locator("li").filter(has_text="Durability Curve")
        expect(missing_durability).to_contain_text("期間内件数は未記録")
        expect(missing_durability).not_to_contain_text("222")
        expect(page.get_by_text("参考：製品ニュース探索の詳細（別集計）")).to_have_count(0)
        expect(page.locator("#insights-initial-reached")).to_have_count(0)
        expect(review_stage).not_to_contain_text("全件0")
        stops_details = page.locator("#insights-discovery-stops")
        expect(stops_details).to_be_visible()
        expect(stops_details).not_to_have_attribute("open", "")
        expect(stops_details.locator(":scope > summary")).to_have_text("製品候補の処理状況と停止理由")
        stops_details.locator(":scope > summary").click()
        expect(stops_details).to_have_attribute("open", "")
        expect(stops_details).to_contain_text("②の見送り件数とは合算できません。")
        expect(stops_details.locator("dt")).to_have_text(
            [
                "選定の入力上限",
                "Hub・既出または初検出の対象外",
                "選定の出力上限",
                "照合の出力上限",
                "鮮度切れ",
            ]
        )
        expect(stops_details.locator("dd")).to_have_text(["5 件", "4 件", "4 件", "3 件", "2 件"])
        for excluded in ("作成枠の上限", "未知の停止理由", "出典未確定", "照合不通過", "合計", "%"):
            expect(stops_details).not_to_contain_text(excluded)
        long_row = stops_details.locator("dl div").filter(
            has_text="Hub・既出または初検出の対象外"
        )
        dt_box = long_row.locator("dt").bounding_box()
        dd_box = long_row.locator("dd").bounding_box()
        assert dt_box["x"] + dt_box["width"] <= dd_box["x"]
        assert dt_box["y"] <= dd_box["y"] + dd_box["height"]
        assert dd_box["y"] <= dt_box["y"] + dt_box["height"]
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        picker.select_option("2026-12-19")
        expect(page.locator("#insights-discovery-stops")).to_have_count(0)
        expect(page.get_by_text("選定の入力上限")).to_have_count(0)
        expect(page.get_by_role("region", name="確認・承認の状況")).to_contain_text(
            "補完分（当日の原稿・承認・朝の掲載に含む／二重加算しません）：原稿 1 件・承認済み 1 件・ 朝の掲載 1 件。初回集計には含みません。"
        )
        expect(result).to_have_attribute("data-tone", "critical")
        expect(result).to_contain_text("朝に1件掲載しました")
        expect(timeline).to_contain_text("要確認")
        notice = page.get_by_role("region", name="2026-12-19 日次処理の詳細")
        expect(notice).to_be_visible()
        for text in (
            "選定・原稿作成の一部が完了しませんでした。",
            "原稿の生成に至らず 1 件",
            "照合・再修正が完了せず 2 件",
        ):
            expect(notice).to_contain_text(text)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        picker.select_option("2026-12-18")
        expect(result).to_have_attribute("data-tone", "warn")
        expect(result).to_contain_text("朝の掲載結果を確認できません")
        expect(timeline).to_contain_text("記録なし")
        expect(result).not_to_contain_text("初日の実績はまだありません")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        # 6b. 次回配信表示中に本日分が存在する場合: ボタンは出さず、要対応があるときだけ注意文を表示
        early_desk.update(
            manual_day="2026-12-21",
            manual_now="2026-12-21T18:03:00+09:00",
            insights={
                **orig_insights,
                "visible_total": 1,
                "days": [
                    empty_shared_day(
                        "2026-12-21",
                        state="DONE",
                        monitor="OK",
                        published=1,
                        visible=1,
                        drafts=1,
                        approved=1,
                    ),
                    empty_shared_day(
                        "2026-12-22",
                        state="DONE",
                        monitor=None,
                        published=None,
                        visible=None,
                        drafts=2,
                        pending=2,
                        approved=0,
                    ),
                ],
            },
        )
        refresh.click()
        expect(picker).to_have_value("2026-12-22")
        expect(result.locator("h3")).to_have_text("確認待ちの原稿が2件あります（締切 06:45）")
        expect(result.get_by_role("button", name=re.compile("本日分|原稿一覧へ|情報源へ"))).to_have_count(0)
        expect(result).not_to_contain_text("に要対応が")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        early_desk["insights"] = {
            **early_desk["insights"],
            "days": [
                empty_shared_day(
                    "2026-12-21",
                    state="DONE",
                    monitor="CHECK_REQUIRED",
                    monitor_note="朝の監視で確認が必要です。",
                    published=1,
                    visible=1,
                    drafts=1,
                    approved=1,
                ),
                empty_shared_day(
                    "2026-12-22",
                    state="DONE",
                    monitor=None,
                    published=None,
                    visible=None,
                    drafts=2,
                    pending=2,
                    approved=0,
                ),
            ],
        }
        refresh.click()
        expect(picker).to_have_value("2026-12-22")
        expect(result.locator("h3")).to_have_text("確認待ちの原稿が2件あります（締切 06:45）")
        expect(result.get_by_role("button", name=re.compile("本日分|原稿一覧へ|情報源へ"))).to_have_count(0)
        expect(result).to_contain_text(
            "本日分（2026-12-21）に要対応が 1 件あります。配信日の選択欄から確認してください。"
        )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        picker.select_option("2026-12-21")
        expect(result).not_to_contain_text("に要対応が")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        # 6c. 当日の朝の記録欠測時: バナー内に「最新の結果を取得」ボタンは出さず、上部の「更新」を案内
        early_desk["insights"] = {
            **early_desk["insights"],
            "days": [
                empty_shared_day(
                    "2026-12-21",
                    state="DONE",
                    monitor=None,
                    published=None,
                    visible=None,
                    drafts=1,
                    approved=1,
                ),
            ],
        }
        refresh.click()
        expect(picker).to_have_value("2026-12-21")
        expect(result).to_contain_text(
            "朝の記録が揃っていません。上部の「更新」で確認してください。"
        )
        expect(result.get_by_role("button")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        # 6d. 理由のみの旧記録（source_outcomes 欠落/null）と日付切替リセット
        reason_only_none = empty_shared_day(
            "2026-12-18",
            state="DONE",
            monitor="OK",
            published=0,
            visible=0,
            route_outcomes=None,
            discovery_stops={"照合の出力上限": 1},
        )
        reason_only_none.pop("source_outcomes", None)
        reason_only_unrecorded = empty_shared_day(
            "2026-12-19",
            state="DONE",
            monitor="OK",
            published=0,
            visible=0,
            source_outcomes=None,
            route_outcomes=None,
            discovery_stops={"選定の入力上限": 2},
        )
        no_valid_stops = empty_shared_day(
            "2026-12-20",
            state="DONE",
            monitor="OK",
            published=0,
            visible=0,
            route_outcomes=None,
            discovery_stops={"作成枠の上限": 0, "未知の停止理由": 3},
        )
        no_valid_stops.pop("source_outcomes", None)
        early_desk.update(
            manual_day="2026-12-20",
            manual_now="2026-12-20T08:00:00+09:00",
            insights={
                **orig_insights,
                "visible_total": 0,
                "days": [reason_only_none, reason_only_unrecorded, no_valid_stops],
            },
        )
        refresh.click()
        expect(picker).to_have_value("2026-12-20")
        expect(page.locator("#insights-sources")).to_have_count(0)
        expect(page.get_by_role("region", name="収集")).to_contain_text(
            "情報源ごとの取得記録はありません。"
        )
        expect(page.locator("#insights-discovery-stops")).to_have_count(0)
        expect(page.get_by_role("region", name="収集")).not_to_contain_text("0 件")

        picker.select_option("2026-12-18")
        expect(sources).to_be_visible()
        expect(sources).to_contain_text("情報源ごとの取得記録はありません。")
        stops_details = page.locator("#insights-discovery-stops")
        expect(stops_details).to_have_count(1)
        expect(stops_details).not_to_have_attribute("open", "")
        stops_details.locator(":scope > summary").click()
        expect(stops_details).to_have_attribute("open", "")
        expect(stops_details.locator("dt")).to_have_text(["照合の出力上限"])
        expect(stops_details.locator("dd")).to_have_text(["1 件"])

        picker.select_option("2026-12-19")
        expect(sources).to_contain_text("旧記録のため、当日有効な情報源の一覧を確認できません。")
        stops_details = page.locator("#insights-discovery-stops")
        expect(stops_details).to_have_count(1)
        expect(stops_details).not_to_have_attribute("open", "")
        expect(page.get_by_text("照合の出力上限")).to_have_count(0)
        stops_details.locator(":scope > summary").click()
        expect(stops_details.locator("dt")).to_have_text(["選定の入力上限"])
        expect(stops_details.locator("dd")).to_have_text(["2 件"])
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        # 7. sharedDaily で6日（< 7境界）から7日到達時の「直近の7配信日」「7日推移」への切替
        early_desk.update(
            manual_day="2026-12-23",
            manual_now="2026-12-23T08:00:00+09:00",
            insights={
                **orig_insights,
                "visible_total": 6,
                "days": [
                    empty_shared_day(
                        f"2026-12-{18 + i:02d}",
                        state="DONE",
                        monitor="OK",
                        published=1,
                        visible=1,
                        drafts=1,
                        approved=1,
                    )
                    for i in range(6)
                ],
            },
        )
        refresh.click()
        expect(page.get_by_role("heading", name="開始からの配信日（6日）")).to_be_visible()
        expect(page.get_by_role("region", name="配信日の推移")).to_be_visible()
        expect(page.get_by_role("region", name="7日推移")).to_have_count(0)
        expect(page.get_by_role("list", name="現在公開中の推移").locator("li")).to_have_count(6)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        early_desk.update(
            manual_day="2026-12-24",
            manual_now="2026-12-24T08:00:00+09:00",
            insights={
                **orig_insights,
                "visible_total": 7,
                "days": [
                    empty_shared_day(
                        f"2026-12-{18 + i:02d}",
                        state="DONE",
                        monitor="OK",
                        published=1,
                        visible=1,
                        drafts=1,
                        approved=1,
                    )
                    for i in range(7)
                ],
            },
        )
        refresh.click()
        expect(page.get_by_role("heading", name="直近の7配信日")).to_be_visible()
        expect(page.get_by_role("region", name="7日推移")).to_be_visible()
        expect(page.get_by_role("region", name="配信日の推移")).to_have_count(0)
        expect(page.get_by_role("list", name="現在公開中の7日推移").locator("li")).to_have_count(7)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if posts_before is not None:
            assert len(posts) == posts_before
        early_desk.update(manual_day=orig_day, manual_now=orig_now, insights=orig_insights)
        refresh.click()
    finally:
        early_desk.update(manual_day=orig_day, manual_now=orig_now, insights=orig_insights)


def _assert_twenty_page_ids(
    page1_ids: list[str], page2_ids: list[str], expected_ids: set[str]
) -> None:
    assert len(page1_ids) == 10 and len(page2_ids) == 10, (
        f"Expected 10+10 items, got {len(page1_ids)}+{len(page2_ids)}"
    )
    assert len(set(page1_ids)) == 10, f"Duplicate ID inside page 1: {page1_ids}"
    assert len(set(page2_ids)) == 10, f"Duplicate ID inside page 2: {page2_ids}"
    assert set(page1_ids).isdisjoint(set(page2_ids)), (
        f"Duplicate ID across pages: {set(page1_ids) & set(page2_ids)}"
    )
    assert (set(page1_ids) | set(page2_ids)) == expected_ids, (
        "20-ID union mismatch: "
        f"missing={expected_ids - (set(page1_ids) | set(page2_ids))} "
        f"extra={(set(page1_ids) | set(page2_ids)) - expected_ids}"
    )


def _assert_dl_pair(container, label: str, expected_value: str) -> None:
    dt = container.locator("dl > div > dt").get_by_text(label, exact=True)
    expect(dt).to_have_count(1)
    expect(dt).to_be_visible()
    expect(dt).to_have_text(label)
    dd = dt.locator("..").locator("dd")
    expect(dd).to_have_count(1)
    expect(dd).to_be_visible()
    expect(dd).to_have_text(expected_value)


def check_shared_daily_twenty_boundary(page, posts, early_desk):
    posts_before = len(posts)
    orig_articles = list(early_desk["articles"])
    orig_insights = early_desk["insights"]
    orig_day = early_desk["manual_day"]
    orig_now = early_desk["manual_now"]
    menu = page.get_by_role("group", name="運営メニュー")
    refresh = page.get_by_role("button", name="更新", exact=True)

    def make_draft(rank: int, state: str = "READY") -> dict:
        return dict(
            DRAFT,
            id=f"{rank:064x}",
            version=1,
            date="2026-12-20",
            state=state,
            editable=state == "READY",
            release_granted=rank % 2 == 0,
            title=f"確認待ち境界テスト [{rank:02d}]",
            judge="pass",
            question=None,
        )

    def make_insights(drafts_count: int) -> dict:
        return {
            **orig_insights,
            "days": [
                dict(empty_shared_day("2026-12-19"), state="DONE", monitor="OK", published=1),
                dict(
                    empty_shared_day("2026-12-20"),
                    state="DONE",
                    monitor=None,
                    published=None,
                    drafts=drafts_count,
                    approved=0,
                    pending=20,
                    pipeline=dict(
                        excluded=2,
                        selection_hold=0,
                        deferred=0,
                        generation_hold=0,
                        judge_hold=1,
                        validation_hold=0,
                        check_error=0,
                        passed=7,
                        repaired=0,
                        repaired_passed=0,
                        previous=0,
                    ),
                ),
            ],
        }

    all_drafts = [make_draft(i, "READY") for i in range(1, 22)]
    id_by_title = {art["title"]: art["id"] for art in all_drafts}

    def collect_visible_ids(expected_count: int) -> list[str]:
        titles = page.locator('details[name="active-draft"]:visible > summary strong')
        expect(titles).to_have_count(expected_count)
        for i in range(expected_count):
            expect(titles.nth(i)).to_be_visible()
        raw_titles = titles.all_inner_texts()
        return [id_by_title[t] for t in raw_titles]

    def collect_two_pages() -> tuple[list[str], list[str]]:
        expect(page.get_by_text("1–10 / 20件", exact=True)).to_be_visible()
        p1_ids = collect_visible_ids(10)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        pager = page.get_by_role("navigation", name="原稿のページ送り")
        pager.get_by_role("button", name="次へ").click()
        expect(page.get_by_text("11–20 / 20件", exact=True)).to_be_visible()
        p2_ids = collect_visible_ids(10)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        pager.get_by_role("button", name="前へ").click()
        expect(page.get_by_text("1–10 / 20件", exact=True)).to_be_visible()
        return p1_ids, p2_ids

    try:
        # 1. 確認待ち 20 件（ID 1..20）を 10+10 で表示し、重複・欠落 0 件を確認
        early_desk["manual_day"] = "2026-12-19"
        early_desk["manual_now"] = "2026-12-19T18:03:00+09:00"
        early_desk["articles"][:] = [make_draft(i, "READY") for i in range(1, 21)]
        early_desk["insights"] = make_insights(drafts_count=20)
        refresh.click()
        menu.get_by_role("button", name="原稿", exact=True).click()
        groups = page.get_by_role("group", name="原稿の状態")
        expect(groups.get_by_role("button", name="確認待ち 20")).to_be_visible()
        expect(groups.get_by_role("button", name="非掲載 0")).to_be_visible()
        expect(groups.get_by_role("button", name="すべて 20")).to_be_visible()
        p1_ids, p2_ids = collect_two_pages()
        _assert_twenty_page_ids(p1_ids, p2_ids, {f"{i:064x}" for i in range(1, 21)})

        # 2. 別 GET 応答: 却下済み 1 件（ID 1）＋既存 19 件（ID 2..20）＋新規補充 1 件（ID 21）
        # （実操作の補充を証明するものではなく、別応答での境界表示を確認）
        early_desk["articles"][:] = [make_draft(1, "REJECTED")] + [
            make_draft(i, "READY") for i in range(2, 22)
        ]
        early_desk["insights"] = make_insights(drafts_count=21)
        refresh.click()
        expect(groups.get_by_role("button", name="確認待ち 20")).to_be_visible()
        expect(groups.get_by_role("button", name="非掲載 1")).to_be_visible()
        expect(groups.get_by_role("button", name="すべて 21")).to_be_visible()
        p1_ids, p2_ids = collect_two_pages()
        _assert_twenty_page_ids(p1_ids, p2_ids, {f"{i:064x}" for i in range(2, 22)})
        groups.get_by_role("button", name="非掲載 1").click()
        expect(page.get_by_text("1–1 / 1件", exact=True)).to_be_visible()
        rejected_ids = collect_visible_ids(1)
        assert rejected_ids == [f"{1:064x}"], f"Unexpected rejected IDs: {rejected_ids}"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        groups.get_by_role("button", name="確認待ち 20").click()
        expect(page.get_by_text("1–10 / 20件", exact=True)).to_be_visible()

        # 3. 初回の照合通過 7 件と現在の確認待ち 20 件（配信分原稿 21 件）を見出しと組で区別
        menu.get_by_role("button", name="運転実績", exact=True).click()
        picker = page.get_by_label("配信日", exact=True)
        expect(picker).to_have_value("2026-12-20")
        expect(
            page.get_by_role("heading", name="確認待ちの原稿が20件あります（締切 06:45）")
        ).to_be_visible()
        stage2 = page.locator("#insights-pipeline")
        _assert_dl_pair(stage2, "照合に回した原稿", "8 件")
        _assert_dl_pair(stage2, "照合通過", "7 件")
        expect(stage2).not_to_contain_text("20 件")
        stage3 = page.locator("#insights-stage-review")
        _assert_dl_pair(stage3, "確認待ち", "20 件")
        _assert_dl_pair(stage3, "この配信分の原稿", "21 件")
        expect(stage3).not_to_contain_text("7 件")
        expect(page.get_by_text("ここからは、この配信分の全原稿の現在の状態")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert len(posts) == posts_before
    finally:
        early_desk["articles"][:] = orig_articles
        early_desk["insights"] = orig_insights
        early_desk["manual_day"] = orig_day
        early_desk["manual_now"] = orig_now
        if not page.is_closed():
            refresh.click()
            menu.get_by_role("button", name="原稿", exact=True).click()
            ready_tab = page.get_by_role("group", name="原稿の状態").get_by_role("button").first
            if ready_tab.get_attribute("aria-pressed") != "true":
                ready_tab.click()
            menu.get_by_role("button", name="運転実績", exact=True).click()
            expect(page.get_by_label("配信日", exact=True)).to_have_value("2026-12-20")


def check_shared_daily_collect_cleanup_83(page, early_desk, posts):
    posts_before = len(posts)
    orig_insights = early_desk["insights"]
    orig_day = early_desk["manual_day"]
    orig_now = early_desk["manual_now"]
    refresh = page.get_by_role("button", name="更新", exact=True)
    picker = page.get_by_label("配信日", exact=True)
    long_name = "Google Cloud Vertex AI Agent Builder 公式リリースノート（日本語・英語統合）"

    try:
        unrecorded_day = empty_shared_day(
            "2026-12-20",
            state="DONE",
            monitor="OK",
            published=0,
            visible=0,
            source_outcomes=None,
            route_outcomes=None,
        )
        none_day = empty_shared_day(
            "2026-12-19",
            state="DONE",
            monitor="OK",
            published=0,
            visible=0,
            route_outcomes=None,
            discovery_stops={"照合不通過": 1},
        )
        none_day.pop("source_outcomes", None)
        early_desk.update(
            manual_day="2026-12-25",
            manual_now="2026-12-25T18:03:00+09:00",
            insights={
                **orig_insights,
                "visible_total": 2,
                "days": [
                    none_day,
                    unrecorded_day,
                    empty_shared_day(
                        "2026-12-21",
                        state="DONE",
                        monitor="OK",
                        published=0,
                        visible=0,
                        source_outcomes=None,
                        durability_dated_count=0,
                        route_outcomes=dict(
                            durability=dict(status="DONE", count=222, reason=""),
                            hf_hub=dict(status="PARTIAL", count=2, reason="TEMPORARY_FAILURE"),
                        ),
                    ),
                    empty_shared_day(
                        "2026-12-22",
                        state="DONE",
                        monitor="OK",
                        published=0,
                        visible=0,
                        source_outcomes=[],
                    ),
                    empty_shared_day(
                        "2026-12-23",
                        state="DONE",
                        monitor="OK",
                        published=0,
                        visible=0,
                        source_outcomes=[
                            dict(
                                source_id="arxiv",
                                display_name="arXiv",
                                status="DONE",
                                count=2,
                                unit="PAPER",
                                reached=0,
                                dated_count=2,
                                reason_code=None,
                            ),
                            dict(
                                source_id="web_search.en",
                                display_name="Web検索（英語）",
                                status="FAILED",
                                count=None,
                                unit="SEARCH_RESULT",
                                reached=None,
                                dated_count=None,
                                reason_code="TEMPORARY_FAILURE",
                            ),
                            dict(
                                source_id="k8s",
                                display_name="Kubernetes",
                                status="NOT_RUN",
                                count=None,
                                unit="UPDATE",
                                reached=None,
                                dated_count=None,
                                reason_code=None,
                            ),
                            dict(
                                source_id="dc",
                                display_name="The Durability Curve",
                                status="UNRECORDED",
                                count=None,
                                unit="MODEL",
                                reached=None,
                                dated_count=None,
                                reason_code=None,
                            ),
                        ],
                    ),
                    empty_shared_day(
                        "2026-12-24",
                        state="DONE",
                        monitor="OK",
                        published=0,
                        visible=0,
                        source_outcomes=[
                            dict(
                                source_id="arxiv",
                                display_name="arXiv",
                                status="DONE",
                                count=1,
                                unit="PAPER",
                                reached=0,
                                dated_count=1,
                                reason_code=None,
                            ),
                            dict(
                                source_id="hf_hub",
                                display_name="Hugging Face Hub",
                                status="PARTIAL",
                                count=2,
                                unit="MODEL",
                                reached=None,
                                dated_count=None,
                                reason_code="TEMPORARY_FAILURE",
                            ),
                        ],
                    ),
                    empty_shared_day(
                        "2026-12-25",
                        state="PARTIAL",
                        monitor="OK",
                        published=1,
                        visible=1,
                        drafts=3,
                        pending=1,
                        approved=1,
                        source_outcomes=[
                            dict(
                                source_id="cloud_notes",
                                display_name=long_name,
                                status="DONE",
                                count=4,
                                unit="UPDATE",
                                reached=2,
                                dated_count=4,
                                reason_code=None,
                            ),
                            dict(
                                source_id="hf_hub",
                                display_name="Hugging Face Hub",
                                status="PARTIAL",
                                count=3,
                                unit="MODEL",
                                reached=None,
                                dated_count=2,
                                reason_code="TEMPORARY_FAILURE",
                            ),
                            dict(
                                source_id="web_search.en",
                                display_name="Web検索（英語）",
                                status="FAILED",
                                count=None,
                                unit="SEARCH_RESULT",
                                reached=1,
                                dated_count=None,
                                reason_code="TEMPORARY_FAILURE",
                            ),
                            dict(
                                source_id="bulletin.gcp",
                                display_name="Google Cloud 全製品",
                                status="HELD",
                                count=None,
                                unit="UPDATE",
                                reached=None,
                                dated_count=None,
                                reason_code="INVALID_RESPONSE",
                            ),
                        ],
                        discovery_stops={
                            "照合不通過": 4,
                            "原稿生成の出力上限": 2,
                            "作成枠の上限": 0,
                            "未知キー": 9,
                        },
                    ),
                ],
            },
        )
        refresh.click()
        expect(picker).to_have_value("2026-12-25")

        # 2026-12-25: mixed positive + unmeasured, non-acquired positive, long name wrapping, discovery_stops
        sources = page.locator("#insights-sources")
        if sources.get_attribute("open") is not None:
            sources.locator(":scope > summary").click()
        expect(sources).not_to_have_attribute("open", "")
        expect(sources.locator(":scope > summary")).to_have_text(
            "情報源の取得状況（失敗あり・見送りあり・一部取得あり）"
        )
        attention = page.get_by_role("region", name="確認・対応する項目")
        attention.get_by_role("button", name="情報源へ").first.click()
        expect(sources).to_have_attribute("open", "")
        expect(sources.locator(":scope > summary")).to_be_focused()
        expect(sources).to_contain_text("更新項目 4 件（直近7日・処理済みを含む）")
        expect(sources).to_contain_text("日付確認済み 2 件")
        expect(sources).not_to_contain_text("この情報源が関わった原稿")

        stops_details = page.locator("#insights-discovery-stops")
        expect(stops_details).not_to_have_attribute("open", "")
        expect(stops_details.locator(":scope > summary")).to_have_text("製品候補の処理状況と停止理由")
        stops_details.locator(":scope > summary").click()
        expect(stops_details).to_contain_text("②の見送り件数とは合算できません。")
        expect(stops_details.locator("dt")).to_have_text(["照合不通過", "原稿生成の出力上限"])
        expect(stops_details.locator("dd")).to_have_text(["4 件", "2 件"])
        expect(stops_details).not_to_contain_text("作成枠の上限")
        expect(stops_details).not_to_contain_text("未知キー")

        reached = page.locator("#insights-stage-review #insights-initial-reached")
        expect(reached).to_contain_text("初回に確認待ちになった原稿の情報源（重複あり）")
        expect(reached).to_contain_text(long_name)
        expect(reached).to_contain_text("Web検索（英語）")
        expect(reached).to_contain_text("一部未測定")
        expect(reached).to_contain_text(
            "発見経路別の初回実績です（現在値・②の通過数・根拠出典の内訳ではなく、経路間で合算しません）。"
        )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        layout = page.evaluate("""() => {
          const block = document.querySelector('#insights-initial-reached');
          const bRect = block.getBoundingClientRect();
          const items = Array.from(block.querySelectorAll('li')).map((el) => {
            const r = el.getBoundingClientRect();
            return {
              text: el.textContent,
              left: r.left,
              right: r.right,
              top: r.top,
              bottom: r.bottom,
              overflow: el.scrollWidth > el.clientWidth + 1,
            };
          });
          return { bRight: bRect.right, items };
        }""")
        assert len(layout["items"]) == 3, layout
        for item in layout["items"]:
            assert not item["overflow"], item
            assert item["right"] <= layout["bRight"] + 1, (item, layout["bRight"])
        prev_item, partial_item = layout["items"][-2], layout["items"][-1]
        overlaps = (
            partial_item["left"] < prev_item["right"] - 1
            and prev_item["left"] < partial_item["right"] - 1
            and partial_item["top"] < prev_item["bottom"] - 1
            and prev_item["top"] < partial_item["bottom"] - 1
        )
        assert not overlaps, layout

        # 2026-12-24: no positive + PARTIAL null -> 未測定
        picker.select_option("2026-12-24")
        expect(sources.locator(":scope > summary")).to_have_text(
            "情報源の取得状況（一部取得あり）"
        )
        expect(reached).to_be_visible()
        expect(reached).to_contain_text("未測定")
        expect(reached).not_to_contain_text("一部未測定")

        # 2026-12-23: DONE 0 + FAILED/NOT_RUN/UNRECORDED null -> omitted, no 全件0
        picker.select_option("2026-12-23")
        expect(sources.locator(":scope > summary")).to_have_text(
            "情報源の取得状況（失敗あり）"
        )
        expect(page.locator("#insights-initial-reached")).to_have_count(0)
        expect(page.locator("#insights-stage-review")).not_to_contain_text("全件0")
        for status_text in ("取得失敗", "未実行", "未記録"):
            expect(sources).to_contain_text(status_text)

        # 2026-12-22: structured empty array []
        picker.select_option("2026-12-22")
        expect(sources.locator(":scope > summary")).to_have_text(
            "情報源の取得状況（有効な情報源なし）"
        )
        expect(sources.locator(":scope > summary")).not_to_contain_text("異常なし")
        expect(sources).to_contain_text("この配信日に有効な情報源はありませんでした。")
        expect(page.locator("#insights-initial-reached")).to_have_count(0)

        # 2026-12-21: legacy route_outcomes + durability 0
        picker.select_option("2026-12-21")
        expect(sources.locator(":scope > summary")).to_have_text(
            "情報源の取得状況（旧記録・一部取得あり）"
        )
        expect(sources).to_contain_text("期間内 0 件")
        expect(sources).to_contain_text(
            "旧記録のため、一部経路の内訳・単位・初回に確認待ちになった原稿数は記録されていません。"
        )
        expect(page.locator("#insights-initial-reached")).to_have_count(0)

        # 2026-12-20: unrecorded (source_outcomes=None, route_outcomes=None)
        picker.select_option("2026-12-20")
        expect(sources.locator(":scope > summary")).to_have_text("情報源の取得状況（未記録）")
        expect(sources).to_contain_text("旧記録のため、当日有効な情報源の一覧を確認できません。")
        expect(page.locator("#insights-initial-reached")).to_have_count(0)

        # 2026-12-19: none (no source_outcomes key, discovery_stops reset to closed)
        picker.select_option("2026-12-19")
        expect(sources.locator(":scope > summary")).to_have_text("情報源の取得状況（記録なし）")
        expect(sources).to_contain_text("情報源ごとの取得記録はありません。")
        stops_details = page.locator("#insights-discovery-stops")
        expect(stops_details).not_to_have_attribute("open", "")
        stops_details.locator(":scope > summary").click()
        expect(stops_details.locator("dt")).to_have_text(["照合不通過"])
        expect(stops_details.locator("dd")).to_have_text(["1 件"])
        expect(page.locator("#insights-initial-reached")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert len(posts) == posts_before
    finally:
        early_desk["insights"] = orig_insights
        early_desk["manual_day"] = orig_day
        early_desk["manual_now"] = orig_now
        refresh.click()


def check_shared_daily(page, posts, confirmations, early_desk, shared_state=None):
    expect(page.locator(".mast time")).to_have_attribute("datetime", "2026-12-19")
    expect(page.locator(".result-count .fresh")).to_have_text("今日の新着 1件")
    expect(page.get_by_role("button", name="過去の原稿へ")).to_have_count(0)
    page.get_by_role("button", name="使い方").click()
    expect(page.get_by_role("dialog")).to_contain_text("手動運転の利用状況")
    page.get_by_role("button", name="閉じる").click()
    page.get_by_role("link", name="手動運転の掲載記事").click()
    check_optional(page)
    page.get_by_role("radio").nth(0).click()
    page.get_by_role("radio").nth(4).click()
    page.get_by_role("button", name="採点して解説を読む").click()
    expect(page.get_by_text("検証の根拠")).to_be_visible()
    page.get_by_role("button", name="運営画面へ").click()
    expect(page.get_by_text("手動運転　仮想日 2026-12-19 18:03", exact=False)).to_be_visible()
    menu = page.get_by_role("group", name="運営メニュー")
    expect(menu.get_by_role("button")).to_have_text(["原稿", "運転実績", "AI評価", "情報源", "設定"])
    expect(page.get_by_role("button", name="試読", exact=True)).to_have_count(0)
    expect(page.locator("#metrics dt").filter(has_text="定期実行")).to_have_count(0)
    posts_before_settings = len(posts)
    menu.get_by_role("button", name="設定", exact=True).click()
    settings = page.get_by_role("region", name="この運転で参照する許可設定（実時刻基準）")
    expect(settings).to_be_visible()
    expect(settings).to_contain_text("この運転で参照する許可設定（実時刻基準）")
    expect(settings).to_contain_text("設定上の利用期限　2026-12-28 00:00:00 JST")
    expect(settings).to_contain_text("設定上の1日総上限　$3.500000")
    expect(settings).to_contain_text("有効（一時停止・失効なし・期限内）")
    expect(settings).to_contain_text("取得時点の状態です。定期実行の稼働状態は示しません。")
    expect(settings).not_to_contain_text("手動運転中は定期実行されません。")
    expect(settings).to_contain_text("定期実行の環境フラグ（LIVE_ENABLED）　有効")
    expect(settings.get_by_role("button", name="一時停止する")).to_be_disabled()
    expect(settings.locator("form")).to_have_count(0)
    expect(settings).not_to_contain_text("運転と費用の記録")
    expect(settings).not_to_contain_text("要照合の記録を反映")
    assert len(posts) == posts_before_settings
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    # Cost breakdown shows virtual day vs real-date ceiling distinction
    compact = page.get_by_role("button", name="集計・費用")
    if compact.is_visible() and compact.get_attribute("aria-expanded") == "false":
        compact.click()
    page.get_by_role("button", name="本日のAPI費用 · 内訳").click()
    costs = page.get_by_role("region", name="API費用の内訳")
    expect(costs).to_contain_text("日額上限（実日付基準）")
    expect(costs).to_contain_text("費用の集計日（2026-12-19）が仮想日の場合があり")
    assert len(posts) == posts_before_settings
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="本日のAPI費用 · 閉じる").click()
    if compact.is_visible() and compact.get_attribute("aria-expanded") == "true":
        compact.click()
    # Legacy API response omitting settings_snapshot never reuses previous values
    saved_snapshot = early_desk.pop("settings_snapshot")
    page.get_by_role("button", name="更新", exact=True).click()
    expect(settings).to_contain_text("取得できませんでした（未対応のAPI応答または未記録）")
    expect(settings).not_to_contain_text("$3.500000")
    expect(settings).not_to_contain_text("2026-12-28")
    early_desk["settings_snapshot"] = saved_snapshot
    # Restore normal response and confirm values reappear before testing 409 denial
    page.get_by_role("button", name="更新", exact=True).click()
    expect(settings).to_contain_text("設定上の1日総上限　$3.500000")
    expect(settings).to_contain_text("設定上の利用期限　2026-12-28 00:00:00 JST")
    # 409 denial clears previous settings instead of keeping stale values
    if shared_state is not None:
        shared_state["desk_status"] = 409
        page.get_by_role("button", name="更新", exact=True).click()
        expect(page.get_by_role("region", name="この運転で参照する許可設定（実時刻基準）")).to_have_count(0)
        expect(page.get_by_text("$3.500000")).to_have_count(0)
        shared_state["desk_status"] = 200
        page.get_by_role("button", name="更新", exact=True).click()
        expect(menu.get_by_role("button", name="設定", exact=True)).to_be_visible()
    assert len(posts) == posts_before_settings
    menu.get_by_text("運転実績").click()
    expect(page.get_by_label("収集日", exact=True)).to_have_count(0)
    picker = page.get_by_label("配信日", exact=True)
    expect(picker).to_have_value("2026-12-20")
    result = page.get_by_role("region", name="配信の状況")
    expect(page.get_by_role("region", name="掲載と監視")).to_contain_text("掲載前")
    picker.select_option("2026-12-19")
    expect(result).to_contain_text("朝に1件掲載しました")
    usage = page.get_by_role("region", name="読者の利用状況（全期間）")
    expect(usage.locator("dd")).to_have_text(["1 回", "1 回"])
    expect(usage).to_contain_text("本人の閲覧と回答")
    check_shared_daily_insights(page, early_desk, posts)
    check_shared_daily_twenty_boundary(page, posts, early_desk)
    check_shared_daily_collect_cleanup_83(page, early_desk, posts)
    assert len(posts) == posts_before_settings
    menu.get_by_text("AI評価").click()
    expect(page.get_by_role("region", name="AIが見送った論文の確認")).to_be_visible()
    menu.get_by_text("情報源").click()
    expect(page.get_by_text("ニュース候補", exact=False).first).to_be_visible()
    expect(page.get_by_text("情報源を追加")).to_have_count(0)

    menu.get_by_text("原稿").click()
    row = page.locator('details[name="active-draft"]').first
    row.locator("summary").first.click()
    expect(page.get_by_text("原稿作成・掲載の許可を撤回")).to_have_count(0)
    provenance = row.get_by_label("発見経路と根拠の出典")
    expect(provenance).to_contain_text("arXiv・Web検索（日本語）")
    expect(provenance).to_contain_text("公式リリース")
    expect(provenance).to_contain_text("出典 1")
    row.get_by_text("設問を編集", exact=True).click()
    row.locator('textarea[name="rationale"]').fill("出典に照らした解説")
    row.get_by_label("変更理由").last.fill("根拠を追記")
    # 409 conflict on article edit preserves unsaved inputs without clearing the desk
    page.route("**/api/admin/edit", lambda r: r.fulfill(status=409), times=1)
    row.get_by_role("button", name="変更を保存").click()
    expect(page.get_by_text("状態が変わりました。最新の情報に更新してから操作してください。")).to_be_visible()
    expect(row.locator('textarea[name="rationale"]')).to_have_value("出典に照らした解説")
    expect(row.get_by_label("変更理由").last).to_have_value("根拠を追記")
    row.get_by_role("button", name="変更を保存").click()
    expect(page.get_by_text("更新しました。")).to_be_visible()
    path, data = posts[-1]
    assert path == "/api/admin/edit" and data["kind"] == "question"
    assert data["changes"]["rationale"] == "出典に照らした解説" and data["reason"] == "根拠を追記"
    row.locator("summary").first.click()
    rewrite = row.get_by_role("button", name="差し戻し", exact=True)
    expect(rewrite).to_be_disabled()
    row.get_by_label("判断の理由").fill("対象を明記")
    rewrite.click()
    expect(row).to_contain_text("承認用の記事")
    assert "対象を明記" in confirmations[-1] and "Gemini" in confirmations[-1]
    path, data = posts[-1]
    assert path == "/api/admin/decision" and data["action"] == "rewrite"
    assert data["version"] == 4 and data["reason"] == "対象を明記" and data["confirmed"]
    row.locator("summary").first.click()
    row.get_by_label("判断の理由").fill("照合済み")
    row.get_by_role("checkbox").check()
    row.get_by_role("button", name="記事と設問を承認").click()
    expect(page.get_by_text("確認待ちの原稿はありません")).to_be_visible()
    assert posts[-1][1]["action"] == "approve_both" and posts[-1][1]["reason"] == "照合済み"
    page.get_by_role("button", name="← 記事一覧へ").click()
    expect(page.locator(".story-card")).to_have_count(2)
    expect(page.locator(".mast time")).to_have_attribute("datetime", "2026-12-19")


def check(browser, out, role, width, *, early=False, preview=False, manual=False, shared=False):
    manual_reports = []
    manual_decisions = []
    page = browser.new_page(offline=True, viewport={"width": width, "height": 800})
    page.set_default_timeout(4500)
    errors, posts, reads = [], [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    confirmations = []

    def accept(dialog):
        confirmations.append(dialog.message)
        dialog.accept()

    page.on("dialog", accept)

    discovery_enabled = early and not preview
    early_desk = dict(
        DESK,
        early=True,
        discovery_enabled=discovery_enabled,
        control=dict(DESK["control"], source="arXiv cs.IR"),
    )
    inspection = dict(
        day="2026-12-17",
        status="pending",
        excluded=5,
        deferred=2,
        item=dict(
            id="f" * 64,
            version=2,
            priority=True,
            title="架空の情報検索研究",
            reason="講義で扱う評価条件との接点が弱い",
            url="https://arxiv.org/abs/2612.90001v1",
        ),
        result=None,
        totals=dict(targets=1, checked=0, mistaken=0, seconds=0),
    )
    inspection["entries"] = [dict(day=inspection["day"], item=inspection["item"], result=None)]
    inspection.update(day="2026-12-22", status="waiting", item=None, selection_alert=None)
    early_desk["inspection"] = inspection
    archive = dict(
        DESK,
        preview=True,
        insights=None,
        articles=[dict(DRAFT, state="PREVIEW", editable=False, title="過去の原稿")],
        control=None,
    )
    empty = dict(items=[], status="EMPTY", next_cursor=None, updated_at=None)
    product = dict(
        DRAFT,
        id="b" * 64,
        title="架空の製品記事",
        source="架空の研究所",
        url={320: CLOUD_PAGE, 390: CLOUD_PAGE + "/other", 1180: MATCH["url"]}[width],
        original_title="Sky 1.0 Release",
        editable=False,
        state={320: "READY", 390: "REJECTED", 1180: "PUBLISHED"}[width],
        release_granted=True,
        judge="pass",
        flags=[],
    )
    feature = dict(
        body=STORY,
        id="f" * 64,
        name="製品例",
        listed="2026-12-17",
        date="2026-12-14",
        route="取得経路",
        primary=6,
        sources={"例": HOME},
        article=dict(title="製品の特集例", summary="説明"),
        q=dict(situation="どの方法？", choices=["甲", "乙", "丙"], reasons=["一", "二", "三"]),
    )
    marks = dict(answer=[0, 1], rationale="検証の根拠", conditions=["例甲", "例乙", "例丙"])
    if product["state"] == "PUBLISHED":
        product.update(question={**feature["q"], **marks}, can_schedule_question=True)
    lesson = dict(explanation="講義と関連", focus="要点", discussion="討論")
    paper = dict(
        entry_id="c" * 64,
        entry_version="e" * 64,
        title="論文の例",
        summary="試験",
        primary=4,
        related=[],
        date="2026-12-17",
    )
    published = []
    page_papers, cursors = [], []
    daily_desk = dict(DESK, articles=[*DESK["articles"], product])
    # This morning and the preceding morning warned. The newest issue is tomorrow.
    for desk in [early_desk, daily_desk]:
        desk["metrics"] = dict(
            DESK["metrics"], last_monitor="CHECK_REQUIRED", monitor_day="2027-02-08"
        )
        if desk is early_desk:
            desk["metrics"].update(views=0, answers=0)
        days = [d.copy() for d in DESK["insights"]["days"]]
        days[3].update(
            drafts=0,
            approved=0,
            published=None,
            visible=None,
            monitor=None,
            received=0,
            eligible=0,
            related=0,
            held=0,
            funnel=dict(
                fetched=276, merged=50, evidence=0, fresh=0, generated=0, checked=0, drafted=0
            ),
            discovery_stops={
                "Hub・その他の新着を確認": 22,
                "Hub・既出または初検出の対象外": 15,
                "利用許可・資料の確認待ち": 7,
                "公式リンク候補・資料の確認待ち": 3,
                "既出・対象外": 2,
                "Hub・登録企業の新着を確認": 1,
            },
        )
        days[-3]["monitor"] = "CHECK_REQUIRED"
        days[-2].update(
            monitor="CHECK_REQUIRED",
            state="PARTIAL",
            monitor_note="選定・原稿作成の一部が完了しませんでした。",
        )
        days[-1]["monitor"] = None
        desk["insights"] = dict(DESK["insights"], days=days)

    if shared:
        # A published quiz and tomorrow's review queue are independent.
        feature.update(listed="2026-12-19", article=dict(title="手動運転の掲載記事", summary="説明"))
        published.append(feature)
        flags = dict(manual_day=feature["listed"], shared_daily=True, private_features=True)
        tomorrow = dict(DRAFT, date="2026-12-20", question={**feature["q"], **marks}, judge="pass")
        early_desk.update(
            **flags,
            manual_now="2026-12-19T18:03:00+09:00",
            control=None,
            settings_snapshot=dict(
                until="2026-12-28T00:00:00+09:00",
                limit_micro_usd=3_500_000,
                enabled=True,
                live=True,
            ),
            articles=[
                dict(tomorrow, returnable=True, release_granted=True),
                dict(tomorrow, id="5" * 64, title="承認用の記事"),
            ],
        )
        shared_state = dict(desk_status=200)
        early_desk["metrics"].update(
            last_monitor="OK",
            monitor_day=feature["listed"],
            published=1,
            budget_status=None,
        )
        days = early_desk["insights"]["days"]
        days[:] = [
            dict(days[0], day="2026-12-19", published=1),
            dict(days[1], day="2026-12-20", monitor=None, published=None),
        ]

    def route(r):
        req = r.request
        u = urlsplit(req.url)
        if req.url.startswith(AUTH + "/oauth2/authorize?"):
            q = parse_qs(u.query)
            assert q["redirect_uri"] == [HOME] and q["code_challenge_method"] == ["S256"]
            back = HOME + "?" + urlencode(dict(state=q["state"][0], code="ok"))
            return r.fulfill(content_type="text/html", body=f'<a href="{back}">Confirm</a>')
        if req.url == AUTH + "/oauth2/token":
            return r.fulfill(
                headers={"Access-Control-Allow-Origin": HOME.rstrip("/")},
                json=dict(token_type="Bearer", access_token="synthetic", expires_in=900),
            )
        if not req.url.startswith(HOME):
            return r.abort()
        path = u.path
        if path == "/owner.json":
            return r.fulfill(json=dict(login=AUTH, client="synthetic"))
        if path.startswith("/api/"):
            assert req.headers["authorization"] == "Bearer synthetic"
            assert "sample-" not in req.url
            if shared:
                if path == "/api/v1/session":
                    return r.fulfill(json=dict(role="operator", **flags))
                if path == "/api/admin/desk":
                    if shared_state["desk_status"] != 200:
                        return r.fulfill(status=shared_state["desk_status"], json=dict(ok=False))
                    return r.fulfill(json=early_desk)
                if path == "/api/admin/costs":
                    return r.fulfill(json=dict(COSTS, day="2026-12-19"))
                if path == DISCOVERY:
                    return r.fulfill(json=dict(
                        CANDIDATES, can_register=False, can_draft=False,
                        draft_until=None, rules_until=None, next_at=None,
                    ))
                if path in ("/api/admin/edit", "/api/admin/decision"):
                    posts.append((path, req.post_data_json))
                    rows = early_desk["articles"]
                    assert rows[0]["id"] == req.post_data_json["id"]
                    if path == "/api/admin/edit":
                        rows[0].update(version=4, question=req.post_data_json["changes"])
                    else:
                        rows.pop(0)
                    return r.fulfill(json=dict(ok=True))
                assert path in {
                    "/api/v1/news", "/api/v1/news/" + feature["id"],
                    "/api/v1/practice/" + "b" * 64 + "/answers",
                }
                if path.endswith("/answers"):
                    early_desk["metrics"]["answers"] += 1
                elif path.endswith(feature["id"]):
                    early_desk["metrics"]["views"] += 1
            if manual:
                if path == "/api/admin/products/decision":
                    assert req.method == "POST" and req.post_data_json == dict(
                        id="f" * 64, action="approve", confirmed=True, version=3
                    )
                    manual_decisions.append("APPROVED")
                    return r.fulfill(json=dict(ok=True))
                if path == "/api/admin/products/desk":
                    draft = dict(feature, manual=True, retrospective=True, q=None,
                                 state="APPROVED" if manual_decisions else "READY",
                                 article={**feature["article"], **lesson, **STORY},
                                 until=4102444800, facts=["検証用の根拠"], related=[],
                                 issue="2026-12-19", license="https://creativecommons.org/licenses/by/4.0/",
                                 sources={"例": "https://docs.cloud.google.com/release-notes#December_14_2026"})
                    return r.fulfill(json=dict(version=3+len(manual_decisions),
                                              items=[draft] if manual_reports else []))
                assert req.method == "GET"
                day = manual_reports[0]["day"] if manual_reports else "2026-12-18"
                return r.fulfill(
                    json={
                        "/api/v1/session": dict(
                            role="operator", private_features=True, manual_day=day
                        ),
                        "/api/v1/news": dict(
                            status="PENDING",
                            total=0,
                            issue_day=day,
                            today_count=0,
                            updated_at=None,
                            items=[],
                            next_cursor=None,
                        ),
                        "/api/admin/desk": dict(
                            server_now="2026-12-19T08:00:00+09:00",
                            manual_day=day,
                            collections=manual_reports,
                            early=True,
                            articles=[],
                            reviews=[],
                            sources=[],
                            control=None,
                            metrics=dict(
                                views=0,
                                answers=0,
                                published=0,
                                last_monitor="本日未確認",
                                monitor_day=day,
                                spent_micro_usd=0,
                                budget_status=None,
                            ),
                        ),
                    }[path]
                )
            if path.startswith("/api/admin/products/"):
                assert role == "operator" and early
                action = path.split("/")[-1]
                if action == "decision":
                    assert req.post_data_json == dict(
                        id="f" * 64, version=1, action="approve", confirmed=True
                    )
                    published.append(feature)
                    return r.fulfill(json=dict(ok=True))
                if action == "desk":
                    draft = dict(
                        feature,
                        state="PUBLISHED" if published else "READY",
                        article={**feature["article"], **lesson, **STORY},
                        q={**feature["q"], **marks},
                    )
                    return r.fulfill(json=dict(version=1 + len(published), items=[draft]))
                raise AssertionError("Private administration must not serve reader requests")
            if published and early and role == "operator":
                card = dict(
                    feature["article"],
                    entry_id=feature["id"],
                    entry_version="a" * 64,
                    date=feature["listed"],
                    announced=feature["date"],
                    news_kind="product",
                    primary=feature["primary"],
                    related=[],
                )
                if path == "/api/v1/news/" + feature["id"]:
                    return r.fulfill(
                        json=dict(
                            kind="exercise",
                            article=card,
                            body=STORY,
                            sources=[dict(issuer="例", url=HOME)],
                            record_events=shared,
                            question=dict(
                                question_id="b" * 64,
                                question_version="c" * 64,
                                challenge=feature["q"],
                            ),
                            operation=dict(
                                operation_id="d" * 64, operation_expires_at="2099-01-01T00:00:00Z"
                            ),
                        )
                    )
                if path == "/api/v1/practice/" + "b" * 64 + "/answers":
                    sub = req.post_data_json
                    assert sub["entry_id"] == feature["id"] and (sub["choice"], sub["reason"]) == (
                        0,
                        1,
                    )
                    return r.fulfill(
                        json=dict(
                            entry_id=feature["id"],
                            entry_version="a" * 64,
                            question_version="c" * 64,
                            choice_correct=True,
                            reason_correct=True,
                            correct=True,
                            already_counted=False,
                            solution=dict(
                                choice=0,
                                reason=1,
                                rationale=marks["rationale"],
                                conditions=marks["conditions"],
                            ),
                            commentary=dict(relation="応用", **lesson),
                        )
                    )
                if path == "/api/v1/news" and not page_papers:
                    q = parse_qs(u.query).get("q", [""])[0]
                    hits = [item for item in [card, paper] if q in item["title"]]
                    return r.fulfill(
                        json=dict(
                            empty,
                            status="PUBLISHED",
                            items=hits,
                            total=len(hits),
                            updated_at="2026-12-16T22:05:00Z",
                        )
                    )
            if req.method == "POST":
                posts.append((path, req.post_data_json))
                if path == "/api/admin/control":
                    current = early_desk if early else daily_desk
                    current.pop("insights", None)
                    current["control"] = dict(current["control"], enabled=False, live=width != 320)
                if (
                    path == "/api/admin/decision"
                    and req.post_data_json.get("action") == "approve_question"
                ):
                    assert req.post_data_json["id"] == product["id"]
                    assert req.post_data_json["version"] == 3
                    product.update(
                        version=4, can_schedule_question=False, question_scheduled_for="2026-12-18"
                    )
                if path == "/api/admin/release/revoke":
                    product.pop("question_scheduled_for", None)
                    product.pop("release_granted")
                    product.update(
                        version=product["version"] + 1, original_title="審査期限終了", facts=[]
                    )
                if path == "/api/admin/inspection":
                    seconds = req.post_data_json["seconds"]
                    inspection["entries"][0]["result"] = dict(mistaken=True, seconds=seconds)
                    inspection.update(
                        totals=dict(targets=1, checked=1, mistaken=1, seconds=seconds),
                    )
                if path == "/api/v1/trial/responses":
                    return r.fulfill(json={"kind": "complete"})
                return r.fulfill(json={"ok": True})
            reads.append(path)
            if path == "/api/v1/news" and page_papers:
                params = parse_qs(u.query)
                cursor = params.get("cursor")
                cursors.append(cursor)
                cards = page_papers.copy()
                if published and early and role == "operator":
                    cards.insert(10, card)
                hits = [item for item in cards if params.get("q", [""])[0] in item["title"]]
                start = int(cursor[0], 16) if cursor else 0
                return r.fulfill(
                    json=dict(
                        empty,
                        status="PUBLISHED",
                        items=hits[start : start + 20],
                        total=len(hits),
                        next_cursor=f"{start + 20:064x}" if len(hits) > start + 20 else None,
                    )
                )
            if path == DISCOVERY:
                assert role == "operator" and not preview
                if discovery_enabled:
                    return r.fulfill(json=dict(CANDIDATES, draft_until="2026-12-18T18:00:00+09:00"))
                if reads.count(path) == 1:
                    return r.fulfill(status=503)
                if reads.count(path) == 3:
                    pending = dict(CANDIDATES["items"][1], reason="AWAITING_VERIFICATION")
                    return r.fulfill(
                        json=dict(CANDIDATES, can_register=False, items=[pending], total=1)
                    )
                if reads.count(path) > 3:
                    missing_routes = [
                        {
                            **{k: v for k, v in route.items() if k != "dated_count"},
                            "last_outcome": dict(day="2026-02-08", count=0, status="DONE"),
                        }
                        if route["id"] == "durability"
                        else route
                        for route in CANDIDATES["routes"]
                    ]
                    return r.fulfill(
                        json=dict(CANDIDATES, routes=missing_routes, items=[], total=0)
                    )
                return r.fulfill(json=CANDIDATES)
            return r.fulfill(
                json={
                    "/api/v1/session": dict(role=role, private_features=early or role == "reader"),
                    "/api/v1/news": empty,
                    "/api/v1/news/" + paper["entry_id"]: dict(
                        kind="article",
                        article=paper,
                        body=STORY,
                        sources=[dict(issuer="研究所", url=HOME)],
                        commentary=dict(relation="実践", **lesson),
                        record_events=False,
                    ),
                    "/api/v1/news/product": dict(
                        kind="article",
                        article=dict(
                            entry_id="product",
                            news_kind="product",
                            entry_version="v1",
                            date=DRAFT["date"],
                            title=product["title"],
                            summary=DRAFT["summary"],
                            primary=4,
                            related=[],
                        ),
                        sources=[
                            dict(
                                issuer=product["source"],
                                url=product["url"],
                                kind="official" if width == 320 else "report",
                                published="2026-12-16",
                            ),
                            dict(
                                issuer="併記テスト発行元",
                                url=product["url"],
                                kind="release_record",
                                published="2026-12-16",
                            ),
                            dict(issuer="不正なURL", url="https://user@localhost/"),
                            dict(issuer="未確認", url="http://example.test/"),
                        ],
                        commentary=dict(
                            relation="関連", explanation="解説", focus="要点", discussion="問い"
                        ),
                        record_events=False,
                    ),
                    "/api/v1/news/" + "9" * 64: dict(
                        kind="pending",
                        article=dict(
                            entry_id="9" * 64,
                            news_kind="paper",
                            entry_version="v1",
                            date="2025-01-01",
                            title="過去の記事",
                            summary="過去要約",
                            primary=4,
                            related=[],
                        ),
                        # Synthetic leak canaries: UI must ignore them while kind is "pending".
                        commentary=dict(
                            relation="漏えい検知-関係",
                            explanation="漏えい検知-解説",
                            focus="漏えい検知-着眼点",
                            discussion="漏えい検知-問い",
                        ),
                        question=dict(
                            question_id="x" * 64,
                            question_version="y" * 64,
                            challenge=dict(
                                situation="漏えい検知-状況",
                                choices=["漏えい検知-案A", "漏えい検知-案B", "漏えい検知-案C"],
                                reasons=["漏えい検知-理由1", "漏えい検知-理由2", "漏えい検知-理由3"],
                            ),
                        ),
                        sources=[dict(issuer="研究所", url=HOME)],
                        record_events=False,
                    ),
                    "/api/admin/pilot/status": dict(until=4102444800 if preview else None),
                    "/api/admin/pilot/news": dict(empty, status="PENDING"),
                    "/api/admin/pilot/desk": archive,
                    "/api/admin/desk": early_desk if early else archive if preview else daily_desk,
                    "/api/admin/costs": COSTS,
                    "/api/admin/early-report": dict(
                        as_of="2026-12-19T08:30:00+09:00",
                        due=3,
                        missing=1,
                        csv="\ufeff配信日,掲載件数\r\n2026-12-17,0\r\n",
                        markdown="# 先行運転の実績",
                    ),
                    "/api/admin/results": dict(version="v1", closed=False),
                    "/api/v1/trial": dict(
                        kind="initial_survey", operation_id="a", presentation_id="b"
                    ),
                }[path]
            )
        f = out / ("index.html" if path == "/" else path[1:])
        if f.is_file() and f.resolve().is_relative_to(out):
            return r.fulfill(path=f)
        return r.abort()

    page.route("**/*", route)
    page.goto(HOME)
    page.get_by_text("ログイン →").click()
    page.get_by_text("Confirm").click()
    if shared:
        check_shared_daily(page, posts, confirmations, early_desk, shared_state)
        assert not errors and page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.close()
        return
    if manual:
        expect(page.get_by_text("掲載中の記事はありません")).to_be_visible()
        expect(page.locator("time[datetime='2026-12-18']")).to_be_visible()
        page.get_by_role("button", name="運営画面へ").click()
        expect(page.get_by_text("手動運転　仮想日 2026-12-18", exact=False)).to_be_visible()
        expect(page.get_by_role("region", name="原稿の確認")).to_be_visible()
        page.get_by_role("button", name="運転実績", exact=True).click()
        expect(page.get_by_text("運転実績はありません。", exact=False)).to_be_visible()
        manual_reports.append(dict(day="2026-12-18", review=dict(
            eligible=3, evaluated=2, selected=1, generated=1, staged=1,
            reasons=[dict(label="根拠未確認", count=3), dict(label="選定枠外", count=1),
                     dict(label="選定で対象外", count=1)],
        ), feeds=[
            dict(name="Hub", count=5, kept=4, archive=True),
            dict(name="The Durability Curve", count=3, kept=0, archive=True,
                 excluded=dict(outside=1, undated=2, duplicate=0)),
            dict(name="Cloudflare Workers AI", count=3, kept=2, archive=False,
                 excluded=dict(outside=0, undated=0, duplicate=1)),
        ]))
        page.get_by_role("button", name="更新", exact=True).click()
        expect(page.get_by_text("手動運転　仮想日 2026-12-18", exact=False)).to_be_visible()
        picker = page.get_by_label("収集日", exact=True)
        expect(picker).to_have_value("2026-12-18")
        expect(page.get_by_role("heading", name="収集実績")).to_be_visible()
        expect(page.get_by_text("運転実績はありません。", exact=False)).to_have_count(0)
        tables = page.get_by_role("table")
        sources = tables.filter(has_text="論文・モデル一覧・検索")
        official = tables.filter(has_text="公式フィード")
        expect(sources.get_by_role("row", name="Hub 5 1 4")).to_contain_text("内訳の記録なし")
        expect(sources.get_by_text("期間外 1件、発表日不明 2件")).to_be_visible()
        expect(sources.get_by_role("row", name="小計 8 4 4")).to_be_visible()
        expect(official.get_by_role("row", name="Cloudflare Workers AI 3 1 2")).to_be_visible()
        expect(official.get_by_text("重複 1件")).to_be_visible()
        expect(official.get_by_role("row", name="小計 3 1 2")).to_be_visible()
        expect(page.get_by_text("確認待ちに登録")).to_be_visible()
        section = page.get_by_role("region", name="2026-12-18 の収集結果")
        for text in ("再利用", "再現", "承認・却下後", "検証で合格"):
            expect(section).not_to_contain_text(text)
        expect(section.get_by_text("6件", exact=True)).to_be_visible()
        content = section.inner_text()
        assert content.index("公式フィード") < content.index("候補合計") < content.index("確認待ちに登録")
        assert section.evaluate("el => el.scrollWidth <= el.clientWidth")
        section.get_by_text("確認待ちに進まなかった理由（5件）").click()
        expect(section.get_by_text("根拠未確認")).to_be_visible()
        expect(section.get_by_text("翌朝に掲載")).to_have_count(0)
        manual_reports[0]["published"] = 0
        page.get_by_role("button", name="更新", exact=True).click()
        expect(section.get_by_text("翌朝に掲載")).to_be_visible()
        expect(section.get_by_text("0件", exact=True)).to_be_visible()
        expect(section.get_by_text("候補から翌朝の掲載まで（2026-12-19 掲載分）")).to_be_visible()
        manual_reports.insert(0, dict(day="2026-12-19", search_incomplete=["ja"], feeds=[
            dict(name="Web Search", count=3, kept=3, archive=True),
            dict(name="Cloudflare Workers AI", count=1, kept=1, archive=False),
        ]))
        page.get_by_role("button", name="更新", exact=True).click()
        expect(picker).to_have_value("2026-12-19")
        expect(picker.locator("option")).to_have_text(["2026-12-19 収集分", "2026-12-18 収集分"])
        latest = page.get_by_role("region", name="2026-12-19 の収集結果")
        expect(latest.get_by_text("収集済みです。", exact=False)).to_be_visible()
        expect(latest.get_by_text("Web検索（日本語）は出力上限", exact=False)).to_be_visible()
        expect(latest.get_by_text("4件", exact=True)).to_be_visible()
        expect(section).to_have_count(0)
        expect(page.get_by_text("確認待ちに登録")).to_have_count(0)
        picker.select_option("2026-12-18")
        expect(section.get_by_text("翌朝に掲載")).to_be_visible()
        expect(latest).to_have_count(0)
        expect(page.get_by_text("収集済みです。", exact=False)).to_have_count(0)
        page.get_by_role("button", name="更新", exact=True).click()
        expect(picker).to_have_value("2026-12-18")
        expect(page.get_by_text("手動運転　仮想日 2026-12-19", exact=False)).to_be_visible()
        assert not manual_decisions and section.evaluate("el => el.scrollWidth <= el.clientWidth")
        manual_reports.pop()
        page.get_by_role("button", name="更新", exact=True).click()
        expect(picker).to_have_value("2026-12-19")
        expect(page.get_by_text("指定した収集日は表示期間外", exact=False)).to_be_visible()
        page.get_by_role("button", name="原稿", exact=True).click()
        page.get_by_text("製品の特集例", exact=True).first.click()
        expect(page.get_by_text("承認してすぐ掲載")).to_have_count(0)
        expect(page.get_by_text("検証用の根拠")).to_be_visible()
        page.get_by_role("button", name="承認する", exact=True).click()
        expect(page.get_by_text("更新しました。", exact=False)).to_be_visible()
        assert manual_decisions == ["APPROVED"]
        for label in ("プレ本番を開く", "翌日へ", "7日間の結果を見る", "レポートを作成"):
            expect(page.get_by_text(label)).to_have_count(0)
        assert not errors and page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.close()
        return
    if role == "trial":
        page.get_by_text("次へ", exact=True).click()
        expect(page.get_by_text("試読は終了しました。", exact=False)).to_be_visible()
        assert posts[0][1]["kind"] == "rate" and reads == ["/api/v1/session", "/api/v1/trial"]
    elif role == "unknown":
        expect(page.get_by_text("ログインできませんでした。", exact=False)).to_be_visible()
        assert reads == ["/api/v1/session"]
    else:
        expect(page.get_by_text("本日の新着なし")).to_be_visible()
        logo = page.locator(".mast-title button span")
        expect(logo).to_have_css("font-weight", "620")
        assert logo.evaluate("""async el => {
            const style = getComputedStyle(el);
            const faces = await document.fonts.load(
                style.fontWeight + " " + style.fontSize + " " + style.fontFamily, el.textContent
            );
            return faces.some(face => face.family === "Newsreader" && face.status === "loaded");
        }""")
        footer = page.locator("footer")
        assert "Newsreader" not in footer.locator("span").first.evaluate(
            "el => getComputedStyle(el).fontFamily"
        )
        expect(footer.get_by_role("button", name="ログアウト")).to_be_visible()
        expect(page.get_by_role("button", name="ログアウト")).to_have_count(1)
        if role == "operator" and not (preview and not early):
            check_empty_reader(page, empty)
        else:
            expect(page.locator(".sample-badge")).to_have_count(0)
        if role == "operator":
            assert reads[:3] == ["/api/v1/session", "/api/admin/pilot/status", "/api/v1/news"]
            if early:
                expect(page.get_by_text("先行運転", exact=False)).to_have_count(0)
            if not preview:
                expect(footer.get_by_role("button", name="過去の原稿へ")).to_have_count(0)
            if early:
                expect(footer.get_by_role("button", name="製品ニュース", exact=True)).to_have_count(
                    0
                )
                footer.get_by_role("button", name="運営画面へ").click()
                expect(page.get_by_role("button", name="製品ニュース", exact=True)).to_have_count(0)
                inbox = page.get_by_role("region", name="原稿の確認")
                rows = inbox.locator('details[name="active-draft"]')
                expect(rows).to_have_count(2)
                expect(state_button(inbox, "ready")).to_contain_text("2")
                expect(page.get_by_text("選定結果はまだ")).to_have_count(0)
                expect(page.get_by_role("region", name="AIが見送った論文の確認")).to_have_count(0)
                expect(page.get_by_role("region", name="選定・照合の履歴")).to_have_count(0)
                check_monitor_jump(page, early=early)
                page.get_by_role("group", name="運営メニュー").get_by_role(
                    "button", name="原稿", exact=True
                ).click()
                if width <= 700:
                    compact = page.get_by_role("button", name="集計・費用")
                    expect(compact).to_have_attribute("aria-expanded", "false")
                    compact.click()
                if width == 1180:
                    previous_size = page.viewport_size
                    page.set_viewport_size({"width": 1440, "height": 740})
                    page.evaluate("window.scrollTo(0,600)")
                assert "/api/admin/costs" not in reads
                page.get_by_role("button", name="本日のAPI費用 · 内訳").click()
                costs = page.get_by_role("region", name="API費用の内訳")
                expect(costs.get_by_role("row", name="本日 ", exact=False).first).to_contain_text(
                    "$0.0003"
                )
                expect(costs.get_by_role("row", name="Gemini 検証")).to_contain_text("$0.1995")
                expect(costs).to_be_in_viewport()
                if width <= 700:
                    compact.click()
                    expect(costs).to_be_hidden()
                    compact.click()
                    expect(costs).to_be_visible()
                expect(costs.get_by_role("row", name="今月累計")).to_contain_text("$2.0105")
                expect(costs.get_by_role("row", name="今月の未精算")).to_contain_text("$0.0005")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                page.get_by_role("button", name="本日のAPI費用 · 閉じる").click()
                expect(costs).to_have_count(0)
                assert reads.count("/api/admin/costs") == 1
                if width == 1180:
                    page.set_viewport_size(previous_size)
                if width <= 700:
                    compact.click()
                daily_row = rows.filter(has_text=DRAFT["title"])
                member = rows.filter(has_text=feature["article"]["title"])
                daily_row.locator("summary").first.click()
                expect(daily_row.get_by_role("heading", name="関連する講義回")).to_be_visible()
                for label in (
                    "主な講義　第4回　評価",
                    "第5回　検索とデータ",
                    "関連度 強",
                ):
                    expect(daily_row.get_by_text(label, exact=True)).to_be_visible()
                for label, value in (("論点", "比較条件をそろえる"), ("選定理由", DRAFT["why"])):
                    block = daily_row.get_by_text(label, exact=True).locator("..")
                    expect(block).to_be_visible()
                    expect(block).to_contain_text(value)
                expect(daily_row).not_to_contain_text("K04")
                expect(daily_row.get_by_role("heading", name="要約", exact=True)).to_be_visible()
                expect(daily_row.get_by_role("heading", name="詳しい内容")).to_have_count(0)
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                daily_row.get_by_label("判断の理由").fill("作業中のメモ")
                member.locator("summary").first.click()
                expect(daily_row.get_by_label("判断の理由")).to_be_hidden()
                expect(member.locator("summary").first).to_contain_text("承認後すぐ")
                expect(member.get_by_role("heading", name="関連する講義回")).to_be_visible()
                expect(member.get_by_text("第6回　外部連携", exact=True)).to_be_visible()
                expect(member.get_by_text("選定理由", exact=True)).to_have_count(0)
                copy = member.get_by_role("heading", name="要約", exact=True).locator("..")
                headings = copy.get_by_role("heading", level=3)
                expect(headings).to_have_text(
                    [
                        "要約",
                        "詳しい内容",
                        "活用のイメージ架空の例",
                        "注目する理由と注意点",
                        "解説",
                        "議論の問い",
                        "着眼点",
                    ]
                )
                expect(copy.locator("p")).to_have_text(
                    [
                        feature["article"]["summary"],
                        *STORY.values(),
                        lesson["explanation"],
                        lesson["discussion"],
                        lesson["focus"],
                    ]
                )
                for heading in headings.all():
                    expect(heading).to_have_css("font-size", "18px")
                    expect(heading).to_have_css("font-weight", "700")
                for paragraph in copy.locator("p").all():
                    expect(paragraph).to_have_css("font-size", "16px")
                    expect(paragraph).to_have_css("line-height", "28px")
                member.get_by_text("設問と解答", exact=True).click()
                expect(member.get_by_text(marks["rationale"])).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                member.get_by_role("button", name="承認してすぐ掲載").click()
                expect(state_button(inbox, "ready")).to_contain_text("1")
                expect(state_button(inbox, "published")).to_contain_text("1")
                expect(member).to_have_count(0)
                expect(daily_row.locator("summary").first).to_be_focused()
                expect(daily_row.get_by_label("判断の理由")).to_have_value("作業中のメモ")
                assert "すぐ掲載" in confirmations[-1]
                check_past_announcements(page, inbox, confirmations)
                if width == 1180:
                    check_review_failures(page, feature, lesson, marks)
                page.get_by_role("button", name="← 記事一覧へ").click()
                expect(page.locator(".result-count")).to_contain_text("全2 件")
                expect(page.locator(".result-count")).to_contain_text("本日配信済み")
                expect(page.locator(".result-count time")).to_contain_text("07:05 更新")
                kinds = page.locator(".story-card .news-kind")
                mixed = ["製品ニュース", "論文"]
                expect(kinds).to_have_text(mixed)
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                page.locator(".story-card .save").first.click()
                nav = page.get_by_role("navigation", name="記事の表示")
                nav.get_by_role("button", name="あとで読む").click()
                expect(kinds).to_have_text(["製品ニュース"])
                nav.get_by_role("button", name="記事一覧", exact=True).click()
                expect(kinds).to_have_text(mixed)
                expect(page.locator(".story-body")).to_have_count(0)
                expect(page.locator(".story-card").first).not_to_contain_text(STORY["detail"])
                feature["primary"] = paper["primary"]
                page.get_by_role("link", name=paper["title"]).click()
                check_optional(page)
                page.locator(".back").last.scroll_into_view_if_needed()
                expect(page.locator(".next-story")).to_contain_text(feature["article"]["title"])
                feature["primary"] = 6
                expect(page.locator(".connection")).to_contain_text(lesson["explanation"])
                expect(page.locator(".reflection")).to_contain_text(lesson["discussion"])
                expect(page.get_by_text(lesson["focus"], exact=True)).not_to_be_visible()
                page.get_by_text("着眼点を見る", exact=True).click()
                expect(page.get_by_text(lesson["focus"], exact=True)).to_be_visible()
                page.locator(".back").last.click()
                expect(kinds).to_have_text(mixed)
                search = page.get_by_role("searchbox", name="記事を検索")
                search.fill("特集例")
                expect(kinds).to_have_text(["製品ニュース"])
                page.get_by_role("link", name="製品の特集例").click()
                expect(page.locator(".save")).to_have_attribute("aria-pressed", "true")
                pre_answer_hidden = (
                    marks["rationale"],
                    *marks["conditions"],
                    lesson["explanation"],
                    lesson["discussion"],
                    lesson["focus"],
                )
                expect(page.locator(".outcome, .notes")).to_have_count(0)
                for hidden_text in pre_answer_hidden:
                    expect(page.locator("main")).not_to_contain_text(hidden_text)
                check_optional(page)
                expect(page.get_by_role("radio").first).to_be_visible()
                expect(page.locator(".outcome, .notes")).to_have_count(0)
                for hidden_text in pre_answer_hidden:
                    expect(page.locator("main")).not_to_contain_text(hidden_text)
                page.get_by_role("radio").nth(0).click()
                page.get_by_role("radio").nth(4).click()
                page.get_by_role("button", name="採点して解説を読む").click()
                expect(page.get_by_text("検証の根拠")).to_be_visible()
                for cond in marks["conditions"]:
                    expect(page.locator(".outcome")).to_contain_text(cond)
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                expect(page.locator(".right")).to_have_count(2)
                notes = page.locator(".notes")
                expect(notes).to_contain_text("講義と関連")
                expect(notes).to_contain_text(lesson["discussion"])
                expect(notes).not_to_contain_text("次に確かめること")
                expect(notes.locator("h2, h3, summary")).to_have_text(
                    ["解説", "議論の問い", "着眼点を見る"]
                )
                expect(notes.get_by_text(lesson["focus"], exact=True)).not_to_be_visible()
                focus_summary = notes.get_by_text("着眼点を見る", exact=True)
                focus_summary.click()
                expect(notes.get_by_text(lesson["focus"], exact=True)).to_be_visible()
                focus_summary.press("Enter")
                expect(notes.get_by_text(lesson["focus"], exact=True)).not_to_be_visible()
                focus_summary.press("Enter")
                expect(notes.get_by_text(lesson["focus"], exact=True)).to_be_visible()
                assert page.evaluate(
                    "document.documentElement.scrollWidth<=document.documentElement.clientWidth"
                )
                page.get_by_role("button", name="もう一度解く").click()
                expect(page.locator(".outcome, .notes")).to_have_count(0)
                page.get_by_role("radio").nth(0).click()
                page.get_by_role("radio").nth(4).click()
                page.get_by_role("button", name="採点して解説を読む").click()
                expect(notes.get_by_text(lesson["focus"], exact=True)).not_to_be_visible()
                page.get_by_role("button", name="もう一度解く").click()
                expect(page.locator(".outcome, .notes")).to_have_count(0)
                page.get_by_role("button", name="一覧に戻る").last.click()
                expect(search).to_have_value("特集例")
                expect(kinds).to_have_text(["製品ニュース"])
                page_papers.extend(
                    dict(
                        paper,
                        entry_id=f"{n:064x}",
                        title=f"研究記事 {n:02d}",
                        date="2026-12-18" if n <= 10 else "2026-12-17",
                    )
                    for n in range(1, 22)
                )
                page.get_by_role("button", name="条件をクリア", exact=True).click()
                check_paging(page, width, cursors)
                if width == 1180:
                    check_long_list(page, page_papers, paper)
                page_papers.clear()
                published.clear()
                page.get_by_role("button", name="条件をクリア", exact=True).click()
                expect(page.locator(".result-count")).to_contain_text("全0 件")
                confirmations.clear()
            check_filters(page)
            footer.get_by_role("button", name="運営画面へ").press("Enter")
            check_menu(page)
            check_monitor_jump(page, early=early)
            page.get_by_label("配信日", exact=True).select_option("2027-02-09")
            expect(page.get_by_text("配信実績", exact=True)).to_be_visible()
            expect(page.get_by_text("情報源別の取得結果と検索回数", exact=True)).to_have_count(0)
            sources = page.locator("#insights-sources")
            expect(sources).not_to_have_attribute("open", "")
            expect(page.get_by_text("一次資料の確認を待っています")).to_be_visible()
            attention = page.get_by_role("region", name="確認・対応する項目")
            expect(attention).to_be_visible()
            notices = page.locator("#insights-notices")
            expect(notices).not_to_have_attribute("open", "")
            expect(notices).to_contain_text("お知らせ（2件・取得見送りや未記録の情報源）")
            notices.locator(":scope > summary").click()
            expect(notices).to_contain_text("未記録の情報源が1件")
            expect(notices).to_contain_text("Google Cloud 全製品の取得を見送り")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            expect(sources.locator(":scope > summary")).to_have_text(
                "情報源の取得状況（失敗あり・見送りあり・一部取得あり）"
            )
            attention.get_by_role("button", name="情報源へ").first.click()
            expect(sources).to_have_attribute("open", "")
            expect(sources.locator(":scope > summary")).to_be_focused()
            sources.locator(":scope > summary").press("Enter")
            expect(sources).not_to_have_attribute("open", "")
            attention.get_by_role("button", name="情報源へ").first.click()
            expect(sources).to_have_attribute("open", "")
            expect(sources.locator(":scope > summary")).to_be_focused()
            expect(sources).not_to_contain_text("各情報源で取得した素材から")
            expect(sources).not_to_contain_text("取得件数は各情報源の単位")
            expect(sources).not_to_contain_text("この情報源が関わった原稿")
            expect(
                page.get_by_text(
                    "①の取得件数は情報源ごとに単位が異なるため合算できません",
                    exact=False,
                )
            ).to_be_visible()
            expect(sources).to_contain_text("論文 5 件")
            expect(sources.locator("ul")).not_to_contain_text("日付確認済み 5 件")
            expect(
                sources.locator("li").filter(has_text="Hugging Face Hub")
            ).to_contain_text("日付確認 未測定")
            reached_block = page.locator("#insights-stage-review #insights-initial-reached")
            expect(reached_block.locator("li")).to_have_count(2)
            expect(reached_block.locator("li").nth(0)).to_contain_text("arXiv")
            expect(reached_block.locator("li").nth(0)).to_contain_text("2 件")
            expect(reached_block.locator("li").nth(1)).to_contain_text("Hugging Face Hub")
            expect(reached_block.locator("li").nth(1)).to_contain_text("1 件")
            expect(reached_block).not_to_contain_text("一部未測定")
            expect(sources).to_contain_text("一部取得")
            expect(sources).to_contain_text(
                "通信エラーや一時的な障害により、一部を取得できませんでした。続く場合は確認してください。"
            )
            expect(sources).to_contain_text("該当なし")
            expect(sources).to_contain_text("検索結果 0 件")
            expect(sources).to_contain_text("取得失敗")
            expect(sources).to_contain_text("取得見送り")
            expect(sources).to_contain_text("待機中")
            expect(sources).to_contain_text("未実行")
            expect(sources).to_contain_text("未記録")
            gcp_row = sources.locator("li").filter(has_text="Google Cloud 全製品")
            expect(gcp_row).to_contain_text("取得見送り")
            expect(gcp_row).to_contain_text(
                "詳しい理由は記録されていません。今回は取り込みを見送りました。"
            )
            expect(gcp_row).not_to_contain_text("この情報源が関わった原稿")
            expect(
                sources.locator("li").filter(has_text="Web検索（日本語）")
            ).not_to_contain_text("この情報源が関わった原稿")
            expect(
                sources.locator("li").filter(has_text="Web検索（英語）")
            ).not_to_contain_text("この情報源が関わった原稿")
            source_order = sources.locator("li").evaluate_all(
                "(els) => els.map((el) => el.querySelector('span')?.textContent || '')"
            )
            assert source_order.index("arXiv") < source_order.index("Web検索（日本語）"), (
                source_order
            )
            assert source_order.index("Hugging Face Hub") < source_order.index("Web検索（日本語）"), (
                source_order
            )
            assert source_order.index("Web検索（日本語）") < source_order.index("Web検索（英語）"), (
                source_order
            )
            assert source_order.index("Web検索（日本語）") < source_order.index(
                "Google Cloud 全製品"
            ), source_order
            expect(sources.get_by_text("報告 9 件、完了 8 件", exact=False)).to_be_hidden()
            sources.get_by_text("Web検索の操作詳細", exact=True).click()
            expect(sources.get_by_text("報告 9 件、完了 8 件", exact=False)).to_contain_text(
                "API指定 8 回、予約 10 回分"
            )
            page.get_by_role("button", name="推論費用", exact=True).click()
            expect(page.get_by_role("button", name="2027-02-09 推論費用 未測定")).to_be_visible()
            expect(page.locator("#insights-budget")).to_contain_text("本日（実日付）の予算状態")
            expect(page.locator("#insights-budget")).to_contain_text("残額あり")
            expect(
                page.get_by_text("ここから下は、選択中の配信分に限らない数字", exact=True)
            ).to_be_visible()
            ops_details = page.locator("#insights-ops")
            ops_details.locator(":scope > summary").click()
            expect(ops_details).not_to_contain_text("本日（実日付）の予算状態")
            expect(ops_details.locator("dt").filter(has_text="保留")).to_have_count(0)
            expect(
                ops_details.locator("dl div").filter(has_text="原稿・設問の修正率").locator("dd")
            ).to_have_text("未測定")
            page.get_by_label("配信日", exact=True).select_option("2027-02-08")
            expect(ops_details).to_contain_text("$0.095000")
            expect(page.locator("#insights-budget")).to_contain_text("本日（実日付）の予算状態")
            expect(page.locator("#insights-budget")).to_contain_text("残額あり")
            collect_stage = page.locator("#insights-stage-collect")
            stages = page.get_by_role("region", name="② 選定・生成・照合（AI）")
            expect(stages).to_contain_text("選定対象8 件")
            expect(stages).to_contain_text("講義との関連あり5 件")
            expect(stages).to_contain_text("照合に回した原稿4 件")
            expect(stages).to_contain_text("照合通過1 件")
            flow_check = page.evaluate("""() => {
              const dl = document.querySelector('#insights-pipeline dl');
              const steps = Array.from(dl.querySelectorAll(':scope > div'));
              const desktop = window.innerWidth > 700;
              return {
                desktop,
                dtBefore: steps.slice(1).map((el) => getComputedStyle(el.querySelector('dt'), '::before').content),
                stepBefore: steps.slice(1).map((el) => getComputedStyle(el, '::before').content),
                ddRects: steps.map((el) => {
                  const r = el.querySelector('dd').getBoundingClientRect();
                  return { top: r.top, left: r.left, right: r.right };
                }),
                overflow: steps.some((el) => {
                  const dt = el.querySelector('dt');
                  const dd = el.querySelector('dd');
                  return dt.scrollWidth > dt.clientWidth + 1 || dd.scrollWidth > dd.clientWidth + 1;
                }),
              };
            }""")
            assert len(flow_check["ddRects"]) == 4, flow_check
            assert not flow_check["overflow"], flow_check
            assert all(c == "none" for c in flow_check["dtBefore"]), flow_check
            expected_arrow = "→" if flow_check["desktop"] else "↓"
            assert all(c == f'"{expected_arrow}" / ""' for c in flow_check["stepBefore"]), (
                flow_check
            )
            if flow_check["desktop"]:
                tops = [r["top"] for r in flow_check["ddRects"]]
                assert max(tops) - min(tops) <= 2, flow_check
                for a, b in zip(flow_check["ddRects"], flow_check["ddRects"][1:], strict=False):
                    assert a["right"] <= b["left"], flow_check
            else:
                rights = [r["right"] for r in flow_check["ddRects"]]
                assert max(rights) - min(rights) <= 2, flow_check
                for a, b in zip(flow_check["ddRects"], flow_check["ddRects"][1:], strict=False):
                    assert a["top"] < b["top"], flow_check
            expect(collect_stage).to_contain_text("選定前の素材 17 件のうち 9 件は、選定前に対象外となりました")
            expect(stages).not_to_contain_text("選定前の素材 17 件のうち 9 件は、選定前に対象外となりました")
            stops_details = page.locator("#insights-pipeline-stops")
            expect(stops_details).not_to_have_attribute("open", "")
            expect(stops_details.locator(":scope > summary")).to_contain_text(
                "見送り・未完了の内訳（計 7 件：基準見送り 4 件・枠上限 1 件・処理未完了 2 件）"
            )
            stops_details.locator(":scope > summary").click()
            expect(stages.get_by_role("heading", level=4)).to_have_text(
                [
                    "選定で見送り・未完了（計 3 件・8 → 5）",
                    "生成で見送り（計 1 件・5 → 4）",
                    "照合で見送り・未完了（計 3 件・4 → 1）",
                ]
            )
            expect(stages).not_to_contain_text("素材と選定の規模")
            selection_group = stages.get_by_role(
                "heading", level=4, name="選定で見送り・未完了（計 3 件・8 → 5）"
            ).locator("..")
            generation_group = stages.get_by_role(
                "heading", level=4, name="生成で見送り（計 1 件・5 → 4）"
            ).locator("..")
            check_group = stages.get_by_role(
                "heading", level=4, name="照合で見送り・未完了（計 3 件・4 → 1）"
            ).locator("..")
            expect(selection_group).to_contain_text("講義との関連なし")
            expect(selection_group).to_contain_text("基準見送り")
            expect(selection_group).to_contain_text("関連を自動判定できず")
            expect(selection_group).to_contain_text("処理未完了")
            expect(selection_group).to_contain_text("個別の操作は不要です")
            expect(selection_group).not_to_contain_text("照合AIが指摘")
            expect(generation_group).to_contain_text("作成枠の上限")
            expect(generation_group).to_contain_text("枠上限")
            expect(generation_group).not_to_contain_text("講義との関連なし")
            expect(check_group).to_contain_text("照合AIが指摘")
            expect(check_group).to_contain_text("機械検査で不合格")
            expect(check_group).to_contain_text("照合・再修正が完了せず")
            expect(check_group).to_contain_text("日付の用途 1件")
            expect(check_group).to_contain_text("照合の出力上限 1件")
            expect(check_group).not_to_contain_text("講義との関連なし")
            expect(check_group.get_by_text("照合・再修正が完了せず")).to_be_visible()
            assert page.evaluate(
                "document.documentElement.scrollWidth<=document.documentElement.clientWidth"
            )
            expect(sources).to_have_attribute("open", "")
            assert sources.bounding_box()["y"] < stages.bounding_box()["y"]
            expect(sources).to_contain_text("Hugging Face Hub")
            expect(collect_stage).not_to_contain_text("情報源：旧記録・")
            expect(sources.locator(":scope > summary")).to_have_text(
                "情報源の取得状況（旧記録）"
            )
            durability_row = sources.locator("li").filter(has_text="The Durability Curve")
            expect(durability_row.locator("span span").first).to_have_text("期間内 1 件")
            expect(durability_row).not_to_contain_text("222")
            expect(durability_row).not_to_contain_text("全期間")
            expect(durability_row).not_to_contain_text("直近")
            expect(sources).to_contain_text(
                "旧記録のため、一部経路の内訳・単位・初回に確認待ちになった原稿数は記録されていません。"
            )
            expect(page.locator("#insights-initial-reached")).to_have_count(0)
            expect(page.get_by_text("参考：製品ニュース探索の詳細（別集計）")).to_have_count(0)
            day = page.get_by_label("配信日", exact=True)
            day.select_option("2027-02-06")
            result = page.get_by_role("region", name="配信の状況")
            expect(result).to_contain_text("初回の候補50件")
            expect(page.get_by_text("参考：製品ニュース探索の詳細（別集計）")).to_have_count(0)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            day.select_option("2027-02-05")
            expect(result).to_contain_text("朝に2件掲載しました")
            page.get_by_label("配信日", exact=True).select_option("2027-02-07")
            expect(stages).to_contain_text("この配信日には選定・照合の内訳が記録されていません。")
            expect(stages).to_contain_text("AI段階で止まった 計 1 件（内訳の記録なし）")
            durability_zero = sources.locator("li").filter(has_text="The Durability Curve")
            expect(durability_zero.locator("span span").first).to_have_text("期間内 0 件")
            expect(durability_zero).not_to_contain_text("222")
            page.get_by_label("配信日", exact=True).select_option("2027-02-08")
            expect(page.get_by_text("追加情報源の取得状況")).to_have_count(0)
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert "/api/admin/replay-report" not in reads
            create = page.get_by_role("button", name="レポートを作成", exact=True)
            if early:
                create.click()
                expect(page.get_by_text("3日", exact=True)).to_be_visible()
                expect(page.get_by_text("1日", exact=True)).to_be_visible()
                for label, ext, marker in [
                    ("CSV", "csv", "\ufeff配信日"),
                    ("Markdown", "md", "# 先行運転の実績"),
                ]:
                    with page.expect_download() as download:
                        page.get_by_role("button", name=label + "を保存", exact=True).click()
                    file = download.value
                    assert file.suggested_filename == "early-report." + ext
                    assert file.path().read_text().startswith(marker)
                    file.delete()
                assert reads.count("/api/admin/early-report") == 1
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            else:
                expect(create).to_have_count(0)
            expect(page.get_by_role("region", name="過去分の再検証")).to_have_count(0)
            page.get_by_role("button", name="AI評価", exact=True).click()
            expect(page.get_by_role("region", name="過去分の再検証")).to_have_count(0)
            if early:
                product_log = page.locator("details").filter(
                    has_text="製品ニュースの照合保留（今回1件）"
                )
                product_log.locator("summary").click()
                expect(product_log.get_by_text("製品例")).to_contain_text("照合AIの判定")
                log = page.locator("details").filter(
                    has=page.locator("summary").filter(has_text="論文の除外・保留")
                )
                expect(log.get_by_text("製品例")).to_have_count(0)
                log.locator("summary").click()
                expect(log.get_by_text("照合例")).to_contain_text("照合AIの判定")
                expect(log.get_by_text("検査例")).to_contain_text("プログラムの検査")
                expect(log.get_by_text("検査例")).to_contain_text(
                    "関連講義の視点（別の考察を根拠に指定）"
                )
                expect(log.get_by_text("過去の記録")).to_contain_text(
                    "考察の前提に関する保留（詳細記録なし）"
                )
                expect(product_log.get_by_text("製品例")).to_contain_text(
                    "解説（考察を裏付ける事実が不足）"
                )
                expect(log).not_to_contain_text("PREMISE_REQUIRED")
                expect(log.get_by_text("過去の記録")).not_to_contain_text("照合AIの判定")
                log.locator("summary").click()
            expect(page.get_by_role("region", name="自動照合の集計")).to_contain_text(
                "50.0%（1/2）"
            )
            for score in ("70.0%", "75.0%", "33.3%", "25.0%", "未測定"):
                expect(page.get_by_text(score, exact=True).first).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.get_by_role("button", name="原稿", exact=True).click()
            if not early:
                inbox = page.get_by_role("region", name="原稿の確認")
                check_long_queue(page, inbox)
                check_product_held(page, inbox)
                state_button(inbox, "all").click()
                row = page.locator('details[name="active-draft"]').filter(has_text=product["title"])
                row.locator("summary").first.click()
                expect(row.get_by_text(product["source"])).to_be_visible()
                expect(row.get_by_text(product["original_title"])).to_be_visible()
                expect(row.get_by_role("link", name="出典を開く")).to_have_attribute(
                    "href", product["url"]
                )
                check_attribution(row, product["url"])
                expect(row.get_by_text("原稿を編集", exact=True)).to_have_count(0)
                if product["state"] == "READY":
                    expect(row.get_by_role("button", name="記事を承認")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                schedule = row.get_by_role("button", name="設問を承認して翌朝に追加")
                if product["state"] == "PUBLISHED":
                    schedule.click()
                    expect(page.get_by_text("更新しました。")).to_be_visible()
                    assert "記事の掲載日は変わりません" in confirmations[-1]
                    row.locator("summary").first.click()
                    expect(row.get_by_text("2026-12-18 朝7時の更新", exact=False)).to_be_visible()
                    assert posts.pop()[1]["action"] == "approve_question"
                expect(schedule).to_have_count(0)
                version = product["version"]
                revoke = row.get_by_role("button", name="原稿作成・掲載の許可を撤回")
                revoke.click()
                expect(page.get_by_text("更新しました。")).to_be_visible()
                assert (
                    "掲載と閲覧を停止し、審査用の資料を消去します。元に戻せません。"
                    in confirmations[-1]
                )
                assert posts == [
                    ("/api/admin/release/revoke", dict(id=product["id"], version=version))
                ]
                row.locator("summary").first.click()
                expect(row.get_by_text("審査期限終了")).to_be_visible()
                expect(revoke).to_have_count(0)
                row.locator("summary").first.click()
            draft_summary = page.locator("summary").filter(has_text=DRAFT["title"])
            expect(draft_summary).to_contain_text("要照合 1件")
            draft_summary.click()
            expect(page.get_by_text("原稿作成・掲載の許可を撤回", exact=True)).to_have_count(0)
            expect(page.get_by_text("差し戻し用の文字数", exact=False)).to_have_count(0)
            claims_summary = page.get_by_text("主張ごとの判定（1件・要照合 1件）", exact=True)
            expect(claims_summary).to_be_visible()
            claim_btn = page.get_by_role("button", name="主張 1", exact=True)
            expect(claim_btn).to_be_hidden()
            page.get_by_role("button", name="主張 1 を開く", exact=True).click()
            expect(claim_btn).to_be_visible()
            expect(claim_btn).to_be_focused()
            expect(claim_btn).to_contain_text("要照合")
            expect(claim_btn).to_have_attribute("aria-expanded", "true")
            expect(page.locator('li[data-current="true"]')).to_have_text("A test.")
            claim_btn.click()
            expect(claim_btn).to_have_attribute("aria-expanded", "false")
            claim_btn.click()
            expect(page.locator('li[data-current="true"]')).to_have_text("A test.")
            claims_summary.click()
            expect(claim_btn).to_be_hidden()
            expect(page.locator('li[data-current="true"]')).to_have_count(0)
            page.get_by_role("combobox", name="修正前の原稿の事実確認").select_option("correct")
            page.get_by_text("原稿を編集", exact=True).click()
            page.locator('textarea[name="title"]').fill("架空の新版")
            expect(page.get_by_text("変更前", exact=True)).to_be_visible()
            expect(page.get_by_text("変更後", exact=True)).to_be_visible()
            expect(page.get_by_role("button", name="記事を承認")).to_be_disabled()
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.get_by_role("button", name="変更を戻す").click()
            expect(page.get_by_role("textbox", name="判断の理由（承認時は任意）")).to_be_empty()
            approve = page.get_by_role("button", name="記事を承認")
            expect(approve).to_be_disabled()
            page.get_by_role("checkbox").check()
            expect(page.get_by_role("button", name="却下", exact=True)).to_be_disabled()
            expect(approve).to_be_enabled()
            if early:
                # The next pending story has its own editor, unlike a refresh of the same draft.
                early_desk["articles"] = [dict(DRAFT, id="e" * 64, judge="pass")]
            approve.click()
            expect(page.get_by_text("更新しました。")).to_be_visible()
            path, data = posts[-1]
            review = data.pop("review")
            assert (
                review["human"] == "correct"
                and isinstance(review["seconds"], int)
                and 0 <= review["seconds"] <= 7200
            )
            assert path == "/api/admin/decision" and data == dict(
                id=DRAFT["id"], version=3, action="approve", confirmed=True, reason=""
            )
            if early:
                expect(page.get_by_text("arXiv cs.IR", exact=True)).to_have_count(0)
                expect(page.get_by_role("button", name="試読", exact=True)).to_have_count(0)
                tab = page.get_by_role("button", name="情報源", exact=True)
                if discovery_enabled:
                    tab.click()
                    expect(page.get_by_text("ニュース候補", exact=False).first).to_be_visible()
                    expect(page.get_by_text("論文と一緒に選定する", exact=False)).to_be_visible()
                    expect(page.get_by_text("情報源を追加")).to_have_count(0)
                    page.get_by_role("button", name="原稿", exact=True).click()
                else:
                    expect(tab).to_have_count(0)
                # A saved revision must remount the review, including the hidden clock and human label.
                page.locator("summary").filter(has_text=DRAFT["title"]).click()
                draft_details = page.locator("details[name='active-draft'][open]")
                expect(draft_details).not_to_contain_text("確認時間")
                human = page.get_by_label("修正前の原稿の事実確認")
                human.select_option("error")
                page.get_by_text("原稿を編集", exact=True).click()
                page.locator('textarea[name="title"]').fill("架空の修正版")
                page.get_by_label("変更理由").fill("表現を訂正")
                page.wait_for_timeout(1100)
                early_desk["articles"] = [
                    dict(DRAFT, id="e" * 64, title="架空の修正版", version=4, judge="pass")
                ]
                # Invoke DOM click directly (no pointerdown) so flushRef itself is exercised.
                page.get_by_role("button", name="変更を保存", exact=True).evaluate("b => b.click()")
                page.locator("summary").filter(has_text="架空の修正版").click()
                expect(human).to_have_value("unknown")
                expect(page.locator("details[name='active-draft'][open]")).not_to_contain_text(
                    "確認時間"
                )
                expect(page.get_by_text("未保存の変更があります", exact=False)).to_have_count(0)
                assert (
                    isinstance(posts[-1][1]["review"]["seconds"], int)
                    and posts[-1][1]["review"]["seconds"] >= 1
                    and posts[-1][1]["review"]["human"] == "error"
                )
                page.get_by_label("判断の理由").fill("再確認")
                page.get_by_role("checkbox").check()
                expect(approve).to_be_enabled()
                early_desk["articles"] = [
                    dict(
                        DRAFT,
                        id="b" * 64,
                        state="AUDIT",
                        editable=False,
                        flags=[],
                        claims=[],
                        judge="hold",
                        title="照合保留分",
                    )
                ]
                page.get_by_role("button", name="更新", exact=True).click()
                expect(state_button(inbox, "held")).to_contain_text("0")
                state_button(inbox, "history").click()
                expect(inbox).to_contain_text("掲載見送り・却下・期限切れ")
                audit_row = page.locator("summary").filter(has_text="照合保留分")
                expect(audit_row).to_contain_text("評価専用")
                audit_row.click()
                expect(approve).to_have_count(0)
                page.get_by_label("判断の理由").fill("保留の根拠を確認")
                assess = page.get_by_role("button", name="判定を記録", exact=True)
                expect(assess).to_be_disabled()
                human.select_option("error")
                assess.click()
                expect(page.get_by_text("更新しました。")).to_be_visible()
                assert posts[-1][1]["action"] == "assess"
                page.get_by_role("button", name="AI評価", exact=True).click()
                panel = page.get_by_role("region", name="AIが見送った論文の確認")
                expect(panel).not_to_contain_text("選定結果はまだ")
                panel.get_by_role("button", name="未点検 1件").click()
                expect(panel.locator("summary")).to_contain_text("2026-12-17")
                panel.locator("summary").click()
                entry = inspection["entries"][0]
                expect(panel.get_by_role("link")).to_have_attribute("href", entry["item"]["url"])
                expect(panel).to_contain_text(entry["item"]["reason"])
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                panel.get_by_role("button", name="紹介する価値があった").click()
                expect(panel.get_by_role("button", name="未点検 0件")).to_be_visible()
                panel.get_by_role("button", name="点検済み 1件").click()
                panel.locator("summary").click()
                expect(panel).to_contain_text("紹介する価値があった論文 1件")
                expect(panel.get_by_role("button", name="見送りでよい")).to_have_count(0)
                expect(panel.get_by_role("link")).to_have_attribute("href", entry["item"]["url"])
                path, payload = posts[-1]
                assert path == "/api/admin/inspection"
                assert 0 <= payload.pop("seconds") <= 7200
                assert payload == dict(day="2026-12-17", id="f" * 64, version=2, mistaken=True)
                page.get_by_role("button", name="原稿", exact=True).click()
                inspection["selection_alert"] = "overdue"
                page.get_by_role("button", name="更新", exact=True).click()
                expect(page.get_by_role("alert").filter(has_text="6時45分")).to_be_visible()
                inspection["selection_alert"] = "failed"
                page.get_by_role("button", name="更新", exact=True).click()
                expect(page.get_by_role("alert").filter(has_text="選定が失敗")).to_be_visible()
            else:
                check_discovery(page, reads, posts)
                page.get_by_text("情報源を追加").click()
                page.get_by_label("表示名").fill("検証用")
                page.get_by_label("RSSのURL", exact=True).fill(HOME + "rss")
                page.get_by_text("保存", exact=True).click()
                expect(page.get_by_text("更新しました。")).to_be_visible()
                assert posts[-1][0] == "/api/admin/source" and posts[-1][1]["enabled"] is False
                page.get_by_role("button", name="試読", exact=True).click()
                page.get_by_text("試読の集計を表示").click()
                page.get_by_text("集計を確定し、教材と回答を削除").click()
                expect(page.get_by_text("更新しました。")).to_be_visible()
                assert posts[-1] == ("/api/admin/trial/close", {"version": "v1"})
            page.get_by_role("button", name="設定", exact=True).click()
            if early:
                expect(page.get_by_text("運転と費用の記録")).to_have_count(0)
            expect(page.get_by_text("公開範囲　本人限定", exact=True)).to_have_count(int(early))
            page.get_by_text("一時停止する").click()
            expect(page.get_by_text("更新しました。")).to_be_visible()
            assert posts[-1] == ("/api/admin/control", {"enabled": False, "revision": 4})
            warning = page.get_by_role("alert").filter(has_text="日次処理は停止中です。")
            expect(warning).to_be_visible()
            if width == 320:
                expect(warning).to_contain_text("AWSの定期起動が無効です。")
            page.get_by_role("button", name="原稿", exact=True).click()
            expect(warning).to_be_visible()
            performance = page.get_by_role("button", name="運転実績", exact=True)
            if early:
                expect(performance).to_have_count(0)
            else:
                performance.click()
                expect(page.get_by_label("配信日", exact=True)).to_have_count(0)
                usage = page.get_by_role("region", name="読者の利用状況（全期間）")
                expect(usage.locator("dd")).to_have_text(["5 回", "2 回"])
                page.get_by_role("button", name="原稿", exact=True).click()
            if early and preview:
                page.get_by_role("button", name="← 記事一覧へ").click()
                footer.get_by_role("button", name="過去の原稿へ").click()
                expect(page.get_by_text("本人限定・実論文プレビュー")).to_be_visible()
                expect(page.get_by_text("表示できる原稿がありません")).to_be_visible()
                assert reads[-1] == "/api/admin/pilot/news"
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                footer.get_by_role("button", name="運営画面へ").click()
                page.locator("summary").filter(has_text="過去の原稿").click()
                expect(page.get_by_role("button", name="設定", exact=True)).to_have_count(0)
                page.get_by_label("判断の理由").fill("出典を確認")
                page.get_by_role("checkbox").check()
                page.get_by_role("button", name="確認済みにする").click()
                expect(page.get_by_text("更新しました。")).to_be_visible()
                assert posts[-1][0] == "/api/admin/pilot/decision"
                assert reads[-1] == "/api/admin/pilot/desk"
                page.get_by_role("button", name="← 記事一覧へ").click()
                footer.get_by_role("button", name="日次記事へ").click()
                expect(page.get_by_text("本日の新着なし")).to_be_visible()
                assert reads[-1] == "/api/v1/news"
        else:
            assert reads == ["/api/v1/session", "/api/v1/news"]
            check_filters(page)
            today = page.locator(".mast time").get_attribute("datetime")
            paper.update(primary=5, date=today, news_kind="paper")
            page_papers.extend(
                [
                    dict(
                        paper,
                        entry_id="product",
                        title=product["title"],
                        date=today,
                        news_kind="product",
                    ),
                    dict(paper, date=today, news_kind="paper"),
                    dict(
                        paper, entry_id="9" * 64, primary=4, date="2025-01-01", title="過去の記事"
                    ),
                ]
            )
            page.get_by_role("button", name="記事一覧", exact=True).click()
            expect(page.locator(".story-card .news-kind")).to_have_text(
                ["製品ニュース", "論文", "論文"]
            )
            expect(page.locator(".result-count .fresh")).to_have_text("今日の新着 2件")
            expect(page.locator(".story-card .sample-badge")).to_have_count(0)
            page.locator(".story-card .save").first.click()
            expect(page.locator(".save-notice")).to_contain_text("再読み込みで消えます")
            page.get_by_role("link", name=product["title"]).click()
            expect(page.locator(".article-meta .news-kind")).to_have_text("製品ニュース")
            expect(page.locator(".story-body")).to_have_count(0)
            expect(page.locator(".connection p").first).to_have_text("関連　解説")
            expect(page.locator(".practice")).to_have_count(1)
            expect(page.locator(".practice")).not_to_have_attribute("open", "")
            expect(page.locator(".outcome, .notes, .quiz")).to_have_count(0)
            assert page.evaluate(
                "document.documentElement.scrollWidth<=document.documentElement.clientWidth"
            )
            page.locator(".practice > summary").press("Enter")
            expect(page.locator(".reflection")).to_be_visible()
            expect(page.locator(".reflection .situation")).to_have_text("問い")
            expect(page.get_by_role("button", name="採点して解説を読む")).to_have_count(0)
            expect(page.locator(".reflection details p")).not_to_be_visible()
            page.locator(".reflection").get_by_text("着眼点を見る", exact=True).click()
            expect(page.locator(".reflection details p")).to_have_text("要点")
            expect(page.locator(".reflection details p")).to_be_visible()
            assert page.evaluate(
                "document.documentElement.scrollWidth<=document.documentElement.clientWidth"
            )
            page.locator(".lesson-jump").press("Enter")
            expect(page.locator("#lesson-connection")).to_be_focused()
            page.locator(".back").last.scroll_into_view_if_needed()
            expect(page.locator(".next-story")).to_contain_text("同じ講義から、もう1本")
            expect(page.locator(".next-story")).to_contain_text("過去の記事")
            page.locator(".next-story").click()
            expect(page.locator("#article-title")).to_have_text("過去の記事")
            expect(page.get_by_text("設問の準備中です。", exact=True)).to_be_visible()
            expect(page.locator(".practice, .quiz, .connection, .outcome, .notes")).to_have_count(0)
            for hidden_text in (
                marks["rationale"],
                *marks["conditions"],
                lesson["explanation"],
                lesson["discussion"],
                lesson["focus"],
                "漏えい検知-関係",
                "漏えい検知-解説",
                "漏えい検知-着眼点",
                "漏えい検知-問い",
                "漏えい検知-状況",
                "漏えい検知-案A",
                "漏えい検知-理由1",
            ):
                expect(page.locator("main")).not_to_contain_text(hidden_text)
            assert page.evaluate(
                "document.documentElement.scrollWidth<=document.documentElement.clientWidth"
            )
            page.go_back()
            expect(page.locator("#article-title")).to_have_text(product["title"])
            page.locator(".back").last.scroll_into_view_if_needed()
            expect(page.locator(".next-story")).to_contain_text("過去の記事")
            page_papers.pop()
            page.locator(".back").last.click()
            page.get_by_role("link", name=product["title"]).click()
            page.locator(".back").last.scroll_into_view_if_needed()
            expect(page.locator(".next-story")).to_contain_text("今日のほかのニュース")
            expect(page.locator(".next-story")).to_contain_text(paper["title"])
            page.locator(".next-story").click()
            expect(page.locator("#article-title")).to_have_text(paper["title"])
            page.go_back()
            expect(page.locator("#article-title")).to_have_text(product["title"])
            assert all(not path.startswith("/api/admin/") for path in reads)
            page.locator(".back").last.click()
            expect(page.locator(".story-card")).to_have_count(2)
            page.route(
                "**/api/v1/news?*", lambda r: r.fulfill(status=503, json={"code": "UNAVAILABLE"})
            )
            with page.expect_response(lambda r: r.status == 503, timeout=5000):
                page.get_by_role("link", name=product["title"]).click()
                page.locator(".back").last.scroll_into_view_if_needed()
            expect(page.locator(".next-story")).to_have_count(0)
            expect(page.locator("#article-title")).to_have_text(product["title"])
            page.unroute("**/api/v1/news?*")
            page.evaluate("""() => {
                history.pushState({}, "", "/?entry=product");
                dispatchEvent(new PopStateEvent("popstate"));
            }""")
            footer = page.locator("footer.source")
            expect(footer.get_by_role("heading", name="出典", exact=True)).to_be_visible()
            expect(footer.locator("li")).to_have_count(4)
            expect(footer.locator("li").first).to_contain_text(
                "公式発表" if width == 320 else "報道記事"
            )
            expect(footer.locator("li").nth(1)).to_contain_text("併記テスト発行元")
            expect(footer.locator("li").nth(1)).to_contain_text("公開記録")
            expect(footer.locator("time")).to_have_text(
                ["2026-12-16 公開", "2026-12-16 公開"]
            )
            expect(footer.locator("li").last).to_contain_text("種別未確認")
            check_attribution(footer, product["url"])
            link = page.locator(f'.source a:not([href="{LICENSE}"])')
            expect(link).to_have_count(2)
            expect(link.nth(0)).to_contain_text(product["source"])
            expect(link.nth(0)).to_have_attribute("href", product["url"])
            expect(link.nth(0)).to_have_attribute("rel", "noopener noreferrer")
            expect(link.nth(1)).to_contain_text("公開記録を開く（")
            expect(link.nth(1)).to_have_attribute("href", product["url"])
            expect(link.nth(1)).to_have_attribute("rel", "noopener noreferrer")
    if preview or role != "operator":
        assert DISCOVERY not in reads
    elif discovery_enabled:
        assert DISCOVERY in reads
    if role != "operator":
        assert not page.get_by_text("運営画面へ").count()
    assert not errors and page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.close()


def check_issue11_corrections(chrome, out, width):
    """Verify Issue #11 correction contract UI, guards, errors, and final approval flow."""
    hold_id = "c" * 64
    news_id = "d" * 64
    set_id = "e" * 64
    prop_1 = "1" * 64
    prop_2 = "2" * 64
    edit_until = "2027-02-09T06:30:00+09:00"
    approval_until = "2027-02-09T06:45:00+09:00"
    expires_at = "2027-02-09T06:30:00+09:00"

    base_article = dict(
        id=hold_id,
        version=2,
        date="2027-02-09",
        state="HELD",
        release_hold=True,
        release_granted=True,
        editable=True,
        title="架空の要修正記事",
        summary="従来比40%改善しました。2026年12月20日から一般提供です。",
        explanation="全リージョンで利用できます。",
        focus="着眼点",
        discussion="問い",
        primary=4,
        why="理由",
        strength="強",
        original_title="Example Runtime 2.4",
        url=HOME + "release-2-4",
        facts=[
            "2026年12月20日にプレビュー版を公開、一般提供は2027年1月15日予定。",
            "社内テストでは中央値レイテンシを最大35%短縮した。",
        ],
        source_version="v1",
        discovery_source_ids=["web_search.ja"],
        evidence_sources=[
            dict(display_name="Example Labs", url=HOME + "release-2-4", fact_indices=[0, 1]),
            dict(
                display_name="Example Labs (Release Notes)",
                url=HOME + "release-2-4",
                fact_indices=[],
            ),
        ],
        claims=[],
        flags=[],
        with_question=False,
        findings=[
            dict(
                field="summary",
                position=1,
                category="VALUE_UNMATCHED",
                reason="数値の条件が異なります。",
            )
        ],
    )
    proposals = [
        dict(
            proposal_id=prop_1,
            field="summary",
            position=1,
            before="従来比40%改善しました。",
            after="社内テストでは中央値レイテンシを最大35%短縮したと報告しています。",
            category="数値・単位不一致",
            reason="",
            fact_indices=[1],
        ),
        dict(
            proposal_id=prop_2,
            field="explanation",
            position=1,
            before="全リージョンで利用できます。",
            after="米国東部・東京の2リージョンから段階的に拡大します。",
            category="考察の前提不足",
            reason="対象リージョンを出典に合わせてください。",
            fact_indices=[0],
        ),
    ]
    ready_set = dict(
        id=set_id,
        base_version=2,
        state="READY_TO_REVIEW",
        items=proposals,
        error_code=None,
        retry_at=None,
        expires_at=expires_at,
    )
    passed_article = dict(
        base_article,
        id=news_id,
        version=1,
        state="READY",
        release_hold=False,
        summary="社内テストでは中央値レイテンシを最大35%短縮したと報告しています。2026年12月20日にプレビュー公開。",
        claims=[dict(kind="fact", text="主張1", verdict="一致", reason="出典2で確認", evidence=[1])],
        findings=[],
        correction=dict(
            phase="IDLE",
            proposal_set=None,
            blocked_reason="INVALID_STATE",
            retry_at=None,
            edit_until=edit_until,
            approval_until=approval_until,
            proposal_count=1,
            manual_count=1,
            previous_hold_id=hold_id,
            last_revision=dict(
                proposal_set_id=set_id,
                base_version=2,
                revised_version=3,
                prior_body=dict(
                    title=base_article["title"],
                    summary=base_article["summary"],
                    explanation=base_article["explanation"],
                    focus=base_article["focus"],
                    discussion=base_article["discussion"],
                ),
                decisions=[
                    dict(proposal_id=prop_1, decision="accept"),
                    dict(proposal_id=prop_2, decision="skip"),
                ],
                proposals=proposals,
                instruction="語尾を整える",
                comparison=dict(resolved=1, persisting=0, added=0),
                revised_at="2027-02-09T06:10:00+09:00",
            ),
        ),
    )

    desk_state = dict(
        server_now="2027-02-09T06:05:00+09:00",
        articles=[dict(base_article)],
        reviews=[],
        sources=[],
        metrics=dict(
            published=0,
            answers=0,
            views=0,
            last_monitor="OK",
            spent_micro_usd=0,
            budget_status="OK",
        ),
        control=dict(
            enabled=True,
            revision=1,
            source="arXiv cs.CL",
            until="2027-03-01",
            limit_micro_usd=10000,
            live=True,
        ),
    )
    posts = []
    errors = []
    prop_attempts = {"count": 0}
    rev_attempts = {"count": 0}

    def fulfill_desk(route):
        route.fulfill(json=desk_state)

    def handler(route):
        req = route.request
        url = urlsplit(req.url)
        if req.url.startswith(AUTH + "/oauth2/authorize?"):
            q = parse_qs(url.query)
            back = HOME + "?" + urlencode(dict(state=q["state"][0], code="ok"))
            return route.fulfill(content_type="text/html", body=f'<a href="{back}">Confirm</a>')
        if req.url == AUTH + "/oauth2/token":
            return route.fulfill(
                headers={"Access-Control-Allow-Origin": HOME.rstrip("/")},
                json=dict(token_type="Bearer", access_token="synthetic", expires_in=900),
            )
        if not req.url.startswith(HOME):
            return route.abort()
        if url.path == "/owner.json":
            return route.fulfill(json=dict(login=AUTH, client="synthetic"))
        if url.path == "/api/v1/session":
            assert req.headers["authorization"] == "Bearer synthetic"
            return route.fulfill(json=dict(role="operator", private_features=False))
        if url.path == "/api/v1/news":
            return route.fulfill(
                json=dict(
                    status="PENDING",
                    total=0,
                    issue_day="2027-02-09",
                    today_count=0,
                    updated_at=None,
                    items=[],
                    next_cursor=None,
                )
            )
        if url.path == "/api/admin/pilot/status":
            return route.fulfill(json=dict(until=None))
        if url.path == "/api/admin/desk":
            return fulfill_desk(route)
        if url.path == "/api/admin/release/proposals":
            body = req.post_data_json
            posts.append((url.path, body))
            prop_attempts["count"] += 1
            if prop_attempts["count"] == 1:
                return route.fulfill(status=500, json=dict(code="INTERNAL_ERROR"))
            desk_state["articles"] = [
                dict(
                    base_article,
                    version=3,
                    correction=dict(
                        phase="PROPOSING",
                        proposal_set=dict(
                            id=set_id,
                            base_version=2,
                            state="PROPOSING",
                            items=[],
                            error_code=None,
                            retry_at="2027-02-09T06:06:00+09:00",
                            expires_at=expires_at,
                        ),
                        blocked_reason="IN_PROGRESS",
                        retry_at="2027-02-09T06:06:00+09:00",
                        edit_until=edit_until,
                        approval_until=approval_until,
                        proposal_count=1,
                        manual_count=0,
                    ),
                )
            ]
            return route.fulfill(
                status=202,
                json=dict(id=hold_id, version=3, outcome="queued", phase="PROPOSING"),
            )
        if url.path == "/api/admin/release/revisions":
            body = req.post_data_json
            posts.append((url.path, body))
            rev_attempts["count"] += 1
            if rev_attempts["count"] == 1:
                return route.fulfill(status=400, json=dict(code="INVALID_INSTRUCTION"))
            if rev_attempts["count"] == 2:
                desk_state["articles"] = [
                    dict(
                        base_article,
                        version=4,
                        correction=dict(
                            phase="IDLE",
                            proposal_set=dict(ready_set, base_version=4),
                            blocked_reason=None,
                            retry_at=None,
                            edit_until=edit_until,
                            approval_until=approval_until,
                            proposal_count=3,
                            manual_count=0,
                        ),
                    )
                ]
                return route.fulfill(status=409, json=dict(code="REVISION_MISMATCH"))
            assert body["version"] == 4
            assert body["proposal_set_id"] == set_id
            assert body["instruction"] == "語尾を整える"
            assert len(body["decisions"]) == 2
            desk_state["articles"] = [passed_article]
            return route.fulfill(
                status=202,
                json=dict(id=hold_id, version=5, outcome="queued", phase="RECHECK"),
            )
        if url.path == "/api/admin/decision":
            body = req.post_data_json
            posts.append((url.path, body))
            desk_state["articles"] = []
            return route.fulfill(json=dict(ok=True))
        if url.path.startswith("/api/"):
            return route.fulfill(status=404, json=dict(code="NOT_FOUND"))
        path = (out / ("index.html" if url.path == "/" else url.path[1:])).resolve()
        if not path.is_relative_to(out) or not path.is_file():
            return route.abort()
        return route.fulfill(path=path)

    page = chrome.new_page(viewport=dict(width=width, height=900))
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: d.accept())
    page.route("**/*", handler)
    page.goto(HOME)
    page.get_by_text("ログイン →").click()
    page.get_by_text("Confirm").click()
    page.get_by_role("button", name="運営画面へ").click()
    page.get_by_role("group", name="原稿の状態").get_by_role("button", name="要修正").click()

    def ensure_open():
        card = page.locator("details").filter(has_text="架空の要修正記事").first
        if card.get_attribute("open") is None:
            card.locator("summary").first.click()

    # 1. Legacy server without correction field hides AI proposal UI
    ensure_open()
    provenance = page.get_by_label("発見経路と根拠の出典")
    evidence_items = provenance.locator("li")
    expect(evidence_items).to_have_count(2)
    expect(evidence_items.nth(0)).to_contain_text("Example Labs")
    expect(evidence_items.nth(0)).to_contain_text("（出典 1・2）")
    expect(evidence_items.nth(0).get_by_role("link")).to_have_attribute(
        "href", HOME + "release-2-4"
    )
    expect(evidence_items.nth(1)).to_contain_text("Example Labs (Release Notes)")
    expect(evidence_items.nth(1)).not_to_contain_text("（出典")
    expect(evidence_items.nth(1).get_by_role("link")).to_have_attribute(
        "href", HOME + "release-2-4"
    )
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    expect(page.get_by_role("button", name="AIに修正案を作らせる")).to_have_count(0)
    expect(page.locator("summary").filter(has_text="原稿を編集")).to_be_visible()
    assert not posts

    # 2. Switch to correction-enabled article; viewing/refreshing triggers zero POSTs
    desk_state["articles"] = [
        dict(
            base_article,
            correction=dict(
                phase="IDLE",
                proposal_set=None,
                blocked_reason=None,
                retry_at=None,
                edit_until=edit_until,
                approval_until=approval_until,
                proposal_count=0,
                manual_count=0,
            ),
        )
    ]
    page.get_by_role("button", name="更新", exact=True).click()
    ensure_open()
    gen_btn = page.get_by_role("button", name="AIに修正案を作らせる")
    expect(gen_btn).to_be_visible()
    assert not posts

    # 3. 500 retry reuses exact same idempotency_key, then 202 enters PROPOSING lock
    gen_btn.click()
    expect(page.get_by_text("二重受付を防げます")).to_be_visible()
    gen_btn.click()
    expect(page.get_by_text("AI修正案の作成を受け付けました。")).to_be_visible()
    ensure_open()
    expect(page.get_by_text("AI処理が進行中のため、修正案の操作と直接編集をロックしています。")).to_be_visible()
    assert posts[0][0] == "/api/admin/release/proposals"
    assert posts[1][0] == "/api/admin/release/proposals"
    assert posts[0][1]["idempotency_key"] == posts[1][1]["idempotency_key"]
    expect(page.locator("summary").filter(has_text="原稿を編集")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")

    # 4. READY_TO_REVIEW with proposal_count === 3 still allows revisions & direct edit
    desk_state["articles"] = [
        dict(
            base_article,
            version=3,
            correction=dict(
                phase="IDLE",
                proposal_set=dict(ready_set, base_version=3),
                blocked_reason=None,
                retry_at=None,
                edit_until=edit_until,
                approval_until=approval_until,
                proposal_count=3,
                manual_count=0,
            ),
        )
    ]
    page.get_by_role("button", name="更新", exact=True).click()
    ensure_open()
    expect(page.get_by_text("提案作成 3 / 3回")).to_be_visible()
    expect(page.get_by_text("理由を表示できません。該当箇所と出典の事実を確認してください。")).to_be_visible()
    expect(page.get_by_text("出典 2「社内テストでは中央値レイテンシを最大35%短縮した。」")).to_be_visible()
    expect(page.locator("summary").filter(has_text="原稿を編集")).to_be_visible()
    expect(page.get_by_role("button", name="未判断が 2件あります")).to_be_disabled()

    # All-skip + empty instruction stays disabled
    page.get_by_role("button", name="すべて見送り").click()
    expect(page.get_by_role("button", name="変更なしのため実行不可")).to_be_disabled()
    expect(page.get_by_text("全案見送り・追加指示なしのため")).to_be_visible()

    # Over 300 code points sets aria-invalid
    inst_box = page.get_by_label("追加の修正指示（任意）")
    inst_box.fill("あ" * 301)
    expect(inst_box).to_have_attribute("aria-invalid", "true")
    expect(page.get_by_text("追加指示が300字を超えています")).to_be_visible()

    # Partial accept + instruction + direct-edit discard warning + unsaved direct edit disables AI submit
    inst_box.fill("語尾を整える")
    page.locator(f'input[name$="{prop_1}"][value="accept"]').check()
    expect(page.locator("summary").filter(has_text="原稿を編集")).to_be_visible()
    page.locator("summary").filter(has_text="原稿を編集").click()
    expect(page.get_by_text("入力中のAI修正案の採否選択・追加指示は無効になり破棄されます。")).to_be_visible()
    summary_input = page.locator('textarea[name="summary"]')
    orig_summary = summary_input.input_value()
    summary_input.fill(orig_summary + "一時編集")
    expect(page.get_by_role("button", name="選択した方針で改稿・再照合を依頼")).to_be_disabled()
    expect(page.get_by_text("直接編集に未保存の変更があります。")).to_be_visible()
    summary_input.fill(orig_summary)
    page.locator("summary").filter(has_text="原稿を編集").click()

    panel = page.get_by_role("region", name="AI修正案と改稿・再照合")

    # 400 INVALID_INSTRUCTION
    submit_rev = page.get_by_role("button", name="選択した方針で改稿・再照合を依頼")
    submit_rev.click()
    expect(panel.get_by_text("追加指示の形式または内容が受け付けられません")).to_be_visible()

    # 409 REVISION_MISMATCH discards old selections, locks old form, and forces reload to v4
    submit_rev.click()
    expect(panel.get_by_text("古い選択を破棄したため")).to_be_visible()
    expect(panel.get_by_role("button", name="最新の状態を取得")).to_be_visible()
    expect(panel.locator(f'input[name$="{prop_1}"][value="accept"]')).to_be_disabled()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    panel.get_by_role("button", name="最新の状態を取得").click()
    expect(page.get_by_text("原稿 v4", exact=False)).to_be_visible()
    ensure_open()

    # Reselect on reloaded v4 and submit -> passes into new NEWS READY with previous_hold_id & last_revision
    page.locator(f'input[name$="{prop_1}"][value="accept"]').check()
    page.locator(f'input[name$="{prop_2}"][value="skip"]').check()
    page.get_by_label("追加の修正指示（任意）").fill("語尾を整える")
    page.get_by_role("button", name="選択した方針で改稿・再照合を依頼").click()
    assert posts[-1][0] == "/api/admin/release/revisions"
    assert posts[-1][1]["version"] == 4
    assert posts[-1][1]["idempotency_key"] != posts[-2][1]["idempotency_key"]
    assert posts[-1][1]["decisions"] == [
        dict(proposal_id=prop_1, decision="accept"),
        dict(proposal_id=prop_2, decision="skip"),
    ]

    page.get_by_role("group", name="原稿の状態").get_by_role("button", name="確認待ち").click()
    ensure_open()
    expect(page.get_by_text("AI修正案による改稿内容（最終承認前）")).to_be_visible()
    expect(page.get_by_text(hold_id)).to_be_visible()
    expect(page.get_by_text("解消 1件 ／ 継続 0件 ／ 新規 0件")).to_be_visible()
    expect(page.get_by_text("修正案の採用と掲載承認は別の操作です。")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")

    # Final approval sends NEW news_id and version=1 to /api/admin/decision
    page.get_by_role("button", name="記事を承認").click()
    expect(page.get_by_text("更新しました。")).to_be_visible()
    assert posts[-1][0] == "/api/admin/decision"
    assert posts[-1][1]["id"] == news_id
    assert posts[-1][1]["version"] == 1
    assert posts[-1][1]["action"] == "approve"
    assert not errors and page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome", headless=True)
        for width in (320, 390, 1180):
            check_issue11_corrections(chrome, Path(sys.argv[1]).resolve(), width)
            print("issue11", width, "OK")
        for width in (320, 1180):
            check(chrome, Path(sys.argv[1]).resolve(), "operator", width, early=True, manual=True)
            print("manual", width, "OK")
        for width in (320, 390, 1180):
            check(chrome, Path(sys.argv[1]).resolve(), "operator", width, early=True, shared=True)
            print("shared", width, "OK")
        for role, width in [
            ("reader", 320),
            ("reader", 390),
            ("reader", 1180),
            ("operator", 320),
            ("operator", 390),
            ("operator", 1180),
            ("trial", 320),
            ("unknown", 390),
        ]:
            check(chrome, Path(sys.argv[1]).resolve(), role, width)
            print(role, width, "OK")
        for width, preview in [(320, True), (390, False), (1180, True)]:
            check(
                chrome, Path(sys.argv[1]).resolve(), "operator", width, early=True, preview=preview
            )
            print("early", width, preview, "OK")
        chrome.close()
