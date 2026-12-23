"""Public and operator HTML boundaries, including data hidden from the browser."""

from html import escape

import pytest

from pjt03.daily import pages
from pjt03.learning.scoring import feedback


def sample(**changes):
    return {
        "id": "abc",
        "version": "v03",
        "title": "検索の精度を測るには",
        "original_title": "How queries affect scores",
        "summary": "評価する質問の構成によって検索の精度は変わる。",
        "source": "架空研究所",
        "url": "https://example.org/article?a=1&b=2",
        "state": "PUBLISHED",
        "primary": 4,
        "related": [2, 9],
        "date": "2027-02-08",
        "topic": "K04",
        "strength": "強",
        "relation": "応用",
        "why": "選定の理由",
        "explanation": "講義の解説",
        "focus": "条件の変化に注目",
        "discussion": "何を固定しますか？",
        "question": {
            "situation": "評価用の質問を選ぶなら？",
            "choices": ["案い", "案ろ", "案は"],
            "reasons": ["根拠い", "根拠ろ", "根拠は"],
            "answer": [0, 1],
            "rationale": "正答の根拠",
            "conditions": ["条件い", "条件ろ", "条件は"],
        },
        "facts": ["原文の抜粋"],
        "claims": [
            {
                "kind": "fact",
                "text": "事実のみ",
                "verdict": "一致",
                "reason": "確認済",
                "evidence": [0],
            },
            {
                "kind": "inference",
                "text": "考察のみ",
                "verdict": "妥当",
                "reason": "前提あり",
                "premise_ids": [0],
            },
        ],
        **changes,
    }


def test_search_preserves_filters_escapes_text_and_skips_private_records():
    attack = '"><script>alert(1)</script>'
    item = sample(id="a/b?c", title=attack)
    page = pages.index(
        [sample(state="APPROVED", title="未公開"), item],
        attack,
        attack,
        "4",
        "2027-02-03",
        "2027-02-09",
    )
    assert escape(attack) in page and "<script" not in page
    assert 'href="/news/a%2Fb%3Fc"' in page
    assert '<option value="4" selected>' in page and "第13回" in page
    assert 'name="since" value="2027-02-03"' in page and 'name="through" value="2027-02-09"' in page
    assert "未公開" not in page and "講義の解説" not in page
    assert "該当する記事がありません" in pages.index([], "", "検索", "", "", "")
    assert "掲載中の記事はありません" in pages.index([], "", "", "", "", "")


def test_unanswered_quiz_omits_solutions_and_commentary_from_html():
    item = sample()
    page = pages.detail(item)
    for field in ("title", "summary", "source", "date"):
        assert item[field] in page
    assert "第4回" in page and "第2回・第9回" in page
    assert escape(item["url"]) in page and 'rel="noopener noreferrer"' in page
    assert 'method="post" action="/answer"' in page
    assert 'name="version" value="v03"' in page and 'name="id" value="abc"' in page
    for name in ("choice", "reason"):
        for idx in range(3):
            assert f'name="{name}" value="{idx}" required' in page
    for field in ("relation", "why", "explanation", "discussion", "focus"):
        assert item[field] not in page
    for hidden in ("原文の抜粋", "事実のみ", "考察のみ", "正答の根拠", "条件い", "正解"):
        assert hidden not in page
    assert "評価用の質問を選ぶなら？" in page and "根拠は" in page


def test_answer_and_no_quiz_paths():
    item = sample()
    assert "判断も理由も正解です" in pages.detail(item, feedback(item["question"], 0, 1))
    wrong = pages.detail(item, feedback(item["question"], 0, 2))
    assert "選んだ判断　A（正解）" in wrong and "選んだ理由　3（不正解）" in wrong
    assert "正答の根拠" in wrong and "条件は" in wrong and "講義の解説" in wrong
    plain = pages.detail(sample(question=None))
    assert "講義の解説" in plain and "正答の根拠" not in plain
    for html in (wrong, plain):
        assert "/answer" not in html and "原文の抜粋" not in html


@pytest.mark.parametrize("state", ["READY", "APPROVED", "HIDDEN", "REJECTED"])
def test_nonpublic_content_stays_private(state):
    item = sample(state=state)
    assert item["title"] not in pages.detail(item, feedback(item["question"], 0, 1))


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(0)",
        "data:text/html,oops",
        "//example.org",
        "http://example.org",
        "https://example.org:8888",
        "https://ok.example@evil.example",
        "https://[invalid",
        "https://bad%2eexample.org",
        "https://bad.example\\path",
        'https://bad.example/" onclick="foo',
        "https://bad.example/\n",
        "https://bad.example:invalid",
    ],
)
def test_no_unsafe_source_link(url):
    item = sample(url=url)
    for html in (pages.detail(item), pages.admin([item], "test")):
        assert "原文を開く" not in html and item["source"] in html


def test_operator_can_verify_facts_quiz_and_submit_decision_on_exact_version():
    item = sample(state="READY")
    page = pages.admin([item], 'a" &b')
    assert (
        item["original_title"] in page and "事実・出典 1" in page and "考察・前提の主張 1" in page
    )
    for expected in ("原文の抜粋", "事実のみ", "考察のみ", "正答の根拠", "根拠は", "条件は", "K04"):
        assert expected in page
    assert 'action="/admin" method="post"' in page
    assert 'name="version" value="v03"' in page and 'name="id" value="abc"' in page
    assert 'name="token" value="a&quot; &amp;b"' in page
    assert '<textarea name="reason" maxlength="2000" rows="2" required' in page
    assert 'value="approve"' in page and 'value="approve_both"' in page
    assert 'value="reject"' in page and 'value="hide"' not in page
    assert 'value="approve_both"' not in pages.admin([sample(state="READY", question=None)], "test")
    for state in ("APPROVED", "PUBLISHED"):
        html = pages.admin([sample(state=state)], "test")
        assert 'value="hide"' in html and 'value="approve"' not in html
    for state in ("HIDDEN", "REJECTED"):
        assert "<form" not in pages.admin([sample(state=state)], "test")


@pytest.mark.parametrize(
    ("url", "credit"),
    [
        (
            "https://docs.cloud.google.com/release-notes#December_21_2026",
            "Google Cloud release notes",
        ),
        ("https://developers.cloudflare.com/changelog/post/workers-1.1/", "Cloudflare"),
        ("https://kubernetes.io/blog/2026/12/20/ai-gpu/", "Kubernetes Blog"),
        ("https://durabilitycurve.com/chart/", "The Durability Curve の利用条件"),
        ("https://kubernetes.io.example.org/blog/2026/12/20/ai-gpu/", None),
        ("https://developers.cloudflare.com/changelog/post/../", None),
    ],
)
def test_operator_and_reader_show_licensed_credits_on_article_urls_only(url, credit):
    source = "架空の公開記録を日本語で要約・編集。" if "durabilitycurve" in url else "架空の出典"
    item = sample(url=url, source=source)
    for html in (pages.admin([item], "test"), pages.detail(item)):
        assert source in html
        if credit:
            assert credit in html and "日本語で要約・編集" in html
            assert html.count('href="https://creativecommons.org/licenses/by/4.0/"') == 1
        else:
            assert "CC BY 4.0" not in html


def test_operator_and_reader_cannot_inject_markup():
    x = '"><script>alert(1)</script>'
    item = sample(state="READY", version=x, id=x, facts=[x], title=x)
    item["claims"][0]["reason"] = x
    item["question"]["choices"][0] = x
    for html in (
        pages.error(x),
        pages.admin([item], x),
        pages.detail(item | {"state": "PUBLISHED"}),
    ):
        assert escape(x) in html and "<script" not in html
        assert "default-src 'none'" in html and 'content="same-origin"' in html


def test_operator_sees_original_basis_on_facts_and_inferences_until_retirement():
    edition = sample(state="READY", facts=["<script>原文</script>"])
    html = pages.admin([edition], "private")
    assert html.count("この主張の根拠を読む") == 2
    assert html.count("出典 1　&lt;script&gt;原文&lt;/script&gt;") == 2
    assert "因果関係" in html and "<script>" not in html
    assert "この主張の根拠を読む" not in pages.admin([dict(edition, facts=[])], "private")
    assert "この主張の根拠を読む" not in pages.detail(sample())
