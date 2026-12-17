import { useEffect, useRef, useState } from "react";
import * as Radio from "@radix-ui/react-radio-group";
import {
  ArrowRight,
  BookOpen,
  Check,
  CircleCheck,
  CircleX,
  Lightbulb,
  MessagesSquare,
  RotateCcw,
} from "lucide-react";
import { Failure, message, type Index, type Result } from "./api";
import { Button } from "./ui/button";

const letters = ["A", "B", "C"];
const digits = ["1", "2", "3"];

function Options({
  title,
  labels,
  values,
  value,
  onSelect,
  disabled,
}: {
  title: string;
  labels: string[];
  values: string[];
  value?: Index;
  onSelect: (i: Index) => void;
  disabled: boolean;
}) {
  return (
    <fieldset>
      <legend>{title}</legend>
      <Radio.Root
        aria-label={title}
        disabled={disabled}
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

type Feedback = Pick<Result, "correct" | "choice_correct" | "reason_correct" | "solution"> & {
  commentary: Pick<Result["commentary"], "focus" | "discussion" | "explanation"> & { relation?: string };
};

function Notes({ notes }: { notes: Feedback["commentary"] }) {
  return (
    <section className="notes">
      <h2>
        <BookOpen />
        解説
      </h2>
      <p>{notes.relation && <strong>{notes.relation}　</strong>}{notes.explanation}</p>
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

export function Quiz({
  challenge,
  submitAnswer,
  reload,
}: {
  challenge: { situation: string; choices: string[]; reasons: string[] };
  submitAnswer: (
    choice: Index,
    reason: Index,
    signal: AbortSignal,
  ) => Promise<Feedback>;
  reload: () => void;
}) {
  const [choice, setChoice] = useState<Index>();
  const [reason, setReason] = useState<Index>();
  const [posting, setPosting] = useState(false);
  const [error, setError] = useState("");
  const [expired, setExpired] = useState(false);
  const [result, setResult] = useState<Feedback>();
  const inflight = useRef<AbortController | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const prompt = useRef<HTMLHeadingElement>(null);
  const ready = choice !== undefined && reason !== undefined;

  useEffect(() => () => inflight.current?.abort(), []);
  useEffect(() => {
    if (result) heading.current?.focus();
  }, [result]);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (posting || choice === undefined || reason === undefined || inflight.current || expired) return;
    const pending = new AbortController();
    inflight.current = pending;
    setPosting(true);
    setError("");
    try {
      const data = await submitAnswer(choice, reason, pending.signal);
      if (pending.signal.aborted) return;
      setResult(data);
    } catch (e) {
      if (pending.signal.aborted) return;
      if (e instanceof Failure && [401, 403, 404, 409].includes(e.status)) {
        setExpired(true);
      }
      setError(message(e));
    } finally {
      if (inflight.current === pending) inflight.current = null;
      if (!pending.signal.aborted) setPosting(false);
    }
  }

  return (
    <section className="quiz">
      <h2 ref={prompt} tabIndex={-1}>
        別の場面で考える
      </h2>
      <p className="situation">{challenge.situation}</p>
      {!result ? (
        <form onSubmit={submit}>
          <Options
            disabled={posting || expired}
            title="どの案を選びますか？"
            labels={letters}
            values={challenge.choices}
            value={choice}
            onSelect={setChoice}
          />
          <Options
            disabled={posting || expired}
            title="その理由は何ですか？"
            labels={digits}
            values={challenge.reasons}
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
                  challenge.choices,
                ],
                [
                  "理由",
                  result.reason_correct,
                  digits,
                  reason,
                  result.solution.reason,
                  challenge.reasons,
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
