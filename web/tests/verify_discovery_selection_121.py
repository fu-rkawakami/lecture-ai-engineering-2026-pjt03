"""Offline Playwright regression suite for Issue #121 Discovery selection safety.

Covers:
1. Off-list selection count, "一覧外" badge, 1-by-1 removal from form (10/11 boundary & 0-match filter)
2. Dirty-state detection (all inputs, source_kind, source_name, confirmed, draft/draft_basis, closed SourcePreview)
   with discard confirm/cancel/accept, zero-selection form close + non-restoration, 5-item cap with unchanged set
3. Keyboard Enter/Space removal focus restoration (next -> prev -> permanent heading even at 0 filtered matches)
   and checkbox focus retention
4. 5 long duplicate-named candidates containing newlines, tabs, C0/C1, bidi controls, and HTML strings
   at 320px and 1180px: fixed #N & route labels, 48-codepoint truncation + full-name disclosure,
   no HTML interpretation, preserved link permissions, no horizontal overflow
5. Native <dialog> submit confirmation: full titles, product/release, source_kind, draft scope, network notice,
   no window.confirm duplication, Tab/Shift+Tab focus trap, Cancel/Esc focus return & 0 POST,
   explicit re-confirm after cancel, POST.ids order == confirmed order with removed IDs excluded,
   double-click approval -> POST 1 & locked/unmounted during flight
6. Invalidation / permission loss / error paths: can_register=false, 401/403, tab leave,
   400 input check without restoration, 500/503/connectionreset/truncated 200 preserving "再送せず" warning,
   200 followed by desk 500 refresh notice
7. Shared component regression: DiscoveryRules keeps SourceType & native window.confirm
8. Public-build non-exposure check when second arg is supplied; reported as SKIPPED otherwise

Usage:
  # Operations build only: success exits 0 with SKIPPED and OPS_ONLY_OK, never ALL_OK.
  uv run --offline --with playwright python web/tests/verify_discovery_selection_121.py web/out
  # Operations + public builds: ALL_OK only when the public-build check also passes.
  uv run --offline --with playwright python web/tests/verify_discovery_selection_121.py web/out public_out
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# Strip cloud/AI/proxy environment variables and block external network BEFORE importing Playwright.
for _k in list(os.environ):
    if _k.startswith(
        ("AWS_", "OPENAI_", "GOOGLE_", "GEMINI_", "ANTHROPIC_", "CLAUDE_", "PJT03_")
    ) or _k.endswith(("_PROXY", "_proxy")):
        os.environ.pop(_k, None)
os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
os.environ["LIVE_ENABLED"] = "false"

_PY_NET_VIOLATIONS: list[tuple[str, object]] = []
_orig_connect = socket.socket.connect
_orig_connect_ex = socket.socket.connect_ex
_orig_create_conn = socket.create_connection
_orig_getaddrinfo = socket.getaddrinfo


def _is_loopback_host(host: object) -> bool:
    return host in ("127.0.0.1", "::1", "localhost", None, "")


def _is_loopback_addr(addr: object) -> bool:
    if isinstance(addr, tuple) and addr:
        return _is_loopback_host(addr[0])
    return True


def _guard_connect(self: socket.socket, addr: object) -> object:
    if self.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback_addr(addr):
        _PY_NET_VIOLATIONS.append(("connect", addr))
        raise OSError(f"Blocked external connect to {addr}")
    return _orig_connect(self, addr)


def _guard_connect_ex(self: socket.socket, addr: object) -> int:
    if self.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback_addr(addr):
        _PY_NET_VIOLATIONS.append(("connect_ex", addr))
        raise OSError(f"Blocked external connect_ex to {addr}")
    return _orig_connect_ex(self, addr)


def _guard_create_conn(address: object, *args: object, **kwargs: object) -> socket.socket:
    if not _is_loopback_addr(address):
        _PY_NET_VIOLATIONS.append(("create_connection", address))
        raise OSError(f"Blocked external create_connection to {address}")
    return _orig_create_conn(address, *args, **kwargs)  # type: ignore[arg-type]


def _guard_getaddrinfo(host: object, *args: object, **kwargs: object) -> list[object]:
    if not _is_loopback_host(host):
        _PY_NET_VIOLATIONS.append(("getaddrinfo", host))
        raise OSError(f"Blocked external DNS lookup for {host}")
    return _orig_getaddrinfo(host, *args, **kwargs)  # type: ignore[arg-type]


socket.socket.connect = _guard_connect  # type: ignore[assignment]
socket.socket.connect_ex = _guard_connect_ex  # type: ignore[assignment]
socket.create_connection = _guard_create_conn  # type: ignore[assignment]
socket.getaddrinfo = _guard_getaddrinfo  # type: ignore[assignment]

# Self-test external socket block
_blocked_self_test = False
try:
    _s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    _s.connect(("192.0.2.1", 443))
except OSError:
    _blocked_self_test = True
assert _blocked_self_test and len(_PY_NET_VIOLATIONS) == 1, "Socket guard self-test failed"
_PY_NET_VIOLATIONS.clear()

from playwright.async_api import async_playwright, expect  # noqa: E402

BASE_URL = "http://127.0.0.1:41998"
DUP_RAW_TITLE = (
    "SameModel\r\nRelease\t\u0007\u0085\u202e\u2066<img src=x onerror=alert(1)> "
    + "AlphaBetaGammaDeltaEpsilonZetaEtaThetaIotaKappaLambdaMuNuXi"
)
DUP_EXPECTED_FULL = (
    "SameModel Release <img src=x onerror=alert(1)> "
    + "AlphaBetaGammaDeltaEpsilonZetaEtaThetaIotaKappaLambdaMuNuXi"
)
DUP_EXPECTED_SHORT = "".join(list(DUP_EXPECTED_FULL)[:48]) + "…"
EXPECTED_PRIMARY_KEYS_NO_DRAFT = sorted(
    [
        "basis",
        "change",
        "confirmed",
        "date",
        "day",
        "feed",
        "ids",
        "interval",
        "issuer",
        "official",
        "product",
        "release",
    ]
)


def make_standard_items() -> list[dict[str, object]]:
    return [
        {
            "id": "cand-1",
            "title": "Acme launches Core 2.0",
            "routes": ["web_search"],
            "verified": False,
            "reviewable": True,
            "cited": True,
            "priority": 1,
            "url": "https://example.org/acme-core-2",
            "reason": "EVIDENCE_REQUIRED",
            "attribution": "",
        },
        {
            "id": "cand-2",
            "title": "acme-ai/Core-2.0",
            "routes": ["hf_hub"],
            "verified": False,
            "reviewable": True,
            "priority": 1,
            "hub_publisher": "Acme",
            "url": "https://huggingface.co/acme-ai/Core-2.0",
            "reason": "EVIDENCE_REQUIRED",
            "attribution": "",
        },
        {
            "id": "cand-3",
            "title": "beta-ai/Horizon-3.0",
            "routes": ["hf_hub"],
            "verified": False,
            "reviewable": True,
            "priority": 2,
            "hub_publisher": "Beta",
            "url": "https://huggingface.co/beta-ai/Horizon-3.0",
            "reason": "EVIDENCE_REQUIRED",
            "attribution": "",
        },
        {
            "id": "cand-4",
            "title": "Gamma announces Prism 1.5",
            "routes": ["web_search"],
            "verified": False,
            "reviewable": True,
            "cited": True,
            "priority": 3,
            "url": "https://example.org/gamma-prism",
            "reason": "EVIDENCE_REQUIRED",
            "attribution": "",
        },
        {
            "id": "cand-5",
            "title": "delta-ai/Vega-1.0",
            "routes": ["hf_hub"],
            "verified": False,
            "reviewable": True,
            "url": "https://huggingface.co/delta-ai/Vega-1.0",
            "reason": "EVIDENCE_REQUIRED",
            "attribution": "",
        },
        {
            "id": "cand-6",
            "title": "Verified Release 1",
            "routes": ["hf_hub"],
            "verified": True,
            "reviewable": False,
            "url": "https://huggingface.co/known/Verified-1",
            "reason": "VERIFIED_DRAFT",
            "attribution": "",
        },
        {
            "id": "cand-7",
            "title": "Verified Release 2",
            "routes": ["durability"],
            "verified": True,
            "reviewable": False,
            "url": "https://example.org/v2",
            "reason": "VERIFIED_DRAFT",
            "attribution": "",
        },
        {
            "id": "cand-8",
            "title": "Old Window Model",
            "routes": ["durability"],
            "verified": False,
            "reviewable": False,
            "url": "https://example.org/old",
            "reason": "OUTSIDE_WINDOW",
            "attribution": "",
        },
        {
            "id": "cand-9",
            "title": "Waiting Model",
            "routes": ["hf_hub"],
            "verified": False,
            "reviewable": True,
            "url": "https://huggingface.co/other/Waiting",
            "reason": "AWAITING_VERIFICATION",
            "attribution": "",
        },
        {
            "id": "cand-10",
            "title": "nova-lab/Pulse-1.0",
            "routes": ["hf_hub"],
            "verified": False,
            "reviewable": True,
            "url": "https://huggingface.co/nova-lab/Pulse-1.0",
            "reason": "EVIDENCE_REQUIRED",
            "attribution": "",
        },
        {
            "id": "cand-11",
            "title": "opt-team/Core-2.0-INT4-Fast",
            "routes": ["hf_hub"],
            "verified": False,
            "reviewable": True,
            "url": "https://huggingface.co/opt-team/Core-2.0-INT4-Fast",
            "reason": "EVIDENCE_REQUIRED",
            "attribution": "",
        },
        {
            "id": "cand-12",
            "title": "zen-works/FastInfer-2.0",
            "routes": ["hf_hub"],
            "verified": False,
            "reviewable": True,
            "url": "https://huggingface.co/zen-works/FastInfer-2.0",
            "reason": "EVIDENCE_REQUIRED",
            "attribution": "",
        },
        # Hidden uncited web_search candidate (must never appear or be sent)
        {
            "id": "cand-hidden",
            "title": "HIDDEN_UNCITED_SECRET_TITLE",
            "routes": ["web_search"],
            "verified": False,
            "reviewable": True,
            "cited": False,
            "url": "https://example.org/uncited",
            "reason": "EVIDENCE_REQUIRED",
            "attribution": "",
        },
    ]


def make_dup_items() -> list[dict[str, object]]:
    items: list[dict[str, object]] = [
        {
            "id": "dup-1",
            "title": DUP_RAW_TITLE,
            "routes": ["web_search"],
            "verified": False,
            "reviewable": True,
            "cited": True,
            "url": "https://news.example.org/dup-1",
            "reason": "EVIDENCE_REQUIRED",
            "attribution": "",
        },
        {
            "id": "dup-2",
            "title": DUP_RAW_TITLE,
            "routes": ["hf_hub"],
            "verified": False,
            "reviewable": True,
            "url": "https://huggingface.co/org/dup-2",
            "reason": "EVIDENCE_REQUIRED",
            "attribution": "",
        },
        {
            "id": "dup-3",
            "title": DUP_RAW_TITLE,
            "routes": ["durability"],
            "verified": False,
            "reviewable": True,
            "url": "https://example.org/dup-3",
            "reason": "EVIDENCE_REQUIRED",
            "attribution": "",
        },
    ]
    # Filler items to push dup-4 and dup-5 beyond the initial 10-card limit
    for i in range(4, 11):
        items.append(
            {
                "id": f"filler-{i}",
                "title": f"Filler Item {i}",
                "routes": ["hf_hub"],
                "verified": True,
                "reviewable": False,
                "url": f"https://huggingface.co/org/filler-{i}",
                "reason": "VERIFIED_DRAFT",
                "attribution": "",
            }
        )
    items.extend(
        [
            {
                "id": "dup-4",
                "title": DUP_RAW_TITLE,
                "routes": ["hf_hub"],
                "verified": False,
                "reviewable": True,
                "url": "https://huggingface.co/org/dup-4",
                "reason": "EVIDENCE_REQUIRED",
                "attribution": "",
            },
            {
                "id": "dup-5",
                "title": DUP_RAW_TITLE,
                "routes": ["web_search"],
                "verified": False,
                "reviewable": True,
                "cited": True,
                "url": "https://other.example.org/dup-5",
                "reason": "EVIDENCE_REQUIRED",
                "attribution": "",
            },
            {
                "id": "dup-6",
                "title": "Sixth Selectable Candidate",
                "routes": ["hf_hub"],
                "verified": False,
                "reviewable": True,
                "url": "https://huggingface.co/org/sixth",
                "reason": "EVIDENCE_REQUIRED",
                "attribution": "",
            },
        ]
    )
    return items


async def fill_valid_form(form, tag: str, *, with_draft: bool = False) -> None:
    await form.locator('input[name="official"]').fill(f"https://example.org/{tag}/release")
    await form.locator('input[name="issuer"]').fill(f"Issuer-{tag}")
    await form.locator('input[name="product"]').fill(f"Product-{tag}")
    await form.locator('input[name="release"]').fill(f"v{tag}")
    await form.locator('input[name="date"]').fill("2026-12-29")
    await form.locator('input[name="change"]').fill(f"Change-{tag}")
    await form.locator('input[name="basis"]').fill(f"https://example.org/{tag}/terms")
    await form.locator('input[name="interval"]').fill("3600")
    await form.locator('input[name="confirmed"]').check()
    if with_draft:
        await form.locator('input[name="draft"]').check()
        await form.locator('input[name="draft_basis"]').fill(f"https://example.org/{tag}/license")


async def assert_no_horizontal_overflow(page, label: str) -> None:
    ok = await page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
    assert ok, f"Horizontal overflow detected at {label}"


async def make_context_and_page(browser, out_dir: Path, width: int, height: int, state: dict):
    ctx = await browser.new_context(
        viewport={"width": width, "height": height}, service_workers="block"
    )
    page = await ctx.new_page()

    async def handle_route(route):
        req = route.request
        url = req.url
        if not (url.startswith(BASE_URL + "/") or url == BASE_URL):
            state["browser_net_violations"].append(url)
            await route.abort()
            return
        parsed = urlparse(url)
        path = parsed.path or "/"
        headers = {"Cache-Control": "no-store", "Content-Type": "application/json; charset=utf-8"}

        if path == "/owner.json":
            await route.fulfill(
                status=200,
                headers=headers,
                body=json.dumps({"login": BASE_URL + "/mock-auth", "client": "synthetic-client"}),
            )
            return
        if path == "/mock-auth/oauth2/authorize":
            st = parse_qs(parsed.query).get("state", [""])[0]
            await route.fulfill(
                status=302,
                headers={
                    "Location": f"{BASE_URL}/?code=synth-code&state={st}",
                    "Cache-Control": "no-store",
                },
                body="",
            )
            return
        if path == "/mock-auth/oauth2/token":
            await route.fulfill(
                status=200,
                headers=headers,
                body=json.dumps(
                    {"access_token": "synth-token", "token_type": "Bearer", "expires_in": 900}
                ),
            )
            return

        if path.startswith("/api/"):
            if req.method == "GET":
                if path == "/api/v1/session":
                    await route.fulfill(
                        status=200,
                        headers=headers,
                        body=json.dumps({"role": "operator", "private_features": True}),
                    )
                    return
                if path == "/api/v1/articles":
                    await route.fulfill(
                        status=200,
                        headers=headers,
                        body=json.dumps({"day": "2026-12-30", "articles": []}),
                    )
                    return
                if path == "/api/v1/news":
                    await route.fulfill(
                        status=200,
                        headers=headers,
                        body=json.dumps(
                            {
                                "status": "PENDING",
                                "updated_at": None,
                                "issue_day": "2026-12-30",
                                "items": [],
                                "next_cursor": None,
                            }
                        ),
                    )
                    return
                if path == "/api/admin/pilot/status":
                    await route.fulfill(
                        status=404, headers=headers, body=json.dumps({"code": "UNAVAILABLE"})
                    )
                    return
                if path == "/api/admin/products/desk":
                    await route.fulfill(
                        status=200,
                        headers=headers,
                        body=json.dumps({"day": "2026-12-30", "items": []}),
                    )
                    return
                if path == "/api/admin/desk":
                    if state["desk_status"] != 200:
                        status = state["desk_status"]
                        state["desk_status"] = 200
                        await route.fulfill(
                            status=status,
                            headers=headers,
                            body=json.dumps({"code": "INTERNAL_ERROR"}),
                        )
                        return
                    await route.fulfill(
                        status=200,
                        headers=headers,
                        body=json.dumps(
                            {
                                "day": "2026-12-30",
                                "discovery_enabled": True,
                                "articles": [],
                                "control": {
                                    "enabled": True,
                                    "revision": 1,
                                    "source": "synthetic",
                                    "until": "2027-01-31",
                                    "limit_micro_usd": 1000000,
                                    "live": True,
                                },
                                "sources": [],
                                "reviews": [],
                                "metrics": {
                                    "published": 0,
                                    "views": 0,
                                    "answers": 0,
                                    "spent_micro_usd": 0,
                                    "last_monitor": "OK",
                                },
                            }
                        ),
                    )
                    return
                if path == "/api/admin/discovery":
                    if state["discovery_status"] != 200:
                        await route.fulfill(
                            status=state["discovery_status"],
                            headers=headers,
                            body=json.dumps({"code": "DENIED"}),
                        )
                        return
                    items = state["items"]()
                    await route.fulfill(
                        status=200,
                        headers=headers,
                        body=json.dumps(
                            {
                                "day": "2026-12-30",
                                "enabled": True,
                                "window_open": True,
                                "next_at": "2026-12-31T06:00:00+09:00",
                                "can_register": state["can_register"],
                                "can_draft": state["can_draft"],
                                "rules_until": "2027-01-31",
                                "rules": [],
                                "draft_until": "2026-12-30T06:45:00+09:00",
                                "hidden_search": 0,
                                "routes": [
                                    {
                                        "id": "web_search",
                                        "status": "DONE",
                                        "observed_at": None,
                                        "data_through": "",
                                        "count": 2,
                                        "held": 0,
                                        "reason": "",
                                    },
                                    {
                                        "id": "hf_hub",
                                        "status": "DONE",
                                        "observed_at": None,
                                        "data_through": "",
                                        "count": 8,
                                        "held": 0,
                                        "reason": "",
                                    },
                                    {
                                        "id": "durability",
                                        "status": "DONE",
                                        "observed_at": None,
                                        "data_through": "2026-12-30",
                                        "count": 2,
                                        "dated_count": 2,
                                        "held": 0,
                                        "reason": "",
                                    },
                                    {
                                        "id": "arxiv",
                                        "status": "DONE",
                                        "observed_at": None,
                                        "data_through": "",
                                        "count": 0,
                                        "held": 0,
                                        "reason": "",
                                    },
                                ],
                                "total": len(items),
                                "items": items,
                            }
                        ),
                    )
                    return
            if req.method == "POST" and path == "/api/admin/discovery/primary":
                payload = json.loads(req.post_data or "{}")
                state["posts"].append(payload)
                if state["post_delay_s"] > 0:
                    await asyncio.sleep(state["post_delay_s"])
                mode = state["post_mode"]
                if mode == "ok":
                    await route.fulfill(status=200, headers=headers, body=json.dumps({"ok": True}))
                elif mode == "400":
                    await route.fulfill(
                        status=400, headers=headers, body=json.dumps({"code": "INVALID"})
                    )
                elif mode == "401":
                    await route.fulfill(
                        status=401, headers=headers, body=json.dumps({"code": "UNAUTHORIZED"})
                    )
                elif mode == "500":
                    await route.fulfill(
                        status=500, headers=headers, body=json.dumps({"code": "INTERNAL_ERROR"})
                    )
                elif mode == "503":
                    await route.fulfill(
                        status=503, headers=headers, body=json.dumps({"code": "UNAVAILABLE"})
                    )
                elif mode == "abort":
                    await route.abort("connectionreset")
                elif mode == "truncated_200":
                    await route.fulfill(status=200, headers=headers, body='{"ok":')
                return
            if req.method == "POST" and path == "/api/admin/discovery/rules":
                state["rule_posts"].append(json.loads(req.post_data or "{}"))
                await route.fulfill(status=200, headers=headers, body=json.dumps({"ok": True}))
                return
            state["unexpected_api"].append((req.method, path))
            await route.fulfill(
                status=404, headers=headers, body=json.dumps({"code": "UNEXPECTED"})
            )
            return

        rel = path.lstrip("/")
        if not rel or rel.endswith("/"):
            rel = rel + "index.html"
        target = (out_dir / rel).resolve()
        if not str(target).startswith(str(out_dir)) or not target.is_file():
            if (out_dir / rel / "index.html").is_file():
                target = (out_dir / rel / "index.html").resolve()
            else:
                await route.fulfill(status=404, body="Not found")
                return
        ctype, _ = mimetypes.guess_type(str(target))
        await route.fulfill(
            status=200,
            headers={"Content-Type": ctype or "application/octet-stream"},
            body=target.read_bytes(),
        )

    await page.route("**/*", handle_route)
    page.on("pageerror", lambda err: state["page_errors"].append(str(err)))

    async def on_dialog(d):
        action = state["dialog_queue"].pop(0) if state["dialog_queue"] else "dismiss"
        state["dialogs"].append({"type": d.type, "action": action, "message": d.message})
        if action == "accept":
            await d.accept()
        else:
            await d.dismiss()

    page.on("dialog", lambda d: asyncio.create_task(on_dialog(d)))
    return ctx, page


async def open_discovery(page) -> None:
    await page.goto(BASE_URL + "/", wait_until="networkidle")
    await page.get_by_role("button", name="ログイン →").click()
    await page.get_by_role("button", name="運営画面へ").wait_for(state="visible")
    await page.get_by_role("button", name="運営画面へ").click()
    await page.get_by_role("button", name="情報源").click()
    await page.get_by_role("heading", name="ニュース候補").wait_for(state="visible")


async def run_selection_suite(browser, out_dir: Path, width: int, height: int) -> None:
    state: dict = {
        "items": make_standard_items,
        "can_register": True,
        "can_draft": True,
        "desk_status": 200,
        "discovery_status": 200,
        "post_mode": "ok",
        "post_delay_s": 0.0,
        "posts": [],
        "rule_posts": [],
        "dialogs": [],
        "dialog_queue": [],
        "browser_net_violations": [],
        "page_errors": [],
        "unexpected_api": [],
    }
    ctx, page = await make_context_and_page(browser, out_dir, width, height, state)
    try:
        await open_discovery(page)
        panel = page.get_by_role("region", name="ニュースの発見経路")
        heading = panel.get_by_role("heading", name="ニュース候補")
        form = panel.get_by_role("form", name="出典の登録")

        # 1. Hidden uncited candidate never appears
        await expect(panel).not_to_contain_text("HIDDEN_UNCITED_SECRET_TITLE")

        # 2. Select 11th item (cand-11) via search, reset -> off-list count = 1, badge shown
        search = panel.get_by_label("候補名・URLで検索")
        await search.fill("INT4")
        cand11_cb = panel.get_by_role("checkbox", name="候補 #11")
        await cand11_cb.check()
        # Checkbox focus retention
        await expect(cand11_cb).to_be_focused()
        await panel.get_by_role("button", name="絞り込みを解除").click()
        await expect(panel).to_contain_text("選択中 1件（うち一覧外 1件）")
        await expect(form).to_contain_text("一覧外")
        await expect(form).to_contain_text("候補 #11")
        await expect(form.get_by_role("link")).to_have_count(0)  # unknown Hub link stays plain text
        await assert_no_horizontal_overflow(page, f"{width}px off-list initial")

        # 3. Also select cand-1 (#1) and cand-2 (#2); clean state -> zero confirm dialogs
        state["dialogs"].clear()
        await panel.get_by_role("checkbox", name="候補 #1（").check()
        await panel.get_by_role("checkbox", name="候補 #2（").check()
        assert len(state["dialogs"]) == 0
        await expect(panel).to_contain_text("選択中 3件（うち一覧外 1件）")

        # 4. Dirty detection via closed SourcePreview only -> filter preserves -> clear preview -> clean
        preview = form.locator("details", has_text="見出しと公開時刻を事前確認")
        await preview.locator("summary").click()
        await preview.locator("input").nth(0).fill("Draft preview headline")
        await preview.locator("summary").click()  # close details while keeping value
        await panel.get_by_label("発見経路で絞り込む").select_option("arxiv")
        await expect(panel).to_contain_text("選択中 3件（うち一覧外 3件）")
        await panel.get_by_role("button", name="絞り込みを解除").click()
        await expect(panel).to_contain_text("選択中 3件（うち一覧外 1件）")
        assert len(state["dialogs"]) == 0 and len(state["posts"]) == 0

        # Trying to remove #11 while closed preview is dirty triggers discard confirm; dismiss retains all
        rem11 = form.get_by_role("button", name="候補 #11")
        state["dialog_queue"] = ["dismiss"]
        state["dialogs"].clear()
        await rem11.press("Enter")
        assert len(state["dialogs"]) == 1 and len(state["posts"]) == 0
        await expect(rem11).to_be_focused()
        await expect(form).to_contain_text("候補 #11")

        # Revert SourcePreview back to "" -> clean again -> remove #11 with no confirm!
        await preview.locator("summary").click()
        await preview.locator("input").nth(0).fill("")
        await preview.locator("summary").click()
        state["dialogs"].clear()
        await rem11.press("Space")
        assert len(state["dialogs"]) == 0 and len(state["posts"]) == 0
        # Focus moved to next remove button (#1)
        await expect(form.get_by_role("button", name="候補 #1（")).to_be_focused()
        await expect(panel).to_contain_text("選択中 2件")
        await expect(form).not_to_contain_text("候補 #11")

        # 4b. Priority-number disambiguation note
        await expect(panel).to_contain_text("同じ「確認候補」番号は同一発表の可能性があります。")

        # 5. Individual dirty-field checks + checkbox add/remove/zero-removal discard confirm
        for field_name, setup_fn in (
            (
                "source_kind",
                lambda: form.get_by_label("出典の種類").select_option("report"),
            ),
            (
                "source_name",
                lambda: form.locator('input[name="source_name"]').fill("SynthOutlet"),
            ),
            (
                "official",
                lambda: form.locator('input[name="official"]').fill("https://example.org/dirty"),
            ),
            ("confirmed", lambda: form.locator('input[name="confirmed"]').check()),
            ("draft", lambda: form.locator('input[name="draft"]').check()),
            (
                "draft_basis",
                lambda: form.locator('input[name="draft_basis"]').fill("https://example.org/lic"),
            ),
        ):
            await setup_fn()
            # Trigger via checkbox add (#3) -> dismiss retains selection & value
            cb3 = panel.get_by_role("checkbox", name="候補 #3（")
            state["dialog_queue"] = ["dismiss"]
            state["dialogs"].clear()
            await cb3.click()
            assert len(state["dialogs"]) == 1, f"{field_name}: discard confirm missing on add"
            await expect(cb3).not_to_be_checked()
            await expect(cb3).to_be_focused()
            if field_name == "source_kind":
                await expect(form.get_by_label("出典の種類")).to_have_value("report")
                # Keep report selected so next iteration tests source_name cleanly
                continue
            if field_name == "draft":
                await expect(form.locator('input[name="draft"]')).to_be_checked()
                # Keep draft checked so next iteration tests draft_basis cleanly
                continue
            state["dialog_queue"] = ["accept"]
            state["dialogs"].clear()
            await cb3.click()
            assert len(state["dialogs"]) == 1, f"{field_name}: discard confirm missing on accept"
            await expect(cb3).to_be_checked()
            await expect(cb3).to_be_focused()
            # Uncheck #3 cleanly (form is fresh after accept)
            state["dialogs"].clear()
            await cb3.click()
            assert len(state["dialogs"]) == 0
            await expect(cb3).not_to_be_checked()

        # Numeric badInput ("1e" leaves value === "" while validity.badInput === true)
        interval_input = form.locator('input[name="interval"]')
        await interval_input.click()
        await page.keyboard.type("1e")
        assert await interval_input.evaluate(
            "el => el.value === '' && el.validity.badInput === true"
        )
        cb3 = panel.get_by_role("checkbox", name="候補 #3（")
        state["dialog_queue"] = ["dismiss"]
        state["dialogs"].clear()
        await cb3.click()
        assert len(state["dialogs"]) == 1, "badInput did not trigger discard confirm"
        await expect(cb3).not_to_be_checked()
        state["dialog_queue"] = ["accept"]
        await cb3.click()
        await expect(cb3).to_be_checked()
        await cb3.click()  # back to #1, #2 cleanly

        # Checkbox partial removal (2->1) while dirty: dismiss keeps both & input, accept clears
        await form.locator('input[name="official"]').fill("https://example.org/cb-remove")
        cb1 = panel.get_by_role("checkbox", name="候補 #1（")
        state["dialog_queue"] = ["dismiss"]
        state["dialogs"].clear()
        await cb1.click()
        assert len(state["dialogs"]) == 1 and len(state["posts"]) == 0
        await expect(cb1).to_be_checked()
        await expect(cb1).to_be_focused()
        await expect(form.locator('input[name="official"]')).to_have_value(
            "https://example.org/cb-remove"
        )
        state["dialog_queue"] = ["accept"]
        await cb1.click()
        await expect(cb1).not_to_be_checked()
        await expect(form.locator('input[name="official"]')).to_have_value("")

        # 6. Last item removal via checkbox & button while filtered to 0 matches focuses permanent heading
        await form.locator('input[name="official"]').fill("https://example.org/cb-zero")
        cb2 = panel.get_by_role("checkbox", name="候補 #2（")
        state["dialog_queue"] = ["dismiss"]
        await cb2.click()
        await expect(cb2).to_be_checked()
        await expect(form.locator('input[name="official"]')).to_have_value(
            "https://example.org/cb-zero"
        )
        await panel.get_by_label("発見経路で絞り込む").select_option("arxiv")
        await expect(panel).to_contain_text("表示範囲にこの経路の候補はありません。")
        state["dialog_queue"] = ["accept"]
        state["dialogs"].clear()
        await form.get_by_role("button", name="候補 #2（").press("Enter")
        assert len(state["dialogs"]) == 1 and len(state["posts"]) == 0
        await expect(form).to_have_count(0)
        await expect(heading).to_be_focused()
        await panel.get_by_role("button", name="絞り込みを解除").click()

        # Re-selecting must not restore old input
        await panel.get_by_role("checkbox", name="候補 #2（").check()
        await expect(form.locator('input[name="official"]')).to_have_value("")
        await panel.get_by_role("checkbox", name="候補 #2（").uncheck()

        # 7. Select #11 (off-list) then #1, fill valid form, confirm dialog cancel/Esc, then approve with dblclick
        await search.fill("INT4")
        await panel.get_by_role("checkbox", name="候補 #11").check()
        await panel.get_by_role("button", name="絞り込みを解除").click()
        await panel.get_by_role("checkbox", name="候補 #1（").check()
        await fill_valid_form(form, "ORDER", with_draft=False)
        state["dialogs"].clear()
        submit_btn = form.get_by_role("button", name="出典を登録する")
        await submit_btn.click()
        # Native <dialog>, NO window.confirm!
        assert len(state["dialogs"]) == 0
        dialog = panel.get_by_role("dialog", name="出典の登録内容を確認")
        await expect(dialog).to_be_visible()
        await expect(dialog).to_contain_text("Product-ORDER")
        await expect(dialog).to_contain_text("vORDER")
        await expect(dialog).to_contain_text("原稿作成は許可しません。")
        await expect(dialog).to_contain_text("登録時に外部への通信は行いません。")
        await expect(dialog).to_contain_text("候補 #11")
        await expect(dialog).to_contain_text("一覧外")
        await expect(dialog).to_contain_text("候補 #1")
        await assert_no_horizontal_overflow(page, f"{width}px confirm dialog")

        # Tab trap inside dialog: scroll region -> cancel -> approve -> scroll region
        confirm_body = dialog.get_by_role("region", name="登録確認の詳細")
        cancel_btn = dialog.get_by_role("button", name="キャンセル")
        approve_btn = dialog.get_by_role("button", name="登録を確定する")
        await expect(cancel_btn).to_be_focused()
        await page.keyboard.press("Shift+Tab")
        await expect(confirm_body).to_be_focused()
        await page.keyboard.press("Shift+Tab")
        await expect(approve_btn).to_be_focused()
        await page.keyboard.press("Tab")
        await expect(confirm_body).to_be_focused()
        await page.keyboard.press("Tab")
        await expect(cancel_btn).to_be_focused()

        # Escape closes dialog, 0 POST, preserves form, restores focus to submit button
        await page.keyboard.press("Escape")
        await expect(dialog).not_to_be_visible()
        assert len(state["posts"]) == 0
        await expect(submit_btn).to_be_focused()
        await expect(form.locator('input[name="official"]')).to_have_value(
            "https://example.org/ORDER/release"
        )

        # Pressing Enter inside an input field opens dialog and Escape/Cancel restores focus to that input
        change_input = form.locator('input[name="change"]')
        await change_input.focus()
        await page.keyboard.press("Enter")
        await expect(dialog).to_be_visible()
        await page.keyboard.press("Escape")
        await expect(dialog).not_to_be_visible()
        assert len(state["posts"]) == 0
        await expect(change_input).to_be_focused()

        # Re-submit still requires explicit confirmation; cancel button also keeps 0 POST
        await submit_btn.click()
        await expect(dialog).to_be_visible()
        await cancel_btn.click()
        await expect(dialog).not_to_be_visible()
        assert len(state["posts"]) == 0
        await expect(submit_btn).to_be_focused()

        # Approve with double-click + delayed POST -> POST=1, mid-flight unmounted, exact order & keys
        state["post_mode"] = "ok"
        state["post_delay_s"] = 0.35
        state["posts"].clear()
        await submit_btn.click()
        await expect(dialog).to_be_visible()
        await approve_btn.dblclick(delay=10)
        await asyncio.sleep(0.08)
        assert await page.locator('section[aria-label="ニュースの発見経路"]').count() == 0
        await heading.wait_for(state="visible")
        assert len(state["posts"]) == 1
        assert state["posts"][0]["ids"] == ["cand-11", "cand-1"]
        assert sorted(state["posts"][0].keys()) == EXPECTED_PRIMARY_KEYS_NO_DRAFT
        await expect(form).to_have_count(0)
        await expect(panel).to_contain_text("選択中 0件")

        # 8. Shared component regression: DiscoveryRules keeps SourceType and native window.confirm
        state["dialogs"].clear()
        state["dialog_queue"] = ["dismiss"]
        summary = panel.locator("summary", has_text="出典の継続許可")
        await summary.click()
        rules_form = panel.get_by_role("form", name="出典の継続許可を登録")
        await rules_form.get_by_label("出典の種類").select_option("report")
        await rules_form.locator('input[name="source_name"]').fill("SynthOutlet")
        await rules_form.locator('input[name="feed"]').fill("https://news.example.org/rss.xml")
        await rules_form.locator('input[name="prefix"]').fill("https://news.example.org/ai/")
        await rules_form.locator('input[name="issuer"]').fill("Acme")
        await rules_form.locator('input[name="product"]').fill("Core")
        await rules_form.locator('input[name="interval"]').fill("300")
        await rules_form.locator('input[name="until"]').fill("2027-01-31")
        await rules_form.locator('input[name="basis"]').fill("https://news.example.org/terms")
        await rules_form.locator('input[name="draft_basis"]').fill("https://news.example.org/terms")
        await rules_form.locator('input[name="confirmed"]').check()
        await rules_form.get_by_role("button", name="継続許可を登録する").click()
        assert len(state["dialogs"]) == 1 and state["dialogs"][0]["type"] == "confirm"
        assert len(state["rule_posts"]) == 0
        await summary.click()

        # 9. Error responses: 400, 500, 503, abort, truncated_200, 200+desk500
        for mode, expected_notice in (
            ("400", "入力内容を確認してください。"),
            ("500", "処理結果を確認できません。再送せず、最新の情報に更新してください。"),
            ("503", "処理結果を確認できません。再送せず、最新の情報に更新してください。"),
            ("abort", "処理結果を確認できません。再送せず、最新の情報に更新してください。"),
            ("truncated_200", "処理結果を確認できません。再送せず、最新の情報に更新してください。"),
        ):
            state["post_mode"] = mode
            state["post_delay_s"] = 0.05
            state["posts"].clear()
            await panel.get_by_role("checkbox", name="候補 #1（").check()
            await fill_valid_form(form, mode.upper())
            await form.get_by_role("button", name="出典を登録する").click()
            await dialog.get_by_role("button", name="登録を確定する").click()
            await heading.wait_for(state="visible")
            assert len(state["posts"]) == 1, f"{mode}: expected 1 POST"
            await expect(page.locator('[role="status"]').first).to_contain_text(expected_notice)
            await expect(page.get_by_role("button", name="再送")).to_have_count(0)
            await expect(form).to_have_count(0)
            if "再送せず" in expected_notice:
                # Changing selection must NOT clear the top-level "再送せず" warning
                await panel.get_by_role("checkbox", name="候補 #1（").check()
                await expect(page.locator('[role="status"]').first).to_contain_text("再送せず")
                await panel.get_by_role("checkbox", name="候補 #1（").uncheck()
                await expect(page.locator('[role="status"]').first).to_contain_text("再送せず")

        # 200 OK followed by desk 500
        state["post_mode"] = "ok"
        state["desk_status"] = 500
        state["posts"].clear()
        await panel.get_by_role("checkbox", name="候補 #1（").check()
        await fill_valid_form(form, "DESK500")
        await form.get_by_role("button", name="出典を登録する").click()
        await dialog.get_by_role("button", name="登録を確定する").click()
        await expect(page.locator('[role="status"]').first).to_contain_text(
            "保存しましたが、再取得できませんでした。「更新」で確認してください。"
        )
        assert len(state["posts"]) == 1
        await page.get_by_role("button", name="更新").click()
        await page.get_by_role("button", name="情報源").click()
        await heading.wait_for(state="visible")

        # 10. Permission loss / 403 / 401 / tab leave starting WITH active selection AND dirty inputs
        # 10a. can_register becomes false while #1 and off-list #11 are selected and filled
        await search.fill("INT4")
        await panel.get_by_role("checkbox", name="候補 #11").check()
        await panel.get_by_role("button", name="絞り込みを解除").click()
        await panel.get_by_role("checkbox", name="候補 #1（").check()
        await fill_valid_form(form, "REVOKED", with_draft=True)
        state["can_register"] = False
        state["posts"].clear()
        await page.get_by_role("button", name="更新").click()
        await page.get_by_role("button", name="情報源").wait_for(state="visible")
        await page.get_by_role("button", name="情報源").click()
        await heading.wait_for(state="visible")
        await expect(panel.get_by_role("checkbox")).to_have_count(0)
        await expect(form).to_have_count(0)
        await expect(panel).not_to_contain_text("HIDDEN_UNCITED_SECRET_TITLE")
        assert len(state["posts"]) == 0

        # 10b. 401 on submit tears down desk and sends no hidden/invalid IDs
        state["can_register"] = True
        await page.get_by_role("button", name="更新").click()
        await page.get_by_role("button", name="情報源").click()
        await heading.wait_for(state="visible")
        await panel.get_by_role("checkbox", name="候補 #1（").check()
        await fill_valid_form(form, "AUTH401")
        state["post_mode"] = "401"
        state["posts"].clear()
        await form.get_by_role("button", name="出典を登録する").click()
        await dialog.get_by_role("button", name="登録を確定する").click()
        await expect(page.locator('[role="status"]').first).to_contain_text(
            "操作権限を確認できません。"
        )
        assert await page.locator('section[aria-label="ニュースの発見経路"]').count() == 0
        assert len(state["posts"]) == 1

        # 10c. Tab leave with selection & input clears selection
        state["post_mode"] = "ok"
        await page.get_by_role("button", name="更新").click()
        await page.get_by_role("button", name="情報源").click()
        await heading.wait_for(state="visible")
        await panel.get_by_role("checkbox", name="候補 #1（").check()
        await form.locator('input[name="official"]').fill("https://example.org/tab-leave")
        await page.get_by_role("button", name="原稿").click()
        await page.get_by_role("button", name="情報源").click()
        await heading.wait_for(state="visible")
        await expect(panel).to_contain_text("選択中 0件")
        await expect(form).to_have_count(0)

        # 10d. 403 on discovery fetch starting WITH active selection & dirty inputs
        await search.fill("INT4")
        await panel.get_by_role("checkbox", name="候補 #11").check()
        await panel.get_by_role("button", name="絞り込みを解除").click()
        await panel.get_by_role("checkbox", name="候補 #1（").check()
        await fill_valid_form(form, "FETCH403", with_draft=True)
        state["discovery_status"] = 403
        state["posts"].clear()
        await page.get_by_role("button", name="更新").click()
        await page.get_by_role("button", name="情報源").click()
        await expect(panel.get_by_role("alert")).to_contain_text("取得記録を読み込めませんでした。")
        await expect(panel.get_by_role("checkbox")).to_have_count(0)
        await expect(form).to_have_count(0)
        await expect(panel).not_to_contain_text("opt-team/Core-2.0-INT4-Fast")
        await expect(panel).not_to_contain_text("HIDDEN_UNCITED_SECRET_TITLE")
        assert len(state["posts"]) == 0
        state["discovery_status"] = 200

        assert not state["browser_net_violations"], state["browser_net_violations"]
        assert not state["page_errors"], state["page_errors"]
        assert not state["unexpected_api"], state["unexpected_api"]
    finally:
        await ctx.close()


async def run_dup_suite(browser, out_dir: Path, width: int, height: int) -> None:
    state: dict = {
        "items": make_dup_items,
        "can_register": True,
        "can_draft": True,
        "desk_status": 200,
        "discovery_status": 200,
        "post_mode": "ok",
        "post_delay_s": 0.0,
        "posts": [],
        "rule_posts": [],
        "dialogs": [],
        "dialog_queue": [],
        "browser_net_violations": [],
        "page_errors": [],
        "unexpected_api": [],
    }
    ctx, page = await make_context_and_page(browser, out_dir, width, height, state)
    try:
        await open_discovery(page)
        panel = page.get_by_role("region", name="ニュースの発見経路")
        form = panel.get_by_role("form", name="出典の登録")

        # Confirm HTML injection string is never rendered as an <img> element
        assert await panel.locator("img").count() == 0

        # Check all 5 duplicate-named items (including #11 and #12 behind "あと3件を表示")
        for num in (1, 2, 3):
            await panel.get_by_role("checkbox", name=f"候補 #{num}（").check()
        await panel.get_by_role("button", name="あと3件を表示").click()
        for num in (11, 12):
            await panel.get_by_role("checkbox", name=f"候補 #{num}（").check()

        # 6th selectable item (#13) must be disabled at cap 5
        sixth_cb = panel.get_by_role("checkbox", name="候補 #13（")
        await expect(sixth_cb).to_be_disabled()
        await expect(panel).to_contain_text("選択中 5件")
        assert len(state["dialogs"]) == 0

        # Reset filter/limit -> #11 and #12 become off-list
        await panel.get_by_label("発見経路で絞り込む").select_option("web_search")
        await panel.get_by_role("button", name="絞り込みを解除").click()
        await expect(panel).to_contain_text("選択中 5件（うち一覧外 2件）")

        # Verify truncated title + full title disclosure + route labels + no links for unknown Hub (#2, #3, #11)
        await expect(form).to_contain_text(DUP_EXPECTED_SHORT)
        assert await form.locator("img").count() == 0
        # Only cited web_search (#1 and #12) should have anchor links
        await expect(form.get_by_role("link")).to_have_count(2)
        await assert_no_horizontal_overflow(page, f"{width}px dup-5 form")

        # Fill form with control chars inside product/release to verify sanitization in dialog
        await fill_valid_form(form, "DUP", with_draft=True)
        await form.locator('input[name="product"]').fill("Prod\t<X>")
        await form.get_by_role("button", name="出典を登録する").click()

        dialog = panel.get_by_role("dialog", name="出典の登録内容を確認")
        await expect(dialog).to_be_visible()
        assert len(state["dialogs"]) == 0
        assert await dialog.locator("img").count() == 0
        await expect(dialog).to_contain_text("Prod <X>")
        await expect(dialog).to_contain_text("原稿作成も許可します。")
        await expect(dialog).to_contain_text("登録時に外部への通信は行いません。")
        for label in ("候補 #1", "候補 #2", "候補 #3", "候補 #11", "候補 #12", "一覧外"):
            await expect(dialog).to_contain_text(label)
        assert (await dialog.inner_text()).count(DUP_EXPECTED_FULL) == 5
        await assert_no_horizontal_overflow(page, f"{width}px dup-5 dialog")

        # Check dialog internal horizontal overflow
        dialog_no_x = await dialog.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        assert dialog_no_x, f"{width}px dup-5 dialog internal horizontal overflow"

        # Keyboard-only scrolling of confirmBody to the end (5th duplicate item)
        confirm_body = dialog.get_by_role("region", name="登録確認の詳細")
        await expect(dialog.get_by_role("button", name="キャンセル")).to_be_focused()
        await page.keyboard.press("Shift+Tab")
        await expect(confirm_body).to_be_focused()
        scroll_metrics = await confirm_body.evaluate(
            "el => ({ sh: el.scrollHeight, ch: el.clientHeight, st: el.scrollTop })"
        )
        if width == 320:
            assert scroll_metrics["sh"] > scroll_metrics["ch"], (
                f"320px dup-5 confirmBody must be scrollable: {scroll_metrics}"
            )
            await page.keyboard.press("PageDown")
            await page.wait_for_function(
                """() => {
                  const el = document.querySelector('[role="region"][aria-label="登録確認の詳細"]');
                  return !!el && el.scrollTop > 0;
                }""",
                timeout=3000,
            )
            await page.keyboard.press("End")
            await page.wait_for_function(
                """() => {
                  const el = document.querySelector('[role="region"][aria-label="登録確認の詳細"]');
                  return !!el && el.scrollTop + el.clientHeight >= el.scrollHeight - 2;
                }""",
                timeout=3000,
            )
            fifth_visible = (
                await dialog.locator("ol li")
                .nth(4)
                .evaluate(
                    """(li) => {
                  const body = li.closest('[role="region"]');
                  const br = body.getBoundingClientRect();
                  const lr = li.getBoundingClientRect();
                  return lr.bottom <= br.bottom + 2 && lr.top >= br.top - 2;
                }"""
                )
            )
            assert fifth_visible, "5th duplicate candidate not visible after keyboard scroll"
        # Tab cycles from scroll region -> cancel -> approve
        await page.keyboard.press("Tab")
        await expect(dialog.get_by_role("button", name="キャンセル")).to_be_focused()
        await page.keyboard.press("Tab")
        await expect(dialog.get_by_role("button", name="登録を確定する")).to_be_focused()

        # Cancel, remove #11 via unique button aria-label while off-list, accept discard confirm, re-submit
        await dialog.get_by_role("button", name="キャンセル").click()
        await expect(dialog).not_to_be_visible()
        state["dialog_queue"] = ["accept"]
        await form.get_by_role("button", name="候補 #11（").click()
        await expect(form).not_to_contain_text("候補 #11")
        await expect(panel).to_contain_text("選択中 4件（うち一覧外 1件）")
        await fill_valid_form(form, "DUP4", with_draft=False)
        await form.get_by_role("button", name="出典を登録する").click()
        await expect(dialog).to_be_visible()
        await dialog.get_by_role("button", name="登録を確定する").click()
        await panel.get_by_role("heading", name="ニュース候補").wait_for(state="visible")
        assert len(state["posts"]) == 1
        assert state["posts"][0]["ids"] == ["dup-1", "dup-2", "dup-3", "dup-5"]

        assert not state["browser_net_violations"], state["browser_net_violations"]
        assert not state["page_errors"], state["page_errors"]
        assert not state["unexpected_api"], state["unexpected_api"]
    finally:
        await ctx.close()


async def run_same_mount_harness(browser, repo_root: Path) -> None:
    """Test same-mount Candidates invalidation/can_draft/day/title defenses via isolated temp build."""
    with tempfile.TemporaryDirectory(prefix="fe121-harness-") as tmp_str:
        tmp_root = Path(tmp_str)
        web_dst = tmp_root / "web"
        shutil.copytree(repo_root / "web/src", web_dst / "src")
        for cfg in ("next.config.ts", "tsconfig.json", "postcss.config.mjs", "package.json"):
            shutil.copy2(repo_root / "web" / cfg, web_dst / cfg)
        (tmp_root / "config").mkdir()
        shutil.copy2(repo_root / "config/topics.json", tmp_root / "config/topics.json")

        # Read-only symlink view of existing node_modules (zero installs, zero mutations)
        nm_src = repo_root / "web/node_modules"
        nm_dst = web_dst / "node_modules"
        nm_dst.mkdir()
        for entry in sorted(nm_src.iterdir()):
            if entry.name == ".cache":
                continue
            (nm_dst / entry.name).symlink_to(entry.resolve())

        harness_tsx = """"use client";

import { useState } from "react";
import { Candidates, type DiscoveryReport } from "../discovery";

function baseReport(): DiscoveryReport {
  return {
    day: "2026-12-30",
    enabled: true,
    window_open: true,
    next_at: "2026-12-31T06:00:00+09:00",
    can_register: true,
    can_draft: true,
    draft_until: "2026-12-30T06:45:00+09:00",
    hidden_search: 0,
    routes: [
      { id: "web_search", status: "DONE", observed_at: null, data_through: "", count: 1, held: 0, reason: "" },
      { id: "hf_hub", status: "DONE", observed_at: null, data_through: "", count: 2, held: 0, reason: "" },
    ],
    total: 3,
    items: [
      {
        id: "cand-1",
        title: "Harness Alpha Model",
        routes: ["hf_hub"],
        verified: false,
        reviewable: true,
        url: "https://huggingface.co/org/alpha",
        reason: "EVIDENCE_REQUIRED",
        attribution: "",
      },
      {
        id: "cand-2",
        title: "Harness Beta Model",
        routes: ["hf_hub"],
        verified: false,
        reviewable: true,
        url: "https://huggingface.co/org/beta",
        reason: "EVIDENCE_REQUIRED",
        attribution: "",
      },
      {
        id: "cand-3",
        title: "Harness Gamma Model",
        routes: ["web_search"],
        verified: false,
        reviewable: true,
        cited: true,
        url: "https://example.org/gamma",
        reason: "EVIDENCE_REQUIRED",
        attribution: "",
      },
    ],
  };
}

export function SameMountHarness() {
  const [report, setReport] = useState<DiscoveryReport>(() => baseReport());
  const [posts, setPosts] = useState<object[]>([]);
  return (
    <main className="shell">
      <div>
        <button type="button" onClick={() => setReport(baseReport())}>H_RESET</button>
        <button
          type="button"
          onClick={() =>
            setReport((cur) => ({
              ...cur,
              items: cur.items.map((it) =>
                it.id === "cand-2" ? { ...it, verified: true, reviewable: false, reason: "VERIFIED_DRAFT" } : it,
              ),
            }))
          }
        >
          H_INVALIDATE_CAND2
        </button>
        <button
          type="button"
          onClick={() => setReport((cur) => ({ ...cur, can_draft: false }))}
        >
          H_REVOKE_DRAFT
        </button>
        <button
          type="button"
          onClick={() => setReport((cur) => ({ ...cur, can_register: false }))}
        >
          H_REVOKE_REGISTER
        </button>
        <button
          type="button"
          onClick={() => setReport((cur) => ({ ...cur, day: "2026-12-31" }))}
        >
          H_CHANGE_DAY
        </button>
        <button
          type="button"
          onClick={() =>
            setReport((cur) => ({
              ...cur,
              items: cur.items.map((it) =>
                it.id === "cand-1" ? { ...it, title: "Harness Alpha RENAMED" } : it,
              ),
            }))
          }
        >
          H_RENAME_CAND1
        </button>
        <output data-testid="harness-posts">{JSON.stringify(posts)}</output>
      </div>
      <section aria-label="ニュースの発見経路">
        <Candidates
          report={report}
          register={async (data) => {
            setPosts((prev) => [...prev, data]);
          }}
        />
      </section>
    </main>
  );
}
"""
        (web_dst / "src/app/harness.tsx").write_text(harness_tsx, encoding="utf-8")
        (web_dst / "src/app/page.tsx").write_text(
            'import { SameMountHarness } from "./harness";\nexport default function Page() { return <SameMountHarness />; }\n',
            encoding="utf-8",
        )

        fake_home = tmp_root / "fake-home"
        fake_tmp = tmp_root / "tmp"
        fake_home.mkdir()
        fake_tmp.mkdir()
        node_bin = shutil.which("node")
        assert node_bin, "node binary not found"
        clean_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(fake_home),
            "TMPDIR": str(fake_tmp),
            "NODE_ENV": "production",
            "NEXT_TELEMETRY_DISABLED": "1",
            "DO_NOT_TRACK": "1",
            "CI": "1",
        }
        proc = subprocess.run(
            [node_bin, str(web_dst / "node_modules/next/dist/bin/next"), "build", "--webpack"],
            cwd=str(web_dst),
            env=clean_env,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"Harness build failed:\n{proc.stdout}\n{proc.stderr}"
        harness_out = (web_dst / "out").resolve()

        for width, height in ((320, 800), (1180, 900)):
            dialogs: list[dict[str, str]] = []
            dialog_queue: list[str] = []
            browser_net_violations: list[str] = []
            page_errors: list[str] = []
            ctx = await browser.new_context(
                viewport={"width": width, "height": height}, service_workers="block"
            )
            page = await ctx.new_page()

            async def handle_harness_route(
                route,
                *,
                _out=harness_out,
                _violations=browser_net_violations,
            ):
                url = route.request.url
                if not (url.startswith(BASE_URL + "/") or url == BASE_URL):
                    _violations.append(url)
                    await route.abort()
                    return
                path = urlparse(url).path or "/"
                rel = path.lstrip("/")
                if not rel or rel.endswith("/"):
                    rel = rel + "index.html"
                target = (_out / rel).resolve()
                if not str(target).startswith(str(_out)) or not target.is_file():
                    await route.fulfill(status=404, body="Not found")
                    return
                ctype, _ = mimetypes.guess_type(str(target))
                await route.fulfill(
                    status=200,
                    headers={"Content-Type": ctype or "application/octet-stream"},
                    body=target.read_bytes(),
                )

            await page.route("**/*", handle_harness_route)
            page.on("pageerror", lambda err, _errs=page_errors: _errs.append(str(err)))

            async def on_dialog(d, _dialogs=dialogs, _queue=dialog_queue):
                action = _queue.pop(0) if _queue else "dismiss"
                _dialogs.append({"type": d.type, "action": action, "message": d.message})
                if action == "accept":
                    await d.accept()
                else:
                    await d.dismiss()

            page.on("dialog", lambda d, _cb=on_dialog: asyncio.create_task(_cb(d)))

            try:
                await page.goto(BASE_URL + "/", wait_until="networkidle")
                panel = page.get_by_role("region", name="ニュースの発見経路")
                form = panel.get_by_role("form", name="出典の登録")
                dialog = panel.get_by_role("dialog", name="出典の登録内容を確認")

                # Finding 2 regression: partial invalidation must NOT overwrite child isDirty checker
                await panel.get_by_role("checkbox", name="候補 #1（").check()
                await panel.get_by_role("checkbox", name="候補 #2（").check()
                await form.locator('input[name="official"]').fill("https://example.org/pre")
                await page.get_by_role("button", name="H_INVALIDATE_CAND2").click()
                await expect(form).not_to_contain_text("Harness Beta Model")
                await expect(panel.get_by_role("alert")).to_contain_text("一部候補が登録対象外")
                await expect(form.locator('input[name="official"]')).to_have_value("")
                # Fill only official & product (leaving kind="official" and draft=false)
                await form.locator('input[name="official"]').fill("https://example.org/after")
                await form.locator('input[name="product"]').fill("AfterProduct")
                dialog_queue.clear()
                dialog_queue.append("dismiss")
                dialogs.clear()
                await panel.get_by_role("checkbox", name="候補 #3（").click()
                assert len(dialogs) == 1, f"{width}px Finding 2: discard confirm did not fire!"
                await expect(form.locator('input[name="official"]')).to_have_value(
                    "https://example.org/after"
                )
                await expect(panel.get_by_role("checkbox", name="候補 #3（")).not_to_be_checked()
                dialog_queue.append("accept")
                await panel.get_by_role("checkbox", name="候補 #3（").click()
                await expect(panel.get_by_role("checkbox", name="候補 #3（")).to_be_checked()
                await expect(form.locator('input[name="official"]')).to_have_value("")

                # Finding 3a: can_draft true -> false while confirm dialog is open with draft=true
                await page.get_by_role("button", name="H_RESET").click()
                await panel.get_by_role("checkbox", name="候補 #3（").uncheck()
                await fill_valid_form(form, "DRAFTREV", with_draft=True)
                await form.get_by_role("button", name="出典を登録する").click()
                await expect(dialog).to_be_visible()
                await page.locator("button", has_text="H_REVOKE_DRAFT").evaluate("el => el.click()")
                await expect(dialog).not_to_be_visible()
                await expect(form.locator('input[name="draft"]')).to_be_disabled()
                await expect(form.locator('input[name="draft"]')).not_to_be_checked()
                await expect(form.locator('input[name="draft_basis"]')).to_have_count(0)
                await expect(panel.get_by_role("alert")).to_contain_text("許可条件または取得結果")
                assert await page.get_by_test_id("harness-posts").inner_text() == "[]"

                # Finding 3b: same-ID title change while dialog is open discards dialog & inputs
                await page.get_by_role("button", name="H_RESET").click()
                await fill_valid_form(form, "RENAME", with_draft=False)
                await form.get_by_role("button", name="出典を登録する").click()
                await expect(dialog).to_be_visible()
                await page.locator("button", has_text="H_RENAME_CAND1").evaluate("el => el.click()")
                await expect(dialog).not_to_be_visible()
                await expect(form.locator('input[name="official"]')).to_have_value("")
                await expect(panel.get_by_role("alert")).to_contain_text("許可条件または取得結果")
                assert await page.get_by_test_id("harness-posts").inner_text() == "[]"

                # Finding 3c: day change while dialog is open clears selection & inputs
                await page.get_by_role("button", name="H_RESET").click()
                await fill_valid_form(form, "DAYCHG", with_draft=False)
                await form.get_by_role("button", name="出典を登録する").click()
                await expect(dialog).to_be_visible()
                await page.locator("button", has_text="H_CHANGE_DAY").evaluate("el => el.click()")
                await expect(dialog).not_to_be_visible()
                await expect(form).to_have_count(0)
                await expect(panel.get_by_role("alert")).to_contain_text("配信日が変わった")
                assert await page.get_by_test_id("harness-posts").inner_text() == "[]"

                # Finding 3d: can_register false while dialog is open tears down form immediately
                await page.get_by_role("button", name="H_RESET").click()
                await panel.get_by_role("checkbox", name="候補 #1（").check()
                await fill_valid_form(form, "REGREV", with_draft=False)
                await form.get_by_role("button", name="出典を登録する").click()
                await expect(dialog).to_be_visible()
                await page.locator("button", has_text="H_REVOKE_REGISTER").evaluate(
                    "el => el.click()"
                )
                await expect(dialog).not_to_be_visible()
                await expect(form).to_have_count(0)
                await expect(panel.get_by_role("checkbox")).to_have_count(0)
                assert await page.get_by_test_id("harness-posts").inner_text() == "[]"

                await assert_no_horizontal_overflow(page, f"harness {width}px")
                assert not browser_net_violations, browser_net_violations
                assert not page_errors, page_errors
            finally:
                await ctx.close()
            print(f"same_mount_harness {width}px OK")


async def check_public_non_exposure(browser, public_out: Path) -> None:
    index_html = (public_out / "index.html").read_text(encoding="utf-8")
    assert 'name="pjt03-operations"' not in index_html, "public build leaked pjt03-operations meta"

    for width, height in ((320, 800), (1180, 900)):
        admin_requests: list[str] = []
        browser_net_violations: list[str] = []
        page_errors: list[str] = []
        ctx = await browser.new_context(
            viewport={"width": width, "height": height}, service_workers="block"
        )
        page = await ctx.new_page()

        async def handle_pub_route(
            route,
            *,
            _admin_requests=admin_requests,
            _browser_net_violations=browser_net_violations,
        ):
            url = route.request.url
            if not (url.startswith(BASE_URL + "/") or url == BASE_URL):
                _browser_net_violations.append(url)
                await route.abort()
                return
            path = urlparse(url).path or "/"
            if path.startswith("/api/admin/"):
                _admin_requests.append(path)
                await route.fulfill(
                    status=404,
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"code": "FORBIDDEN"}),
                )
                return
            if path == "/api/v1/news":
                await route.fulfill(
                    status=200,
                    headers={"Content-Type": "application/json", "Cache-Control": "no-store"},
                    body=json.dumps(
                        {
                            "status": "PENDING",
                            "updated_at": None,
                            "issue_day": "2026-12-30",
                            "items": [],
                            "next_cursor": None,
                        }
                    ),
                )
                return
            if path.startswith("/api/"):
                await route.fulfill(
                    status=404,
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"code": "UNAVAILABLE"}),
                )
                return
            rel = path.lstrip("/")
            if not rel or rel.endswith("/"):
                rel = rel + "index.html"
            target = (public_out / rel).resolve()
            if not str(target).startswith(str(public_out)) or not target.is_file():
                await route.fulfill(status=404, body="Not found")
                return
            ctype, _ = mimetypes.guess_type(str(target))
            await route.fulfill(
                status=200,
                headers={"Content-Type": ctype or "application/octet-stream"},
                body=target.read_bytes(),
            )

        await page.route("**/*", handle_pub_route)
        page.on("pageerror", lambda err, _errs=page_errors: _errs.append(str(err)))
        try:
            await page.goto(BASE_URL + "/", wait_until="networkidle")
            body_text = await page.evaluate("() => document.body.innerText")
            for forbidden in (
                "ログイン →",
                "運営画面へ",
                "出典を登録",
                "出典の登録内容を確認",
                "ニュースの発見経路",
                "候補 #",
            ):
                assert forbidden not in body_text, (
                    f"public build rendered operations UI string at {width}px: {forbidden}"
                )
            assert await page.locator("dialog", has_text="出典の登録内容を確認").count() == 0
            assert not admin_requests, f"public build requested admin API: {admin_requests}"
            assert not browser_net_violations, browser_net_violations
            assert not page_errors, page_errors
            await assert_no_horizontal_overflow(page, f"public build {width}px")
        finally:
            await ctx.close()


async def main() -> int:
    if len(sys.argv) not in (2, 3):
        print(
            "Usage: uv run --offline --with playwright python "
            "web/tests/verify_discovery_selection_121.py web/out [public_out]",
            file=sys.stderr,
        )
        return 2
    ops_out = Path(sys.argv[1]).resolve()
    assert (ops_out / "index.html").is_file(), f"Missing built export: {ops_out / 'index.html'}"

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            channel="chrome",
            headless=True,
            args=[
                "--disable-background-networking",
                "--no-proxy-server",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            ],
        )
        try:
            for width, height in ((320, 800), (1180, 900)):
                await run_selection_suite(browser, ops_out, width, height)
                print(f"selection_121 {width}px OK")
                await run_dup_suite(browser, ops_out, width, height)
                print(f"dup5_121 {width}px OK")
            await run_same_mount_harness(browser, Path(__file__).resolve().parents[2])
            if len(sys.argv) == 3:
                pub_out = Path(sys.argv[2]).resolve()
                await check_public_non_exposure(browser, pub_out)
                print("public_non_exposure OK (runtime DOM & API, 320px/1180px)")
            else:
                print("public_non_exposure SKIPPED (public_out not supplied)")
        finally:
            await browser.close()

    assert not _PY_NET_VIOLATIONS, f"Python external network violations: {_PY_NET_VIOLATIONS}"
    if len(sys.argv) == 3:
        print("DISCOVERY_SELECTION_121_ALL_OK widths=320,1180 external_net_violations=0")
    else:
        print(
            "DISCOVERY_SELECTION_121_OPS_ONLY_OK widths=320,1180 "
            "external_net_violations=0 public_non_exposure=SKIPPED"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
