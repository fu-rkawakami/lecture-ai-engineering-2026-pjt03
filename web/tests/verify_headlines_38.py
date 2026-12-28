"""Offline Playwright display verification for Issue #38 headlines (64 cases).

Exercises the real Reader list and Operator review queue components from `web/out`
using synthetic API responses across 8 fictional topics x 2 headline orders x
2 screens x 2 mobile widths (320px, 390px) = 64 checks.

Strictly checks full text, required phrase visibility, real Range glyph bounding
rects against ancestor clip bounds, line-clamping/ellipsis, horizontal overflow,
and network constraints (no unexpected requests; zero API writes).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

HOME = "https://journal.example.test/"
AUTH = "https://login.example.test"
DAY = "2026-12-28"

# 8 independent fictional topics x 2 orders = 16 headlines with fixed required phrases.
TOPICS: list[dict[str, object]] = [
    {
        "id": "paper-1",
        "kind_label": "論文①",
        "topic": "少数言語での精度改善",
        "news_kind": "paper",
        "primary": 4,
        "required": ("NamiSeg", "少数言語", "精度改善"),
        "name_first": "NamiSeg、少数言語の文書検索で精度改善を報告",
        "change_first": "少数言語の文書検索で精度改善、NamiSegが報告",
    },
    {
        "id": "paper-2",
        "kind_label": "論文②",
        "topic": "長文でのみ速度向上",
        "news_kind": "paper",
        "primary": 5,
        "required": ("KiriCache", "長文でのみ", "速度向上"),
        "name_first": "KiriCache、長文でのみ推論の速度向上を確認",
        "change_first": "長文でのみ推論が速度向上、KiriCacheで確認",
    },
    {
        "id": "bulletin-3",
        "kind_label": "公式更新③",
        "topic": "新機能の試験提供",
        "news_kind": "product",
        "primary": 3,
        "required": ("HarborFlow", "並列実行", "試験提供"),
        "name_first": "HarborFlow、並列実行の新機能を試験提供で開始",
        "change_first": "並列実行の新機能を試験提供、HarborFlowで開始",
    },
    {
        "id": "bulletin-4",
        "kind_label": "公式更新④",
        "topic": "地域限定の一般提供",
        "news_kind": "product",
        "primary": 6,
        "required": ("SoraIndex", "東京リージョン限定", "一般提供"),
        "name_first": "SoraIndex、東京リージョン限定で一般提供を開始",
        "change_first": "東京リージョン限定で一般提供を開始、SoraIndex",
    },
    {
        "id": "product-5",
        "kind_label": "製品⑤",
        "topic": "上位プラン限定",
        "news_kind": "product",
        "primary": 2,
        "required": ("MoriStudio", "監査ログ出力", "上位プラン限定"),
        "name_first": "MoriStudio、監査ログ出力を上位プラン限定で追加",
        "change_first": "上位プラン限定で監査ログ出力を追加、MoriStudio",
    },
    {
        "id": "product-6",
        "kind_label": "製品⑥",
        "topic": "旧版廃止予告",
        "news_kind": "product",
        "primary": 1,
        "required": ("TideAPI v1", "2027年6月", "廃止予告"),
        "name_first": "TideAPI v1、2027年6月での旧版廃止予告を発表",
        "change_first": "2027年6月で旧版廃止予告、TideAPI v1が対象",
    },
    {
        "id": "record-7",
        "kind_label": "公開記録⑦",
        "topic": "長い英数字の正式モデル名と対象製品",
        "news_kind": "product",
        "primary": 7,
        "required": (
            "Kuroshio-Ultra-3.5-Instruct-Preview-20261228",
            "MinatoCloud",
            "試験提供",
        ),
        "name_first": "Kuroshio-Ultra-3.5-Instruct-Preview-20261228、MinatoCloudで試験提供を開始",
        "change_first": "MinatoCloudで試験提供を開始、Kuroshio-Ultra-3.5-Instruct-Preview-20261228",
    },
    {
        "id": "record-8",
        "kind_label": "公開記録⑧",
        "topic": "旧版のサポート終了予告",
        "news_kind": "product",
        "primary": 8,
        "required": ("AobaRuntime 2.4", "2027年9月末", "サポート終了予告"),
        "name_first": "AobaRuntime 2.4、2027年9月末の旧版サポート終了予告",
        "change_first": "2027年9月末に旧版サポート終了予告、AobaRuntime 2.4",
    },
]

MEASURE_JS = """
async ({ selector, expectedTitle, requiredPhrases }) => {
  await document.fonts.ready;
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));

  const el = document.querySelector(selector);
  if (!el) {
    return { ok: false, issues: [`element not found: ${selector}`] };
  }

  const issues = [];
  const vw = window.innerWidth;
  const docScrollW = document.documentElement.scrollWidth;
  const bodyScrollW = document.body.scrollWidth;
  if (docScrollW > vw + 0.5) {
    issues.push(`doc horizontal overflow: scrollWidth=${docScrollW} > innerWidth=${vw}`);
  }
  if (bodyScrollW > vw + 0.5) {
    issues.push(`body horizontal overflow: scrollWidth=${bodyScrollW} > innerWidth=${vw}`);
  }

  const actualText = el.textContent ?? "";
  if (actualText !== expectedTitle) {
    issues.push(`text mismatch: actual=${JSON.stringify(actualText)}`);
  }

  const elStyle = getComputedStyle(el);
  const elRect = el.getBoundingClientRect();
  if (elRect.width <= 0 || elRect.height <= 0) {
    issues.push(`element has zero size: ${elRect.width}x${elRect.height}`);
  }
  if (elStyle.display === "none" || elStyle.visibility === "hidden" || parseFloat(elStyle.opacity) === 0) {
    issues.push(`element hidden by style: display=${elStyle.display} visibility=${elStyle.visibility} opacity=${elStyle.opacity}`);
  }

  // Check element & ancestors for clamping, ellipsis truncation, clip-path, and clip boxes.
  const clipBoxes = [];
  let node = el;
  while (node && node.nodeType === Node.ELEMENT_NODE) {
    const cs = getComputedStyle(node);
    const wClamp = cs.getPropertyValue("-webkit-line-clamp");
    const stdClamp = cs.getPropertyValue("line-clamp");
    for (const [prop, val] of [["-webkit-line-clamp", wClamp], ["line-clamp", stdClamp]]) {
      const n = parseInt(val, 10);
      if (Number.isFinite(n) && n > 0) {
        issues.push(`line clamp active on <${node.tagName.toLowerCase()}>: ${prop}=${val}`);
      }
    }
    if (cs.textOverflow === "ellipsis" && node.scrollWidth > node.clientWidth + 1) {
      issues.push(`ellipsis truncation on <${node.tagName.toLowerCase()}>: scrollWidth=${node.scrollWidth} > clientWidth=${node.clientWidth}`);
    }
    if (cs.clipPath && cs.clipPath !== "none") {
      issues.push(`clip-path active on <${node.tagName.toLowerCase()}>: ${cs.clipPath}`);
    }
    const isScrollX = ["hidden", "clip", "scroll", "auto"].includes(cs.overflowX);
    const isClipY = ["hidden", "clip"].includes(cs.overflowY);
    if (node !== document.documentElement && node !== document.body && (isScrollX || isClipY)) {
      const nr = node.getBoundingClientRect();
      clipBoxes.push({
        tag: node.tagName.toLowerCase(),
        cls: (node.className && typeof node.className === "string") ? node.className : "",
        left: nr.left,
        right: nr.right,
        top: nr.top,
        bottom: nr.bottom,
        clipX: isScrollX,
        clipY: isClipY,
      });
    }
    node = node.parentElement;
  }

  // Horizontal overflow check on element & its direct container (h2/summary/strong).
  const checkOverflowEls = [el];
  if (el.parentElement) checkOverflowEls.push(el.parentElement);
  for (const target of checkOverflowEls) {
    if (target.clientWidth > 0 && target.scrollWidth > target.clientWidth + 1) {
      issues.push(`element horizontal overflow on <${target.tagName.toLowerCase()}>: scrollWidth=${target.scrollWidth} > clientWidth=${target.clientWidth}`);
    }
  }

  // Map concatenated text nodes to allow Range measurement across arbitrary text splits.
  const textNodes = [];
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  let offset = 0;
  let cur;
  while ((cur = walker.nextNode())) {
    const len = cur.nodeValue.length;
    textNodes.push({ node: cur, start: offset, end: offset + len });
    offset += len;
  }

  function rectsForRange(startIdx, endIdx) {
    const out = [];
    for (const seg of textNodes) {
      const s = Math.max(startIdx, seg.start);
      const e = Math.min(endIdx, seg.end);
      if (s >= e) continue;
      const range = document.createRange();
      range.setStart(seg.node, s - seg.start);
      range.setEnd(seg.node, e - seg.start);
      for (const r of range.getClientRects()) {
        if (r.width > 0 && r.height > 0) {
          out.push({ left: r.left, right: r.right, top: r.top, bottom: r.bottom });
        }
      }
    }
    return out;
  }

  function checkRects(label, rects) {
    if (rects.length === 0) {
      issues.push(`${label}: zero rendered rects`);
      return;
    }
    let minLeft = Infinity;
    let maxRight = -Infinity;
    for (const r of rects) {
      if (r.left < minLeft) minLeft = r.left;
      if (r.right > maxRight) maxRight = r.right;
      if (r.left < -0.5 || r.right > vw + 0.5) {
        issues.push(`${label}: rect overflows viewport X [${r.left.toFixed(1)}, ${r.right.toFixed(1)}] vs [0, ${vw}]`);
        break;
      }
      let clipped = false;
      for (const box of clipBoxes) {
        if (box.clipX && (r.left < box.left - 0.5 || r.right > box.right + 0.5)) {
          issues.push(`${label}: clipped horizontally by <${box.tag}> (${box.cls}) rect=[${r.left.toFixed(1)},${r.right.toFixed(1)}] box=[${box.left.toFixed(1)},${box.right.toFixed(1)}]`);
          clipped = true;
          break;
        }
        if (box.clipY && (r.top < box.top - 0.5 || r.bottom > box.bottom + 0.5)) {
          issues.push(`${label}: clipped vertically by <${box.tag}> (${box.cls}) rect=[${r.top.toFixed(1)},${r.bottom.toFixed(1)}] box=[${box.top.toFixed(1)},${box.bottom.toFixed(1)}]`);
          clipped = true;
          break;
        }
      }
      if (clipped) break;
    }
    return { count: rects.length, minLeft: Number(minLeft.toFixed(1)), maxRight: Number(maxRight.toFixed(1)) };
  }

  const fullStats = checkRects("full_headline", rectsForRange(0, actualText.length));
  for (const phrase of requiredPhrases) {
    const idx = actualText.indexOf(phrase);
    if (idx < 0) {
      issues.push(`missing required phrase: ${phrase}`);
      continue;
    }
    checkRects(`phrase(${phrase})`, rectsForRange(idx, idx + phrase.length));
  }

  return {
    ok: issues.length === 0,
    issues,
    docScrollW,
    innerWidth: vw,
    elRect: { width: Number(elRect.width.toFixed(1)), height: Number(elRect.height.toFixed(1)) },
    fullStats,
    clipBoxCount: clipBoxes.length,
    fontsLoaded: Array.from(document.fonts).filter(f => f.status === "loaded").length,
  };
}
"""


def build_cases() -> list[dict[str, object]]:
    cases: list[dict[str, object]] = []
    idx = 0
    for topic in TOPICS:
        for order in ("name_first", "change_first"):
            idx += 1
            cases.append(
                {
                    "index": idx,
                    "entry_id": f"{idx:064x}",
                    "topic_id": topic["id"],
                    "kind_label": topic["kind_label"],
                    "topic": topic["topic"],
                    "news_kind": topic["news_kind"],
                    "primary": topic["primary"],
                    "order": order,
                    "title": topic[order],
                    "required": list(topic["required"]),
                }
            )
    return cases


def make_reader_items(cases: list[dict[str, object]]) -> list[dict[str, object]]:
    return [
        dict(
            entry_id=c["entry_id"],
            entry_version=f"{c['index']:064x}",
            news_kind=c["news_kind"],
            title=c["title"],
            summary="検証用の架空要約です。",
            primary=c["primary"],
            related=[],
            date=DAY,
            source_names=["架空公式"],
        )
        for c in cases
    ]


def make_desk_articles(cases: list[dict[str, object]]) -> list[dict[str, object]]:
    return [
        dict(
            id=c["entry_id"],
            version=1,
            date=DAY,
            state="READY",
            editable=True,
            release_granted=c["news_kind"] == "product",
            title=c["title"],
            summary="検証用の架空要約です。",
            explanation="検証用の解説です。",
            focus="検証用の着眼点です。",
            discussion="検証用の問いです。",
            primary=c["primary"],
            related=[],
            topic="K04",
            why="検証用の理由です。",
            strength="強",
            original_title="Synthetic Release",
            url=HOME,
            facts=["Synthetic fact."],
            source_version="v1",
            discovery_source_ids=["arxiv"] if c["news_kind"] == "paper" else ["web_search.ja"],
            evidence_sources=[dict(display_name="架空公式", url=HOME + "src", fact_indices=[0])],
            claims=[dict(kind="fact", text="主張", verdict="一致", reason="確認済み", evidence=[0])],
            flags=[],
            judge="pass",
            with_question=False,
        )
        for c in cases
    ]


def run_for_width(browser, out: Path, width: int, cases: list[dict[str, object]]) -> dict[str, object]:
    reader_items = make_reader_items(cases)
    desk = dict(
        server_now=f"{DAY}T08:00:00+09:00",
        articles=make_desk_articles(cases),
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
            published=16,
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
                        total=len(reader_items),
                        issue_day=DAY,
                        today_count=len(reader_items),
                        updated_at=f"{DAY}T07:00:00+09:00",
                        items=reader_items,
                        next_cursor=None,
                    )
                )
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
    expect(page.locator(".story-card")).to_have_count(10)
    logged_in = True

    results: list[dict[str, object]] = []

    # Screen 1: Reader list (page 1: 10 items, page 2: 6 items)
    for page_num, batch in ((1, cases[:10]), (2, cases[10:])):
        if page_num == 2:
            page.get_by_role("navigation", name="記事のページ送り").get_by_role(
                "button", name="次へ"
            ).click()
            expect(page.locator(".story-card")).to_have_count(6)
        for c in batch:
            selector = f'article.story-card h2 a[id="link-{c["entry_id"]}"]'
            data = page.evaluate(
                MEASURE_JS,
                dict(
                    selector=selector,
                    expectedTitle=c["title"],
                    requiredPhrases=c["required"],
                ),
            )
            results.append(
                dict(
                    screen="reader_list",
                    width=width,
                    page=page_num,
                    case=c,
                    **data,
                )
            )

    # Screen 2: Operator review queue (page 1: 10 items, page 2: 6 items)
    page.get_by_role("button", name="運営画面へ").click()
    expect(page.locator('details[name="active-draft"]:visible')).to_have_count(10)
    for page_num, batch in ((1, cases[:10]), (2, cases[10:])):
        if page_num == 2:
            page.get_by_role("navigation", name="原稿のページ送り").get_by_role(
                "button", name="次へ"
            ).click()
            expect(page.locator('details[name="active-draft"]:visible')).to_have_count(6)
        for slot_idx, c in enumerate(batch):
            selector = f'div[data-slot="{slot_idx}"]:not([hidden]) > details[name="active-draft"] > summary strong'
            data = page.evaluate(
                MEASURE_JS,
                dict(
                    selector=selector,
                    expectedTitle=c["title"],
                    requiredPhrases=c["required"],
                ),
            )
            results.append(
                dict(
                    screen="review_queue",
                    width=width,
                    page=page_num,
                    case=c,
                    **data,
                )
            )

    page.close()
    return dict(
        width=width,
        results=results,
        errors=errors,
        unexpected_requests=unexpected_requests,
        api_writes=api_writes,
        post_login_non_gets=post_login_non_gets,
    )


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python web/tests/verify_headlines_38.py <web/out>", file=sys.stderr)
        return 2
    out = Path(sys.argv[1]).resolve()
    cases = build_cases()
    assert len(cases) == 16

    all_results: list[dict[str, object]] = []
    network_failures: list[str] = []
    page_errors: list[str] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        for width in (320, 390):
            run = run_for_width(browser, out, width, cases)
            all_results.extend(run["results"])
            for err in run["errors"]:
                page_errors.append(f"[{width}px] {err}")
            for req in run["unexpected_requests"]:
                network_failures.append(f"[{width}px unexpected] {req}")
            for req in run["api_writes"]:
                network_failures.append(f"[{width}px api_write] {req}")
            for req in run["post_login_non_gets"]:
                network_failures.append(f"[{width}px post_login_non_get] {req}")
        browser.close()

    total = len(all_results)
    passed = [r for r in all_results if r["ok"]]
    failed = [r for r in all_results if not r["ok"]]

    print(f"TOTAL={total} PASS={len(passed)} FAIL={len(failed)}")
    for screen in ("reader_list", "review_queue"):
        for width in (320, 390):
            subset = [r for r in all_results if r["screen"] == screen and r["width"] == width]
            ok_cnt = sum(1 for r in subset if r["ok"])
            print(f"  {screen} {width}px: {ok_cnt}/{len(subset)} OK")

    print(f"PAGE_ERRORS={len(page_errors)} NETWORK_FAILURES={len(network_failures)}")
    for err in page_errors:
        print(f"  ERROR: {err}")
    for err in network_failures:
        print(f"  NET: {err}")

    if failed:
        print("FAILURES:")
        for r in failed:
            c = r["case"]
            summary = {
                "screen": r["screen"],
                "width": r["width"],
                "page": r["page"],
                "topic": f"{c['kind_label']} {c['topic']}",
                "order": c["order"],
                "title": c["title"],
                "issues": r["issues"],
                "docScrollW": r.get("docScrollW"),
                "elRect": r.get("elRect"),
                "fullStats": r.get("fullStats"),
            }
            print("  " + json.dumps(summary, ensure_ascii=False))

    return 0 if (total == 64 and not failed and not page_errors and not network_failures) else 1


if __name__ == "__main__":
    raise SystemExit(main())
