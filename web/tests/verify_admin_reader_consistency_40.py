"""Offline end-to-end consistency check between Admin review and Reader detail (Refs #40).

Standalone test verifying two separate offline scenarios on the real backend projection path
(`moto.mock_aws()` + `OperationsLedger("early")` + `shared_run` + `api.dispatch` + `Desk.publish()`
+ `DailyShelf` / `Reader`):
1. Synthetic pre-rewritten display scenario (`Harness`: `ID_TARGET` reject -> simulated rewrite
   with `previous`, plus `ID_OTHER` without question):
   - Treated strictly as a display consistency check for a synthetic pre-rewritten input,
     NOT counted as reproducing post-approval editing.
   - Verifies Reader list cards by article ID (title, summary, source) as well as Admin DOM,
     pre-approval / pre-publish hiding, pre-answer isolation, and Reader detail DOM.
2. Real post-approval manual edit -> recheck -> re-approval (`approve_both`) scenario
   (`ReapprovalHarness`: `ID_REAPP` paper with question):
   - Unpublished v1 approved via `approve_both` -> edited via real `POST /api/admin/edit`
     -> `RECHECK` (old approval & question approval invalidated, no `previous` diff)
     -> real `revision.recheck()` inside `shared_io.isolated` with deterministic check reply
     -> `READY` v2 (`version` increments, `edition` increments on edit and stays unchanged on
        re-approval)
     -> separate publish-time gate checks at real publish time for `RECHECK` and
        pre-reapproval `READY` (0 published, empty list, direct URL 404 & hidden)
     -> UI `approve_both` re-approval -> real `Desk.publish()` -> Reader list/detail check
        (confirming question exists in published edition before pre-answer non-exposure and
        post-answer match checks).
3. Run states (`run_state_check`): the real operator procedure begins, stops, resumes, switches
   and removes the manual run while one screen stays open.
4. Approving again for another target (`target_flow_check`, `target_change_check`): articles are
   approved, the stopped run's ledger is pinned and another run takes it over. No operator
   procedure changes the run on a pinned ledger yet, so that one row is written directly here.

No product code, contracts, CI, or existing tests are modified.
Zero external network access and zero real AWS usage:
- Strips ambient AWS_* and proxy environment variables BEFORE importing boto3/moto/pjt03.
- Forces AWS_EC2_METADATA_DISABLED=true, /dev/null config/credentials, and dummy keys.
- Blocks non-loopback Python sockets from before initialization until script exit.
- Aborts non-loopback browser requests and fails if any violation occurs.
- Runs with LIVE_ENABLED=false. Only the owner's manual run (MANUAL_ENABLED) is open.
"""

from __future__ import annotations

import os
import re
import socket
import sys
import threading
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

# ---------------------------------------------------------------------------
# 1. Environment isolation & Python socket guard BEFORE any AWS/moto imports
# ---------------------------------------------------------------------------

_STRIP_ENV_PREFIXES = (
    "AWS_",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "OPENAI_",
    "GOOGLE_",
    "GEMINI_",
    "ANTHROPIC_",
    "CLAUDE_",
    "PJT03_",
)
_STRIP_ENV_KEYS = frozenset(
    {"SEARCH_SECRET_ARN", "FETCH_ENABLED", "OWNER_WINDOW_ID", "EDITORIAL_LEDGER_ID"}
)
for _env_key in list(os.environ):
    _upper_key = _env_key.upper()
    if _upper_key.startswith(_STRIP_ENV_PREFIXES) or _upper_key in _STRIP_ENV_KEYS:
        del os.environ[_env_key]

os.environ.update(
    AWS_EC2_METADATA_DISABLED="true",
    AWS_CONFIG_FILE="/dev/null",
    AWS_SHARED_CREDENTIALS_FILE="/dev/null",
    AWS_ACCESS_KEY_ID="testing",
    AWS_SECRET_ACCESS_KEY="testing",
    AWS_SESSION_TOKEN="testing",
    AWS_DEFAULT_REGION="us-east-1",
    AWS_REGION="us-east-1",
    PYTHONDONTWRITEBYTECODE="1",
    LIVE_ENABLED="false",
)


class ExternalNetworkError(RuntimeError):
    """Raised when Python attempts a disallowed socket connection."""


class ConsistencyMismatch(AssertionError):
    """Raised when a screen/field deviates from the independent expectation."""

    def __init__(self, screen: str, field: str, message: str):
        self.screen = screen
        self.field = field
        super().__init__(f"[{screen}] {field}: {message}")


_ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_ALLOWED_LOOPBACK_PORTS: set[int] = set()
_PYTHON_NET_VIOLATIONS: list[str] = []
_SELF_CHECK_MODE = False
_NET_LOCK = threading.Lock()

_ORIG_CONNECT = socket.socket.connect
_ORIG_CONNECT_EX = socket.socket.connect_ex
_ORIG_CREATE_CONNECTION = socket.create_connection


def _check_socket_target(family: int, address: Any) -> None:
    if hasattr(socket, "AF_UNIX") and family == socket.AF_UNIX:
        return
    if isinstance(address, tuple) and len(address) >= 2:
        host, port = address[0], address[1]
        if host in _ALLOWED_LOOPBACK_HOSTS and port in _ALLOWED_LOOPBACK_PORTS:
            return
    detail = f"family={family} address={address!r}"
    if not _SELF_CHECK_MODE:
        with _NET_LOCK:
            _PYTHON_NET_VIOLATIONS.append(detail)
    raise ExternalNetworkError(f"Blocked disallowed Python socket connection: {detail}")


def _guarded_connect(self: socket.socket, address: Any) -> Any:
    _check_socket_target(self.family, address)
    return _ORIG_CONNECT(self, address)


def _guarded_connect_ex(self: socket.socket, address: Any) -> Any:
    _check_socket_target(self.family, address)
    return _ORIG_CONNECT_EX(self, address)


def _guarded_create_connection(address: Any, *args: Any, **kwargs: Any) -> socket.socket:
    _check_socket_target(socket.AF_INET, address)
    return _ORIG_CREATE_CONNECTION(address, *args, **kwargs)


socket.socket.connect = _guarded_connect  # type: ignore[method-assign]
socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign]
socket.create_connection = _guarded_create_connection  # type: ignore[assignment]


def _verify_python_socket_guard() -> None:
    global _SELF_CHECK_MODE
    _SELF_CHECK_MODE = True
    try:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.connect(("192.0.2.1", 443))
            finally:
                s.close()
        except ExternalNetworkError:
            pass
        else:
            raise AssertionError("Python socket guard failed to block external connect()")
        try:
            socket.create_connection(("192.0.2.1", 443), timeout=1)
        except ExternalNetworkError:
            pass
        else:
            raise AssertionError("Python socket guard failed to block create_connection()")
    finally:
        _SELF_CHECK_MODE = False


# Verify guard immediately before importing moto / boto3 / pjt03 / playwright.
_verify_python_socket_guard()

import json  # noqa: E402

from moto import mock_aws  # noqa: E402
from playwright.sync_api import expect, sync_playwright  # noqa: E402
from shared_daily_reapproval_checks import _bucket_button  # noqa: E402

from pjt03.adapters.dynamo import Conflict, Store, test_client  # noqa: E402
from pjt03.adapters.models import WireReply  # noqa: E402
from pjt03.collection.feed import normalize  # noqa: E402
from pjt03.common.clock import JST, FixtureClock, millis  # noqa: E402
from pjt03.common.config import Hold, OperationsLedger, digest, encoded  # noqa: E402
from pjt03.daily import early, quality, revision  # noqa: E402
from pjt03.daily.approval import proof_binding  # noqa: E402
from pjt03.daily.desk import Desk, minute  # noqa: E402
from pjt03.daily.policy import OWNER_POLICY  # noqa: E402
from pjt03.daily.scope import exclusions  # noqa: E402
from pjt03.editorial.paper_pilot import TERMS  # noqa: E402
from pjt03.operations import api, manual, runtime, shared_io, shared_run  # noqa: E402
from pjt03.operations.owner_window import CURRENT, Window, prepare  # noqa: E402
from pjt03.reader.contract import ApiError  # noqa: E402
from pjt03.reader.daily import DailyShelf  # noqa: E402
from pjt03.reader.service import Reader, Role  # noqa: E402

# ---------------------------------------------------------------------------
# 2. Fixed synthetic inputs & independent expectations (never derived from UI)
# ---------------------------------------------------------------------------

OWNER_SUB = "synthetic-owner-40"
API_ID = "synthetic-api-40"
CLIENT_ID = "synthetic-client-40"
ISSUER = "https://login.invalid"
RUN_A, RUN_B = "a" * 32, "b" * 32
LIMIT_MICRO_USD = 3_500_000
SETTINGS = dict(limit_micro_usd=LIMIT_MICRO_USD, enabled=True)

ID_TARGET = "1" * 64
ID_OTHER = "2" * 64
ID_NONEXISTENT = "9" * 64

V1_MARKER = "旧版V1固有マーカー"
V2_MARKER = "新版V2固有マーカー"
OTHER_MARKER = "別稿B固有マーカー"

TARGET_RELATION = "実践"
TARGET_V1_ARTICLE = dict(
    title=f"架空の検索評価検証（{V1_MARKER}）",
    summary=f"架空の要約：{V1_MARKER}を含む改稿前の原稿。",
    explanation=f"旧版解説（{V1_MARKER}）：仮定Xのみで比較結果を解釈する改稿前の説明。",
    focus=f"旧版着眼点（{V1_MARKER}）：母数定義を先に確認するか。",
    discussion=f"旧版議論（{V1_MARKER}）：どの除外規則を優先しますか？",
)
TARGET_V2_ARTICLE = dict(
    title=f"架空の検索評価手法の比較（{V2_MARKER}）",
    summary=f"架空の要約：{V2_MARKER}を含む再承認対象の新版原稿。",
    detail=f"架空の詳細（{V2_MARKER}）：同一の質問集合120件で除外規則3種類を比較した。",
    example=f"架空の活用例（{V2_MARKER}）：仮に社内文書検索へ適用する場合、除外件数と代表例を並べて確認する。",
    significance=f"架空の注意点（{V2_MARKER}）：試験環境での観測値であり実運用保証ではない。",
    explanation=(
        f"新版解説（{V2_MARKER}）：第5回の検索拡張では、出典に記された評価手順と"
        "説明上の仮定Y（評価対象集合を固定した前提）を分けて判断する。"
    ),
    focus=f"新版着眼点（{V2_MARKER}）：仮定Yのもとで適合率と再現率のどちらを優先するか。",
    discussion=f"新版議論（{V2_MARKER}）：誤除外を防ぐためどの条件から見直しますか？",
)
TARGET_V2_QUESTION = dict(
    topic="K05",
    situation="仮に、社内FAQ検索で回答品質が低下し、対象件数120件の検証結果から改善策を選ぶ場面を考える。",
    choices=[
        "関連度の低い文書だけを除き、代表例と再現率を併せて確認する",
        "上位3件のみへ機械的に絞り込み、確認工数を最小化する",
        "全件を検索対象に戻し、除外ルールを撤廃して様子を見る",
    ],
    reasons=[
        "不要文書と必要文書の境目を実例で見極め、取りこぼしを抑えるため",
        "処理速度と運用コストの削減を最優先に置くため",
        "検証結果より過去の運用手順の継続を重視するため",
    ],
    conditions=[
        "評価集合の代表例を点検する工数を確保でき、取りこぼし防止を重視する場合に有効。",
        "応答速度の上限が厳しく、再現率の低下を許容できる場合に有効。",
        "誤答リスクより網羅性を絶対視し、再設計まで時間をかける場合に有効。",
    ],
    rationale="原因特定中は取りこぼしを抑えるため、除外と代表例点検を併用する。",
    answer=[0, 0],
)
TARGET_SOURCE = dict(
    issuer="arXiv",
    kind="research",
    kind_label="研究論文",
    url="https://arxiv.org/abs/2612.90001v1",
    version="2612.90001v1",
    original_title="Synthetic Retrieval Evaluation Study v1",
    facts=["架空出典Aの事実1：評価集合は質問120件で構成され、3種類の除外規則を比較した。"],
)

OTHER_RELATION = "応用"
OTHER_ARTICLE = dict(
    title=f"架空の運用監視設計メモ（{OTHER_MARKER}）",
    summary=f"架空の要約：{OTHER_MARKER}を含む設問なしの対照用別稿。",
    explanation=(
        f"別稿解説（{OTHER_MARKER}）：第8回のMLOpsでは、スコア分布の偏りを"
        "仮定Z（週次で入力傾向が変化する前提）として監視設計に組み込む。"
    ),
    focus=f"別稿着眼点（{OTHER_MARKER}）：自動処理から人手確認へ戻す基準はどこか。",
    discussion=f"別稿議論（{OTHER_MARKER}）：監視指標の更新頻度をどう決めますか？",
)
# The next run holds the same material under the same ID and version, with another text.
NEXT_RUN_MARKER = "切替後の運転の固有マーカー"
NEXT_RUN_OTHER_ARTICLE = dict(OTHER_ARTICLE, title=f"架空の運用監視設計メモ（{NEXT_RUN_MARKER}）")
OTHER_SOURCE = dict(
    issuer="arXiv",
    kind="research",
    kind_label="研究論文",
    url="https://arxiv.org/abs/2612.90002v1",
    version="2612.90002v1",
    original_title="Synthetic Monitoring Design Memo v1",
    facts=["架空出典Bの事実1：週次の分布確認で異常検知と差し戻し率を記録した。"],
)

# Isolated real post-approval manual edit -> recheck -> re-approval scenario (Refs #40).
REAPP_BASE = "2612.90010"
REAPP_VERSION = f"{REAPP_BASE}v1"
REAPP_URL = f"https://arxiv.org/abs/{REAPP_VERSION}"
ID_REAPP = digest(encoded(("source", f"https://arxiv.org/abs/{REAPP_BASE}")))
REAPP_V1_MARKER = "手動改稿前旧版マーカー"
REAPP_V2_MARKER = "手動改稿後新版マーカー"
REAPP_FACTS = ["架空出典Cの事実1：評価集合は質問80件で構成され、2種類の再ランク規則を比較した。"]
REAPP_DESC_HASH = digest(normalize("\n".join(REAPP_FACTS)).encode())
REAPP_SOURCE = dict(
    issuer="arXiv",
    kind="research",
    kind_label="研究論文",
    url=REAPP_URL,
    version=REAPP_VERSION,
    original_title="Synthetic Re-ranking Evaluation Study v1",
    facts=REAPP_FACTS,
)
REAPP_RELATION = "実践"
REAPP_V1_ARTICLE = dict(
    title=f"架空の再ランク規則評価の初版（{REAPP_V1_MARKER}）",
    summary=f"架空の要約：{REAPP_V1_MARKER}。質問80件の評価集合で2種類の再ランク規則を比較した初版。",
    detail=f"架空の詳細：{REAPP_V1_MARKER}。同一の質問80件を用いて2種類の順序付け規則の差分を集計した。",
    significance=f"架空の注意点：{REAPP_V1_MARKER}。試験用の記録であり実運用への保証ではない。",
    example=f"架空の活用例：{REAPP_V1_MARKER}。仮に技術文書検索へ当てはめる場合は代表例の順位を確認する。",
    explanation=f"旧版の手動改稿前解説：{REAPP_V1_MARKER}。検索後の並び替えで指標の前提を先に揃える説明。",
    focus=f"旧版の手動改稿前着眼点：{REAPP_V1_MARKER}。どの指標の変化を優先して点検するか。",
    discussion=f"旧版の手動改稿前議論：{REAPP_V1_MARKER}。最初にどの条件を固定しますか？",
)
REAPP_V2_ARTICLE = dict(
    title=f"架空の再ランク規則比較の改訂版（{REAPP_V2_MARKER}）",
    summary=f"架空の要約：{REAPP_V2_MARKER}。質問80件の評価集合で2種類の再ランク規則を比べた改訂版。",
    detail=f"架空の詳細：{REAPP_V2_MARKER}。質問80件を対象に2種類の順序付け規則の入れ替わり傾向を整理した。",
    significance=f"架空の注意点：{REAPP_V2_MARKER}。限定的な評価記録であり一般化には追加確認が必要である。",
    example=f"架空の活用例：{REAPP_V2_MARKER}。仮にヘルプ検索へ応用するなら順位変動の大きい質問を抽出して点検する。",
    explanation=(
        f"新版の手動改稿後解説：{REAPP_V2_MARKER}。出典の事実と仮定を分けて読むことで、"
        "並び替えの差を過大解釈せずに改善判断へつなげられる。"
    ),
    focus=f"新版の手動改稿後着眼点：{REAPP_V2_MARKER}。順位変動の大きい事例をどの観点で切り分けるか。",
    discussion=f"新版の手動改稿後議論：{REAPP_V2_MARKER}。評価対象から外れやすい質問群をどう見つけますか？",
)
REAPP_QUESTION = dict(
    topic="K05",
    situation="仮に、社内ナレッジ検索の並び替え規則を更新し、利用部門から回答の取りこぼしが指摘された場面を考える。",
    choices=[
        "順位が下がった重要文書を洗い出し、再現率の変化を確かめてから採用を決める",
        "上位表示の応答速度だけを測り、手順を簡略化して全面切り替えする",
        "更新前の並び替えへ戻さず、月次の問い合わせ件数だけで様子を見る",
    ],
    reasons=[
        "見落としやすい必要文書の欠落を先に把握し、誤った全面適用を避けるため",
        "表示時間の短縮さえ満たせば回答品質の変動は問題にならないため",
        "問い合わせ数の増減だけで検索順位の妥当性を完全に判定できるため",
    ],
    conditions=[
        "重要文書の確認リストを準備でき、取りこぼし防止を重視する場合に向く。",
        "遅延制約が非常に厳しく、多少の網羅性低下を受け入れられる場合に向く。",
        "即時の影響把握よりも長期の傾向観測だけを行いたい場合に向く。",
    ],
    rationale="更新直後は見落としの大きい項目から影響を確認し、根拠が揃ってから展開する。",
    answer=[0, 0],
)

# A six-field draft with one number outside the cited fact and one shortage of evidence.
ID_WARN = "3" * 64
WARN_MARKER = "警告付き新稿マーカー"
WARN_RELATION = "応用"
WARN_ARTICLE = dict(
    title=f"架空の質問集合の見直し（{WARN_MARKER}）",
    summary="架空の評価で、質問の集合を見直した。",
    detail="見直した質問は987件だった。",
    explanation="集合を見直した前後で、同じ指標のまま比べられるかを考える。",
    focus="集合の違いと手法の違いを分けて読む。",
    discussion="どの条件をそろえて比べますか？",
    article_format="six",
)
WARN_SOURCE = dict(
    issuer="arXiv",
    url="https://arxiv.org/abs/2612.90003v1",
    version="2612.90003v1",
    original_title="Synthetic Question Set Revision v1",
    facts=["架空出典Dの事実1：評価に使う質問の集合を見直した。"],
)


def _independent_expectations(target_pub_date: str, other_pub_date: str) -> dict[str, Any]:
    """Build expectations strictly from fixed test input constants."""
    choice_to_condition = dict(
        zip(TARGET_V2_QUESTION["choices"], TARGET_V2_QUESTION["conditions"], strict=True)
    )
    ans_choice_idx, ans_reason_idx = TARGET_V2_QUESTION["answer"]
    target_source = dict(
        issuer=TARGET_SOURCE["issuer"],
        kind_label=TARGET_SOURCE["kind_label"],
        published=target_pub_date,
        url=TARGET_SOURCE["url"],
    )
    other_source = dict(
        issuer=OTHER_SOURCE["issuer"],
        kind_label=OTHER_SOURCE["kind_label"],
        published=other_pub_date,
        url=OTHER_SOURCE["url"],
    )
    return dict(
        target=dict(
            id=ID_TARGET,
            relation=TARGET_RELATION,
            edition_v2=2,
            title=TARGET_V2_ARTICLE["title"],
            summary=TARGET_V2_ARTICLE["summary"],
            detail=TARGET_V2_ARTICLE["detail"],
            example=TARGET_V2_ARTICLE["example"],
            significance=TARGET_V2_ARTICLE["significance"],
            explanation=TARGET_V2_ARTICLE["explanation"],
            focus=TARGET_V2_ARTICLE["focus"],
            discussion=TARGET_V2_ARTICLE["discussion"],
            situation=TARGET_V2_QUESTION["situation"],
            choices=list(TARGET_V2_QUESTION["choices"]),
            reasons=list(TARGET_V2_QUESTION["reasons"]),
            choices_to_conditions=choice_to_condition,
            correct_choice=TARGET_V2_QUESTION["choices"][ans_choice_idx],
            correct_reason=TARGET_V2_QUESTION["reasons"][ans_reason_idx],
            wrong_choice=TARGET_V2_QUESTION["choices"][1],
            wrong_reason=TARGET_V2_QUESTION["reasons"][1],
            rationale=TARGET_V2_QUESTION["rationale"],
            sources=[target_source],
            evidence_sources=[dict(issuer=TARGET_SOURCE["issuer"], url=TARGET_SOURCE["url"])],
            history=[(1, "却下"), (2, "AI改稿")],
            v1_marker=V1_MARKER,
            other_marker=OTHER_MARKER,
            other_explanation=OTHER_ARTICLE["explanation"],
        ),
        other=dict(
            id=ID_OTHER,
            relation=OTHER_RELATION,
            edition=1,
            title=OTHER_ARTICLE["title"],
            summary=OTHER_ARTICLE["summary"],
            explanation=OTHER_ARTICLE["explanation"],
            focus=OTHER_ARTICLE["focus"],
            discussion=OTHER_ARTICLE["discussion"],
            sources=[other_source],
            evidence_sources=[dict(issuer=OTHER_SOURCE["issuer"], url=OTHER_SOURCE["url"])],
            v1_marker=V1_MARKER,
            target_marker=V2_MARKER,
            target_explanation=TARGET_V2_ARTICLE["explanation"],
        ),
    )


def _reapproval_expectations(pub_date: str) -> dict[str, Any]:
    """Build independent expectations strictly from fixed v2 constants for ID_REAPP."""
    choice_to_condition = dict(
        zip(REAPP_QUESTION["choices"], REAPP_QUESTION["conditions"], strict=True)
    )
    ans_choice_idx, ans_reason_idx = REAPP_QUESTION["answer"]
    reapp_source = dict(
        issuer=REAPP_SOURCE["issuer"],
        kind_label=REAPP_SOURCE["kind_label"],
        published=pub_date,
        url=REAPP_SOURCE["url"],
    )
    return dict(
        id=ID_REAPP,
        relation=REAPP_RELATION,
        edition_v2=2,
        title=REAPP_V2_ARTICLE["title"],
        summary=REAPP_V2_ARTICLE["summary"],
        detail=REAPP_V2_ARTICLE["detail"],
        example=REAPP_V2_ARTICLE["example"],
        significance=REAPP_V2_ARTICLE["significance"],
        explanation=REAPP_V2_ARTICLE["explanation"],
        focus=REAPP_V2_ARTICLE["focus"],
        discussion=REAPP_V2_ARTICLE["discussion"],
        situation=REAPP_QUESTION["situation"],
        choices=list(REAPP_QUESTION["choices"]),
        reasons=list(REAPP_QUESTION["reasons"]),
        choices_to_conditions=choice_to_condition,
        correct_choice=REAPP_QUESTION["choices"][ans_choice_idx],
        correct_reason=REAPP_QUESTION["reasons"][ans_reason_idx],
        wrong_choice=REAPP_QUESTION["choices"][1],
        wrong_reason=REAPP_QUESTION["reasons"][1],
        rationale=REAPP_QUESTION["rationale"],
        sources=[reapp_source],
        evidence_sources=[dict(issuer=REAPP_SOURCE["issuer"], url=REAPP_SOURCE["url"])],
        history_pre=[(1, "記事・設問承認"), (1, "原稿修正")],
        history_post=[(1, "記事・設問承認"), (1, "原稿修正"), (2, "記事・設問承認")],
        v1_marker=REAPP_V1_MARKER,
        v2_marker=REAPP_V2_MARKER,
        other_marker=OTHER_MARKER,
    )


# ---------------------------------------------------------------------------
# 3. Screen-specific normalization (whitespace & fixed UI labels only; no drops)
# ---------------------------------------------------------------------------


def _norm_ws(text: str) -> str:
    """Collapse line breaks and consecutive whitespace without hiding empty/missing text."""
    return re.sub(r"\s+", " ", text).strip()


def _strip_prefix(screen: str, field: str, text: str, prefix: str) -> str:
    norm = _norm_ws(text)
    if not norm.startswith(prefix):
        raise ConsistencyMismatch(screen, field, f"missing expected prefix {prefix!r}: {norm!r}")
    return norm[len(prefix) :].strip()


def _strip_suffix(screen: str, field: str, text: str, suffix: str) -> str:
    norm = _norm_ws(text)
    if not norm.endswith(suffix):
        raise ConsistencyMismatch(screen, field, f"missing expected suffix {suffix!r}: {norm!r}")
    return norm[: -len(suffix)].strip()


def _strip_choice_label(screen: str, field: str, text: str, labels: str) -> str:
    norm = _norm_ws(text)
    m = re.fullmatch(rf"[{labels}]\s+(.*)", norm)
    if not m:
        raise ConsistencyMismatch(screen, field, f"missing option prefix [{labels}] in {norm!r}")
    return m.group(1).strip()


def _norm_source_kind_block(screen: str, raw: str) -> str:
    norm = _norm_ws(raw)
    m = re.fullmatch(r"（([^）]+)）", norm)
    if not m:
        raise ConsistencyMismatch(screen, "sources.kind", f"unexpected kind label format: {norm!r}")
    return m.group(1).strip()


# ---------------------------------------------------------------------------
# 4. Offline moto + OperationsLedger("early") + shared_run harness
# ---------------------------------------------------------------------------


def _env_setup(settings: OperationsLedger) -> None:
    os.environ.update(
        TABLE=settings.table,
        PURPOSE="early",
        API_ID=API_ID,
        CLIENT_ID=CLIENT_ID,
        OWNER_SUB=OWNER_SUB,
        ISSUER=ISSUER,
        LIVE_ENABLED="false",
        MANUAL_ENABLED="true",
        PROBE_ROLE="job",
        ACCOUNT_ID="000000000000",
    )


def _dispatch_api(
    store: Store,
    clock: FixtureClock,
    method: str,
    path: str,
    query: str,
    body: dict[str, Any] | None,
    run_id: str | None,
) -> tuple[int, Any]:
    event = dict(
        requestContext=dict(
            apiId=API_ID,
            http=dict(method=method),
            authorizer=dict(
                jwt=dict(
                    claims=dict(
                        sub=OWNER_SUB,
                        token_use="access",
                        client_id=CLIENT_ID,
                        iss=ISSUER,
                        scope="openid",
                        **{"cognito:groups": "[readers]"},
                    )
                )
            ),
        ),
        rawPath=path,
        rawQueryString=query,
        headers={"content-type": "application/json"} | ({"x-manual-run": run_id} if run_id else {}),
        body=json.dumps(body, ensure_ascii=False) if body is not None else "",
    )
    operator = path.startswith("/api/admin/")
    try:
        result = api.dispatch(store, clock, event, operator=operator)
        return 200, json.loads(json.dumps(result, ensure_ascii=False))
    except ApiError as exc:
        return exc.status, dict(code=exc.code)
    except Hold, Conflict:
        return 409, dict(code="CHECK_REQUIRED")
    except ValueError, KeyError, TypeError, RecursionError, OverflowError, AttributeError:
        return 400, dict(code="INVALID_INPUT")


class _BaseOfflineHarness:
    """Shared isolated offline moto DynamoDB + shared_run + real api.dispatch base."""

    def __init__(self, *, started: bool = True) -> None:
        self.lock = threading.Lock()
        self.settings = OperationsLedger("early")
        _env_setup(self.settings)
        self._mock = mock_aws()
        self._mock.start()
        try:
            client = test_client(None)
            client.create_table(
                TableName=self.settings.table,
                KeySchema=[
                    {"AttributeName": "pk", "KeyType": "HASH"},
                    {"AttributeName": "sk", "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "pk", "AttributeType": "S"},
                    {"AttributeName": "sk", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            self.store = Store(client, self.settings)
            self.clock = FixtureClock(datetime(2026, 12, 24, 12, 0, tzinfo=JST))
            if started:
                self.begin(RUN_A)
        except Exception:
            self._mock.stop()
            raise

    def begin(self, run_id: str) -> None:
        """Prepare, start and resume a run as the operator procedure does, then seed it."""
        records = dict(development=[{"canonical_url": "https://arxiv.org/abs/2612.00001"}])
        permit_data = dict(
            policy_id=OWNER_POLICY,
            purpose="early",
            source=early.SOURCE_ID,
            basis=TERMS,
            fetch=True,
            metadata=True,
            retain_abstract=True,
            openai_paid=True,
            google_paid=False,
            aws_web=True,
            limit_micro_usd=LIMIT_MICRO_USD,
            excluded_event_ids=exclusions(records, "early")["excluded_event_ids"],
        )
        routes = dict(
            routes=["durability"],
            metadata=True,
            policy_id="synthetic-40",
            until=None,
            min_interval_s=3600,
            search_bounds_verified=False,
        )
        with self.lock:
            window = Window(self.store, run_id)
            prepare(
                window, self.clock, OWNER_SUB, permit_data=permit_data, routes=routes, bulletins=[]
            )
            replace = self.store.get(*CURRENT).get("revision")
            shared_run.start(window, self.clock, OWNER_SUB, replace=replace)
            manual.switch(window, self.clock, OWNER_SUB, run_id, enabled=True)
            run = manual.current(self.store, self.clock, OWNER_SUB)
            scoped, sim_clock, permit = shared_run.session(run)
            self._seed(run, scoped, sim_clock, permit)
            scoped.commit(dict(pk="NIGHT", sk=str(run.day), state="DONE", grant=permit.grant))

    def switch(self, run_id: str, *, enabled: bool) -> None:
        """Stop or resume the run as the operator procedure does."""
        with self.lock:
            manual.switch(self.store, self.clock, OWNER_SUB, run_id, enabled=enabled)

    def pin(self) -> None:
        """Keep the stopped run's ledger for good, as the operator procedure does."""
        with self.lock:
            marker = self.store.get(*CURRENT)
            os.environ["EDITORIAL_LEDGER_ID"] = marker["run_id"]
            shared_run.pin(self.store, self.clock, OWNER_SUB, marker["run_id"], marker["revision"])

    def take_over(self, run_id: str) -> None:
        """Put another run on the pinned ledger. No procedure does this yet."""
        with self.lock:
            self.store.commit(dict(self.store.get(*CURRENT), run_id=run_id))

    def session(self):
        return shared_run.session(manual.current(self.store, self.clock, OWNER_SUB))

    def move(self, hour: int, minutes: int) -> None:
        """Move the business clock forward within the day."""
        with self.lock:
            run = manual.current(self.store, self.clock, OWNER_SUB)
            shared_run.move(run, minute(run.day, hour, minutes))

    def clear(self) -> None:
        """Return the synthetic table to the state before any run began."""
        with self.lock:
            key = dict(pk=dict(S=CURRENT[0]), sk=dict(S=CURRENT[1]))
            self.store.client.delete_item(TableName=self.store.table, Key=key)

    def _seed(self, run, scoped, sim_clock, permit) -> None:
        raise NotImplementedError

    def close(self) -> None:
        os.environ.pop("EDITORIAL_LEDGER_ID", None)
        self._mock.stop()

    def api(
        self, method: str, path: str, query: str = "", body: dict[str, Any] | None = None
    ) -> tuple[int, Any]:
        """Call the API as a screen that shows the current run."""
        return self.send(method, path, query, body, self.store.get(*CURRENT).get("run_id"))

    def send(
        self,
        method: str,
        path: str,
        query: str,
        body: dict[str, Any] | None,
        run_id: str | None,
    ) -> tuple[int, Any]:
        with self.lock:
            assert os.environ["LIVE_ENABLED"] == "false"
            assert runtime.live() is False
            return _dispatch_api(self.store, self.clock, method, path, query, body, run_id)

    def publish(self) -> dict[str, Any]:
        with self.lock:
            assert os.environ["LIVE_ENABLED"] == "false"
            run = manual.current(self.store, self.clock, OWNER_SUB)
            shared_run.move(run, minute(run.day, 7))
            run = manual.current(self.store, self.clock, OWNER_SUB)
            return Desk(*shared_run.session(run)).publish()


class Harness(_BaseOfflineHarness):
    """Synthetic pre-rewritten display scenario (`ID_TARGET` with `previous` + `ID_OTHER`)."""

    def _seed(self, run, scoped, sim_clock, permit) -> None:
        desk = Desk(scoped, sim_clock, permit)
        day = run.day

        target_pub_dt = sim_clock.now() - timedelta(hours=2)
        other_pub_dt = sim_clock.now() - timedelta(hours=26)
        self.target_pub_date = target_pub_dt.astimezone(JST).date().isoformat()
        self.other_pub_date = other_pub_dt.astimezone(JST).date().isoformat()
        self.expected = _independent_expectations(self.target_pub_date, self.other_pub_date)

        # Seed ID_TARGET: enqueue v1 (unpublished), reject -> simulate rewrite -> READY v2
        target_lead = SimpleNamespace(
            title=TARGET_SOURCE["original_title"],
            source=SimpleNamespace(source_id="arxiv"),
            announcement=SimpleNamespace(issuer=TARGET_SOURCE["issuer"]),
            published_at=millis(target_pub_dt),
            facts=list(TARGET_SOURCE["facts"]),
            url=TARGET_SOURCE["url"],
            version=TARGET_SOURCE["version"],
            description_hash="a" * 64,
        )
        target_v1_record = dict(
            status="DRAFT",
            event_id=ID_TARGET,
            article=deepcopy(TARGET_V1_ARTICLE),
            selection=dict(
                primary=5,
                related=[4],
                topic="K05",
                relation=TARGET_RELATION,
                strength="強",
                reason="架空選定理由（主対象）",
                deadline=None,
            ),
            proof=dict(
                reference="authored",
                claims=[
                    dict(
                        field="explanation",
                        kind="fact",
                        text="評価集合は質問120件で構成され、3種類の除外規則を比較した。",
                        verdict="一致",
                        reason="架空照合で確認済み",
                        evidence=[0],
                        premise_ids=[],
                    )
                ],
            ),
            question=deepcopy(TARGET_V2_QUESTION),
        )
        assert desk.enqueue(
            day,
            SimpleNamespace(event_id=ID_TARGET, lead=target_lead),
            target_v1_record,
            source_ids=["arxiv"],
        )
        # Move v1 (never approved, never published) to REJECTED (version 1 -> 2), then rewrite to READY v2 (version 2 -> 3, edition 2).
        desk.decide(ID_TARGET, 1, "reject", "改稿前の差し戻し")
        row = scoped.get("NEWS", ID_TARGET)
        row["previous"] = dict(TARGET_V1_ARTICLE)
        quality.record(
            row,
            sim_clock.now(),
            "ai_rewrite",
            None,
            fields=sorted(TARGET_V2_ARTICLE.keys()),
        )
        row["item"].update(deepcopy(TARGET_V2_ARTICLE))
        row["state"] = "READY"
        row["proof_binding"] = proof_binding(row)
        scoped.commit(row)

        # Seed ID_OTHER: unpublished standalone article (no question, version=1, edition=1)
        other_lead = SimpleNamespace(
            title=OTHER_SOURCE["original_title"],
            source=SimpleNamespace(source_id="arxiv"),
            announcement=SimpleNamespace(issuer=OTHER_SOURCE["issuer"]),
            published_at=millis(other_pub_dt),
            facts=list(OTHER_SOURCE["facts"]),
            url=OTHER_SOURCE["url"],
            version=OTHER_SOURCE["version"],
            description_hash="b" * 64,
        )
        other_record = dict(
            status="DRAFT",
            event_id=ID_OTHER,
            article=deepcopy(
                OTHER_ARTICLE if run.marker["run_id"] == RUN_A else NEXT_RUN_OTHER_ARTICLE
            ),
            selection=dict(
                primary=8,
                related=[],
                topic="K08",
                relation=OTHER_RELATION,
                strength="中",
                reason="架空選定理由（対照別稿）",
                deadline=None,
            ),
            proof=dict(
                reference="authored",
                claims=[
                    dict(
                        field="explanation",
                        kind="fact",
                        text="週次の分布確認で異常検知と差し戻し率を記録した。",
                        verdict="一致",
                        reason="架空照合で確認済み",
                        evidence=[0],
                        premise_ids=[],
                    )
                ],
            ),
            question=None,
        )
        assert desk.enqueue(
            day,
            SimpleNamespace(event_id=ID_OTHER, lead=other_lead),
            other_record,
            source_ids=["arxiv"],
        )


def _build_deterministic_check_reply(route, payload: bytes) -> WireReply:
    """Build a valid OpenAI WireReply verifying edited v2 sentences without calling any API."""
    assert route.provider == "openai", f"unexpected provider for check: {route}"
    req_obj = json.loads(payload.decode("utf-8"))
    user_data = json.loads(req_obj["input"][1]["content"])
    sentences = user_data["sentences"]
    assert all(field != "discussion" for _, field, _ in sentences), "discussion sent for recheck"
    joined = "\n".join(text for _, _, text in sentences)
    assert REAPP_V2_MARKER in joined, "recheck payload did not contain edited v2 content"
    assert REAPP_V1_MARKER not in joined, "recheck payload leaked v1 content"
    fact_tags = [tag for tag, _ in user_data["source_data"]["facts"]]
    summary_tags = [tag for tag, field, _ in sentences if field == "summary"]
    assert fact_tags and summary_tags, "recheck requires source facts and a summary"
    claims_out = []
    for i, (tag, field, _) in enumerate(sentences, 1):
        assert tag == f"A{i:02}", f"unexpected sentence tag: {tag}"
        fact = field in ("title", "summary", "detail")
        verdict = dict(
            kind="fact" if fact else "inference",
            evidence=fact_tags if fact else summary_tags,
            verdict="一致" if fact else "妥当",
            reason="架空出典で確認済み" if fact else "要約の事実に基づく架空考察",
        )
        claims_out.append(dict(tag=tag, verdicts=[verdict]))
    reply_text = json.dumps(
        dict(reference=user_data["reference"], claims=claims_out), ensure_ascii=False
    )
    body = dict(
        object="response",
        status="completed",
        error=None,
        incomplete_details=None,
        model=route.model,
        output=[
            dict(
                type="message",
                role="assistant",
                status="completed",
                content=[dict(type="output_text", text=reply_text, annotations=[])],
            )
        ],
        usage=dict(
            input_tokens=100,
            output_tokens=100,
            total_tokens=200,
            input_tokens_details=dict(cached_tokens=0),
            output_tokens_details=dict(reasoning_tokens=0),
        ),
    )
    return WireReply(200, body)


class ReapprovalHarness(_BaseOfflineHarness):
    """Real post-approval manual edit -> RECHECK -> revision.recheck -> READY v2 -> re-approval."""

    def _seed(self, run, scoped, sim_clock, permit) -> None:
        desk = Desk(scoped, sim_clock, permit)
        day = run.day
        pub_dt = sim_clock.now() - timedelta(hours=2)
        self.pub_date = pub_dt.astimezone(JST).date().isoformat()
        self.expected = _reapproval_expectations(self.pub_date)
        lead = SimpleNamespace(
            title=REAPP_SOURCE["original_title"],
            source=SimpleNamespace(source_id=early.SOURCE_ID),
            announcement=SimpleNamespace(issuer=REAPP_SOURCE["issuer"]),
            published_at=millis(pub_dt),
            facts=list(REAPP_SOURCE["facts"]),
            url=REAPP_SOURCE["url"],
            version=REAPP_SOURCE["version"],
            description_hash=REAPP_DESC_HASH,
        )
        v1_record = dict(
            status="DRAFT",
            event_id=ID_REAPP,
            article=deepcopy(REAPP_V1_ARTICLE),
            selection=dict(
                primary=5,
                related=[4],
                topic="K05",
                relation=REAPP_RELATION,
                strength="強",
                reason="架空選定理由（承認後手動編集の再承認）",
                evidence=0,
                condition=0,
                deadline=None,
                deadline_evidence=None,
            ),
            proof=dict(
                reference="authored",
                claims=[
                    dict(
                        field="summary",
                        kind="fact",
                        text="質問80件の評価集合で2種類の再ランク規則を比較した。",
                        verdict="一致",
                        reason="架空照合で確認済み",
                        evidence=[0],
                        premise_ids=[],
                    )
                ],
            ),
            question=deepcopy(REAPP_QUESTION),
        )
        assert desk.enqueue(
            day,
            SimpleNamespace(event_id=ID_REAPP, lead=lead),
            v1_record,
            source_ids=["arxiv"],
        )

    def _assert_hidden_via_api(self, stage: str) -> None:
        st, news = self.api("GET", "/api/v1/news")
        assert st == 200 and news["items"] == [] and news["total"] == 0, (
            f"{stage}: expected empty reader news, got status={st} body={news}"
        )
        st, detail = self.api("GET", f"/api/v1/news/{ID_REAPP}")
        assert st == 404 and detail["code"] == "UNAVAILABLE", (
            f"{stage}: expected 404 UNAVAILABLE for {ID_REAPP}, got status={st} body={detail}"
        )

    def _desk_article(self) -> dict[str, Any]:
        st, desk = self.api("GET", "/api/admin/desk")
        assert st == 200, f"desk status={st} body={desk}"
        assert desk["settings_snapshot"] == SETTINGS
        by_id = {a["id"]: a for a in desk["articles"]}
        assert set(by_id) == {ID_REAPP}, f"unexpected articles: {set(by_id)}"
        assert "edition" in by_id[ID_REAPP], "missing edition on ID_REAPP"
        return by_id[ID_REAPP]

    def approve_v1(self) -> dict[str, Any]:
        initial = self._desk_article()
        assert (initial["state"], initial["version"], initial["edition"]) == ("READY", 1, 1)
        assert initial["with_question"] is False
        st, resp = self.api(
            "POST",
            "/api/admin/decision",
            body=dict(
                id=ID_REAPP,
                version=1,
                action="approve_both",
                reason="初回承認（未掲載）",
                confirmed=True,
                confirmed_article_format="legacy",
            ),
        )
        assert st == 200, f"approve_v1 failed: status={st} body={resp}"
        approved = self._desk_article()
        assert (approved["state"], approved["version"], approved["edition"]) == ("APPROVED", 2, 1)
        assert approved["with_question"] is True
        self._assert_hidden_via_api("reapp_after_v1_approve")
        return approved

    def manual_edit_v2(self) -> dict[str, Any]:
        st, resp = self.api(
            "POST",
            "/api/admin/edit",
            body=dict(
                id=ID_REAPP,
                version=2,
                kind="article",
                changes=deepcopy(REAPP_V2_ARTICLE),
                reason="承認後の手動改稿",
            ),
        )
        assert st == 200, f"manual_edit_v2 failed: status={st} body={resp}"
        edited = self._desk_article()
        assert (edited["state"], edited["version"], edited["edition"]) == ("RECHECK", 3, 2)
        assert edited["with_question"] is False
        assert "previous" not in edited
        actions = [(h["action"], h.get("edition")) for h in edited.get("history", [])]
        assert actions == [("approve_both", 1), ("edit_article", 1)], (
            f"unexpected edit history: {actions}"
        )
        self._assert_hidden_via_api("reapp_after_manual_edit_recheck")
        return edited

    def run_real_recheck(self) -> dict[str, Any]:
        check_calls: list[str] = []

        def send_check(route, payload: bytes) -> WireReply:
            check_calls.append(route.model)
            return _build_deterministic_check_reply(route, payload)

        with self.lock:
            assert os.environ["LIVE_ENABLED"] == "false"
            assert runtime.live() is False
            run = manual.current(self.store, self.clock, OWNER_SUB)
            scoped, sim_clock, permit = shared_run.session(run)
            desk = Desk(scoped, sim_clock, permit)
            inputs = shared_io.Inputs(
                as_of=sim_clock.now(),
                until=self.clock.now() + timedelta(hours=1),
                send=send_check,
                send_until=self.clock.now() + timedelta(hours=1),
            )
            with shared_io.isolated(scoped, sim_clock, inputs):
                result = revision.recheck(desk, run.day)
        assert result == {"state": "READY"}, f"revision.recheck returned {result}"
        assert len(check_calls) == 1, f"expected 1 check call, got {check_calls}"
        ready = self._desk_article()
        assert (ready["state"], ready["version"], ready["edition"]) == ("READY", 4, 2)
        assert ready["with_question"] is False
        assert "previous" not in ready
        assert ready["flags"] == [], f"unexpected review flags on v2: {ready['flags']}"
        assert ready["title"] == REAPP_V2_ARTICLE["title"]
        actions = [(h["action"], h.get("edition")) for h in ready.get("history", [])]
        assert actions == [("approve_both", 1), ("edit_article", 1)], (
            f"unexpected recheck history: {actions}"
        )
        self._assert_hidden_via_api("reapp_after_real_recheck_ready")
        return ready


# ---------------------------------------------------------------------------
# 5. Step 1: Pre-flight real Desk / DailyShelf / Reader smoke check
# ---------------------------------------------------------------------------


def verify_preflight_smoke() -> None:
    """Confirm real Desk -> DailyShelf -> Reader path for both articles before browser checks."""
    h = Harness()
    try:
        st, desk = h.api("GET", "/api/admin/desk")
        assert st == 200, f"preflight desk status={st} body={desk}"
        assert desk["settings_snapshot"] == SETTINGS
        by_id = {a["id"]: a for a in desk["articles"]}
        assert set(by_id) == {ID_TARGET, ID_OTHER}, f"unexpected articles: {set(by_id)}"
        for aid in (ID_TARGET, ID_OTHER):
            if "edition" not in by_id[aid]:
                raise ConsistencyMismatch(
                    "preflight.admin", "edition", f"missing edition for {aid}"
                )
        assert (by_id[ID_TARGET]["version"], by_id[ID_TARGET]["edition"]) == (3, 2)
        assert (by_id[ID_OTHER]["version"], by_id[ID_OTHER]["edition"]) == (1, 1)
        assert by_id[ID_TARGET]["version"] != by_id[ID_TARGET]["edition"]
        assert by_id[ID_TARGET]["flags"] == []
        assert by_id[ID_OTHER]["flags"] == []

        # Confirm Desk + DailyShelf + Reader directly agree pre-approval.
        run = manual.current(h.store, h.clock, OWNER_SUB)
        direct_desk = Desk(*shared_run.session(run))
        direct_reader = Reader(DailyShelf(direct_desk), h.clock, lambda: Role.READER)
        assert direct_reader.news()["items"] == []
        for aid in (ID_TARGET, ID_OTHER):
            try:
                direct_reader.detail(aid)
            except ApiError as exc:
                assert exc.status == 404 and exc.code == "UNAVAILABLE"
            else:
                raise AssertionError(f"preflight: unapproved {aid} visible via DailyShelf/Reader")

        # Approve both via real api.dispatch and confirm version bump + edition retention.
        st, _ = h.api(
            "POST",
            "/api/admin/decision",
            body=dict(
                id=ID_TARGET,
                version=3,
                action="approve_both",
                reason="疎通承認",
                confirmed=True,
                confirmed_article_format="legacy",
            ),
        )
        assert st == 200, f"legacy approve_both preflight status={st}"
        st, _ = h.api(
            "POST",
            "/api/admin/decision",
            body=dict(
                id=ID_OTHER,
                version=1,
                action="approve",
                reason="疎通承認",
                confirmed=True,
                confirmed_article_format="legacy",
            ),
        )
        assert st == 200

        st, desk_after = h.api("GET", "/api/admin/desk")
        assert st == 200
        by_id_after = {a["id"]: a for a in desk_after["articles"]}
        assert (by_id_after[ID_TARGET]["version"], by_id_after[ID_TARGET]["edition"]) == (4, 2)
        assert (by_id_after[ID_OTHER]["version"], by_id_after[ID_OTHER]["edition"]) == (2, 1)

        # Approved but not yet published: still hidden from list and direct detail.
        st, pre_news = h.api("GET", "/api/v1/news")
        assert st == 200 and pre_news["items"] == []
        for aid in (ID_TARGET, ID_OTHER):
            st, body = h.api("GET", f"/api/v1/news/{aid}")
            assert st == 404 and body["code"] == "UNAVAILABLE"

        # Real Desk.publish()
        issue = h.publish()
        assert set(issue["ids"]) == {ID_TARGET, ID_OTHER}

        st, news = h.api("GET", "/api/v1/news")
        assert st == 200 and len(news["items"]) == 2

        st, det_t = h.api("GET", f"/api/v1/news/{ID_TARGET}")
        assert st == 200 and det_t["kind"] == "exercise"
        st, det_o = h.api("GET", f"/api/v1/news/{ID_OTHER}")
        assert st == 200 and det_o["kind"] == "article"

        # Verify Feedback works on real API
        qid = det_t["question"]["question_id"]
        st, fb = h.api(
            "POST",
            f"/api/v1/practice/{qid}/answers",
            body=dict(
                entry_id=ID_TARGET,
                entry_version=det_t["article"]["entry_version"],
                question_version=det_t["question"]["question_version"],
                operation_id=det_t["operation"]["operation_id"],
                choice=0,
                reason=0,
            ),
        )
        assert st == 200 and fb["entry_version"] == det_t["article"]["entry_version"]
    finally:
        h.close()


def verify_reapproval_preflight() -> None:
    """Confirm real approve_v1 -> POST /api/admin/edit -> revision.recheck -> approve_both -> publish."""
    h = ReapprovalHarness()
    try:
        h.approve_v1()
        h.manual_edit_v2()
        h.run_real_recheck()

        st, _ = h.api(
            "POST",
            "/api/admin/decision",
            body=dict(
                id=ID_REAPP,
                version=4,
                action="approve_both",
                reason="設問込み再承認",
                confirmed=True,
                confirmed_article_format="legacy",
            ),
        )
        assert st == 200
        reapproved = h._desk_article()
        assert (reapproved["state"], reapproved["version"], reapproved["edition"]) == (
            "APPROVED",
            5,
            2,
        )
        assert reapproved["with_question"] is True
        post_actions = [(e["action"], e.get("edition")) for e in reapproved.get("history", [])]
        assert post_actions == [("approve_both", 1), ("edit_article", 1), ("approve_both", 2)], (
            f"unexpected post-reapproval history: {post_actions}"
        )
        h._assert_hidden_via_api("reapp_preflight_post_reapproval_pre_publish")

        issue = h.publish()
        assert issue["ids"] == [ID_REAPP], f"unexpected reapp preflight issue: {issue}"

        st, news = h.api("GET", "/api/v1/news")
        assert st == 200 and [c["entry_id"] for c in news["items"]] == [ID_REAPP]
        st, det = h.api("GET", f"/api/v1/news/{ID_REAPP}")
        assert st == 200 and det["kind"] == "exercise"
        assert isinstance(det.get("question"), dict) and det["question"].get("question_id")
        qid = det["question"]["question_id"]
        st, fb = h.api(
            "POST",
            f"/api/v1/practice/{qid}/answers",
            body=dict(
                entry_id=ID_REAPP,
                entry_version=det["article"]["entry_version"],
                question_version=det["question"]["question_version"],
                operation_id=det["operation"]["operation_id"],
                choice=0,
                reason=0,
            ),
        )
        assert st == 200 and fb["entry_version"] == det["article"]["entry_version"]
    finally:
        h.close()


# ---------------------------------------------------------------------------
# 6. Offline loopback route handler (web/out static + loopback OAuth + real api.dispatch)
# ---------------------------------------------------------------------------

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".png": "image/png",
    ".txt": "text/plain; charset=utf-8",
}


def _make_route_handler(
    out: Path,
    harness: Harness,
    api_log: list[dict[str, Any]],
    browser_net_violations: list[str],
    origin: str,
):
    def handle_route(route) -> None:
        req = route.request
        u = urlsplit(req.url)
        if not req.url.startswith(origin + "/"):
            browser_net_violations.append(f"{req.method} {req.url}")
            route.abort("blockedbyclient")
            return
        method = req.method
        if u.path == "/owner.json" and method == "GET":
            route.fulfill(
                status=200,
                headers={"Cache-Control": "no-store"},
                json=dict(login=origin + "/auth", client=CLIENT_ID),
            )
            return
        if u.path == "/auth/oauth2/authorize" and method == "GET":
            q = parse_qs(u.query)
            back = origin + "/?" + urlencode(dict(state=q["state"][0], code="synthetic-code"))
            route.fulfill(
                status=200,
                content_type="text/html; charset=utf-8",
                headers={"Cache-Control": "no-store"},
                body=f'<!doctype html><a href="{back}">Confirm</a>',
            )
            return
        if u.path == "/auth/oauth2/token" and method == "POST":
            route.fulfill(
                status=200,
                headers={"Cache-Control": "no-store"},
                json=dict(token_type="Bearer", access_token="synthetic-token", expires_in=900),
            )
            return
        if u.path.startswith("/api/"):
            body = json.loads(req.post_data) if method == "POST" and req.post_data else None
            # Pass on exactly the run the screen named, so that the real API judges it.
            run_id = req.headers.get("x-manual-run")
            status, data = harness.send(method, u.path, u.query, body, run_id)
            entry: dict[str, Any] = dict(
                method=method, path=u.path, query=u.query, run=run_id, status=status, data=data
            )
            if method == "POST":
                entry["body"] = body
            api_log.append(entry)
            route.fulfill(
                status=status,
                content_type="application/json; charset=utf-8",
                headers={"Cache-Control": "no-store"},
                body=json.dumps(data, ensure_ascii=False),
            )
            return
        rel = "index.html" if u.path == "/" else u.path.lstrip("/")
        target = (out / rel).resolve()
        if method == "GET" and target.is_relative_to(out) and target.is_file():
            route.fulfill(
                status=200,
                content_type=_CONTENT_TYPES.get(target.suffix, "application/octet-stream"),
                body=target.read_bytes(),
            )
            return
        route.fulfill(status=404, body="Not Found")

    return handle_route


# ---------------------------------------------------------------------------
# 7. DOM extraction helpers
# ---------------------------------------------------------------------------


def _extract_admin_history(row, screen: str) -> list[tuple[int, str]]:
    """Extract structured `(edition, action_label)` pairs from Admin history `<details>`."""
    hist_summary = row.locator("summary", has_text="判断の履歴")
    if hist_summary.count() != 1:
        raise ConsistencyMismatch(
            screen, "history", f"expected 1 history summary, got {hist_summary.count()}"
        )
    hist_details = hist_summary.locator("xpath=..")
    if hist_details.get_attribute("open") is None:
        hist_summary.click()
    raw_labels = hist_details.evaluate(
        "el => Array.from(el.querySelectorAll('div > div > b')).map(b => b.textContent ?? '')"
    )
    if not raw_labels:
        raise ConsistencyMismatch(screen, "history", "no history entries rendered")
    entries: list[tuple[int, str]] = []
    for raw in raw_labels:
        norm = _norm_ws(raw)
        m = re.fullmatch(r"v(\d+)\s+(.+)", norm)
        if not m:
            raise ConsistencyMismatch(screen, "history", f"malformed history entry: {norm!r}")
        entries.append((int(m.group(1)), m.group(2)))
    return entries


def _extract_admin_sources(right, screen: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Extract ALL primary source links and ALL evidence links from Admin right section."""
    src_data = right.evaluate(
        """el => ({
            issuer: el.querySelector(':scope > strong')?.textContent ?? '',
            spans: Array.from(el.querySelectorAll(':scope > span')).map(s => s.textContent ?? ''),
            primary_links: Array.from(el.querySelectorAll(':scope > a')).map(a => a.getAttribute('href') ?? ''),
            evidence_links: Array.from(el.querySelectorAll('dl a')).map(a => ({
                issuer: a.textContent ?? '',
                url: a.getAttribute('href') ?? '',
            })),
        })"""
    )
    if len(src_data["spans"]) < 2:
        raise ConsistencyMismatch(screen, "sources", f"missing source metadata spans: {src_data!r}")
    if not src_data["primary_links"]:
        raise ConsistencyMismatch(screen, "sources", "no primary source link found")
    issuer = _norm_ws(src_data["issuer"])
    kind_label = _norm_source_kind_block(screen, src_data["spans"][0])
    published = _strip_suffix(screen, "sources.published", src_data["spans"][1], " 公開")
    sources = [
        dict(issuer=issuer, kind_label=kind_label, published=published, url=href)
        for href in src_data["primary_links"]
    ]
    evidence_sources = [
        dict(issuer=_norm_ws(ev["issuer"]), url=ev["url"]) for ev in src_data["evidence_links"]
    ]
    return sources, evidence_sources


def _extract_admin_target(
    page, row, *, expect_previous: bool = True, screen: str = "admin.target"
) -> dict[str, Any]:
    row.locator("summary").first.click()
    byline_text = _norm_ws(row.locator("summary").first.inner_text())
    left = row.locator("div > section").nth(0)
    right = row.locator("div > section").nth(1)

    # Copy block headings -> paragraph text
    copy_pairs = left.evaluate(
        """el => {
            const copy = Array.from(el.querySelectorAll('div')).find(d =>
                d.querySelector('h3')?.textContent?.trim() === '要約'
            );
            if (!copy) return null;
            const out = {};
            let key = null;
            for (const child of copy.children) {
                if (child.tagName === 'H3') key = child.textContent.trim();
                else if (child.tagName === 'P' && key) { out[key] = child.textContent; key = null; }
            }
            return out;
        }"""
    )
    assert copy_pairs is not None, f"{screen}: copy section not found"

    # Question <details>
    q_details = left.locator("details").first
    q_details.locator("summary").click()
    q_data = q_details.evaluate(
        """el => {
            const kids = Array.from(el.children);
            const situation = kids.find(c => c.tagName === 'P')?.textContent ?? '';
            const h4s = kids.filter(c => c.tagName === 'H4');
            const ols = kids.filter(c => c.tagName === 'OL');
            const choices = Array.from(ols[0]?.querySelectorAll('li') ?? []).map(li => {
                const parts = li.innerText.split(/\\n/).map(s => s.trim()).filter(Boolean);
                return { choice: parts[0] ?? '', condition: parts.slice(1).join(' ') };
            });
            const reasons = Array.from(ols[1]?.querySelectorAll('li') ?? []).map(li => li.innerText.trim());
            const ps = kids.filter(c => c.tagName === 'P');
            const rationale = ps[ps.length - 1]?.textContent ?? '';
            return {
                situation,
                choice_heading: h4s[0]?.textContent?.trim() ?? '',
                reason_heading: h4s[1]?.textContent?.trim() ?? '',
                choices,
                reasons,
                rationale,
            };
        }"""
    )
    m_c = re.fullmatch(r"判断（正解 ([123])）", q_data["choice_heading"])
    m_r = re.fullmatch(r"理由（正解 ([123])）", q_data["reason_heading"])
    if not (m_c and m_r):
        raise ConsistencyMismatch(
            screen, "question.headings", f"unexpected question headings: {q_data!r}"
        )
    correct_choice = q_data["choices"][int(m_c.group(1)) - 1]["choice"]
    correct_reason = q_data["reasons"][int(m_r.group(1)) - 1]
    choices = [_norm_ws(item["choice"]) for item in q_data["choices"]]
    reasons = [_norm_ws(r) for r in q_data["reasons"]]
    choices_to_conditions = {
        _norm_ws(item["choice"]): _norm_ws(item["condition"]) for item in q_data["choices"]
    }

    # All primary sources & evidence links
    sources, evidence_sources = _extract_admin_sources(right, screen)

    # Previous diff (present only for simulated ai_rewrite / auto_repair, absent for manual edit)
    prev_summary = row.locator("summary", has_text="改稿前の原稿と比較")
    if expect_previous:
        prev_summary.click()
        prev_text: str | None = _norm_ws(prev_summary.locator("xpath=..").inner_text())
    else:
        expect(prev_summary).to_have_count(0)
        prev_text = None
    history_entries = _extract_admin_history(row, screen)

    return dict(
        byline=byline_text,
        title=_norm_ws(row.locator("summary strong").first.inner_text()),
        summary=_norm_ws(copy_pairs.get("要約", "")),
        detail=_norm_ws(copy_pairs.get("詳しい内容", "")),
        example=_norm_ws(copy_pairs.get("活用のイメージ架空の例", "")),
        significance=_norm_ws(copy_pairs.get("注目する理由と注意点", "")),
        explanation=_norm_ws(copy_pairs.get("解説", "")),
        discussion=_norm_ws(copy_pairs.get("議論の問い", "")),
        focus=_norm_ws(copy_pairs.get("着眼点", "")),
        situation=_norm_ws(q_data["situation"]),
        choices=choices,
        reasons=reasons,
        choices_to_conditions=choices_to_conditions,
        correct_choice=_norm_ws(correct_choice),
        correct_reason=_norm_ws(correct_reason),
        rationale=_norm_ws(q_data["rationale"]),
        sources=sources,
        evidence_sources=evidence_sources,
        previous_text=prev_text,
        history=history_entries,
    )


def _extract_admin_other(row) -> dict[str, Any]:
    row.locator("summary").first.click()
    byline_text = _norm_ws(row.locator("summary").first.inner_text())
    left = row.locator("div > section").nth(0)
    right = row.locator("div > section").nth(1)
    copy_pairs = left.evaluate(
        """el => {
            const copy = Array.from(el.querySelectorAll('div')).find(d =>
                d.querySelector('h3')?.textContent?.trim() === '要約'
            );
            if (!copy) return null;
            const out = {};
            let key = null;
            for (const child of copy.children) {
                if (child.tagName === 'H3') key = child.textContent.trim();
                else if (child.tagName === 'P' && key) { out[key] = child.textContent; key = null; }
            }
            return out;
        }"""
    )
    assert copy_pairs is not None, "admin other copy section not found"
    sources, evidence_sources = _extract_admin_sources(right, "admin.other")
    return dict(
        byline=byline_text,
        title=_norm_ws(row.locator("summary strong").first.inner_text()),
        summary=_norm_ws(copy_pairs.get("要約", "")),
        explanation=_norm_ws(copy_pairs.get("解説", "")),
        discussion=_norm_ws(copy_pairs.get("議論の問い", "")),
        focus=_norm_ws(copy_pairs.get("着眼点", "")),
        has_question_details=left.locator("details").count() > 0,
        sources=sources,
        evidence_sources=evidence_sources,
    )


def _extract_reader_list_cards(page) -> dict[str, dict[str, str]]:
    """Extract Reader list cards keyed by article ID (`a[id='link-<id>']`)."""
    raw_cards = page.locator(".story-card").evaluate_all(
        """cards => cards.map(card => {
            const link = card.querySelector('h2 a[id^="link-"]');
            const summaryEl = card.querySelector('.card-copy > p');
            const sourceEl = card.querySelector('.card-source');
            return {
                link_id: link?.getAttribute('id') ?? '',
                title: link?.textContent ?? '',
                summary: summaryEl?.textContent ?? '',
                source: sourceEl?.textContent ?? '',
            };
        })"""
    )
    cards: dict[str, dict[str, str]] = {}
    for entry in raw_cards:
        link_id = entry["link_id"]
        if not link_id.startswith("link-") or len(link_id) <= 5:
            raise ConsistencyMismatch("reader.list", "entry_id", f"missing link id: {entry!r}")
        entry_id = link_id.removeprefix("link-")
        if entry_id in cards:
            raise ConsistencyMismatch("reader.list", "entry_id", f"duplicate card id: {entry_id}")
        cards[entry_id] = dict(
            title=_norm_ws(entry["title"]),
            summary=_norm_ws(entry["summary"]),
            source=_strip_prefix("reader.list", "source", entry["source"], "出典"),
        )
    return cards


def _extract_reader_sources(page, screen: str) -> list[dict[str, str]]:
    """Extract ALL rendered sources from Reader footer list."""
    raw_items = page.locator("footer.source ul li").evaluate_all(
        """els => els.map(el => ({
            issuer: el.querySelector('div strong')?.textContent ?? '',
            divText: el.querySelector('div')?.textContent ?? '',
            timeText: el.querySelector('div time')?.textContent ?? '',
            url: el.querySelector('a')?.getAttribute('href') ?? '',
        }))"""
    )
    if not raw_items:
        raise ConsistencyMismatch(screen, "sources", "no sources rendered in footer.source")
    sources: list[dict[str, str]] = []
    for raw in raw_items:
        div_norm = _norm_ws(raw["divText"])
        m = re.search(r"（([^）]+)）", div_norm)
        if not m:
            raise ConsistencyMismatch(screen, "sources.kind", f"missing kind label in {div_norm!r}")
        sources.append(
            dict(
                issuer=_norm_ws(raw["issuer"]),
                kind_label=m.group(1).strip(),
                published=_strip_suffix(screen, "sources.published", raw["timeText"], " 公開"),
                url=raw["url"],
            )
        )
    return sources


def _capture_dom_views(page) -> dict[str, Any]:
    """Capture visible text, hidden textContent, and outerHTML of `<main>` (full and sans `.next-story`)."""
    main = page.locator("main")
    stripped = main.evaluate(
        """el => {
            const clone = el.cloneNode(true);
            const links = Array.from(clone.querySelectorAll('a.next-story'));
            const hrefs = links.map(a => a.getAttribute('href') ?? '');
            for (const a of links) a.remove();
            return {
                text_content: clone.textContent ?? '',
                outer_html: clone.outerHTML,
                next_story_hrefs: hrefs,
            };
        }"""
    )
    return dict(
        inner_text=main.inner_text(),
        text_content=main.evaluate("el => el.textContent ?? ''"),
        outer_html=main.evaluate("el => el.outerHTML"),
        body_text_content=stripped["text_content"],
        body_outer_html=stripped["outer_html"],
        next_story_hrefs=stripped["next_story_hrefs"],
    )


def _find_option(
    opts: list[dict[str, Any]], expected_text: str, screen: str, field: str
) -> dict[str, Any]:
    for opt in opts:
        if _norm_ws(opt["text"]) == expected_text:
            return opt
    raise ConsistencyMismatch(
        screen, field, f"option {expected_text!r} not found in {[o['text'] for o in opts]!r}"
    )


def _read_option_map(page, group_name: str) -> list[dict[str, Any]]:
    group = page.get_by_role("radiogroup", name=group_name)
    return group.evaluate(
        """el => Array.from(el.querySelectorAll('[role="radio"]')).map((btn, idx) => ({
            idx,
            label: btn.querySelector('.letter')?.textContent?.trim() ?? '',
            text: btn.querySelectorAll('span')[1]?.textContent?.trim() ?? '',
        }))"""
    )


def _extract_reader_target_exercise(
    page, exp: dict[str, Any], *, screen: str = "reader.target"
) -> dict[str, Any]:
    title = _norm_ws(page.locator("#article-title").inner_text())
    summary = _norm_ws(page.locator(".abstract").inner_text())
    story_sections = page.locator(".story-body section").evaluate_all(
        """els => els.map(s => ({
            heading: s.querySelector('h2')?.textContent?.trim() ?? '',
            text: s.querySelector('p')?.textContent ?? '',
        }))"""
    )
    sec_map = {s["heading"]: _norm_ws(s["text"]) for s in story_sections}
    sources = _extract_reader_sources(page, screen)

    # Pre-answer DOM isolation check (before expanding quiz and after expanding quiz).
    pre_outcome_collapsed = page.locator(".outcome").count()
    pre_notes_collapsed = page.locator(".notes").count()
    pre_dom_collapsed = _capture_dom_views(page)
    page.locator(".practice > summary").click()
    expect(page.locator(".quiz")).to_be_visible()
    pre_outcome_expanded = page.locator(".outcome").count()
    pre_notes_expanded = page.locator(".notes").count()
    pre_dom_expanded = _capture_dom_views(page)
    pre_storage = page.evaluate(
        "JSON.stringify([{...localStorage}, {...sessionStorage}, history.state, document.cookie])"
    )

    situation = _norm_ws(page.locator(".quiz p.situation").inner_text())
    choice_opts = _read_option_map(page, "どの案を選びますか？")
    reason_opts = _read_option_map(page, "その理由は何ですか？")
    choices = [_norm_ws(o["text"]) for o in choice_opts]
    reasons = [_norm_ws(o["text"]) for o in reason_opts]
    letter_to_choice = {o["label"]: _norm_ws(o["text"]) for o in choice_opts}

    # Select CORRECT answer by text (completely independent of A/B/C and 1/2/3 shuffle order).
    c_target = _find_option(choice_opts, exp["correct_choice"], screen, "correct_choice")
    r_target = _find_option(reason_opts, exp["correct_reason"], screen, "correct_reason")
    page.get_by_role("radiogroup", name="どの案を選びますか？").get_by_role("radio").nth(
        c_target["idx"]
    ).click()
    page.get_by_role("radiogroup", name="その理由は何ですか？").get_by_role("radio").nth(
        r_target["idx"]
    ).click()
    with page.expect_response(
        lambda res: "/api/v1/practice/" in res.url and res.url.endswith("/answers")
    ) as ans_resp_info:
        page.get_by_role("button", name="採点して解説を読む").click()
    correct_feedback = ans_resp_info.value.json()
    assert ans_resp_info.value.status == 200

    expect(page.locator(".notes")).to_be_visible()
    expect(page.locator(".outcome")).to_be_visible()
    outcome_heading = _norm_ws(page.locator(".outcome h2").inner_text())
    rationale = _norm_ws(
        page.locator(".outcome h3", has_text="判断の根拠")
        .locator("xpath=following-sibling::p[1]")
        .inner_text()
    )
    cond_summary = page.locator(".outcome details summary", has_text="各案が有効になる条件")
    cond_summary.click()
    cond_rows = cond_summary.locator("xpath=..").evaluate(
        """el => Array.from(el.querySelectorAll('p')).map(p => ({
            letter: p.querySelector('b')?.textContent?.trim() ?? '',
            full: p.innerText,
        }))"""
    )
    choices_to_conditions: dict[str, str] = {}
    for row in cond_rows:
        letter = row["letter"]
        if letter not in letter_to_choice:
            raise ConsistencyMismatch(screen, "choices_to_conditions", f"unknown letter {letter!r}")
        cond_text = _strip_prefix(screen, "choices_to_conditions", row["full"], letter)
        choices_to_conditions[letter_to_choice[letter]] = cond_text

    # Notes section: relation + explanation, discussion, collapsed -> expanded focus.
    notes_exp_full = _norm_ws(page.locator(".notes > p").nth(0).inner_text())
    notes_rel = _norm_ws(page.locator(".notes > p").nth(0).locator("strong").inner_text())
    notes_explanation = _strip_prefix(screen, "explanation", notes_exp_full, notes_rel)
    notes_discussion = _norm_ws(page.locator(".notes > p").nth(1).inner_text())
    notes_focus_summary = page.locator(".notes details summary", has_text="着眼点を見る")
    notes_focus_summary.click()
    notes_focus_p = page.locator(".notes details p")
    expect(notes_focus_p).to_be_visible()
    notes_focus = _norm_ws(notes_focus_p.inner_text())
    post_dom_correct = _capture_dom_views(page)

    # Retry with WRONG answer by text to verify grading + displayed 正答 independently of order.
    page.get_by_role("button", name="もう一度解く").click()
    choice_opts_2 = _read_option_map(page, "どの案を選びますか？")
    reason_opts_2 = _read_option_map(page, "その理由は何ですか？")
    c_wrong = _find_option(choice_opts_2, exp["wrong_choice"], screen, "wrong_choice")
    r_wrong = _find_option(reason_opts_2, exp["wrong_reason"], screen, "wrong_reason")
    page.get_by_role("radiogroup", name="どの案を選びますか？").get_by_role("radio").nth(
        c_wrong["idx"]
    ).click()
    page.get_by_role("radiogroup", name="その理由は何ですか？").get_by_role("radio").nth(
        r_wrong["idx"]
    ).click()
    with page.expect_response(
        lambda res: "/api/v1/practice/" in res.url and res.url.endswith("/answers")
    ) as wrong_resp_info:
        page.get_by_role("button", name="採点して解説を読む").click()
    wrong_feedback = wrong_resp_info.value.json()
    assert wrong_resp_info.value.status == 200
    expect(page.locator(".outcome h2")).to_have_text("解答と比べてみましょう")
    wrong_choice_ans = _strip_choice_label(
        screen,
        "wrong_retry.correct_choice",
        _strip_prefix(
            screen,
            "wrong_retry.correct_choice",
            page.locator(".outcome .wrong").nth(0).locator("p").nth(1).inner_text(),
            "正答",
        ),
        "ABC",
    )
    wrong_reason_ans = _strip_choice_label(
        screen,
        "wrong_retry.correct_reason",
        _strip_prefix(
            screen,
            "wrong_retry.correct_reason",
            page.locator(".outcome .wrong").nth(1).locator("p").nth(1).inner_text(),
            "正答",
        ),
        "123",
    )
    post_dom_wrong = _capture_dom_views(page)

    return dict(
        title=title,
        summary=summary,
        detail=sec_map.get("詳しい内容", ""),
        example=sec_map.get("活用のイメージ架空の例", ""),
        significance=sec_map.get("注目する理由と注意点", ""),
        sources=sources,
        pre_outcome_count=pre_outcome_collapsed + pre_outcome_expanded,
        pre_notes_count=pre_notes_collapsed + pre_notes_expanded,
        pre_dom_collapsed=pre_dom_collapsed,
        pre_dom_expanded=pre_dom_expanded,
        pre_storage=pre_storage,
        post_dom_correct=post_dom_correct,
        post_dom_wrong=post_dom_wrong,
        situation=situation,
        choices=choices,
        reasons=reasons,
        outcome_heading=outcome_heading,
        rationale=rationale,
        choices_to_conditions=choices_to_conditions,
        relation=notes_rel,
        explanation=notes_explanation,
        discussion=notes_discussion,
        focus=notes_focus,
        correct_feedback=correct_feedback,
        wrong_feedback=wrong_feedback,
        wrong_retry_correct_choice=wrong_choice_ans,
        wrong_retry_correct_reason=wrong_reason_ans,
    )


def _extract_reader_other_article(page) -> dict[str, Any]:
    title = _norm_ws(page.locator("#article-title").inner_text())
    summary = _norm_ws(page.locator(".abstract").inner_text())
    conn_p = page.locator(".connection > p")
    conn_rel = _norm_ws(conn_p.locator("strong").inner_text())
    conn_exp = _strip_prefix("reader.other", "explanation", conn_p.inner_text(), conn_rel)
    page.locator(".practice > summary").click()
    discussion = _norm_ws(page.locator(".reflection p.situation").inner_text())
    page.locator(".reflection details summary").click()
    focus_p = page.locator(".reflection details p")
    expect(focus_p).to_be_visible()
    focus = _norm_ws(focus_p.inner_text())
    sources = _extract_reader_sources(page, "reader.other")
    post_dom = _capture_dom_views(page)
    return dict(
        title=title,
        summary=summary,
        relation=conn_rel,
        explanation=conn_exp,
        discussion=discussion,
        focus=focus,
        sources=sources,
        post_dom=post_dom,
    )


# ---------------------------------------------------------------------------
# 8. Strict semantic comparator (raises ConsistencyMismatch(screen, field, ...))
# ---------------------------------------------------------------------------


def _assert_eq(screen: str, field: str, actual: Any, expected: Any) -> None:
    if actual != expected:
        raise ConsistencyMismatch(screen, field, f"expected {expected!r}, got {actual!r}")


def _assert_absent(screen: str, field: str, haystack: str, needle: str) -> None:
    if needle and needle in haystack:
        raise ConsistencyMismatch(screen, field, f"forbidden text leaked: {needle!r}")


def _assert_present(screen: str, field: str, haystack: str, needle: str) -> None:
    if needle not in haystack:
        raise ConsistencyMismatch(screen, field, f"expected marker missing: {needle!r}")


def _assert_pre_answer_exercise_api(
    screen: str, det_api: dict[str, Any], exp: dict[str, Any]
) -> None:
    """Enforce strict allowlists on pre-answer ExerciseDetail API JSON + value leak checks."""
    _assert_eq(
        screen,
        "detail_keys",
        set(det_api),
        {"kind", "article", "sources", "record_events", "question", "operation", "body"},
    )
    _assert_eq(
        screen,
        "question_keys",
        set(det_api["question"]),
        {"question_id", "question_version", "challenge"},
    )
    _assert_eq(
        screen,
        "challenge_keys",
        set(det_api["question"]["challenge"]),
        {"situation", "choices", "reasons"},
    )
    _assert_eq(
        screen,
        "operation_keys",
        set(det_api["operation"]),
        {"operation_id", "operation_expires_at"},
    )
    pre_api_dump = json.dumps(det_api, ensure_ascii=False)
    for leak_label, leak_value in [
        ("explanation", exp["explanation"]),
        ("focus", exp["focus"]),
        ("discussion", exp["discussion"]),
        ("rationale", exp["rationale"]),
        ("v1_marker", exp["v1_marker"]),
        ("other_marker", exp["other_marker"]),
        *[("condition", c) for c in exp["choices_to_conditions"].values()],
    ]:
        _assert_absent(screen, leak_label, pre_api_dump, leak_value)


def _assert_pre_answer_fetched(
    screen: str, api_log: list[dict[str, Any]], storage: str, exp: dict[str, Any]
) -> None:
    """Check every Reader response before the first answer, plus what the tab has stored.

    The operator's desk shows answers by design, so only the Reader API is in scope.
    """
    first_answer = next(
        i for i, e in enumerate(api_log) if e["path"].startswith("/api/v1/practice/")
    )
    seen = [e for e in api_log[:first_answer] if e["path"].startswith("/api/v1/")]
    kinds = {e["data"].get("kind") for e in seen}
    assert "exercise" in kinds and any(e["path"] == "/api/v1/news" for e in seen), (
        f"{screen}: list and exercise responses were not captured"
    )
    fetched = json.dumps([e["data"] for e in seen], ensure_ascii=False)
    for source, text in (("fetched", fetched), ("storage", storage)):
        for name in ("explanation", "focus", "discussion", "rationale"):
            _assert_absent(screen, f"{source}.{name}", text, exp[name])
        for condition in exp["choices_to_conditions"].values():
            _assert_absent(screen, f"{source}.condition", text, condition)
        for key in ("solution", "answer", "rationale", "conditions", "commentary", "correct"):
            _assert_absent(screen, f"{source}.key", text, f'"{key}"')


def _assert_pre_answer_dom(screen: str, rt: dict[str, Any], exp: dict[str, Any]) -> None:
    """Check visible inner_text, hidden textContent, and outerHTML before answering."""
    _assert_eq(screen, "outcome_count", rt["pre_outcome_count"], 0)
    _assert_eq(screen, "notes_count", rt["pre_notes_count"], 0)
    forbidden: list[tuple[str, str]] = [
        ("explanation", exp["explanation"]),
        ("focus", exp["focus"]),
        ("discussion", exp["discussion"]),
        ("rationale", exp["rationale"]),
        ("v1_marker", exp["v1_marker"]),
        *[("condition", c) for c in exp["choices_to_conditions"].values()],
        ("answer_indicator", "正答"),
        ("answer_indicator", "判断の根拠"),
        ("answer_indicator", "各案が有効になる条件"),
        ("answer_indicator", "判断も理由も正解です"),
        ("answer_indicator", "解答と比べてみましょう"),
        ("answer_attr", "data-answer"),
        ("answer_attr", "data-correct"),
    ]
    for dom_key in ("pre_dom_collapsed", "pre_dom_expanded"):
        views = rt[dom_key]
        for view_name in ("inner_text", "text_content", "outer_html"):
            haystack = views[view_name]
            for forbidden_name, forbidden_text in forbidden:
                _assert_absent(screen, forbidden_name, haystack, forbidden_text)
        # Allow legitimate `a.next-story` recommendation card title only; never allow
        # the other article's marker anywhere inside the article/quiz/footer DOM.
        for view_name in ("body_text_content", "body_outer_html"):
            _assert_absent(screen, "other_marker", views[view_name], exp["other_marker"])


def _assert_post_answer_clean(
    screen: str,
    dom_views: dict[str, Any],
    *,
    v1_marker: str,
    other_marker: str,
    allowed_next_href: str | None = None,
    feedback: dict[str, Any] | None = None,
) -> None:
    for view_name in ("inner_text", "text_content", "outer_html"):
        _assert_absent(screen, f"post_dom.{view_name}", dom_views[view_name], v1_marker)
    allowed_hrefs = {allowed_next_href} if allowed_next_href else set()
    for href in dom_views["next_story_hrefs"]:
        if href not in allowed_hrefs:
            raise ConsistencyMismatch(
                screen,
                "post_dom.next_story",
                f"unexpected next-story href {href!r}, allowed={sorted(allowed_hrefs)!r}",
            )
    for view_name in ("body_text_content", "body_outer_html"):
        _assert_absent(screen, f"post_dom.{view_name}", dom_views[view_name], other_marker)
    if feedback is not None:
        dump = json.dumps(feedback, ensure_ascii=False)
        for marker in (v1_marker, other_marker):
            _assert_absent(screen, "feedback_api", dump, marker)


def _assert_options_exact(
    screen: str, actual_choices: list[str], actual_reasons: list[str], exp: dict[str, Any]
) -> None:
    _assert_eq(screen, "choices.count", len(actual_choices), len(exp["choices"]))
    _assert_eq(screen, "choices", sorted(actual_choices), sorted(exp["choices"]))
    _assert_eq(screen, "reasons.count", len(actual_reasons), len(exp["reasons"]))
    _assert_eq(screen, "reasons", sorted(actual_reasons), sorted(exp["reasons"]))


def compare_snapshot(snap: dict[str, Any], expected: dict[str, Any]) -> None:
    t_exp = expected["target"]
    o_exp = expected["other"]

    # --- Admin Target ---
    at = snap["admin_target"]
    _assert_present("admin.target", "edition_label", at["byline"], f"原稿 v{t_exp['edition_v2']}")
    for field in (
        "title",
        "summary",
        "detail",
        "example",
        "significance",
        "explanation",
        "discussion",
        "focus",
        "situation",
        "correct_choice",
        "correct_reason",
        "rationale",
    ):
        _assert_eq("admin.target", field, at[field], t_exp[field])
        _assert_absent("admin.target", field, at[field], t_exp["v1_marker"])
        _assert_absent("admin.target", field, at[field], t_exp["other_marker"])
    _assert_options_exact("admin.target", at["choices"], at["reasons"], t_exp)
    _assert_eq(
        "admin.target",
        "choices_to_conditions",
        at["choices_to_conditions"],
        t_exp["choices_to_conditions"],
    )
    _assert_eq("admin.target", "sources", at["sources"], t_exp["sources"])
    _assert_eq(
        "admin.target", "evidence_sources", at["evidence_sources"], t_exp["evidence_sources"]
    )
    _assert_present("admin.target", "previous_diff", at["previous_text"], t_exp["v1_marker"])
    _assert_eq("admin.target", "history", at["history"], t_exp["history"])

    # --- Admin Other ---
    ao = snap["admin_other"]
    _assert_present("admin.other", "edition_label", ao["byline"], f"原稿 v{o_exp['edition']}")
    _assert_eq("admin.other", "has_question_details", ao["has_question_details"], False)
    for field in ("title", "summary", "explanation", "discussion", "focus"):
        _assert_eq("admin.other", field, ao[field], o_exp[field])
        _assert_absent("admin.other", field, ao[field], o_exp["v1_marker"])
        _assert_absent("admin.other", field, ao[field], o_exp["target_marker"])
    _assert_eq("admin.other", "sources", ao["sources"], o_exp["sources"])
    _assert_eq("admin.other", "evidence_sources", ao["evidence_sources"], o_exp["evidence_sources"])

    # --- Reader List Cards (by article ID) ---
    rl = snap["reader_list"]
    _assert_eq("reader.list", "entry_ids", set(rl), {t_exp["id"], o_exp["id"]})
    for screen, exp_item in (("reader.list.target", t_exp), ("reader.list.other", o_exp)):
        card = rl[exp_item["id"]]
        _assert_eq(screen, "title", card["title"], exp_item["title"])
        _assert_eq(screen, "summary", card["summary"], exp_item["summary"])
        _assert_eq(screen, "source", card["source"], exp_item["sources"][0]["issuer"])
        for field in ("title", "summary"):
            _assert_absent(screen, field, card[field], exp_item["v1_marker"])
            other_m = exp_item.get("other_marker") or exp_item.get("target_marker")
            _assert_absent(screen, field, card[field], other_m)

    # --- Reader Target (exercise) ---
    rt = snap["reader_target"]
    _assert_pre_answer_dom("reader.target.pre_answer_dom", rt, t_exp)
    _assert_options_exact("reader.target", rt["choices"], rt["reasons"], t_exp)
    for field in (
        "title",
        "summary",
        "detail",
        "example",
        "significance",
        "relation",
        "explanation",
        "discussion",
        "focus",
        "situation",
        "rationale",
    ):
        _assert_eq("reader.target", field, rt[field], t_exp[field])
        _assert_absent("reader.target", field, rt[field], t_exp["v1_marker"])
        _assert_absent("reader.target", field, rt[field], t_exp["other_marker"])
    _assert_eq("reader.target", "outcome_heading", rt["outcome_heading"], "判断も理由も正解です")
    _assert_eq(
        "reader.target",
        "choices_to_conditions",
        rt["choices_to_conditions"],
        t_exp["choices_to_conditions"],
    )
    _assert_eq("reader.target", "sources", rt["sources"], t_exp["sources"])
    _assert_eq(
        "reader.target",
        "wrong_retry.correct_choice",
        rt["wrong_retry_correct_choice"],
        t_exp["correct_choice"],
    )
    _assert_eq(
        "reader.target",
        "wrong_retry.correct_reason",
        rt["wrong_retry_correct_reason"],
        t_exp["correct_reason"],
    )
    _assert_post_answer_clean(
        "reader.target",
        rt["post_dom_correct"],
        v1_marker=t_exp["v1_marker"],
        other_marker=t_exp["other_marker"],
        allowed_next_href=f"/?entry={o_exp['id']}",
        feedback=rt["correct_feedback"],
    )
    _assert_post_answer_clean(
        "reader.target",
        rt["post_dom_wrong"],
        v1_marker=t_exp["v1_marker"],
        other_marker=t_exp["other_marker"],
        allowed_next_href=f"/?entry={o_exp['id']}",
        feedback=rt["wrong_feedback"],
    )

    # --- Reader Other (article) ---
    ro = snap["reader_other"]
    for field in ("title", "summary", "relation", "explanation", "discussion", "focus"):
        _assert_eq("reader.other", field, ro[field], o_exp[field])
        _assert_absent("reader.other", field, ro[field], o_exp["v1_marker"])
        _assert_absent("reader.other", field, ro[field], o_exp["target_marker"])
    _assert_eq("reader.other", "sources", ro["sources"], o_exp["sources"])
    _assert_post_answer_clean(
        "reader.other",
        ro["post_dom"],
        v1_marker=o_exp["v1_marker"],
        other_marker=o_exp["target_marker"],
        allowed_next_href=f"/?entry={t_exp['id']}",
    )


def compare_reapproval_snapshot(snap: dict[str, Any], expected: dict[str, Any]) -> None:
    """Compare Admin, Reader list card, and Reader detail DOM for the real re-approval scenario."""
    at = snap["admin_target"]
    _assert_present(
        "admin.reapproval", "edition_label", at["byline"], f"原稿 v{expected['edition_v2']}"
    )
    _assert_eq("admin.reapproval", "previous_diff", at["previous_text"], None)
    _assert_eq("admin.reapproval", "history", at["history"], expected["history_pre"])
    _assert_eq(
        "admin.reapproval.post",
        "history",
        snap["admin_post_history"],
        expected["history_post"],
    )
    for field in (
        "title",
        "summary",
        "detail",
        "example",
        "significance",
        "explanation",
        "discussion",
        "focus",
        "situation",
        "correct_choice",
        "correct_reason",
        "rationale",
    ):
        _assert_eq("admin.reapproval", field, at[field], expected[field])
        _assert_absent("admin.reapproval", field, at[field], expected["v1_marker"])
        _assert_absent("admin.reapproval", field, at[field], expected["other_marker"])
    _assert_options_exact("admin.reapproval", at["choices"], at["reasons"], expected)
    _assert_eq(
        "admin.reapproval",
        "choices_to_conditions",
        at["choices_to_conditions"],
        expected["choices_to_conditions"],
    )
    _assert_eq("admin.reapproval", "sources", at["sources"], expected["sources"])
    _assert_eq(
        "admin.reapproval",
        "evidence_sources",
        at["evidence_sources"],
        expected["evidence_sources"],
    )

    rl = snap["reader_list"]
    _assert_eq("reader.list.reapproval", "entry_ids", set(rl), {expected["id"]})
    card = rl[expected["id"]]
    _assert_eq("reader.list.reapproval", "title", card["title"], expected["title"])
    _assert_eq("reader.list.reapproval", "summary", card["summary"], expected["summary"])
    _assert_eq("reader.list.reapproval", "source", card["source"], expected["sources"][0]["issuer"])
    _assert_absent("reader.list.reapproval", "title", card["title"], expected["v1_marker"])
    _assert_absent("reader.list.reapproval", "summary", card["summary"], expected["v1_marker"])

    rt = snap["reader_target"]
    _assert_pre_answer_dom("reader.reapproval.pre_answer_dom", rt, expected)
    _assert_options_exact("reader.reapproval", rt["choices"], rt["reasons"], expected)
    for field in (
        "title",
        "summary",
        "detail",
        "example",
        "significance",
        "relation",
        "explanation",
        "discussion",
        "focus",
        "situation",
        "rationale",
    ):
        _assert_eq("reader.reapproval", field, rt[field], expected[field])
        _assert_absent("reader.reapproval", field, rt[field], expected["v1_marker"])
        _assert_absent("reader.reapproval", field, rt[field], expected["other_marker"])
    _assert_eq(
        "reader.reapproval", "outcome_heading", rt["outcome_heading"], "判断も理由も正解です"
    )
    _assert_eq(
        "reader.reapproval",
        "choices_to_conditions",
        rt["choices_to_conditions"],
        expected["choices_to_conditions"],
    )
    _assert_eq("reader.reapproval", "sources", rt["sources"], expected["sources"])
    _assert_eq(
        "reader.reapproval",
        "wrong_retry.correct_choice",
        rt["wrong_retry_correct_choice"],
        expected["correct_choice"],
    )
    _assert_eq(
        "reader.reapproval",
        "wrong_retry.correct_reason",
        rt["wrong_retry_correct_reason"],
        expected["correct_reason"],
    )
    _assert_post_answer_clean(
        "reader.reapproval",
        rt["post_dom_correct"],
        v1_marker=expected["v1_marker"],
        other_marker=expected["other_marker"],
        allowed_next_href=None,
        feedback=rt["correct_feedback"],
    )
    _assert_post_answer_clean(
        "reader.reapproval",
        rt["post_dom_wrong"],
        v1_marker=expected["v1_marker"],
        other_marker=expected["other_marker"],
        allowed_next_href=None,
        feedback=rt["wrong_feedback"],
    )


# ---------------------------------------------------------------------------
# 9. Browser end-to-end positive checks (320px & 1180px)
# ---------------------------------------------------------------------------


def _open_direct_entry(page, entry_id: str) -> None:
    page.evaluate(
        "id => { history.pushState({}, '', '/?entry=' + id); "
        "window.dispatchEvent(new PopStateEvent('popstate')); }",
        entry_id,
    )


def _assert_direct_hidden_and_404(
    page, api_log: list[dict[str, Any]], entry_id: str, stage: str, forbidden_markers: list[str]
) -> None:
    start_idx = len(api_log)
    _open_direct_entry(page, entry_id)
    expect(page.get_by_text("現在この記事は閲覧できません。")).to_be_visible()
    expect(page.locator(".reading")).to_have_count(0)
    expect(page.locator(".connection")).to_have_count(0)
    expect(page.locator(".practice")).to_have_count(0)
    main_text = page.locator("main").inner_text()
    for marker in forbidden_markers:
        _assert_absent(f"reader.hidden.{stage}", "direct_url_body", main_text, marker)
    matched = [
        entry
        for entry in api_log[start_idx:]
        if entry["method"] == "GET" and entry["path"] == f"/api/v1/news/{entry_id}"
    ]
    assert matched, f"{stage}: expected API call for /api/v1/news/{entry_id}"
    assert matched[-1]["status"] == 404, (
        f"{stage}: expected 404 for {entry_id}, got {matched[-1]['status']}"
    )
    assert matched[-1]["data"].get("code") == "UNAVAILABLE"
    page.get_by_role("button", name="記事一覧へ", exact=True).click()
    expect(page.get_by_text("掲載中の記事はありません")).to_be_visible()


def run_browser_check(browser, out: Path, width: int) -> dict[str, Any]:
    harness = Harness()
    api_log: list[dict[str, Any]] = []
    browser_net_violations: list[str] = []
    page_errors: list[str] = []
    confirmations: list[str] = []
    origin = "http://127.0.0.1"

    try:
        page = browser.new_page(offline=True, viewport={"width": width, "height": 844})
        page.set_default_timeout(8000)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("dialog", lambda d: (confirmations.append(d.message), d.accept()))

        page.route(
            "**/*",
            _make_route_handler(out, harness, api_log, browser_net_violations, origin),
        )
        page.goto(origin + "/")
        page.get_by_role("button", name="ログイン →").click()
        page.get_by_role("link", name="Confirm").click()

        # Pre-approval: empty list + direct-link API 404 & DOM hidden check separately
        expect(page.get_by_text("掲載中の記事はありません")).to_be_visible()
        expect(page.locator(".story-card")).to_have_count(0)
        all_markers = [V1_MARKER, V2_MARKER, OTHER_MARKER]
        _assert_direct_hidden_and_404(page, api_log, ID_TARGET, "pre_approval", all_markers)
        _assert_direct_hidden_and_404(page, api_log, ID_OTHER, "pre_approval", all_markers)

        # Open Admin screen and inspect real /api/admin/desk metadata
        with page.expect_response(
            lambda res: urlsplit(res.url).path == "/api/admin/desk" and res.status == 200
        ) as desk_info:
            page.get_by_role("button", name="運営画面へ").click()
        desk_pre = desk_info.value.json()
        assert desk_pre["settings_snapshot"] == SETTINGS
        desk_pre_by_id = {a["id"]: a for a in desk_pre["articles"]}
        for aid in (ID_TARGET, ID_OTHER):
            if "edition" not in desk_pre_by_id[aid]:
                raise ConsistencyMismatch("admin.api", "edition", f"missing edition for {aid}")
        assert (desk_pre_by_id[ID_TARGET]["version"], desk_pre_by_id[ID_TARGET]["edition"]) == (
            3,
            2,
        )
        assert (desk_pre_by_id[ID_OTHER]["version"], desk_pre_by_id[ID_OTHER]["edition"]) == (1, 1)
        assert desk_pre_by_id[ID_TARGET]["relation"] == TARGET_RELATION
        assert desk_pre_by_id[ID_OTHER]["relation"] == OTHER_RELATION

        # Extract Admin DOM for both drafts
        rows = page.locator('details[name="active-draft"]:visible')
        expect(rows).to_have_count(2)
        target_row = rows.filter(has_text=TARGET_V2_ARTICLE["title"])
        other_row = rows.filter(has_text=OTHER_ARTICLE["title"])
        expect(target_row).to_have_count(1)
        expect(other_row).to_have_count(1)

        admin_target = _extract_admin_target(page, target_row)
        admin_other = _extract_admin_other(other_row)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            f"{width}px admin horizontal overflow"
        )

        # Approve both via Admin UI (`approve_both` for target, `approve` for other)
        if target_row.get_attribute("open") is None:
            target_row.locator("summary").first.click()
        expect(target_row).to_have_attribute("open", "")
        target_row.get_by_label("判断の理由").fill("新版を承認")
        target_row.get_by_role("checkbox", name="議論の問いを確認しました").check()
        with page.expect_response(
            lambda res: urlsplit(res.url).path == "/api/admin/desk" and res.status == 200
        ) as after_t_info:
            target_row.get_by_role("button", name="記事と設問を承認").click()
        desk_mid_by_id = {a["id"]: a for a in after_t_info.value.json()["articles"]}
        assert (desk_mid_by_id[ID_TARGET]["version"], desk_mid_by_id[ID_TARGET]["edition"]) == (
            4,
            2,
        )

        other_row = rows.filter(has_text=OTHER_ARTICLE["title"])
        expect(other_row).to_have_count(1)
        if other_row.get_attribute("open") is None:
            other_row.locator("summary").first.click()
        expect(other_row).to_have_attribute("open", "")
        other_row.get_by_label("判断の理由").fill("対照別稿を承認")
        other_row.get_by_role("checkbox", name="議論の問いを確認しました").check()
        with page.expect_response(
            lambda res: urlsplit(res.url).path == "/api/admin/desk" and res.status == 200
        ) as after_o_info:
            other_row.get_by_role("button", name="記事を承認").click()
        desk_post_by_id = {a["id"]: a for a in after_o_info.value.json()["articles"]}
        assert (desk_post_by_id[ID_TARGET]["version"], desk_post_by_id[ID_TARGET]["edition"]) == (
            4,
            2,
        )
        assert (desk_post_by_id[ID_OTHER]["version"], desk_post_by_id[ID_OTHER]["edition"]) == (
            2,
            1,
        )

        # Approved, BEFORE publish(): still hidden on Reader list and direct URLs (API 404 + DOM)
        page.get_by_role("button", name="← 記事一覧へ").click()
        expect(page.get_by_text("掲載中の記事はありません")).to_be_visible()
        expect(page.locator(".story-card")).to_have_count(0)
        _assert_direct_hidden_and_404(
            page, api_log, ID_TARGET, "post_approval_pre_publish", all_markers
        )
        _assert_direct_hidden_and_404(
            page, api_log, ID_OTHER, "post_approval_pre_publish", all_markers
        )

        # Real Desk.publish() at virtual 07:00
        issue = harness.publish()
        assert set(issue["ids"]) == {ID_TARGET, ID_OTHER}

        with page.expect_response(
            lambda res: urlsplit(res.url).path == "/api/v1/news" and res.status == 200
        ) as news_info:
            page.get_by_role("button", name="再読み込み").click()
        news_api = news_info.value.json()
        assert news_api["status"] == "PUBLISHED"
        assert {c["entry_id"] for c in news_api["items"]} == {ID_TARGET, ID_OTHER}
        for card in news_api["items"]:
            assert re.fullmatch(r"[a-f0-9]{64}", card["entry_version"])
            assert card["source_names"] == ["arXiv"]
        list_versions = {c["entry_id"]: c["entry_version"] for c in news_api["items"]}
        expect(page.locator(".story-card")).to_have_count(2)
        reader_list = _extract_reader_list_cards(page)
        list_text = page.locator("main").inner_text()
        _assert_absent("reader.list", "body", list_text, V1_MARKER)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            f"{width}px reader list horizontal overflow"
        )

        # Open ID_TARGET (exercise path) and inspect API response BEFORE answering
        with page.expect_response(
            lambda res: urlsplit(res.url).path == f"/api/v1/news/{ID_TARGET}" and res.status == 200
        ) as det_t_info:
            page.locator(f'a[id="link-{ID_TARGET}"]').click()
        det_t_api = det_t_info.value.json()
        assert det_t_api["kind"] == "exercise"
        assert det_t_api["article"]["entry_version"] == list_versions[ID_TARGET]
        _assert_pre_answer_exercise_api(
            "reader.target.pre_answer_api", det_t_api, harness.expected["target"]
        )

        reader_target = _extract_reader_target_exercise(
            page, harness.expected["target"], screen="reader.target"
        )
        _assert_pre_answer_fetched(
            "reader.target.pre_answer_fetched",
            api_log,
            reader_target["pre_storage"],
            harness.expected["target"],
        )
        assert (
            reader_target["correct_feedback"]["entry_version"]
            == det_t_api["article"]["entry_version"]
        )
        assert (
            reader_target["correct_feedback"]["question_version"]
            == det_t_api["question"]["question_version"]
        )
        assert reader_target["correct_feedback"]["correct"] is True
        assert (
            reader_target["wrong_feedback"]["entry_version"]
            == det_t_api["article"]["entry_version"]
        )
        assert (
            reader_target["wrong_feedback"]["question_version"]
            == det_t_api["question"]["question_version"]
        )
        assert reader_target["wrong_feedback"]["correct"] is False
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            f"{width}px reader target horizontal overflow"
        )

        # Back to list and open ID_OTHER (article path)
        page.get_by_role("button", name="一覧に戻る").first.click()
        expect(page.locator(".story-card")).to_have_count(2)
        with page.expect_response(
            lambda res: urlsplit(res.url).path == f"/api/v1/news/{ID_OTHER}" and res.status == 200
        ) as det_o_info:
            page.locator(f'a[id="link-{ID_OTHER}"]').click()
        det_o_api = det_o_info.value.json()
        assert det_o_api["kind"] == "article"
        assert det_o_api["article"]["entry_version"] == list_versions[ID_OTHER]
        assert re.fullmatch(r"[a-f0-9]{64}", det_o_api["article"]["entry_version"])
        reader_other = _extract_reader_other_article(page)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            f"{width}px reader other horizontal overflow"
        )

        # Confirm snapshot passes strict semantic comparison against independent expectations.
        snapshot = dict(
            admin_target=admin_target,
            admin_other=admin_other,
            reader_list=reader_list,
            reader_target=reader_target,
            reader_other=reader_other,
        )
        compare_snapshot(snapshot, harness.expected)

        assert not page_errors, f"{width}px page errors: {page_errors}"
        assert not browser_net_violations, (
            f"{width}px browser external requests: {browser_net_violations}"
        )
        assert not _PYTHON_NET_VIOLATIONS, (
            f"{width}px Python external requests: {_PYTHON_NET_VIOLATIONS}"
        )
        assert len(confirmations) == 2, f"{width}px unexpected confirm dialogs: {confirmations}"
        page.close()
        return dict(snapshot=snapshot, expected=harness.expected)
    finally:
        harness.close()


def _verify_single_publish_gate(browser, out: Path, stage: str, *, run_recheck: bool) -> None:
    """Advance an isolated RECHECK or pre-reapproval READY article to real publish time."""
    harness = ReapprovalHarness()
    api_log: list[dict[str, Any]] = []
    browser_net_violations: list[str] = []
    page_errors: list[str] = []
    origin = "http://127.0.0.1"
    try:
        harness.approve_v1()
        harness.manual_edit_v2()
        if run_recheck:
            harness.run_real_recheck()

        issue = harness.publish()
        assert issue["ids"] == [], f"{stage}: expected 0 published, got issue={issue}"
        harness._assert_hidden_via_api(f"gate_after_publish_{stage}")

        page = browser.new_page(offline=True, viewport={"width": 320, "height": 844})
        page.set_default_timeout(8000)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.route(
            "**/*",
            _make_route_handler(out, harness, api_log, browser_net_violations, origin),
        )
        page.goto(origin + "/")
        page.get_by_role("button", name="ログイン →").click()
        page.get_by_role("link", name="Confirm").click()
        expect(page.get_by_text("掲載中の記事はありません")).to_be_visible()
        expect(page.locator(".story-card")).to_have_count(0)
        list_text = page.locator("main").inner_text()
        _assert_absent(f"reader.gate.{stage}", "list", list_text, REAPP_V1_MARKER)
        _assert_absent(f"reader.gate.{stage}", "list", list_text, REAPP_V2_MARKER)
        _assert_direct_hidden_and_404(
            page,
            api_log,
            ID_REAPP,
            f"publish_gate_{stage}",
            [REAPP_V1_MARKER, REAPP_V2_MARKER],
        )
        assert not page_errors, f"gate {stage} page errors: {page_errors}"
        assert not browser_net_violations, (
            f"gate {stage} browser external requests: {browser_net_violations}"
        )
        assert not _PYTHON_NET_VIOLATIONS, (
            f"gate {stage} Python external requests: {_PYTHON_NET_VIOLATIONS}"
        )
        page.close()
    finally:
        harness.close()


def verify_reapproval_publish_gates(browser, out: Path) -> None:
    """Confirm RECHECK and pre-reapproval READY both publish 0 items at real publish time."""
    _verify_single_publish_gate(browser, out, "recheck", run_recheck=False)
    _verify_single_publish_gate(browser, out, "ready_pre_reapproval", run_recheck=True)


def run_reapproval_browser_check(browser, out: Path, width: int) -> dict[str, Any]:
    """Positive E2E for real approve_v1 -> edit -> recheck -> UI approve_both -> publish."""
    harness = ReapprovalHarness()
    api_log: list[dict[str, Any]] = []
    browser_net_violations: list[str] = []
    page_errors: list[str] = []
    confirmations: list[str] = []
    origin = "http://127.0.0.1"
    markers = [REAPP_V1_MARKER, REAPP_V2_MARKER, OTHER_MARKER]

    try:
        harness.approve_v1()
        harness.manual_edit_v2()
        harness.run_real_recheck()

        page = browser.new_page(offline=True, viewport={"width": width, "height": 844})
        page.set_default_timeout(8000)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("dialog", lambda d: (confirmations.append(d.message), d.accept()))

        page.route(
            "**/*",
            _make_route_handler(out, harness, api_log, browser_net_violations, origin),
        )
        page.goto(origin + "/")
        page.get_by_role("button", name="ログイン →").click()
        page.get_by_role("link", name="Confirm").click()

        # Before re-approval: empty list + direct URL API 404 & DOM hidden.
        expect(page.get_by_text("掲載中の記事はありません")).to_be_visible()
        expect(page.locator(".story-card")).to_have_count(0)
        _assert_direct_hidden_and_404(page, api_log, ID_REAPP, "reapp_pre_reapproval", markers)

        # Open Admin screen and confirm real v2 READY state (version=4, edition=2, no previous).
        with page.expect_response(
            lambda res: urlsplit(res.url).path == "/api/admin/desk" and res.status == 200
        ) as desk_info:
            page.get_by_role("button", name="運営画面へ").click()
        desk_pre = desk_info.value.json()
        assert desk_pre["settings_snapshot"] == SETTINGS
        pre_item = next(a for a in desk_pre["articles"] if a["id"] == ID_REAPP)
        assert (pre_item["state"], pre_item["version"], pre_item["edition"]) == ("READY", 4, 2)
        assert pre_item["with_question"] is False
        assert "previous" not in pre_item

        rows = page.locator('details[name="active-draft"]:visible')
        expect(rows).to_have_count(1)
        row = rows.first
        admin_target = _extract_admin_target(
            page, row, expect_previous=False, screen="admin.reapproval"
        )
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            f"{width}px reapproval admin horizontal overflow"
        )

        # Re-approve BOTH article and question (`approve_both`) in Admin UI.
        if row.get_attribute("open") is None:
            row.locator("summary").first.click()
        expect(row).to_have_attribute("open", "")
        row.get_by_label("判断の理由").fill("手動編集後の記事と設問を再承認")
        row.get_by_role("checkbox", name="議論の問いを確認しました").check()
        decision_start = len(api_log)
        with page.expect_response(
            lambda res: urlsplit(res.url).path == "/api/admin/desk" and res.status == 200
        ) as after_info:
            row.get_by_role("button", name="記事と設問を承認").click()
        decision_posts = [
            entry
            for entry in api_log[decision_start:]
            if entry["method"] == "POST" and entry["path"] == "/api/admin/decision"
        ]
        assert len(decision_posts) == 1, f"expected 1 decision post, got {decision_posts}"
        assert decision_posts[0]["status"] == 200
        assert decision_posts[0]["body"]["id"] == ID_REAPP
        assert decision_posts[0]["body"]["version"] == 4
        assert decision_posts[0]["body"]["action"] == "approve_both"
        assert decision_posts[0]["body"]["confirmed_article_format"] == "legacy"
        post_item = next(a for a in after_info.value.json()["articles"] if a["id"] == ID_REAPP)
        assert (post_item["state"], post_item["version"], post_item["edition"]) == (
            "APPROVED",
            5,
            2,
        )
        assert post_item["with_question"] is True
        post_actions = [(e["action"], e.get("edition")) for e in post_item.get("history", [])]
        assert post_actions == [("approve_both", 1), ("edit_article", 1), ("approve_both", 2)], (
            f"unexpected post-reapproval API history: {post_actions}"
        )

        # Switch to 掲載 bucket and verify rendered post-reapproval history includes v2 approval.
        page.get_by_role("group", name="原稿の状態").locator(
            'button[data-tone="published"]'
        ).click()
        pub_rows = page.locator('details[name="active-draft"]:visible')
        expect(pub_rows).to_have_count(1)
        pub_row = pub_rows.first
        pub_row.locator("summary").first.click()
        pub_byline = _norm_ws(pub_row.locator("summary").first.inner_text())
        _assert_present("admin.reapproval.post", "edition_label", pub_byline, "原稿 v2")
        # The label follows what the real server says about the delivery day.
        if "publication_day" not in post_item:
            approved_label = "承認済み"
        else:
            approved_label = "掲載待ち" if post_item["publication_day"] else "掲載候補なし"
        _assert_present("admin.reapproval.post", "state", pub_byline, approved_label)
        admin_post_history = _extract_admin_history(pub_row, "admin.reapproval.post")

        # Approved, BEFORE publish(): still hidden on Reader list and direct URLs.
        page.get_by_role("button", name="← 記事一覧へ").click()
        expect(page.get_by_text("掲載中の記事はありません")).to_be_visible()
        expect(page.locator(".story-card")).to_have_count(0)
        _assert_direct_hidden_and_404(
            page, api_log, ID_REAPP, "reapp_post_reapproval_pre_publish", markers
        )

        # Real Desk.publish() at virtual 07:00
        issue = harness.publish()
        assert issue["ids"] == [ID_REAPP], f"expected [ID_REAPP] published, got {issue}"

        with page.expect_response(
            lambda res: urlsplit(res.url).path == "/api/v1/news" and res.status == 200
        ) as news_info:
            page.get_by_role("button", name="再読み込み").click()
        news_api = news_info.value.json()
        assert news_api["status"] == "PUBLISHED"
        assert [c["entry_id"] for c in news_api["items"]] == [ID_REAPP]
        expect(page.locator(".story-card")).to_have_count(1)
        reader_list = _extract_reader_list_cards(page)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            f"{width}px reapproval reader list horizontal overflow"
        )

        # Verify published detail HAS question BEFORE checking pre-answer non-exposure.
        with page.expect_response(
            lambda res: urlsplit(res.url).path == f"/api/v1/news/{ID_REAPP}" and res.status == 200
        ) as det_info:
            page.locator(f'a[id="link-{ID_REAPP}"]').click()
        det_api = det_info.value.json()
        assert det_api["kind"] == "exercise", f"expected exercise detail, got {det_api['kind']}"
        assert det_api["article"]["entry_version"] == news_api["items"][0]["entry_version"]
        assert isinstance(det_api.get("question"), dict) and bool(
            det_api["question"].get("question_id")
        ), "published re-approved article is missing question"
        _assert_pre_answer_exercise_api(
            "reader.reapproval.pre_answer_api", det_api, harness.expected
        )

        reader_target = _extract_reader_target_exercise(
            page, harness.expected, screen="reader.reapproval"
        )
        _assert_pre_answer_fetched(
            "reader.reapproval.pre_answer_fetched",
            api_log,
            reader_target["pre_storage"],
            harness.expected,
        )
        assert (
            reader_target["correct_feedback"]["entry_version"]
            == det_api["article"]["entry_version"]
        )
        assert (
            reader_target["correct_feedback"]["question_version"]
            == det_api["question"]["question_version"]
        )
        assert reader_target["correct_feedback"]["correct"] is True
        assert (
            reader_target["wrong_feedback"]["entry_version"] == det_api["article"]["entry_version"]
        )
        assert (
            reader_target["wrong_feedback"]["question_version"]
            == det_api["question"]["question_version"]
        )
        assert reader_target["wrong_feedback"]["correct"] is False
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            f"{width}px reapproval reader detail horizontal overflow"
        )

        snapshot = dict(
            admin_target=admin_target,
            admin_post_history=admin_post_history,
            reader_list=reader_list,
            reader_target=reader_target,
        )
        compare_reapproval_snapshot(snapshot, harness.expected)

        assert not page_errors, f"{width}px reapproval page errors: {page_errors}"
        assert not browser_net_violations, (
            f"{width}px reapproval browser external requests: {browser_net_violations}"
        )
        assert not _PYTHON_NET_VIOLATIONS, (
            f"{width}px reapproval Python external requests: {_PYTHON_NET_VIOLATIONS}"
        )
        assert len(confirmations) == 1, (
            f"{width}px reapproval unexpected confirm dialogs: {confirmations}"
        )
        page.close()
        return dict(snapshot=snapshot, expected=harness.expected)
    finally:
        harness.close()


# ---------------------------------------------------------------------------
# 10. Run states: none -> running -> stopped -> resumed -> switched -> none, on the real API
# ---------------------------------------------------------------------------


class RunStateHarness(Harness, ReapprovalHarness):
    """Both scenarios' articles in one run. Only `ID_REAPP` comes from a source that allows edits."""

    def _seed(self, run, scoped, sim_clock, permit) -> None:
        ReapprovalHarness._seed(self, run, scoped, sim_clock, permit)
        Harness._seed(self, run, scoped, sim_clock, permit)


def run_state_check(browser, out: Path, width: int) -> None:
    """Change the run with the real operator procedure while one screen stays open."""
    harness = RunStateHarness(started=False)
    api_log: list[dict[str, Any]] = []
    browser_net_violations: list[str] = []
    page_errors: list[str] = []
    origin = "http://127.0.0.1"
    edited = "停止中に保存しようとした題名"

    def notice(title: str) -> None:
        expect(page.get_by_role("heading", name=title, exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            f"{width}px notice horizontal overflow: {title}"
        )

    def check() -> None:
        page.get_by_role("button", name="状態を確認").click()

    def posts(path: str) -> list[tuple[str | None, int, str | None]]:
        found = [e for e in api_log if e["method"] == "POST" and e["path"] == path]
        return [(e["run"], e["status"], e["data"].get("code")) for e in found]

    def draft(title: str):
        row = page.locator('details[name="active-draft"]:visible').filter(has_text=title)
        expect(row).to_have_count(1)
        row.locator("summary").first.click()
        return row

    def stored(entry_id: str) -> tuple[str, int, str]:
        st, desk = harness.api("GET", "/api/admin/desk")
        assert st == 200, f"desk status={st} body={desk}"
        item = next(a for a in desk["articles"] if a["id"] == entry_id)
        return item["state"], item["version"], item["title"]

    def refused(run_id: str | None, code: str) -> None:
        for path in ("admin/desk", "admin/costs", "v1/news", f"v1/news/{ID_TARGET}"):
            result = harness.send("GET", f"/api/{path}", "", None, run_id)
            assert result == (409, dict(code=code)), (path, result)

    try:
        page = browser.new_page(offline=True, viewport={"width": width, "height": 844})
        page.set_default_timeout(8000)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("dialog", lambda d: d.accept())
        page.route(
            "**/*",
            _make_route_handler(out, harness, api_log, browser_net_violations, origin),
        )

        # No run yet: only the session is read. Once a run begins, the same screen opens it.
        page.goto(origin + "/")
        page.get_by_role("button", name="ログイン →").click()
        page.get_by_role("link", name="Confirm").click()
        notice("手動運転は開始されていません")
        check()
        notice("手動運転は開始されていません")
        assert {e["path"] for e in api_log} == {"/api/v1/session"}
        refused(None, "RUN_CHANGED")
        harness.begin(RUN_A)
        check()
        expect(page.get_by_text("掲載中の記事はありません")).to_be_visible()
        page.get_by_role("button", name="運営画面へ").click()
        menu = page.get_by_role("group", name="運営メニュー")
        menu.get_by_role("button", name="設定", exact=True).click()
        settings = page.get_by_role("region", name="この運転で参照する許可設定（実時刻基準）")
        for text in (RUN_A, "終了日　なし", "$3.500000", "有効（停止・取消なし）"):
            expect(settings).to_contain_text(text)
        menu.get_by_role("button", name="原稿", exact=True).click()

        # Stopped during an edit: the save is refused, the page is hidden and the input is kept.
        row = draft(REAPP_V1_ARTICLE["title"])
        row.get_by_text("原稿を編集", exact=True).click()
        title = row.locator('textarea[name="title"]')
        title.fill(edited)
        row.get_by_label("変更理由").first.fill("架空の変更理由")
        harness.switch(RUN_A, enabled=False)
        row.get_by_role("button", name="変更を保存").first.click()
        notice("停止中")
        expect(title).to_be_hidden()
        check()
        notice("停止中")
        refused(RUN_A, "CHECK_REQUIRED")
        refused(None, "RUN_CHANGED")
        assert posts("/api/admin/edit") == [(RUN_A, 409, "CHECK_REQUIRED")]

        # Resumed: the stop saved nothing, and the kept input can be saved once.
        harness.switch(RUN_A, enabled=True)
        assert stored(ID_REAPP) == ("READY", 1, REAPP_V1_ARTICLE["title"])
        check()
        expect(title).to_have_value(edited)
        with page.expect_response(lambda res: urlsplit(res.url).path == "/api/admin/desk"):
            row.get_by_role("button", name="変更を保存").first.click()
        assert posts("/api/admin/edit")[1:] == [(RUN_A, 200, None)]
        assert stored(ID_REAPP) == ("RECHECK", 2, edited)

        # Switched: a decision made on the old run must not reach the same ID and version.
        row = draft(OTHER_ARTICLE["title"])
        row.get_by_label("判断の理由").fill("切替前の架空の理由")
        row.get_by_role("checkbox", name="議論の問いを確認しました").check()
        harness.switch(RUN_A, enabled=False)
        harness.begin(RUN_B)
        before = len(api_log)
        row.get_by_role("button", name="記事を承認").click()
        notice("手動運転が切り替わりました")
        assert posts("/api/admin/decision") == [(RUN_A, 409, "RUN_CHANGED")]
        assert stored(ID_OTHER) == ("READY", 1, NEXT_RUN_OTHER_ARTICLE["title"])
        refused(RUN_A, "RUN_CHANGED")
        for old in (OTHER_MARKER, edited, "切替前の架空の理由"):
            _assert_absent("state.switched", "page", page.content(), old)
        assert all(e["run"] != RUN_B for e in api_log[before:])
        before = len(api_log)
        page.get_by_role("button", name="切替後の運転を開く").click()
        row = draft(NEXT_RUN_OTHER_ARTICLE["title"])
        expect(row.get_by_label("判断の理由")).to_have_value("")
        _assert_absent("state.opened", "title", page.content(), OTHER_ARTICLE["title"])
        assert {e["run"] for e in api_log[before:]} == {RUN_B}

        # The new run works from approval to the reader. A stopped run grades nothing, and
        # the kept article asks to be read again before it is answered.
        row = draft(TARGET_V2_ARTICLE["title"])
        row.get_by_label("判断の理由").fill("切替後の架空の理由")
        row.get_by_role("checkbox", name="議論の問いを確認しました").check()
        with page.expect_response(lambda res: urlsplit(res.url).path == "/api/admin/desk"):
            row.get_by_role("button", name="記事と設問を承認").click()
        assert posts("/api/admin/decision")[1:] == [(RUN_B, 200, None)]
        assert harness.publish()["ids"] == [ID_TARGET]
        page.get_by_role("button", name="← 記事一覧へ").click()

        def lists() -> int:
            return sum(e["path"] == "/api/v1/news" for e in api_log)

        def answer(opener) -> None:
            # The end of an article reads the list again. Let it finish before the run changes.
            expect(opener).to_be_visible()
            loaded = lists()
            with page.expect_response(
                lambda res: urlsplit(res.url).path == "/api/v1/news" and lists() > loaded
            ):
                opener.click()
                expect(page.locator("details.practice")).to_be_visible()
                page.locator("details.practice summary").first.click()
                page.get_by_role("radio").nth(0).click()
                page.get_by_role("radio").nth(3).click()
                page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")

        submit = page.get_by_role("button", name="採点して解説を読む")
        answer(page.locator(f'a[id="link-{ID_TARGET}"]'))
        harness.switch(RUN_B, enabled=False)
        submit.click()
        notice("停止中")
        harness.switch(RUN_B, enabled=True)
        check()
        answer(page.get_by_role("button", name="記事を再読み込み"))
        submit.click()
        expect(page.get_by_text(TARGET_V2_QUESTION["rationale"])).to_be_visible()
        answers = [e for e in api_log if e["path"].endswith("/answers")]
        assert [(e["run"], e["status"]) for e in answers] == [(RUN_B, 409), (RUN_B, 200)]

        # The run is gone while its article is open.
        harness.clear()
        page.get_by_role("button", name="運営画面へ").click()
        notice("手動運転は開始されていません")
        refused(RUN_B, "RUN_CHANGED")
        for old in (V2_MARKER, NEXT_RUN_MARKER):
            _assert_absent("state.none", "page", page.content(), old)
        assert urlsplit(page.url).query == ""

        assert all(e["run"] is None for e in api_log if e["path"] == "/api/v1/session")
        assert not page_errors, f"{width}px page errors: {page_errors}"
        assert not browser_net_violations, browser_net_violations
        assert not _PYTHON_NET_VIOLATIONS, _PYTHON_NET_VIOLATIONS
        page.close()
    finally:
        harness.close()


def _seed_warned(run, scoped, sim_clock, permit) -> None:
    """One six-field draft with warnings."""
    lead = SimpleNamespace(
        title=WARN_SOURCE["original_title"],
        source=SimpleNamespace(source_id=early.SOURCE_ID),
        announcement=SimpleNamespace(issuer=WARN_SOURCE["issuer"]),
        published_at=millis(sim_clock.now() - timedelta(hours=3)),
        facts=list(WARN_SOURCE["facts"]),
        url=WARN_SOURCE["url"],
        version=WARN_SOURCE["version"],
        description_hash="c" * 64,
    )

    def claim(field, kind, verdict, reason, **values):
        row = dict(field=field, sentence=0, kind=kind, text=WARN_ARTICLE[field])
        return dict(row, verdict=verdict, reason=reason, evidence=[0], premise_ids=[], **values)

    detail = WARN_ARTICLE["detail"]
    start = detail.index("987件")
    mismatch = dict(claim=1, code="NUMBER_MISMATCH", category="OUTSIDE_EVIDENCE")
    mismatch.update(spans=[[start, start + 4]], citations=["S001"], references=[])
    shortage = dict(claim=1, code="FACT_SHORTAGE", spans=[])
    shortage.update(citations=["S001"], references=[])
    record = dict(
        status="DRAFT",
        event_id=ID_WARN,
        article=deepcopy(WARN_ARTICLE),
        selection=dict(
            primary=5,
            relation=WARN_RELATION,
            strength="中",
            reason="架空選定理由（警告付き）",
            evidence=0,
            condition=0,
            deadline=None,
            deadline_evidence=None,
            proximity="高",
        ),
        proof=dict(
            reference="authored",
            claims=[
                claim("summary", "fact", "一致", "架空照合で確認済み"),
                claim("detail", "fact", "不足", "件数の根拠が引用にない。"),
            ],
            warnings=[mismatch, shortage],
        ),
        question=None,
    )
    event = SimpleNamespace(event_id=ID_WARN, lead=lead)
    desk = Desk(scoped, sim_clock, permit)
    assert desk.enqueue(run.day, event, record, source_ids=["arxiv"])


class TargetHarness(RunStateHarness):
    """The same articles and the draft with warnings."""

    def _seed(self, run, scoped, sim_clock, permit) -> None:
        super()._seed(run, scoped, sim_clock, permit)
        _seed_warned(run, scoped, sim_clock, permit)


class PairHarness(ReapprovalHarness):
    """Two drafts: one with a question and one with warnings."""

    def _seed(self, run, scoped, sim_clock, permit) -> None:
        super()._seed(run, scoped, sim_clock, permit)
        _seed_warned(run, scoped, sim_clock, permit)


class _TargetScreen:
    """One open operator screen on the real API."""

    def __init__(self, browser, out: Path, width: int, harness=TargetHarness) -> None:
        self.harness, self.width = harness(), width
        self.api_log: list[dict[str, Any]] = []
        self.violations: list[str] = []
        self.errors: list[str] = []
        self.dialogs: list[str] = []
        origin = "http://127.0.0.1"
        try:
            page = self.page = browser.new_page(
                offline=True, viewport={"width": width, "height": 844}
            )
            page.set_default_timeout(8000)
            page.on("pageerror", lambda err: self.errors.append(str(err)))
            page.on("dialog", lambda d: (self.dialogs.append(d.message), d.accept()))
            page.route(
                "**/*",
                _make_route_handler(out, self.harness, self.api_log, self.violations, origin),
            )
            page.goto(origin + "/")
            page.get_by_role("button", name="ログイン →").click()
            page.get_by_role("link", name="Confirm").click()
            expect(page.get_by_text("掲載中の記事はありません")).to_be_visible()
            page.get_by_role("button", name="運営画面へ").click()
        except Exception:
            self.harness.close()
            raise

    def draft(self, title: str):
        row = self.page.locator('details[name="active-draft"]:visible').filter(has_text=title)
        expect(row).to_have_count(1)
        if row.get_attribute("open") is None:
            row.locator("summary").first.click()
        return row

    def show(self, bucket: str) -> None:
        _bucket_button(self.page, bucket).click()

    def press(self, row, name: str) -> dict[str, Any]:
        """Send one decision, wait until the list is read again, and return what was sent."""
        before = len(self.decisions())
        row.get_by_role("button", name=name, exact=True).click()
        expect(self.page.get_by_role("button", name="更新", exact=True)).to_be_enabled()
        sent = self.decisions()[before:]
        assert len(sent) == 1, (name, sent)
        assert sent[0]["status"] == 200, (name, sent[0]["data"])
        return sent[0]["body"]

    def refresh(self) -> None:
        button = self.page.get_by_role("button", name="更新", exact=True)
        with self.page.expect_response(lambda r: urlsplit(r.url).path == "/api/admin/desk"):
            button.click()
        expect(button).to_be_enabled()

    def decisions(self) -> list[dict[str, Any]]:
        return [e for e in self.api_log if e["path"] == "/api/admin/decision"]

    def stored(self, entry_id: str) -> dict[str, Any]:
        st, desk = self.harness.api("GET", "/api/admin/desk")
        assert st == 200, f"desk status={st} body={desk}"
        return next(a for a in desk["articles"] if a["id"] == entry_id)

    def approve_all(self) -> None:
        """First approvals, on the screen and before the ledger is pinned."""
        row = self.draft(OTHER_ARTICLE["title"])
        row.get_by_role("checkbox", name="議論の問いを確認しました").check()
        self.press(row, "記事を承認")
        for title in (REAPP_V1_ARTICLE["title"], TARGET_V2_ARTICLE["title"]):
            row = self.draft(title)
            row.get_by_role("checkbox", name="議論の問いを確認しました").check()
            self.press(row, "記事と設問を承認")
        row = self.draft(WARN_ARTICLE["title"])
        self.judge(row)
        self.press(row, "この版を承認")

    def judge(self, row) -> None:
        for i in range(2):
            row.get_by_role("radio", name="問題なし").nth(i).check()
        row.get_by_role("checkbox").check()

    def change_target(self) -> None:
        """Stop, pin the ledger, put another run on it and resume, then open that run."""
        page = self.page
        self.harness.switch(RUN_A, enabled=False)
        self.harness.pin()
        self.harness.take_over(RUN_B)
        self.harness.switch(RUN_B, enabled=True)
        page.get_by_role("button", name="更新", exact=True).click()
        heading = page.get_by_role("heading", name="手動運転が切り替わりました", exact=True)
        expect(heading).to_be_visible()
        page.get_by_role("button", name="切替後の運転を開く").click()
        expect(page.get_by_role("button", name="更新", exact=True)).to_be_enabled()

    def fits(self, stage: str) -> None:
        assert self.page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
            f"{self.width}px horizontal overflow: {stage}"
        )

    def finish(self) -> None:
        assert not self.errors, f"{self.width}px page errors: {self.errors}"
        assert not self.violations, self.violations
        assert not _PYTHON_NET_VIOLATIONS, _PYTHON_NET_VIOLATIONS
        self.page.close()


ALL_TARGETS = (ID_OTHER, ID_REAPP, ID_TARGET, ID_WARN)


def target_flow_check(browser, out: Path, width: int) -> None:
    """Approve, change the run, approve again on the screen, publish and read."""
    s = _TargetScreen(browser, out, width)
    page, harness = s.page, s.harness
    try:
        s.approve_all()
        old_reviews = s.decisions()[-1]["body"]["warning_reviews"]
        assert len(old_reviews) == 2
        for entry_id in ALL_TARGETS:
            item = s.stored(entry_id)
            assert item["state"] == "APPROVED" and "reapproval" not in item
            assert item["publication_day"], entry_id

        # None of the approvals counts for the changed run. The list says so, and asks again.
        s.change_target()
        kept = {entry_id: s.stored(entry_id) for entry_id in ALL_TARGETS}
        day = harness.session()[1].now().date().isoformat()
        for entry_id, item in kept.items():
            assert (item["state"], item["publication_day"]) == ("APPROVED", None), entry_id
            offer = item["reapproval"]
            assert offer["reason"] == "TARGET_CHANGED" and offer["first_day"] == day
            assert offer["approve_by"] == f"{day}T06:45:00+09:00"
        s.show("掲載")
        expect(page.locator('details[name="active-draft"]:visible')).to_have_count(0)
        s.show("確認待ち")
        expect(page.locator('details[name="active-draft"]:visible')).to_have_count(4)
        expect(page.get_by_text("再承認待ち", exact=True).locator("visible=true")).to_have_count(4)
        s.fits("list")

        # Every warning is judged again. The judgements sent name the new warnings.
        row = s.draft(WARN_ARTICLE["title"])
        expect(row).to_contain_text("もう一度承認が必要です。")
        terms = row.get_by_role("region", name="承認する内容")
        until = kept[ID_WARN]["reapproval"]["valid_until"]
        for text in (
            f"{day}（予定）",
            f"{day} 6時45分まで",
            f"{until[:10]} {until[11:19]}（実時刻）",
            "未判断 2件（根拠・前提 1件、数値 1件）",
        ):
            expect(terms).to_contain_text(text)
        again = row.get_by_role("button", name="この版を再承認", exact=True)
        expect(again).to_be_disabled()
        s.judge(row)
        s.fits("warnings")
        sent = s.press(row, "この版を再承認")
        ids = [w["id"] for w in kept[ID_WARN]["reapproval"]["warnings"]]
        assert sent["warning_reviews"] == [dict(id=i, decision="ok") for i in ids]
        assert not set(ids) & {r["id"] for r in old_reviews}
        assert sent["reapproval_confirmation"] == kept[ID_WARN]["reapproval"]["confirmation"]
        assert sent["confirmed_article_format"] == "six"
        notice = f"「{WARN_ARTICLE['title']}」（原稿 v1）を再承認しました。"
        expect(page.get_by_text(notice)).to_be_visible()

        # The article alone is approved again, so its question leaves the approval.
        row = s.draft(REAPP_V1_ARTICLE["title"])
        expect(row).to_contain_text("「記事のみ再承認」を選ぶと、設問の承認は外れます。")
        row.get_by_role("checkbox", name="議論の問いを確認しました").check()
        sent = s.press(row, "記事のみ再承認")
        assert (sent["action"], sent["confirmed_article_format"]) == ("approve", "legacy")
        notice = f"「{REAPP_V1_ARTICLE['title']}」（原稿 v1）を再承認しました。"
        expect(page.get_by_text(notice)).to_contain_text("設問は承認していません。")

        # The article and its question are approved again.
        row = s.draft(TARGET_V2_ARTICLE["title"])
        row.get_by_role("checkbox", name="議論の問いを確認しました").check()
        sent = s.press(row, "記事と設問を再承認")
        assert sent["action"] == "approve_both"
        notice = f"「{TARGET_V2_ARTICLE['title']}」（原稿 v2）を再承認しました。"
        expect(page.get_by_text(notice)).to_contain_text("設問も承認しました。")

        # The version advances, the edition stays, and the history holds both approvals.
        questions = {ID_REAPP: False, ID_TARGET: True, ID_WARN: False}
        actions = {ID_REAPP: "approve", ID_TARGET: "approve_both", ID_WARN: "approve"}
        for entry_id, question in questions.items():
            item, old = s.stored(entry_id), kept[entry_id]
            assert (item["state"], item["publication_day"]) == ("APPROVED", day), entry_id
            assert "reapproval" not in item and item["with_question"] is question
            assert (item["version"], item["edition"]) == (old["version"] + 1, old["edition"])
            last = item["history"][-1]
            assert (last["version"], last["action"]) == (old["version"], actions[entry_id])
            assert item["history"][:-1] == old["history"]
        s.show("掲載")
        expect(page.locator('details[name="active-draft"]:visible')).to_have_count(3)
        s.show("確認待ち")
        expect(page.locator('details[name="active-draft"]:visible')).to_have_count(1)

        # Only what was approved again is published and read.
        assert harness.api("GET", "/api/v1/news")[1]["items"] == []
        assert set(harness.publish()["ids"]) == {ID_REAPP, ID_TARGET, ID_WARN}
        page.get_by_role("button", name="← 記事一覧へ").click()
        expect(page.locator(".story-card")).to_have_count(3)
        titles = {ID_REAPP: REAPP_V1_ARTICLE, ID_TARGET: TARGET_V2_ARTICLE, ID_WARN: WARN_ARTICLE}
        cards = _extract_reader_list_cards(page)
        assert {k: (v["title"], v["summary"]) for k, v in cards.items()} == {
            k: (v["title"], v["summary"]) for k, v in titles.items()
        }
        s.fits("reader list")
        for entry_id, article in titles.items():
            page.locator(f'a[id="link-{entry_id}"]').click()
            expect(page.get_by_role("heading", name=article["title"])).to_be_visible()
            expect(page.locator("main")).to_contain_text(article["summary"])
            expect(page.locator("main")).to_contain_text(article["detail"])
            # With a question, the commentary waits for the answer.
            for field in ("explanation", "focus", "discussion"):
                shown = expect(page.locator("main"))
                if questions[entry_id]:
                    shown.not_to_contain_text(article[field])
                else:
                    shown.to_contain_text(article[field])
            choices = page.locator("main input[type=radio]")
            expect(choices).to_have_count(6 if questions[entry_id] else 0)
            s.fits(f"reader {entry_id[:4]}")
            page.go_back()
            expect(page.locator(".story-card")).to_have_count(3)
        # The question that was not approved again is not in the answer at all.
        st, detail = harness.api("GET", f"/api/v1/news/{ID_REAPP}")
        assert (st, detail["kind"]) == (200, "article")
        assert REAPP_QUESTION["situation"] not in json.dumps(detail, ensure_ascii=False)
        assert harness.api("GET", f"/api/v1/news/{ID_TARGET}")[1]["kind"] == "exercise"
        assert harness.api("GET", f"/api/v1/news/{ID_OTHER}")[0] == 404
        s.finish()
    finally:
        harness.close()


def target_change_check(browser, out: Path, width: int) -> None:
    """What the real API refuses after the offer was shown, and a withdrawal while waiting."""
    s = _TargetScreen(browser, out, width)
    page, harness = s.page, s.harness
    name = "この版を再承認"

    def before_the_decision(change) -> None:
        """After the screen's own last check and before the API receives the decision."""
        page.route("**/api/admin/decision", lambda r: (change(), r.fallback()), times=1)

    def issue_is_final() -> None:
        # As if the issue of that day had been saved already, so the next day comes first.
        scoped, clock, permit = harness.session()
        saved = dict(grant=permit.grant, ids=[], seals=[], at=1, pending=0)
        saved.update(pk="ISSUE", sk=str(clock.now().date()), target=scoped.target)
        scoped.commit(saved)

    try:
        s.approve_all()
        s.change_target()

        # Changed before the button is pressed: nothing is sent.
        row = s.draft(WARN_ARTICLE["title"])
        s.judge(row)
        before = s.stored(ID_WARN)
        issue_is_final()
        after = s.stored(ID_WARN)
        assert after["reapproval"]["first_day"] > before["reapproval"]["first_day"]
        sent = len(s.decisions())
        row.get_by_role("button", name=name, exact=True).click()
        expect(
            page.get_by_text("再承認を送信していません。もう一度確認してください。")
        ).to_be_visible()
        assert len(s.decisions()) == sent and s.stored(ID_WARN) == after
        expect(row.get_by_role("region", name="承認する内容")).to_contain_text(
            after["reapproval"]["first_day"]
        )
        expect(row.get_by_role("checkbox")).not_to_be_checked()
        expect(row.get_by_role("button", name=name, exact=True)).to_be_disabled()

        # Another screen approves first, between that check and the decision: a real 409.
        def other_screen() -> None:
            offer = s.stored(ID_WARN)
            body = dict(
                id=ID_WARN,
                version=offer["version"],
                action="approve",
                reason="別の画面での架空の再承認",
                confirmed=True,
                confirmed_article_format="six",
                reapproval_confirmation=offer["reapproval"]["confirmation"],
                warning_reviews=[
                    dict(id=w["id"], decision="ok") for w in offer["reapproval"]["warnings"]
                ],
            )
            assert harness.api("POST", "/api/admin/decision", body=body)[0] == 200

        s.judge(row)
        before_the_decision(other_screen)
        row.get_by_role("button", name=name, exact=True).click()
        conflict = "状態が変わりました。最新の情報に更新してから操作してください。"
        expect(page.get_by_text(conflict)).to_be_visible()
        refused = s.decisions()[-1]
        assert (refused["status"], refused["data"]) == (409, dict(code="CHECK_REQUIRED"))
        item = s.stored(ID_WARN)
        assert item["version"] == after["version"] + 1 and item["publication_day"]
        s.fits("conflict")

        # Withdrawn while waiting, without judging or confirming anything again.
        s.refresh()
        row = s.draft(OTHER_ARTICLE["title"])
        row.get_by_label("判断の理由").fill("架空の取り下げ理由")
        sent_body = s.press(row, "取り下げ")
        assert sent_body["action"] == "hide" and "reapproval_confirmation" not in sent_body
        assert s.stored(ID_OTHER)["state"] == "HIDDEN"

        # The time to approve passes between that check and the decision.
        row = s.draft(TARGET_V2_ARTICLE["title"])
        row.get_by_role("checkbox", name="議論の問いを確認しました").check()
        before = s.stored(ID_TARGET)
        before_the_decision(lambda: harness.move(6, 46))
        row.get_by_role("button", name="記事と設問を再承認", exact=True).click()
        expect(page.get_by_text(conflict)).to_be_visible()
        assert s.decisions()[-1]["status"] == 409
        item = s.stored(ID_TARGET)
        assert "reapproval" not in item and item["version"] == before["version"]
        s.refresh()
        expect(page.get_by_role("button", name="記事と設問を再承認", exact=True)).to_have_count(0)
        s.fits("closed")
        s.finish()
    finally:
        harness.close()


def target_counts_check(browser, out: Path, width: int) -> None:
    """The server's counts and the two places that show them, for the same answer."""

    def counts(s, drafts, approved, questions, pending, reviewed, **shown) -> None:
        """`shown` holds the drafts in each group of the list, and the ones to be published."""
        page = s.page
        s.refresh()
        desk = [e for e in s.api_log if e["path"] == "/api/admin/desk"][-1]["data"]
        today = s.harness.session()[1].now().date().isoformat()
        (day,) = [d for d in desk["insights"]["days"] if d["day"] == today]
        keys = ("drafts", "approved", "approved_questions", "pending", "reviewed")
        found = [day[k] for k in keys]
        assert found == [drafts, approved, questions, pending, reviewed], found
        for bucket, label in dict(
            ready="確認待ち", published="掲載", history="非掲載", all="すべて"
        ).items():
            number = _bucket_button(page, label).locator("b")
            expect(number).to_have_text(str(shown.get(bucket, 0)))
        places = page.locator('dl[aria-label="掲載状態の集計"] > div')
        expect(places.filter(has_text="掲載待ち")).to_contain_text(f"{shown.get('waiting', 0)}件")
        expect(places.filter(has_text="掲載中")).to_contain_text(f"{shown.get('live', 0)}件")

        menu = page.get_by_role("group", name="運営メニュー")
        menu.get_by_role("button", name="運転実績", exact=True).click()
        review = page.locator("#insights-stage-review dl > div")
        for label, value in (
            ("確認待ち", pending),
            ("承認済み（掲載済みを含む）", approved),
            ("この配信分の原稿", drafts),
        ):
            row = review.filter(has=page.get_by_text(label, exact=True))
            expect(row.locator("dd")).to_have_text(f"{value} 件")
        work = page.locator("#insights-ops")
        expect(work).to_contain_text(f"確認した原稿{reviewed} 件")
        if reviewed:
            expect(work).to_contain_text(f"設問承認率{100 * questions:.1f}%（{questions}/1）")
        s.fits("performance")
        menu.get_by_role("button", name="原稿", exact=True).click()

    def approve_one(s) -> None:
        counts(s, 2, 0, 0, 2, 0, ready=2, all=2)
        row = s.draft(REAPP_V1_ARTICLE["title"])
        row.get_by_role("checkbox", name="議論の問いを確認しました").check()
        s.press(row, "記事と設問を承認")
        counts(s, 2, 1, 1, 1, 1, ready=1, published=1, waiting=1, all=2)
        s.change_target()
        counts(s, 2, 0, 0, 2, 1, ready=2, all=2)

    # Approved again without its question, then published.
    s = _TargetScreen(browser, out, width, PairHarness)
    try:
        approve_one(s)
        row = s.draft(REAPP_V1_ARTICLE["title"])
        row.get_by_role("checkbox", name="議論の問いを確認しました").check()
        s.press(row, "記事のみ再承認")
        counts(s, 2, 1, 0, 1, 1, ready=1, published=1, waiting=1, all=2)
        assert s.harness.publish()["ids"] == [ID_REAPP]
        counts(s, 2, 1, 0, 1, 1, ready=1, published=1, live=1, all=2)
        s.finish()
    finally:
        s.harness.close()

    # Too late to approve again: neither approved nor waiting for anyone.
    s = _TargetScreen(browser, out, width, PairHarness)
    try:
        approve_one(s)
        s.harness.move(6, 46)
        counts(s, 2, 0, 0, 1, 1, ready=1, history=1, all=2)
        s.show("非掲載")
        row = s.draft(REAPP_V1_ARTICLE["title"])
        expect(row).to_contain_text("掲載候補なし")
        row.get_by_label("判断の理由").fill("架空の取り下げ理由")
        s.press(row, "取り下げ")
        counts(s, 2, 0, 0, 1, 1, ready=1, history=1, all=2)
        s.finish()
    finally:
        s.harness.close()


# ---------------------------------------------------------------------------
# 11. Step 4: Negative self-checks (inject individual defects into snapshot copy)
# ---------------------------------------------------------------------------


def verify_negative_self_checks(base_snapshot: dict[str, Any], expected: dict[str, Any]) -> None:
    def inject(name: str, expected_screen: str, expected_field: str, mutate) -> None:
        mutated = deepcopy(base_snapshot)
        mutate(mutated)
        try:
            compare_snapshot(mutated, expected)
        except ConsistencyMismatch as exc:
            if (exc.screen, exc.field) != (expected_screen, expected_field):
                raise AssertionError(
                    f"negative {name} raised wrong location: "
                    f"expected ({expected_screen}, {expected_field}), got ({exc.screen}, {exc.field}): {exc}"
                ) from exc
        else:
            raise AssertionError(f"negative {name} was NOT detected!")

    c0, c1 = TARGET_V2_QUESTION["choices"][0], TARGET_V2_QUESTION["choices"][1]

    # 1. Text tampering
    inject(
        "tamper_reader_target_explanation",
        "reader.target",
        "explanation",
        lambda s: s["reader_target"].__setitem__(
            "explanation", s["reader_target"]["explanation"].replace("仮定Y", "仮定W")
        ),
    )
    inject(
        "tamper_admin_target_focus",
        "admin.target",
        "focus",
        lambda s: s["admin_target"].__setitem__("focus", s["admin_target"]["focus"] + "（改変）"),
    )
    inject(
        "tamper_reader_other_source_url",
        "reader.other",
        "sources",
        lambda s: s["reader_other"]["sources"][0].__setitem__(
            "url", "https://arxiv.org/abs/2612.99999v1"
        ),
    )

    # 2. v1 contamination
    inject(
        "leak_v1_into_reader_target_explanation",
        "reader.target",
        "explanation",
        lambda s: s["reader_target"].__setitem__(
            "explanation", s["reader_target"]["explanation"] + V1_MARKER
        ),
    )
    inject(
        "leak_v1_into_reader_target_focus",
        "reader.target",
        "focus",
        lambda s: s["reader_target"].__setitem__("focus", s["reader_target"]["focus"] + V1_MARKER),
    )

    # 3. Cross-article contamination
    inject(
        "leak_other_into_reader_target_explanation",
        "reader.target",
        "explanation",
        lambda s: s["reader_target"].__setitem__("explanation", OTHER_ARTICLE["explanation"]),
    )
    inject(
        "leak_target_into_reader_other_explanation",
        "reader.other",
        "explanation",
        lambda s: s["reader_other"].__setitem__("explanation", TARGET_V2_ARTICLE["explanation"]),
    )

    # 4. Choice-condition mismatch (same strings, swapped association)
    def swap_conditions(mapping: dict[str, str]) -> None:
        mapping[c0], mapping[c1] = mapping[c1], mapping[c0]

    inject(
        "swap_reader_target_choice_conditions",
        "reader.target",
        "choices_to_conditions",
        lambda s: swap_conditions(s["reader_target"]["choices_to_conditions"]),
    )
    inject(
        "swap_admin_target_choice_conditions",
        "admin.target",
        "choices_to_conditions",
        lambda s: swap_conditions(s["admin_target"]["choices_to_conditions"]),
    )

    # 5. Missing/empty field must NOT be absorbed by normalization
    inject(
        "empty_reader_target_explanation",
        "reader.target",
        "explanation",
        lambda s: s["reader_target"].__setitem__("explanation", ""),
    )

    # 6. Incorrect correct-answer display on wrong-answer retry
    inject(
        "wrong_retry_correct_choice_mismatch",
        "reader.target",
        "wrong_retry.correct_choice",
        lambda s: s["reader_target"].__setitem__("wrong_retry_correct_choice", c1),
    )

    # 7. Reader list card swaps & tampering
    def swap_list_summaries(rl: dict[str, dict[str, str]]) -> None:
        rl[ID_TARGET]["summary"], rl[ID_OTHER]["summary"] = (
            rl[ID_OTHER]["summary"],
            rl[ID_TARGET]["summary"],
        )

    def swap_list_cards(rl: dict[str, dict[str, str]]) -> None:
        rl[ID_TARGET], rl[ID_OTHER] = rl[ID_OTHER], rl[ID_TARGET]

    inject(
        "swap_reader_list_target_other_summary",
        "reader.list.target",
        "summary",
        lambda s: swap_list_summaries(s["reader_list"]),
    )
    inject(
        "swap_reader_list_target_other_cards",
        "reader.list.target",
        "title",
        lambda s: swap_list_cards(s["reader_list"]),
    )
    inject(
        "tamper_reader_list_other_source",
        "reader.list.other",
        "source",
        lambda s: s["reader_list"][ID_OTHER].__setitem__("source", "偽出典"),
    )

    # 8. History edition mismatch, pre-answer hidden DOM leak, extra source/evidence, reasons & choice count
    inject(
        "tamper_admin_target_history_edition",
        "admin.target",
        "history",
        lambda s: s["admin_target"]["history"].__setitem__(0, (2, "却下")),
    )
    inject(
        "leak_condition_into_pre_dom_expanded_text",
        "reader.target.pre_answer_dom",
        "condition",
        lambda s: s["reader_target"]["pre_dom_expanded"].__setitem__(
            "text_content",
            s["reader_target"]["pre_dom_expanded"]["text_content"]
            + TARGET_V2_QUESTION["conditions"][0],
        ),
    )
    inject(
        "leak_condition_into_pre_dom_expanded_html",
        "reader.target.pre_answer_dom",
        "condition",
        lambda s: s["reader_target"]["pre_dom_expanded"].__setitem__(
            "outer_html",
            s["reader_target"]["pre_dom_expanded"]["outer_html"]
            + f'<div data-cond="{TARGET_V2_QUESTION["conditions"][0]}"></div>',
        ),
    )
    inject(
        "pre_answer_outcome_present",
        "reader.target.pre_answer_dom",
        "outcome_count",
        lambda s: s["reader_target"].__setitem__("pre_outcome_count", 1),
    )
    inject(
        "append_extra_reader_target_source",
        "reader.target",
        "sources",
        lambda s: s["reader_target"]["sources"].append(
            dict(
                issuer="別稿出典",
                kind_label="研究論文",
                published="2026-12-17",
                url="https://arxiv.org/abs/2612.88888v1",
            )
        ),
    )
    inject(
        "append_extra_admin_evidence_source",
        "admin.target",
        "evidence_sources",
        lambda s: s["admin_target"]["evidence_sources"].append(
            dict(issuer="別稿根拠", url="https://arxiv.org/abs/2612.88888v1")
        ),
    )
    inject(
        "tamper_reader_target_third_reason",
        "reader.target",
        "reasons",
        lambda s: s["reader_target"]["reasons"].__setitem__(
            s["reader_target"]["reasons"].index(TARGET_V2_QUESTION["reasons"][2]),
            TARGET_V2_QUESTION["reasons"][2] + "（改変）",
        ),
    )
    inject(
        "tamper_admin_target_third_reason",
        "admin.target",
        "reasons",
        lambda s: s["admin_target"]["reasons"].__setitem__(
            s["admin_target"]["reasons"].index(TARGET_V2_QUESTION["reasons"][2]),
            TARGET_V2_QUESTION["reasons"][2] + "（改変）",
        ),
    )
    inject(
        "append_extra_reader_target_choice",
        "reader.target",
        "choices.count",
        lambda s: s["reader_target"]["choices"].append("余分な選択肢"),
    )


def verify_reapproval_negative_self_checks(
    base_snapshot: dict[str, Any], expected: dict[str, Any]
) -> None:
    def inject(name: str, expected_screen: str, expected_field: str, mutate) -> None:
        mutated = deepcopy(base_snapshot)
        mutate(mutated)
        try:
            compare_reapproval_snapshot(mutated, expected)
        except ConsistencyMismatch as exc:
            if (exc.screen, exc.field) != (expected_screen, expected_field):
                raise AssertionError(
                    f"negative {name} raised wrong location: "
                    f"expected ({expected_screen}, {expected_field}), "
                    f"got ({exc.screen}, {exc.field}): {exc}"
                ) from exc
        else:
            raise AssertionError(f"negative {name} was NOT detected!")

    c0, c1 = REAPP_QUESTION["choices"][0], REAPP_QUESTION["choices"][1]

    inject(
        "reapp_leak_v1_into_reader_explanation",
        "reader.reapproval",
        "explanation",
        lambda s: s["reader_target"].__setitem__(
            "explanation", s["reader_target"]["explanation"] + REAPP_V1_MARKER
        ),
    )
    inject(
        "reapp_tamper_reader_list_title",
        "reader.list.reapproval",
        "title",
        lambda s: s["reader_list"][ID_REAPP].__setitem__("title", "改変された見出し"),
    )

    def swap_conditions(mapping: dict[str, str]) -> None:
        mapping[c0], mapping[c1] = mapping[c1], mapping[c0]

    inject(
        "reapp_swap_choice_conditions",
        "reader.reapproval",
        "choices_to_conditions",
        lambda s: swap_conditions(s["reader_target"]["choices_to_conditions"]),
    )
    inject(
        "reapp_tamper_pre_history_edition",
        "admin.reapproval",
        "history",
        lambda s: s["admin_target"]["history"].__setitem__(1, (2, "原稿修正")),
    )
    inject(
        "reapp_tamper_post_history_edition",
        "admin.reapproval.post",
        "history",
        lambda s: s["admin_post_history"].__setitem__(2, (1, "記事・設問承認")),
    )
    inject(
        "reapp_leak_condition_into_pre_dom_expanded_text",
        "reader.reapproval.pre_answer_dom",
        "condition",
        lambda s: s["reader_target"]["pre_dom_expanded"].__setitem__(
            "text_content",
            s["reader_target"]["pre_dom_expanded"]["text_content"]
            + REAPP_QUESTION["conditions"][0],
        ),
    )
    inject(
        "reapp_leak_condition_into_pre_dom_expanded_html",
        "reader.reapproval.pre_answer_dom",
        "condition",
        lambda s: s["reader_target"]["pre_dom_expanded"].__setitem__(
            "outer_html",
            s["reader_target"]["pre_dom_expanded"]["outer_html"]
            + f'<div data-cond="{REAPP_QUESTION["conditions"][0]}"></div>',
        ),
    )
    inject(
        "reapp_append_extra_reader_source",
        "reader.reapproval",
        "sources",
        lambda s: s["reader_target"]["sources"].append(
            dict(
                issuer="別稿出典",
                kind_label="研究論文",
                published="2026-12-17",
                url="https://arxiv.org/abs/2612.77777v1",
            )
        ),
    )
    inject(
        "reapp_tamper_third_reason",
        "reader.reapproval",
        "reasons",
        lambda s: s["reader_target"]["reasons"].__setitem__(
            s["reader_target"]["reasons"].index(REAPP_QUESTION["reasons"][2]),
            REAPP_QUESTION["reasons"][2] + "（改変）",
        ),
    )


def main() -> int:
    default_out = Path(__file__).resolve().parents[1] / "out"
    if len(sys.argv) == 1:
        out = default_out
    elif len(sys.argv) == 2:
        out = Path(sys.argv[1]).resolve()
    else:
        print(
            "Usage: PYTHONPATH=src uv run --offline --with playwright python "
            "web/tests/verify_admin_reader_consistency_40.py [web/out]",
            file=sys.stderr,
        )
        return 2
    if not (out / "index.html").is_file():
        print(f"Missing built export: {out / 'index.html'}", file=sys.stderr)
        return 2

    # Step 1: Pre-flight smoke checks on real Desk / DailyShelf / Reader
    verify_preflight_smoke()
    print(
        "preflight_smoke OK (pre-rewritten display scenario: target v1->v2 + other, "
        "LIVE_ENABLED=false)"
    )
    verify_reapproval_preflight()
    print(
        "reapproval_preflight OK (approve_v1 -> edit -> revision.recheck -> approve_both -> "
        "publish, LIVE_ENABLED=false)"
    )

    # Step 2: Positive browser checks (320px/1180px) and publish-time gate checks
    last_result: dict[str, Any] | None = None
    last_reapp_result: dict[str, Any] | None = None
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-background-networking", "--no-proxy-server"],
        )
        try:
            for width in (320, 1180):
                last_result = run_browser_check(browser, out, width)
                print(f"admin_reader_consistency_40 {width}px OK")
            verify_reapproval_publish_gates(browser, out)
            print("reapproval_publish_gates OK (RECHECK=0 published, READY=0 published)")
            for width in (320, 1180):
                last_reapp_result = run_reapproval_browser_check(browser, out, width)
                print(f"reapproval_consistency_40 {width}px OK")
            for width in (320, 1180):
                run_state_check(browser, out, width)
                print(f"run_states_40 {width}px OK")
            for width in (320, 1180):
                target_flow_check(browser, out, width)
                print(f"target_flow_40 {width}px OK")
                target_change_check(browser, out, width)
                print(f"target_change_40 {width}px OK")
                target_counts_check(browser, out, width)
                print(f"target_counts_40 {width}px OK")
        finally:
            browser.close()

    assert last_result is not None and last_reapp_result is not None
    # Step 3: Negative self-checks on copies of extracted snapshots
    verify_negative_self_checks(last_result["snapshot"], last_result["expected"])
    print("negative_self_checks OK (23 injected defects caught at exact screen/field)")
    verify_reapproval_negative_self_checks(
        last_reapp_result["snapshot"], last_reapp_result["expected"]
    )
    print("reapproval_negative_self_checks OK (9 injected defects caught at exact screen/field)")

    assert not _PYTHON_NET_VIOLATIONS, (
        f"Python external network violations: {_PYTHON_NET_VIOLATIONS}"
    )
    print("CONSISTENCY_40_ALL_OK widths=320,1180 external_net_violations=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
