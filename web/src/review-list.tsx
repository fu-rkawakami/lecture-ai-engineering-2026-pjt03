import { useEffect, useRef, useState, type ReactNode } from "react";
import { CalendarDays, CheckCheck, ChevronDown, Search, X } from "lucide-react";
import { Pager } from "./pager";
import { filtered, groupOf, type Filters, type ReviewRow, type Bucket } from "./review-queue";
import { validSlots } from "./article-format";
import type { Send } from "./review-model";
import ui from "./review-list.module.css";

const tabs: Record<Bucket, string> = {
  ready: "確認待ち", held: "要修正", published: "掲載", history: "非掲載", all: "すべて",
};
export const initialReviewFilters: Filters = { bucket: "ready", query: "", kind: "all", from: "", to: "" };
const pageSize = 10;
const identity = (row: ReviewRow) => row.item.id;

export function ReviewList({
  rows,
  send,
  filter: controlledFilter,
  onFilterChange,
  page: controlledPage,
  onPageChange,
  children,
}: {
  rows: ReviewRow[];
  send: Send;
  filter?: Filters;
  onFilterChange?: (next: Filters) => void;
  page?: number;
  onPageChange?: (next: number) => void;
  children: (row: ReviewRow, submit: Send) => ReactNode;
}) {
  const [localFilter, setLocalFilter] = useState(initialReviewFilters);
  const [localPage, setLocalPage] = useState(1);
  const filter = controlledFilter ?? localFilter;
  const setFilter = onFilterChange ?? setLocalFilter;
  const page = controlledPage ?? localPage;
  const setPage = onPageChange ?? setLocalPage;
  const [calendar, setCalendar] = useState(false);
  const [advance, setAdvance] = useState<string[] | null>(null);
  const edited = useRef(new Set<string>());
  const list = useRef<HTMLDivElement>(null);
  const { bucket, query, kind, from, to } = filter;
  const invalid = !!from && !!to && from > to;
  const scoped = filtered(rows, { ...filter, bucket: "all" });
  const counts = {ready: 0, held: 0, published: 0, history: 0, all: scoped.length};
  for (const row of scoped) counts[groupOf(row)]++;
  const nextBucket = (["held", "published"] as const).find(key => counts[key] > 0);
  const matches = bucket === "all" ? scoped : scoped.filter(row => groupOf(row) === bucket);
  const pages = Math.ceil(matches.length / pageSize);
  const current = Math.max(1, Math.min(page, pages));
  const start = (current - 1) * pageSize;
  const shown = matches.slice(start, start + pageSize);
  const slots = shown.flatMap(row => row.item.slots && validSlots(row.item.slots) ? [row.item.slots] : [])[0];
  const active = !!(query || from || to || kind !== "all");
  const update = (changes: Partial<Filters>) => {
    setFilter({ ...filter, ...changes });
    setPage(1);
  };

  // Keep in-progress notes for the exact revision in memory across filters.
  const onPage = new Set(shown.map(row => row.key));
  const retained = rows.filter(row => edited.current.has(row.key) && !onPage.has(row.key));
  useEffect(() => {
    const keys = new Set(rows.map(row => row.key));
    for (const key of edited.current) if (!keys.has(key)) edited.current.delete(key);
    for (const el of list.current?.querySelectorAll<HTMLDetailsElement>("[hidden] > details[open]") ?? []) {
      el.open = false;
    }
  }, [rows, filter, current]);

  useEffect(() => {
    if (!advance || !list.current) return;
    // Continue only to drafts still pending in this filter after saving.
    const indexes = new Map(matches.map((row, i) => [identity(row), i]));
    const index = advance.map(id => indexes.get(id)).find(i => i !== undefined && groupOf(matches[i]) === "ready");
    if (index !== undefined && Math.floor(index / pageSize) + 1 !== current) {
      setPage(Math.floor(index / pageSize) + 1);
      return;
    }
    const draft = index === undefined ? null :
      list.current.querySelector<HTMLDetailsElement>('[data-slot="' + (index - start) + '"] > details');
    if (draft) draft.open = true;
    const target = draft?.querySelector("summary") ?? list.current;
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: "start" });
    setAdvance(null);
  }, [advance, matches, start, current]);

  function submission(row: ReviewRow): Send {
    return (path, payload, prompt) => {
      const move = groupOf(row) === "ready" && path === "decision" &&
        "action" in payload && ["approve", "approve_both", "reject"].includes(String(payload.action));
      const index = matches.indexOf(row);
      const following = [...matches.slice(index + 1), ...matches.slice(0, index)]
        .filter(item => groupOf(item) === "ready").map(identity);
      return send(path, payload, prompt, move ? () => {
        edited.current.delete(row.key);
        setAdvance(following);
      } : undefined);
    };
  }

  return (
    <div className={ui.list} ref={list} tabIndex={-1}>
      <div className={ui.groups} role="group" aria-label="原稿の状態">
        {(Object.keys(tabs) as Bucket[]).map(key => (
          <button type="button" key={key} data-tone={key} aria-pressed={key === bucket}
            onClick={() => update({bucket:key})}>
            <span>{tabs[key]}</span><b>{counts[key]}</b>
          </button>
        ))}
      </div>
      <div className={ui.tools}>
        <div className={ui.search}>
          <Search size={17} aria-hidden />
          <input type="search" aria-label="原稿を検索" placeholder="タイトル・要約を検索" autoComplete="off"
            value={query} onChange={e => update({query:e.target.value})} />
        </div>
        <select aria-label="原稿の種類" value={kind} onChange={e => update({kind:e.target.value as Filters["kind"]})}>
          <option value="all">すべての種類</option><option value="paper">論文</option>
          <option value="product">ニュース</option>
        </select>
        <button type="button" className={ui.dates} aria-expanded={calendar} aria-controls="review-dates"
          onClick={() => setCalendar(!calendar)}>
          <CalendarDays size={16} aria-hidden />{from || to ? "期間指定中" : "期間を指定"}<ChevronDown size={15} aria-hidden />
        </button>
      </div>
      <div id="review-dates" hidden={!calendar} className={ui.calendar}>
        <label>開始日<input type="date" value={from} onChange={e => update({from:e.target.value})} /></label>
        <label>終了日<input type="date" value={to} onChange={e => update({to:e.target.value})} /></label>
        <small>日次・手動運転の原稿は配信日で絞り込みます。</small>
      </div>
      {invalid && <p role="alert">終了日には開始日以降の日付を指定してください。</p>}
      <div className={ui.meta}>
        <span aria-live="polite">{matches.length ? (start+1) + "–" + (start+shown.length) + " / " : ""}{matches.length}件
          {(from || to) && "　" + (from || "") + " ～ " + (to || "")}</span>
        {active && <button type="button" onClick={() => update({...initialReviewFilters, bucket})}><X size={14} aria-hidden />条件をクリア</button>}
      </div>
      {bucket === "held" && <small>照合で指摘があり修正が必要な原稿と、改稿・再照合の完了待ちの原稿です。</small>}
      {slots && <p className={ui.slots} role="status">
        <strong>{slots.day} 朝刊　最大{slots.limit}件</strong>　承認済みの掲載候補 {slots.approved}件（絞り込み前）<br />
        通常稿と事実を補完した原稿で同じ枠を使います。掲載したい原稿を選んで承認してください。
        上限を超えると掲載時の順位で決まり、枠外の補完稿は翌日に繰り越しません。
      </p>}
      {bucket === "published" && <small>掲載前の承認済みの原稿と、現在掲載中の原稿です。掲載候補なしの原稿は「非掲載」にあります。</small>}
      {bucket === "history" && <small>掲載候補なし（承認済み）・掲載見送り・却下・期限切れ・修正受付終了・取り下げ・評価専用の原稿などを表示します。</small>}
      {bucket === "all" && <small>確認待ちから非掲載まで、すべての状態の原稿を表示します。</small>}
      {!invalid && !shown.length && (
        <div className={ui.empty}>
          {bucket === "ready" && !active ? <>
            <CheckCheck size={24} aria-hidden /><strong>確認待ちの原稿はありません</strong>
            {nextBucket && <button type="button" onClick={() => update({bucket:nextBucket})}>{tabs[nextBucket]}の{counts[nextBucket]}件を見る</button>}
          </> : "条件に合う原稿はありません。"}
        </div>
      )}
      {[...shown, ...retained].map((row, i) => (
        <div key={row.key} hidden={i >= shown.length} data-slot={i}
          onInputCapture={() => edited.current.add(row.key)}
          onChangeCapture={() => edited.current.add(row.key)}>
          {children(row, submission(row))}
        </div>
      ))}
      <Pager label="原稿のページ送り" page={current} pages={pages} onPage={n => {
        setPage(n);
        list.current?.focus({preventScroll:true});
        list.current?.scrollIntoView({block:"start"});
      }} />
    </div>
  );
}
