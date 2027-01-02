"""Unit tests for Issue #191 offline course vector comparison and adoption gate.

100% fictional public text, fictional vectors, and in-memory SQLite only.
No private index, no network calls, no paid model APIs, and no ``src/`` changes.
"""

from __future__ import annotations

import json
import math
import sqlite3
from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def ev():
    import sys

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    return import_module("eval_course_vectors")


def _basis(dim: int, index: int, *, scale: float = 1.0) -> list[float]:
    vec = [0.0] * dim
    vec[index] = scale
    return vec


def _mix(dim: int, weights: dict[int, float]) -> list[float]:
    vec = [0.0] * dim
    for idx, val in weights.items():
        vec[idx] = val
    return vec


def _make_memory_index(
    ev,
    rows: list[tuple[str, str, list[float]]],
    *,
    schema_version: str = "2",
    course_slug: str = "aie-2026",
    hidden_rows: list[tuple[str, str, list[float]]] = (),
) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE index_meta(key TEXT, value TEXT);
        CREATE TABLE materials(id TEXT, course_slug TEXT, lecture_slug TEXT, visible INTEGER);
        CREATE TABLE blocks(id INTEGER PRIMARY KEY, material_id TEXT, content TEXT);
        CREATE TABLE chunks(id INTEGER PRIMARY KEY, block_id INTEGER, embedding BLOB);
        """
    )
    conn.execute("INSERT INTO index_meta VALUES ('schema_version', ?)", (schema_version,))
    for idx, (slug, content, vec) in enumerate(rows, 1):
        mat_id = f"mat-{idx}"
        conn.execute("INSERT INTO materials VALUES (?, ?, ?, 1)", (mat_id, course_slug, slug))
        conn.execute(
            "INSERT INTO blocks(id, material_id, content) VALUES (?, ?, ?)", (idx, mat_id, content)
        )
        conn.execute(
            "INSERT INTO chunks(id, block_id, embedding) VALUES (?, ?, ?)",
            (idx, idx, ev.encode_float32_blob(vec)),
        )
    offset = len(rows)
    for j, (slug, content, vec) in enumerate(hidden_rows, 1):
        idx = offset + j
        mat_id = f"hidden-{j}"
        conn.execute("INSERT INTO materials VALUES (?, ?, ?, 0)", (mat_id, course_slug, slug))
        conn.execute(
            "INSERT INTO blocks(id, material_id, content) VALUES (?, ?, ?)", (idx, mat_id, content)
        )
        conn.execute(
            "INSERT INTO chunks(id, block_id, embedding) VALUES (?, ?, ?)",
            (idx, idx, ev.encode_float32_blob(vec)),
        )
    conn.commit()
    return conn


def _fictional_catalog() -> dict[int, str]:
    topics = {
        1: "イントロダクション｜AI概論・システム設計",
        2: "プロンプト設計｜指示構成・出力形式",
        3: "構造化出力｜JSON検証・スキーマ制約",
        4: "検索拡張生成｜ベクトル検索・チャンク分割",
        5: "評価設計｜自動採点・オフライン検証",
        6: "エージェント｜ツール呼出・状態遷移",
        7: "安全性｜入力検証・権限分離",
        8: "運用監視｜コスト制御・障害復旧",
        9: "マルチモーダル｜画像認識・音声処理",
        10: "推論最適化｜量子化・蒸留",
        11: "データ基盤｜前処理・品質管理",
        12: "継続改善｜フィードバック・回帰試験",
        13: "総合演習｜架空プロダクト構築",
    }
    return topics


# ---------------------------------------------------------------------------
# 1. Input integrity validation (B-4) & truncation / L2 re-normalization
# ---------------------------------------------------------------------------


def test_vector_validation_rejects_nan_inf_zero_and_dim_mismatch(ev):
    for bad in (
        [],
        [0.0, 0.0, 0.0],
        [float("nan"), 1.0, 0.0],
        [float("inf"), 1.0, 0.0],
        [float("-inf"), 1.0, 0.0],
        [True, 1.0],
        ["1.0", 2.0],
    ):
        with pytest.raises(ValueError):
            ev.validate_vector(bad)

    with pytest.raises(ValueError, match="dimension mismatch"):
        ev.validate_vector([1.0, 0.0], expected_dim=3)

    # Non-finite tail must still be rejected even when target_dim slices only the prefix.
    with pytest.raises(ValueError, match="non-finite"):
        ev.truncate_and_normalize([1.0, 0.0, float("nan")], target_dim=2)

    # Zero-norm prefix after truncation must be rejected.
    with pytest.raises(ValueError, match="non-zero"):
        ev.truncate_and_normalize([0.0, 0.0, 5.0], target_dim=2)

    # Valid Matryoshka truncation (3072 -> 768 and 1024) re-normalizes prefix to unit norm.
    raw_3072 = [0.0] * 3072
    raw_3072[0] = 3.0
    raw_3072[1] = 4.0
    raw_3072[2000] = 99.0
    for target in (768, 1024):
        normed = ev.truncate_and_normalize(raw_3072, target_dim=target)
        assert len(normed) == target
        assert math.isclose(normed[0], 0.6, rel_tol=1e-6)
        assert math.isclose(normed[1], 0.8, rel_tol=1e-6)
        assert math.isclose(sum(x * x for x in normed), 1.0, rel_tol=1e-6)


def test_sqlite_loader_audit_counts_sha256_and_corrupt_rejection(ev, tmp_path):
    dim = 16
    rows = [
        ("common", "共通シラバス・受講案内", _basis(dim, 0)),
        ("lecture-01", "AI概論とシステム設計の架空教材", _basis(dim, 1)),
        ("lecture-01", "第1回の追加チャンク", _basis(dim, 1)),
        ("lecture-04", "ベクトル検索とチャンク分割の架空教材", _basis(dim, 4)),
    ]
    hidden = [("lecture-02", "非公開テキスト", _basis(dim, 2))]
    conn = _make_memory_index(ev, rows, hidden_rows=hidden)
    records, audit = ev.load_sqlite_index(conn)
    assert audit.schema_version == "2"
    assert audit.embedding_dim == dim
    assert audit.total_chunks == 4
    assert audit.counts_by_lecture == {"common": 1, "lecture-01": 2, "lecture-04": 1}
    assert len(audit.index_sha256) == 64
    assert all(r.lecture_slug != "lecture-02" for r in records)

    # File-backed SQLite verifies exact file SHA-256 and rejects mismatch.
    db_path = tmp_path / "fictional.sqlite"
    file_conn = sqlite3.connect(db_path)
    conn.backup(file_conn)
    file_conn.close()
    _, file_audit = ev.load_sqlite_index(db_path)
    assert len(file_audit.index_sha256) == 64
    _, verified = ev.load_sqlite_index(db_path, expected_sha256=file_audit.index_sha256)
    assert verified == file_audit
    with pytest.raises(ValueError, match="sha256 mismatch"):
        ev.load_sqlite_index(db_path, expected_sha256="0" * 64)

    # CLI main() prints JSON audit with no raw text.
    assert ev.main(["--index", str(db_path), "--expected-sha256", file_audit.index_sha256]) == 0

    # Centroid that cancels to zero-norm fails closed; incomplete 13-row catalog fails closed.
    cancel_recs = [
        ev.IndexRecord("lecture-01", 1, "a", (1.0, 0.0)),
        ev.IndexRecord("lecture-01", 1, "b", (-1.0, 0.0)),
    ]
    with pytest.raises(ValueError, match="non-zero"):
        ev.CentroidVectorSearcher(cancel_recs)
    with pytest.raises(ValueError, match="1 through 13"):
        ev.CatalogEmbeddingSearcher({i: _basis(16, i) for i in range(1, 13)})

    # Reject wrong schema_version, dimension mismatch, NaN, and zero vector in SQLite.
    with pytest.raises(ValueError, match="schema_version"):
        ev.load_sqlite_index(_make_memory_index(ev, rows, schema_version="1"))
    with pytest.raises(ValueError, match="dimension mismatch"):
        ev.load_sqlite_index(
            _make_memory_index(
                ev,
                [
                    ("lecture-01", "a", _basis(8, 0)),
                    ("lecture-02", "b", _basis(12, 1)),
                ],
            )
        )
    with pytest.raises(ValueError, match="non-finite"):
        ev.load_sqlite_index(_make_memory_index(ev, [("lecture-01", "a", [float("nan"), 1.0])]))
    with pytest.raises(ValueError, match="non-zero"):
        ev.load_sqlite_index(_make_memory_index(ev, [("lecture-01", "a", [0.0, 0.0, 0.0])]))


# ---------------------------------------------------------------------------
# 2. Four offline search methods + common/threshold/margin guards (B-1..B-3)
# ---------------------------------------------------------------------------


def test_four_methods_common_suppression_and_threshold_margin_boundaries(ev):
    # Use 3072-dim fictional vectors truncated to 768 dims (axis 0=common, axes 1..13=lectures 1..13).
    full_dim = 3072
    rows = [
        ("common", "共通シラバス 受講ルール 課題提出 連絡事項", _basis(full_dim, 0)),
        ("lecture-01", "AI概論 システム設計 アーキテクチャ", _basis(full_dim, 1)),
        ("lecture-02", "プロンプト設計 指示構成 出力形式", _basis(full_dim, 2)),
        ("lecture-03", "構造化出力 JSON検証 スキーマ制約", _basis(full_dim, 3)),
        # Lecture 4 has two chunks around axis 4 so centroid differs cleanly from single chunk.
        ("lecture-04", "検索拡張生成 ベクトル検索 チャンク分割", _mix(full_dim, {4: 0.9, 14: 0.4})),
        ("lecture-04", "類似度計算 コサイン類似度 検索精度", _mix(full_dim, {4: 0.9, 14: -0.4})),
        ("lecture-05", "評価設計 自動採点 オフライン検証", _basis(full_dim, 5)),
        ("lecture-06", "エージェント ツール呼出 状態遷移", _basis(full_dim, 6)),
        ("lecture-07", "安全性 入力検証 権限分離", _basis(full_dim, 7)),
        ("lecture-08", "運用監視 コスト制御 障害復旧", _basis(full_dim, 8)),
    ]
    conn = _make_memory_index(ev, rows)
    records, _ = ev.load_sqlite_index(conn)
    catalog = _fictional_catalog()
    policy = ev.SearchPolicy(
        target_dim=768, min_score=0.40, medium_score=0.55, strong_score=0.75, min_margin=0.08
    )

    def mock_embed(text: str) -> list[float]:
        for lec, desc in catalog.items():
            if text == desc:
                return _basis(full_dim, lec)
        return _basis(full_dim, 15)

    lexical = ev.LexicalBaselineSearcher.from_records(records)
    truncated = ev.TruncatedVectorSearcher(records, policy=policy)
    centroid = ev.CentroidVectorSearcher(records, policy=policy)
    cat_emb = ev.CatalogEmbeddingSearcher.from_catalog(catalog, mock_embed, policy=policy)

    # Lecture 4 query matches cleanly across all 4 methods with public-only fields (no raw score/text).
    q4_text = "ベクトル検索 チャンク分割"
    q4_vec = _basis(full_dim, 4)
    for hint in (
        lexical.search(q4_text),
        truncated.search(q4_vec),
        centroid.search(q4_vec),
        cat_emb.search(q4_vec),
    ):
        assert hint.status == "候補あり" and hint.lecture == 4 and hint.strength == "強"
        pub = hint.to_public_dict()
        assert set(pub) == {"status", "lecture", "strength"}
        assert "score" not in pub and "content" not in pub

    # Centroid for lecture 4 cancels the +/-0.4 noise on axis 14, giving pure axis 4 unit vector!
    assert math.isclose(centroid.lecture_centroids[4][4], 1.0, rel_tol=1e-6)
    assert abs(centroid.lecture_centroids[4][14]) < 1e-6

    # B-3: When `common` is top-1, lexical / truncated / centroid MUST return 候補なし!
    assert lexical.search("共通シラバス 受講ルール 課題提出") == ev.NO_CANDIDATE
    assert truncated.search(_basis(full_dim, 0)) == ev.NO_CANDIDATE
    assert centroid.search(_basis(full_dim, 0)) == ev.NO_CANDIDATE

    # Method 4 (13-row catalog) covers lectures 9..13 without 1..8 index bias, whereas 1..8 index returns 候補なし!
    q10_vec = _basis(full_dim, 10)
    assert truncated.search(q10_vec) == ev.NO_CANDIDATE
    assert centroid.search(q10_vec) == ev.NO_CANDIDATE
    h10 = cat_emb.search(q10_vec)
    assert (h10.status, h10.lecture, h10.strength) == ("候補あり", 10, "強")

    # B-1 & B-2 exact threshold & margin boundaries in select_candidate:
    sel_policy = ev.SearchPolicy(
        min_score=0.40, medium_score=0.55, strong_score=0.75, min_margin=0.05
    )
    # Threshold boundary: 0.399 -> 候補なし, 0.400 -> 候補あり (弱), 0.55 -> 中, 0.75 -> 強.
    assert ev.select_candidate({1: 0.399}, sel_policy) == ev.NO_CANDIDATE
    assert ev.select_candidate({1: 0.40}, sel_policy) == ev.CandidateHint("候補あり", 1, "弱")
    assert ev.select_candidate({1: 0.55}, sel_policy) == ev.CandidateHint("候補あり", 1, "中")
    assert ev.select_candidate({1: 0.75}, sel_policy) == ev.CandidateHint("候補あり", 1, "強")

    # Margin boundary: gap 0.049 < 0.05 -> 候補なし; gap 0.051 >= 0.05 -> 候補あり.
    assert ev.select_candidate({1: 0.80, 2: 0.751}, sel_policy) == ev.NO_CANDIDATE
    assert ev.select_candidate({1: 0.80, 2: 0.749}, sel_policy) == ev.CandidateHint(
        "候補あり", 1, "強"
    )

    # Common runner-up within margin or tied -> 候補なし.
    assert ev.select_candidate({1: 0.80}, sel_policy, common_score=0.80) == ev.NO_CANDIDATE
    assert ev.select_candidate({1: 0.80}, sel_policy, common_score=0.76) == ev.NO_CANDIDATE
    assert ev.select_candidate({1: 0.80}, sel_policy, common_score=0.70) == ev.CandidateHint(
        "候補あり", 1, "強"
    )

    # run_offline_comparison emits JSON-serializable public-only report without leaking material text.
    secret_marker = "COURSE_SECRET_TEXT_SHOULD_NOT_LEAK"
    conn_secret = _make_memory_index(
        ev,
        [
            ("common", secret_marker, _basis(16, 0)),
            ("lecture-04", f"ベクトル検索 {secret_marker}", _basis(16, 4)),
        ],
    )
    report = ev.run_offline_comparison(
        conn_secret,
        catalog,
        [{"id": "q1", "text": "ベクトル検索", "vector": _basis(16, 4)}],
        embed_fn=lambda text: _basis(16, next((lec for lec, d in catalog.items() if d == text), 1)),
        policy=ev.SearchPolicy(target_dim=16, min_score=0.40, medium_score=0.55, strong_score=0.75),
    )
    dumped = json.dumps(report, ensure_ascii=False)
    assert secret_marker not in dumped
    assert set(report["methods"]) == {
        "lexical",
        "truncated_vector",
        "centroid_vector",
        "catalog_embedding",
    }
    assert report["methods"]["truncated_vector"]["q1"]["lecture"] == 4


# ---------------------------------------------------------------------------
# 3. Adoption gate (Issue #191 confirmed 4 conditions & exact boundaries)
# ---------------------------------------------------------------------------


def test_adoption_gate_all_four_conditions_and_exact_boundaries(ev):
    base = dict(
        dev_a_total=50,
        baseline_dev_a_correct=30,
        candidate_dev_a_correct=35,  # exact +5 net gain
        lectures_9_13_regressions=0,
        baseline_unrelated_fp=2,
        candidate_unrelated_fp=2,  # 0 increase
        trials=3,
        baseline_unstable=1,
        candidate_unstable=1,  # 0 increase
    )
    ok = ev.evaluate_adoption_gate(**base)
    assert ok.adopt is True and ok.reasons == ()
    assert ok.metrics["dev_a_net_gain"] == 5

    # Condition 1 boundary: +4 net gain fails, +5 passes.
    g_plus4 = ev.evaluate_adoption_gate(**(base | {"candidate_dev_a_correct": 34}))
    assert g_plus4.adopt is False and g_plus4.reasons == ("INSUFFICIENT_DEV_A_NET_GAIN",)

    # Condition 2 boundary: 1 regression in lectures 9..13 fails even with +10 net gain.
    g_reg = ev.evaluate_adoption_gate(
        **(base | {"candidate_dev_a_correct": 40, "lectures_9_13_regressions": 1})
    )
    assert g_reg.adopt is False and g_reg.reasons == ("LECTURES_9_13_REGRESSION",)

    # Condition 3 boundary: +1 false positive on unrelated articles fails; decrease (-1) passes.
    g_fp = ev.evaluate_adoption_gate(**(base | {"candidate_unrelated_fp": 3}))
    assert g_fp.adopt is False and g_fp.reasons == ("UNRELATED_FALSE_POSITIVE_INCREASE",)
    assert ev.evaluate_adoption_gate(**(base | {"candidate_unrelated_fp": 1})).adopt is True

    # Condition 4 boundary: +1 unstable item across 3 trials fails; decrease (-1) passes.
    g_inst = ev.evaluate_adoption_gate(**(base | {"candidate_unstable": 2}))
    assert g_inst.adopt is False and g_inst.reasons == ("TRIAL_INSTABILITY_INCREASE",)
    assert ev.evaluate_adoption_gate(**(base | {"candidate_unstable": 0})).adopt is True

    # Multiple failures report every unmet reason together.
    g_multi = ev.evaluate_adoption_gate(
        **(
            base
            | {
                "candidate_dev_a_correct": 34,
                "lectures_9_13_regressions": 1,
                "candidate_unrelated_fp": 3,
                "candidate_unstable": 2,
            }
        )
    )
    assert g_multi.adopt is False
    assert set(g_multi.reasons) == {
        "INSUFFICIENT_DEV_A_NET_GAIN",
        "LECTURES_9_13_REGRESSION",
        "UNRELATED_FALSE_POSITIVE_INCREASE",
        "TRIAL_INSTABILITY_INCREASE",
    }

    # Invalid sample size (!=50) or trial count (!=3) or bools fail closed.
    for bad_patch in (
        {"dev_a_total": 49},
        {"trials": 2},
        {"candidate_dev_a_correct": 51},
        {"lectures_9_13_regressions": -1},
        {"lectures_9_13_regressions": False},
    ):
        with pytest.raises(ValueError):
            ev.evaluate_adoption_gate(**(base | bad_patch))


def test_evaluate_trials_end_to_end_50_items_3_trials(ev):
    # Construct 50 fictional dev-A items: 30 indexed (1..8), 10 unindexed (9..13), 10 unrelated (0).
    ground_truth: dict[str, int] = {}
    for i in range(30):
        ground_truth[f"idx-{i:02d}"] = (i % 8) + 1
    for i in range(10):
        ground_truth[f"unidx-{i:02d}"] = 9 + (i % 5)
    for i in range(10):
        ground_truth[f"unrel-{i:02d}"] = 0

    # Baseline gets 20/30 indexed, 8/10 unindexed, 9/10 unrelated (1 FP) -> 37/50 correct.
    b_run: dict[str, int | None] = {}
    for i in range(30):
        k = f"idx-{i:02d}"
        b_run[k] = ground_truth[k] if i < 20 else None
    for i in range(10):
        k = f"unidx-{i:02d}"
        b_run[k] = ground_truth[k] if i < 8 else None
    for i in range(10):
        k = f"unrel-{i:02d}"
        b_run[k] = 1 if i == 0 else None

    # Candidate improves +5 indexed items (25/30), preserves all 8 unindexed, keeps 1 FP -> 42/50 (+5).
    c_run = dict(b_run)
    for i in range(20, 25):
        k = f"idx-{i:02d}"
        c_run[k] = ground_truth[k]

    ok = ev.evaluate_trials(ground_truth, [b_run, b_run, b_run], [c_run, c_run, c_run])
    assert ok.adopt is True and ok.metrics["dev_a_net_gain"] == 5

    # Introducing 1 regression on lecture 9..13 (unidx-00 flipped to None) fails gate.
    c_reg = dict(c_run, **{"unidx-00": None, "idx-25": ground_truth["idx-25"]})
    res_reg = ev.evaluate_trials(ground_truth, [b_run] * 3, [c_reg] * 3)
    assert res_reg.adopt is False and "LECTURES_9_13_REGRESSION" in res_reg.reasons

    # Introducing 1 extra unrelated false positive fails gate.
    c_fp = dict(c_run, **{"unrel-01": 3, "idx-25": ground_truth["idx-25"]})
    res_fp = ev.evaluate_trials(ground_truth, [b_run] * 3, [c_fp] * 3)
    assert res_fp.adopt is False and "UNRELATED_FALSE_POSITIVE_INCREASE" in res_fp.reasons

    # Introducing 1 unstable item on trial 3 fails gate.
    c_run_t3 = dict(c_run, **{"idx-00": None})
    res_inst = ev.evaluate_trials(ground_truth, [b_run] * 3, [c_run, c_run, c_run_t3])
    assert res_inst.adopt is False and "TRIAL_INSTABILITY_INCREASE" in res_inst.reasons
