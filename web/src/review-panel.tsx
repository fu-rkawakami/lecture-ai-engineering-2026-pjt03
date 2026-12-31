import { ChevronDown } from "lucide-react";
import ui from "./review-list.module.css";
import { Fragment, type ReactNode } from "react";
import legacyTopics from "../../config/topics.json";
import { lectures } from "./meta";
import type { Draft, Question, ReviewArticle, Send } from "./review-model";
import { toneOfStatus, type FeatureRow } from "./review-queue";
import { storySections } from "./story-sections";
import { sixFields } from "./article-format";
import { CloudAttribution } from "./cloud-notes";
import { sourceUrl } from "./source-url";
import { Button } from "./ui/button";
import styles from "./operations.module.css";

const state: Record<string, string> = {
  READY: "確認待ち",
  EXPIRED: "期限切れ",
  NOT_LISTED: "掲載見送り",
  CARRIED: "繰り越し中",
  AUDIT: "評価専用",
  HELD: "要修正",
  EDIT_CLOSED: "修正受付終了",
  APPROVED: "掲載待ち",
  PUBLISHED: "掲載中",
  HIDDEN: "取り下げ",
  REJECTED: "却下",
  RECHECK: "再照合待ち",
  REWRITE: "改稿待ち",
  PREVIEW: "確認前",
  VERIFIED: "確認済み",
  REMOVED: "取り下げ",
};

export function Explanation({ children }: { children: ReactNode }) {
  return <p className="text-sm text-slate-600">{children}</p>;
}

const reviewDeadline = new Intl.DateTimeFormat("ja-JP", {
  dateStyle: "long", timeStyle: "medium", timeZone: "Asia/Tokyo", hourCycle: "h23",
});

export function ReviewSummary({ status, title, primary, origin, date, version, position, reserve, flagCount, feature = false, ownerReviewUntil }: {
  status: string; title: string; primary: number | null; origin: string;
  ownerReviewUntil?: string;
  date: string; version: number; position?: string; reserve?: string; flagCount?: number; feature?: boolean;
}) {
  const ready = status === "READY" || status === "CARRIED";
  const showFlags = Boolean(flagCount && flagCount > 0 && ["READY", "CARRIED", "HELD", "PREVIEW"].includes(status));
  const tone = toneOfStatus(status);
  return (
    <summary className={ui.row}>
      <span className={ui.badge} data-tone={tone}>{ownerReviewUntil ? "承認不可" : state[status] ?? status}</span>
      <span className={ui.subject}>
        <strong>{title}</strong>
        <span className={ui.byline}>
          <b>{origin}</b>{primary != null && <span>第{primary}回</span>}
          {!feature && <span>原稿 v{version}</span>}
          {ownerReviewUntil && <span>閲覧期限 {reviewDeadline.format(new Date(ownerReviewUntil))}（日本時間）</span>}
          {status === "APPROVED" && position && <span>{position}</span>}
          {reserve && <b className={ui.reserve}>{reserve}</b>}
          {showFlags && <b className={ui.flagged}>要照合 {flagCount}件</b>}
          {ready && !reserve && <span>{feature ? "承認後すぐに本人用に掲載" : "朝7時の掲載候補"}</span>}
        </span>
      </span>
      <time dateTime={date}>{feature && "発表日 "}{date}</time>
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

export function FeatureReview({ row, send }: { row: FeatureRow; send: Send }) {
  const { item, batchVersion } = row;
  const ready = item.state === "READY";
  const published = item.state === "PUBLISHED";
  const urls = Object.values(item.sources);
  function decide(action: "approve" | "reject" | "withdraw") {
    const message = {
      approve: "承認し、本人用の記事一覧にすぐ掲載しますか？",
      reject: "却下しますか？",
      withdraw: "本人用の記事一覧から取り下げますか？",
    }[action];
    void send("products/decision", {
      id: item.id, version: batchVersion, action, confirmed: true,
    }, `「${item.article.title}」の記事と設問を${message}`);
  }
  return (
    <details className={styles.story} name="active-draft">
      <ReviewSummary status={item.state} title={item.article.title} primary={item.primary}
        origin="ニュース · 特集" date={item.date} version={batchVersion} feature />
      <div className={styles.columns}>
        <section>
          <ReviewContent article={item.article} question={item.q} primary={item.primary} />
        </section>
        <section>
          <h3>出典と照合</h3>
          <p>見つけた経路　{item.route}</p>
          {Object.entries(item.sources).map(([name, url]) => {
            const link = sourceUrl(url);
            return link && (
              <p key={name}><a className="text-accent underline underline-offset-4" href={link.href}
                target="_blank" rel="noopener noreferrer">{name} ↗</a></p>
            );
          })}
          <CloudAttribution urls={urls} />
        </section>
      </div>
      {(ready || published) && (
        <div className={styles.decision}>
          {ready ? <>
            <p>出典と設問を確認してください。承認すると、記事と設問が本人用の記事一覧にすぐ掲載されます。</p>
            <div className="flex gap-2 flex-wrap">
              <Button onClick={() => decide("approve")}>承認してすぐ掲載</Button>
              <Button variant="outline" onClick={() => decide("reject")}>却下</Button>
            </div>
          </> : <Button variant="outline" onClick={() => decide("withdraw")}>取り下げ</Button>}
        </div>
      )}
    </details>
  );
}
