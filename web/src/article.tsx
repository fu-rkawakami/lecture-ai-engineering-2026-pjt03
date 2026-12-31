import { clearPending, discardOnFailure, operationFor, rememberOperation } from "./pending-answer";
import { StorySections } from "./story-sections";
import type { StoryBody } from "./api";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { isSix, sixFields } from "./article-format";
import { ArrowLeft, BookOpen, ChevronDown, PencilLine } from "lucide-react";
import { SourceFooter } from "./source-footer";
import {
  answer, dateLabel, Failure, message,
  type Card, type Detail, type Exercise, type Index, type Result,
} from "./api";
import { Quiz } from "./quiz";
import { Lecture, lectures, Save, type Saved } from "./meta";

type Props = {
  daily: boolean;
  afterSources?: ReactNode;
  item: Detail;
  saved: Saved;
  back: () => void;
  reload: () => void;
  unavailable: (error: string) => void;
};

function PaperQuiz({ item, reload, unavailable }: Pick<Props, "reload" | "unavailable"> & { item: Exercise }) {
  const [operation] = useState(() => operationFor(item));
  async function submitAnswer(choice: Index, reason: Index, signal: AbortSignal) {
    const ids = rememberOperation(item, operation);
    try {
      const data = await answer(item.question.question_id, { ...ids, choice, reason }, signal);
      if (signal.aborted) throw signal.reason;
      if (data.entry_id !== ids.entry_id || data.entry_version !== ids.entry_version ||
          data.question_version !== ids.question_version) {
        throw new Failure(409, "STALE_QUESTION");
      }
      clearPending();
      return data;
    } catch (e) {
      if (!signal.aborted && e instanceof Failure) {
        if (discardOnFailure(e.status)) clearPending();
        if ([401, 403, 404].includes(e.status)) unavailable(message(e));
      }
      throw e;
    }
  }
  return <Quiz challenge={item.question.challenge} submitAnswer={submitAnswer} reload={reload} />;
}

// Reading prompts use only the lecture and terms already visible on the card.
// The article-specific solution and scoring commentary stay behind the answer API.
const perspectives: Record<number, string> = {
  1: "開発のどの作業をAIに任せ、どこで人が確かめるでしょうか。コードを書く前後の工程にも目を向けてみましょう。",
  2: "モデルに何を入力でき、どんな出力が得られるでしょうか。基盤モデルと、それを使うアプリの役割を分けてみましょう。",
  3: "目標を渡してから結果を得るまでに、AIが自分で決めることと、あらかじめ人が決めることを整理してみましょう。",
  4: "記事でいう「良い結果」は、誰にとってどんな成果でしょうか。自分の用途で確かめたいことを考えてみましょう。",
  5: "回答に必要な情報はどこから来るでしょうか。データの準備から検索、回答の生成までをたどってみましょう。",
  6: "AIが外部ツールを使うときは、ツールへの依頼と結果の受け取りも処理の一部です。この記事の例では、AIとツールがそれぞれ何を担うでしょうか。",
  7: "この仕組みをクラウドで動かすとき、どこでデータを保管し、どの処理にどんな権限が必要になるでしょうか。",
  8: "AIの判断を日々の業務に使うと、運用中に入力の傾向が変わることがあります。導入時に期待した働きが続いているか、何を見れば分かるでしょうか。",
  9: "元のモデルに何を学ばせ、どんな振る舞いを変えようとしているでしょうか。学習データと用途の関係を考えてみましょう。",
  10: "この技術を毎日使うとしたら、どの処理に時間や費用がかかるでしょうか。必要な品質と合わせて考えてみましょう。",
  11: "導入によって誰のどんな仕事が変わるでしょうか。使う人の立場から、この技術の価値を考えてみましょう。",
  12: "どんな情報がAIに渡り、出力は誰に届くでしょうか。情報の流れに沿って、守るべき範囲を考えてみましょう。",
  13: "この記事の技術を自分のプロジェクトで使うなら、設計から運用までのどこに取り入れるでしょうか。",
};

function readingPrompt(card: Card) {
  const text = card.title + " " + card.summary;
  if (card.primary === 6 && /ツール/.test(text)) {
    return "第6回の外部連携では、モデルがツールに何を頼み、結果をどう使うかがポイントです。例えば検索と翻訳を組み合わせるとき、どこまでがモデルの仕事で、どこからが外部サービスの仕事でしょうか。";
  }
  if (card.primary === 8 && /確率|スコア/.test(text)) {
    return "モデルのスコアを業務で使うには、その値をどう判断に結びつけるかを決めます。例えば問い合わせの振り分けで、人が確認する範囲をどう決め、運用後にどう見直すか。第8回のMLOpsが役立つ場面です。";
  }
  return perspectives[card.primary];
}

function Learning({ card, explanation, relation, perspective, children }: {
  card: Card; explanation?: string; relation?: string; perspective?: ReactNode; children: ReactNode;
}) {
  return (
    <>
      <section className="connection">
        <h2 id="lesson-connection" tabIndex={-1}><BookOpen aria-hidden />講義とのつながり</h2>
        <p>{relation && <strong>{relation}　</strong>}{explanation ?? readingPrompt(card)}</p>
        {perspective}
      </section>
      <details className="practice">
        <summary>
          <PencilLine aria-hidden size={19} />
          理解度チェック<span>任意</span>
          <ChevronDown aria-hidden size={19} />
        </summary>
        {children}
      </details>
    </>
  );
}

function Reflection({ notes }: { notes: Pick<Result["commentary"], "focus" | "discussion"> }) {
  return (
    <section className="reflection">
      <h3>自分の言葉で考える</h3>
      <p className="situation">{notes.discussion}</p>
      <p className="draft-note">採点はありません。考えたあとで、着眼点と照らし合わせてみましょう。</p>
      <details>
        <summary>着眼点を見る</summary>
        <p>{notes.focus}</p>
      </details>
    </section>
  );
}

function PrivateMemo() {
  const hint = useId();
  const input = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    // Keep the value only in this DOM node. Clear before a page can enter the back/forward cache.
    const clear = () => { if (input.current) input.current.value = ""; };
    window.addEventListener("pagehide", clear);
    return () => window.removeEventListener("pagehide", clear);
  }, []);
  return (
    <details className="practice memo">
      <summary>
        <PencilLine aria-hidden size={19} />考えをメモする（任意）<ChevronDown aria-hidden size={19} />
      </summary>
      <p id={hint}>送信・保存されません。記事を離れると消えます</p>
      <textarea ref={input} rows={4} aria-label="考えをメモする（任意）" aria-describedby={hint}
        autoComplete="off" spellCheck={false} autoCorrect="off" />
    </details>
  );
}

export function Article({ item, saved, back, reload, unavailable, daily, afterSources }: Props) {
  if (isSix(item)) {
    if (item.kind !== "article" || !item.body) return null;
    const { article, commentary } = item;
    return (
      <ArticleLayout hasPerspective={false} announcement={article.announced} card={article}
        sources={item.sources} saved={saved} back={back} afterSources={afterSources} canJump daily={daily}>
        <div className="story-body">
          <section><h2>{sixFields.detail}</h2><p>{item.body.detail}</p></section>
          <section>
            <h2 id="lesson-connection" tabIndex={-1}><BookOpen aria-hidden />{sixFields.explanation}</h2>
            <p><strong>第{article.primary}回　</strong>{commentary.explanation}</p>
          </section>
          <section><h2>{sixFields.focus}</h2><p>{commentary.focus}</p></section>
          <section>
            <h2>{sixFields.discussion}</h2>
            <p>{commentary.discussion}</p>
            <PrivateMemo key={JSON.stringify([article.entry_id, article.entry_version])} />
          </section>
        </div>
      </ArticleLayout>
    );
  }
  const lecture = item.article.related[0];
  const perspective = item.related_note && item.article.related.length === 1 ? (
    <aside className="other-perspective">
      <h3>別の視点　第{lecture}回 {lectures[lecture]}</h3>
      <p>{item.related_note}</p>
    </aside>
  ) : null;
  return (
    <ArticleLayout hasPerspective={!!perspective} announcement={item.article.announced} card={item.article} sources={item.sources} saved={saved} back={back}
      afterSources={afterSources} canJump={item.kind !== "pending" && item.kind !== "read_only"} body={item.body} daily={daily}>
      {item.kind === "exercise" && (
        <Learning card={item.article} perspective={perspective}>
          <PaperQuiz key={item.question.question_version} item={item} reload={reload} unavailable={unavailable} />
        </Learning>
      )}
      {item.kind === "article" && (
        <Learning card={item.article} perspective={perspective} relation={item.commentary.relation} explanation={item.commentary.explanation}>
          <Reflection notes={item.commentary} />
        </Learning>
      )}
      {(item.kind === "read_only" || item.kind === "pending") && perspective}
      {item.kind === "pending" && <p>設問の準備中です。</p>}
    </ArticleLayout>
  );
}

function ArticleLayout({ hasPerspective, card: c, sources, saved, back, daily, announcement, body, children, afterSources, canJump = false }: {
  hasPerspective: boolean;
  canJump?: boolean;
  afterSources?: ReactNode;
  card: Card; sources: Detail["sources"]; saved: Saved;
  back: () => void; daily: boolean; announcement?: string; body?: StoryBody; children: ReactNode;
}) {
  return (
    <article className="reading">
      <button className="back" onClick={back}>
        <ArrowLeft size={18} />
        一覧に戻る
      </button>
      <div className="sheet">
        <div className="article-meta">
          {canJump ? (
            <button type="button" className="lesson-jump"
              aria-label={`第${c.primary}回 ${lectures[c.primary]}の講義とのつながりへ`}
              onClick={() => {
                const heading = document.getElementById("lesson-connection");
                heading?.focus({ preventScroll: true });
                heading?.scrollIntoView({ block: "start" });
              }}>
              <Lecture card={c} /><ChevronDown size={14} aria-hidden />
            </button>
          ) : <Lecture card={c} />}
          {daily && <span className="news-kind">{c.news_kind === "product" || c.entry_id.startsWith("product-") ? "ニュース" : "論文"}</span>}
          <time dateTime={announcement ?? c.date}>
            {announcement ? "発表日 " + announcement : (
              dateLabel(c.date) + (daily ? " 掲載" : " 作成")
            )}
          </time>
          <Save saved={saved} />
        </div>
        <h1 id="article-title" tabIndex={-1}>
          {(c.title.match(/[^。]*。|[^。]+/gu) ?? [c.title]).map((sentence, i) => (
            <span key={i}>{sentence}</span>
          ))}
        </h1>
        <p className="abstract">{c.summary}</p>
        <p className="draft-note">
          {daily || announcement || c.news_kind === "product"
            ? "AIを使って要約・解説を作成しています。数値や結論は出典もご確認ください。"
            : "論文の要旨からAIが作成した確認前の原稿です。数値や結論は原文でも確認してください。"}
        </p>
        {!hasPerspective && c.related.length > 0 && <div className="article-related">
          {c.related.map((n) => (
            <span key={n}>
              関連　第{n}回 {lectures[n]}
            </span>
          ))}
        </div>}
        <StorySections body={body} />
        {children}
        <SourceFooter sources={sources} daily={daily} />
        {afterSources}
      </div>
      <button className="back" onClick={back}>
        <ArrowLeft size={18} />
        一覧に戻る
      </button>
    </article>
  );
}
