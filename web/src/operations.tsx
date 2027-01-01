"use client";

import { ReviewList } from "./review-list";
import { sixKeys } from "./article-format";
import { reviewRows, type FeatureBatch } from "./review-queue";
import { Explanation, FeatureReview } from "./review-panel";
import { DailyReview } from "./daily-review";
import {
  CORRECTION_POLL_MS,
  badRequestErrorMessage,
  conflictErrorMessage,
  parseCorrectionErrorBody,
  shouldPollCorrection,
} from "./correction-model";
import { repairLabel, type CorrectionSendResult, type Draft, type ReviewRecord, type Send, type SendCorrection } from "./review-model";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { reviewNow, reviewTimeLeft, type ReviewClock } from "./owner-review";
import { Discovery, names as routeNames, type DiscoveryReport } from "./discovery";
import { CostTable, type ApiCosts } from "./api-costs";
import { Performance, Quality, ReaderUsage, statusLabel } from "./insights";
import { resolveReferenceNowMs } from "./insights-eval";
import { parseSettingsSnapshot, formatSettingsUntilJst, isValidJstDateTime } from "./settings-snapshot";
import type { AdminDesk } from "./insights-model";
import {
  RefreshCw, ChevronDown, Files as FilesIcon, ChartNoAxesCombined,
  ClipboardCheck, Rss, BookOpenCheck, Settings2,
} from "lucide-react";
import { reportConflict } from "./manual-run";
import { ownerHeaders } from "./owner";
import { Button } from "./ui/button";
import styles from "./operations.module.css";
import dialogStyles from "./discovery.module.css";
import { ExclusionCheck, type Inspection } from "./inspection";

type Control = {
  enabled: boolean;
  revision: number;
  source: string;
  until: string;
  limit_micro_usd: number;
  live: boolean;
};
type Source = { id: string; name: string; url: string; enabled: boolean; revision: number };

function paperHistoryLabel(count: number, total = count) {
  const size = total > count ? `最新${count}件 / 全${total}件` : `${count}件`;
  return `論文の除外・保留（${size}）`;
}

function ReviewLog({ label, rows }: { label: string; rows: ReviewRecord[] }) {
  return (
    <details>
      <summary>{label}</summary>
      {rows.map((r, i) => (
        <p key={i}>
          {r.day}　{r.title}　{r.state}
          {r.auto_repair && "　初稿で" + repairLabel(r.auto_repair) + "を検出"}
          {r.check_origin === "judge" && "　照合AIの判定"}
          {r.check_origin === "validation" && "　プログラムの検査"}
          　{r.premise_summary ?? (r.reason === "PREMISE_REQUIRED" ? "考察の前提に関する保留（詳細記録なし）" : r.reason)}
        </p>
      ))}
    </details>
  );
}

type LocalDeskFields = {
  snapshot: number;
  reviewStart?: ReviewClock;
  articles: Draft[];
  discovery_enabled?: boolean;
  review_count?: number;
  inspection?: Inspection;
  control: Control | null;
  sources: Source[];
  reviews: ReviewRecord[];
  product_holds?: ReviewRecord[];
};

type Desk = Omit<AdminDesk, keyof LocalDeskFields> & LocalDeskFields;

const clock = () => ({ wall: Date.now(), monotonic: performance.now() });

function currentReviewTime(desk: Desk) {
  return desk.reviewStart ? reviewNow(desk.server_now, desk.reviewStart, clock()) : NaN;
}

function removeExpired(desk: Desk, now: number) {
  const articles = desk.articles.filter(item => reviewTimeLeft(item, now) > 0);
  return articles.length === desk.articles.length ? desk : { ...desk, articles };
}

// Only a background poll may reuse the warning list checked in the open review.
function polledDesk(current: Desk | undefined, latest: Desk): Desk {
  if (!current) return latest;
  const prior = new Map(current.articles.filter(row => row?.warnings).map(row => [row.id, row]));
  if (!prior.size) return latest;
  const articles = latest.articles.map(row => {
    const old = row?.warnings && prior.get(row.id);
    if (!old || old.version !== row.version || !sixKeys.every(field => old[field] === row[field]) ||
        JSON.stringify(old.warnings) !== JSON.stringify(row.warnings)) return row;
    return { ...row, warnings: old.warnings };
  });
  return { ...latest, articles };
}

// Paused deliveries can still have reader totals without a daily report.
const hasPerformance = (desk?: Desk) =>
  !!desk && (!!desk.manual_day || !!desk.insights || !!desk.interests || desk.metrics.views > 0 || desk.metrics.answers > 0);

const dollars = (n: number) => "$" + (n / 1_000_000).toFixed(6);

async function admin<T>(path: string, body?: object): Promise<T> {
  const headers = ownerHeaders();
  const r = await fetch("/api/admin/" + path, {
    method: body ? "POST" : "GET",
    headers: { ...headers, ...(body && { "Content-Type": "application/json" }) },
    cache: "no-store",
    credentials: "omit",
    redirect: "error",
    signal: AbortSignal.timeout(30000),
    body: body ? JSON.stringify(body) : undefined,
  });
  if (r.status === 409) reportConflict(headers, 409, (await r.json().catch(() => null))?.code);
  if (!r.ok) throw r.status;
  return r.json();
}

async function adminCorrection(path: "release/proposals" | "release/revisions", body: object): Promise<
  | { ok: true; status: 200 | 202; outcome: "queued" | "unchanged"; phase?: "PROPOSING" | "RECHECK"; version?: number }
  | { ok: false; status: number; code?: string; retry_at?: string | null; retrySameKey?: boolean }
> {
  const headers = ownerHeaders();
  let r: Response;
  try {
    r = await fetch("/api/admin/" + path, {
      method: "POST",
      headers: { ...headers, "Content-Type": "application/json" },
      cache: "no-store",
      credentials: "omit",
      redirect: "error",
      signal: AbortSignal.timeout(30000),
      body: JSON.stringify(body),
    });
  } catch {
    return { ok: false, status: 0, retrySameKey: true };
  }
  const parsed = await r.json().catch(() => null);
  if (r.status === 200 || r.status === 202) {
    const obj = parsed && typeof parsed === "object" ? parsed as Record<string, unknown> : {};
    const outcome = obj.outcome === "unchanged" ? "unchanged" : "queued";
    const phase = obj.phase === "PROPOSING" || obj.phase === "RECHECK" ? obj.phase : undefined;
    const version = typeof obj.version === "number" ? obj.version : undefined;
    return { ok: true, status: r.status, outcome, phase, version };
  }
  const { code, retry_at } = parseCorrectionErrorBody(parsed);
  reportConflict(headers, r.status, code);
  return { ok: false, status: r.status, code, retry_at, retrySameKey: r.status >= 500 };
}

const loadDiscovery = () => admin<DiscoveryReport>("discovery");

function Files({ path, send }: { path: "setup" | "trial" | "resolve"; send: Send }) {
  const [error, setError] = useState(false);
  const names =
    path === "resolve"
      ? { receipt: "照合記録" }
      : path === "setup"
        ? { permit: "利用許可", prior: "前回の取得状態", exclusions: "除外記録" }
        : { config: "試読設定" };
  return (
    <form
      autoComplete="off"
      onSubmit={async (e) => {
        e.preventDefault();
        const data = new FormData(e.currentTarget);
        const payload: Record<string, unknown> = {};
        setError(false);
        try {
          for (const k of Object.keys(names)) {
            const file = data.get(k);
            if (!(file instanceof File) || !file.size || file.size > 3_000_000) throw Error();
            payload[k] = JSON.parse(await file.text());
          }
          if (path === "trial") {
            if (data.get("course_only") !== "on") throw Error();
            const config = payload.config;
            if (!config || typeof config !== "object" || Array.isArray(config)) throw Error();
            payload.config = { ...config, course_only: true };
          }
          const limit = { setup: 3_000_000, trial: 300_000, resolve: 24_000 }[path];
          if (new TextEncoder().encode(JSON.stringify(payload)).length > limit) throw Error();
        } catch {
          setError(true);
          return;
        }
        await send(path, payload, "選択したJSONをAWSに登録しますか？");
      }}
    >
      <Explanation>非公開のJSONを選びます。認証情報やAPIキーを含めないでください。</Explanation>
      {path === "trial" && (
        <label>
          <input type="checkbox" name="course_only" required />
          参加者全員がAIE2026の受講生であることを確認し、氏名やメールアドレスを登録しない試読専用アカウントを用意しました。
        </label>
      )}
      {Object.entries(names).map(([k, v]) => (
        <label key={k}>
          {v}
          <input type="file" name={k} accept=".json" required />
        </label>
      ))}
      {error && <p role="alert">JSONの形式と容量を確認してください。</p>}
      <Button>登録する</Button>
    </form>
  );
}

function SourceEditor({ source, send }: { source?: Source; send: Send }) {
  return (
    <details>
      <summary>{source ? (source.enabled ? "有効　" : "停止　") + source.name : "情報源を追加"}</summary>
      <form
        autoComplete="off"
        onSubmit={(e) => {
          e.preventDefault();
          const data = new FormData(e.currentTarget);
          void send(
            "source",
            {
              id: source?.id ?? "",
              revision: source?.revision ?? 0,
              name: data.get("name"),
              url: data.get("url"),
              enabled: data.has("enabled"),
            },
            "情報源の台帳を更新しますか？",
          );
        }}
      >
        <label>
          表示名
          <input name="name" required maxLength={60} defaultValue={source?.name} />
        </label>
        <label>
          RSSのURL
          <input type="url" name="url" required pattern="https://.+" defaultValue={source?.url} />
        </label>
        <label>
          <input type="checkbox" name="enabled" defaultChecked={source?.enabled} />
          台帳で有効にする
        </label>
        <Button>保存</Button>
      </form>
    </details>
  );
}

function ReviewQueue({ desk, batch, send, sendCorrection, pollStopped, sharedDaily, onRefresh, daily, sourceDisplayNames }: {
  desk?: Desk;
  batch?: FeatureBatch | null;
  send: Send;
  sendCorrection?: SendCorrection;
  pollStopped?: boolean;
  sharedDaily?: boolean;
  onRefresh?: () => void;
  daily: boolean;
  sourceDisplayNames?: ReadonlyMap<string, string>;
}) {
  const rows = reviewRows(desk?.articles ?? [], batch);
  const partial = !desk || batch === null;
  return (
    <section aria-label="原稿の確認" className={styles.queue}>
      <h2>原稿管理{partial && <small className={styles.count}>一部のみ</small>}</h2>
      {!desk && <p role="alert">日次原稿を取得できませんでした。「更新」で再確認してください。</p>}
      {batch === null && <p role="alert">ニュース特集を取得できませんでした。「更新」で再確認してください。</p>}
      <ReviewList rows={rows} send={send} partial={partial}>
        {(row, submit) => row.kind === "feature"
          ? <FeatureReview row={row} send={submit} />
          : <DailyReview duplicateId={row.duplicateId} sharedDaily={sharedDaily ?? desk?.shared_daily === true} item={row.item} send={submit} sendCorrection={sendCorrection} pollStopped={pollStopped} onRefresh={onRefresh} daily={daily} sourceDisplayNames={sourceDisplayNames} />}
      </ReviewList>
    </section>
  );
}

const tabs = ["原稿", "運転実績", "AI評価", "情報源", "試読", "設定"] as const;
type Section = (typeof tabs)[number];

type PendingConfirmation = {
  message: string;
  target?: Draft;
  start: ReviewClock;
  section: Section;
  epoch: number;
  resolve: (accepted: boolean) => void;
};

const sectionIcons = {
  "原稿": FilesIcon, "運転実績": ChartNoAxesCombined, "AI評価": ClipboardCheck,
  "情報源": Rss, "試読": BookOpenCheck, "設定": Settings2,
};

export function Operations({ run, privateFeatures, sharedDaily, pilot, actions }: {
  run?: string; privateFeatures: boolean; sharedDaily: boolean; pilot: boolean; actions: ReactNode;
}) {
  const archive = privateFeatures && pilot;
  const withFeatures = privateFeatures && !pilot && !sharedDaily;
  const [stale, setStale] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [batch, setBatch] = useState<FeatureBatch | null>();
  const endpoint = archive ? "pilot/desk" : "desk";
  const loadDesk = async (): Promise<Desk> => {
    const started = clock();
    const snapshot = started.wall;
    const data = await admin<Omit<Desk, "snapshot">>(endpoint);
    // Do not mix a previous session's review controls with a different desk.
    if ((data.shared_daily === true) !== sharedDaily) throw 403;
    if (pilot || data.preview || (!sharedDaily && data.manual_day) ||
        data.interests?.scope !== (sharedDaily ? "manual" : "daily")) {
      delete data.interests;
    }
    if (!sharedDaily) {
      const ref = resolveReferenceNowMs(data, snapshot);
      return removeExpired({ ...data, snapshot: ref ?? snapshot, reviewStart: undefined }, NaN);
    }
    const virtual = Date.parse(data.manual_now ?? "");
    if (!data.manual_day || !Number.isFinite(virtual)) throw 403;
    const latest = { ...data, snapshot: virtual, reviewStart: started };
    return removeExpired(latest, currentReviewTime(latest));
  };
  const [section, setSection] = useState<Section>("原稿");
  const [reportDay, setReportDay] = useState<{day: string; jump?: boolean}>({day: ""});
  const [desk, setDesk] = useState<Desk>();
  const timedReview = !!desk?.reviewStart && desk.articles.some(a => a && Object.hasOwn(a, "owner_review_until"));
  // Remain active during refreshes, failures, and while another section is open.
  useLayoutEffect(() => {
    if (!desk || !timedReview) return;
    let timer: number | undefined;
    const check = () => {
      window.clearTimeout(timer);
      const now = currentReviewTime(desk);
      const remaining = removeExpired(desk, now);
      if (remaining !== desk) {
        setDesk(current => current === desk ? remaining : current);
        return;
      }
      const next = desk.articles.reduce((ms, item) => Math.min(ms, reviewTimeLeft(item, now)), Infinity);
      // Sleep can pause timers without a focus or visibility event on resume.
      timer = window.setTimeout(recheck, Math.min(next, 1000));
    };
    const recheck = () => flushSync(check);
    check();
    document.addEventListener("visibilitychange", recheck);
    window.addEventListener("pageshow", recheck);
    window.addEventListener("focus", recheck);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", recheck);
      window.removeEventListener("pageshow", recheck);
      window.removeEventListener("focus", recheck);
    };
  }, [desk, timedReview]);
  const [costs, setCosts] = useState<ApiCosts>();
  const costPanel = useRef<HTMLDivElement>(null);
  const revealCosts = useRef(false);
  useEffect(() => {
    if (costs && revealCosts.current) {
      revealCosts.current = false;
      costPanel.current?.scrollIntoView({ block: "nearest" });
    }
  }, [costs]);
  const [notice, setNotice] = useState("");
  const [results, setResults] = useState<{ version: string; closed: boolean }>();
  const [report, setReport] = useState("");
  const [busy, setBusy] = useState(false);
  const [pollStopped, setPollStopped] = useState(false);
  const deskEpoch = useRef(0);
  const locked = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const [pending, setPending] = useState<PendingConfirmation>();

  // A native confirmation suspends the expiry timer. Keep the exact revision
  // being confirmed, not the whole list: unrelated rows may expire meanwhile.
  function ask(message: string, payload?: object): Promise<boolean> {
    if (!desk?.reviewStart || locked.current || stale || pending) return Promise.resolve(false);
    const start = desk.reviewStart;
    let target: Draft | undefined;
    if (payload) {
      if (!("id" in payload) || !("version" in payload)) return Promise.resolve(false);
      target = desk.articles.find(a => a?.id === payload.id && a.version === payload.version);
      if (!target || reviewTimeLeft(target, currentReviewTime(desk)) <= 0) return Promise.resolve(false);
    }
    return new Promise(resolve => {
      setPending({ message, target, start, section, epoch: deskEpoch.current, resolve });
    });
  }

  const active = pending && !busy && !stale && pending.section === section &&
    desk?.reviewStart === pending.start && (!pending.target || desk.articles.includes(pending.target));
  useLayoutEffect(() => {
    if (!pending) return;
    const node = dialog.current;
    if (!active || !node) {
      pending.resolve(false);
      setPending(undefined);
      return;
    }
    node.showModal();
    return () => {
      node.close();
      pending.resolve(false);
    };
  }, [pending, active]);

  function answer(accepted: boolean) {
    if (!pending) return;
    pending.resolve(accepted && !!active && !locked.current && pending.epoch === deskEpoch.current);
    setPending(undefined);
  }

  async function perform(task: () => Promise<string>) {
    if (locked.current) return;
    locked.current = true;
    setBusy(true);
    setNotice("");
    try {
      setNotice(await task());
    } catch (e) {
      if (e === 401 || e === 403) {
        setDesk(undefined);
        setBatch(undefined);
        setCosts(undefined);
      }
      setNotice(
        e === 409
          ? "状態が変わりました。最新の情報に更新してから操作してください。"
          : e === 400
            ? "入力内容を確認してください。"
            : e === 401 || e === 403
              ? "操作権限を確認できません。ログインし直してください。"
              : "処理結果を確認できません。再送せず、最新の情報に更新してください。",
      );
    } finally {
      locked.current = false;
      setBusy(false);
    }
  }

  const refresh = () =>
    perform(async () => {
      deskEpoch.current += 1;
      setResults(undefined);
      setReport("");
      setCosts(undefined);
      const [daily, features] = await Promise.allSettled([
        loadDesk(),
        withFeatures ? admin<FeatureBatch>("products/desk") : undefined,
      ]);
      for (const result of [daily, features]) {
        if (result.status === "rejected" && [401, 403].includes(result.reason)) throw result.reason;
      }
      if (sharedDaily && daily.status === "rejected" && daily.reason === 409) {
        // The gate checks for a pause or a switch. Keep unsaved edits for the same run.
        if (run) throw 409;
        setDesk(undefined);
        setBatch(undefined);
        setCosts(undefined);
        setSection("原稿");
        throw 409;
      }
      const latest = daily.status === "fulfilled" ? daily.value : undefined;
      const special = features.status === "fulfilled" ? features.value : null;
      if (stale && (!latest || special === null)) {
        if (sharedDaily && !latest) {
          setDesk(current => current && { ...current, settings_snapshot: undefined });
        }
        return "再取得できませんでした。原稿を更新するまで操作を停止しています。";
      }
      setStale(false);
      setPollStopped(false);
      setDesk(latest);
      setBatch(special);
      if (!latest || (section === "運転実績" && !hasPerformance(latest)) ||
          (section === "AI評価" && !latest.insights)) setSection("原稿");
      if (!latest && !special) return "原稿を取得できませんでした。「更新」で再確認してください。";
      return "";
    });

  const dispatchSend = async (
    path: string,
    payload: object,
    confirmText: string,
    onSaved?: () => void,
    confirmedInDialog = false,
  ) => {
    if (sharedDaily && !["decision", "edit", "inspection"].includes(path)) return;
    const skipNativeConfirm = confirmedInDialog && path === "discovery/primary";
    if (stale && skipNativeConfirm) {
      setNotice("表示が最新ではありません。「更新」で最新の情報を取得してから登録してください。");
      return;
    }
    if (locked.current || stale || pending) return;
    if (!skipNativeConfirm) {
      const confirmed = timedReview
        ? await ask(confirmText, path === "inspection" ? undefined : payload)
        : window.confirm(confirmText);
      if (!confirmed || locked.current) return;
    }
    // Check again after the dialog resolves, even if the timer hasn't fired yet.
    if (timedReview && path !== "inspection" && "id" in payload && "version" in payload) {
      const item = desk.articles.find(a => a?.id === payload.id && a.version === payload.version);
      if (!item || reviewTimeLeft(item, currentReviewTime(desk)) <= 0) {
        setDesk(current => current && removeExpired(current, currentReviewTime(current)));
        return;
      }
    }
    deskEpoch.current += 1;
    let advanced = false;
    await perform(async () => {
      const feature = path === "products/decision";
      let saved = false;
      try {
        const r = await admin<{ ok: boolean }>(path, payload);
        if (!r.ok) throw Error();
        saved = true;
        if (feature) {
          setBatch(await admin<FeatureBatch>("products/desk"));
          const updated = await loadDesk().catch(error => {
            if (error === 401 || error === 403) throw error;
            return undefined;
          });
          if (!updated) return "判断を保存しました。掲載件数を再取得できなかったため、「更新」で確認してください。";
          setDesk(updated);
        } else {
          setResults(undefined);
          setReport("");
          setCosts(undefined);
          setDesk(await loadDesk());
        }
        if (onSaved) {
          advanced = true;
          onSaved();
        }
        return "更新しました。";
      } catch (error) {
        if (saved && (error === 401 || error === 403)) {
          setBatch(undefined);
          setDesk(undefined);
          return "保存しました。最新の情報を確認するにはログインし直してください。";
        }
        // Do not remount unrelated edits after a confirmed save followed by a failed read.
        // Remove the affected row and block writes until the next successful refresh.
        if (saved && (feature || path === "decision") && "id" in payload) {
          if (feature) setBatch(null);
          else setDesk(d => d && {
            ...d,
            ...(sharedDaily ? { settings_snapshot: undefined } : {}),
            articles: d.articles.filter(a => a?.id !== payload.id).map(a =>
              a?.reserve_suggestion ? { ...a, reserve_suggestion: false } : a),
          });
          setStale(true);
          return "保存しましたが、表示は更新前です。「更新」で最新の原稿を取得してください。";
        }
        if (feature) setBatch(null);
        if (saved) {
          setDesk(undefined);
          return "保存しましたが、再取得できませんでした。「更新」で確認してください。";
        }
        throw error;
      }
    });
    if (!advanced) window.scrollTo(0, 0);
  };

  const send: Send = (path, payload, confirmText, onSaved) =>
    dispatchSend(path, payload, confirmText, onSaved, false);

  const sendCorrection: SendCorrection = async (path, payload, confirmText) => {
    if (locked.current || stale || pending) return { cancelled: true };
    const confirmed = timedReview ? await ask(confirmText, payload) : window.confirm(confirmText);
    if (!confirmed || locked.current) return { cancelled: true };
    deskEpoch.current += 1;
    let outcome: CorrectionSendResult = { cancelled: true };
    locked.current = true;
    setBusy(true);
    setNotice("");
    try {
      const res = await adminCorrection(path, payload);
      if (res.ok) {
        setPollStopped(false);
        setResults(undefined);
        setReport("");
        setCosts(undefined);
        try {
          setDesk(await loadDesk());
          setNotice(
            res.status === 200 && res.outcome === "unchanged"
              ? "全案見送り・追加指示なしのため、原稿は変更されていません。"
              : res.phase === "PROPOSING" || path === "release/proposals"
                ? "AI修正案の作成を受け付けました。"
                : "AI改稿・再照合を受け付けました。",
          );
        } catch (readError) {
          if (readError === 401 || readError === 403) {
            setDesk(undefined);
            setBatch(undefined);
            setNotice("受付しました。最新の情報を確認するにはログインし直してください。");
          } else {
            setStale(true);
            setPollStopped(true);
            setNotice("受付しましたが、再取得できませんでした。「更新」するまで操作を停止しています。");
          }
        }
        outcome = res;
      } else {
        if (res.status === 401 || res.status === 403) {
          setDesk(undefined);
          setBatch(undefined);
          setPollStopped(true);
          setNotice("操作権限を確認できません。ログインし直してください。");
        } else if (res.status === 409) {
          setPollStopped(true);
          setNotice(conflictErrorMessage(res.code, res.retry_at));
        } else if (res.status === 400) {
          setNotice(badRequestErrorMessage(res.code));
        } else {
          setNotice("処理結果を確認できません。同じ内容で再試行するか、「更新」で最新状態を確認してください。");
        }
        outcome = res;
      }
    } finally {
      locked.current = false;
      setBusy(false);
    }
    return outcome;
  };

  useEffect(() => {
    document.title = "運営画面 | AIE Journal";
    heading.current?.focus({ preventScroll: true });
    void refresh();
  }, []);

  // Poll GET /api/admin/desk at >= 30s only while normal mode has an active AI correction.
  const isSharedDaily = sharedDaily || desk?.shared_daily === true;
  const pollingActive =
    !isSharedDaily &&
    !archive &&
    section === "原稿" &&
    !stale &&
    !pollStopped &&
    shouldPollCorrection(desk?.articles, isSharedDaily);

  useEffect(() => {
    if (!pollingActive) return;
    let disposed = false;
    let inFlight = false;
    let timer: number | undefined;
    const schedule = () => {
      window.clearTimeout(timer);
      timer = undefined;
      if (disposed || inFlight || document.visibilityState !== "visible") return;
      timer = window.setTimeout(async () => {
        timer = undefined;
        if (disposed || inFlight || document.visibilityState !== "visible") return;
        if (!locked.current) {
          inFlight = true;
          const epoch = deskEpoch.current;
          try {
            const latest = await loadDesk();
            if (!disposed && epoch === deskEpoch.current) setDesk(current => polledDesk(current, latest));
          } catch (error) {
            if (disposed) return;
            if (epoch === deskEpoch.current) {
              if (error === 401 || error === 403) {
                setDesk(undefined);
                setBatch(undefined);
                setPollStopped(true);
                setNotice("操作権限を確認できません。ログインし直してください。");
                return;
              }
              if (error === 409) {
                setPollStopped(true);
                setNotice(conflictErrorMessage("CHECK_REQUIRED"));
                return;
              }
            }
          } finally {
            inFlight = false;
          }
        }
        schedule();
      }, CORRECTION_POLL_MS);
    };
    const onVisibility = () => {
      window.clearTimeout(timer);
      timer = undefined;
      if (document.visibilityState === "visible") schedule();
    };
    schedule();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      disposed = true;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [pollingActive]);

  const control = desk?.manual_day ? null : desk?.control;
  const sourceDisplayNames = useMemo(() => {
    const map = new Map<string, string>(routeNames);
    map.set("web_search.ja", "Web検索（日本語）");
    map.set("web_search.en", "Web検索（英語）");
    for (const day of desk?.insights?.days ?? []) {
      for (const src of day.source_outcomes ?? []) {
        map.set(src.source_id, src.display_name);
      }
    }
    return map;
  }, [desk?.insights?.days]);
  // The newest edition can be tomorrow. Match the server's JST monitoring day.
  const monitor = desk?.metrics.last_monitor;
  const target = monitor === "CHECK_REQUIRED" && desk?.insights?.days.find(
    row => row.day === desk.metrics.monitor_day && row.monitor === monitor
  );
  const monitorStatus = desk?.manual_day && !desk.insights ? "未実行" : target ? (
    <button type="button" className={styles.monitorLink}
      aria-label={`日次処理 一部失敗　${target.day} 配信分の運転実績を見る`}
      onClick={() => {
        setReportDay({day: target.day, jump: true});
        setSection("運転実績");
      }}>
      {statusLabel(monitor)}
    </button>
  ) : monitor === "本日未確認" ? "未確認" : statusLabel(monitor);
  const limited = privateFeatures || desk?.early;
  const sections = tabs.filter((t) => {
    if (t === "原稿") return true;
    if (t === "運転実績") return hasPerformance(desk);
    if (t === "AI評価") return !!desk?.insights;
    if (t === "情報源") return !limited || (desk?.discovery_enabled && !archive && !desk.preview);
    if (t === "試読") return !sharedDaily && !limited;
    return !limited || !archive;
  });
  return (
    <main className={"shell " + styles.page}>
      {active && (
        <dialog ref={dialog} className={dialogStyles.confirmDialog} aria-labelledby="action-title"
          aria-describedby="action-message" onCancel={e => { e.preventDefault(); answer(false); }}>
          <h2 id="action-title">操作の確認</h2>
          <div className={dialogStyles.confirmBody}>
            <p id="action-message" className="whitespace-pre-wrap">{pending.message}</p>
          </div>
          <div className={dialogStyles.confirmActions}>
            <Button type="button" variant="outline" onClick={() => answer(false)}>キャンセル</Button>
            <Button type="button" onClick={() => answer(true)}>確定</Button>
          </div>
        </dialog>
      )}
      <div className={styles.mast}>
        <div className={styles.heading}>
          <h1 ref={heading} tabIndex={-1}>
            <span lang="en">AIE Journal</span> 運営
          </h1>
          <Button variant="ghost" disabled={busy} onClick={refresh}>
            <RefreshCw size={16} />
            更新
          </Button>
        </div>
        <div className={styles.actions}>{actions}</div>
      </div>
      <div role="status" aria-live="polite">
        {busy ? "確認しています…" : notice}
      </div>
      {!desk && batch && !busy && (
        <fieldset disabled={busy || stale}>
          <ReviewQueue batch={batch} send={send} daily={false} />
        </fieldset>
      )}
      {desk && (
        <fieldset disabled={busy || stale}>
          <legend className="sr-only">記事と配信の管理</legend>
          {desk.manual_day && <p className={styles.note}>
            手動運転　仮想日 {desk.manual_day}{sharedDaily && " " + new Date(desk.snapshot).toLocaleTimeString("ja-JP", {
              timeZone: "Asia/Tokyo", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
            })}（日本時間）
            {sharedDaily && "　日付は自動で進みません。原稿の再照合や掲載は手動で処理を実行したときに行われます。"}
          </p>}
          <div className={styles.workspace}>
            <div className={styles.compact} data-expanded={expanded}>
              <span>公開 {desk.metrics.published}件</span>
              <span data-warning={monitor === "CHECK_REQUIRED"}>本日の監視 {monitorStatus}</span>
              <button type="button" aria-expanded={expanded} aria-controls="metrics"
                onClick={() => setExpanded(!expanded)}>
                集計・費用 <ChevronDown size={15} aria-hidden />
              </button>
            </div>
            <div id="metrics" className={styles.metrics}>
              <div className={styles.railLabel}>運転状況</div>
              <dl className={styles.stats}>
                <div>
                  <dt>現在公開中</dt>
                  <dd>{desk.metrics.published} 件</dd>
                </div>
                {control && !archive && !desk.preview && (
                  <div>
                    <dt>定期実行</dt>
                    <dd>{control.enabled && control.live ? "有効" : "停止中"}</dd>
                  </div>
                )}
                <div>
                  <dt>本日の日次処理</dt>
                  <dd data-warning={monitor === "CHECK_REQUIRED"}>{monitorStatus}</dd>
                </div>
                <div>
                  <dt>
                    {(control || sharedDaily) && !archive && !desk.preview ? (
                      <button
                        type="button"
                        className={styles.costToggle}
                        aria-expanded={!!costs}
                        aria-controls="api-costs"
                        onClick={() => {
                          if (costs) return setCosts(undefined);
                          void perform(async () => {
                            const startY = window.scrollY;
                            let data: ApiCosts;
                            try {
                              data = await admin<ApiCosts>("costs");
                            } catch (e) {
                              if (!run && sharedDaily && e === 409) {
                                setDesk(undefined);
                                setBatch(undefined);
                                setCosts(undefined);
                                setSection("原稿");
                              }
                              throw e;
                            }
                            // Compare before inserting the table changes browser scroll anchoring.
                            revealCosts.current = Math.abs(window.scrollY - startY) < 64;
                            setCosts(data);
                            setDesk(current => current && {
                              ...current,
                              metrics: { ...current.metrics, spent_micro_usd: data.total.today },
                            });
                            return "";
                          });
                        }}
                      >
                        本日のAPI費用 · {costs ? "閉じる" : "内訳"}
                      </button>
                    ) : "本日のAPI費用"}
                  </dt>
                  <dd>{dollars(desk.metrics.spent_micro_usd)}</dd>
                </div>
              </dl>
            </div>
            <div
              className={styles.tabs}
              role="group"
              aria-label="運営メニュー"
              onKeyDown={(event) => {
                if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
                const buttons = Array.from(event.currentTarget.querySelectorAll("button"));
                const index = buttons.findIndex((button) => button === event.target);
                if (index < 0) return;
                // Only explicit activation changes the section and unmounts the current form.
                const vertical = getComputedStyle(event.currentTarget).flexDirection === "column";
                if (!vertical && (event.key === "ArrowUp" || event.key === "ArrowDown")) return;
                let next;
                switch (event.key) {
                  case "ArrowDown":
                  case "ArrowRight": next = (index + 1) % buttons.length; break;
                  case "ArrowUp":
                  case "ArrowLeft": next = (index + buttons.length - 1) % buttons.length; break;
                  case "Home": next = 0; break;
                  case "End": next = buttons.length - 1; break;
                  default: return;
                }
                event.preventDefault();
                buttons[next].focus();
              }}
            >
              <div className={styles.railLabel}>運営メニュー</div>
              {sections.map(t => {
                const Icon = sectionIcons[t];
                return (
                  <button key={t} aria-pressed={section === t} onClick={() => {
                    if (t !== "運転実績") setReportDay({day: ""});
                    setSection(t);
                    if (window.matchMedia("(min-width: 1160px)").matches) window.scrollTo(0, 0);
                  }}>
                    <Icon size={18} strokeWidth={1.8} aria-hidden />
                    {t}
                  </button>
                );
              })}
            </div>
            <div className={styles.mainPanel}>
              <div id="api-costs" ref={costPanel} className={styles.costPanel}>{!archive && !desk.preview && costs && <CostTable data={costs} sharedDaily={isSharedDaily} />}</div>
              {desk.manual_day ? null : desk.preview ? (
                <p className={styles.note}>過去の原稿のプレビューです。日次配信には反映されません。</p>
              ) : !control ? (
                <p className={styles.note} data-tone={limited ? undefined : "action"}>{limited ? "記事の準備中です。" : "配信は未設定です。設定から利用許可と前回の取得状態を登録してください。"}</p>
              ) : (!control.enabled || !control.live) && (
                <p role="alert" className={styles.runAlert}>
                  日次処理は停止中です。{!control.live && "AWSの定期起動が無効です。"}
                </p>
              )}
              {section === "運転実績" && hasPerformance(desk) && (
                <>
                  {desk.insights && <Performance data={desk.insights} snapshot={desk.snapshot}
                    sharedDaily={sharedDaily}
                    budgetStatus={desk.metrics.budget_status}
                    selection={reportDay} choose={day => setReportDay({day})}
                    openTab={t => {
                      setReportDay({day: ""});
                      setSection(t);
                      heading.current?.focus();
                      window.scrollTo(0, 0);
                    }} />}
                  <ReaderUsage sharedDaily={sharedDaily} views={desk.metrics.views} answers={desk.metrics.answers}
                    early={desk.early} interests={desk.interests} />
                </>
              )}
              {section === "AI評価" && desk.insights && (
                <>
                  {desk.inspection?.entries && !desk.preview && <ExclusionCheck data={desk.inspection} send={send} busy={busy} />}
                  {(desk.reviews.length > 0 || !!desk.product_holds?.length) && (
                    <section aria-label="選定・照合の履歴">
                      <h2>選定・照合の履歴</h2>
                      {desk.reviews.length > 0 && (
                        <ReviewLog
                          label={paperHistoryLabel(desk.reviews.length, desk.review_count)}
                          rows={desk.reviews}
                        />
                      )}
                      {!!desk.product_holds?.length && (
                        <ReviewLog label={`ニュースの照合保留（今回${desk.product_holds.length}件）`} rows={desk.product_holds} />
                      )}
                    </section>
                  )}
                  <Quality data={desk.insights} />
                </>
              )}
              {section === "原稿" && (
                <>
                  {desk.inspection?.selection_alert && (
                    <p role="alert" className={styles.runAlert}>
                      {desk.inspection.day} 配信分の選定が{desk.inspection.selection_alert === "failed" ? "失敗しました。" : "承認締切の6時45分までに完了しませんでした。"}
                      「運転実績」を確認してください。
                    </p>
                  )}
                  <ReviewQueue desk={desk} batch={batch} send={send} sendCorrection={sendCorrection} pollStopped={pollStopped} sharedDaily={isSharedDaily} onRefresh={() => void refresh()} sourceDisplayNames={sourceDisplayNames} daily={(sharedDaily || !limited || !!desk.discovery_enabled) && !desk.preview} />
                </>
              )}
              {section === "情報源" && (
                <>
                  {(!limited || desk.discovery_enabled) && !pilot && !desk.preview && !busy && (
                    <Discovery
                      load={loadDiscovery}
                      manualNow={isSharedDaily ? desk.snapshot : undefined}
                      confirmSelection={timedReview ? ask : undefined}
                      register={(data) => dispatchSend("discovery/primary", data, "", undefined, true)}
                      manage={(data, confirmation) => send("discovery/rules", data, confirmation)}
                    />
                  )}
                  {!limited && <>
                  <h2>情報源の審査台帳</h2>
                  <Explanation>
                    この台帳で有効にしただけでは取得やAIへの送信は始まりません。
                  </Explanation>
                  {(desk.sources ?? []).map((s) => (
                    <SourceEditor key={s.id + ":" + s.revision} source={s} send={send} />
                  ))}
                  <SourceEditor send={send} />
                  </>}
                </>
              )}
              {section === "試読" && (
                <>
                  <h2>試読の管理</h2>
                  <Explanation>予備試読も本試読もAIE2026の受講生限定です。講義Slackでは募集だけを行い、アプリの追加や別のワークスペースへの誘導は行いません。</Explanation>
                  {desk.metrics.web_days && Object.keys(desk.metrics.web_days).length > 0 && (
                    <details>
                      <summary>試読後の通常Web閲覧</summary>
                      <p>通常の閲覧者が記事詳細を開いた延べ件数です。試験番号とは結び付けません。記録のない日は、観測できたかを確認してから集計してください。</p>
                      {Object.entries(desk.metrics.web_days).map(([day,n]) => (
                        <p key={day}>{day}　{n === null ? "記録なし" : n + "件"}</p>
                      ))}
                    </details>
                  )}
                  <details>
                    <summary>試読設定を登録</summary>
                    <Files path="trial" send={send} />
                  </details>
                  <details>
                    <summary>参加の撤回</summary>
                    <form
                      onSubmit={(e) => {
                        e.preventDefault();
                        void send(
                          "withdraw",
                          { subject: new FormData(e.currentTarget).get("subject") },
                          "この参加者の試読を停止しますか？",
                        );
                      }}
                    >
                      <label>
                        対象者の識別子（sub）
                        <input name="subject" required autoComplete="off" />
                      </label>
                      <Button variant="outline">参加を撤回する</Button>
                    </form>
                  </details>
                  <Button
                    className="mt-5"
                    variant="outline"
                    onClick={() =>
                      void perform(async () => {
                        setResults(undefined);
                        setReport("");
                        setResults(await admin<{ version: string; closed: boolean }>("results"));
                        return "";
                      })
                    }
                  >
                    試読の集計を表示
                  </Button>
                  <Explanation>最終試読日の翌日から、利用期限までに集計してください。</Explanation>
                  {results && (
                    <>
                      <pre className="my-4 bg-slate-50 p-4 whitespace-pre-wrap text-sm">
                        {JSON.stringify(results, null, 2)}
                      </pre>
                      {results.closed ? (
                        <p>教材・回答は削除済みです。</p>
                      ) : (
                        <Button
                          variant="outline"
                          onClick={() =>
                            void send(
                              "trial/close",
                              { version: results.version },
                              "表示中の集計だけを残し、教材と参加者全員の回答を削除しますか？ この操作は元に戻せません。",
                            )
                          }
                        >
                          集計を確定し、教材と回答を削除
                        </Button>
                      )}
                    </>
                  )}
                </>
              )}
              {section === "設定" && isSharedDaily && (() => {
                const until = !stale && "session_until" in desk ? desk.session_until : undefined;
                const settings = parseSettingsSnapshot(desk.settings_snapshot);
                return (
                  <section aria-label="この運転で参照する許可設定（実時刻基準）">
                    <h2>手動運転</h2>
                    {run && <p className="break-all">運転の識別子　{run}</p>}
                    {run && !("session_until" in desk) ? <p><strong>終了日　なし</strong></p> : (
                      <p><strong>手動セッションの利用期限（実時刻）　{typeof until === "string" && isValidJstDateTime(until)
                        ? formatSettingsUntilJst(until) : "確認できません"}</strong></p>
                    )}
                    <Explanation>AIへの送信には別途許可が必要です。送信期限は資料ごとに確認してください。</Explanation>
                    <p><strong>この運転で参照する許可設定（実時刻基準）</strong></p>
                    <Explanation>
                      手動運転中は読み取り専用です。通常台帳との横断参照は行いません。設定の変更・定期起動・仮想日の変更は行えません。
                    </Explanation>
                    {limited && <p>公開範囲　本人限定</p>}
                    {settings ? (
                      <>
                        {(!run || settings.until) && <>
                          <p>
                            設定上の利用期限　{settings.until ? formatSettingsUntilJst(settings.until) : "確認できません"}
                          </p>
                          <Explanation>
                            設定上の利用期限と手動セッションの利用期限は別です。
                          </Explanation>
                        </>}
                        <p>
                          設定上の1日総上限　{dollars(settings.limit_micro_usd)}
                        </p>
                        <Explanation>
                          実時刻の日本時間基準です。使える残額・開発枠・実課金額とは区別します。
                        </Explanation>
                        <p>
                          許可設定の状態（取得時点）　
                          {settings.enabled
                            ? settings.until ? "有効（一時停止・失効なし・期限内）" : "有効（停止・取消なし）"
                            : settings.until ? "無効（一時停止・失効・または期限切れ）" : "無効（停止または取消）"}
                        </p>
                        <Explanation>
                          取得時点の状態です。定期実行の稼働状態は示しません。
                        </Explanation>
                        {settings.live !== undefined && <>
                          <p>
                            定期実行の環境フラグ（LIVE_ENABLED）　
                            {settings.live ? "有効" : "無効"}
                          </p>
                          <Explanation>
                            定期実行の稼働状態は示しません。
                          </Explanation>
                        </>}
                        {!run && <Button variant="outline" disabled>
                          {settings.enabled ? "一時停止する" : "再開する"}
                        </Button>}
                        <Explanation>{run ? "この画面からは停止・再開できません。" : "手動運転中は停止・再開できません。"}</Explanation>
                      </>
                    ) : (
                      <p role="status">
                        この運転で参照する許可設定（実時刻基準）は取得できませんでした（未対応のAPI応答または未記録）。
                      </p>
                    )}
                  </section>
                );
              })()}
              {section === "設定" && !isSharedDaily && (
                <>
                  <h2>日次配信</h2>
                  {limited && <p>公開範囲　本人限定</p>}
                  {control ? (
                    <>
                      <p>利用期限　{control.until}</p>
                      <p>1日の上限　{dollars(control.limit_micro_usd)}</p>
                      <Button
                        variant="outline"
                        disabled={!control.enabled && !control.live}
                        onClick={() =>
                          void send(
                            "control",
                            {
                              revision: control.revision,
                              enabled: !control.enabled,
                            },
                            control.enabled
                              ? "日次配信を停止しますか？"
                              : "日次配信を再開しますか？ 推論費用が発生する場合があります。",
                          )
                        }
                      >
                        {control.enabled ? "一時停止する" : "再開する"}
                      </Button>
                      {!limited && control.enabled && (
                        <details className="mt-5">
                          <summary>運転と費用の記録</summary>
                          <Button
                            variant="outline"
                            onClick={() =>
                              void perform(async () => {
                                setReport("");
                                setReport(JSON.stringify(await admin("report"), null, 2));
                                return "";
                              })
                            }
                          >
                            日次報告を表示
                          </Button>
                          {report && (
                            <pre className="my-4 bg-slate-50 p-4 whitespace-pre-wrap text-sm">{report}</pre>
                          )}
                        </details>
                      )}
                      <details className="mt-5">
                        <summary>要照合の記録を反映</summary>
                        <Files path="resolve" send={send} />
                      </details>
                    </>
                  ) : !limited && <Files path="setup" send={send} />}
                </>
              )}
            </div>
          </div>
        </fieldset>
      )}
    </main>
  );
}
