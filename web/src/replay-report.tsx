"use client";

import { ChevronDown } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { sourceCredits } from "./source-credits";
import { sourceUrl } from "./source-url";
import { Button } from "./ui/button";

type Draft = {
  title: string; summary: string; detail?: string; example?: string; significance?: string;
  explanation: string; issuer: string; url: string; day: string; facts: string[]; license: string;
};

const labels = {
  skipped: "検証対象外", pending: "検証待ち", excluded: "選定で除外", held: "保留", passed: "合格",
};
type Row = {
  issue: string; short: number; week: number; status: keyof typeof labels; draft?: Draft;
};
type Report = { until: number; rows: Row[] };
type Props = { load: (signal: AbortSignal) => Promise<Report> };

function DraftView({ draft }: { draft: Draft }) {
  const url = sourceUrl(draft.url);
  const credit = sourceCredits([draft.url])[0];
  if (!url || !credit || draft.license !== "https://creativecommons.org/licenses/by/4.0/") {
    return <p>公式出典と利用条件を確認できないため、原稿を表示できません。</p>;
  }
  return (
    <details>
      <summary>原稿と根拠を読む　{draft.title}</summary>
      <div className="mb-5 border-l-2 border-blue-200 pl-3 sm:pl-5">
        <strong className="text-sm text-blue-950">検証用原稿・本人承認前・非掲載</strong>
        <h4>要約</h4>
        <p>{draft.summary}</p>
        {draft.detail && <><h4>詳しい内容</h4><p>{draft.detail}</p></>}
        {draft.example && <><h4>活用のイメージ（架空の例）</h4><p>{draft.example}</p></>}
        {draft.significance && <><h4>注目する理由と注意点</h4><p>{draft.significance}</p></>}
        <h4>解説</h4>
        <p>{draft.explanation}</p>
        <h4>元の根拠</h4>
        <ul className="list-disc pl-5">
          {draft.facts.map((fact, i) => <li key={i}><bdi>{fact}</bdi></li>)}
        </ul>
        <h4>公式出典</h4>
        <p>
          <bdi>{draft.issuer}</bdi>　<time dateTime={draft.day}>{draft.day}</time>
          　<a className="text-accent underline" href={url.href} target="_blank"
            rel="noopener noreferrer" referrerPolicy="no-referrer">公式資料を開く（{url.hostname}）</a>
        </p>
        <p className="text-sm">
          {credit}（
          <a className="text-accent underline" href={draft.license}
            target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">CC BY 4.0</a>）。
        </p>
      </div>
    </details>
  );
}

function Results({ rows }: { rows: Row[] }) {
  return (
    <>
      <p role="status">仮想配信日 {rows.length}日分　検証合格 {rows.filter(r => r.status === "passed").length}件</p>
      {rows.map(row => (
        <div key={row.issue} className="border-t border-line tabular-nums">
          <div className="grid grid-cols-[1fr_auto] items-center gap-x-4 py-3 text-sm sm:grid-cols-[1fr_2fr_auto]">
            <time dateTime={row.issue} className="font-bold">{row.issue}</time>
            <span className="col-span-2 row-start-2 sm:col-span-1 sm:row-start-auto">
              72時間 {row.short}件　168時間 {row.week}件
            </span>
            <strong className={row.status === "passed" ? "text-blue-800" : undefined}>{labels[row.status]}</strong>
          </div>
          {row.status === "passed" && row.draft && <DraftView draft={row.draft} />}
        </div>
      ))}
    </>
  );
}

function ReplayBody({ load }: Props) {
  const [view, setView] = useState<Report | "ready" | "loading" | "failed" | "expired">("ready");
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    if (typeof view !== "object") return;
    let timer: number;
    function check(until: number) {
      const remaining = until - Date.now();
      if (remaining <= 0) setView("expired");
      else timer = window.setTimeout(() => check(until), Math.min(remaining, 30_000));
    }
    check(view.until * 1000);
    return () => window.clearTimeout(timer);
  }, [view]);

  async function read() {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setView("loading");
    try {
      const report = await load(controller.signal);
      if (controller.signal.aborted || document.hidden) return;
      if (!Number.isSafeInteger(report.until) || !Array.isArray(report.rows)) throw Error();
      setView(report.until * 1000 > Date.now() ? report : "expired");
    } catch {
      if (!controller.signal.aborted) setView("failed");
    }
  }

  return (
    <div>
      <p>12月1日から23日までの各日の候補を、翌朝の仮想配信日ごとに表示します。選定前の候補数を公開から72時間以内と168時間以内で比べます。
        AIの検証対象は168時間以内の候補から各日最大1件です。日次の実績には含めません。</p>
      <Button type="button" variant="outline" disabled={view === "loading"} onClick={read}>
        {view === "loading" ? "取得中…" : "検証結果を取得"}
      </Button>
      {view === "failed" && <p role="alert">検証結果を取得できませんでした。</p>}
      {view === "expired" && <p role="status">検証結果の閲覧期限が過ぎました。</p>}
      {typeof view === "object" && <Results rows={view.rows} />}
    </div>
  );
}

export function ReplayReport({ load }: Props) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const close = () => setOpen(false);
    const hide = () => { if (document.hidden) close(); };
    document.addEventListener("visibilitychange", hide);
    window.addEventListener("pagehide", close);
    return () => {
      document.removeEventListener("visibilitychange", hide);
      window.removeEventListener("pagehide", close);
    };
  }, []);
  return (
    <section aria-label="過去分の再検証" className="mt-6 min-w-0 border-t-2 border-black wrap-anywhere">
      <h2>
        <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}
          className="flex w-full items-center justify-between gap-2 text-left">
          過去分の再検証
          <ChevronDown size={20} aria-hidden className={open ? "rotate-180" : undefined} />
        </button>
      </h2>
      {open && <ReplayBody load={load} />}
    </section>
  );
}
