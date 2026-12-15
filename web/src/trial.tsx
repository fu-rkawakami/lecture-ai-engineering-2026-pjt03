"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { request } from "./api";
import type { components } from "./generated/api";

type Step = components["schemas"]["TrialStep"];
const topics = [
  "比較条件をそろえる",
  "検索結果が回答の根拠になるか確かめる",
  "利用量から運用費用を見積もる",
];
const row =
  "block w-full p-3 my-2 rounded-md border border-line text-left hover:bg-sky-50 has-checked:bg-sky-50";
const primary = "bg-black text-white py-3 px-6 rounded-md disabled:opacity-50";

function choices(key: string, label: string, options: string[]) {
  return (
    <fieldset className="mt-6">
      <legend>{label}</legend>
      {options.map((text, i) => (
        <label className={row} key={i}>
          <input type="radio" name={key} required value={i} className="mr-3 accent-accent" />
          {text}
        </label>
      ))}
    </fieldset>
  );
}

function list(label: string, options: string[]) {
  return (
    <section className="mt-6">
      <h2>{label}</h2>
      <ul>
        {options.map((text, i) => (
          <li className="p-3 my-2 rounded-md border border-line" key={i}>
            {text}
          </li>
        ))}
      </ul>
    </section>
  );
}

function fields(step: Step) {
  switch (step.kind) {
    case "waiting":
      return <p>現在の回答は保存されています。初日から7日後に同じアカウントで開いてください。</p>;
    case "complete":
      return <p>試読は終了しました。ご協力ありがとうございました。</p>;
    case "initial_survey":
    case "final_survey":
      return (
        <>
          <h1 className="text-xl">この論点について、別の記事も読みたいと思いますか？</h1>
          <p className="my-4">1（まったく思わない）から5（とてもそう思う）まででお答えください。</p>
          {topics.map((label, i) => (
            <label key={label} className="block my-5">
              {label}
              <select name={"rating" + i} className={row} defaultValue="">
                <option value="">回答しない</option>
                {[1, 2, 3, 4, 5].map((x) => (
                  <option key={x}>{x}</option>
                ))}
              </select>
            </label>
          ))}
        </>
      );
    case "lookup":
      return (
        <>
          <h1 className="text-xl">指定された記事を探してください</h1>
          <p className="my-4">{step.target}</p>
          {step.items.map((item) => (
            <button className={row} key={item.entry_id} value={item.entry_id} name="entry_id">
              {item.title}
            </button>
          ))}
        </>
      );
    case "reuse":
      return (
        <>
          <h1 className="text-xl">またこのサービスを使いたいですか？</h1>
          <select name="reuse" className={row} defaultValue="">
            <option value="">回答しない</option>
            <option value="yes">はい</option>
            <option value="no">いいえ</option>
          </select>
          <label>
            理由（任意・個人情報は書かないでください）
            <textarea name="reason" className={row} rows={3} maxLength={1000} />
          </label>
        </>
      );
    case "example":
      return (
        <>
          <p>{step.summary}</p>
          <p className="mt-3">{step.explanation}</p>
          <h2 className="mt-6">{step.challenge.situation}</h2>
          <section className="mt-4 bg-sky-50 p-5">
            <h2>解答例</h2>
            <p>{step.challenge.choices[step.solution.choice]}</p>
            <p>{step.challenge.reasons[step.solution.reason]}</p>
            <p className="mt-3">{step.solution.rationale}</p>
            <ul className="list-disc pl-5 mt-3">
              {step.solution.conditions.map((s, i) => (
                <li key={i}>{s}</li>
              ))}
            </ul>
          </section>
        </>
      );
    case "summary":
      return <p>{step.summary}</p>;
    case "observe":
      return (
        <>
          <h1 className="text-xl">判断と理由の候補を確認する</h1>
          <p className="mt-3">{step.summary}</p>
          <p className="mt-3">{step.challenge.situation}</p>
          {list("判断の候補", step.challenge.choices)}
          {list("理由の候補", step.challenge.reasons)}
        </>
      );
    default:
      return (
        <>
          <h1 className="text-xl">
            {step.kind === "practice" ? "形式の練習" : "判断と理由を選ぶ"}
          </h1>
          <p className="mt-3">{step.summary}</p>
          <p className="mt-3">{step.challenge.situation}</p>
          {choices("choice", "あなたの判断", step.challenge.choices)}
          {choices("reason", "その理由", step.challenge.reasons)}
        </>
      );
  }
}

export function TrialPanel() {
  const [step, setStep] = useState<Step>();
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef<AbortController | null>(null);
  const form = useRef<HTMLFormElement>(null);
  useEffect(() => {
    const ctl = new AbortController();
    pending.current = ctl;
    request<Step>("/trial", ctl.signal)
      .then((data) => {
        if (!ctl.signal.aborted) setStep(data);
      })
      .catch(() => {
        if (!ctl.signal.aborted)
          setNote("試読の期間と利用権限を確認し、入口から開き直してください。");
      });
    return () => pending.current?.abort();
  }, []);
  async function send(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy || !step || !("operation_id" in step)) return;
    const button = (e.nativeEvent as SubmitEvent).submitter as HTMLButtonElement;
    const data = new FormData(e.currentTarget);
    const ctl = new AbortController();
    pending.current = ctl;
    const body =
      button?.name === "skip"
        ? { kind: "skip" }
        : step.kind === "lookup"
          ? { kind: "lookup", entry_id: button?.value }
          : step.kind === "reuse"
            ? {
                kind: "reuse",
                reuse: data.get("reuse") ? data.get("reuse") === "yes" : null,
                reason: data.get("reason") || null,
              }
            : "challenge" in step && step.kind !== "example" && step.kind !== "observe"
              ? {
                  kind: "select",
                  choice: Number(data.get("choice")),
                  reason: Number(data.get("reason")),
                }
              : step.kind === "initial_survey" || step.kind === "final_survey"
                ? {
                    kind: "rate",
                    ratings: topics.map((_, i) => Number(data.get("rating" + i)) || null),
                  }
                : { kind: "continue" };
    setBusy(true);
    setNote("");
    try {
      const next = await request<Step>("/trial/responses", ctl.signal, {
        ...body,
        operation_id: step.operation_id,
        presentation_id: step.presentation_id,
      });
      if (ctl.signal.aborted) return;
      setStep(next);
      if (next.kind === "lookup" && step.kind === "lookup") setNote("ほかの記事を選んでください。");
      window.scrollTo(0, 0);
      form.current?.focus();
    } catch {
      if (!ctl.signal.aborted)
        setNote("保存状況を確認できません。ページを開き直して再開してください。");
    } finally {
      if (!ctl.signal.aborted) setBusy(false);
    }
  }
  return (
    <main className="shell">
      <div className="mx-auto max-w-2xl py-8">
        <p className="mb-6 border-b border-line pb-3 text-accent font-semibold">
          AIE Journal　／　試読
        </p>
        {note && (
          <p role="alert" className="mb-5">
            {note}
          </p>
        )}
        {!step && !note && <p>読み込み中…</p>}
        {step && (
          <form ref={form} tabIndex={-1} onSubmit={send}>
            <fieldset disabled={busy} key={"operation_id" in step ? step.operation_id : step.kind}>
              {fields(step)}
              <div className="mt-6 flex gap-5 flex-wrap">
                {"operation_id" in step && step.kind !== "lookup" && (
                  <button className={primary}>
                    {step.kind === "reuse" ? "保存して終了" : "次へ"}
                  </button>
                )}
                {(step.kind === "delayed" || step.kind === "lookup") && (
                  <button name="skip" formNoValidate className="p-3 underline">
                    回答を見送る
                  </button>
                )}
              </div>
            </fieldset>
          </form>
        )}
      </div>
    </main>
  );
}
