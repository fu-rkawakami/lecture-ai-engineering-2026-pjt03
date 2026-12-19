"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { request } from "./api";
import type { components } from "./generated/api";

type Step = components["schemas"]["TrialStep"];
type WithdrawResponse = { withdrawn: boolean };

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
    case "consent":
      return (
        <>
          <h1 className="text-xl">試読への参加と同意について</h1>
          <p className="mt-3">
            AIE2026の受講生を対象に、ニュースの読み方が7日後の理解にどう影響するかを調べます。参加は任意です。
          </p>
          <ul className="list-disc pl-5 mt-4 space-y-2">
            <li>初日と7日後の回答を、無作為に割り当てた試験番号で照合します。</li>
            <li>氏名・学籍番号などの個人情報は収集しません。</li>
            <li>提出するのは集計結果だけです。</li>
            <li>集計を確認した後に個別の回答を削除します。</li>
            <li>
              試読期間中は、画面下部から参加を撤回して回答を削除できます。
            </li>
          </ul>
          <fieldset className="mt-6">
            <legend>確認事項（すべて必須）</legend>
            <label className={row}>
              <input type="checkbox" name="enrolled" required className="mr-3 accent-accent" />
              私は AIE2026 の受講生です。
            </label>
            <label className={row}>
              <input type="checkbox" name="agree" required className="mr-3 accent-accent" />
              説明を読み、試読への参加に同意します。
            </label>
          </fieldset>
        </>
      );
    case "missed":
      return (
        <p>初日の回答期間が終了しました。初日の課題が未完了のため、7日後の課題には進めません。参加の撤回は引き続き可能です。</p>
      );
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
  const [withdrawn, setWithdrawn] = useState(false);
  const [confirmWithdraw, setConfirmWithdraw] = useState(false);
  const pending = useRef<AbortController | null>(null);
  const form = useRef<HTMLFormElement>(null);
  const withdrawTrigger = useRef<HTMLButtonElement>(null);
  const withdrawPanel = useRef<HTMLDivElement>(null);
  const withdrawnNote = useRef<HTMLParagraphElement>(null);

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

  useEffect(() => {
    if (confirmWithdraw) withdrawPanel.current?.focus();
  }, [confirmWithdraw]);

  useEffect(() => {
    if (withdrawn) {
      window.scrollTo(0, 0);
      withdrawnNote.current?.focus();
    }
  }, [withdrawn]);

  async function send(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy || !step || !("operation_id" in step)) return;
    const button = (e.nativeEvent as SubmitEvent).submitter as HTMLButtonElement;
    const data = new FormData(e.currentTarget);
    if (step.kind === "consent" && (!data.get("enrolled") || !data.get("agree"))) return;
    const ctl = new AbortController();
    pending.current = ctl;
    const body =
      button?.name === "skip"
        ? { kind: "skip" }
        : step.kind === "consent"
          ? { kind: "consent", enrolled: true, agree: true }
          : step.kind === "lookup"
            ? { kind: "lookup", entry_id: button?.value }
            : step.kind === "reuse"
              ? {
                  kind: "reuse",
                  reuse: data.get("reuse") ? data.get("reuse") === "yes" : null,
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
    setConfirmWithdraw(false);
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

  async function withdraw() {
    if (busy || withdrawn) return;
    const ctl = new AbortController();
    pending.current = ctl;
    setBusy(true);
    setNote("");
    try {
      const res = await request<WithdrawResponse>("/trial/withdraw", ctl.signal, {});
      if (ctl.signal.aborted) return;
      if (!res.withdrawn) throw new Error("not withdrawn");
      setWithdrawn(true);
      setConfirmWithdraw(false);
      setStep(undefined);
    } catch {
      if (!ctl.signal.aborted)
        setNote("撤回の完了を確認できません。ページを開き直してご確認ください。");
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
        {!step && !note && !withdrawn && <p>読み込み中…</p>}
        {withdrawn && (
          <p ref={withdrawnNote} tabIndex={-1} role="status">
            試読への参加を撤回しました。記録された回答データは削除されました。
          </p>
        )}
        {step && !withdrawn && (
          <>
            <form ref={form} tabIndex={-1} onSubmit={send}>
              <fieldset disabled={busy} key={"operation_id" in step ? step.operation_id : step.kind}>
                {fields(step)}
                <div className="mt-6 flex gap-5 flex-wrap">
                  {"operation_id" in step && step.kind !== "lookup" && (
                    <button className={primary}>
                      {step.kind === "consent"
                        ? "同意して開始"
                        : step.kind === "reuse"
                          ? "保存して終了"
                          : "次へ"}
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
            <section aria-labelledby="withdraw-heading" className="mt-10 border-t border-line pt-6">
              <h2 id="withdraw-heading" className="sr-only">
                参加の撤回
              </h2>
              <button
                ref={withdrawTrigger}
                type="button"
                disabled={busy}
                aria-expanded={confirmWithdraw}
                aria-controls={confirmWithdraw ? "withdraw-confirm" : undefined}
                className="p-3 underline disabled:opacity-50"
                onClick={() => {
                  setNote("");
                  setConfirmWithdraw((prev) => !prev);
                }}
              >
                参加を撤回する
              </button>
              {confirmWithdraw && (
                <div
                  id="withdraw-confirm"
                  ref={withdrawPanel}
                  tabIndex={-1}
                  role="region"
                  aria-labelledby="withdraw-confirm-title"
                  aria-describedby="withdraw-confirm-desc"
                  className="mt-4 rounded-md border border-line p-4"
                  onKeyDown={(e) => {
                    if (e.key === "Escape" && !busy) {
                      setConfirmWithdraw(false);
                      withdrawTrigger.current?.focus();
                    }
                  }}
                >
                  <p id="withdraw-confirm-title" className="font-semibold">
                    参加を撤回しますか？
                  </p>
                  <p id="withdraw-confirm-desc" className="mt-2">
                    撤回すると、これまでの回答データは削除され、元に戻せません。
                  </p>
                  <div className="mt-4 flex gap-5 flex-wrap">
                    <button type="button" disabled={busy} className={primary} onClick={withdraw}>
                      参加を撤回してデータを削除する
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      className="p-3 underline disabled:opacity-50"
                      onClick={() => {
                        setConfirmWithdraw(false);
                        withdrawTrigger.current?.focus();
                      }}
                    >
                      キャンセル
                    </button>
                  </div>
                </div>
              )}
            </section>
          </>
        )}
      </div>
    </main>
  );
}
