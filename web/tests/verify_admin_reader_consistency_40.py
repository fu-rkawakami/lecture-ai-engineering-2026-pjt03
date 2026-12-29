"""Offline end-to-end consistency check between Admin review and Reader detail (Refs #40).

Standalone test verifying the real backend projection path:
  moto.mock_aws() + OperationsLedger("early") + shared_run + api.dispatch
  -> Admin UI (DailyReview, READY v1->v2 and separate article draft)
  -> approval via Admin UI (`approve_both` / `approve`)
  -> real `Desk.publish()`
  -> Reader UI (list card, pre-answer isolation, post-answer exercise, article detail)

No product code, contracts, CI, or existing tests are modified.
Zero external network access and zero real AWS usage:
- Strips ambient AWS_* and proxy environment variables BEFORE importing boto3/moto/pjt03.
- Forces AWS_EC2_METADATA_DISABLED=true, /dev/null config/credentials, and dummy keys.
- Blocks non-loopback Python sockets from before initialization until script exit.
- Aborts non-loopback browser requests and fails if any violation occurs.
- Runs with LIVE_ENABLED=false after initial synthetic setup.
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

_PROXY_AND_AWS_PREFIXES = ("AWS_", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")
for _env_key in list(os.environ):
    if _env_key.upper().startswith(_PROXY_AND_AWS_PREFIXES):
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

from pjt03.adapters.dynamo import Conflict, Store, test_client  # noqa: E402
from pjt03.common.clock import JST, FixtureClock, millis  # noqa: E402
from pjt03.common.config import Hold, OperationsLedger  # noqa: E402
from pjt03.daily import early, quality  # noqa: E402
from pjt03.daily.approval import proof_binding  # noqa: E402
from pjt03.daily.desk import Desk, minute  # noqa: E402
from pjt03.daily.scope import exclusions  # noqa: E402
from pjt03.editorial.paper_pilot import TERMS  # noqa: E402
from pjt03.operations import api, manual, runtime, shared_run  # noqa: E402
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
OTHER_SOURCE = dict(
    issuer="arXiv",
    kind="research",
    kind_label="研究論文",
    url="https://arxiv.org/abs/2612.90002v1",
    version="2612.90002v1",
    original_title="Synthetic Monitoring Design Memo v1",
    facts=["架空出典Bの事実1：週次の分布確認で異常検知と差し戻し率を記録した。"],
)


def _independent_expectations(target_pub_date: str, other_pub_date: str) -> dict[str, Any]:
    """Build expectations strictly from fixed test input constants."""
    choice_to_condition = dict(
        zip(TARGET_V2_QUESTION["choices"], TARGET_V2_QUESTION["conditions"], strict=True)
    )
    ans_choice_idx, ans_reason_idx = TARGET_V2_QUESTION["answer"]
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
            choices_to_conditions=choice_to_condition,
            correct_choice=TARGET_V2_QUESTION["choices"][ans_choice_idx],
            correct_reason=TARGET_V2_QUESTION["reasons"][ans_reason_idx],
            wrong_choice=TARGET_V2_QUESTION["choices"][1],
            wrong_reason=TARGET_V2_QUESTION["reasons"][1],
            rationale=TARGET_V2_QUESTION["rationale"],
            source=dict(
                issuer=TARGET_SOURCE["issuer"],
                kind_label=TARGET_SOURCE["kind_label"],
                published=target_pub_date,
                url=TARGET_SOURCE["url"],
            ),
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
            source=dict(
                issuer=OTHER_SOURCE["issuer"],
                kind_label=OTHER_SOURCE["kind_label"],
                published=other_pub_date,
                url=OTHER_SOURCE["url"],
            ),
            v1_marker=V1_MARKER,
            target_marker=V2_MARKER,
            target_explanation=TARGET_V2_ARTICLE["explanation"],
        ),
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
        UNTIL=early.STOP.isoformat(),
        API_ID=API_ID,
        CLIENT_ID=CLIENT_ID,
        OWNER_SUB=OWNER_SUB,
        ISSUER=ISSUER,
        LIVE_ENABLED="false",
        PROBE_ROLE="job",
        ACCOUNT_ID="000000000000",
    )


def _dispatch_api(
    store: Store,
    clock: FixtureClock,
    method: str,
    path: str,
    query: str = "",
    body: dict[str, Any] | None = None,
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
        headers={"content-type": "application/json"},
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


class Harness:
    """Isolated offline harness backed by real moto DynamoDB, Desk, DailyShelf, and Reader."""

    def __init__(self) -> None:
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
            records = dict(development=[{"canonical_url": "https://arxiv.org/abs/2612.00001"}])
            reg = dict(
                permit=dict(
                    policy_id=early.POLICY_ID,
                    purpose="early",
                    source=early.SOURCE_ID,
                    basis=TERMS,
                    expires_at=early.STOP.isoformat(),
                    fetch=True,
                    metadata=True,
                    retain_abstract=True,
                    openai_paid=True,
                    google_paid=True,
                    aws_web=True,
                    limit_micro_usd=4_000_000,
                    excluded_event_ids=exclusions(records, "early")["excluded_event_ids"],
                ),
                prior=dict(blocked=False, active=False, next_allowed_at=0, retry_at=0),
                exclusions=records,
            )
            runtime.install(self.store, self.clock.at, reg)
            # Enable only for the single runtime.toggle setup call, then immediately disable.
            os.environ["LIVE_ENABLED"] = "true"
            try:
                runtime.toggle(self.store, self.clock.at, dict(enabled=True, revision=1))
            finally:
                os.environ["LIVE_ENABLED"] = "false"
            assert os.environ["LIVE_ENABLED"] == "false"
            assert runtime.live() is False

            shared_run.start(self.store, self.clock, OWNER_SUB)
            run = manual.current(self.store, self.clock, OWNER_SUB)
            scoped, sim_clock, permit = shared_run.session(run)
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
            scoped.commit(dict(pk="NIGHT", sk=day.isoformat(), state="DONE", grant=permit.grant))
            # Move v1 (never approved, never published) to REJECTED (version 1 -> 2), then rewrite to READY v2 (version 2 -> 3, edition 2).
            desk.decide(ID_TARGET, 1, "reject", "v1改稿前の差し戻し")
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
                article=deepcopy(OTHER_ARTICLE),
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
        except Exception:
            self._mock.stop()
            raise

    def close(self) -> None:
        self._mock.stop()

    def api(
        self, method: str, path: str, query: str = "", body: dict[str, Any] | None = None
    ) -> tuple[int, Any]:
        with self.lock:
            assert os.environ["LIVE_ENABLED"] == "false"
            assert runtime.live() is False
            return _dispatch_api(self.store, self.clock, method, path, query, body)

    def publish(self) -> dict[str, Any]:
        with self.lock:
            assert os.environ["LIVE_ENABLED"] == "false"
            run = manual.current(self.store, self.clock, OWNER_SUB)
            shared_run.move(run, minute(run.day, 7))
            run = manual.current(self.store, self.clock, OWNER_SUB)
            return Desk(*shared_run.session(run)).publish()


# ---------------------------------------------------------------------------
# 5. Step 1: Pre-flight real Desk / DailyShelf / Reader smoke check
# ---------------------------------------------------------------------------


def verify_preflight_smoke() -> None:
    """Confirm real Desk -> DailyShelf -> Reader path for both articles before browser checks."""
    h = Harness()
    try:
        st, desk = h.api("GET", "/api/admin/desk")
        assert st == 200, f"preflight desk status={st} body={desk}"
        assert desk["settings_snapshot"]["live"] is False, "LIVE_ENABLED leaked into snapshot"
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
                id=ID_TARGET, version=3, action="approve_both", reason="疎通承認", confirmed=True
            ),
        )
        assert st == 200
        st, _ = h.api(
            "POST",
            "/api/admin/decision",
            body=dict(id=ID_OTHER, version=1, action="approve", reason="疎通承認", confirmed=True),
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
            status, data = harness.api(method, u.path, u.query, body)
            entry: dict[str, Any] = dict(
                method=method, path=u.path, query=u.query, status=status, data=data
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


def _extract_admin_target(page, row) -> dict[str, Any]:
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
    assert copy_pairs is not None, "admin target copy section not found"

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
    assert m_c and m_r, f"unexpected admin question headings: {q_data}"
    correct_choice = q_data["choices"][int(m_c.group(1)) - 1]["choice"]
    correct_reason = q_data["reasons"][int(m_r.group(1)) - 1]
    choices_to_conditions = {
        _norm_ws(item["choice"]): _norm_ws(item["condition"]) for item in q_data["choices"]
    }

    # Source section
    src_data = right.evaluate(
        """el => {
            const issuer = el.querySelector(':scope > strong')?.textContent ?? '';
            const spans = Array.from(el.querySelectorAll(':scope > span')).map(s => s.textContent ?? '');
            const link = el.querySelector(':scope > a');
            const evLink = el.querySelector('dl a');
            return {
                issuer,
                kind_raw: spans[0] ?? '',
                date_raw: spans[1] ?? '',
                url: link?.getAttribute('href') ?? '',
                ev_issuer: evLink?.textContent ?? '',
                ev_url: evLink?.getAttribute('href') ?? '',
            };
        }"""
    )

    # Previous diff & history
    prev_summary = row.locator("summary", has_text="改稿前の原稿と比較")
    prev_summary.click()
    prev_text = _norm_ws(prev_summary.locator("xpath=..").inner_text())
    hist_summary = row.locator("summary", has_text="判断の履歴")
    hist_summary.click()
    hist_text = _norm_ws(hist_summary.locator("xpath=..").inner_text())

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
        choices_to_conditions=choices_to_conditions,
        correct_choice=_norm_ws(correct_choice),
        correct_reason=_norm_ws(correct_reason),
        rationale=_norm_ws(q_data["rationale"]),
        source=dict(
            issuer=_norm_ws(src_data["issuer"]),
            kind_label=_norm_source_kind_block("admin.target", src_data["kind_raw"]),
            published=_strip_suffix(
                "admin.target", "sources.published", src_data["date_raw"], " 公開"
            ),
            url=src_data["url"],
            ev_issuer=_norm_ws(src_data["ev_issuer"]),
            ev_url=src_data["ev_url"],
        ),
        previous_text=prev_text,
        history_text=hist_text,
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
    src_data = right.evaluate(
        """el => {
            const issuer = el.querySelector(':scope > strong')?.textContent ?? '';
            const spans = Array.from(el.querySelectorAll(':scope > span')).map(s => s.textContent ?? '');
            const link = el.querySelector(':scope > a');
            return {
                issuer,
                kind_raw: spans[0] ?? '',
                date_raw: spans[1] ?? '',
                url: link?.getAttribute('href') ?? '',
            };
        }"""
    )
    return dict(
        byline=byline_text,
        title=_norm_ws(row.locator("summary strong").first.inner_text()),
        summary=_norm_ws(copy_pairs.get("要約", "")),
        explanation=_norm_ws(copy_pairs.get("解説", "")),
        discussion=_norm_ws(copy_pairs.get("議論の問い", "")),
        focus=_norm_ws(copy_pairs.get("着眼点", "")),
        has_question_details=left.locator("details").count() > 0,
        source=dict(
            issuer=_norm_ws(src_data["issuer"]),
            kind_label=_norm_source_kind_block("admin.other", src_data["kind_raw"]),
            published=_strip_suffix(
                "admin.other", "sources.published", src_data["date_raw"], " 公開"
            ),
            url=src_data["url"],
        ),
    )


def _extract_reader_source(page, screen: str) -> dict[str, str]:
    li = page.locator("footer.source ul li").first
    raw = li.evaluate(
        """el => {
            const issuer = el.querySelector('div strong')?.textContent ?? '';
            const divText = el.querySelector('div')?.textContent ?? '';
            const timeText = el.querySelector('div time')?.textContent ?? '';
            const url = el.querySelector('a')?.getAttribute('href') ?? '';
            return { issuer, divText, timeText, url };
        }"""
    )
    div_norm = _norm_ws(raw["divText"])
    m = re.search(r"（([^）]+)）", div_norm)
    if not m:
        raise ConsistencyMismatch(screen, "sources.kind", f"missing kind label in {div_norm!r}")
    return dict(
        issuer=_norm_ws(raw["issuer"]),
        kind_label=m.group(1).strip(),
        published=_strip_suffix(screen, "sources.published", raw["timeText"], " 公開"),
        url=raw["url"],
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


def _extract_reader_target_exercise(page, exp: dict[str, Any]) -> dict[str, Any]:
    title = _norm_ws(page.locator("#article-title").inner_text())
    summary = _norm_ws(page.locator(".abstract").inner_text())
    story_sections = page.locator(".story-body section").evaluate_all(
        """els => els.map(s => ({
            heading: s.querySelector('h2')?.textContent?.trim() ?? '',
            text: s.querySelector('p')?.textContent ?? '',
        }))"""
    )
    sec_map = {s["heading"]: _norm_ws(s["text"]) for s in story_sections}
    source = _extract_reader_source(page, "reader.target")

    # Pre-answer DOM isolation check (before expanding quiz and after expanding quiz).
    pre_dom_collapsed = page.locator("main").inner_text()
    page.locator(".practice > summary").click()
    expect(page.locator(".quiz")).to_be_visible()
    pre_dom_expanded = page.locator("main").inner_text()

    situation = _norm_ws(page.locator(".quiz p.situation").inner_text())
    choice_opts = _read_option_map(page, "どの案を選びますか？")
    reason_opts = _read_option_map(page, "その理由は何ですか？")
    letter_to_choice = {o["label"]: _norm_ws(o["text"]) for o in choice_opts}

    # Select CORRECT answer by text (completely independent of A/B/C and 1/2/3 shuffle order).
    c_target = next(o for o in choice_opts if _norm_ws(o["text"]) == exp["correct_choice"])
    r_target = next(o for o in reason_opts if _norm_ws(o["text"]) == exp["correct_reason"])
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
            raise ConsistencyMismatch(
                "reader.target", "choices_to_conditions", f"unknown letter {letter!r}"
            )
        cond_text = _strip_prefix("reader.target", "choices_to_conditions", row["full"], letter)
        choices_to_conditions[letter_to_choice[letter]] = cond_text

    # Notes section: relation + explanation, discussion, collapsed -> expanded focus.
    notes_exp_full = _norm_ws(page.locator(".notes > p").nth(0).inner_text())
    notes_rel = _norm_ws(page.locator(".notes > p").nth(0).locator("strong").inner_text())
    notes_explanation = _strip_prefix("reader.target", "explanation", notes_exp_full, notes_rel)
    notes_discussion = _norm_ws(page.locator(".notes > p").nth(1).inner_text())
    notes_focus_summary = page.locator(".notes details summary", has_text="着眼点を見る")
    notes_focus_summary.click()
    notes_focus_p = page.locator(".notes details p")
    expect(notes_focus_p).to_be_visible()
    notes_focus = _norm_ws(notes_focus_p.inner_text())

    # Retry with WRONG answer by text to verify grading + displayed 正答 independently of order.
    page.get_by_role("button", name="もう一度解く").click()
    choice_opts_2 = _read_option_map(page, "どの案を選びますか？")
    reason_opts_2 = _read_option_map(page, "その理由は何ですか？")
    c_wrong = next(o for o in choice_opts_2 if _norm_ws(o["text"]) == exp["wrong_choice"])
    r_wrong = next(o for o in reason_opts_2 if _norm_ws(o["text"]) == exp["wrong_reason"])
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
        "reader.target",
        "wrong_retry.correct_choice",
        _strip_prefix(
            "reader.target",
            "wrong_retry.correct_choice",
            page.locator(".outcome .wrong").nth(0).locator("p").nth(1).inner_text(),
            "正答",
        ),
        "ABC",
    )
    wrong_reason_ans = _strip_choice_label(
        "reader.target",
        "wrong_retry.correct_reason",
        _strip_prefix(
            "reader.target",
            "wrong_retry.correct_reason",
            page.locator(".outcome .wrong").nth(1).locator("p").nth(1).inner_text(),
            "正答",
        ),
        "123",
    )

    return dict(
        title=title,
        summary=summary,
        detail=sec_map.get("詳しい内容", ""),
        example=sec_map.get("活用のイメージ架空の例", ""),
        significance=sec_map.get("注目する理由と注意点", ""),
        source=source,
        pre_dom_collapsed=pre_dom_collapsed,
        pre_dom_expanded=pre_dom_expanded,
        situation=situation,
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
    source = _extract_reader_source(page, "reader.other")
    return dict(
        title=title,
        summary=summary,
        relation=conn_rel,
        explanation=conn_exp,
        discussion=discussion,
        focus=focus,
        source=source,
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
    _assert_eq(
        "admin.target",
        "choices_to_conditions",
        at["choices_to_conditions"],
        t_exp["choices_to_conditions"],
    )
    _assert_eq(
        "admin.target",
        "sources",
        {k: at["source"][k] for k in ("issuer", "kind_label", "published", "url")},
        t_exp["source"],
    )
    _assert_eq(
        "admin.target",
        "evidence_sources.issuer",
        at["source"]["ev_issuer"],
        t_exp["source"]["issuer"],
    )
    _assert_eq(
        "admin.target", "evidence_sources.url", at["source"]["ev_url"], t_exp["source"]["url"]
    )
    _assert_present("admin.target", "previous_diff", at["previous_text"], t_exp["v1_marker"])
    _assert_present("admin.target", "history", at["history_text"], "v1")

    # --- Admin Other ---
    ao = snap["admin_other"]
    _assert_present("admin.other", "edition_label", ao["byline"], f"原稿 v{o_exp['edition']}")
    _assert_eq("admin.other", "has_question_details", ao["has_question_details"], False)
    for field in ("title", "summary", "explanation", "discussion", "focus"):
        _assert_eq("admin.other", field, ao[field], o_exp[field])
        _assert_absent("admin.other", field, ao[field], o_exp["v1_marker"])
        _assert_absent("admin.other", field, ao[field], o_exp["target_marker"])
    _assert_eq("admin.other", "sources", ao["source"], o_exp["source"])

    # --- Reader Target (exercise) ---
    rt = snap["reader_target"]
    for forbidden_name, forbidden_text in [
        ("explanation", t_exp["explanation"]),
        ("focus", t_exp["focus"]),
        ("discussion", t_exp["discussion"]),
        ("rationale", t_exp["rationale"]),
        ("v1_marker", t_exp["v1_marker"]),
        ("other_marker", t_exp["other_marker"]),
        *[("condition", c) for c in t_exp["choices_to_conditions"].values()],
    ]:
        _assert_absent(
            "reader.target.pre_answer_dom", forbidden_name, rt["pre_dom_collapsed"], forbidden_text
        )
        _assert_absent(
            "reader.target.pre_answer_dom", forbidden_name, rt["pre_dom_expanded"], forbidden_text
        )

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
    _assert_eq("reader.target", "sources", rt["source"], t_exp["source"])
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

    # --- Reader Other (article) ---
    ro = snap["reader_other"]
    for field in ("title", "summary", "relation", "explanation", "discussion", "focus"):
        _assert_eq("reader.other", field, ro[field], o_exp[field])
        _assert_absent("reader.other", field, ro[field], o_exp["v1_marker"])
        _assert_absent("reader.other", field, ro[field], o_exp["target_marker"])
    _assert_eq("reader.other", "sources", ro["source"], o_exp["source"])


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
        assert desk_pre["settings_snapshot"]["live"] is False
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
        target_row.get_by_label("判断の理由").fill("新版v2を承認")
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
        expect(page.locator(".story-card")).to_have_count(2)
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
        pre_api_dump = json.dumps(det_t_api, ensure_ascii=False)
        for leak_label, leak_value in [
            ("explanation", TARGET_V2_ARTICLE["explanation"]),
            ("focus", TARGET_V2_ARTICLE["focus"]),
            ("discussion", TARGET_V2_ARTICLE["discussion"]),
            ("rationale", TARGET_V2_QUESTION["rationale"]),
            ("v1_marker", V1_MARKER),
            ("other_marker", OTHER_MARKER),
            ("answer_key", '"answer"'),
            ("solution_key", '"solution"'),
            ("commentary_key", '"commentary"'),
            ("conditions_key", '"conditions"'),
            *[("condition", c) for c in TARGET_V2_QUESTION["conditions"]],
        ]:
            _assert_absent("reader.target.pre_answer_api", leak_label, pre_api_dump, leak_value)

        reader_target = _extract_reader_target_exercise(page, harness.expected["target"])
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
        assert re.fullmatch(r"[a-f0-9]{64}", det_o_api["article"]["entry_version"])
        reader_other = _extract_reader_other_article(page)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            f"{width}px reader other horizontal overflow"
        )

        # Confirm snapshot passes strict semantic comparison against independent expectations.
        snapshot = dict(
            admin_target=admin_target,
            admin_other=admin_other,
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


# ---------------------------------------------------------------------------
# 10. Step 4: Negative self-checks (inject individual defects into snapshot copy)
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
        lambda s: s["reader_other"]["source"].__setitem__(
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

    # Step 1: Pre-flight smoke check on real Desk / DailyShelf / Reader
    verify_preflight_smoke()
    print("preflight_smoke OK (Desk/DailyShelf/Reader, target v1->v2 + other, LIVE_ENABLED=false)")

    # Step 2-3: Positive browser checks at 320px and 1180px
    last_result: dict[str, Any] | None = None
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
        finally:
            browser.close()

    assert last_result is not None
    # Step 4: Negative self-checks on copies of extracted snapshots
    verify_negative_self_checks(last_result["snapshot"], last_result["expected"])
    print("negative_self_checks OK (11 injected defects caught at exact screen/field)")

    assert not _PYTHON_NET_VIOLATIONS, (
        f"Python external network violations: {_PYTHON_NET_VIOLATIONS}"
    )
    print("CONSISTENCY_40_ALL_OK widths=320,1180 external_net_violations=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
