"use client";

import { useEffect, useState } from "react";
import { admin } from "./operations";
import { sourceUrl } from "./source-url";
import { Button } from "./ui/button";

type Notes = { rationale: string; answer: [number, number]; conditions: string[] };
type Lesson = { explanation: string; focus: string; discussion: string };
type Result = Notes & Lesson & { choice?: boolean; reason?: boolean };
type Item = {
  id: string; name: string; date: string; route: string; primary: number;
  state?: "READY" | "PUBLISHED" | "HIDDEN" | "REJECTED";
  sources: Record<string, string>;
  article: { title: string; summary: string } & Partial<Lesson>;
  q: { situation: string; choices: string[]; reasons: string[] } & Partial<Notes>;
};
type Batch = { items: Item[]; version: number };
const labels = { READY: "確認待ち", PUBLISHED: "本人限定で掲載中", HIDDEN: "取り下げ済み", REJECTED: "却下済み" };
const actions = { approve: "承認して本人用に掲載", reject: "却下", withdraw: "取り下げ" };

function Story({ item, version, refresh, manage }: {
  item: Item; version: number; refresh: () => void; manage: boolean;
}) {
  const { q, article: a, state } = item;
  const [choice, choose] = useState<number>();
  const [reason, explain] = useState<number>();
  const [grade, setGrade] = useState<Result>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(action?: keyof typeof actions) {
    if (busy || (action && !confirm("「" + item.name + "」を" + actions[action] + "しますか？"))) return;
    setBusy(true);
    try {
      const ref = { id: item.id, version };
      if (action) {
        await admin("products/decision", { ...ref, action, confirmed: true });
        refresh();
      } else {
        setGrade(await admin<Result>("products/answer", { ...ref, choice, reason }));
      }
    } catch {
      setError("最新の状態を確認できません。上の「更新」で読み直してください。");
    } finally { setBusy(false); }
  }
  const notes = grade || (manage && state ? { ...a, ...q } as Result : undefined);
  return (
    <article className="border-t border-black py-7 space-y-5 text-base leading-7 wrap-anywhere">
      <div className="flex flex-wrap gap-3 items-center text-sm">
        <span className="bg-[#eaf3ff] text-accent font-semibold px-2">第{item.primary}回</span>
        <span>発表日 {item.date}</span>{state && <strong>{labels[state]}</strong>}
      </div>
      <h2 className="font-serif font-bold text-2xl leading-snug">{a.title}</h2>
      <p>{a.summary}</p>
      <div className="flex flex-wrap gap-x-5 gap-y-1 text-sm">
        {Object.entries(item.sources).map(([name, url]) => sourceUrl(url) &&
          <a key={name} className="text-accent underline underline-offset-4" href={url}
            target="_blank" rel="noreferrer">{name} ↗</a>)}
      </div>
      {manage && <p className="text-sm">見つけた経路　{item.route}</p>}
      <h3 className="font-bold">{q.situation}</h3>
      {[q.choices, q.reasons].map((list, i) => (
        <fieldset key={i} disabled={manage || busy || !!grade || !!error} className="border-t border-line">
          <legend className="pr-3 font-semibold">{i ? "理由" : "判断"}</legend>
          {list.map((text, j) => (
            <label key={j} className="flex gap-3 items-start py-2">
              {!manage && <input className="mt-2" type="radio" name={item.id + i}
                checked={(i ? reason : choice) === j} onChange={() => (i ? explain : choose)(j)} />}
              <span>{String.fromCharCode(65+j)}. {text}
                {notes?.answer[i] === j && <strong className="text-accent">　正解</strong>}</span>
            </label>
          ))}
        </fieldset>
      ))}
      {!manage && !notes && <Button disabled={choice == null || reason == null || busy || !!error}
        onClick={() => submit()}>採点して解説を読む</Button>}
      {notes && <div className="space-y-3 bg-[#f4f8fd] p-5">
        {grade && <strong role="status">判断 {grade.choice ? "正解" : "不正解"}　理由 {grade.reason ? "正解" : "不正解"}</strong>}
        <p>{notes.rationale}</p><p>{notes.explanation}</p><p>{notes.focus}</p>
        <details><summary className="cursor-pointer">それぞれの判断が役立つ条件</summary>
          {notes.conditions.map((line, i) => <p key={i}>{String.fromCharCode(65+i)}. {line}</p>)}
        </details><p className="font-semibold">{notes.discussion}</p>
      </div>}
      {manage && <div className="flex gap-3 flex-wrap">
        {state === "READY" && <>
          <Button disabled={busy || !!error} onClick={() => submit("approve")}>{actions.approve}</Button>
          <Button disabled={busy || !!error} variant="outline" onClick={() => submit("reject")}>却下</Button>
        </>}
        {state === "PUBLISHED" && <Button disabled={busy || !!error} variant="outline" onClick={() => submit("withdraw")}>取り下げ</Button>}
      </div>}
      {error && <p role="alert">{error}</p>}
    </article>
  );
}

export function Products({ manage }: { manage: boolean }) {
  const [batch, setBatch] = useState<Batch>();
  const [error, setError] = useState(false);
  const [generation, reload] = useState(0);
  const refresh = () => { setBatch(undefined); setError(false); reload(g => g + 1); };
  useEffect(() => {
    let active = true;
    admin<Batch>("products/" + (manage ? "desk" : "read"))
      .then(b => { if (active) setBatch(b); }).catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, [manage, generation]);
  return (
    <main className="mx-auto max-w-3xl px-5 pb-12">
      <div className="flex items-center justify-between mt-8">
        <h1 className="font-serif font-bold text-3xl">製品ニュース{manage && "の確認"}</h1>
        <Button variant="ghost" onClick={refresh}>更新</Button>
      </div>
      <p className="my-5 text-sm text-slate-600">本人限定の特集 · 12月27日まで　{manage
        ? "出典と設問を確認してください。承認した記事と設問はこの特集にすぐ掲載されます。"
        : "日次の新着とは別に、発表日を添えて紹介します。"}</p>
      {error ? <p role="alert">製品ニュースを取得できませんでした。</p> : !batch ? <p>読み込み中…</p>
        : !batch.items.length ? <p>掲載中の記事はありません。運営画面で原稿を確認できます。</p>
        : batch.items.map(item => <Story key={item.id + batch.version} item={item}
          version={batch.version} manage={manage} refresh={refresh} />)}
    </main>
  );
}
