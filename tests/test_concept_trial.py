"""Offline tests for Issue #40 (K03/K04 concept explanation assembly, check, and gating)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime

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
    assert bundle["pinned_principle"]["mechanism"] == entry["mechanism"]
    assert bundle["pinned_principle"]["holds_when"] == entry["holds_when"]
    assert bundle["pinned_principle"]["must_not_claim"] == entry["must_not_claim"]
    assert bundle["connection"]["relation"] == conn.relation

    reply = _valid_check_reply(bundle)
    proof = concept_trial.verify_check_reply(art, sel, GRANTS, pin, conn, reply)
    assert proof.manual_pin is True
    # Unapproved drafts must never be publishable.
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, None) is False
    with pytest.raises(Hold, match="UNAPPROVED"):
        concept_trial.approve(art, proof, owner_approved=False)

    approval = concept_trial.approve(art, proof, owner_approved=True)
    assert concept_trial.can_publish(art, sel, GRANTS, pin, conn, proof, approval) is True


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
            "SCORE_UPDATE_ONLY",
            4,
            "K04",
            "更新",
            ("同じベンチマークの点数が2点上がったと公表した。", "評価集合の内訳変更は記載がない。"),
        ),
        (
            "NO_TOPIC",
            3,
            None,
            "実践",
            ("架空サービスのロゴ配色を変更した。", "機能や評価条件の変更はない。"),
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
            "AMBIGUOUS",
            4,
            "K04",
            "更新",
            ("評価手順を改善したと発表した。", "重複除去か採点基準変更かは明記されていない。"),
        ),
        (
            "INSUFFICIENT_FACTS",
            3,
            "K03",
            "実践",
            ("新しい設定項目を追加予定と予告した。",),
        ),
    ],
)
def test_not_applicable_cases_stop_before_assembly(reason, lecture, topic, relation, facts):
    strength = "中" if len(facts) < 2 else "強"
    sel = _make_selection(
        f"na-{reason.lower()}", lecture, topic, facts, relation=relation, strength=strength
    )
    pin = concept_trial.pin_for(sel, applicable=False, reason=reason, manual_pin=True)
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
    with pytest.raises(Hold, match=reason):
        concept_trial.assemble_article(base, sel, (), pin, conn)


@pytest.mark.parametrize(
    "lecture,topic", [(1, "K01"), (2, "K02"), (5, "K05"), (6, "K06"), (10, "K10")]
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

    # NOT_APPLICABLE pin also cannot be reused on another event.
    na_pin = concept_trial.pin_for(rate_limit_sel, applicable=False, reason="RATE_LIMIT_ONLY")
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
