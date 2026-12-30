"""Shared-daily insights Playwright checks extracted from verify_operations.py."""

import re

from playwright.sync_api import expect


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
        expect(stops_details.locator(":scope > summary")).to_have_text("ニュース候補の処理状況と停止理由")
        stops_details.locator(":scope > summary").click()
        expect(stops_details).to_have_attribute("open", "")
        expect(stops_details).to_contain_text(
            "ここではニュース候補だけを集計しています。『② 選定・生成・照合（AI）』とは集計対象が異なるため、見送り件数には加えられません。"
        )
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
