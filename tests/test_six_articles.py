"""Fictional six-field drafts, from selection through approval and the reader contract."""

import json

import pytest
from test_admin_openapi import contract as contract
from test_early_discovery import request_draft, services
from test_early_harvest import ir
from test_early_operations import isolated as isolated
from test_operations import call, mock_services, wake
from test_operations import env as env
from test_operator_quality import desk
from test_paper_pilot import SAMPLE

from pjt03.adapters import models
from pjt03.common.config import Hold
from pjt03.daily import early
from pjt03.editorial.checks import SIX_FIELDS, parse_article
from pjt03.reader.contract import ApiError, Validator, validate

SIX = dict(
    SAMPLE["responses"]["article"],
    detail="評価に使う質問の種類を変更した。",
    discussion="999件の場合ならどう比較しますか？",
)
FORMAT = {"article_format": "six"}
OLD_KEYS = {
    "related",
    "topic",
    "nearest_topic",
    "topics",
    "related_angles",
    "criteria",
    "course_matches",
}


def check_payload(stage, payload):
    from pjt03.editorial.selection import LECTURES

    assert OLD_KEYS.isdisjoint(payload)
    if stage == "select":
        assert payload["lectures"] == LECTURES
    if stage == "article":
        selected = payload["selection"]
        assert OLD_KEYS.isdisjoint(selected)
        if "correction" not in payload:
            assert payload["lecture"] == LECTURES[str(selected["primary"])]
    if stage == "check":
        assert not {"lecture", "lectures", "selection"}.intersection(payload)


def script(monkeypatch, calls, *, fail=0, fail_from=1, brief=False, allow_short_after=None):
    send = models.send_once

    def reply(route, prompt, data, *args, **kwargs):
        wire = send(route, prompt, data, *args, **kwargs)
        stage = calls[-1]
        payload = json.loads(data)
        check_payload(stage, payload)
        if stage == "article" and "correction" in payload:
            change = dict(
                field="detail", position=1, after="試験に使う質問を変えた。", fact_indices=[0]
            )
            wire.body["text"] = json.dumps(dict(changes=[change]), ensure_ascii=False)
        elif stage == "article":
            assert "6項目" in prompt and "related_angles" not in payload
            draft = dict(SIX)
            if "repair_request" in payload or "revision_request" in payload:
                request = payload.get("repair_request") or payload["revision_request"]
                assert set(request["previous"]) == set(SIX_FIELDS)
                draft["title"] += "の検証"
            if brief:
                del draft["detail"]
            wire.body["text"] = json.dumps(draft, ensure_ascii=False)
        elif stage == "check":
            assert "999件" not in str(payload)
            claims = []
            units = [tag for tag, _ in payload["source_data"]["facts"]]
            expected = set(SIX_FIELDS) - {"discussion"}
            if allow_short_after is not None and calls.count("check") > allow_short_after:
                expected.remove("detail")
            assert {x[1] for x in payload["sentences"]} == expected
            for tag, field, _ in payload["sentences"]:
                fact = field in ("title", "summary", "detail")
                verdict = dict(
                    kind="fact" if fact else "inference",
                    verdict="一致" if fact else "妥当",
                    evidence=units if fact else ["A03"],
                    reason="架空の照合。",
                )
                if field == "detail" and fail_from <= calls.count("check") <= fail:
                    verdict["verdict"] = "矛盾"
                claims.append(dict(tag=tag, verdicts=[verdict]))
            wire.body["text"] = json.dumps(
                dict(reference=payload["reference"], claims=claims), ensure_ascii=False
            )
        return wire

    monkeypatch.setattr(models, "send_once", reply)


def paper(isolated, monkeypatch, **kwargs):
    calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw), legacy=False)
    script(monkeypatch, calls, **kwargs)
    assert wake(isolated) == "DONE"
    assert "question" not in calls
    return calls


def approval(item):
    return dict(
        id=item["id"],
        version=item["version"],
        action="approve",
        reason="問いと注意を確認",
        confirmed=True,
        confirmed_article_format="six",
    )


def edit(env, item, **changes):
    content = {k: item[k] for k in SIX_FIELDS if k in item}
    call(
        env,
        "admin/edit",
        dict(
            id=item["id"],
            version=item["version"],
            kind="release_hold" if item.get("release_hold") else "article",
            changes=content | changes,
            reason="原稿を見直した",
        ),
    )


def test_six_confirmation_and_publication(isolated, monkeypatch, contract):
    store, clock = isolated
    calls = paper(isolated, monkeypatch)
    assert calls == ["rss", "select", "article", "check"]
    view = desk(isolated)
    contract.validate(view)
    (item,) = view["articles"]
    assert item["article_format"] == "six" and not item["with_question"]
    for bad in (
        dict(item, article_format="other"),
        dict(item, with_question=True),
        dict(item, significance="混在"),
        {k: v for k, v in item.items() if k != "article_format"},
    ):
        assert not contract.is_valid(dict(view, articles=[bad]))
    with pytest.raises(Hold):
        edit(isolated, item, article_format="six")
    assert not item.get("question") and "question_issue" not in item
    assert not item["flags"] and all(c["field"] != "discussion" for c in item["claims"])
    assert all(a["stage"] != "question" for a in store.query("PROBE#" + item["date"], "TRY#"))
    request = approval(item)
    schema = Validator({**contract.schema, "$ref": "#/components/schemas/SixApproval"})
    schema.validate(request)
    projection = dict(item)
    del projection["article_format"], projection["detail"]
    old = approval(projection)
    del old["confirmed_article_format"]
    for bad in [
        old,
        dict(request, confirmed=False),
        dict(request, confirmed_article_format="unknown"),
        dict(request, confirmed_article_format="legacy"),
        dict(request, action="approve_both"),
        dict(old, action="approve_question"),
    ]:
        with pytest.raises(Hold):
            call(isolated, "admin/decision", bad)
    call(isolated, "admin/decision", request)
    (approved,) = desk(isolated)["articles"]
    edit(isolated, approved, discussion="別の888件ではどう比べますか？")
    pending = store.get("NEWS", item["id"])
    assert pending["state"] == "RECHECK" and "seal" not in pending
    clock.advance(900)
    assert wake(isolated) == "READY"
    (current,) = desk(isolated)["articles"]
    assert current["reference"] != item["reference"] and current["state"] == "READY"
    with pytest.raises(Hold):
        call(isolated, "admin/decision", request)
    call(isolated, "admin/decision", approval(current))
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "PUBLISHED"
    detail = call(isolated, "v1/news/" + item["id"])
    assert detail["kind"] == "article" and detail["article_format"] == "six"
    assert detail["body"] == {"detail": SIX["detail"]}
    (card,) = call(isolated, "v1/news")["items"]
    assert card["related"] == detail["article"]["related"] == []
    row = store.get("NEWS", item["id"])
    for data in (row["item"], row["selection"], item, current):
        assert OLD_KEYS.isdisjoint(data)
        assert data["primary"] == card["primary"]

    assert "888件" in detail["commentary"]["discussion"]
    assert "question" not in detail and "operation" not in detail
    validate("NewsDetail", detail)
    quiet = dict(detail, record_events=False)
    quiet.pop("event_token", None)
    validate("NewsDetail", quiet)
    for bad in (
        dict(quiet, kind="pending"),
        dict(quiet, related_note="追記"),
        dict(quiet, body={}),
        dict(quiet, body=dict(quiet["body"], example="混在")),
    ):
        with pytest.raises(ApiError):
            validate("NewsDetail", bad)
    assert "question" not in calls


@pytest.mark.parametrize("action", ["approve", "approve_both"])
def test_legacy_short_approval_requires_question_confirmation(
    isolated, monkeypatch, contract, action
):
    mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
    assert wake(isolated) == "DONE"
    (old,) = desk(isolated)["articles"]
    assert not {"detail", "article_format"} & old.keys()
    req = dict(approval(old), action=action, confirmed_article_format="legacy")
    Validator({**contract.schema, "$ref": "#/components/schemas/LegacyApproval"}).validate(req)
    del old["discussion"]
    for bad in (
        approval(old),
        dict(req, confirmed=False),
        dict(req, version=req["version"] + 1),
        {k: v for k, v in req.items() if k != "confirmed_article_format"},
    ):
        with pytest.raises(Hold):
            call(isolated, "admin/decision", bad)
    call(isolated, "admin/decision", req)
    assert desk(isolated)["articles"][0]["state"] == "APPROVED"


@pytest.mark.parametrize(
    "patch",
    [
        dict(article_format="other"),
        dict(significance="余分"),
        dict(example="混入"),
        dict(related_note="余分。"),
        dict(focus="一。二。三。"),
        dict(discussion="どうする？なぜ？"),
        dict(discussion="問いではない。"),
        dict(detail="長" * 301),
        dict(detail=" "),
        dict(detail=SIX["summary"]),
        dict(question=SAMPLE["responses"]["question"]),
    ],
)
def test_invalid_six(patch):
    with pytest.raises(Hold):
        parse_article(SIX | FORMAT | patch)


def test_six_no_short_fallback(isolated, monkeypatch):
    calls = paper(isolated, monkeypatch, brief=True)
    assert "check" not in calls and not desk(isolated)["articles"]


def held_release(isolated, monkeypatch, *, fail=2, allow_short_after=None):
    from pjt03.daily import jobs

    _, clock = isolated
    monkeypatch.setattr(jobs, "GROUNDED_EDITION", early.START.date())
    calls, _, _ = services(isolated, monkeypatch, empty=True, legacy=False)
    script(
        monkeypatch,
        calls,
        fail=fail,
        allow_short_after=allow_short_after,
    )
    assert wake(isolated) == "WAITING"
    request_draft(isolated, call(isolated, "admin/discovery"))
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    return calls


@pytest.mark.parametrize(
    "damage", ["format", "both", "hash", "outer", "unknown", "text", "proposal", "triple", None]
)
def test_release_repair_and_recheck(isolated, monkeypatch, contract, damage):
    from pjt03.operations.release_edit import PREFIX

    store, clock = isolated
    calls = held_release(
        isolated,
        monkeypatch,
        fail=2 if damage == "proposal" else 3,
        allow_short_after=2 if damage == "triple" else None,
    )
    view = desk(isolated)
    contract.validate(view)
    (held,) = view["articles"]
    assert held["state"] == "HELD" and held["article_format"] == "six"
    assert OLD_KEYS.isdisjoint(held)
    assert calls.count("check") == 2 and "question" not in calls
    if damage == "proposal":
        from test_correction import PROPOSALS, REVISIONS, pbody, rbody, step

        call(isolated, PROPOSALS, pbody(held))
        review = step(isolated)
        call(isolated, REVISIONS, rbody(review, review["correction"]["proposal_set"]))
        ready = step(isolated)
        contract.validate(desk(isolated))
        assert ready["state"] == "READY" and ready["article_format"] == "six"
        prior = ready["correction"]["last_revision"]["prior_body"]
        assert prior["article_format"] == "six" and prior["detail"] != ready["detail"]
        call(isolated, "admin/decision", approval(ready))
        return
    if damage == "triple":
        edit(isolated, held, discussion="どの条件で比較したいですか？")
    else:
        edit(isolated, held, detail="検索の比較には別々の質問を使った。")
    if damage:
        (entry,) = store.query("CACHE", PREFIX)
        row = entry["draft"]
        assert entry["draft_format"] == "six"
        if damage == "outer":
            del entry["draft_format"]
        elif damage == "unknown":
            entry["draft_format"] = "unknown"
        elif damage == "triple":
            del row["draft_binding"], row["item"]["article_format"], row["item"]["detail"]
        elif damage in ("format", "both"):
            del row["item"]["article_format"]
            if damage == "both":
                del row["item"]["detail"]
        elif damage == "hash":
            del row["draft_binding"]
        else:
            row["item"]["discussion"] = "すり替えた問い？"
        if damage in ("outer", "unknown"):
            from pjt03.daily.approval import bind_draft

            bind_draft(
                row, entry["revision"]
            )  # Keep the inner version valid to isolate the outer check.
        store.commit(entry)
    before = calls[:]
    clock.advance(900)
    wake(isolated)
    (again,) = desk(isolated)["articles"]
    if damage:
        assert calls == before
    assert again["state"] == "HELD"
    if damage:
        with pytest.raises(Hold):
            edit(isolated, again, detail="別の詳細。")
        return
    assert calls == before + ["check"]
    edit(isolated, again, detail="比較の質問を入れ替えた。")
    clock.advance(900)
    wake(isolated)
    (ready,) = desk(isolated)["articles"]
    assert ready["state"] == "READY" and ready["article_format"] == "six"
    assert store.get("NEWS", ready["id"])["draft_format"] == "six"
    call(isolated, "admin/decision", approval(ready))


def test_daily_default(env, monkeypatch, contract):
    from test_operations import start

    calls = mock_services(env, monkeypatch, legacy=False)
    script(monkeypatch, calls)
    start(env)
    assert wake(env) == "DONE"
    assert calls == ["rss", "select", "article", "check"]
    view = call(env, "admin/desk")
    contract.validate(view)
    (draft,) = view["articles"]
    call(env, "admin/decision", approval(draft))


def test_refill_after_rejection(isolated, monkeypatch, contract):
    from test_early_operations import _eight_papers

    _, clock = isolated
    clock.at = early.START.replace(day=24, hour=16)
    calls = _eight_papers(isolated, monkeypatch, legacy=False)
    script(monkeypatch, calls)
    assert wake(isolated) == "DONE"
    ready = desk(isolated)["articles"]
    assert len(ready) == 5
    item = ready[0]
    call(
        isolated,
        "admin/decision",
        dict(
            id=item["id"],
            version=item["version"],
            action="reject",
            reason="対象外",
            confirmed=False,
        ),
    )
    clock.advance(900)
    assert wake(isolated) == "DONE"
    view = desk(isolated)
    contract.validate(view)
    assert calls.count("article") == calls.count("check") == 6
    assert "question" not in calls
    assert all(r["article_format"] == "six" for r in view["articles"])
    assert len({r["id"] for r in view["articles"]} - {r["id"] for r in ready}) == 1


def test_rewrite_keeps_format(isolated, monkeypatch, contract):
    _, clock = isolated
    calls = paper(isolated, monkeypatch)
    (item,) = desk(isolated)["articles"]
    req = approval(item)
    del req["confirmed_article_format"]
    call(isolated, "admin/decision", dict(req, action="rewrite", reason="見出しを修正"))
    clock.advance(900)
    wake(isolated)
    view = desk(isolated)
    contract.validate(view)
    (revised,) = view["articles"]
    assert revised["state"] == "READY"
    assert revised["previous"] == SIX | FORMAT
    assert revised["title"] != item["title"]
    assert revised["article_format"] == "six"
    assert "question" not in calls
    call(isolated, "admin/decision", approval(revised))


@pytest.mark.parametrize("key", SIX_FIELDS)
def test_required_fields(key):
    draft = SIX | FORMAT
    del draft[key]
    with pytest.raises(Hold):
        parse_article(draft)


@pytest.mark.parametrize(
    "damage", ["missing", "format", "both", "outer", "unknown", "question", "text", "version"]
)
def test_recheck_rejects_missing_or_different_version(isolated, monkeypatch, damage):
    from pjt03.daily.approval import check_draft_version

    store, clock = isolated
    calls = paper(isolated, monkeypatch)
    (item,) = desk(isolated)["articles"]
    edit(isolated, item, discussion="どの条件で比較したいですか？")
    row = store.get("NEWS", item["id"])
    assert check_draft_version(row)
    if damage == "outer":
        del row["draft_format"]
    elif damage == "unknown":
        row["draft_format"] = "legacy"
    elif damage == "missing":
        del row["draft_binding"]
    elif damage in ("format", "both"):
        del row["item"]["article_format"]
        if damage == "both":
            del row["item"]["detail"]
    elif damage == "question":
        row["with_question"] = True
    elif damage == "text":
        row["item"]["focus"] = "他の条件に着目する。"
    if damage != "version":
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            check_draft_version(row)
    store.commit(row)
    before = calls[:]
    clock.advance(900)
    wake(isolated)
    after = store.get("NEWS", item["id"])
    assert after["state"] == "HELD" and after["issue"] == "REVISION_MISMATCH"
    assert calls == before


def test_record_brief(isolated, monkeypatch, contract):
    from test_editorial import unanimous
    from test_record_updates import arrange

    _, clock = isolated
    calls, _ = arrange(isolated, monkeypatch)
    monkeypatch.setattr("pjt03.daily.policy.NEW_ARTICLE_FORMAT", "six")
    send = models.send_once
    brief = dict(
        title="公開記録にOrchid 1.1の文書取り込み機能を記載",
        summary="Orchid 1.1は文書を取り込めると一覧に記載された。",
        detail="記録では文書取り込みの選択肢が加わった。",
        explanation="入力方法が変わる場合、同じ評価例で比べたい。",
        focus="形式によって取り込み結果が変わるかを確認する。",
        discussion="どのような文書を比較に使いますか？",
    )

    def reply(route, prompt, data, *args, **kw):
        wire = send(route, prompt, data, *args, **kw)
        check_payload(calls[-1], json.loads(data))
        if calls[-1] == "article":
            assert "短報" in prompt and "6項目" in prompt
            wire.body["text"] = json.dumps(brief)
        elif calls[-1] == "check":
            wire.body["text"] = json.dumps(
                dict(unanimous(brief | FORMAT, [0, 1]), reference=json.loads(data)["reference"])
            )
        return wire

    monkeypatch.setattr(models, "send_once", reply)
    assert wake(isolated) == "WAITING"
    clock.advance(900)
    assert wake(isolated) == "WAITING"
    clock.at = early.START.replace(hour=18, minute=3)
    assert wake(isolated) == "DONE"
    view = desk(isolated)
    contract.validate(view)
    (draft,) = view["articles"]
    assert draft["article_format"] == "six" and draft["detail"] == brief["detail"]
    assert "question" not in calls
    call(isolated, "admin/decision", approval(draft))


def test_bulletin_brief_keeps_detail_and_evidence():
    from test_paper_repair_findings import paper

    from pjt03.editorial.bulletin_policy import Treatment, apply_policy, article_output

    event = paper(("bulletin",))
    treatment = Treatment(adaptive=True, basis=True, split_detail=True)
    prompt = apply_policy("6項目", "article", treatment, event, {}, detail_premises=True, six=True)
    assert "6項目" in prompt and "basis" in prompt and "5項目" not in prompt
    with pytest.raises(Hold):
        article_output(SIX, treatment, event, six=True)
    output = dict(basis=[dict(ref=1, quote=event.lead.facts[1][:35])], draft=SIX)
    assert article_output(output, treatment, event, six=True) == SIX


def test_flag_index_and_reconfirmation(isolated, monkeypatch):
    _, clock = isolated
    paper(isolated, monkeypatch)
    (draft,) = desk(isolated)["articles"]
    edit(isolated, draft, detail="どの条件でも旧方式を上回る。")
    clock.advance(900)
    assert wake(isolated) == "READY"
    (item,) = desk(isolated)["articles"]
    (flag,) = item["flags"]
    assert flag["code"] == "comparison" and item["claims"][flag["claim"] - 1]["field"] == "detail"
    with pytest.raises(Hold):
        call(isolated, "admin/decision", dict(approval(item), confirmed=False))
    call(isolated, "admin/decision", approval(item))


@pytest.mark.parametrize("repair", [False, True], ids=["first", "repair"])
@pytest.mark.parametrize("route", ["arxiv", "web_search", "durability", "bulletin"])
def test_no_route_requests_or_stores_a_quiz(route, repair):
    """Even a refused quiz attempt would leave a trace here. with_question keeps its default."""
    from test_editorial import unanimous
    from test_paper_repair_findings import paper as event_for

    from pjt03.editorial import paper_pilot as pilot

    event = event_for((route,))
    data = {k: v for k, v in SAMPLE["responses"]["select"].items() if k not in OLD_KEYS}
    chosen = pilot.checked_selection(event, data)
    row = dict(selection=pilot.selection_data(chosen), event_id=event.event_id)
    stages, saved = [], []

    def invoke(ev, stage, **fields):
        stages.append(stage)
        if stage == "article":
            prompt, _ = pilot.inputs(ev, stage, daily=True, **fields)
            assert "6項目" in prompt
            return dict(SIX, title=SIX["title"] + "の検証") if "repair_request" in fields else SIX
        assert stage == "check"
        reply = unanimous(SIX | FORMAT, [0, 1]) | dict(reference=fields["reference"])
        if repair and stages.count("check") == 1:
            reply["claims"][0]["verdicts"][0]["verdict"] = "矛盾"
        return reply

    pilot.generate_selected(
        chosen,
        row,
        "test",
        invoke,
        (),
        six=True,
        auto_repair=True,
        product_review=route != "arxiv",
        on_draft=saved.append,
    )
    assert row["status"] == "DRAFT" and saved == [row]
    assert stages == ["article", "check"] * (1 + repair)
    assert set(row["article"]) == set(SIX_FIELDS) | {"article_format"}
    assert not {"question", "question_issue"} & row.keys()


def test_six_paper_response_has_no_model_controlled_format():
    from pjt03.editorial.response import parse_paper_response

    assert parse_paper_response(json.dumps(SIX), six=True, at_limit=True) == SIX
    for invalid in (SIX | FORMAT, SAMPLE["responses"]["article"], dict(SIX, related_note="余分")):
        with pytest.raises(Hold):
            parse_paper_response(json.dumps(invalid), six=True)


def test_recheck_cannot_downgrade_to_legacy(isolated, monkeypatch):
    store, clock = isolated
    calls = paper(isolated, monkeypatch, allow_short_after=1)
    (draft,) = desk(isolated)["articles"]
    edit(isolated, draft, discussion="どの条件で比較したいですか？")
    row = store.get("NEWS", draft["id"])
    assert row["state"] == "RECHECK"
    del row["draft_binding"], row["item"]["article_format"], row["item"]["detail"]
    store.commit(row)
    clock.advance(900)
    wake(isolated)
    (after,) = desk(isolated)["articles"]
    assert calls.count("check") == 1
    assert after["state"] == "HELD"
    with pytest.raises(Hold):
        call(
            isolated,
            "admin/decision",
            dict(
                id=after["id"],
                version=after["version"],
                action="approve",
                confirmed=False,
                reason="旧要求",
            ),
        )
    with pytest.raises(Hold):
        edit(isolated, after, discussion="何を比べますか？")


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("at_approval", [False, True])
def test_latest_edit_receipt_before_recheck_and_approval(
    isolated, monkeypatch, legacy, at_approval
):
    from pjt03.daily.desk import decision_key

    store, clock = isolated
    if legacy:
        calls = mock_services(isolated, monkeypatch, lambda at, **kw: ir(at=at, **kw))
        assert wake(isolated) == "DONE"
    else:
        calls = paper(isolated, monkeypatch)
    (first,) = desk(isolated)["articles"]
    edit(isolated, first, discussion="何を比較したいですか？")
    clock.advance(900)
    assert wake(isolated) == "READY"
    (second,) = desk(isolated)["articles"]
    edit(isolated, second, discussion="どんな条件で試しますか？")
    key = decision_key(store, second["id"], second["version"])
    log = store.get(key["pk"], key["sk"])
    if at_approval:
        clock.advance(900)
        assert wake(isolated) == "READY"
        (ready,) = desk(isolated)["articles"]
    log["after"] = "0" * 64
    store.commit(log)
    if at_approval:
        req = dict(approval(ready), confirmed_article_format="legacy" if legacy else "six")
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            call(isolated, "admin/decision", req)
        return
    before = calls[:]
    clock.advance(900)
    wake(isolated)
    (held,) = desk(isolated)["articles"]
    assert held["state"] == "HELD" and calls == before
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        edit(isolated, held, discussion="何で試しますか？")


def test_valid_held_can_still_be_rejected(isolated, monkeypatch):
    _, clock = isolated
    calls = paper(isolated, monkeypatch, fail=2, fail_from=2)
    (item,) = desk(isolated)["articles"]
    with pytest.raises(Hold, match="INVALID_ACTION"):
        call(
            isolated,
            "admin/edit",
            dict(
                id=item["id"],
                version=item["version"],
                kind="question",
                changes=SAMPLE["responses"]["question"],
                reason="設問を追加",
            ),
        )
    edit(isolated, item, detail="架空の評価を777件試した。")
    clock.advance(900)
    wake(isolated)
    (held,) = desk(isolated)["articles"]
    assert held["state"] == "HELD" and calls.count("check") == 2
    call(
        isolated,
        "admin/decision",
        dict(
            id=held["id"],
            version=held["version"],
            action="reject",
            confirmed=False,
            reason="内容不足",
        ),
    )
    assert desk(isolated)["articles"][0]["state"] == "REJECTED"


@pytest.mark.parametrize("primary", [4, 13])
def test_single_lecture_and_legacy_reference(primary):
    from dataclasses import replace

    from test_paper_repair_findings import paper

    from pjt03.editorial import claims
    from pjt03.editorial.paper_pilot import checked_selection
    from pjt03.editorial.selection import LECTURE_HASH, TOPIC_HASH, saved_selection

    event = paper()
    facts = (
        ("評価基準を変えると運用時の切替条件も変わる。", "運用時の記録から次の評価基準を決める。")
        if primary == 13
        else ("新方式と旧方式で異なる試験問題を用いた。", "運用の事例も付録に収録した。")
    )
    event = replace(event, stories=(replace(event.lead, facts=facts),))
    original = SAMPLE["responses"]["select"]
    legacy = checked_selection(event, original, single=False)
    data = {k: v for k, v in original.items() if k not in OLD_KEYS}
    data.update(
        primary=primary,
        reason="評価と運用の判断の関係が主題。"
        if primary == 13
        else "比較条件をそろえる判断が主題。",
    )
    chosen = checked_selection(event, data)
    assert claims.selection_data(chosen) == data and chosen == saved_selection(event, data)
    draft = parse_article(SIX | FORMAT)
    for sel, catalog in ((legacy, TOPIC_HASH), (chosen, LECTURE_HASH)):
        assert claims.reference(sel, draft, ("test",)) == claims.reference_for_catalog(
            sel, draft, ("test",), catalog
        )
    for key in ("related", "topic", "nearest_topic"):
        with pytest.raises(Hold):
            checked_selection(event, dict(data, **{key: original[key]}))
    for n in (0, 14, True, [4, 13], None):
        with pytest.raises(Hold):
            checked_selection(event, dict(data, primary=n))


@pytest.mark.parametrize("field", ["explanation", "focus"])
@pytest.mark.parametrize(
    "text,verdict,error",
    [
        ("講義の評価条件の観点で、測定条件をそろえて比べたい。", None, None),
        ("講義の評価条件と照らし、屋内での精度80%を比較したい。", "一致", None),
        ("講義の評価条件と照らし、屋内での精度90%を比較したい。", "一致", "NUMBER_MISMATCH"),
        ("講義の評価条件と照らし、屋外での精度80%を比較したい。", "矛盾", "CONTRADICTION"),
        (
            "講義の評価条件と照らし、設定変更で精度が上がった原因を考えたい。",
            "不足",
            "FACT_SHORTAGE",
        ),
    ],
)
def test_lecture_inference_and_source_fact(field, text, verdict, error):
    from dataclasses import replace

    from test_editorial import unanimous
    from test_paper_repair_findings import paper

    from pjt03.editorial import claims
    from pjt03.editorial.paper_pilot import checked_selection

    event = paper()
    event = replace(
        event, stories=(replace(event.lead, facts=("屋内で精度80%を記録した。屋外は未測定。",)),)
    )
    sel = checked_selection(
        event,
        dict(
            primary=4,
            relation="実践",
            strength="中",
            reason="評価の条件が重要。",
            evidence=0,
            condition=None,
            deadline=None,
            deadline_evidence=None,
            proximity=None,
        ),
    )
    body = dict(
        title="評価の結果",
        summary="屋内で精度80%を記録した。",
        detail="屋外は未測定だ。",
        explanation="評価条件をそろえて比較したい。",
        focus="比較範囲に注目したい。",
        discussion="何を比べたいですか？",
        article_format="six",
    )
    body[field] = text
    draft = parse_article(body)
    reply = unanimous(body, [0])
    reply["reference"] = claims.reference(sel, draft, ("test",))
    pos = next(i for i, v in enumerate(claims.sentences(draft)) if v["field"] == field)
    rows = reply["claims"][pos]["verdicts"]
    if verdict:
        rows.append(
            dict(kind="fact", verdict=verdict, evidence=["S001"], reason="架空の固定判定。")
        )

    def verify():
        return claims.verify_claims(draft, sel, ("test",), reply)

    if error == "CONTRADICTION":
        with pytest.raises(Hold, match=error):
            verify()
    else:
        proof = verify()
        assert [w["code"] for w in proof.warnings] == ([error] if error else [])
        assert len([c for c in proof.claims if c.field == field]) == len(rows)
        rows[0]["evidence"] = []
        with pytest.raises(Hold, match="PREMISE_REQUIRED"):
            verify()


def test_preexisting_six_binding_and_new_selection_tampering():
    from copy import deepcopy

    from pjt03.common.config import digest, encoded
    from pjt03.daily.approval import bind_draft, check_draft_version

    original = dict(SAMPLE["responses"]["select"], related=[])
    old = dict(
        sk="paper",
        grant="fixture",
        revision=1,
        draft_format="six",
        selection=original,
        item=dict(SIX, **FORMAT, primary=4, related=[], topic=original["topic"], question=None),
    )
    old["draft_binding"] = digest(encoded(["paper", "fixture", 1, old["item"], None]))
    assert check_draft_version(old)
    for key in ("related", "topic"):
        broken = deepcopy(old)
        del broken["selection"][key]
        with pytest.raises(Hold, match="REVISION_MISMATCH"):
            check_draft_version(broken)

    new = deepcopy(old)
    for key in OLD_KEYS:
        new["selection"].pop(key, None)
        new["item"].pop(key, None)
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        check_draft_version(new)
    bind_draft(new, 0)
    assert check_draft_version(new)
    new["selection"]["reason"] = "保存後に変更した。"
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        check_draft_version(new)
