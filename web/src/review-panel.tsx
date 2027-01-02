import { ChevronDown } from "lucide-react";
import ui from "./review-list.module.css";
import { Fragment, type ReactNode } from "react";
import legacyTopics from "../../config/topics.json";
import { lectures } from "./meta";
import type { Draft, Question, ReviewArticle } from "./review-model";
import type { RowUnsavedIndicator } from "./operations-drafts";
import { toneOfStatus, unknownDay } from "./review-queue";
import { storySections } from "./story-sections";
import { sixFields } from "./article-format";

const state: Record<string, string> = {
  READY: "確認待ち",
  EXPIRED: "期限切れ",
  NOT_LISTED: "掲載見送り",
  CARRIED: "繰り越し中",
  REAPPROVE: "再承認待ち",
  AUDIT: "評価専用",
  HELD: "要修正",
  EDIT_CLOSED: "修正受付終了",
  APPROVED: "掲載待ち",
  NO_CANDIDATE: "掲載候補なし",
  PUBLISHED: "掲載中",
  HIDDEN: "取り下げ",
  REJECTED: "却下",
  RECHECK: "再照合待ち",
  REWRITE: "改稿待ち",
};

export function Explanation({ children }: { children: ReactNode }) {
  return <p className="text-sm text-slate-600">{children}</p>;
}

export function ReviewSummary({ status, title, primary, origin, date, version, position, reserve, publication, flagCount, warnings, unsaved }: {
  status: string; title: string; primary: number | null; origin: string;
  date: string; version: number; position?: string; reserve?: string; publication?: string; flagCount?: number;
  warnings?: { open: number; evidence: number; numbers: number; fix: number };
  unsaved?: RowUnsavedIndicator;
}) {
  const ready = ["READY", "CARRIED", "REAPPROVE"].includes(status);
  const showFlags = Boolean(flagCount && flagCount > 0 && (ready || status === "HELD"));
  const tone = toneOfStatus(status);
  const label = status === "APPROVED" && publication === unknownDay ? "承認済み" : state[status] ?? status;
  return (
    <summary className={ui.row}>
      <span className={ui.badge} data-tone={tone}>{label}</span>
      <span className={ui.subject}>
        <strong>{title}</strong>
        <span className={ui.byline}>
          <b>{origin}</b>{primary != null && <span>第{primary}回</span>}
          <span>原稿 v{version}</span>
          {unsaved === "edit" && <b className={ui.unsaved}>未保存</b>}
          {unsaved === "memo" && <b className={ui.drafting}>入力中</b>}
          {status === "APPROVED" && position && <span>{position}</span>}
          {reserve && <b className={ui.reserve}>{reserve}</b>}
          {showFlags && <b className={ui.flagged}>要照合 {flagCount}件</b>}
          {ready && !!warnings?.open && <b className={ui.flagged}>警告・未判断 {warnings.open}件（根拠・前提 {warnings.evidence}件、数値 {warnings.numbers}件）</b>}
          {ready && !!warnings?.fix && <b className={ui.fixes}>警告・要修正 {warnings.fix}件</b>}
          {publication && status !== "NO_CANDIDATE" && <span>{publication}</span>}
        </span>
      </span>
      <span className={ui.day}>{publication && <small>元の配信予定</small>}<time dateTime={date}>{date}</time></span>
      <ChevronDown size={17} aria-hidden />
    </summary>
  );
}

export function ReviewContent({ article, question: q, primary, selection }: {
  article: ReviewArticle;
  question?: Question | null;
  primary: number | null;
  selection?: Pick<Draft, "topic" | "why" | "strength">;
}) {
  const decision = selection?.topic && Object.entries(legacyTopics)
    .find(([id]) => id === selection.topic)?.[1].decision;
  const others = article.related ? [...new Set(article.related)].filter(n => n !== primary) : [];
  return (
    <>
      {(primary != null || others.length > 0) && <div className={ui.lectures}>
        <div className={ui.lectureHeading}>
          <h3>{selection && primary != null && !others.length ? "主講義" : "関連する講義回"}</h3>
          {selection?.strength && <span>関連度 {selection.strength}</span>}
        </div>
        <div className={ui.lectureList}>
          {primary != null && <strong>{others.length > 0 && "主な講義　"}第{primary}回　{lectures[primary]}</strong>}
          {others.map(n => <span key={n}>第{n}回　{lectures[n]}</span>)}
        </div>
        {decision && <div><b>論点</b>{decision}</div>}
        {selection?.why && <div><b>選定理由</b>{selection.why}</div>}
      </div>}
      <div className={ui.copy}>
        <h3>要約</h3>
        <p>{article.summary}</p>
        {article.article_format === "six" ? (
          <>
            <h3>{sixFields.detail}</h3><p>{article.detail}</p>
            <h3>{sixFields.explanation}</h3><p><strong>第{primary}回　</strong>{article.explanation}</p>
            <h3>{sixFields.focus}</h3><p>{article.focus}</p>
            <h3>{sixFields.discussion}</h3><p>{article.discussion}</p>
            <Explanation>自動照合の対象外・掲載前に人が確認</Explanation>
          </>
        ) : (
          <>
            {storySections(article).map(({ key, heading, text }) => (
              <Fragment key={key}>
                <h3>{heading}{key === "example" && <span>架空の例</span>}</h3>
                <p>{text}</p>
              </Fragment>
            ))}
            <h3>解説</h3>
            <p>{article.explanation}</p>
            {article.related_note && (
              <>
                <h3>関連講義の視点{article.related?.length === 1 && `　第${article.related[0]}回`}</h3>
                <p>{article.related_note}</p>
              </>
            )}
            {article.discussion && <>
              <h3>議論の問い</h3><p>{article.discussion}</p>
              {selection && <Explanation>自動照合の対象外・掲載前に人が確認</Explanation>}
            </>}
            {article.focus && <><h3>着眼点</h3><p>{article.focus}</p></>}
          </>
        )}
      </div>
      {q && (
        <details>
          <summary>設問と解答</summary>
          <p>{q.situation}</p>
          <h4>判断（正解 {q.answer[0] + 1}）</h4>
          <ol>
            {q.choices.map((choice, i) => (
              <li key={i}>
                {choice}
                <br />
                {q.conditions[i]}
              </li>
            ))}
          </ol>
          <h4>理由（正解 {q.answer[1] + 1}）</h4>
          <ol>
            {q.reasons.map((reason, i) => (
              <li key={i}>{reason}</li>
            ))}
          </ol>
          <p>{q.rationale}</p>
        </details>
      )}
    </>
  );
}
