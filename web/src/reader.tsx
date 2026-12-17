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

import type { SampleDetail } from "./sample-stories";
import { dateLabel, detail, list, message, type Card, type Detail, type Filter, type ListCache, type PageData } from "./api";
import { mergeCards, productCard } from "./product-feed";
import { ProductDetail, type Feature } from "./products";
import { admin } from "./operations";
import { Article } from "./article";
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
const issueTime = new Intl.DateTimeFormat("ja-JP", {
  timeZone: "Asia/Tokyo", month: "numeric", day: "numeric",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

const shortTime = new Intl.DateTimeFormat("ja-JP", {
  timeZone: "Asia/Tokyo", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

function IssueStatus({ data, papers, today }: { data: PageData; papers: boolean; today: string }) {
  const at = data.updated_at;
  const valid = at && Number.isFinite(Date.parse(at));
  const compact = valid && data.status === "PUBLISHED" && japanDay.format(new Date(at)) === today;
  return (
    <span>
      {papers && "論文 · "}<span className={compact ? "sr-only" : undefined}>{statusText[data.status]}</span>
      {valid && (
        <time dateTime={at}>{compact ? shortTime.format(new Date(at)) : " · " + issueTime.format(new Date(at))} 更新</time>
      )}
    </span>
  );
}

const isSample = (id: string) => /^(?:product-)?sample-/.test(id);

type Location = { entry?: string; via?: string; invalid?: boolean };
type View = {
  data?: PageData; item?: Detail | SampleDetail;
  sampleCount?: number; error?: string; warning?: string;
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
  const samples = (await import("./sample-stories")).sampleCards(filters);
  const total = (page.total ?? page.items.length) + items.length - page.items.length + samples.length;
  // Do not fill unrequested pages of real articles with samples.
  if (!page.next_cursor) items.push(...samples);
  return { data: { ...page, items, total }, sampleCount: samples.length, warning: missing && (missing + "を取得できませんでした。") };
}

function NextStory({ current, today, early, open }: {
  current: Card; today: string; early: boolean; open: (id: string) => void;
}) {
  const marker = useRef<HTMLDivElement>(null);
  const [next, setNext] = useState<Card>();
  useEffect(() => {
    const node = marker.current;
    if (!node || !today) return;
    const controller = new AbortController();
    const signal = controller.signal;
    setNext(undefined);
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      observer.disconnect();
      // Re-read public cards at the end of the article. Never open an exercise for a suggestion.
      const papers = list({}, signal, API_SIZE, {});
      const products = early
        ? admin<{ items: Feature[] }>("products/read", undefined, signal).then(batch => batch.items)
        : Promise.resolve([]);
      Promise.all([papers, products]).then(([page, features]) => {
        if (signal.aborted) return;
        const others = mergeCards(page.items, features, {}).filter(c =>
          c.entry_id !== current.entry_id && !isSample(c.entry_id));
        setNext(others.find(c => c.primary === current.primary) ?? others.find(c => c.date === today));
      }).catch(() => { /* Recommendations are optional. Keep the article available. */ });
    }, { rootMargin: "200px" });
    observer.observe(node);
    return () => { observer.disconnect(); controller.abort(); };
  }, [current.entry_id, current.primary, today, early]);
  return (
    <div ref={marker}>
      {next && <a className="next-story" href={"/?entry=" + next.entry_id} onClick={e => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        e.preventDefault();
        open(next.entry_id);
      }}>
        <span>{next.primary === current.primary ? "同じ講義から、もう1本" : "今日のほかのニュース"}</span>
        <strong>{next.title}</strong>
        <ArrowRight size={20} aria-hidden />
      </a>}
    </div>
  );
}

function focusFilter(id: string) {
  const control = document.getElementById(id);
  if (control?.getClientRects().length) control.focus();
  else document.querySelector<HTMLButtonElement>(".filter-toggle")?.focus();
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
  return { entry: p.get("entry") ?? undefined, via: p.get("via") ?? undefined };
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
            ? "掲載された記事を配信日・講義回・キーワードで検索できます。"
            : "開発用に選んだ実際の論文から作成した、配信前の原稿です。記事の日付は原稿の作成日です。"}
        </p>
        <p>
          記事は回答せずに読めます。理解度チェックは任意です。判断と理由を選んで採点する形式と、問いと着眼点で振り返る形式があります。準備中の記事には表示されません。
        </p>
        <p>
          {personal ? "回答は採点のみに使い、保存・集計しません。" : editionNotice}「あとで読む」はこのタブでのみ有効で、再読み込みすると消えます。
        </p>
      </dialog>
    </>
  );
}

const japanDay = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Tokyo" });

function useToday() {
  const [date, setDate] = useState("");
  useEffect(() => {
    const update = () => setDate(japanDay.format(new Date()));
    update();
    const timer = window.setInterval(update, 60_000);
    return () => window.clearInterval(timer);
  }, []);
  return date;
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
  const toggle = useRef<HTMLButtonElement>(null);
  const [composing, setComposing] = useState(false);
  const [query, setQuery] = useState(filters.q || "");
  const [invalid, setInvalid] = useState(false);
  const [open, setOpen] = useState(false);
  const throughInput = useRef<HTMLInputElement>(null);
  const activeCount = Number(Boolean(filters.lecture_no)) + Number(Boolean(filters.since || filters.through));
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
      <button
        ref={toggle}
        type="button"
        className="filter-toggle"
        aria-expanded={open}
        aria-controls="filter-panel"
        data-active={activeCount > 0 ? "" : undefined}
        onClick={() => setOpen((v) => !v)}
        onKeyDown={(e) => {
          if (e.key === "Escape" && open && !e.defaultPrevented) setOpen(false);
        }}
      >
        絞り込み
        {activeCount > 0 && (
          <>
            <span className="filter-badge" aria-hidden="true">{activeCount}</span>
            <span className="sr-only">（{activeCount}件適用中）</span>
          </>
        )}
        <ChevronDown size={14} aria-hidden="true" />
      </button>
      <div
        id="filter-panel"
        className="filter-panel"
        data-open={open ? "" : undefined}
        onKeyDown={(e) => {
          if (e.key === "Escape" && open && !e.defaultPrevented) {
            setOpen(false);
            toggle.current?.focus();
          }
        }}
      >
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
      </div>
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
  pilot = false,
  early = false,
}: {
  actions?: React.ReactNode;
  pilot?: boolean;
  early?: boolean;
}) {
  const [edition, setEdition] = useState<Edition | null>(null);
  const daily = !pilot && (edition === "operations" || edition === "owner" || edition === "daily" || edition === "rehearsal");
  const today = useToday();
  const unified = early && !pilot;
  const [location, setLocation] = useState<Location | null>(null);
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
  const [stored, setStored] = useState<string[]>([]);
  const informed = useRef(false);
  const [saveNotice, setSaveNotice] = useState(false);
  useEffect(() => {
    if (!saveNotice) return;
    const timer = window.setTimeout(() => setSaveNotice(false), 5500);
    return () => window.clearTimeout(timer);
  }, [saveNotice]);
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
    if (location.invalid) {
      setView({ error: "この端末では記事一覧と判断問題を利用できます。" });
      return;
    }
    const controller = new AbortController();
    const signal = controller.signal;
    const load = async () => {
      try {
        if (location.entry && isSample(location.entry)) {
          const item = unified ? (await import("./sample-stories")).sampleDetail(location.entry) : undefined;
          if (!signal.aborted) setView(item ? { item } : { error: "現在この記事は閲覧できません。" });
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
  }, [location, filters, revision, unified, needed, cache]);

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

  function changePage(next: number) {
    if (next === page) return;
    pageFocus.current = true;
    restore.current = null;
    const context = ++scope.current;
    contexts.current.set(context, { filters, savedTab });
    history.replaceState({ journalPage: page, scope: context }, "", "/");
    history.pushState({ journalPage: next, scope: context }, "", "/");
    if (!savedTab && neededFor(next) !== needed) setView({});
    setPage(next);
    window.scrollTo(0, 0);
  }
  function go(id?: string, target = page) {
    pageFocus.current = false;
    setSaveNotice(false);
    if (id && !location?.entry) restore.current = { scroll: window.scrollY, entry: id };
    const context = ++scope.current;
    if (id) {
      contexts.current.set(context, { filters, savedTab });
      history.replaceState({ journalPage: page, scope: context }, "", location?.entry ? window.location.href : "/");
    }
    history.pushState({ journalPage: target, scope: context }, "", id ? "/?entry=" + encodeURIComponent(id) : "/");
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
      onToggle: () => {
        if (!informed.current && !stored.includes(key)) {
          informed.current = true;
          setSaveNotice(true);
        } else {
          setSaveNotice(false);
        }
        setStored((prev) => (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]));
      },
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
      history.replaceState({ journalPage: current, scope: scope.current }, "", "/");
      setPage(current);
    }
  }, [page, current, view.data]);
  const sampleCount = savedTab ? rows.filter(c => isSample(c.entry_id)).length : view.sampleCount ?? 0;
  const fresh = view.data?.issue_day === today && !unified
    ? view.data.today_count
    : rows.filter(c => !isSample(c.entry_id) && c.date === today).length;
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

  const card = view.item?.article ?? (view.feature && productCard(view.feature.item));
  const next = daily && card && !isSample(card.entry_id) && (
    <NextStory key={card.entry_id} current={card} today={today} early={unified}
      open={id => go(id)} />
  );
  const editionLabel = (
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
          {today && <time dateTime={today}>{dateLabel(today)}</time>}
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
      <main className="shell">
        <div className="save-notice" role="status">
          {saveNotice && "このタブに保存しました。再読み込みで消えます。"}
        </div>
        {detailView && editionLabel}
        {!detailView && (
          <>
            <h1 className="sr-only">{savedTab ? "あとで読む" : "記事一覧"}</h1>
            <div className="result-bar">
              <div role="status" id="article-results" tabIndex={-1} className="result-count">
                {view.data && (
                  <>
                    {sampleCount > 0 ? (
                      <span className="sample-totals">実記事 {total - sampleCount}件・ダミー {sampleCount}件</span>
                    ) : null}
                    {daily && !savedTab && !filtered && !view.warning && today && fresh !== undefined &&
                      (fresh > 0 || view.data.status === "PUBLISHED") && <span className="fresh">今日の新着 {fresh}件</span>}
                    {daily && !savedTab && <IssueStatus data={view.data} papers={unified} today={today} />}
                    {!daily && rows.length > 0 && (
                      <time dateTime={rows[0].date}>{dateLabel(rows[0].date)} 作成</time>
                    )}
                    <strong>{pages > 1 ? `${offset + 1}–${offset + visible.length} / ${total} 件` : `全${total} 件`}</strong>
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
                      focusFilter("lecture-filter");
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
                      focusFilter("period-filter");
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
            {view.warning && <p role="alert">{view.warning}<Button variant="ghost" onClick={reload}>再読み込み</Button></p>}
            <div className="stories">
              {visible.map((c) => (
                <article key={c.entry_id} className="story-card">
                  <div className="meta">
                    {daily && <span className="news-kind">
                      {isSample(c.entry_id) && <span className="sample-badge">ダミー</span>}
                      {c.news_kind === "product" || c.entry_id.startsWith("product-") ? "製品ニュース" : "論文"}
                    </span>}
                    <Lecture card={c} />
                    {daily ? (
                      <time dateTime={c.date}>{dateLabel(c.date)} {isSample(c.entry_id) ? "想定" : "掲載"}</time>
                    ) : (
                      <span className="source-name">arXiv</span>
                    )}
                  </div>
                  <div className="card-copy">
                    <h2>
                      <a
                        id={"link-" + c.entry_id}
                        href={"/?entry=" + c.entry_id}
                        aria-label={isSample(c.entry_id) ? "ダミー記事 " + c.title : undefined}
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
            item={view.item} next={next}
            back={() => go()}
            saved={saveProps(view.item.article.entry_id)}
            reload={reload}
            unavailable={(error) => setView({ error })}
          />
        )}
        {view.feature && (
          <ProductDetail {...view.feature} next={next} back={() => go()} reload={reload}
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
        {actions && <div className="account-actions">{actions}</div>}
      </footer>
    </>
  );
}
