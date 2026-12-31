"""Offline Playwright regression check for Issue #40 Reader visibility & commentary ends.

Covers strictly:
1. Unapproved draft isolation: unapproved canary never appears in Reader list or on
   direct URL `/?entry=<id>` (`404 {"code": "UNAVAILABLE"}`) before or after publication.
2. Full readability to end-markers across 3 explanation+focus length profiles and both
   Reader paths (synthetic Japanese data only):
   - Short (`kind: "article"`, <150 chars total)
   - Near guideline upper limit (`kind: "article"`, 150-350 chars total)
   - Over guideline (`kind: "exercise"`, >350 chars total, quiz -> notes -> focus)
3. No clipping (`line-clamp`, `ellipsis`, overflow clip/hidden), no horizontal overflow,
   and no bounding-box overlap at 320px, 390px, and 1180px.
"""

from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

HOME = "https://journal.example.test/"
AUTH = "https://login.example.test"
DAY = "2026-12-19"

ID_SHORT = "1" * 64
ID_LIMIT = "2" * 64
ID_OVER = "3" * 64
ID_UNAPP = "4" * 64
QID_OVER = "b" * 64

EXP_SHORT = (
    "短い解説例：第4回の評価基準に沿って、最初に判定指標と対象件数を決めます。【短解説末尾】"
)
FOC_SHORT = "短い着眼点例：比較対象と母数の条件を先に確認します。【短着眼点末尾】"

EXP_LIMIT = (
    "目安上限付近の解説例：第5回の検索拡張では、出典に明記された絞り込み条件と、"
    "比較のための仮定を分けて読む必要があります。"
    "仮に同一の質問集合で関連度の低い文書だけを除けば適合率は上がりますが、"
    "必要な根拠を含む文書まで除外すると再現率が下がり取りこぼしが増えます。"
    "したがって単一の指標だけで良否を判断せず、除外ルールがどの文書群に作用したかを"
    "件数と代表例の両面から確認することが実務判断の前提になります。"
    "【上限付近解説末尾】"
)
FOC_LIMIT = (
    "出典の仕様と説明上の仮定を区別したうえで、"
    "除外条件によって適合率が改善したのか、"
    "同時に必要な文書まで失って再現率が低下していないかを、"
    "評価集合の件数・条件・代表例から段階的に確認しましょう。"
    "【上限付近着眼点末尾】"
)

EXP_OVER = (
    "超過境界の解説例：第8回のMLOpsでは、モデル出力のスコアを業務の振り分けに使うとき、"
    "しきい値そのものよりも、運用中にどの入力傾向へ変化したかを継続監視する仕組みが重要です。"
    "仮に導入時点の検証データで高い適合率を得ていても、"
    "問い合わせの種類や季節要因によってスコア分布が偏ると、"
    "自動処理へ回すべきでない案件が混入しやすくなります。"
    "そのため人手確認に回す割合、差し戻し率、再学習の判断基準をあらかじめ定め、"
    "異常が見られたときにどの工程へ戻すかを運用手順に含めておくことで、"
    "品質低下を早期に検知しやすくなります。"
    "さらに週次の確認では誤分類の多いカテゴリ別に件数と原因の傾向を記録し、"
    "一時的な外れ値か恒常的な分布変化かを切り分けて対応判断につなげます。"
    "【超過境界解説末尾】"
)
FOC_OVER = (
    "単一の精度数値だけで自動化の可否を決めず、"
    "運用中の分布変化を測る指標、人手確認に回すしきい値、"
    "見直し時のロールバック手順の三つが揃っているかを確認しましょう。"
    "【超過境界着眼点末尾】"
)

QUIZ_OVER = dict(
    situation="仮に、問い合わせ自動分類の精度が導入3か月後から徐々に低下しているとします。",
    choices=[
        "しきい値を上げ、確信度が低い案件は人手確認へ回しつつ入力傾向を調べる",
        "しきい値を下げて自動処理率を維持し、四半期後にまとめて確認する",
        "自動分類を即座に全停止し、検証用指標の再設計が終わるまで再開しない",
    ],
    conditions=[
        "人手確認の工数は増えるが誤処理を抑えながら原因を特定できる",
        "処理速度は保たれるが誤処理の見落としが増える恐れがある",
        "誤処理は防げるが業務負荷が急増し変化点の把握も遅れる",
    ],
    reasons=[
        "分布変化の原因が分からないまま自動化を広げると誤処理が累積するため",
        "四半期単位の集計で十分な精度変化しか起きないため",
        "一度精度が下がったモデルは運用中に改善できないため",
    ],
    rationale="原因特定の間は人手確認で安全側へ倒し、入力分布の変化を確認する。",
    answer=[0, 0],
)


def _cards() -> list[dict[str, object]]:
    return [
        dict(
            entry_id=ID_SHORT,
            entry_version="a" * 64,
            news_kind="product",
            title="架空の公開記事：短い解説",
            summary="短い解説・着眼点の末尾可読性テスト。",
            primary=4,
            related=[],
            date=DAY,
            source_names=["架空公式ブログ"],
        ),
        dict(
            entry_id=ID_LIMIT,
            entry_version="c" * 64,
            news_kind="product",
            title="架空の公開記事：目安上限付近",
            summary="150〜350字目安の上限付近テスト。",
            primary=5,
            related=[4],
            date=DAY,
            source_names=["架空公式ブログ"],
        ),
        dict(
            entry_id=ID_OVER,
            entry_version="d" * 64,
            news_kind="product",
            title="架空の公開記事：超過境界・設問あり",
            summary="350字超の設問経路テスト。",
            primary=8,
            related=[],
            date=DAY,
            source_names=["架空公式ブログ"],
        ),
    ]


def _detail(entry_id: str) -> dict[str, object]:
    cards = _cards()
    if entry_id == ID_SHORT:
        return dict(
            kind="article",
            article=cards[0],
            commentary=dict(
                relation="評価条件の設計",
                explanation=EXP_SHORT,
                focus=FOC_SHORT,
                discussion="最初に固定すべき指標は何ですか？",
            ),
            sources=[dict(issuer="架空公式ブログ", url=HOME + "source/short")],
            record_events=False,
        )
    if entry_id == ID_LIMIT:
        return dict(
            kind="article",
            article=cards[1],
            commentary=dict(
                relation="検索拡張の評価",
                explanation=EXP_LIMIT,
                focus=FOC_LIMIT,
                discussion="除外ルールで再現率が落ちたかをどう確かめますか？",
            ),
            sources=[dict(issuer="架空公式ブログ", url=HOME + "source/limit")],
            record_events=False,
        )
    if entry_id == ID_OVER:
        return dict(
            kind="exercise",
            article=cards[2],
            question=dict(
                question_id=QID_OVER,
                question_version="e" * 64,
                challenge=dict(
                    situation=QUIZ_OVER["situation"],
                    choices=QUIZ_OVER["choices"],
                    reasons=QUIZ_OVER["reasons"],
                ),
            ),
            operation=dict(
                operation_id="f" * 64,
                operation_expires_at="2027-01-10T23:59:59+09:00",
            ),
            sources=[dict(issuer="架空公式ブログ", url=HOME + "source/over")],
            record_events=False,
        )
    raise KeyError(entry_id)


def _assert_not_clipped(page, selector: str, ctx: str) -> None:
    result = page.evaluate(
        """({ selector }) => {
            let matched = 0;
            const out = [];
            for (const el of document.querySelectorAll(selector)) {
                const cs = getComputedStyle(el);
                if (cs.display === 'none' || cs.visibility === 'hidden') continue;
                const r = el.getBoundingClientRect();
                if (r.width === 0 || r.height === 0) continue;
                matched += 1;
                if (r.right > window.innerWidth + 1) {
                    out.push({ node: el.tagName, issue: 'right-overflow', right: r.right, iw: window.innerWidth });
                }
                let cur = el;
                while (cur && cur !== document.documentElement) {
                    const style = getComputedStyle(cur);
                    if (style.webkitLineClamp && style.webkitLineClamp !== 'none') {
                        out.push({ node: cur.tagName, issue: 'line-clamp', value: style.webkitLineClamp });
                    }
                    if (style.textOverflow === 'ellipsis' && cur.scrollWidth > cur.clientWidth + 1) {
                        out.push({ node: cur.tagName, issue: 'ellipsis' });
                    }
                    if ((style.overflowY === 'hidden' || style.overflowY === 'clip') && cur.scrollHeight > cur.clientHeight + 2) {
                        out.push({ node: cur.tagName, issue: 'vertical-clip', sh: cur.scrollHeight, ch: cur.clientHeight });
                    }
                    if ((style.overflowX === 'hidden' || style.overflowX === 'clip') && cur.scrollWidth > cur.clientWidth + 2) {
                        out.push({ node: cur.tagName, issue: 'horizontal-clip', sw: cur.scrollWidth, cw: cur.clientWidth });
                    }
                    cur = cur.parentElement;
                }
            }
            return { matched, issues: out };
        }""",
        {"selector": selector},
    )
    assert result["matched"] >= 1, f"{ctx} matched 0 visible elements for {selector}"
    assert not result["issues"], f"{ctx} clipped: {result['issues']}"


def _assert_no_overlap(page, selector: str, ctx: str) -> None:
    result = page.evaluate(
        """({ selector }) => {
            const els = [];
            for (const el of document.querySelectorAll(selector)) {
                const cs = getComputedStyle(el);
                if (cs.display === 'none' || cs.visibility === 'hidden') continue;
                const r = el.getBoundingClientRect();
                if (r.width < 1 || r.height < 1) continue;
                els.push({ rect: r, text: (el.innerText || '').trim().slice(0, 20) });
            }
            const found = [];
            for (let i = 0; i < els.length; i++) {
                for (let j = i + 1; j < els.length; j++) {
                    const a = els[i].rect;
                    const b = els[j].rect;
                    const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
                    const oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
                    if (ox > 1.5 && oy > 1.5) {
                        found.push({ a: els[i].text, b: els[j].text, ox, oy });
                    }
                }
            }
            return { matched: els.length, overlaps: found };
        }""",
        {"selector": selector},
    )
    assert result["matched"] >= 2, f"{ctx} matched fewer than 2 visible elements for {selector}"
    assert not result["overlaps"], f"{ctx} overlap: {result['overlaps']}"


def _assert_no_h_overflow(page, ctx: str) -> None:
    ok = page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert ok, f"{ctx} horizontal overflow"


def _open_direct_entry(page, entry_id: str) -> None:
    # Simulates SPA direct-URL navigation while signed in (auth token stays in memory;
    # this does not exercise a cold browser reload).
    page.evaluate(
        "id => { history.pushState({}, '', '/?entry=' + id); "
        "window.dispatchEvent(new PopStateEvent('popstate')); }",
        entry_id,
    )


def run_for_width(browser, out: Path, width: int) -> None:
    state = {"published": False}
    detail_404_paths: list[str] = []
    errors: list[str] = []
    unexpected: list[str] = []
    page = browser.new_page(offline=True, viewport={"width": width, "height": 844})
    page.set_default_timeout(6000)
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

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
            return r.fulfill(json=dict(role="reader"))
        if path == "/api/v1/news" and req.method == "GET":
            items = _cards() if state["published"] else []
            return r.fulfill(
                json=dict(
                    status="PUBLISHED" if state["published"] else "PENDING",
                    total=len(items),
                    issue_day=DAY,
                    today_count=len(items),
                    updated_at=f"{DAY}T07:00:00+09:00" if state["published"] else None,
                    items=items,
                    next_cursor=None,
                )
            )
        if path.endswith("/interest") and req.method == "GET":
            return r.fulfill(status=404, json=dict(code="UNAVAILABLE"))
        if path.startswith("/api/v1/news/") and req.method == "GET":
            entry_id = path.rsplit("/", 1)[-1]
            if not state["published"] or entry_id == ID_UNAPP:
                detail_404_paths.append(path)
                return r.fulfill(status=404, json=dict(code="UNAVAILABLE"))
            return r.fulfill(json=_detail(entry_id))
        if path == f"/api/v1/practice/{QID_OVER}/answers" and req.method == "POST":
            return r.fulfill(
                json=dict(
                    entry_id=ID_OVER,
                    entry_version="d" * 64,
                    question_version="e" * 64,
                    correct=True,
                    choice_correct=True,
                    reason_correct=True,
                    already_counted=False,
                    solution=dict(
                        choice=0,
                        reason=0,
                        conditions=QUIZ_OVER["conditions"],
                        rationale=QUIZ_OVER["rationale"],
                    ),
                    commentary=dict(
                        relation="運用監視とロールバック",
                        explanation=EXP_OVER,
                        focus=FOC_OVER,
                        discussion="次にどの指標から監視を始めますか？",
                    ),
                )
            )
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

    # Before publication: list is empty and direct URL for unapproved ID returns 404.
    expect(page.get_by_text("掲載中の記事はありません")).to_be_visible()
    expect(page.locator(f'a[id="link-{ID_UNAPP}"]')).to_have_count(0)
    before_404 = len(detail_404_paths)
    _open_direct_entry(page, ID_UNAPP)
    expect(page.get_by_text("現在この記事は閲覧できません。")).to_be_visible()
    assert detail_404_paths[before_404:] == [f"/api/v1/news/{ID_UNAPP}"]
    expect(page.locator(".connection")).to_have_count(0)
    expect(page.locator(".practice")).to_have_count(0)

    # Publish 3 cards while keeping ID_UNAPP unpublished.
    state["published"] = True
    page.get_by_role("button", name="記事一覧へ").click()
    expect(page.locator(".story-card")).to_have_count(3)
    expect(page.locator(f'a[id="link-{ID_UNAPP}"]')).to_have_count(0)
    _assert_no_h_overflow(page, f"{width}:reader_list")
    _assert_no_overlap(page, ".story-card .meta > *", f"{width}:reader_list_meta")

    before_404 = len(detail_404_paths)
    _open_direct_entry(page, ID_UNAPP)
    expect(page.get_by_text("現在この記事は閲覧できません。")).to_be_visible()
    assert detail_404_paths[before_404:] == [f"/api/v1/news/{ID_UNAPP}"]
    expect(page.locator(".connection")).to_have_count(0)
    expect(page.locator(".practice")).to_have_count(0)
    page.get_by_role("button", name="記事一覧へ").click()
    expect(page.locator(".story-card")).to_have_count(3)

    # Short (<150) and near-limit (300-350) article paths.
    for entry_id, end_exp, end_foc, label in [
        (ID_SHORT, "【短解説末尾】", "【短着眼点末尾】", "short"),
        (ID_LIMIT, "【上限付近解説末尾】", "【上限付近着眼点末尾】", "limit"),
    ]:
        page.locator(f'a[id="link-{entry_id}"]').click()
        conn = page.locator(".connection > p")
        expect(conn).to_be_visible()
        expect(conn).to_contain_text(end_exp)
        page.locator(".practice > summary").click()
        page.locator(".reflection details summary").click()
        focus_p = page.locator(".reflection details p")
        expect(focus_p).to_be_visible()
        expect(focus_p).to_contain_text(end_foc)
        _assert_no_h_overflow(page, f"{width}:article_{label}")
        _assert_not_clipped(
            page, ".connection p, .reflection details p", f"{width}:article_{label}"
        )
        _assert_no_overlap(page, ".article-meta > *", f"{width}:meta_{label}")
        _assert_no_overlap(
            page,
            ".reading .sheet > section, .reading .sheet > .practice, .reading .sheet > .connection",
            f"{width}:sections_{label}",
        )
        page.get_by_role("button", name="一覧に戻る").first.click()
        expect(page.locator(".story-card")).to_have_count(3)

    # Over-limit (>350) exercise path (quiz -> notes -> focus).
    page.locator(f'a[id="link-{ID_OVER}"]').click()
    page.locator(".practice > summary").click()
    page.get_by_role("radiogroup", name="どの案を選びますか？").get_by_role("radio").nth(0).click()
    page.get_by_role("radiogroup", name="その理由は何ですか？").get_by_role("radio").nth(0).click()
    page.get_by_role("button", name="採点して解説を読む").click()
    notes = page.locator(".notes")
    expect(notes).to_be_visible()
    expect(notes).to_contain_text("【超過境界解説末尾】")
    notes.locator("details summary").click()
    notes_focus_p = notes.locator("details p")
    expect(notes_focus_p).to_be_visible()
    expect(notes_focus_p).to_contain_text("【超過境界着眼点末尾】")
    _assert_no_h_overflow(page, f"{width}:exercise_over")
    _assert_not_clipped(page, ".notes p, .notes details p", f"{width}:exercise_over")
    _assert_no_overlap(page, ".article-meta > *", f"{width}:meta_over")
    _assert_no_overlap(
        page,
        ".reading .sheet > section, .reading .sheet > .practice, .reading .sheet > .connection",
        f"{width}:sections_over",
    )
    _assert_no_overlap(
        page,
        ".notes > h2, .notes > p, .notes > h3, .notes > details",
        f"{width}:notes_over",
    )

    page.close()
    assert not errors, f"{width}px page errors: {errors}"
    assert not unexpected, f"{width}px unexpected requests: {unexpected}"


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python web/tests/verify_reader_commentary_40.py <web/out>", file=sys.stderr)
        return 2
    assert len(EXP_SHORT) + len(FOC_SHORT) < 150
    assert 300 <= len(EXP_LIMIT) + len(FOC_LIMIT) <= 350
    assert len(EXP_OVER) + len(FOC_OVER) > 350
    out = Path(sys.argv[1]).resolve()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        for width in (320, 390, 1180):
            run_for_width(browser, out, width)
            print("reader40", width, "OK")
        browser.close()
    print(
        "READER40_ALL_OK "
        f"short={len(EXP_SHORT) + len(FOC_SHORT)} "
        f"limit={len(EXP_LIMIT) + len(FOC_LIMIT)} "
        f"over={len(EXP_OVER) + len(FOC_OVER)} "
        "widths=320,390,1180"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
