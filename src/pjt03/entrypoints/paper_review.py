"""Render a local, unapproved development report. Never bundled with the hosted demo."""

import argparse
import base64
import hashlib
import json
import os
from dataclasses import asdict
from datetime import datetime
from html import escape
from pathlib import Path

from pjt03.common.clock import JST
from pjt03.common.config import digest, encoded
from pjt03.editorial import paper_pilot as pilot
from pjt03.editorial.checks import article, check_hints, question
from pjt03.editorial.claims import verify_claims
from pjt03.editorial.selection import ROOT, TOPIC_HASH, TOPICS, Hold, select

ASSETS = Path(__file__).parent / "paper_assets"
STATUS = {"HELD": "保留", "DRAFT": "確認待ち", "EXCLUDED": "対象外", "DEFERRED": "選定のみ"}
NOTES = {
    "OUTCOME_UNKNOWN": "送信結果を確認中。再送なし。",
    "DRAFT_LIMIT": "今回の原稿枠の対象外。",
    "REVIEW_REQUIRED": "出典照合済み。人による確認待ち。",
    "NOT_RELEVANT": "講義との具体的な接点なし。",
    "EVIDENCE_REQUIRED": "根拠が足りないため保留。",
    "ANSWER_HINT": "解説に正解の手がかりがあるため保留。",
    "NUMBER_MISMATCH": "根拠の数値と一致しないため保留。",
    "PREMISE_REQUIRED": "考察の前提を確認できないため保留。",
    "INVALID_INFERENCE": "考察が根拠の範囲を超えているため保留。",
    "MODEL_ABSTAINED": "モデルが作成を見送った。",
    "UNCHECKED_TEXT": "全ての文を照合できないため保留。",
}


def money(micro):
    return f"{micro / 1_000_000:.6f}"


def note(code):
    return escape(NOTES.get(code, code))


def link(story):
    return (
        f'<a href="https://arxiv.org/abs/{story.version}" target="_blank" '
        f'rel="noreferrer">arXiv {story.version} ↗</a>'
    )


def practice(quiz):
    def options(name, title, texts):
        labels = "".join(
            f'<label><input type="radio" name="{name}" value="{i}" required>'
            f"<span>{i + 1}. {escape(text)}</span></label>"
            for i, text in enumerate(texts)
        )
        return f"<fieldset><legend>{title}</legend>{labels}</fieldset>"

    a, b = quiz.answer
    tips = "".join(f"<li>{escape(s)}</li>" for s in quiz.conditions)
    return f"""<details class="exercise"><summary>別の場面で考える　判断と理由を選ぶ</summary>
    <p>{escape(quiz.situation)}</p><form data-correct="{a}{b}">
    {options("choice", "どの案を選ぶ？", quiz.choices)}
    {options("reason", "その理由は？", quiz.reasons)}
    <div class="actions"><button type="submit">解説を見る</button>
    <button type="reset">選び直す</button></div>
    <div class="feedback" hidden tabindex="-1"><output aria-live="polite"></output>
    <strong>正解は判断 {a + 1}・理由 {b + 1}</strong><p>{escape(quiz.rationale)}</p>
    <b>各案が有効になる条件</b><ol>{tips}</ol></div></form></details>"""


def verify_saved(proof, selected, draft, grant):
    """Rebuild the verifier input from stored claim spans before displaying evidence."""
    claims = []
    for claim in proof["claims"]:
        end = len(claim["text"])
        if claims and claims[-1]["sentence"] == claim["sentence"]:
            end += claims[-1]["end"]
        claims.append(dict({k: v for k, v in claim.items() if k not in ("field", "text")}, end=end))
    checked = verify_claims(
        draft, selected, (grant,), dict(reference=proof["reference"], claims=claims)
    )
    if encoded(asdict(checked)) != encoded(proof):
        raise Hold("REVISION_MISMATCH")


def card(event, row, grant):
    story = event.lead
    selected = select(event, row["selection"])
    draft = article(row["article"], selected, ())
    proof = row["proof"]
    verify_saved(proof, selected, draft, grant)
    facts = "".join(f"<li>{escape(text)}</li>" for text in story.facts)
    marks = []
    for claim in proof["claims"]:
        refs = claim["evidence"] if claim["kind"] == "fact" else claim["premise_ids"]
        label = "要旨" if claim["kind"] == "fact" else "主張"
        source = "、".join(str(int(n) + 1) for n in refs)
        marks.append(
            f"<li>{escape(claim['text'])}<br><small>{escape(claim['verdict'])}"
            f" ・ {label} {source}　{escape(claim['reason'])}</small></li>"
        )
    if "question" in row:
        quiz = question(row["question"], selected, ())
        check_hints(draft, quiz, selected)
        exercise = practice(quiz)
    else:
        exercise = '<p class="warn">設問は保留　' + note(row.get("question_issue", "")) + "</p>"
    topic = TOPICS.get(selected.topic, {}).get("decision", "論点の確認が必要")
    return f"""<article id="r{int(row["rank"])}">
    <div class="meta"><span><span class="tag">第{selected.primary}回　{escape(selected.topic or "")}</span>
    {escape(topic)}</span> {link(story)}</div>
    <h2>{escape(draft.title)}</h2><p class="lead">{escape(draft.summary)}</p>
    <aside><h3>講義から考える</h3><p>{escape(draft.explanation)}</p>
    <p><strong>次に確かめること　</strong>{escape(draft.focus)}</p></aside>
    <h3>議論の問い</h3><p>{escape(draft.discussion)}</p>
    {exercise}
    <details class="proof"><summary>原文と照合する　{len(marks)}件の主張</summary>
    <strong>{escape(story.title)}</strong><ol lang="en">{facts}</ol>
    <h3>主張ごとの根拠と判定</h3><ol>{"".join(marks)}</ol></details>
    <div class="end"><span>要旨のみ参照 ・ 未承認</span><a href="#top">先頭へ ↑</a></div></article>"""


def render(papers, report):
    policy = report["policy"]
    events = pilot.load_batch(papers, policy["manifest"])
    if (
        policy["purpose"] != pilot.PURPOSE
        or policy["topic_hash"] != TOPIC_HASH
        or policy["policy"] != pilot.POLICY
    ):
        raise Hold("PERMISSION_DENIED")
    rows = report["rows"]
    grant = digest(encoded(policy))
    cards, decisions = [], []
    for event, row in zip(events, rows, strict=True):
        story = event.lead
        if row["id"] != story.version or row["event_id"] != event.event_id:
            raise Hold("REVISION_MISMATCH")
        if row["status"] == "DRAFT":
            cards.append((int(row["rank"]), card(event, row, grant)))
        s = row.get("selection", {})
        reason = escape(s.get("reason", ""))
        decisions.append(f"""<details><summary><span class="tag">{STATUS[row["status"]]}</span>
            {escape(story.title)}</summary><p>{reason}</p>
            <p class="sub">{note(row["reason"])}　{link(story)}</p></details>""")
    css = (ASSETS / "review.css").read_text()
    js = (ASSETS / "practice.js").read_text()
    token = base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
    date = datetime.fromisoformat(report["started_at"]).astimezone(JST).strftime("%Y.%m.%d")
    count = sum("selection" in row for row in rows)
    quizzes = sum("question" in row and row["status"] == "DRAFT" for row in rows)
    return f"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{token}'; base-uri 'none'; form-action 'none'">
    <title>論文で試す、講義の判断 | PJT03</title><style>{css}</style></head>
    <body><main id="top"><header><span>PJT03　/　研究ノート</span><mark>開発用 ・ 配信前</mark></header>
    <h1>論文で試す、講義の判断</h1>
    <p class="sub">{date} 実行　｜　過去の研究から選んだ arXiv cs.CL の{len(rows)}件。手元での確認用です。</p>
    <div class="stats"><span>選定済み <b>{count}</b>件</span><span>原稿 <b>{len(cards)}</b>件</span>
    <span>判断問題 <b>{quizzes}</b>問</span><a href="#all">全件の内訳 ↓</a></div>
    {"".join(text for _, text in sorted(cards))}
    <section id="all"><h2>選定の内訳</h2>
    <p class="sub">タイトルを開くと判定理由と原文へのリンクを確認できます。</p>
    {"".join(decisions)}</section>
    <footer class="sub">使用量から計算した推論費用　${money(report["spent_micro_usd"])}　
    未精算の予約額　${money(report["pending_micro_usd"])}<br>
    判定は開発用です。試読・最終評価には使いません。回答は保存されません。</footer></main>
    <script>{js}</script></body></html>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("papers", "report", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    if any(p.resolve().is_relative_to(ROOT) for p in vars(args).values()):
        parser.error("Keep papers, results and output outside the repository.")
    if args.output.suffix != ".html":
        parser.error("Use a new .html file.")
    output = render(json.loads(args.papers.read_bytes()), json.loads(args.report.read_bytes()))
    with args.output.open("x", encoding="utf-8") as file:
        os.fchmod(file.fileno(), 0o600)
        file.write(output)


if __name__ == "__main__":
    main()
