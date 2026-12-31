"""Offline operator decisions with fixed responses, including the loopback form."""

import json
import re

import pytest
from test_admin_openapi import contract as contract
from test_daily_http import app as app
from test_daily_pages import sample
from test_early_operations import isolated as isolated
from test_operations import call, wake
from test_operations import env as env
from test_six_articles import approval, edit, paper

from pjt03.adapters import models
from pjt03.common.config import Hold
from pjt03.daily import early
from pjt03.reader.contract import Validator


def test_recheck_requires_current_warning_ids_before_publication(isolated, monkeypatch, contract):
    import test_six_articles as six

    store, clock = isolated
    original = six.script

    def scripted(*args, **kwargs):
        original(*args, **kwargs)
        send = models.send_once

        def reply(route, prompt, data, *a, **kw):
            wire = send(route, prompt, data, *a, **kw)
            if "sentences" in json.loads(data):
                response = json.loads(wire.body["text"])
                fields = {tag: field for tag, field, _ in json.loads(data)["sentences"]}
                for claim in response["claims"]:
                    result = claim["verdicts"][0]
                    if fields[claim["tag"]] == "detail":
                        result.update(verdict="不足", reason="条件が不明。")
                        claim["verdicts"].append(dict(result, evidence=[], reason="対象も不明。"))
                    if result["kind"] == "inference":
                        result.update(verdict="前提不足", reason="確認専用の理由。")
                wire.body["text"] = json.dumps(response, ensure_ascii=False)
            return wire

        monkeypatch.setattr(models, "send_once", reply)

    monkeypatch.setattr(six, "script", scripted)
    monkeypatch.setitem(six.SIX, "detail", "評価用の質問を987件変更した。")
    monkeypatch.setitem(six.SIX, "title", "質問を888件集計")
    calls = paper(isolated, monkeypatch)
    assert calls == ["rss", "select", "article", "check"]

    def current():
        view = call(isolated, "admin/desk")
        contract.validate(view)
        (item,) = view["articles"]
        assert "warning_refs" not in item
        return item

    item = current()
    assert item["state"] == "READY" and "auto_repair" not in item
    warnings = item["warnings"]
    assert {w["field"] for w in warnings} == {"title", "detail", "explanation", "focus"}
    assert len({w["id"] for w in warnings}) == len(warnings)
    assert all(("machine_reason" in w) == (w["code"] == "NUMBER_MISMATCH") for w in warnings)
    (title,) = [w for w in warnings if w["field"] == "title"]
    assert title["verdict"] == "一致" and title["reason"] == "架空の照合。"
    assert title["highlights"] == ["888件"] and title["citations"]
    detail = [w for w in warnings if w["field"] == "detail"]
    assert [w["code"] for w in detail] == ["FACT_SHORTAGE", "NUMBER_MISMATCH"] * 2
    assert [w["reason"] for w in detail] == ["条件が不明。"] * 2 + ["対象も不明。"] * 2
    assert [bool(w["citations"]) for w in detail] == [True, True, False, False]
    assert all(w["verdict"] == "不足" and w["text"] == six.SIX["detail"] for w in detail)
    assert all(w["highlights"] == ["987件"] for w in detail[1::2])
    for w in warnings:
        if w["code"] == "PREMISE_SHORTAGE":
            assert w["verdict"] == "前提不足" and not w["citations"] and w["references"]
    row = store.get("NEWS", item["id"])
    assert all("text" not in w and "reason" not in w for w in row["evidence"]["warning_refs"])
    reviews = [dict(id=w["id"], decision="ok") for w in warnings]
    req = approval(item)
    for bad in [
        req,
        dict(req, action="approve_both"),
        dict(req, warning_reviews=reviews, confirmed=False),
        *[
            dict(req, warning_reviews=values)
            for values in [
                [],
                *[reviews[:i] + reviews[i + 1 :] for i in range(len(reviews))],
                reviews + [reviews[0]],
                [reviews[0]] * len(reviews),
                [dict(reviews[0], decision="fix"), *reviews[1:]],
                [dict(reviews[0], id="0" * 64), *reviews[1:]],
                [dict(reviews[0], extra=True), *reviews[1:]],
            ]
        ],
    ]:
        with pytest.raises(Hold):
            call(isolated, "admin/decision", bad)
    edit(isolated, item, discussion="別の観点ならどう比較しますか？")
    assert "warnings" not in current()
    assert "warning_refs" not in store.get("NEWS", item["id"])["evidence"]
    clock.advance(900)
    assert wake(isolated) == "READY"
    revised = current()
    for old in (req, approval(revised)):
        with pytest.raises(Hold):
            call(isolated, "admin/decision", dict(old, warning_reviews=reviews))
    accepted = [dict(id=w["id"], decision="ok") for w in revised["warnings"]]
    valid = dict(approval(revised), warning_reviews=accepted[::-1])
    Validator({**contract.schema, "$ref": "#/components/schemas/SixApproval"}).validate(valid)
    call(isolated, "admin/decision", valid)
    assert "warnings" not in current()
    clock.at = early.START.replace(day=17, hour=7)
    assert wake(isolated) == "PUBLISHED"
    for path in ("v1/news", "v1/news/" + item["id"]):
        public = json.dumps(call(isolated, path), ensure_ascii=False)
        assert (
            "warning" not in public
            and "確認専用の理由" not in public
            and "対象も不明" not in public
            and "machine_reason" not in public
            and all(r["id"] not in public for r in accepted)
        )


def test_loopback_warning_controls_and_escaping(app):
    desk, req = app
    key = "a" * 64
    w = dict(
        id=key,
        code="COUNT_UNIT",
        field="summary",
        text="資料に40件",
        highlights=["40件"],
        reason="<理由>",
        citations=[],
        references=[dict(tag="S001", text="<参考>")],
    )
    desk.admin.return_value = [
        sample(
            version=3,
            state="READY",
            article_format="six",
            question=None,
            detail="架空。",
            warnings=[w],
        )
    ]
    status, _, html = req("/admin", auth=True)
    assert status == 200 and "<mark>40件</mark>" in html and "引用なし" in html
    assert "参考（引用外）" in html and "&lt;参考&gt;" in html and "&lt;理由&gt;" in html
    assert "要修正" in html and "問題なし" in html and "1件確認済み" in html
    token = re.search(r'name="token" value="([^"]+)"', html).group(1)
    field = "warning_" + key
    form = dict(
        id="abc",
        version=3,
        reason="確認",
        action="approve",
        token=token,
        confirmed="yes",
        confirmed_article_format="six",
    )
    for invalid in ("unknown", ["ok", "ok"]):
        assert req("/admin", form | {field: invalid}, auth=True)[0] == 400
    assert req("/admin", form | {field: "ok"}, auth=True)[0] == 303
    assert desk.decide.call_args.kwargs["warning_reviews"] == [dict(id=key, decision="ok")]


def _project(args):
    from dataclasses import asdict

    from test_six_warnings import verify_claims

    from pjt03.daily.warnings import attach, set_proof

    proof = verify_claims(*args)
    evidence = dict(facts=args[1].event.lead.facts)
    set_proof(evidence, asdict(proof))
    row = dict(sk="fixture", revision=1, state="READY", proof_binding="fixed", evidence=evidence)
    view = {}
    attach(row, view)
    assert evidence["warning_refs"] == proof.warnings
    return view["warnings"]


@pytest.mark.parametrize("unit", ["万トークン", "億件", "兆件", "百万台", "万 GB", "億人"])
def test_scale_in_article_citation_and_reference_is_display_only(unit):
    from test_six_warnings import case, verify_claims

    from pjt03.daily.pages import _warning

    args = case(
        "入力100" + unit + "当たり", "入力200" + unit + "当たり", title="入力200" + unit + "当たり"
    )
    (ref,) = verify_claims(*args).warnings
    assert ref["category"] == "OUTSIDE_EVIDENCE" and ref["spans"] == [[2, 5]]
    (w,) = _project(args)
    assert w["highlights"] == ["200" + unit] and w["text"] == args[0].title
    assert "highlights" not in w["citations"][0]
    assert w["references"][0]["highlights"] == ["200" + unit]
    html = _warning(w)
    assert html.count(f"<mark>200{unit}</mark>") == 2 and f"<mark>100{unit}</mark>" not in html
    assert "機械検査" in html and "照合AI「一致」" in html
    assert verify_claims(*args).warnings == (ref,)


def test_separate_numeric_reasons_and_sources():
    from test_six_warnings import case

    price, total = _project(case("API at $0.50 in and $2 out", title="出力0.50ドル、総額は5ドル"))
    assert price["id"] != total["id"] and price["machine_reason"] != total["machine_reason"]
    assert price["highlights"] == ["0.50ドル"] and total["highlights"] == ["5ドル"]
    assert price["citations"][0]["highlights"] == ["$0.50"]
    assert "highlights" not in total["citations"][0]
    (date,) = _project(
        case("受付開始日は2026年8月14日。締切日は2026年9月1日。", title="締切日は2026年8月")
    )
    assert "日付" in date["machine_reason"] and date["highlights"] == ["2026年8月"]
    (amount,) = _project(case("入力100兆円当たり", title="入力200兆円当たり"))
    assert amount["highlights"] == ["200兆円"]
    assert "highlights" not in amount["citations"][0]
    (interval,) = _project(case(title="比較は3〜5件"))
    assert interval["highlights"] == ["3〜5件"]


@pytest.mark.parametrize("code", ["BARE_NUMBER", "COUNT_UNIT"])
def test_prior_warning_binding_and_confirmation(isolated, monkeypatch, code):
    import test_six_articles as six

    from pjt03.common.config import digest, encoded
    from pjt03.daily.approval import bind_draft, proof_binding

    store, _ = isolated
    monkeypatch.setitem(six.SIX, "title", "計40件" if code == "COUNT_UNIT" else "架空の40")
    paper(isolated, monkeypatch)
    (item,) = six.desk(isolated)["articles"]
    row = store.get("NEWS", item["id"])
    (ref,) = row["evidence"]["warning_refs"]
    ref.pop("category")
    ref["code"] = code
    bind_draft(row)
    row["proof_binding"] = proof_binding(row)
    store.commit(row)
    (prior,) = six.desk(isolated)["articles"]
    (w,) = prior["warnings"]
    key = digest(encoded([item["id"], prior["version"], row["proof_binding"], 0]))
    assert w["code"] == code and w["id"] == key and w["verdict"] == "一致"
    assert w["machine_reason"] and w["reason"] == "架空の照合。"
    with pytest.raises(Hold, match="REVIEW_REQUIRED"):
        call(isolated, "admin/decision", approval(prior))
    call(
        isolated,
        "admin/decision",
        dict(approval(prior), warning_reviews=[dict(id=key, decision="ok")]),
    )


def test_stored_warning_cannot_be_removed_to_bypass_review(isolated, monkeypatch):
    import test_six_articles as six

    from pjt03.daily.approval import bind_draft

    store, _ = isolated
    monkeypatch.setitem(six.SIX, "title", "計888件")
    paper(isolated, monkeypatch)
    (item,) = six.desk(isolated)["articles"]
    row = store.get("NEWS", item["id"])
    del row["evidence"]["warning_refs"]
    bind_draft(row)
    store.commit(row)
    (changed,) = six.desk(isolated)["articles"]
    with pytest.raises(Hold, match="REVISION_MISMATCH"):
        call(isolated, "admin/decision", approval(changed))


@pytest.mark.parametrize(
    "target,source,expected",
    [
        ("2台", "two devices, 430 Hz, 6 tests", ["two"]),
        ("2台", "two-GPU, 12 devices, 2.5 GB, 2,000 trials", ["two"]),
        ("2台", "twosome, 12 devices, 2.5 GB, 2,000 trials", []),
        ("1台", "a single machine, 110 Hz", ["single"]),
        ("100万トークン", "per million tokens, 100 trials", ["million tokens"]),
        ("100万トークン", "two million tokens, 100 trials", []),
        ("200万トークン", "入力200万トークン、出力100万トークン", ["200万トークン"]),
        ("200万トークン", "two million tokens, 200 Hz", ["two million tokens"]),
        ("200万トークン", "2,000,000 tokens, 200 tests", ["2,000,000 tokens"]),
        ("200万トークン", "200億トークン、200件", []),
    ],
)
def test_only_comparable_numbers_in_citation_and_reference(target, source, expected):
    from copy import deepcopy

    from pjt03.daily.warnings import attach

    # A saved machine warning exercises display even if today's checker accepts the wording.
    claim = dict(field="title", sentence=0, text=target, verdict="一致", reason="架空。")
    ref = dict(
        claim=0,
        code="NUMBER_MISMATCH",
        category="UNIT_DIFFERENCE",
        citations=["S001"],
        references=["S002"],
        spans=[[0, re.match(r"\d+", target).end()]],
    )
    evidence = dict(facts=[source, source], claims=[claim], warning_refs=[ref])
    row = dict(sk="fixture", revision=1, state="READY", proof_binding="fixed", evidence=evidence)
    before = deepcopy(row)
    view = {}
    attach(row, view)
    (w,) = view["warnings"]
    assert row == before and w["highlights"] == [target]
    for item in w["citations"] + w["references"]:
        assert item["text"] == source and item.get("highlights", []) == expected


def test_operator_highlights_do_not_split_larger_numbers_or_words():
    from pjt03.daily.pages import _highlighted

    text = "two devices, twosome, 2 tests, 12, 1.2, 2.5, 2,000"
    assert _highlighted(dict(text=text, highlights=["two", "2"])) == (
        "<mark>two</mark> devices, twosome, <mark>2</mark> tests, 12, 1.2, 2.5, 2,000"
    )
