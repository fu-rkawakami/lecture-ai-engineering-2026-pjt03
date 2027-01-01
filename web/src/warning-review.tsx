import { useId, type ReactNode } from "react";
import { sixFields } from "./article-format";
import type { Draft, WarningReview } from "./review-model";
import ui from "./review.module.css";

const labels = {
  FACT_SHORTAGE: "照合AI・事実の根拠不足",
  PREMISE_SHORTAGE: "照合AI・考察の前提不足",
  NUMBER_MISMATCH: "機械検査・数値や単位の不一致",
  COUNT_UNIT: "機械検査・「件」の単位差",
  BARE_NUMBER: "機械検査・引用外の数値",
};

const number = /\p{Nd}+(?:[,，]\p{Nd}{3})*(?:[.．]\p{Nd}+)*/gu;
// These are visual candidates only. Keep the original spelling and the server's decision.
function highlight(text: string, parts: string[] = []) {
  const marked = new Uint8Array(text.length);
  const inside = new Uint8Array(text.length);
  for (const { 0: token, index } of text.matchAll(number)) {
    inside.fill(1, index + 1, index + token.length);
  }
  for (const part of parts) {
    if (!part) continue;
    const startsWithLetter = /^[A-Za-z]/.test(part);
    const endsWithLetter = /[A-Za-z]$/.test(part);
    for (let pos = text.indexOf(part); pos >= 0; pos = text.indexOf(part, pos + 1)) {
      const end = pos + part.length;
      if (inside[pos] || inside[end]) continue;
      if (startsWithLetter && /\w/.test(text.charAt(pos - 1))) continue;
      if (endsWithLetter && /\w/.test(text.charAt(end))) continue;
      marked.fill(1, pos, end);
    }
  }
  const nodes: ReactNode[] = [];
  let start = 0;
  for (let i = 1; i <= text.length; i++) {
    if (marked[i] === marked[start]) continue;
    const span = text.slice(start, i);
    nodes.push(marked[start] ? <mark key={start}>{span}</mark> : span);
    start = i;
  }
  return nodes;
}

export function WarningPanel({ warnings, decisions, choose }: {
  warnings: NonNullable<Draft["warnings"]>;
  decisions: Partial<Record<string, WarningReview["decision"]>>;
  choose: (review: WarningReview) => void;
}) {
  const uid = useId();
  const reviewed = warnings.filter(w => decisions[w.id]).length;
  const fixes = warnings.filter(w => decisions[w.id] === "fix").length;
  return (
    <section className={ui.correctionPanel} aria-label="警告の確認">
      <div className={ui.correctionHead}>
        <h3>警告の確認</h3>
        <span aria-live="polite">確認済み {reviewed} / {warnings.length}件　要修正 {fixes}件</span>
      </div>
      <div className={ui.proposalReason}>強調は照合候補です。数値の意味や条件は原文で確認してください。判断は保存しません。版・本文・根拠・警告・再承認の条件が変わったとき、ほかの画面や運営メニューへ移ったとき、運転の切替、ページの再読み込みで未判断に戻ります。</div>
      {warnings.map((w, i) => (
        <div className={ui.proposalCard} key={w.id}>
          <strong>警告 {i + 1}　{sixFields[w.field]}（第{w.sentence + 1}文）　{labels[w.code]}</strong>
          {w.machine_reason && <div className={ui.proposalWarning}>機械検査の指摘　{w.machine_reason}</div>}
          <div className={ui.proposalReason}>
            <b>{w.verdict ? `照合AIの判定「${w.verdict}」` : "照合AIの理由"}</b>　{w.reason}
          </div>
          <div className={ui.proposalCompare}>
            <div className={ui.proposalBox}>
              <strong>生成文</strong>
              <p>{highlight(w.text, w.highlights)}</p>
            </div>
            <div className={ui.proposalBox}>
              <strong>引用原文</strong>
              {!w.citations.length && <p>引用なし</p>}
              {w.citations.map(s => (
                <p key={s.tag}>{s.tag}（出典 {s.fact + 1}）　{highlight(s.text, s.highlights)}</p>
              ))}
              {w.references.length > 0 && <strong>参考（引用外）</strong>}
              {w.references.map(s => (
                <p key={s.tag}>{s.tag}（出典 {s.fact + 1}）　{highlight(s.text, s.highlights)}</p>
              ))}
            </div>
          </div>
          <div>
            <fieldset className={ui.decisionGroup}>
              <legend className="sr-only">警告 {i + 1} の判断</legend>
              {(["ok", "fix"] as const).map(decision => (
                <label key={decision} data-selected={decisions[w.id] === decision}>
                  <input type="radio" name={uid + i} value={decision}
                    checked={decisions[w.id] === decision} onChange={() => choose({ id: w.id, decision })} />
                  {decision === "ok" ? "問題なし" : "要修正"}
                </label>
              ))}
            </fieldset>
          </div>
        </div>
      ))}
      {fixes > 0 && <div className={ui.proposalWarning}>要修正の箇所があるため承認できません。編集も差し戻しもできない場合は、原稿を却下（再承認待ちの場合は取り下げ）してください。</div>}
    </section>
  );
}
