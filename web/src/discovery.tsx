"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ExternalLink } from "lucide-react";
import { PrimaryRegistration, type PrimarySubmit, type Register } from "./discovery-primary";
import {
  MAX_SELECTED_CANDIDATES,
  buildSelectionSnapshotKey,
  candidateNumberMap,
  computeNextSelectedIds,
  formatCandidateTitle,
  formatRouteLabel,
  isReviewableCandidate,
  resolveSelectedEntries,
  truncateCodePoints,
  validateSubmissionSnapshot,
  type SubmissionSnapshot,
} from "./discovery-selection";
import { freshnessHours, freshnessLabel, type FreshnessHours } from "./freshness";
import { DiscoveryRules, type FeedRule } from "./discovery-rules";
import { sourceUrl } from "./source-url";
import { Button } from "./ui/button";
import styles from "./discovery.module.css";

type Route = {
  dated_count?: number;
  last_outcome?: { day: string; status: string; count: number | null; dated_count?: number };
  id: string;
  status: string;
  observed_at: number | null;
  data_through: string;
  count: number;
  held: number;
  reason: string;
};

type Candidate = {
  id: string;
  title: string;
  routes: string[];
  verified: boolean;
  reviewable: boolean;
  automatic?: boolean;
  cited?: boolean;
  priority?: number;
  publisher_reference?: string;
  publisher_hint?: string;
  hub_publisher?: string;
  publisher_source?: "catalog" | "web_search" | "durability";
  url: string | null;
  reason: string;
  attribution: string;
};

export type StageCounts = Record<
  "fetched" | "merged" | "in_window" | "duplicates" | "evidence" | "fresh" | "generated" |
  "checked" | "drafted" | "judge_hold" | "validation_hold", number | null
>;
type Snapshot = { day: string; counts: StageCounts };
const runLabels = {
  PENDING: "開始前", RUNNING: "処理中", WAITING: "待機中", DONE: "完了",
  PARTIAL: "一部未完了", FAILED: "停止",
};
export type DiscoveryReport = {
  freshness_hours?: FreshnessHours;
  active_stops?: Record<string, string>;
  processing?: Snapshot & {
    state: keyof typeof runLabels; reason: string; reason_label: string; retry_at: number | null;
  };
  funnel?: Snapshot;
  day: string;
  enabled: boolean;
  window_open: boolean;
  next_at: string | null;
  can_register: boolean;
  hidden_search?: number;
  progress?: {
    day: string;
    merged: number | null;
    fresh: number | null;
    evidence: number | null;
    drafted: number | null;
    reasons: Record<string, number>;
  };
  rules?: FeedRule[];
  rules_until?: string;
  draft_until?: string;
  can_draft?: boolean;
  routes: Route[];
  total: number;
  items: Candidate[];
};

export const names = new Map([
  ["web_search", "OpenAI Web Search"],
  ["durability", "The Durability Curve"],
  ["hf_hub", "Hugging Face Hub"],
  ["arxiv", "arXiv"],
  ["official_rss", "公式RSS"],
  ["report_rss", "報道RSS"],
]);

export const states = new Map([
  ["DISABLED", "無効"],
  ["PENDING", "取得待ち"],
  ["DONE", "取得済み"],
  ["EMPTY", "該当なし"],
  ["PARTIAL", "一部取得"],
  ["HELD", "保留"],
]);

const reasons = new Map([
  ["INCOMPLETE_MAX_OUTPUT_TOKENS", "検索の出力が上限に達しました。"],
  ["INCOMPLETE_MAX_TOOL_CALLS", "検索ツールの呼び出しが上限に達しました。"],
  ["INCOMPLETE_CONTENT_FILTER", "検索がコンテンツフィルターで中断されました。"],
  ["RESPONSE_INCOMPLETE", "検索の応答が完了しませんでした。"],
  ["RESPONSE_ERROR", "検索サービスからエラーが返されました。"],
  ["MODEL_MISMATCH", "検索モデルが設定と一致しません。"],
  ["USAGE_INVALID", "検索の利用量を検証できません。"],
  ["CACHE_USAGE", "検索で想定外のキャッシュ利用がありました。"],
  ["AUTO_LIMIT", "本日の自動照合の取得先上限に達しました。"],
  ["EMPTY_RESPONSE_UNKNOWN", "検索サービスから空の応答が届きました。利用量は未確定です。"],
  ["OUTPUT_SHAPE", "検索の出力形式を確認できません。"],
  ["UNEXPECTED_OUTPUT", "検索に未対応の出力が含まれています。"],
  ["CALL_INCOMPLETE", "検索ツールの処理が完了しませんでした。"],
  ["ACTION_MISMATCH", "検索に未対応の操作が含まれています。"],
  ["NO_SEARCH", "検索を実行した記録がありません。"],
  ["USAGE_UNKNOWN", "利用量や操作の内訳が未確定です。"],
  ["COST_OVERRUN", "1回の検索で操作数・トークン数・予約額のいずれかが上限を超えました。日額には余裕がある場合もあります。未精算額と停止対象を確認してください。"],
  ["AUTO_FAILED", "RSSを照合できませんでした。"],
  ["AUTO_UNMATCHED", "RSSから一致する発表を特定できませんでした。"],
  ["AUTO_AMBIGUOUS", "複数の許可範囲に該当します。個別に確認してください。"],
  ["REVIEW_OVERLAP", "同日・同名の原稿があります。対象サービスと提供段階が異なる発表かを確認してください。"],
  ["AUTO_DUPLICATE", "登録済みまたは対象外の発表です。"],
  ["AWAITING_VERIFICATION", "出典を登録しました。資料の照合を待っています。"],
  ["VERIFIED_DRAFT", "出典を確認しました。原稿作成が許可されています。"],
  ["DRAFT_HELD", "原稿の作成を保留しました。"],
  ["DRAFT_EXCLUDED", "記事の作成対象から外れました。"],
  ["DRAFT_LIMIT", "今回の原稿作成数の上限に達しました。"],
  ["DRAFT_REVIEW", "原稿を作成しました。「原稿」で内容を確認してください。"],
  ["EVIDENCE_REQUIRED", "一次資料の確認が必要です。"],
  ["EVIDENCE_CHANGED", "確認時から資料が変わりました。"],
  ["INVALID_PRIMARY", "出典から根拠を読み取れませんでした。"],
  ["PERMISSION_DENIED", "取得・利用の許可がありません。"],
  ["PERMISSION_CHANGED", "利用許可の再確認が必要です。"],
  ["PURPOSE_DENIED", "通常配信の対象外です。"],
  ["INTERVAL", "次の取得可能時刻まで待機中です。"],
  ["OUTSIDE_WINDOW", "掲載対象の期間外です。"],
  ["FETCH_REFUSED", "取得先が接続を拒否しました。"],
  ["ROUTE_BLOCKED", "取得を停止しています。"],
  ["BUDGET_BLOCKED", "予算を確保できません。"],
  ["BILLING_BLOCKED", "支払い条件を確認してください。"],
  ["INVALID_RESPONSE", "取得内容を確認できませんでした。"],
  ["UNCONFIRMED", "取得結果が確定していません。"],
  ["OUTCOME_UNKNOWN", "実行結果の照合が必要です。"],
  ["TEMPORARY_FAILURE", "一時的に取得できませんでした。"],
]);

const stamp = new Intl.DateTimeFormat("ja-JP", {
  timeZone: "Asia/Tokyo",
  month: "numeric",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

export function reason(code: string) {
  return reasons.get(code) ?? (code ? "確認が必要です（" + code + "）。" : "一次資料の確認が必要です。");
}

function PublisherReference({ item }: { item: Candidate }) {
  if (!item.publisher_reference || item.verified || item.routes.length !== 1 ||
      item.routes[0] !== "hf_hub" || item.reason !== "EVIDENCE_REQUIRED") return null;
  const url = sourceUrl(item.publisher_reference);
  const source = item.publisher_source ?? (item.publisher_hint ? "durability" : "catalog");
  const label = {
    catalog: "確認済みの対応表",
    web_search: "Web検索の引用とモデル名が一致",
    durability: "The Durability Curveの発表候補と一致",
  }[source];
  if (!url) return null;
  return <div>
    <a href={url.href} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">
      提供元の資料を見る <ExternalLink size={14} aria-hidden />
    </a>
    <small>{label} · 発表日・利用条件は未確認</small>
  </div>;
}

function SourceLink({ item }: { item: Candidate }) {
  if (!item.url) return null;
  const hinted = !item.verified && item.routes.length === 1 &&
    (item.routes[0] === "durability" || (item.routes[0] === "web_search" && item.cited === true))
    && item.publisher_hint && item.reason === "EVIDENCE_REQUIRED";
  const modelCard = item.hub_publisher && !item.verified && item.reason === "EVIDENCE_REQUIRED"
    && item.routes.length === 1 && item.routes[0] === "hf_hub"
    && item.url === "https://huggingface.co/" + item.title
    && /^[a-z0-9_-]+\/[a-z0-9][a-z0-9._-]*$/i.test(item.title);
  const url = (item.verified || item.cited === true || hinted || modelCard) && sourceUrl(item.url);
  if (url) {
    return (
      <a href={url.href} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">
        {hinted && item.publisher_hint + "の公式発表候補 · "}
        {modelCard ? item.hub_publisher + "のモデルカードを見る" : url.hostname} <ExternalLink size={14} aria-hidden />
      </a>
    );
  }
  return <span className={styles.raw}>未確認のURL　<bdi>{item.url}</bdi></span>;
}

export const steps = [
  ["取得", "fetched"], ["重複除外後", "merged"], ["根拠確認", "evidence"],
  ["鮮度通過", "fresh"], ["生成済み", "generated"], ["照合済み", "checked"],
  ["承認待ち到達", "drafted"],
] as const;

function Stages({ counts }: { counts: Partial<StageCounts> }) {
  const value = (n?: number | null) => n == null ? "未計測" : n + "件";
  return <>
    <dl>{steps.map(([label, key]) => (
      <div key={key}><dt>{label}</dt><dd data-empty={counts[key] == null}>{value(counts[key])}</dd></div>
    ))}</dl>
    <p className={styles.breakdown}>
      <span>期間内 {value(counts.in_window)}　重複除外 {value(counts.duplicates)}</span>
      <span>照合で保留　AI判定 {value(counts.judge_hold)} ／ 機械検査 {value(counts.validation_hold)}</span>
    </p>
  </>;
}

const scopes = new Map([
  ["openai", "OpenAI全体"], ["google", "Gemini全体"], ["web_search", "定期Web検索"],
  ["dev_openai", "OpenAIの開発検証"], ["dev_google", "Geminiの開発検証"], ["dev_web_search", "検証用Web検索"],
]);
const blockReasons = new Map([
  ["COST_OVERRUN", "1要求の予約上限を超過"], ["AUTH_BLOCKED", "認証エラー"],
  ["BILLING_BLOCKED", "請求設定・支出上限を確認"],
]);

function Progress({ report }: { report: DiscoveryReport }) {
  const { processing: run, progress: previous, funnel } = report;
  const blocked = Object.entries(report.active_stops ?? {});
  if (!run && !previous && !blocked.length) return null;
  const stops = Object.entries(previous?.reasons ?? {});
  const snapshot = previous && funnel?.day === previous.day ? funnel.counts : null;
  return (
    <section className={styles.progress} aria-label="原稿作成の内訳">
      {blocked.map(([scope, code]) => <p key={scope} className={styles.notice}>
        <strong>現在停止中　{scopes.get(scope) ?? "API"}</strong>　{blockReasons.get(code) ?? "運転記録を確認"}
      </p>)}
      {run && <>
        <h3>{run.day} 配信分<span data-state={run.state}>{runLabels[run.state]}</span></h3>
        {(run.reason_label || run.retry_at != null) && <p className={styles.notice}>
          {run.reason_label}
          {run.retry_at != null && <span>　再開可能 {stamp.format(run.retry_at)} JST 以降</span>}
        </p>}
        <Stages counts={run.counts} />
      </>}
      {report.active_stops && !blocked.length && <p className={styles.muted}>現在、手動解除が必要なAPI停止はありません。</p>}
      {previous && previous.day !== run?.day && <>
        <h3>{previous.day} 配信分　初回集計</h3>
        <Stages counts={snapshot ?? { merged: previous.merged, drafted: previous.drafted }} />
        {!snapshot && <p>旧集計　日時条件を確認 {previous.fresh ?? "未計測"} ／ 選定対象 {previous.evidence ?? "未計測"}</p>}
      </>}
      {previous && stops.length > 0 && <>
        <h4>{previous.day} の候補の内訳（初回集計）</h4>
        <ul>{stops.map(([why, count]) => <li key={why}>{why} {count}件</li>)}</ul>
      </>}
      <details className={styles.muted}>
        <summary>件数の読み方</summary>
        <p>取得は各経路の合計です。The Durability Curveの全期間の記録から対象期間を絞り、同じ発表を統合します。Hubで新着を検出しても、資料が未確認なら根拠確認には進みません。</p>
        <p>根拠確認は資料を確保した件数です。原稿化の許可は別に確認します。</p>
        <p>生成済みは照合に進んだ原稿、照合済みは不通過も含む判定件数です。承認待ち到達には承認・却下済みも含みます。未計測は件数が記録されていない項目です。</p>
      </details>
    </section>
  );
}

function routeVolume(id: string, count: number | null, dated?: number) {
  if (count === null) return "保留・件数未確定";
  if (id === "durability") {
    const inWindow = dated ?? (count === 0 ? 0 : undefined);
    return inWindow === undefined ? "期間内件数は未記録" : "候補 " + inWindow + "件";
  }
  return "候補 " + count + "件";
}

function normalizeQuery(value: string) {
  return value.normalize("NFKC").toLowerCase().trim();
}

type ConfirmSelection = (message: string) => Promise<boolean>;

export function Candidates({ report, register, confirmSelection, manualNow }: {
  manualNow?: number;
  report: DiscoveryReport; register: PrimarySubmit; confirmSelection?: ConfirmSelection;
}) {
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [invalidationNotice, setInvalidationNotice] = useState("");
  const canRegister = report.can_register === true;
  const canDraft = report.can_draft === true;
  const reviewable = (item: Candidate) => isReviewableCandidate(canRegister, item);
  const [filter, setFilter] = useState("");
  const [limit, setLimit] = useState(10);
  const [query, setQuery] = useState("");
  const isFormDirtyRef = useRef<() => boolean>(() => false);
  const pendingFocusRef = useRef<{ kind: "remove"; id: string } | { kind: "heading" } | null>(null);
  const removeButtonsRef = useRef<Map<string, HTMLButtonElement>>(new Map());
  const candidatesHeadingRef = useRef<HTMLHeadingElement>(null);

  const keyword = normalizeQuery(query);
  const visible = report.items.filter((item) => item.verified || !item.routes.includes("web_search") ||
    (item.cited === true && item.url && sourceUrl(item.url)));
  const hidden = (report.hidden_search ?? 0) + report.items.length - visible.length;
  const shown = visible.filter((item) =>
    (!filter || item.routes.includes(filter)) &&
    (!keyword || normalizeQuery(item.title).includes(keyword) || normalizeQuery(item.url ?? "").includes(keyword))
  );
  const rendered = shown.slice(0, limit);
  const renderedIds = new Set(rendered.map((item) => item.id));
  const numberById = candidateNumberMap(visible);
  const {
    entries: selectedEntries,
    activeIds,
    droppedIds,
    offListCount,
  } = resolveSelectedEntries({
    selectedIds,
    visible,
    renderedIds,
    canRegister,
    routeNames: names,
  });
  const selectedIdSet = new Set(activeIds);
  const activeIdsKey = activeIds.join(":");
  const droppedIdsKey = droppedIds.join(":");
  const selectionContentKey = buildSelectionSnapshotKey({
    day: report.day,
    canDraft,
    entries: selectedEntries,
  });
  const latestReportRef = useRef({
    day: report.day,
    visible,
    canRegister,
    canDraft,
    activeIds,
  });
  latestReportRef.current = {
    day: report.day,
    visible,
    canRegister,
    canDraft,
    activeIds,
  };
  const prevReportMetaRef = useRef({
    day: report.day,
    activeIdsKey,
    contentKey: selectionContentKey,
  });

  const registerDirtyChecker = useCallback((checker: () => boolean) => {
    isFormDirtyRef.current = checker;
  }, []);
  const unregisterDirtyChecker = useCallback((checker: () => boolean) => {
    if (isFormDirtyRef.current === checker) {
      isFormDirtyRef.current = () => false;
    }
  }, []);
  const registerRemoveButton = useCallback((id: string, element: HTMLButtonElement | null) => {
    if (element) removeButtonsRef.current.set(id, element);
    else removeButtonsRef.current.delete(id);
  }, []);
  const validateSubmission = useCallback(
    (snapshot: SubmissionSnapshot) =>
      validateSubmissionSnapshot({
        snapshot,
        current: {
          day: latestReportRef.current.day,
          activeIds: latestReportRef.current.activeIds,
          visible: latestReportRef.current.visible,
          canRegister: latestReportRef.current.canRegister,
          canDraft: latestReportRef.current.canDraft,
          routeNames: names,
        },
      }),
    [],
  );

  useEffect(() => {
    const prev = prevReportMetaRef.current;
    prevReportMetaRef.current = {
      day: report.day,
      activeIdsKey,
      contentKey: selectionContentKey,
    };
    if (prev.day !== report.day && (selectedIds.length > 0 || activeIds.length > 0)) {
      setSelectedIds([]);
      setInvalidationNotice("配信日が変わったため選択と入力を初期化しました。最新の候補を確認してください。");
      return;
    }
    if (droppedIds.length > 0) {
      setSelectedIds(activeIds);
      setInvalidationNotice(
        activeIds.length > 0
          ? "選択中の一部候補が登録対象外または非表示になったため選択から除外し、入力内容を初期化しました。残りの候補を確認のうえ入力し直してください。"
          : "選択中の候補が登録対象外または非表示になったため選択を解除しました。",
      );
      return;
    }
    if (
      activeIds.length > 0 &&
      prev.activeIdsKey === activeIdsKey &&
      prev.contentKey !== selectionContentKey
    ) {
      setInvalidationNotice(
        "原稿作成の許可条件または取得結果が変わったため、確認と入力を初期化しました。最新の内容を確認のうえ入力し直してください。",
      );
    }
  }, [
    report.day,
    droppedIdsKey,
    activeIdsKey,
    selectionContentKey,
    droppedIds.length,
    activeIds,
    selectedIds.length,
  ]);

  useEffect(() => {
    const target = pendingFocusRef.current;
    if (!target) return;
    pendingFocusRef.current = null;
    if (target.kind === "remove") {
      const btn = removeButtonsRef.current.get(target.id);
      if (btn) {
        btn.focus();
        return;
      }
    }
    candidatesHeadingRef.current?.focus();
  }, [activeIdsKey]);

  const changeSelection = async (
    targetId: string,
    checked: boolean,
    focusAfter: { kind: "remove"; id: string } | { kind: "heading" } | null,
  ) => {
    const { nextIds, changed } = computeNextSelectedIds(activeIds, targetId, checked);
    if (!changed) return;
    if (isFormDirtyRef.current()) {
      const message =
        nextIds.length === 0
          ? "最後の候補を解除すると、入力中の内容・許可チェック・事前確認をすべて破棄してフォームを閉じます。解除しますか？"
          : "選択候補を変更すると、別発表への誤登録を防ぐため入力中の内容・許可チェック・事前確認をすべて初期化します。変更しますか？";
      if (!(confirmSelection ? await confirmSelection(message) : window.confirm(message))) return;
    }
    pendingFocusRef.current = focusAfter;
    setInvalidationNotice("");
    setSelectedIds(nextIds);
  };

  const handleRemove = (targetId: string, index: number) => {
    const nextEntry = selectedEntries[index + 1] ?? selectedEntries[index - 1];
    changeSelection(
      targetId,
      false,
      nextEntry ? { kind: "remove", id: nextEntry.item.id } : { kind: "heading" },
    );
  };

  const hours = freshnessHours(report.freshness_hours);
  const curve = report.routes.find((route) => route.id === "durability");

  return (
    <>
      {!report.enabled && <p className={styles.muted}>追加経路は無効です。情報源の台帳を更新しても取得は始まりません。</p>}
      {report.enabled && <p className={styles.muted}>
        {report.next_at ? "次回の定時取得　" + stamp.format(new Date(report.next_at)) + "（日本時間）" : "次回の定時取得予定はありません。"}
      </p>}
      <Progress report={report} />
      <dl className={styles.routes}>
        {report.routes.map((route) => {
          const enabled = route.status !== "DISABLED";
          const last = route.last_outcome;
          const measured = ["DONE", "EMPTY", "PARTIAL"].includes(route.status);
          return (
            <div key={route.id}>
              <dt>{names.get(route.id) ?? route.id}</dt>
              {route.id !== "arxiv" && <dd data-measured={enabled}><strong>{enabled ? "有効" : "無効"}</strong></dd>}
              {enabled && (report.window_open || measured) && (
                <dd>{states.get(route.status) ?? "状態不明"}
                  {measured && <span>　{routeVolume(route.id, route.count, route.dated_count)}　保留 {route.held}件</span>}
                </dd>
              )}
              {enabled && route.id !== "arxiv" && (last ? (
                <dd>前回（{last.day.slice(5).replace("-", "/")} 配信分）<br />
                  <span>{routeVolume(route.id, last.count, last.dated_count)}</span>
                  {last.status === "PARTIAL" && "（一部取得）"}
                </dd>
              ) : <dd>前回の記録なし</dd>)}
              {route.id === "arxiv" && !report.window_open && !measured && <dd>受付時間外</dd>}
              {route.observed_at != null && <dd>取得 {stamp.format(route.observed_at)} JST</dd>}
              {route.data_through && <dd>基準日 {route.data_through}</dd>}
              {route.reason && <dd>{reason(route.reason)}</dd>}
            </div>
          );
        })}
      </dl>
      <p className={styles.muted}>
        {report.day} 配信分の新規候補　{hours
          ? `朝7時（日本時間）に公開から${freshnessLabel(hours)}以内が目安です。`
          : "鮮度の基準を確認できません。"}
        日付のみの資料や繰り越し原稿は、個別の条件で確認します。
      </p>
      {hours && curve?.dated_count !== undefined && (
        <p className={styles.muted}>The Durability Curveの今回の候補数は配信日とその前{hours / 24}日間の公開記録です。</p>
      )}
      <p className={styles.muted}>候補数には重複や出典を確認中の情報も含まれます。掲載には原稿の照合と承認が必要です。</p>
      {hidden > 0 && <p className={styles.muted}>引用リンクを確認できない検索候補 {hidden}件は非表示です。</p>}
      {report.draft_until && (
        <p className={styles.muted}>
          {report.can_draft ? "論文と一緒に選定するニュース候補は、" + stamp.format(new Date(report.draft_until)) + "（日本時間）までに原稿作成を許可してください。" : "今回の選定は締め切りました。以降は資料の照合のみ受け付けます。"}
        </p>
      )}
      {!visible.length ? (
        <p>{report.enabled && !report.window_open ? "候補の受付時間外です。取得設定は維持されています。" : "表示できる候補はありません。"}</p>
      ) : (
        <>
          <div className={styles.heading}>
            <h3 ref={candidatesHeadingRef} tabIndex={-1}>ニュース候補 <span>全{report.total}件</span></h3>
            <select
              aria-label="発見経路で絞り込む"
              value={filter}
              onChange={(e) => { setFilter(e.target.value); setLimit(10); }}
            >
              <option value="">すべての経路</option>
              {report.routes.map(({ id }) => <option key={id} value={id}>{names.get(id) ?? id}</option>)}
              {["official_rss", "report_rss"].filter(id => report.items.some(i => i.routes.includes(id))).map(id =>
                <option key={id} value={id}>{names.get(id)}</option>)}
            </select>
          </div>
          <div className={styles.search}>
            <input
              type="search"
              aria-label="候補名・URLで検索"
              placeholder="候補名・URLで検索"
              maxLength={160}
              value={query}
              onChange={(e) => { setQuery(e.target.value); setLimit(10); }}
            />
            <span role="status">{shown.length}件が該当</span>
            {(filter || query) && (
              <Button variant="outline" type="button"
                onClick={() => { setQuery(""); setFilter(""); setLimit(10); }}>
                絞り込みを解除
              </Button>
            )}
          </div>
          <p className={styles.muted}>
            検索の引用リンクから発表元を確認できます。リンクがあっても記事化には出典の確認が必要です。
            {report.total > visible.length && "絞り込みの対象は表示可能な" + visible.length + "件です。"}
          </p>
          {visible.some((i) => i.priority) && (
            <p className={styles.muted}>同じ「確認候補」番号は同一発表の可能性があります。内容を確認して個別に登録するか、上の「出典の継続許可」で対象範囲を指定してください。</p>
          )}
          {invalidationNotice && <p role="alert" className={styles.alertNotice}>{invalidationNotice}</p>}
          {visible.some(reviewable) && (
            <p className={styles.hint} aria-live="polite">
              同じ発表を指す候補を最大{MAX_SELECTED_CANDIDATES}件選ぶと、一覧の下で出典を登録できます。選択中 {selectedEntries.length}件
              {selectedEntries.length > 0 && offListCount > 0 && `（うち一覧外 ${offListCount}件）`}
            </p>
          )}
          {!shown.length && <p>{keyword ? "検索条件に合う候補はありません。" : "表示範囲にこの経路の候補はありません。"}</p>}
          <ul className={styles.items}>
            {rendered.map((item) => {
              const number = numberById.get(item.id) ?? 0;
              const routeLabel = formatRouteLabel(item.routes, names);
              const fullTitle = formatCandidateTitle(item.title);
              const { text: shortTitle, truncated } = truncateCodePoints(fullTitle);
              const isSelected = selectedIdSet.has(item.id);
              return (
                <li key={item.id}>
                  <div>
                    {item.priority && <strong className={styles.priority}>確認候補 {item.priority}　発表日未確認</strong>}
                    <small>候補 #{number}　·　{routeLabel}</small>
                    <h4><bdi>{shortTitle}</bdi></h4>
                    {truncated && (
                      <details className={styles.fullTitle}>
                        <summary>全名を表示</summary>
                        <p><bdi>{fullTitle}</bdi></p>
                      </details>
                    )}
                    <SourceLink item={item} />
                    <PublisherReference item={item} />
                    {item.cited && !item.verified && <small>記事化の根拠は未確認</small>}
                    {item.attribution && <small>{item.attribution}</small>}
                  </div>
                  <div className={styles.status}>
                    <strong>{item.automatic && "自動照合 · "}{item.verified ? "出典確認済み" : item.reason === "AWAITING_VERIFICATION" ? "照合待ち" : "保留"}</strong>
                    {(!item.verified || item.reason) && <span>{reason(item.reason)}</span>}
                    {reviewable(item) && (
                      <label className={styles.pick}>
                        <input
                          type="checkbox"
                          aria-label={`候補 #${number}（${routeLabel}） ${shortTitle}を選択`}
                          checked={isSelected}
                          disabled={!isSelected && activeIds.length >= MAX_SELECTED_CANDIDATES}
                          onChange={(e) => changeSelection(item.id, e.target.checked, null)}
                        />
                        発表に紐付ける
                      </label>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
          {shown.length > limit &&
            <Button variant="outline" type="button" onClick={() => setLimit(limit + 10)}>
              あと{Math.min(10, shown.length - limit)}件を表示
            </Button>}
        </>
      )}
      {selectedEntries.length > 0 && canRegister && (
        <PrimaryRegistration
          key={selectionContentKey}
          day={report.day}
          hours={hours}
          manualNow={manualNow}
          canDraft={canDraft}
          entries={selectedEntries}
          register={register}
          onRemove={handleRemove}
          registerDirtyChecker={registerDirtyChecker}
          unregisterDirtyChecker={unregisterDirtyChecker}
          registerRemoveButton={registerRemoveButton}
          validateSubmission={validateSubmission}
          onSubmissionInvalidated={() =>
            setInvalidationNotice("送信対象の候補・取得結果・または登録権限が変わったため送信を中止しました。最新の候補を確認してください。")
          }
        />
      )}
      {curve?.data_through && (
        <p className={styles.muted}>
          <a href="https://durabilitycurve.com/chart/" target="_blank" rel="noopener noreferrer">The Durability Curve</a>
          （{curve.data_through}時点、
          <a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noopener noreferrer">CC BY 4.0</a>）
          の公開記録を抽出・集計し、他の経路と統合しています。
        </p>
      )}
    </>
  );
}

export function Discovery({ load, register, manage, confirmSelection, manualNow }: {
  manualNow?: number;
  load: () => Promise<DiscoveryReport>; register: PrimarySubmit; manage: Register; confirmSelection?: ConfirmSelection;
}) {
  const [report, setReport] = useState<DiscoveryReport | null>();
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let current = true;
    setReport(undefined);
    load().then(
      (data) => { if (current) setReport(data); },
      () => { if (current) setReport(null); },
    );
    return () => { current = false; };
  }, [load, retry]);

  return (
    <section className={styles.panel} aria-label="ニュースの発見経路">
      <div className={styles.heading}>
        <h2>ニュースの発見経路</h2>
        {report?.day && <span>配信日　{report.day}</span>}
      </div>
      {report?.rules_until && <DiscoveryRules rules={report.rules ?? []} until={report.rules_until} manage={manage} />}
      {report === undefined ? <p role="status">取得記録を確認しています…</p> : report === null ? (
        <>
          <p role="alert">取得記録を読み込めませんでした。</p>
          <Button variant="outline" type="button" onClick={() => setRetry(retry + 1)}>再読み込み</Button>
        </>
      ) : <Candidates report={report} manualNow={manualNow} register={register} confirmSelection={confirmSelection} />}
    </section>
  );
}
