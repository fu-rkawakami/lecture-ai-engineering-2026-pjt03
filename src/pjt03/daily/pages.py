"""Server-rendered daily editions. Public HTML never embeds the operator's record."""

import re
from html import escape
from pathlib import Path
from urllib.parse import quote, urlsplit

from pjt03.daily.revision import BODY_LABELS, QUIZ, SIX_LABELS, fields_for
from pjt03.editorial.flags import LABELS
from pjt03.learning.scoring import Feedback

_STYLE = (Path(__file__).parent / "assets" / "daily.css").read_text(encoding="utf-8")
CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'self'"
_STATES = {
    "RECHECK": "再照合待ち",
    "HELD": "再照合で保留",
    "READY": "確認待ち",
    "APPROVED": "承認済み",
    "PUBLISHED": "掲載中",
    "HIDDEN": "取り下げ",
    "REJECTED": "却下",
}


def _e(value) -> str:
    return escape(str(value))


def _page(title: str, content: str, *, operator=False) -> str:
    label = "運営専用" if operator else "講義とニュース"
    return f"""<!doctype html>
<html lang="ja"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="same-origin">
<meta name="robots" content="noindex,nofollow">
<meta http-equiv="Content-Security-Policy" content="{CSP}">
<title>{_e(title)}｜AIE ニュース</title>
<style>{_STYLE}</style></head>
<body><header><div class="shell bar">
<a class="brand" href="/" aria-label="AIE ニュースの記事一覧">
<svg viewBox="0 0 40 40" width="38" height="38" aria-hidden="true">
<rect x="1" y="1" width="38" height="38" rx="11" fill="#16483e"/>
<path d="M9 12c6 0 8 1 11 4v14c-3-3-6-4-11-4z" fill="#fff"/>
<path d="M22 16c3-3 6-4 10-4v14c-5 0-7 1-10 4z" fill="#bfe6a2"/>
<circle cx="21" cy="10" r="2" fill="#bfe6a2"/></svg>
AIE ニュース</a><span class="eyebrow">{label}</span>
</div></header>
<main class="shell">{content}</main>
<footer class="shell">AI Engineering 2026　 /　 PJT03</footer></body></html>"""


def _credits(item):
    from pjt03.common.attribution import SECONDARY

    labels = {**SECONDARY, "research": "研究論文", "official": "公式発表"}
    lines = []
    for source in item.get("sources") or [
        dict(
            issuer=item["source"],
            url=item["url"],
            kind=item.get("source_kind"),
            published=item.get("source_date"),
        )
    ]:
        kind = labels.get(source.get("kind"), "種別未確認")
        published = source.get("published")
        date_text = _e(published) + " 公開" if published else "公開日未確認"
        link = _source(dict(source=source["issuer"], url=source["url"]))
        lines.append(f"<p>{link}（{kind}）　{date_text}</p>")
    return '<section class="by"><h2>出典</h2>' + "".join(lines) + "</section>"


def _credit(url: str) -> str:
    # Keep the HTML fallback aligned with web/src/source-credits.ts.
    if url == "https://docs.cloud.google.com/gemini-enterprise-agent-platform/release-notes":
        label = "Google Cloud「Gemini platform release notes」を日本語で要約・編集"
    elif re.fullmatch(
        r"https://docs\.cloud\.google\.com/release-notes(?:#[A-Z][a-z]+_[0-9]{2}_[0-9]{4})?", url
    ):
        label = "Google Cloud「Google Cloud release notes」を日本語で要約・編集"
    elif re.fullmatch(
        r"https://developers\.cloudflare\.com/changelog/post/[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*/",
        url,
    ):
        label = "Cloudflare「Changelog」を日本語で要約・編集"
    elif re.fullmatch(
        r"https://kubernetes\.io/blog/[0-9]{4}/[0-9]{2}/[0-9]{2}/[a-zA-Z0-9-]+/", url
    ):
        label = "Kubernetes「Kubernetes Blog」を日本語で要約・編集"
    elif url == "https://durabilitycurve.com/chart/":
        label = "The Durability Curve の利用条件"
    else:
        return ""
    return (
        f'<br>{label}（<a href="https://creativecommons.org/licenses/by/4.0/" '
        'target="_blank" rel="noopener noreferrer">CC BY 4.0</a>）'
    )


def _source(item: dict) -> str:
    name = _e(item["source"])
    url = item["url"]
    if not isinstance(url, str) or re.search(r'[\s\x00-\x1f\x7f\\<>"]', url):
        return name
    try:
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or "%" in parts.netloc
            or parts.port not in (443, None)
        ):
            return name
    except ValueError:
        return name
    return (
        f'<a href="{_e(url)}" target="_blank" rel="noopener noreferrer">'
        f'{name} の原文を開く <span aria-hidden="true">↗</span></a>{_credit(url)}'
    )


def _meta(item: dict) -> str:
    related = "・".join(f"第{_e(n)}回" for n in item.get("related", ()))
    extra = f"<span>関連　{related}</span>" if related else ""
    return f"""<div class="meta">
    <span class="tag">第{_e(item["primary"])}回</span>{extra}
    <time>{_e(item["date"])}</time></div>"""


def _card(item: dict) -> str:
    path = quote(str(item["id"]), safe="")
    label = "記事を読む・判断を試す" if item.get("question") else "記事を読む"
    return f"""<article class="card">
    {_meta(item)}
    <h2><a href="/news/{path}">{_e(item["title"])}</a></h2>
    <p>{_e(item["summary"])}</p>
    <div class="tail"><span>{_e(item["source"])}</span>
    <span class="next">{label} →</span></div></article>"""


def index(
    items: list[dict], status: str, query: str, lecture: str, since: str, through: str
) -> str:
    options = "".join(
        f'<option value="{n}"{" selected" if str(lecture) == str(n) else ""}>第{n}回</option>'
        for n in range(1, 14)
    )
    cards = "".join(_card(i) for i in items if i.get("state") == "PUBLISHED")
    empty = (
        '該当する記事がありません。<a href="/">検索条件を解除する</a>'
        if any((query, lecture, since, through))
        else "掲載中の記事はありません。"
    )
    listing = cards or f'<p class="panel">{empty}</p>'
    return _page(
        "記事一覧",
        f"""
    <div class="heading"><h1>記事一覧</h1><p role="status">{_e(status)}</p></div>
    <div class="columns">
    <form class="panel filters" action="/" method="get" role="search">
    <h2>記事を探す</h2>
    <label>見出し・要約<input type="search" name="q" maxlength="120" value="{_e(query)}"
     placeholder="キーワードを入力"></label>
    <label>講義回<select name="lecture"><option value="">すべての回</option>{options}</select></label>
    <label>配信日（開始）<input type="date" name="since" value="{_e(since)}"></label>
    <label>配信日（終了）<input type="date" name="through" value="{_e(through)}"></label>
    <button type="submit">検索する</button><a href="/">条件を解除</a>
    </form>
    <section class="feed" aria-label="配信した記事">{listing}</section></div>""",
    )


def _identity(item: dict) -> str:
    return (
        f'<input type="hidden" name="id" value="{_e(item["id"])}">'
        f'<input type="hidden" name="version" value="{_e(item["version"])}">'
    )


def _options(name: str, legend: str, texts: list) -> str:
    rows = "".join(
        f'<label class="option"><input type="radio" name="{name}" value="{i}" required>'
        f"<b>{'ABC'[i] if name == 'choice' else i + 1}</b><span>{_e(text)}</span></label>"
        for i, text in enumerate(texts)
    )
    return f"<fieldset><legend>{legend}</legend>{rows}</fieldset>"


def _exercise(item: dict) -> str:
    q = item["question"]
    return f"""<section class="panel exercise"><h2>判断を試す</h2>
    <p>{_e(q["situation"])}</p>
    <form method="post" action="/answer">{_identity(item)}
    {_options("choice", "どの案を選びますか？", q["choices"])}
    {_options("reason", "その理由は何ですか？", q["reasons"])}
    <button type="submit">回答して解説を読む</button>
    <p class="note">判断と理由を一つずつ選んでください。</p></form></section>"""


def _feedback(q: dict, result: Feedback | None) -> str:
    choice, reason = q["answer"]
    title = "正解と根拠"
    picked = ""
    if result is not None:
        a, b = result.choice, result.reason
        title = "判断も理由も正解です" if result.grade.correct else "解答例と比べてみよう"
        picked = (
            f"<p>選んだ判断　{'ABC'[a]}（{'正解' if result.grade.choice else '不正解'}）<br>"
            f"選んだ理由　{b + 1}（{'正解' if result.grade.reason else '不正解'}）</p>"
        )
    rows = "".join(
        f"<li><b>{_e(text)}</b><p>{_e(condition)}</p></li>"
        for text, condition in zip(q["choices"], q["conditions"], strict=True)
    )
    reasons = "".join(
        f"<li>{'正解　' if i == reason else ''}{_e(text)}</li>"
        for i, text in enumerate(q["reasons"])
    )
    return f"""<section class="feedback">
    <h2>{title}</h2><p>{_e(q["situation"])}</p>{picked}
    <h3>正しい判断　{"ABC"[choice]}</h3><p>{_e(q["choices"][choice])}</p>
    <h3>理由　{reason + 1}</h3><p>{_e(q["reasons"][reason])}</p><p>{_e(q["rationale"])}</p>
    <h3>各案が成立する条件</h3><ol type="A">{rows}</ol>
    <details><summary>理由の選択肢</summary><ol>{reasons}</ol></details></section>"""


def _body(item):
    return "".join(
        f"<h3>{label}</h3><p>{_e(item[key])}</p>"
        for key, label in BODY_LABELS.items()
        if key in item
    )


def _commentary(item: dict) -> str:
    if item.get("article_format") == "six":
        notice = "" if item["state"] == "PUBLISHED" else "<p>自動照合の対象外・掲載前に人が確認</p>"
        return f"""<section class="commentary"><h2>講義とのつながり</h2>
        <p>第{_e(item["primary"])}回　{_e(item["explanation"])}</p>
        <h3>着目ポイント</h3><p>{_e(item["focus"])}</p>
        <div class="idea"><h3>考える問い</h3>{notice}<p>{_e(item["discussion"])}</p></div></section>"""
    return f"""<section class="commentary"><h2>講義とのつながり</h2>
    <span class="tag">{_e(item["relation"])}</span>
    <p>{_e(item["explanation"])}</p>
    {("<p>関連講義の視点　" + _e(item["related_note"]) + "</p>") if "related_note" in item else ""}
    <h3>着眼点</h3><p>{_e(item["focus"])}</p>
    <div class="idea"><h3>話し合うなら</h3><p>{_e(item["discussion"])}</p></div></section>"""


def detail(item: dict, result: Feedback | None = None) -> str:
    if item.get("state") != "PUBLISHED":
        return error("現在この記事は閲覧できません。")
    question = item.get("question")
    exercise = bool(question and result is None)
    response = _feedback(question, result) if question and result is not None else ""
    return _page(
        item["title"],
        f"""<div class="reader">
    <a href="/">← 記事一覧</a>
    <article class="panel">{_meta(item)}
    <h1>{_e(item["title"])}</h1><p>{_e(item["summary"])}</p>{_body(item)}
    {response}{"" if exercise else _commentary(item)}</article>
    {_exercise(item) if exercise else ""}
    {_credits(item)}
    </div>""",
    )


def _claim(claim: dict, facts, claims) -> str:
    fact = claim["kind"] == "fact"
    refs = claim["evidence"] if fact else claim["premise_ids"]
    keys = "、".join(str(idx + 1) for idx in refs)
    indices = refs if fact else sorted({i for ref in refs for i in claims[ref]["evidence"]})
    evidence = "".join(
        f"<p>出典 {i + 1}　{_e(facts[i])}</p>" for i in indices if 0 <= i < len(facts)
    )
    support = (
        f'<details class="support"><summary>この主張の根拠を読む</summary>{evidence}</details>'
        if evidence
        else ""
    )
    return f"""<li><b>{_e(claim["text"])}</b>
    <p>{"事実・出典" if fact else "考察・前提の主張"} {keys}　
    <span class="tag">{_e(claim["verdict"])}</span></p><p>{_e(claim["reason"])}</p>{support}</li>"""


def _editor(item, token, kind, labels, values):
    title, detail = (
        ("原稿を編集", "保存すると承認が解除され、次の夜間処理で再照合します。")
        if kind == "article"
        else (
            "設問を編集",
            "設問の承認を解除します。選択肢と条件は各3行、正解は判断と理由の順に1〜3の番号を各1行で入力します。",
        )
    )
    fields = []
    for key, label in labels.items():
        value = values[key]
        if key == "answer":
            value = [str(i + 1) for i in value]
        if isinstance(value, (list, tuple)):
            value = "\n".join(value)
        fields.append(
            f'<label>{label}<textarea name="{key}" rows="3" required>{_e(value)}</textarea></label>'
        )
    return f"""<details><summary>{title}</summary><form action="/admin" method="post" class="decision">
        <p>{detail}</p>{_identity(item)}<input type="hidden" name="token" value="{_e(token)}">
        {"".join(fields)}<label>変更理由<textarea name="reason" maxlength="2000" required></textarea></label>
        <button name="action" value="edit_{kind}">変更を保存</button></form></details>"""


def _highlighted(row):
    if not row.get("highlights"):
        return _e(row["text"])

    def literal(token):
        left = r"(?<!\d)(?<!\d[.,，．])" if token[0].isdigit() else ""
        right = r"(?!\d|[.,，．]\d)" if token[-1].isdigit() else ""
        if token[0].isascii() and token[0].isalpha():
            left = r"(?<![a-zA-Z0-9_])"
        if token[-1].isascii() and token[-1].isalpha():
            right = r"(?![a-zA-Z0-9_])"
        return left + re.escape(token) + right

    pattern = "|".join(literal(x) for x in sorted(row["highlights"], key=len, reverse=True))
    return "".join(
        f"<mark>{_e(part)}</mark>" if i % 2 else _e(part)
        for i, part in enumerate(re.split(f"({pattern})", row["text"]))
    )


def _warning(w):
    def sources(rows):
        return "".join(f"<p><b>{_e(r['tag'])}</b> {_highlighted(r)}</p>" for r in rows)

    labels = {
        "FACT_SHORTAGE": "事実の根拠不足",
        "NUMBER_MISMATCH": "数値・単位の確認",
        "PREMISE_SHORTAGE": "前提不足",
        "COUNT_UNIT": "件数の単位",
        "BARE_NUMBER": "数値の根拠",
    }
    verdict = f"「{_e(w['verdict'])}」" if w.get("verdict") else ""
    machine = f"<p>機械検査　{_e(w['machine_reason'])}</p>" if w.get("machine_reason") else ""
    reference = "<h4>参考（引用外）</h4>" + sources(w["references"]) if w["references"] else ""
    return f"""<fieldset class="warning">
    <legend>{SIX_LABELS[w["field"]]}・{labels[w["code"]]}</legend>
    <div class="comparison"><div><b>生成文</b><p>{_highlighted(w)}</p></div>
    <div><b>引用原文</b>{sources(w["citations"]) or "<p>引用なし</p>"}{reference}</div></div>
    {machine}<p>照合AI{verdict}　{_e(w["reason"])}</p>
    <label><input type="radio" name="warning_{_e(w["id"])}" value="ok">問題なし</label>
    <label><input type="radio" name="warning_{_e(w["id"])}" value="fix">要修正</label></fieldset>"""


def _decision(item: dict, token: str) -> str:
    edit = ""
    confirm = ""
    if item.get("editable"):
        edit = _editor(item, token, "article", fields_for(item), item)
        if item.get("question"):
            edit += _editor(item, token, "question", QUIZ, item["question"])
    if item["state"] == "HELD":
        actions = {"reject": "却下"}
    elif item["state"] == "READY":
        if item.get("discussion"):
            kind = "six" if item.get("article_format") == "six" else "legacy"
            confirm = f'<input type="hidden" name="confirmed_article_format" value="{kind}"><label><input type="checkbox" autocomplete="off" name="confirmed" value="yes"> 考える問いと全ての注意を確認した（承認時は必須）</label>'
        elif item.get("flags"):
            confirm = '<label><input type="checkbox" name="confirmed" value="yes"> 指摘された主張を根拠と照合した（承認時は必須）</label>'
        if warnings := item.get("warnings"):
            confirm = (
                "".join(_warning(w) for w in warnings)
                + f'<p class="checked"> / {len(warnings)}件確認済み。全件「問題なし」の場合のみ承認できます。</p>'
                + confirm
            )
        actions = {"approve": "記事のみ承認", "reject": "却下"}
        if item.get("question"):
            actions["approve_both"] = "記事と設問を承認"
    elif item["state"] in ("PUBLISHED", "APPROVED"):
        actions = {"hide": "取り下げ"}
        if item["state"] == "APPROVED" and item.get("question") and not item.get("with_question"):
            actions["approve_question"] = "設問を追加承認"
        if item["state"] == "PUBLISHED" and item.get("question_scheduled_for"):
            confirm = f'<p class="note">設問は承認済みです。{_e(item["question_scheduled_for"])} 朝7時の更新で追加予定です。</p>'
        elif item["state"] == "PUBLISHED" and item.get("question_missed_on"):
            confirm = f'<p class="note">{_e(item["question_missed_on"])} の更新で設問を反映できませんでした。記事のみ掲載しています。</p>'
        elif (
            item["state"] == "PUBLISHED"
            and item.get("can_schedule_question")
            and item.get("question")
            and not item.get("with_question")
            and item.get("facts")
        ):
            actions["approve_question"] = "設問を承認して翌朝に追加"
    else:
        return ""
    controls = "".join(
        f'<button name="action" value="{key}" type="submit">{label}</button>'
        for key, label in actions.items()
    )
    return f"""{edit}<form action="/admin" method="post" autocomplete="off" class="decision">
    {_identity(item)}<input type="hidden" name="token" value="{_e(token)}">
    {confirm}<label>判断の理由（必須）<textarea name="reason" maxlength="2000" rows="2" required></textarea></label>
    <div class="actions">{controls}</div></form>"""


def _review(item: dict, token: str) -> str:
    facts = "".join(f"<li>{_e(text)}</li>" for text in item["facts"])
    alerts = "".join(
        f'<p class="note">主張 {f["claim"]} ｜ {LABELS[f["code"]]}</p>'
        for f in item.get("flags", [])
    )
    if item.get("issue"):
        alerts += f"<p>保留理由　{_e(item['issue'])}</p>"
    claims = "".join(_claim(c, item["facts"], item["claims"]) for c in item["claims"])
    quiz = _feedback(item["question"], None) if item.get("question") else ""
    return f"""<details class="panel review">
    <summary><span class="tag">{_STATES.get(item["state"], "要確認")}</span>
    {_e(item["date"])}　{_e(item["title"])}</summary>
    <p class="note">原稿版　{_e(item["version"])}　出典版　{_e(item.get("source_version", "未設定"))}</p>
    <div class="compare">
    <section><h2>出典と照合</h2><p>{_e(item["original_title"])}</p>{_source(item)}
    <h3>出典の根拠</h3><ol>{facts}</ol>
    <h3>主張の判定</h3>
    <p class="note">誰が行ったか、何と比較したか、因果関係まで言えるかを出典と照らしてください。</p>
    {alerts}<ol>{claims}</ol></section>
    <section><h2>原稿</h2>{_meta(item)}<p>選定理由（運営専用）　{_e(item["why"])}</p>
    <p>関連度　{_e(item["strength"])}{("　論点　" + _e(item["topic"] or "未設定")) if "topic" in item else ""}</p>
    <p>{_e(item["summary"])}</p>{_body(item)}{_commentary(item)}{quiz}</section></div>
    {_decision(item, token)}</details>"""


def admin(items: list[dict], token: str, reviews=()) -> str:
    records = "".join(_review(item, token) for item in items) or "<p>確認する記事はありません。</p>"
    if reviews:
        records += (
            "<details class='panel'><summary>除外・保留の記録</summary><ul>"
            + "".join(
                f"<li>{_e(r['day'])}　{_e(r['title'])}　{_e(r['state'])}　{_e(r['reason'])}</li>"
                for r in reviews
            )
            + "</ul></details>"
        )
    return _page(
        "出典照合と承認",
        f"""<div class="heading"><h1>出典照合と承認</h1>
    <p>記事を開き、原稿と根拠を確認してください。</p></div>{records}""",
        operator=True,
    )


def error(message: str) -> str:
    return _page(
        "ご案内",
        f"""<div class="reader panel"><h1>ご案内</h1>
    <p>{_e(message)}</p><p><a href="/">記事一覧に戻る</a></p></div>""",
    )
