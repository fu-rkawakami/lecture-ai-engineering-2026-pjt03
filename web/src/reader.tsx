"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowRight,
  Bookmark,
  BookOpen,
  CalendarDays,
  ChevronDown,
  CircleHelp,
  RefreshCw,
  Search,
  SearchX,
  X,
} from "lucide-react";

import { dateLabel, detail, list, message, type Detail, type Filter, type ListCache, type PageData } from "./api";
import { mergeCards } from "./product-feed";
import { ProductDetail, type Feature } from "./products";
import { admin } from "./operations";
import { Article } from "./article";
import type { SampleDetail } from "./sample-stories";
import { Pager } from "./pager";

import { Lecture, lectures, Save, type Saved } from "./meta";
import { Button } from "./ui/button";

const PAGE_SIZE = 10;
const API_SIZE = 20;
const neededFor = (page: number) => Math.ceil(page * PAGE_SIZE / API_SIZE) * API_SIZE;

type Edition = "operations" | "owner" | "daily" | "rehearsal" | "draft";
const captions = {
  operations: "日次配信",
  owner: "本人専用・架空記事",
  daily: "端末内・日次配信",
  rehearsal: "端末内・配信テスト",
  draft: "端末内・未承認",
};
const statusText = {
  PENDING: "本日の更新待ち",
  PUBLISHED: "本日配信済み",
  EMPTY: "本日の新着なし",
  WITHHELD: "本日の掲載は見送り",
  PARTIAL: "一部の情報源を未確認",
  FAILED: "本日の更新は未完了です",
};
type Location = { entry?: string; via?: string; invalid?: boolean; sample?: boolean };

function readerPath(sample: boolean, entry?: string) {
  const query = new URLSearchParams();
  if (sample) query.set("sample", "100");
  if (entry) query.set("entry", entry);
  return query.size ? "/?" + query : "/";
}
type View = {
  data?: PageData; item?: Detail | SampleDetail; error?: string; warning?: string;
  feature?: { item: Feature; version: number };
};

async function combined(filters: Filter, signal: AbortSignal, needed: number, cache: ListCache, entry?: string): Promise<View> {
  const products = () => admin<{ items: Feature[]; version: number }>("products/read", undefined, signal);
  if (entry) {
    const batch = await products();
    const item = batch.items.find(p => "product-" + p.id === entry);
    return item ? { feature: { item, version: batch.version } }
      : { error: "現在この記事は閲覧できません。" };
  }
  const [papers, features] = await Promise.allSettled([list(filters, signal, needed, cache), products()]);
  if (papers.status === "rejected" && features.status === "rejected") throw papers.reason;
  const page: PageData = papers.status === "fulfilled" ? papers.value
    : { items: [], status: "FAILED", next_cursor: null, updated_at: null };
  const items = mergeCards(page.items, features.status === "fulfilled" ? features.value.items : [], filters);
  const missing = features.status === "rejected" ? "製品ニュース" : papers.status === "rejected" ? "論文" : "";
  const total = (page.total ?? page.items.length) + items.length - page.items.length;
  return { data: { ...page, items, total }, warning: missing && (missing + "を取得できませんでした。") };
}

function route(): Location {
  const p = new URLSearchParams(window.location.search);
  if (
    p.has("view") ||
    p.getAll("entry").length > 1 ||
    p.getAll("via").length > 1 ||
    ["entry", "via"].some((k) => p.has(k) && !/^[a-zA-Z0-9_-]{1,128}$/.test(p.get(k)!))
  ) {
    return { invalid: true };
  }
  const entry = p.get("entry") ?? undefined;
  const sample = p.get("sample") === "100";
  if (entry && sample !== /^(?:product-)?sample-/.test(entry)) return { invalid: true };
  return { entry, via: p.get("via") ?? undefined, sample };
}

const editionNotice = process.env.NEXT_PUBLIC_PJT03_OPERATIONS === "1"
  ? "回答数は個人を特定せずに集計します。"
  : "回答は採点のみに使い、保存・集計しません。";

function Help({ daily, personal }: { daily: boolean; personal: boolean }) {
  const dialog = useRef<HTMLDialogElement>(null);
  return (
    <>
      <button
        type="button"
        className="help"
        aria-label="使い方"
        onClick={() => dialog.current?.showModal()}
      >
        <CircleHelp size={21} />
      </button>
      <dialog ref={dialog} aria-labelledby="guide">
        <div className="flex items-center justify-between">
          <h2 id="guide">この画面の使い方</h2>
          <button
            type="button"
            aria-label="閉じる"
            className="help"
            onClick={() => dialog.current?.close()}
          >
            <X size={20} />
          </button>
        </div>
        <p>
          {daily
            ? "掲載された記事を配信日・講義回・キーワードで検索できます。設問付きの記事は採点後に解説が表示されます。"
            : "開発用に選んだ実際の論文から作成した、配信前の原稿です。記事の日付は原稿の作成日です。"}
        </p>
        <p>
          記事を開いて、判断とその理由を一つずつ選んでください。採点すると、講義とのつながりや、他の選択肢が有効になる条件も読めます。
        </p>
        <p>
          {personal ? "回答は採点のみに使い、保存・集計しません。" : editionNotice}「あとで読む」はこのタブでのみ有効で、再読み込みすると消えます。
        </p>
      </dialog>
    </>
  );
}

function Today() {
  const [date, setDate] = useState("");
  useEffect(() => {
    const formatter = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Tokyo" });
    const update = () => setDate(formatter.format(new Date()));
    update();
    const timer = window.setInterval(update, 60_000);
    return () => window.clearInterval(timer);
  }, []);
  return date ? <time dateTime={date}>{dateLabel(date)}</time> : null;
}

function LectureIndex({ choose }: { choose: (no: number) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  return (
    <>
      <button type="button" aria-haspopup="dialog" onClick={() => dialog.current?.showModal()}>
        <BookOpen size={17} /> 講義一覧
      </button>
      <dialog ref={dialog} aria-labelledby="lectures" className="lecture-index">
        <div className="flex items-center justify-between">
          <h2 id="lectures">講義一覧</h2>
          <button type="button" aria-label="閉じる" className="help" onClick={() => dialog.current?.close()}>
            <X size={20} />
          </button>
        </div>
        <p>講義を選ぶと、検索語と期間を保ったまま、関連する記事を表示します。</p>
        <ol>
          {lectures.slice(1).map((name, i) => (
            <li key={name}>
              <button type="button" onClick={() => {
                dialog.current?.close();
                choose(i + 1);
              }}>
                <span>第{i + 1}回</span>{name}<ArrowRight size={16} />
              </button>
            </li>
          ))}
        </ol>
      </dialog>
    </>
  );
}

function periodLabel({ since, through }: Filter) {
  if (!since) return through + " 以前";
  if (!through) return since + " 以降";
  return since === through ? since : since + " 〜 " + through;
}

function Tools({
  filters,
  onChange,
  daily,
}: {
  daily: boolean;
  filters: Filter;
  onChange: (value: Filter) => void;
}) {
  const dates = useRef<HTMLDialogElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const [composing, setComposing] = useState(false);
  const [query, setQuery] = useState(filters.q || "");
  const [invalid, setInvalid] = useState(false);
  const throughInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (invalid) throughInput.current?.focus();
  }, [invalid]);
  useEffect(() => {
    if (composing || query === (filters.q || "")) return;
    const timer = window.setTimeout(() => onChange({ ...filters, q: query }), 260);
    return () => clearTimeout(timer);
  }, [composing, query, filters, onChange]);
  return (
    <div className="tools">
      <div className="search" role="search">
        <label>
          <Search size={19} />
          <input
            ref={search}
            id="article-search"
            aria-label="記事を検索"
            onCompositionStart={() => setComposing(true)}
            onCompositionEnd={() => setComposing(false)}
            type="search"
            value={query}
            maxLength={120}
            placeholder="タイトル・要約を検索"
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>
        {query && (
          <button aria-label="検索語を消す" type="button" onClick={() => {
            setQuery("");
            search.current?.focus();
          }}>
            <X size={16} />
          </button>
        )}
      </div>
      <label className="lecture-select">
        <select
          id="lecture-filter"
          value={filters.lecture_no ?? ""}
          aria-label="講義回で絞り込む"
          onChange={(e) =>
            onChange({ ...filters, lecture_no: Number(e.target.value) || undefined })
          }
        >
          <option value="">すべての講義</option>
          {lectures.slice(1).map((l, i) => (
            <option key={l} value={i + 1}>
              第{i + 1}回　{l}
            </option>
          ))}
        </select>
        <ChevronDown size={16} />
      </label>
      <Button
        variant="outline"
        id="period-filter"
        className="date-button"
        aria-haspopup="dialog"
        data-active={filters.since || filters.through ? "" : undefined}
        onClick={() => {
          dates.current?.querySelector("form")?.reset();
          setInvalid(false);
          dates.current?.showModal();
        }}
      >
        <CalendarDays size={17} />
        {filters.since || filters.through ? "期間指定中" : "期間を指定"}
        <ChevronDown size={16} />
      </Button>
      <dialog ref={dates} aria-labelledby="date-title">
        <form
          key={(filters.since || "") + "/" + (filters.through || "")}
          onInput={() => setInvalid(false)}
          onSubmit={(e) => {
            e.preventDefault();
            const data = new FormData(e.currentTarget);
            const since = String(data.get("since") || "");
            const through = String(data.get("through") || "");
            if (since && through && since > through) {
              if (invalid) throughInput.current?.focus();
              setInvalid(true);
              return;
            }
            onChange({ ...filters, since, through });
            dates.current?.close();
          }}
        >
          <div className="flex items-center justify-between">
            <h2 id="date-title">{daily ? "配信日" : "原稿の作成日"}で絞り込む</h2>
            <button
              aria-label="閉じる"
              className="help"
              type="button"
              onClick={() => dates.current?.close()}
            >
              <X size={20} />
            </button>
          </div>
          <label>
            開始日
            <input name="since" type="date" defaultValue={filters.since} />
          </label>
          <label>
            終了日
            <input
              ref={throughInput}
              name="through"
              type="date"
              defaultValue={filters.through}
              aria-invalid={invalid || undefined}
              aria-describedby={invalid ? "period-error" : undefined}
            />
          </label>
          {invalid && <p id="period-error" role="alert">終了日は開始日以降にしてください。</p>}
          <div className="flex items-center justify-between mt-6">
            <Button
              variant="ghost"
              type="button"
              onClick={() => {
                onChange({ ...filters, since: "", through: "" });
                dates.current?.close();
              }}
            >
              指定を解除
            </Button>
            <Button type="submit">適用する</Button>
          </div>
        </form>
      </dialog>
    </div>
  );
}

export function Reader({
  actions,
  sampleActions,
  pilot = false,
  early = false,
}: {
  actions?: React.ReactNode;
  sampleActions?: React.ReactNode;
  pilot?: boolean;
  early?: boolean;
}) {
  const [edition, setEdition] = useState<Edition | null>(null);
  const daily = !pilot && (edition === "operations" || edition === "owner" || edition === "daily" || edition === "rehearsal");
  const unified = early && !pilot;
  const [location, setLocation] = useState<Location | null>(null);
  const sample = Boolean(sampleActions && location?.sample);
  const listPath = readerPath(sample);
  const [filters, updateFilters] = useState<Filter>({});
  const [page, setPage] = useState(1);
  const pageFocus = useRef(false);
  // Keep search text out of the URL and persistent browser history.
  const scope = useRef(0);
  const contexts = useRef(new Map<number, { filters: Filter; savedTab: boolean }>());
  const setFilters = useCallback((change: React.SetStateAction<Filter>) => {
    scope.current++;
    history.replaceState({ journalPage: 1, scope: scope.current }, "", window.location.href);
    setPage(1);
    updateFilters(change);
  }, []);
  const [view, setView] = useState<View>({});
  const [savedIds, setSavedIds] = useState<string[]>([]);
  const stored = savedIds.filter(id => /^(?:product-)?sample-/.test(id) === sample);
  const [savedTab, setSavedTab] = useState(false);
  const needed = savedTab ? Infinity : neededFor(page);
  const [revision, refresh] = useState(0);
  // Never reuse cards after opening an article, changing filters, or reloading.
  const cache = useMemo<ListCache>(() => ({}), [location, filters, revision, unified, savedTab]);
  const [toolVersion, resetTool] = useState(0);
  const focusAfterClear = useRef(false);
  useEffect(() => {
    if (focusAfterClear.current) document.getElementById("article-search")?.focus();
    focusAfterClear.current = false;
  }, [toolVersion]);
  const restore = useRef<{ scroll: number; entry: string } | null>(null);
  const reload = () => {
    setView({});
    refresh((v) => v + 1);
  };

  useEffect(() => {
    const mode = document.querySelector<HTMLMetaElement>('meta[name="pjt03-edition"]')?.content;
    setEdition(process.env.NEXT_PUBLIC_PJT03_OPERATIONS === "1" ? "operations" : mode === "owner" || mode === "daily" || mode === "rehearsal" ? mode : "draft");
    const restorePage = () => {
      const state = history.state;
      const previous = contexts.current.get(state?.scope);
      if (previous) {
        updateFilters(previous.filters);
        setSavedTab(previous.savedTab);
        resetTool((v) => v + 1);
      }
      const n = previous || state?.scope === scope.current ? state?.journalPage : 1;
      setPage(Number.isSafeInteger(n) && n > 0 ? n : 1);
      setView({});
      setLocation(route());
    };
    const hide = () => {
      document.documentElement.dataset.hidden = "true";
      setView({});
      setLocation(null);
    };
    const show = (event: PageTransitionEvent) => {
      delete document.documentElement.dataset.hidden;
      if (event.persisted) restorePage();
    };
    restorePage();
    history.scrollRestoration = "manual";
    addEventListener("popstate", restorePage);
    addEventListener("pagehide", hide);
    addEventListener("pageshow", show);
    return () => {
      removeEventListener("popstate", restorePage);
      removeEventListener("pagehide", hide);
      removeEventListener("pageshow", show);
    };
  }, []);

  useEffect(() => {
    if (!location) return;
    if (location.invalid || (location.sample && !sample)) {
      setView({ error: "この端末では記事一覧と判断問題を利用できます。" });
      return;
    }
    const controller = new AbortController();
    const signal = controller.signal;
    const load = async () => {
      try {
        if (sample) {
          const { sampleView } = await import("./sample-stories");
          if (!signal.aborted) setView(sampleView(filters, location.entry));
          return;
        }
        const value = unified && (!location.entry || location.entry.startsWith("product-"))
          ? await combined(filters, signal, needed, cache, location.entry)
          : location.entry
            ? { item: await detail(location.entry, signal, location.via) }
            : { data: await list(filters, signal, needed, cache) };
        if (!signal.aborted) setView(value);
      } catch (err) {
        if (!signal.aborted) setView({ error: message(err) });
      }
    };
    setView({});
    load();
    return () => controller.abort();
  }, [location, filters, revision, unified, needed, cache, sample]);

  useEffect(() => {
    if (view.item || view.feature) {
      window.scrollTo(0, 0);
      document.getElementById("article-title")?.focus({ preventScroll: true });
    } else if (view.data) {
      const pos = restore.current;
      if (pos) {
        window.scrollTo(0, pos.scroll);
        document.getElementById("link-" + pos.entry)?.focus({ preventScroll: true });
        restore.current = null;
      } else if (pageFocus.current) {
        document.getElementById("article-results")?.focus({ preventScroll: true });
        pageFocus.current = false;
      }
    }
  }, [view, page]);

  function toggleSample() {
    const context = ++scope.current;
    contexts.current.set(context, { filters, savedTab });
    history.replaceState({ journalPage: page, scope: context }, "", window.location.href);
    const target = ++scope.current;
    contexts.current.set(target, { filters: {}, savedTab: false });
    history.pushState({ journalPage: 1, scope: target }, "", readerPath(!sample));
    restore.current = null;
    pageFocus.current = true;
    setSavedTab(false);
    updateFilters({});
    resetTool(v => v + 1);
    setPage(1);
    setView({});
    setLocation(route());
    window.scrollTo(0, 0);
  }
  function changePage(next: number) {
    if (next === page) return;
    pageFocus.current = true;
    restore.current = null;
    const context = ++scope.current;
    contexts.current.set(context, { filters, savedTab });
    history.replaceState({ journalPage: page, scope: context }, "", listPath);
    history.pushState({ journalPage: next, scope: context }, "", listPath);
    if (!savedTab && neededFor(next) !== needed) setView({});
    setPage(next);
    window.scrollTo(0, 0);
  }
  function go(id?: string, target = page) {
    pageFocus.current = false;
    if (id) restore.current = { scroll: window.scrollY, entry: id };
    const context = ++scope.current;
    if (id) {
      contexts.current.set(context, { filters, savedTab });
      history.replaceState({ journalPage: page, scope: context }, "", listPath);
    }
    history.pushState({ journalPage: target, scope: context }, "", readerPath(sample, id));
    setView({});
    setLocation(route());
    window.scrollTo(0, 0);
  }
  function home(saved: boolean) {
    restore.current = null;
    scope.current++;
    setPage(1);
    setSavedTab(saved);
    go(undefined, 1);
  }
  function saveProps(key: string): Saved {
    return {
      active: stored.includes(key),
      onToggle: () =>
        setSavedIds((prev) => (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key])),
    };
  }
  const rows = view.data?.items.filter((c) => !savedTab || stored.includes(c.entry_id)) ?? [];
  const total = savedTab ? rows.length : view.data?.total ?? rows.length;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const current = Math.min(page, pages);
  const offset = (current - 1) * PAGE_SIZE;
  const visible = rows.slice(offset, offset + PAGE_SIZE);
  useEffect(() => {
    if (view.data && page !== current) {
      history.replaceState({ journalPage: current, scope: scope.current }, "", listPath);
      setPage(current);
    }
  }, [page, current, view.data, listPath]);
  const productCount = unified ? rows.filter(c => c.entry_id.startsWith("product-")).length : 0;
  const filtered = Boolean(filters.q || filters.lecture_no || filters.since || filters.through);
  const detailView = Boolean(location?.entry || location?.invalid);
  const clear = (focusSearch = false) => {
    focusAfterClear.current = focusSearch;
    setFilters({});
    resetTool((v) => v + 1);
  };
  useEffect(() => {
    const section = detailView ? "記事を読む" : savedTab ? "あとで読む" : "記事一覧";
    document.title = section + " | AIE Journal";
  }, [detailView, savedTab, view]);

  const editionLabel = sample ? (
    <div className="edition sample-edition">
      <strong>架空記事・ページ送りテスト</strong>
      <button type="button" className="text-link min-h-11" onClick={toggleSample}>実記事に戻る</button>
    </div>
  ) : (
    <div className="edition">
      {pilot ? "本人限定・実論文プレビュー" : early ? "本人限定・先行運転" : edition ? captions[edition] : "端末内"}
      <Help daily={daily} personal={pilot || early} />
    </div>
  );
  return (
    <>
      <header className="shell mast">
        <div className="bar">
          <span className="tagline">講義で読むAIニュース</span>
          <div className="mast-title">
            <button
              type="button"
              aria-label="AIE Journal のトップへ"
              onClick={() => {
                clear();
                home(false);
              }}
            >
              <span lang="en">AIE Journal</span>
            </button>
          </div>
          <Today />
        </div>
        <div className="toolbar">
          <nav aria-label="記事の表示">
            <button aria-current={!savedTab && !detailView ? "page" : undefined} onClick={() => home(false)}>
              記事一覧
            </button>
            <LectureIndex choose={(lecture_no) => {
              setFilters((prev) => ({ ...prev, lecture_no }));
              home(false);
            }} />
            <button aria-current={savedTab && !detailView ? "page" : undefined} onClick={() => home(true)}>
              <Bookmark size={17} />
              あとで読む{stored.length > 0 && <span>{stored.length}</span>}
            </button>
          </nav>
          {!detailView && <Tools daily={daily} filters={filters} onChange={setFilters} key={toolVersion} />}
        </div>
      </header>
      <main className={sample ? "shell sample-stories" : "shell"}>
        {detailView && editionLabel}
        {!detailView && (
          <>
            <h1 className="sr-only">{savedTab ? "あとで読む" : "記事一覧"}</h1>
            <div className="result-bar">
              <div role="status" id="article-results" tabIndex={-1} className="result-count">
                {view.data && (
                  <>
                    {unified && rows.length > 0 && !view.warning ? (
                      <span>製品ニュース {productCount}件・論文 {total - productCount}件</span>
                    ) : daily && !sample && <span>{unified && "論文 · "}{statusText[view.data.status]}</span>}
                    {!daily && rows.length > 0 && (
                      <time dateTime={rows[0].date}>{dateLabel(rows[0].date)} 作成</time>
                    )}
                    <strong>{pages > 1 ? `${offset + 1}–${offset + visible.length} / ${total} 件` : `${total} 件`}</strong>
                  </>
                )}
              </div>
              {editionLabel}
            </div>
            {filtered && (
              <div className="applied">
                {filters.lecture_no && (
                  <button
                    onClick={() => {
                      setFilters({ ...filters, lecture_no: undefined });
                      document.getElementById("lecture-filter")?.focus();
                    }}
                    title="講義の絞り込みを解除"
                  >
                    第{filters.lecture_no}回　{lectures[filters.lecture_no]}
                    <span className="sr-only">講義の絞り込みを解除</span>
                    <X size={15} />
                  </button>
                )}
                {(filters.since || filters.through) && (
                  <button
                    onClick={() => {
                      setFilters({ ...filters, since: "", through: "" });
                      document.getElementById("period-filter")?.focus();
                    }}
                    title="期間の絞り込みを解除"
                  >
                    {periodLabel(filters)}
                    <span className="sr-only">期間の絞り込みを解除</span>
                    <X size={15} />
                  </button>
                )}
                <button className="text-link" onClick={() => clear(true)}>条件をクリア</button>
              </div>
            )}
            {savedTab && <p className="saved-note">このタブで保存した記事です。再読み込みすると解除されます。</p>}
            {unified && rows.length > 0 && !view.warning && view.data && view.data.status !== "PUBLISHED" && (
              <p className="saved-note">論文 · {statusText[view.data.status]}</p>
            )}
            {view.warning && <p role="alert">{view.warning}<Button variant="ghost" onClick={reload}>再読み込み</Button></p>}
            <div className="stories">
              {visible.map((c) => (
                <article key={c.entry_id} className="story-card">
                  <div className="meta">
                    {unified && <span className="news-kind">{c.entry_id.startsWith("product-") ? "製品ニュース" : "論文"}</span>}
                    <Lecture card={c} />
                    {daily ? (
                      <time dateTime={c.date}>{dateLabel(c.date)} {unified ? "掲載" : "配信"}</time>
                    ) : (
                      <span className="source-name">arXiv</span>
                    )}
                  </div>
                  <div className="card-copy">
                    <h2>
                      <a
                        id={"link-" + c.entry_id}
                        href={readerPath(sample, c.entry_id)}
                        onClick={(e) => {
                          if (!e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey) {
                            e.preventDefault();
                            go(c.entry_id);
                          }
                        }}
                      >
                        {c.title}
                      </a>
                    </h2>
                    <p>{c.summary}</p>
                  </div>
                  <span className="read-link" aria-hidden>
                    記事を読む <ArrowRight size={24} />
                  </span>
                  <Save saved={saveProps(c.entry_id)} />
                </article>
              ))}
            </div>
            <Pager page={current} pages={pages} onPage={changePage} />
            {view.data && !view.warning && !rows.length && (
              <section className="empty">
                <SearchX />
                <h2>
                  {filtered
                    ? "条件に合う記事がありません"
                    : savedTab
                      ? "保存した記事はありません"
                      : daily
                        ? "掲載中の記事はありません"
                        : "表示できる原稿がありません"}
                </h2>
                {filtered ? (
                  <Button variant="outline" onClick={() => clear(true)}>
                    検索条件をクリア
                  </Button>
                ) : savedTab ? (
                  <Button variant="outline" onClick={() => home(false)}>
                    記事一覧へ
                  </Button>
                ) : daily || pilot ? (
                  <Button variant="outline" onClick={reload}>
                    再読み込み
                  </Button>
                ) : (
                  <p>原稿が更新された場合はサーバーを起動し直してください。</p>
                )}
              </section>
            )}
          </>
        )}
        {view.item && (
          <Article
            daily={daily}
            item={view.item}
            back={() => go()}
            saved={saveProps(view.item.article.entry_id)}
            reload={reload}
            unavailable={(error) => setView({ error })}
          />
        )}
        {view.feature && (
          <ProductDetail {...view.feature} back={() => go()} reload={reload}
            saved={saveProps("product-" + view.feature.item.id)} />
        )}
        {!view.feature && !view.item && !view.data && !view.error && (
          <div className="busy" role="status">
            記事を読み込んでいます…
          </div>
        )}
        {view.error && (
          <section className="empty" role="alert">
            <p>{view.error}</p>
            <Button onClick={location?.invalid ? () => home(false) : reload}>
              <RefreshCw size={17} />
              {location?.invalid ? "記事一覧へ" : "再読み込み"}
            </Button>
            {location?.entry && (
              <Button variant="ghost" onClick={() => go()}>
                記事一覧へ
              </Button>
            )}
          </section>
        )}
      </main>
      <footer className="shell">
        <span lang="en">AIE Journal</span>
        <span>AI Engineering 2026　/　PJT03</span>
        {actions && <div className="account-actions">
          {sampleActions && <Button variant="ghost" onClick={toggleSample}>
            {sample ? "テストを終了" : "100件で試す"}
          </Button>}
          {sample ? sampleActions : actions}
        </div>}
      </footer>
    </>
  );
}
