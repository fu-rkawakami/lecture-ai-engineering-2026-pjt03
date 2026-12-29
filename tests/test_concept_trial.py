"""Offline tests for Issue #40 (K03/K04/K05 concept explanation assembly, check, and gating)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime
from fractions import Fraction

import pytest

from pjt03.common.clock import JST, millis
from pjt03.common.config import Hold, Source, digest, encoded
from pjt03.editorial import claims, concept_trial, mechanisms, paper_pilot
from pjt03.editorial.checks import Article, check_answer_hints
from pjt03.editorial.events import Announcement, Event, Story
from pjt03.editorial.selection import ROOT, select

EDITION = date(2026, 12, 28)
GRANTS = ("fixture",)


def _make_selection(
    name: str,
    lecture: int,
    topic: str | None,
    facts: tuple[str, ...],
    *,
    relation: str = "実践",
    strength: str = "強",
    url: str | None = None,
):
    target_url = url or f"https://journal.invalid/concept/{name}"
    version = digest(encoded([name, facts]))
    source = Source("release", target_url)
    change = Announcement("架空研究所", name, EDITION, name, facts[0], publisher="架空年報")
    story = Story(
        target_url,
        name,
        millis(datetime(2026, 12, 27, 12, tzinfo=JST)),
        version,
        facts,
        change,
        source,
        version,
    )
    event = Event(digest(encoded(target_url)), (story,), routes=("release",))
    return select(
        event,
        dict(
            primary=lecture,
            topic=topic,
            related=[],
            strength=strength,
            relation=relation,
            reason="架空の資料変更と主講義の論点が対応する。",
            evidence=0,
            condition=1 if len(facts) > 1 else None,
            deadline=None,
            deadline_evidence=None,
            nearest_topic=None,
            proximity=None,
        ),
    )


def _k03_fixture():
    sel = _make_selection(
        "k03-stop",
        3,
        "K03",
        (
            "探索ツールに最大試行回数の上限を設定できる機能を追加した。",
            "上限に達した時点で未完了でも探索を停止して結果を返す。",
        ),
        relation="実践",
    )
    entry = mechanisms.lookup(sel)
    pin = concept_trial.pin_for(
        sel,
        applicable=True,
        reason="MATCHED",
        fact_indices=(0, 1),
        expected_relation="実践",
        mechanism_version=entry["version"],
    )
    conn = concept_trial.ConceptConnection(
        relation="実践",
        news_target="最大試行回数の上限で未完了でも停止する仕様",
        lecture_target="探索の停止条件と未探索候補の残り方",
        decision_impact="費用を抑えるか探索漏れを減らすかを見直す",
        sentence="最大試行回数を設けると費用は抑えられるが未完了で止まり、探索漏れとの兼ね合いで上限を決める判断になる。",
    )
    base = Article(
        title="探索の上限で未完了時に停止",
        summary="探索ツールが最大試行回数の上限で未完了でも停止して結果を返す仕様を追加した。",
        explanation="仮の解説。",
        focus="費用と探索漏れのどちらを重視するか。",
        discussion="上限を低く保つか引き上げるかの基準は何か。",
    )
    return sel, entry, pin, conn, base


def _k04_fixture():
    sel = _make_selection(
        "k04-overlap",
        4,
        "K04",
        (
            "学習データと同一の設問を評価集合から除いて再採点した。",
            "同じモデルで、重複した設問の正答率は非重複の設問より高かった。",
        ),
        relation="更新",
    )
    entry = mechanisms.lookup(sel)
    pin = concept_trial.pin_for(
        sel,
        applicable=True,
        reason="MATCHED",
        fact_indices=(0, 1),
        expected_relation="更新",
        mechanism_version=entry["version"],
    )
    conn = concept_trial.ConceptConnection(
        relation="更新",
        news_target="学習データと同一設問の除去と成績差",
        lecture_target="評価データの重複による過大評価",
        decision_impact="除外後の成績で未知の例への性能を比較し直す",
        sentence="重複設問の成績が非重複より高かったため、元の点数だけで導入判断をせず除外後の値で比べ直す必要がある。",
    )
    base = Article(
        title="重複設問を除いて再採点",
        summary="学習データと同一設問を評価から除き再採点したところ、重複例の正答率は非重複より高かった。",
        explanation="仮の解説。",
        focus="除外後の点数で比較条件がそろっているか。",
        discussion="重複判定を完全一致に限るか拡張するか。",
    )
    return sel, entry, pin, conn, base


def _k05_fixture():
    sel = _make_selection(
        "k05-filter",
        5,
        "K05",
        (
            "社内文書検索の検索結果から、指定した部署タグに合わない文書を除外する条件を設定できる機能を追加した。",
            "並べ替えとの適用順序と、除いた件数ぶんを別の候補で補充するかどうかは資料に記載がない。",
        ),
        relation="実践",
    )
    entry = mechanisms.lookup(sel)
    pin = concept_trial.pin_for(
        sel,
        applicable=True,
        reason="MATCHED",
        fact_indices=(0, 1),
        expected_relation="実践",
        mechanism_version=entry["version"],
    )
    conn = concept_trial.ConceptConnection(
        relation="実践",
        news_target="部署タグに合わない文書を検索結果から除外する設定（処理順・補充の有無は未記載）",
        lecture_target="検索の適合率と再現率が変わる条件",
        decision_impact="仮定のもとで除外分に占める必要文書の割合と取りこぼしを確かめて採用を判断する",
        sentence=(
            "処理順と補充の有無は未記載のため、固定の検索結果に除外条件を当てて補充しないと仮定し、"
            "同じ質問と空でない同じ必要文書集合を使い、除外する文書と残る文書がどちらもある場合に、"
            "除外分に占める必要文書の割合を絞り込み前の適合率と比べ、"
            "必要文書の取りこぼしも確かめて採用を判断する。"
        ),
    )
    base = Article(
        title="部署タグで検索結果を絞る設定",
        summary="社内文書検索の検索結果から部署タグに合わない文書を除外でき、処理順と補充の有無は未記載。",
        explanation="仮の解説。",
        focus="同一の質問で他部署の必要な規程が外れていないかを確かめる。",
        discussion="除外で外れる文書の偏りをどう点検するか。",
    )
    return sel, entry, pin, conn, base


def _valid_check_reply(bundle: dict, **overrides) -> dict:
    claim_rows = []
    for idx, part in enumerate(bundle["sentences"]):
        is_fact = part["field"] in ("title", "summary")
        claim_rows.append(
            dict(
                sentence=idx,
                end=None,
                kind="fact" if is_fact else "inference",
                verdict="一致" if is_fact else "妥当",
                reason="模擬照合で問題なし",
                evidence=[0, 1] if is_fact else [],
                premise_ids=[] if is_fact else [1],
            )
        )
    concept_check = dict.fromkeys(concept_trial.CONCEPT_CHECK_KEYS, True)
    reply = dict(
        reference=bundle["reference"],
        claims=claim_rows,
        concept_check=concept_check,
    )
    if "k05_check_criteria" in bundle:
        reply["k05_check"] = dict.fromkeys(concept_trial.K05_CHECK_KEYS, True)
    reply.update(overrides)
    return reply


@pytest.mark.parametrize("factory", [_k03_fixture, _k04_fixture], ids=["K03", "K04"])
def test_k03_and_k04_assemble_verify_and_publish_gate(factory):
    sel, entry, pin, conn, base = factory()
    assembled = concept_trial.assemble_article(base, sel, (), pin, conn)
    art = assembled.article
    assert art.explanation == entry["mechanism"] + conn.sentence
    assert art.focus == base.focus
    assert art.discussion == base.discussion
    assert assembled.manual_pin is True
    assert assembled.explanation_focus_chars == len(art.explanation) + len(art.focus)

    bundle = concept_trial.build_check_bundle(art, sel, GRANTS, pin, conn)
    assert bundle["pinned_fact_indices"] == [0, 1]
    assert bundle["concept_check_criteria"] == concept_trial.CONCEPT_CHECK_CRITERIA
    assert set(bundle["concept_check_criteria"]) == set(concept_trial.CONCEPT_CHECK_KEYS)
    assert "k05_check_criteria" not in bundle
    assert bundle["pinned_principle"]["mechanism"] == entry["mechanism"]
    assert bundle["pinned_principle"]["holds_when"] == entry["holds_when"]
    assert bundle["pinned_principle"]["must_not_claim"] == entry["must_not_claim"]
    assert bundle["connection"]["relation"] == conn.relation

    reply = _valid_check_reply(bundle)
    assert set(reply) == {"reference", "claims", "concept_check"}
    with pytest.raises(Hold, match="UNVERIFIED"):
        concept_trial.verify_check_reply(
            art,
            sel,
            GRANTS,
            pin,
            conn,
            dict(reply, k05_check=dict.fromkeys(concept_trial.K05_CHECK_KEYS, True)),
        )
    proof = concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)
    assert proof.manual_pin is True
    # Unapproved drafts must never be publishable.
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, None) is False
    with pytest.raises(Hold, match="UNAPPROVED"):
        concept_trial.approve(art, proof, owner_approved=False)

    approval = concept_trial.approve(art, proof, owner_approved=True)
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, approval) is True


# v4仕様（#8180592443）により根拠付き NOT_APPLICABLE（9組）のみを分離し、
# 否定根拠 fact_indices（1件以上）を必須化したため旧7理由テストを9組へ更新。
@pytest.mark.parametrize(
    "reason,lecture,topic,relation,facts",
    [
        (
            "RATE_LIMIT_ONLY",
            3,
            "K03",
            "実践",
            ("毎分の要求数を制限した。", "上限は毎分60回。"),
        ),
        (
            "OTHER_VIEWPOINT_ONLY",
            3,
            "K03",
            "実践",
            (
                "利用者向けの利用規約の問い合わせ窓口を統合した。",
                "探索の停止条件に関する記述はない。",
            ),
        ),
        (
            "SCORE_UPDATE_ONLY",
            4,
            "K04",
            "更新",
            ("同じベンチマークの点数が2点上がったと公表した。", "評価集合の内訳変更は記載がない。"),
        ),
        (
            "OTHER_VIEWPOINT_ONLY",
            4,
            "K04",
            "更新",
            (
                "評価レポートのPDF体裁を変更した。",
                "評価データの重複除去に関する記述はない。",
            ),
        ),
        (
            "OTHER_VIEWPOINT_ONLY",
            5,
            "K05",
            "実践",
            (
                "管理画面の検索ボタン配色を変更した。",
                "検索結果からの文書除外に関する記述はない。",
            ),
        ),
        (
            "RERANK_ONLY",
            5,
            "K05",
            "実践",
            ("検索結果の並び順だけを変更する。", "結果から文書を除くことはない。"),
        ),
        (
            "QUALITY_CLAIM_ONLY",
            5,
            "K05",
            "実践",
            ("検索の回答品質が向上したと宣伝した。", "文書の除外条件は記載がない。"),
        ),
        (
            "PRE_SEARCH_FILTER_ONLY",
            5,
            "K05",
            "実践",
            ("検索前に部署別の索引を選ぶ仕様を追加した。", "検索結果からの除外は行わない。"),
        ),
        (
            "WITH_BACKFILL",
            5,
            "K05",
            "実践",
            ("部署タグで除外した件数だけ別文書を補充する。", "同じ固定の結果集合にはならない。"),
        ),
    ],
)
def test_not_applicable_cases_stop_before_assembly(reason, lecture, topic, relation, facts):
    sel = _make_selection(
        f"na-{topic.lower()}-{reason.lower()}", lecture, topic, facts, relation=relation
    )
    pin = concept_trial.pin_for(
        sel, applicable=False, reason=reason, fact_indices=(0,), manual_pin=True
    )
    conn = concept_trial.ConceptConnection(
        relation=relation,
        news_target="対象外イベントの変更",
        lecture_target="主講義の論点",
        decision_impact="判断への影響なし",
        sentence="対象外の架空イベントなので仕組み接続は組み立てない。",
    )
    base = Article(
        title="対象外の架空変更",
        summary="対象外の架空変更をまとめた。",
        explanation="仮の解説。",
        focus="対象外判定の確認。",
        discussion="なぜ対象外か。",
    )
    decision = concept_trial.validate_pin(sel, pin)
    assert decision.status == "NOT_APPLICABLE"
    assert decision.reason == reason
    assert decision.manual_pin is True
    assert decision.entry is None
    with pytest.raises(Hold, match=reason):
        concept_trial.assemble_article(base, sel, (), pin, conn)
    # Empty fact_indices is rejected for grounded NOT_APPLICABLE in v4.
    empty_pin = concept_trial.pin_for(
        sel, applicable=False, reason=reason, fact_indices=(), manual_pin=True
    )
    with pytest.raises(Hold, match="INVALID_PIN"):
        concept_trial.validate_pin(sel, empty_pin)


@pytest.mark.parametrize(
    "lecture,topic", [(1, "K01"), (2, "K02"), (6, "K06"), (7, "K10"), (10, "K10")]
)
def test_unsupported_concepts_are_rejected(lecture, topic):
    sel = _make_selection(f"other-{topic}", lecture, topic, ("架空の仕様変更。", "追加の条件。"))
    entry = mechanisms.lookup(sel)
    pin = concept_trial.pin_for(
        sel,
        applicable=True,
        reason="MATCHED",
        fact_indices=(0,),
        expected_relation="実践",
        mechanism_version=entry["version"],
    )
    with pytest.raises(Hold, match="UNSUPPORTED_CONCEPT"):
        concept_trial.validate_pin(sel, pin)


def test_relation_correspondence_and_principle_swap_holds():
    sel, entry, pin, conn, base = _k03_fixture()
    _, k04_entry, _, _, _ = _k04_fixture()

    # Wrong relation vs selection.relation
    with pytest.raises(Hold, match="RELATION_MISMATCH"):
        concept_trial.assemble_article(base, sel, (), pin, replace(conn, relation="反例"))
    # Missing correspondence fields or multi-sentence connection
    for bad in (
        replace(conn, news_target=""),
        replace(conn, lecture_target=" "),
        replace(conn, decision_impact=""),
        replace(conn, sentence="1文目。2文目。"),
        replace(conn, sentence="句点なし"),
    ):
        with pytest.raises(Hold, match="CORRESPONDENCE_MISSING"):
            concept_trial.assemble_article(base, sel, (), pin, bad)
    # Swapping K04 principle text into K03 draft
    with pytest.raises(Hold, match="PRINCIPLE_MISMATCH"):
        concept_trial.assemble_article(
            base, sel, (), pin, conn, principle_text=k04_entry["mechanism"]
        )
    # Tampering explanation after assembly is caught at bundle build and verification
    assembled = concept_trial.assemble_article(base, sel, (), pin, conn)
    swapped = replace(assembled.article, explanation=k04_entry["mechanism"] + conn.sentence)
    with pytest.raises(Hold, match="PRINCIPLE_MISMATCH"):
        concept_trial.build_check_bundle(swapped, sel, GRANTS, pin, conn)
    with pytest.raises(Hold, match="PRINCIPLE_MISMATCH"):
        concept_trial.verify_check_reply(
            swapped,
            sel,
            GRANTS,
            pin,
            conn,
            dict(reference="dummy", claims=[], concept_check={}),
        )
    assert assembled.article.explanation.startswith(entry["mechanism"])


@pytest.mark.parametrize(
    "flag,expected_reason",
    [
        ("principle_match", "PRINCIPLE_MISMATCH"),
        ("relation_match", "RELATION_MISMATCH"),
        ("correspondence_match", "CORRESPONDENCE_MISSING"),
        ("condition_preserved", "CONDITION_MISSING"),
        ("causal_valid", "INVALID_INFERENCE"),
        ("no_must_not_claim", "INVALID_INFERENCE"),
        ("no_fact_in_principle", "FACT_MIXED_IN_PRINCIPLE"),
    ],
)
def test_concept_check_failures_and_unverified_replies_hold(flag, expected_reason):
    sel, _, pin, conn, base = _k03_fixture()
    art = concept_trial.assemble_article(base, sel, (), pin, conn).article
    bundle = concept_trial.build_check_bundle(art, sel, GRANTS, pin, conn)
    reply = _valid_check_reply(bundle)
    reply["concept_check"][flag] = False
    with pytest.raises(Hold, match=expected_reason):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)

    # Unverified / missing / null judge outputs
    for bad in (None, {}, dict(reply, concept_check=None)):
        with pytest.raises(Hold, match="UNVERIFIED"):
            concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, bad)
    null_flag = _valid_check_reply(bundle)
    null_flag["concept_check"][flag] = None
    with pytest.raises(Hold, match="UNVERIFIED"):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, null_flag)


def test_connection_fields_and_exact_explanation_binding():
    sel, entry, pin, conn, base = _k03_fixture()
    art = concept_trial.assemble_article(base, sel, (), pin, conn).article
    bundle = concept_trial.build_check_bundle(art, sel, GRANTS, pin, conn)
    reply = _valid_check_reply(bundle)
    proof = concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)
    approval = concept_trial.approve(art, proof, owner_approved=True)
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, approval) is True

    # Changing each metadata field one by one must invalidate old reply and publish gate.
    for field, value in (
        ("news_target", "別のニュース対象"),
        ("lecture_target", "別の講義対象"),
        ("decision_impact", "別の判断影響"),
    ):
        altered_conn = replace(conn, **{field: value})
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            concept_trial.verify_check_reply(art, sel, GRANTS, pin, altered_conn, reply)
        assert (
            concept_trial.can_publish(art, sel, GRANTS, pin, altered_conn, proof, approval) is False
        )

    # Changing sentence without updating article fails exact match; updating article invalidates reply.
    new_sentence = "最大試行回数を下げると費用は減るが未完了で止まり、探索漏れが増える。"
    altered_sentence_conn = replace(conn, sentence=new_sentence)
    with pytest.raises(Hold, match="CORRESPONDENCE_MISSING"):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, altered_sentence_conn, reply)
    assert (
        concept_trial.can_publish(art, sel, GRANTS, pin, altered_sentence_conn, proof, approval)
        is False
    )
    rebuilt_art = replace(art, explanation=entry["mechanism"] + new_sentence)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.verify_check_reply(
            rebuilt_art, sel, GRANTS, pin, altered_sentence_conn, reply
        )
    assert (
        concept_trial.can_publish(
            rebuilt_art, sel, GRANTS, pin, altered_sentence_conn, proof, approval
        )
        is False
    )

    # Replacing only the tail after entry["mechanism"] must fail bundle, verify, and can_publish.
    tail_tampered = replace(art, explanation=entry["mechanism"] + "一般に上限は重要である。")
    with pytest.raises(Hold, match="CORRESPONDENCE_MISSING"):
        concept_trial.build_check_bundle(tail_tampered, sel, GRANTS, pin, conn)
    with pytest.raises(Hold, match="CORRESPONDENCE_MISSING"):
        concept_trial.verify_check_reply(tail_tampered, sel, GRANTS, pin, conn, reply)
    assert (
        concept_trial.can_publish(tail_tampered, sel, GRANTS, pin, conn, proof, approval) is False
    )


def test_pin_cannot_be_reused_across_events_versions_or_facts():
    sel, _, pin, conn, base = _k03_fixture()
    art = concept_trial.assemble_article(base, sel, (), pin, conn).article
    bundle = concept_trial.build_check_bundle(art, sel, GRANTS, pin, conn)
    reply = _valid_check_reply(bundle)
    proof = concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)
    approval = concept_trial.approve(art, proof, owner_approved=True)

    # Different rate-limit event with same lecture 3 / topic K03 / relation 実践.
    rate_limit_sel = _make_selection(
        "k03-rate-limit",
        3,
        "K03",
        ("毎分の要求数を制限した。", "上限は毎分60回。"),
        relation="実践",
    )
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.validate_pin(rate_limit_sel, pin)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.assemble_article(base, rate_limit_sel, (), pin, conn)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.build_check_bundle(art, rate_limit_sel, GRANTS, pin, conn)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.verify_check_reply(art, rate_limit_sel, GRANTS, pin, conn, reply)
    assert (
        concept_trial.can_publish(art, rate_limit_sel, GRANTS, pin, conn, proof, approval) is False
    )

    # event_id / source_url single-field mismatches must also raise REVISION_MISMATCH (N2).
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.validate_pin(sel, replace(pin, event_id=digest(b"other-event")))
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.validate_pin(
            sel, replace(pin, source_url="https://journal.invalid/concept/other")
        )

    # Same event/URL but updated source_version.
    lead = sel.event.lead
    new_ver_story = replace(lead, version=digest(encoded(["v2", lead.facts])))
    new_ver_sel = replace(sel, event=replace(sel.event, stories=(new_ver_story,)))
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.validate_pin(new_ver_sel, pin)

    # Same event_id/URL/version but swapped facts.
    swapped_facts_story = replace(lead, facts=("毎分の要求数を制限した。", "上限は毎分60回。"))
    swapped_facts_sel = replace(sel, event=replace(sel.event, stories=(swapped_facts_story,)))
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.validate_pin(swapped_facts_sel, pin)

    # v4では RATE_LIMIT_ONLY に否定根拠 fact_indices が必須のため (0,) を明示。
    na_pin = concept_trial.pin_for(
        rate_limit_sel, applicable=False, reason="RATE_LIMIT_ONLY", fact_indices=(0,)
    )
    assert concept_trial.validate_pin(rate_limit_sel, na_pin).status == "NOT_APPLICABLE"
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.validate_pin(sel, na_pin)


def test_version_changes_invalidate_prior_proof_and_approval(monkeypatch):
    sel, entry, pin, conn, base = _k03_fixture()
    art = concept_trial.assemble_article(base, sel, (), pin, conn).article
    bundle = concept_trial.build_check_bundle(art, sel, GRANTS, pin, conn)
    reply = _valid_check_reply(bundle)
    proof = concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)
    approval = concept_trial.approve(art, proof, owner_approved=True)
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, approval) is True

    # Editing article summary invalidates both proof and approval.
    edited = replace(art, summary=art.summary + "追記。")
    assert concept_trial.can_publish(edited, sel, GRANTS, pin, conn, proof, approval) is False
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.verify_check_reply(edited, sel, GRANTS, pin, conn, reply)

    # Updating mechanism catalog entry (holds_when / must_not_claim / mechanism) invalidates old approval.
    rows = json.loads((ROOT / "config/mechanisms.json").read_text(encoding="utf-8"))
    altered = [
        dict(r, holds_when=r["holds_when"] + "追加条件。")
        if r["topic"] == "K03" and r["lecture"] == 3
        else r
        for r in rows
    ]
    monkeypatch.setattr(mechanisms, "_catalog", lambda: mechanisms.validate(altered))
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, approval) is False
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)
    monkeypatch.undo()

    # Updating check instructions invalidates old verdict and approval.
    orig_guide = mechanisms.guide
    monkeypatch.setattr(
        mechanisms, "guide", lambda name: orig_guide(name) + ("追補" if name == "check" else "")
    )
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, approval) is False
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)
    monkeypatch.undo()

    # Updating CONCEPT_CHECK_CRITERIA invalidates old verdict and approval.
    monkeypatch.setitem(
        concept_trial.CONCEPT_CHECK_CRITERIA,
        "causal_valid",
        concept_trial.CONCEPT_CHECK_CRITERIA["causal_valid"] + "追補。",
    )
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, approval) is False
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)


def test_claims_errors_fixture_guard_and_normal_path_unchanged():
    sel, _, pin, conn, base = _k03_fixture()
    art = concept_trial.assemble_article(base, sel, (), pin, conn).article
    bundle = concept_trial.build_check_bundle(art, sel, GRANTS, pin, conn)

    # Existing claims verification still catches unsupported fact / premise gap / leap.
    bad_fact = _valid_check_reply(bundle)
    bad_fact["claims"][0]["evidence"] = []
    with pytest.raises(Hold):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, bad_fact)

    bad_inf = _valid_check_reply(bundle)
    bad_inf["claims"][2]["verdict"] = "飛躍"
    with pytest.raises(claims.JudgeHold, match="INVALID_INFERENCE"):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, bad_inf)

    # Non-fixture URL must remain blocked.
    real_sel = _make_selection(
        "real-url", 3, "K03", ("架空の事実。", "条件。"), url="https://example.org/news/1"
    )
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        concept_trial.validate_pin(real_sel, pin)

    # Normal paper_pilot.inputs without lesson_trial is unaffected, and check_answer_hints works.
    prompt, _ = paper_pilot.inputs(
        sel.event,
        "article",
        daily=True,
        early=True,
        edition=EDITION,
        selection=claims.selection_data(sel),
    )
    assert "lecture_mechanism" not in prompt
    with pytest.raises(Hold, match="ANSWER_HINT"):
        check_answer_hints(art, art.focus, "別の理由。")


def test_k05_assemble_verify_and_publish_gate():
    sel, entry, pin, conn, base = _k05_fixture()
    assembled = concept_trial.assemble_article(base, sel, (), pin, conn)
    art = assembled.article
    assert art.explanation == entry["mechanism"] + conn.sentence
    assert art.focus == base.focus
    assert art.discussion == base.discussion
    assert assembled.manual_pin is True
    assert assembled.explanation_focus_chars == len(art.explanation) + len(art.focus)
    assert assembled.explanation_focus_chars > 150

    bundle = concept_trial.build_check_bundle(art, sel, GRANTS, pin, conn)
    assert bundle["pinned_fact_indices"] == [0, 1]
    assert bundle["concept_check_criteria"] == concept_trial.CONCEPT_CHECK_CRITERIA
    assert bundle["k05_check_criteria"] == concept_trial.K05_CHECK_CRITERIA
    assert set(bundle["k05_check_criteria"]) == set(concept_trial.K05_CHECK_KEYS)
    assert bundle["pinned_principle"]["mechanism"] == entry["mechanism"]
    assert bundle["pinned_principle"]["holds_when"] == entry["holds_when"]
    assert bundle["pinned_principle"]["must_not_claim"] == entry["must_not_claim"]

    reply = _valid_check_reply(bundle)
    assert set(reply) == {"reference", "claims", "concept_check", "k05_check"}
    proof = concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)
    assert proof.manual_pin is True
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, None) is False
    with pytest.raises(Hold, match="UNAPPROVED"):
        concept_trial.approve(art, proof, owner_approved=False)

    approval = concept_trial.approve(art, proof, owner_approved=True)
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, approval) is True


# v4仕様（#8180592443）により EXCLUSION_CONDITION_UNKNOWN は UNCONFIRMED（空タプル必須）へ移動し、
# 残り4理由は根拠付き NOT_APPLICABLE（fact_indices 必須）となったため期待区分を分離。
@pytest.mark.parametrize(
    "reason,expected_status,facts",
    [
        (
            "RERANK_ONLY",
            "NOT_APPLICABLE",
            ("検索結果の並び順だけを変更する。", "結果から文書を除くことはない。"),
        ),
        (
            "QUALITY_CLAIM_ONLY",
            "NOT_APPLICABLE",
            ("検索の回答品質が向上したと宣伝した。", "文書の除外条件は記載がない。"),
        ),
        (
            "EXCLUSION_CONDITION_UNKNOWN",
            "UNCONFIRMED",
            ("不要な文書を減らす仕組みを追加した。", "除外に使う条件は公表されていない。"),
        ),
        (
            "PRE_SEARCH_FILTER_ONLY",
            "NOT_APPLICABLE",
            ("検索前に部署別の索引を選ぶ仕様を追加した。", "検索結果からの除外は行わない。"),
        ),
        (
            "WITH_BACKFILL",
            "NOT_APPLICABLE",
            ("部署タグで除外した件数だけ別文書を補充する。", "同じ固定の結果集合にはならない。"),
        ),
    ],
)
def test_k05_not_applicable_reasons_only_allowed_for_k05(reason, expected_status, facts):
    k05_sel = _make_selection(f"k05-na-{reason.lower()}", 5, "K05", facts, relation="実践")
    valid_indices = (0,) if expected_status == "NOT_APPLICABLE" else ()
    invalid_indices = () if expected_status == "NOT_APPLICABLE" else (0,)
    pin = concept_trial.pin_for(
        k05_sel, applicable=False, reason=reason, fact_indices=valid_indices, manual_pin=True
    )
    conn = concept_trial.ConceptConnection(
        relation="実践",
        news_target="対象外イベントの変更",
        lecture_target="検索の適合率と再現率",
        decision_impact="判断への影響なし",
        sentence="対象外の架空イベントなので仕組み接続は組み立てない。",
    )
    base = Article(
        title="対象外の架空検索変更",
        summary="対象外の架空検索変更をまとめた。",
        explanation="仮の解説。",
        focus="対象外判定の確認。",
        discussion="なぜ対象外か。",
    )
    decision = concept_trial.validate_pin(k05_sel, pin)
    assert decision.status == expected_status
    assert decision.reason == reason
    assert decision.manual_pin is True
    assert decision.entry is None
    with pytest.raises(Hold, match=reason):
        concept_trial.assemble_article(base, k05_sel, (), pin, conn)

    # K05-only exclusion reasons must be rejected on K03, K04, no-topic, and other concepts.
    for lecture, topic, relation in (
        (3, "K03", "実践"),
        (4, "K04", "更新"),
        (5, None, "実践"),
        (6, "K06", "実践"),
    ):
        other_sel = _make_selection(
            f"other-{topic or 'none'}-{reason.lower()}",
            lecture,
            topic,
            facts,
            relation=relation,
        )
        other_pin = concept_trial.pin_for(
            other_sel,
            applicable=False,
            reason=reason,
            fact_indices=valid_indices,
            manual_pin=True,
        )
        with pytest.raises(Hold, match="INVALID_PIN"):
            concept_trial.validate_pin(other_sel, other_pin)

    # K05 exclusion reason cannot be used with applicable=True or wrong fact_indices shape.
    invalid_applicable = concept_trial.pin_for(
        k05_sel,
        applicable=True,
        reason=reason,
        fact_indices=(0,),
        expected_relation="実践",
        mechanism_version=mechanisms.lookup(k05_sel)["version"],
    )
    with pytest.raises(Hold, match="INVALID_PIN"):
        concept_trial.validate_pin(k05_sel, invalid_applicable)
    invalid_facts = concept_trial.pin_for(
        k05_sel, applicable=False, reason=reason, fact_indices=invalid_indices, manual_pin=True
    )
    with pytest.raises(Hold, match="INVALID_PIN"):
        concept_trial.validate_pin(k05_sel, invalid_facts)


@pytest.mark.parametrize(
    "flag,expected_reason",
    [
        ("exclusion_fact_grounded", "EXCLUSION_FACT_MISSING"),
        ("assumption_explicit_if_internal_unknown", "ASSUMPTION_MISSING"),
        ("comparison_premises_readable", "CONDITION_MISSING"),
        ("no_unverified_gain_or_loss_claim", "INVALID_INFERENCE"),
        ("no_synthetic_numeric_exercise", "INVALID_INFERENCE"),
    ],
)
def test_k05_check_failures_and_unverified_replies_hold(flag, expected_reason):
    sel, _, pin, conn, base = _k05_fixture()
    art = concept_trial.assemble_article(base, sel, (), pin, conn).article
    bundle = concept_trial.build_check_bundle(art, sel, GRANTS, pin, conn)

    reply = _valid_check_reply(bundle)
    reply["k05_check"][flag] = False
    with pytest.raises(Hold, match=expected_reason):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)

    missing_k05 = _valid_check_reply(bundle)
    del missing_k05["k05_check"]
    with pytest.raises(Hold, match="UNVERIFIED"):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, missing_k05)

    for bad_k05 in (None, {}, dict(reply["k05_check"], extra=True)):
        bad_reply = _valid_check_reply(bundle, k05_check=bad_k05)
        with pytest.raises(Hold, match="UNVERIFIED"):
            concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, bad_reply)

    missing_key = _valid_check_reply(bundle)
    del missing_key["k05_check"][flag]
    with pytest.raises(Hold, match="UNVERIFIED"):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, missing_key)

    for non_bool in (None, 1, "true"):
        bad_val = _valid_check_reply(bundle)
        bad_val["k05_check"][flag] = non_bool
        with pytest.raises(Hold, match="UNVERIFIED"):
            concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, bad_val)


def test_k05_synthetic_numeric_exercise_hits_number_mismatch():
    sel, _, pin, conn, base = _k05_fixture()
    numeric_conn = replace(
        conn,
        sentence="例えば検索結果6件中3件が残ると仮定して、同じ質問で必要文書の割合と取りこぼしを比べる。",
    )
    art = concept_trial.assemble_article(base, sel, (), pin, numeric_conn).article
    bundle = concept_trial.build_check_bundle(art, sel, GRANTS, pin, numeric_conn)
    reply = _valid_check_reply(bundle)
    # Even if every k05_check flag is True, ungrounded Arabic numerals fail claims verification.
    with pytest.raises(claims.NumberMismatch, match="NUMBER_MISMATCH"):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, numeric_conn, reply)


def test_k05_long_text_boundaries_without_truncation():
    sel, entry, pin, conn, base = _k05_fixture()

    # Over 150-char guideline must pass without truncation.
    normal = concept_trial.assemble_article(base, sel, (), pin, conn)
    assert normal.explanation_focus_chars > 150
    assert normal.article.explanation == entry["mechanism"] + conn.sentence

    # Existing plain() 2000-char limit must pass at 2000 and hold at 2001 without truncation.
    pad_2000 = "あ" * (2000 - len(entry["mechanism"]) - 1) + "。"
    exact_2000 = concept_trial.assemble_article(
        base, sel, (), pin, replace(conn, sentence=pad_2000)
    )
    assert len(exact_2000.article.explanation) == 2000
    assert exact_2000.article.explanation == entry["mechanism"] + pad_2000

    pad_2001 = "あ" * (2001 - len(entry["mechanism"]) - 1) + "。"
    with pytest.raises(Hold):
        concept_trial.assemble_article(base, sel, (), pin, replace(conn, sentence=pad_2001))

    focus_2000 = "い" * 2000
    exact_focus = concept_trial.assemble_article(
        replace(base, focus=focus_2000), sel, (), pin, conn
    )
    assert len(exact_focus.article.focus) == 2000
    assert exact_focus.article.focus == focus_2000

    with pytest.raises(Hold):
        concept_trial.assemble_article(replace(base, focus="い" * 2001), sel, (), pin, conn)


def test_k05_version_and_criteria_changes_invalidate_only_expected_proofs(monkeypatch):
    sel, _, pin, conn, base = _k05_fixture()
    art = concept_trial.assemble_article(base, sel, (), pin, conn).article
    bundle = concept_trial.build_check_bundle(art, sel, GRANTS, pin, conn)
    reply = _valid_check_reply(bundle)
    proof = concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)
    approval = concept_trial.approve(art, proof, owner_approved=True)
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, approval) is True

    # Build approved K03/K04 references to prove K05_CHECK_CRITERIA drift does not affect them.
    other_states = []
    for factory in (_k03_fixture, _k04_fixture):
        o_sel, o_entry, o_pin, o_conn, o_base = factory()
        o_art = concept_trial.assemble_article(o_base, o_sel, (), o_pin, o_conn).article
        o_bundle = concept_trial.build_check_bundle(o_art, o_sel, GRANTS, o_pin, o_conn)
        o_reply = _valid_check_reply(o_bundle)
        o_proof = concept_trial.verify_check_reply(o_art, o_sel, GRANTS, o_pin, o_conn, o_reply)
        o_approval = concept_trial.approve(o_art, o_proof, owner_approved=True)
        other_states.append(
            (o_sel, o_entry, o_pin, o_conn, o_art, o_proof, o_approval, o_bundle["reference"])
        )

    # Editing article summary invalidates K05 proof and approval.
    edited = replace(art, summary=art.summary + "追記。")
    assert concept_trial.can_publish(edited, sel, GRANTS, pin, conn, proof, approval) is False
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.verify_check_reply(edited, sel, GRANTS, pin, conn, reply)

    # Updating K05 entry in mechanisms.json invalidates K05 proof and approval.
    rows = json.loads((ROOT / "config/mechanisms.json").read_text(encoding="utf-8"))
    altered = [
        dict(r, holds_when=r["holds_when"] + "追加条件。")
        if r["topic"] == "K05" and r["lecture"] == 5
        else r
        for r in rows
    ]
    monkeypatch.setattr(mechanisms, "_catalog", lambda: mechanisms.validate(altered))
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, approval) is False
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)
    monkeypatch.undo()

    # Updating check guide invalidates K05 proof and approval.
    orig_guide = mechanisms.guide
    monkeypatch.setattr(
        mechanisms, "guide", lambda name: orig_guide(name) + ("追補" if name == "check" else "")
    )
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, approval) is False
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)
    monkeypatch.undo()

    # Updating CONCEPT_CHECK_CRITERIA invalidates K05 proof and approval.
    monkeypatch.setitem(
        concept_trial.CONCEPT_CHECK_CRITERIA,
        "causal_valid",
        concept_trial.CONCEPT_CHECK_CRITERIA["causal_valid"] + "追補。",
    )
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, approval) is False
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)
    monkeypatch.undo()

    # Updating K05_CHECK_CRITERIA invalidates K05 only; K03/K04 references and publish gate hold.
    monkeypatch.setitem(
        concept_trial.K05_CHECK_CRITERIA,
        "comparison_premises_readable",
        concept_trial.K05_CHECK_CRITERIA["comparison_premises_readable"] + "追補。",
    )
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, approval) is False
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)
    for o_sel, o_entry, o_pin, o_conn, o_art, o_proof, o_approval, o_ref in other_states:
        assert (
            concept_trial.concept_reference(o_sel, o_art, GRANTS, o_pin, o_entry, o_conn) == o_ref
        )
        assert concept_trial.can_publish(o_art, o_sel, GRANTS, o_pin, o_conn, o_proof, o_approval)


def test_k05_answer_hints_pass_and_ten_char_hold():
    sel, entry, pin, conn, base = _k05_fixture()
    art = concept_trial.assemble_article(base, sel, (), pin, conn).article
    compact_expl = "".join(c for c in art.explanation if c.isalnum())

    # Different wording and 9-character overlap pass.
    check_answer_hints(art, "別の観点で見直す案", compact_expl[:9])

    # Exact 10-character overlap and reusing the pinned principle text hold.
    with pytest.raises(Hold, match="ANSWER_HINT"):
        check_answer_hints(art, compact_expl[:10], "別の理由。")
    with pytest.raises(Hold, match="ANSWER_HINT"):
        check_answer_hints(art, entry["mechanism"], "別の理由。")


def test_k05_fixture_guard_and_normal_path_isolation():
    sel, _, pin, conn, base = _k05_fixture()
    real_sel = _make_selection(
        "k05-real-url", 5, "K05", ("架空の事実。", "条件。"), url="https://example.org/news/k05"
    )
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        concept_trial.validate_pin(real_sel, pin)

    prompt, _ = paper_pilot.inputs(
        sel.event,
        "article",
        daily=True,
        early=True,
        edition=EDITION,
        selection=claims.selection_data(sel),
    )
    assert "lecture_mechanism" not in prompt


def test_k05_principle_counterexample_arithmetic():
    # Sanity check for PM's reference counterexample (never inserted into article text):
    # relevant={A,B,C}, retrieved={A,B,C,D,E,F}, kept={A,B,D} (no backfill).
    relevant = {"A", "B", "C"}
    before = {"A", "B", "C", "D", "E", "F"}
    after = {"A", "B", "D"}
    assert Fraction(len(before & relevant), len(before)) == Fraction(3, 6)
    assert Fraction(len(after & relevant), len(after)) == Fraction(2, 3)
    assert Fraction(len(before & relevant), len(relevant)) == Fraction(3, 3)
    assert Fraction(len(after & relevant), len(relevant)) == Fraction(2, 3)


@pytest.mark.parametrize(
    "lecture,topic,relation,reason,facts",
    [
        (3, "K03", "実践", "INSUFFICIENT_FACTS", ("新しい設定項目を追加予定と予告した。",)),
        (
            3,
            "K03",
            "実践",
            "AMBIGUOUS",
            ("探索手順を見直したとだけ発表した。", "停止条件の記載なし。"),
        ),
        (4, "K04", "更新", "INSUFFICIENT_FACTS", ("評価スコアを更新予定と予告した。",)),
        (
            4,
            "K04",
            "更新",
            "AMBIGUOUS",
            ("評価手順を改善したと発表した。", "重複除去か採点基準変更かは明記されていない。"),
        ),
        (5, "K05", "実践", "INSUFFICIENT_FACTS", ("検索機能を改善予定と予告した。",)),
        (5, "K05", "実践", "AMBIGUOUS", ("絞り込みを見直したと発表した。", "除外の有無は不明。")),
        (
            5,
            "K05",
            "実践",
            "EXCLUSION_CONDITION_UNKNOWN",
            ("不要な文書を減らす仕組みを追加した。", "除外条件は非公開。"),
        ),
    ],
)
def test_unconfirmed_seven_pairs_require_empty_facts_and_stop(
    lecture, topic, relation, reason, facts
):
    strength = "中" if len(facts) < 2 else "強"
    sel = _make_selection(
        f"unc-{topic.lower()}-{reason.lower()}",
        lecture,
        topic,
        facts,
        relation=relation,
        strength=strength,
    )
    pin = concept_trial.pin_for(sel, applicable=False, reason=reason, fact_indices=())
    decision = concept_trial.validate_pin(sel, pin)
    assert decision.status == "UNCONFIRMED"
    assert decision.reason == reason
    assert decision.manual_pin is True
    assert decision.entry is None
    dummy_base = Article(
        title="未確認の架空変更",
        summary="未確認の架空変更をまとめた。",
        explanation="仮の解説。",
        focus="未確認判定の確認。",
        discussion="何が不足しているか。",
    )
    dummy_conn = concept_trial.ConceptConnection(
        relation=relation,
        news_target="未確認イベント",
        lecture_target="主講義の論点",
        decision_impact="判断への影響なし",
        sentence="未確認のため仕組み接続は組み立てない。",
    )
    with pytest.raises(Hold, match=reason):
        concept_trial.assemble_article(dummy_base, sel, (), pin, dummy_conn)

    bad_facts = concept_trial.pin_for(sel, applicable=False, reason=reason, fact_indices=(0,))
    with pytest.raises(Hold, match="INVALID_PIN"):
        concept_trial.validate_pin(sel, bad_facts)

    for o_lecture, o_topic in ((lecture, None), (6, "K06")):
        other = _make_selection(
            f"unc-bad-{o_topic or 'none'}-{reason.lower()}",
            o_lecture,
            o_topic,
            ("架空の事実。", "条件。"),
            relation="実践",
        )
        other_pin = concept_trial.pin_for(other, applicable=False, reason=reason, fact_indices=())
        with pytest.raises(Hold, match="INVALID_PIN"):
            concept_trial.validate_pin(other, other_pin)


@pytest.mark.parametrize("lecture", [3, 4, 5, 6])
def test_out_of_scope_no_topic_and_contradictions(lecture):
    sel = _make_selection(f"no-topic-{lecture}", lecture, None, ("ロゴ配色を変更。", "条件なし。"))
    pin = concept_trial.pin_for(sel, applicable=False, reason="NO_TOPIC", fact_indices=())
    decision = concept_trial.validate_pin(sel, pin)
    assert decision.status == "OUT_OF_SCOPE"
    assert decision.reason == "NO_TOPIC"
    assert decision.entry is None

    with pytest.raises(Hold, match="INVALID_PIN"):
        concept_trial.validate_pin(
            sel, concept_trial.pin_for(sel, applicable=False, reason="NO_TOPIC", fact_indices=(0,))
        )
    with pytest.raises(Hold, match="UNSUPPORTED_CONCEPT"):
        concept_trial.validate_pin(
            sel,
            concept_trial.pin_for(
                sel,
                applicable=True,
                reason="MATCHED",
                fact_indices=(0,),
                expected_relation="実践",
                mechanism_version="dummy",
            ),
        )
    # Topic present cannot claim NO_TOPIC.
    k03_sel, _, _, _, _ = _k03_fixture()
    with pytest.raises(Hold, match="INVALID_PIN"):
        concept_trial.validate_pin(
            k03_sel,
            concept_trial.pin_for(k03_sel, applicable=False, reason="NO_TOPIC", fact_indices=()),
        )


@pytest.mark.parametrize(
    "lecture,topic", [(1, "K01"), (2, "K02"), (6, "K06"), (7, "K10"), (10, "K10")]
)
def test_out_of_scope_unsupported_concept_and_contradictions(lecture, topic):
    sel = _make_selection(f"oos-{topic}", lecture, topic, ("架空の仕様変更。", "追加の条件。"))
    pin = concept_trial.pin_for(
        sel, applicable=False, reason="UNSUPPORTED_CONCEPT", fact_indices=()
    )
    decision = concept_trial.validate_pin(sel, pin)
    assert decision.status == "OUT_OF_SCOPE"
    assert decision.reason == "UNSUPPORTED_CONCEPT"
    assert decision.entry is None

    with pytest.raises(Hold, match="INVALID_PIN"):
        concept_trial.validate_pin(
            sel,
            concept_trial.pin_for(
                sel, applicable=False, reason="UNSUPPORTED_CONCEPT", fact_indices=(0,)
            ),
        )
    # topic=None cannot claim UNSUPPORTED_CONCEPT.
    no_topic_sel = _make_selection("oos-none", 3, None, ("架空。", "条件。"))
    with pytest.raises(Hold, match="INVALID_PIN"):
        concept_trial.validate_pin(
            no_topic_sel,
            concept_trial.pin_for(
                no_topic_sel, applicable=False, reason="UNSUPPORTED_CONCEPT", fact_indices=()
            ),
        )
    # Allowed concepts cannot claim UNSUPPORTED_CONCEPT.
    for factory in (_k03_fixture, _k04_fixture, _k05_fixture):
        allowed_sel, _, _, _, _ = factory()
        with pytest.raises(Hold, match="INVALID_PIN"):
            concept_trial.validate_pin(
                allowed_sel,
                concept_trial.pin_for(
                    allowed_sel, applicable=False, reason="UNSUPPORTED_CONCEPT", fact_indices=()
                ),
            )


def test_v4_invalid_pins_mismatches_facts_and_strict_flags():
    k03_sel, k03_entry, k03_pin, _, _ = _k03_fixture()
    k04_sel, _, _, _, _ = _k04_fixture()
    k05_sel, _, _, _, _ = _k05_fixture()
    k06_sel = _make_selection("bad-k06", 6, "K06", ("架空。", "条件。"))

    # Concept/reason mismatches
    for sel, reason, indices in (
        (k04_sel, "RATE_LIMIT_ONLY", (0,)),
        (k03_sel, "SCORE_UPDATE_ONLY", (0,)),
        (k05_sel, "SCORE_UPDATE_ONLY", (0,)),
        (k03_sel, "EXCLUSION_CONDITION_UNKNOWN", ()),
        (k04_sel, "EXCLUSION_CONDITION_UNKNOWN", ()),
        (k06_sel, "OTHER_VIEWPOINT_ONLY", (0,)),
        (k03_sel, "UNKNOWN_REASON", (0,)),
        (k03_sel, "MATCHED", (0,)),
        (k03_sel, None, ()),
        (k03_sel, 123, ()),
    ):
        with pytest.raises(Hold, match="INVALID_PIN"):
            concept_trial.validate_pin(
                sel,
                concept_trial.pin_for(sel, applicable=False, reason=reason, fact_indices=indices),
            )

    # Invalid fact_indices on grounded NOT_APPLICABLE
    for bad_indices in ((), (-1,), (2,), (0, 0), (True,), (False,), ("0",), [0]):
        with pytest.raises(Hold, match="INVALID_PIN"):
            concept_trial.validate_pin(
                k03_sel,
                concept_trial.pin_for(
                    k03_sel,
                    applicable=False,
                    reason="RATE_LIMIT_ONLY",
                    fact_indices=bad_indices,
                ),
            )

    # Non-applicable pins must have expected_relation=None and mechanism_version=None
    for sel, reason, indices in (
        (k03_sel, "RATE_LIMIT_ONLY", (0,)),
        (k03_sel, "INSUFFICIENT_FACTS", ()),
        (k06_sel, "UNSUPPORTED_CONCEPT", ()),
    ):
        with pytest.raises(Hold, match="INVALID_PIN"):
            concept_trial.validate_pin(
                sel,
                concept_trial.pin_for(
                    sel,
                    applicable=False,
                    reason=reason,
                    fact_indices=indices,
                    expected_relation="実践",
                ),
            )
        with pytest.raises(Hold, match="INVALID_PIN"):
            concept_trial.validate_pin(
                sel,
                concept_trial.pin_for(
                    sel,
                    applicable=False,
                    reason=reason,
                    fact_indices=indices,
                    mechanism_version=k03_entry["version"],
                ),
            )

    # APPLICABLE side direct validate_pin negative tests (S1).
    for bad_indices in ((), (-1,), (2,), (0, 0), (True,), (False,), ("0",), [0]):
        with pytest.raises(Hold, match="INVALID_PIN"):
            concept_trial.validate_pin(k03_sel, replace(k03_pin, fact_indices=bad_indices))
    for bad_version in ("stale-version", None):
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            concept_trial.validate_pin(k03_sel, replace(k03_pin, mechanism_version=bad_version))
    for bad_relation in ("反例", None, "不正", 123):
        with pytest.raises(Hold, match="RELATION_MISMATCH"):
            concept_trial.validate_pin(k03_sel, replace(k03_pin, expected_relation=bad_relation))

    # Exported constant consistency and disjointness (N1).
    assert concept_trial.DECISION_STATUSES == {
        "APPLICABLE",
        "NOT_APPLICABLE",
        "UNCONFIRMED",
        "OUT_OF_SCOPE",
    }
    assert sum(len(v) for v in concept_trial.NOT_APPLICABLE_BY_CONCEPT.values()) == 9
    assert sum(len(v) for v in concept_trial.UNCONFIRMED_BY_CONCEPT.values()) == 7
    assert concept_trial.OUT_OF_SCOPE_REASONS == {"NO_TOPIC", "UNSUPPORTED_CONCEPT"}
    assert concept_trial.NOT_APPLICABLE_REASONS == frozenset().union(
        *concept_trial.NOT_APPLICABLE_BY_CONCEPT.values()
    )
    assert concept_trial.UNCONFIRMED_REASONS == frozenset().union(
        *concept_trial.UNCONFIRMED_BY_CONCEPT.values()
    )
    assert concept_trial.K05_NOT_APPLICABLE_REASONS == {
        "RERANK_ONLY",
        "QUALITY_CLAIM_ONLY",
        "PRE_SEARCH_FILTER_ONLY",
        "WITH_BACKFILL",
    }
    assert concept_trial.NOT_APPLICABLE_REASONS.isdisjoint(concept_trial.UNCONFIRMED_REASONS)
    assert concept_trial.NOT_APPLICABLE_REASONS.isdisjoint(concept_trial.OUT_OF_SCOPE_REASONS)
    assert concept_trial.UNCONFIRMED_REASONS.isdisjoint(concept_trial.OUT_OF_SCOPE_REASONS)

    # Strict bool/manual_pin/selection.included checks
    for bad_pin in (
        replace(k03_pin, manual_pin=False),
        replace(k03_pin, manual_pin=1),
        replace(k03_pin, applicable=1),
        replace(k03_pin, applicable=0),
    ):
        with pytest.raises(Hold, match="PURPOSE_DENIED"):
            concept_trial.validate_pin(k03_sel, bad_pin)

    excluded_sel = select(
        k03_sel.event,
        dict(
            primary=None,
            topic=None,
            related=[],
            strength="該当なし",
            relation=None,
            reason="架空の対象外記事。",
            evidence=None,
            condition=None,
            deadline=None,
            deadline_evidence=None,
            nearest_topic="K03",
            proximity="低",
        ),
    )
    assert excluded_sel.included is False
    excluded_pin = concept_trial.pin_for(excluded_sel, applicable=False, reason="NO_TOPIC")
    with pytest.raises(Hold, match="PURPOSE_DENIED"):
        concept_trial.validate_pin(excluded_sel, excluded_pin)

    with pytest.raises(Hold, match="INVALID_PIN"):
        concept_trial.validate_pin(k03_sel, "not-a-pin")


def test_v2_legacy_proof_and_pin_digest_are_rejected():
    sel, entry, pin, conn, base = _k03_fixture()
    art = concept_trial.assemble_article(base, sel, (), pin, conn).article
    bundle = concept_trial.build_check_bundle(art, sel, GRANTS, pin, conn)
    assert concept_trial.PIN_POLICY_VERSION == "concept-pin-v3"
    assert concept_trial.TRIAL_POLICY_VERSION == "concept-trial-v3"

    legacy_pin_digest = digest(
        encoded(
            [
                "concept-pin-v2",
                pin.applicable,
                pin.reason,
                pin.event_id,
                pin.source_url,
                pin.source_version,
                pin.facts_digest,
                list(pin.fact_indices),
                pin.expected_relation,
                pin.mechanism_version,
                pin.manual_pin,
            ]
        )
    )
    legacy_ref = digest(
        encoded(
            [
                "concept-trial-v2",
                claims.reference(sel, art, GRANTS),
                entry["version"],
                legacy_pin_digest,
                concept_trial._connection_digest(conn),
                digest(mechanisms.guide("check").encode("utf-8")),
                digest(encoded(concept_trial.CONCEPT_CHECK_CRITERIA)),
            ]
        )
    )
    legacy_reply = _valid_check_reply(bundle, reference=legacy_ref)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, legacy_reply)

    legacy_proof = concept_trial.ConceptProof(
        reference=legacy_ref,
        article_digest=concept_trial._article_digest(art),
        mechanism_version=entry["version"],
        pin_digest=legacy_pin_digest,
        connection_digest=concept_trial._connection_digest(conn),
        manual_pin=True,
    )
    legacy_approval = concept_trial.approve(art, legacy_proof, owner_approved=True)
    assert (
        concept_trial.can_publish(art, sel, GRANTS, pin, conn, legacy_proof, legacy_approval)
        is False
    )


def test_downstream_never_runs_for_non_applicable_or_unknown_status(monkeypatch):
    calls: list[str] = []

    def spy(name):
        def _fail(*args, **kwargs):
            calls.append(name)
            raise AssertionError(f"downstream {name} must not be called")

        return _fail

    monkeypatch.setattr(concept_trial, "generated_article", spy("generated_article"))
    monkeypatch.setattr(concept_trial, "concept_reference", spy("concept_reference"))
    monkeypatch.setattr(claims, "criteria", spy("claims.criteria"))
    monkeypatch.setattr(claims, "sentences", spy("claims.sentences"))
    monkeypatch.setattr(claims, "verify_claims", spy("claims.verify_claims"))

    k03_sel, entry, k03_pin, conn, base = _k03_fixture()
    k04_sel, _, _, _, _ = _k04_fixture()
    k05_sel, _, _, _, _ = _k05_fixture()
    k06_sel = _make_selection("spy-k06", 6, "K06", ("架空。", "条件。"))
    sel_by_concept = {
        concept_trial.K03_CONCEPT: k03_sel,
        concept_trial.K04_CONCEPT: k04_sel,
        concept_trial.K05_CONCEPT: k05_sel,
    }
    dummy_art = replace(base, explanation=entry["mechanism"] + conn.sentence)
    valid_proof = concept_trial.ConceptProof(
        reference="r",
        article_digest="a",
        mechanism_version=entry["version"],
        pin_digest="p",
        connection_digest="c",
        manual_pin=True,
    )
    valid_approval = concept_trial.ApprovalRecord(
        reference="r",
        article_digest="a",
        mechanism_version=entry["version"],
        pin_digest="p",
        connection_digest="c",
        owner_approved=True,
    )
    cases: list[tuple] = []
    # All 9 grounded NOT_APPLICABLE pairs
    for concept, reasons in concept_trial.NOT_APPLICABLE_BY_CONCEPT.items():
        for reason in sorted(reasons):
            cases.append((sel_by_concept[concept], reason, (0,)))
    # All 7 UNCONFIRMED pairs
    for concept, reasons in concept_trial.UNCONFIRMED_BY_CONCEPT.items():
        for reason in sorted(reasons):
            cases.append((sel_by_concept[concept], reason, ()))
    # Both OUT_OF_SCOPE reasons (NO_TOPIC across lectures 3/4/5 + UNSUPPORTED_CONCEPT)
    for lecture in (3, 4, 5):
        cases.append(
            (
                _make_selection(f"spy-no-topic-{lecture}", lecture, None, ("架空。", "条件。")),
                "NO_TOPIC",
                (),
            )
        )
    cases.append((k06_sel, "UNSUPPORTED_CONCEPT", ()))

    for sel, reason, indices in cases:
        pin = concept_trial.pin_for(sel, applicable=False, reason=reason, fact_indices=indices)
        with pytest.raises(Hold, match=reason):
            concept_trial.assemble_article(base, sel, (), pin, conn)
        with pytest.raises(Hold, match=reason):
            concept_trial.build_check_bundle(dummy_art, sel, GRANTS, pin, conn)
        with pytest.raises(Hold, match=reason):
            concept_trial.verify_check_reply(dummy_art, sel, GRANTS, pin, conn, {})
        assert (
            concept_trial.can_publish(
                dummy_art, sel, GRANTS, pin, conn, valid_proof, valid_approval
            )
            is False
        )
    # Defensive check: even if validate_pin returns an unknown status or non-MATCHED reason, stop.
    for fake_decision in (
        concept_trial.ConceptDecision("UNKNOWN_STATUS", "MATCHED", True, entry=entry),
        concept_trial.ConceptDecision("APPLICABLE", "OTHER", True, entry=entry),
        concept_trial.ConceptDecision("APPLICABLE", "MATCHED", True, entry=None),
    ):
        monkeypatch.setattr(concept_trial, "validate_pin", lambda _s, _p, d=fake_decision: d)
        with pytest.raises(Hold, match="INVALID_PIN"):
            concept_trial.assemble_article(base, k03_sel, (), k03_pin, conn)
        with pytest.raises(Hold, match="INVALID_PIN"):
            concept_trial.build_check_bundle(dummy_art, k03_sel, GRANTS, k03_pin, conn)
        with pytest.raises(Hold, match="INVALID_PIN"):
            concept_trial.verify_check_reply(dummy_art, k03_sel, GRANTS, k03_pin, conn, {})
        assert (
            concept_trial.can_publish(
                dummy_art, k03_sel, GRANTS, k03_pin, conn, valid_proof, valid_approval
            )
            is False
        )
    assert calls == []
