"use client";

import { StorySections } from "./story-sections";
import type { StoryBody } from "./api";
import { useEffect, useState } from "react";
import { Failure, type Index, type Result as Feedback } from "./api";
import { ArticleLayout, Learning } from "./article";
import { Quiz } from "./quiz";
import type { Saved } from "./meta";
import { productCard, type ProductCardInput } from "./product-feed";
import { admin } from "./operations";
import { sourceUrl } from "./source-url";
import { Button } from "./ui/button";

type Notes = { rationale: string; answer: [Index, Index]; conditions: Feedback["solution"]["conditions"] };
type Lesson = { explanation: string; focus: string; discussion: string };
type Result = Notes & Lesson & { choice: boolean; reason: boolean };
type Item = {
  id: string; name: string; date: string; route: string; primary: ProductCardInput["primary"];
  state?: "READY" | "PUBLISHED" | "HIDDEN" | "REJECTED";
  sources: Record<string, string>;
  article: { title: string; summary: string } & Partial<Lesson & StoryBody>;
  q: { situation: string; choices: string[]; reasons: string[] } & Partial<Notes>;
};
type Batch = { items: Item[]; version: number };
export type Feature = Item & ProductCardInput & { body?: StoryBody };

export function ProductDetail({ item, version, back, saved, reload }: {
  item: Feature; version: number; saved: Saved; back: () => void; reload: () => void;
}) {
  const card = productCard(item);
  const sources = Object.entries(item.sources).map(([issuer, url]) => ({ issuer, url }));
  async function submitAnswer(choice: Index, reason: Index, signal: AbortSignal) {
    try {
      const grade = await admin<Result>("products/answer", { id: item.id, version, choice, reason }, signal);
      return {
        correct: grade.choice && grade.reason,
        choice_correct: grade.choice,
        reason_correct: grade.reason,
        solution: {
          choice: grade.answer[0], reason: grade.answer[1],
          rationale: grade.rationale, conditions: grade.conditions,
        },
        commentary: {
          explanation: grade.explanation, focus: grade.focus, discussion: grade.discussion,
        },
      };
    } catch (e) {
      if (typeof e === "number") throw new Failure(e, "PRODUCT_UNAVAILABLE");
      throw e;
    }
  }
  return (
    <ArticleLayout body={item.body} card={card} sources={sources} saved={saved} back={back} announcement={item.date} daily>
      <Learning card={card}>
        <Quiz key={item.id + version} challenge={item.q} submitAnswer={submitAnswer} reload={reload} />
      </Learning>
    </ArticleLayout>
  );
}

const labels = { READY: "確認待ち", PUBLISHED: "本人限定で掲載中", HIDDEN: "取り下げ済み", REJECTED: "却下済み" };
const actions = { approve: "承認して本人用に掲載", reject: "却下", withdraw: "取り下げ" };

function Story({ item, version, refresh }: {
  item: Item; version: number; refresh: () => void;
}) {
  const { q, article: a, state } = item;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(action: keyof typeof actions) {
    if (busy || !confirm("「" + item.name + "」を" + actions[action] + "しますか？")) return;
    setBusy(true);
    try {
      const ref = { id: item.id, version };
      await admin("products/decision", { ...ref, action, confirmed: true });
      refresh();
    } catch {
      setError("最新の状態を確認できません。「更新」で読み直してください。");
    } finally { setBusy(false); }
  }
  const notes = state ? { ...a, ...q } : undefined;
  return (
    <div className="border-t border-black py-7 space-y-5 text-base leading-7 wrap-anywhere">
      <div className="flex flex-wrap gap-3 items-center text-sm">
        <span className="bg-[#eaf3ff] text-accent font-semibold px-2">第{item.primary}回</span>
        <span>発表日 {item.date}</span>{state && <strong>{labels[state]}</strong>}
      </div>
      <h2 className="font-serif font-bold text-2xl leading-snug">{a.title}</h2>
      <p>{a.summary}</p>
      <StorySections body={a} />
      <div className="flex flex-wrap gap-x-5 gap-y-1 text-sm">
        {Object.entries(item.sources).map(([name, url]) => sourceUrl(url) &&
          <a key={name} className="text-accent underline underline-offset-4" href={url}
            target="_blank" rel="noreferrer">{name} ↗</a>)}
      </div>
      <p className="text-sm">見つけた経路　{item.route}</p>
      <h3 className="font-bold">{q.situation}</h3>
      {[q.choices, q.reasons].map((list, i) => (
        <fieldset key={i} disabled className="border-t border-line">
          <legend className="pr-3 font-semibold">{i ? "理由" : "判断"}</legend>
          {list.map((text, j) => (
            <label key={j} className="flex gap-3 items-start py-2">
              <span>{String.fromCharCode(65+j)}. {text}
                {notes?.answer?.[i] === j && <strong className="text-accent">　正解</strong>}</span>
            </label>
          ))}
        </fieldset>
      ))}
      {notes && <div className="space-y-3 bg-[#f4f8fd] p-5">
        <p>{notes.rationale}</p><p>{notes.explanation}</p><p>{notes.focus}</p>
        <details><summary className="cursor-pointer">それぞれの判断が役立つ条件</summary>
          {notes.conditions?.map((line, i) => <p key={i}>{String.fromCharCode(65+i)}. {line}</p>)}
        </details><p className="font-semibold">{notes.discussion}</p>
      </div>}
      <div className="flex gap-3 flex-wrap">
        {state === "READY" && <>
          <Button disabled={busy || !!error} onClick={() => submit("approve")}>{actions.approve}</Button>
          <Button disabled={busy || !!error} variant="outline" onClick={() => submit("reject")}>却下</Button>
        </>}
        {state === "PUBLISHED" && <Button disabled={busy || !!error} variant="outline" onClick={() => submit("withdraw")}>取り下げ</Button>}
      </div>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}

export function ProductDesk() {
  const [batch, setBatch] = useState<Batch>();
  const [error, setError] = useState(false);
  const [generation, reload] = useState(0);
  const refresh = () => { setBatch(undefined); setError(false); reload(g => g + 1); };
  useEffect(() => {
    let active = true;
    admin<Batch>("products/desk")
      .then(b => { if (active) setBatch(b); }).catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, [generation]);
  return (
    <main className="mx-auto max-w-3xl px-5 pb-12">
      <div className="flex items-center justify-between mt-8">
        <h1 className="font-serif font-bold text-3xl">製品ニュースの確認</h1>
        <Button variant="ghost" onClick={refresh}>更新</Button>
      </div>
      <p className="my-5 text-sm text-slate-600">本人限定 · 12月27日まで　出典と設問を確認してください。承認すると記事一覧にすぐ掲載されます。</p>
      {error ? <p role="alert">製品ニュースを取得できませんでした。</p> : !batch ? <p>読み込み中…</p>
        : !batch.items.length ? <p>確認する製品ニュースはありません。</p>
        : batch.items.map(item => <Story key={item.id + batch.version} item={item}
          version={batch.version} refresh={refresh} />)}
    </main>
  );
}
