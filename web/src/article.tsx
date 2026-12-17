import { useEffect, useRef, useState } from "react";
import { sourceUrl } from "./source-url";
import * as Radio from "@radix-ui/react-radio-group";
import {
  ArrowLeft,
  ArrowRight,
  BookOpen,
  Check,
  CircleCheck,
  CircleX,
  ExternalLink,
  Lightbulb,
  MessagesSquare,
  PencilLine,
  RotateCcw,
} from "lucide-react";
import {
  answer,
  dateLabel,
  Failure,
  message,
  type Detail,
  type Exercise,
  type Index,
  type Result,
} from "./api";
import type { SampleDetail } from "./sample-stories";
import { Lecture, lectures, Save, type Saved } from "./meta";
import { Button } from "./ui/button";

type Props = {
  daily: boolean;
  item: Detail | SampleDetail;
  saved: Saved;
  back: () => void;
  reload: () => void;
  unavailable: (error: string) => void;
};
const marker = "pjt03.private.pending";
const letters = ["A", "B", "C"];
const digits = ["1", "2", "3"];

function clearPending() {
  try {
    sessionStorage.removeItem(marker);
  } catch {
    /* storage may be disabled */
  }
}

function operationFor(item: Exercise) {
  try {
    const prior = JSON.parse(sessionStorage.getItem(marker) || "null");
    if (
      prior?.entry_id === item.article.entry_id &&
      prior?.entry_version === item.article.entry_version &&
      prior?.question_version === item.question.question_version &&
      typeof prior.operation_id === "string" &&
      Date.parse(prior.operation_expires_at) > Date.now()
    ) {
      return { operation_id: prior.operation_id, operation_expires_at: prior.operation_expires_at };
    }
  } catch {
    /* no persisted answer is required */
  }
  clearPending();
  return item.operation;
}

function Options({
  title,
  labels,
  values,
  value,
  onSelect,
}: {
  title: string;
  labels: string[];
  values: string[];
  value?: Index;
  onSelect: (i: Index) => void;
}) {
  return (
    <fieldset>
      <legend>{title}</legend>
      <Radio.Root
        aria-label={title}
        value={value === undefined ? "" : String(value)}
        onValueChange={(v) => onSelect(Number(v) as Index)}
      >
        {values.map((text, i) => (
          <Radio.Item key={i} value={String(i)} className="option">
            <span className="letter">{labels[i]}</span>
            <span>{text}</span>
            <span className="select-mark">
              <Radio.Indicator>
                <Check size={14} strokeWidth={3} />
              </Radio.Indicator>
            </span>
          </Radio.Item>
        ))}
      </Radio.Root>
    </fieldset>
  );
}

function Notes({ notes }: { notes: Result["commentary"] }) {
  return (
    <section className="notes">
      <h2>
        <BookOpen />
        講義とのつながり
      </h2>
      <p>{notes.explanation}</p>
      <h3>
        <Lightbulb />
        次に確かめること
      </h3>
      <p>{notes.focus}</p>
      <h3>
        <MessagesSquare />
        議論の問い
      </h3>
      <p>{notes.discussion}</p>
    </section>
  );
}

function Quiz({
  item,
  reload,
  unavailable,
}: Pick<Props, "reload" | "unavailable"> & { item: Exercise }) {
  const [choice, setChoice] = useState<Index>();
  const [reason, setReason] = useState<Index>();
  const [posting, setPosting] = useState(false);
  const [error, setError] = useState("");
  const [expired, setExpired] = useState(false);
  const [result, setResult] = useState<Result>();
  const [operation] = useState(() => operationFor(item));
  const inflight = useRef<AbortController | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const prompt = useRef<HTMLHeadingElement>(null);
  const quiz = item.question.challenge;
  const ready = choice !== undefined && reason !== undefined;

  useEffect(() => () => inflight.current?.abort(), []);
  useEffect(() => {
    if (result) heading.current?.focus();
  }, [result]);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!ready || inflight.current || expired) return;
    const ids = {
      entry_id: item.article.entry_id,
      entry_version: item.article.entry_version,
      question_version: item.question.question_version,
      operation_id: operation.operation_id,
    };
    try {
      sessionStorage.setItem(
        marker,
        JSON.stringify({ ...ids, operation_expires_at: operation.operation_expires_at }),
      );
    } catch {
      /* the in-memory operation can still be reused */
    }
    const pending = new AbortController();
    inflight.current = pending;
    setPosting(true);
    setError("");
    try {
      const data = await answer(
        item.question.question_id,
        { ...ids, choice, reason },
        pending.signal,
      );
      if (pending.signal.aborted) return;
      if (
        data.entry_id !== ids.entry_id ||
        data.entry_version !== ids.entry_version ||
        data.question_version !== ids.question_version
      )
        throw new Failure(409, "STALE_QUESTION");
      clearPending();
      setResult(data);
    } catch (e) {
      if (pending.signal.aborted) return;
      if (e instanceof Failure && [401, 403, 404, 409].includes(e.status)) {
        clearPending();
        if (e.status !== 409) {
          unavailable(message(e));
          return;
        }
        setExpired(true);
      }
      setError(message(e));
    } finally {
      inflight.current = null;
      if (!pending.signal.aborted) setPosting(false);
    }
  }

  return (
    <section className="quiz">
      <h2 ref={prompt} tabIndex={-1}>
        <PencilLine />
        別の場面で考える
      </h2>
      <p className="situation">{quiz.situation}</p>
      {!result ? (
        <form onSubmit={submit}>
          <Options
            title="どの案を選びますか？"
            labels={letters}
            values={quiz.choices}
            value={choice}
            onSelect={setChoice}
          />
          <Options
            title="その理由は何ですか？"
            labels={digits}
            values={quiz.reasons}
            value={reason}
            onSelect={setReason}
          />
          {error && (
            <p role="alert" className="error">
              {error}
            </p>
          )}
          <div className="submit-bar">
            <span role="status">
              {!ready
                ? choice === undefined && reason === undefined
                  ? "判断と理由を一つずつ選んでください"
                  : choice === undefined
                    ? "判断を選んでください"
                    : "理由を選んでください"
                : "回答は保存されません"}
            </span>
            {expired ? (
              <Button type="button" onClick={reload}>
                記事を再読み込み
              </Button>
            ) : (
              <Button type="submit" disabled={!ready || posting}>
                {posting ? "採点中…" : "採点して解説を読む"}
                <ArrowRight size={17} />
              </Button>
            )}
          </div>
        </form>
      ) : (
        <>
          <div className="outcome">
            <h2 ref={heading} tabIndex={-1}>
              {result.correct ? "判断も理由も正解です" : "解答と比べてみましょう"}
            </h2>
            {(
              [
                [
                  "判断",
                  result.choice_correct,
                  letters,
                  choice,
                  result.solution.choice,
                  quiz.choices,
                ],
                [
                  "理由",
                  result.reason_correct,
                  digits,
                  reason,
                  result.solution.reason,
                  quiz.reasons,
                ],
              ] as const
            ).map(([name, ok, labels, index, correct, options]) => (
              <div key={name} className={ok ? "right" : "wrong"}>
                <h3>
                  {ok ? <CircleCheck /> : <CircleX />}
                  {name}　{ok ? "正解" : "不正解"}
                </h3>
                {!ok && (
                  <p>
                    あなたの選択　{labels[index!]}　{options[index!]}
                  </p>
                )}
                <p>
                  <b>正解　{labels[correct]}</b>　{options[correct]}
                </p>
              </div>
            ))}
            <h3>判断の根拠</h3>
            <p>{result.solution.rationale}</p>
            <details>
              <summary>各案が有効になる条件</summary>
              {result.solution.conditions.map((text, i) => (
                <p key={i}>
                  <b>{letters[i]}</b>　{text}
                </p>
              ))}
            </details>
          </div>
          <Notes notes={result.commentary} />
          <Button
            variant="outline"
            className="mt-6"
            onClick={() => {
              setResult(undefined);
              setChoice(undefined);
              setReason(undefined);
              prompt.current?.focus();
            }}
          >
            <RotateCcw size={16} />
            もう一度解く
          </Button>
        </>
      )}
    </section>
  );
}

export function Article({ item, saved, back, reload, unavailable, daily }: Props) {
  const c = item.article;
  return (
    <article className="reading">
      <button className="back" onClick={back}>
        <ArrowLeft size={18} />
        一覧に戻る
      </button>
      <div className="sheet">
        <div className="article-meta">
          {item.kind === "sample" && <span className="sample-badge">ダミー記事</span>}
          <Lecture card={c} />
          <time dateTime={c.date}>
            {dateLabel(c.date)} {item.kind === "sample" ? "想定" : daily ? "配信" : "作成"}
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
          {item.kind === "sample"
            ? "ページ送りの確認用に作成した架空記事です。実在の製品発表や研究成果ではありません。"
            : daily
            ? "AIを使って要約・解説を作成しています。数値や結論は出典もご確認ください。"
            : "論文の要旨からAIが作成した確認前の原稿です。数値や結論は原文でも確認してください。"}
        </p>
        <div className="source">
          {item.sources.map((s) => {
            const arxiv = /^https:\/\/arxiv\.org\/abs\/[0-9]{4}\.[0-9]{5}v[1-9][0-9]{0,2}$/.test(
              s.url,
            );
            if (!arxiv && !daily) return null;
            const source = sourceUrl(s.url);
            if (!source) return <span key={s.url}>出典　{s.issuer}</span>;
            return (
              <a key={s.url} target="_blank" href={source.href} rel="noopener noreferrer" referrerPolicy="no-referrer">
                <span className="wrap-anywhere">
                  {arxiv ? "arXiv で原文を読む" : <><bdi>{s.issuer}</bdi> の公式発表を読む（{source.hostname}）</>}
                </span>
                <ExternalLink size={15} className="shrink-0" aria-hidden />
              </a>
            );
          })}
          {c.related.map((n) => (
            <span key={n}>
              関連　第{n}回 {lectures[n]}
            </span>
          ))}
        </div>
        {item.kind === "exercise" && <Quiz item={item} reload={reload} unavailable={unavailable} />}
        {item.kind === "article" && <Notes notes={item.commentary} />}
        {item.kind === "pending" && <p>設問の準備中です。</p>}
      </div>
      <button className="back" onClick={back}>
        <ArrowLeft size={18} />
        一覧に戻る
      </button>
    </article>
  );
}
