"use client";

import { useEffect, useRef, useState } from "react";
import { scores, type Matrix } from "./scores";
import { duration } from "./review";
import { names, reason } from "./discovery";
import { firstRunReason } from "./edition";
import {
  PIPELINE_LABELS,
  evaluateDaySummary,
  formatPreExclusionNote,
  formatSourceCountText,
  formatSourceDatedText,
  formatSourceReason,
  formatSourcesSummaryLabel,
  hasIssue,
  jstDateKey,
  orderSourceOutcomesForDisplay,
  summarizeInitialReachedSources,
  summarizeMonitorRate,
  summarizePipeline,
  summarizeRates,
  type AttentionTarget,
  type NormalizedSourceOutcomes,
  type PipelineStopItem,
  type ScheduleEvaluation,
} from "./insights-eval";
import {
  isInitialEmptySharedDay,
  shouldShowTrend,
  validDiscoveryStops,
  type AdminDay,
  type AdminDesk,
  type AdminInsights,
  type AdminMetrics,
  type AdminPipeline,
} from "./insights-model";
import { Trend } from "./trend";
import { lectures } from "./meta";
import ui from "./insights.module.css";

type Pipeline = AdminPipeline;
type Day = AdminDay;
export type Insights = AdminInsights;

const states: Record<string, string> = {
  DONE: "完了",
  WAITING: "再開待ち",
  FAILED: "失敗",
  RUNNING: "処理中",
  PARTIAL: "一部未完了",
  OK: "正常終了",
  CHECK_REQUIRED: "一部失敗",
};
export const statusLabel = (status?: string | null) =>
  status ? (Object.hasOwn(states, status) ? states[status] : status) : "記録なし";

const integrityLabels: Record<string, string> = {
  OK: "承認記録と一致",
  PARTIAL: "一部のみ掲載",
  MISSING: "掲載対象あり・未掲載",
  UNAPPROVED: "未承認版を検出",
  MISMATCH: "掲載内容に不一致",
  UNKNOWN: "証跡不完全（要確認）",
};
const budgetLabels: Record<string, string> = {
  OK: "残額あり",
  AT_LIMIT: "上限到達（予約含む）",
  EXCEEDED: "上限超過",
  UNKNOWN: "判定不能",
};

const fields: Record<string, string> = {
  title: "見出し",
  summary: "要約",
  explanation: "解説",
  related_note: "関連講義の視点",
  focus: "着眼点",
  discussion: "議論の問い",
  situation: "状況",
  choices: "判断の選択肢",
  reasons: "理由の選択肢",
  conditions: "条件",
  answer: "正解",
  rationale: "設問解説",
};
const ratio = (n: number | null | undefined, d: number | null | undefined) =>
  n == null || !d ? "未測定" : (100 * n / d).toFixed(1) + "%（" + n + "/" + d + "）";
const money = (n: number | null | undefined) => (n == null ? "未確定" : "$" + (n / 1e6).toFixed(6));
const visibleSummary = (d: Day, schedule: ScheduleEvaluation) => {
  if (d.visible == null) {
    if (hasIssue(d)) return "未確定";
    // The same cases as the trend: without a start or a clock, no time-based label.
    const untimed = schedule.isBeforeOperationStart ||
      (schedule.editionRole === "unknown" && !schedule.publicationMissing);
    return untimed ? "配信・追加なし" : schedule.publicationLabel;
  }
  const total = d.visible.toLocaleString("ja-JP") + " 件";
  if (!d.features) return total;
  const regular = Math.max(0, d.visible - d.features).toLocaleString("ja-JP");
  const manual = d.features.toLocaleString("ja-JP");
  return `${total}（${d.fact_replay ? "日次・補完込み" : "通常"} ${regular} 件・手動追加 ${manual} 件）`;
};

function Pairs({ rows }: { rows: [string, string][] }) {
  return (
    <dl className={ui.pairs}>
      {rows.map(([k, v]) => (
        <div key={k}>
          <dt>{k}</dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

const count = (n: number | null | undefined) =>
  n == null ? "未測定" : n.toLocaleString("ja-JP") + " 件";
const checked = (p: Pipeline) =>
  p.judge_hold + p.validation_hold + p.check_error + p.passed;

const STOP_KIND_LABELS = {
  filter: "基準見送り",
  cap: "枠上限",
  incomplete: "処理未完了",
} as const;

const stageStopHeading = (
  base: string,
  items: PipelineStopItem[],
  total: number,
  from: number,
  to: number,
) => {
  const hasIncomplete = items.some((item) => item.kind === "incomplete");
  const title = hasIncomplete ? `${base}・未完了` : base;
  return `${title}（計 ${count(total)}・${from.toLocaleString("ja-JP")} → ${to.toLocaleString("ja-JP")}）`;
};

function StopPairs({ items }: { items: PipelineStopItem[] }) {
  return (
    <dl className={ui.pairs}>
      {items.map((item) => (
        <div key={item.key}>
          <dt className={ui.stopLabel}>
            <span className={ui.stopKindBadge} data-kind={item.kind}>
              {STOP_KIND_LABELS[item.kind]}
            </span>
            <span>{item.label}</span>
          </dt>
          <dd>{count(item.count)}</dd>
        </div>
      ))}
    </dl>
  );
}

function StageReport({
  d,
  stopsOpen,
  onStopsOpenChange,
}: {
  d: Day;
  stopsOpen: boolean;
  onStopsOpenChange: (open: boolean) => void;
}) {
  const summary = summarizePipeline(d.pipeline);
  const pending = d.state === "RUNNING" || d.state === "WAITING";
  const hasPostExclusionCounts = d.eligible != null || d.related != null;
  const postExclusionPairs: [string, string][] = [
    ["除外後の選定対象", count(d.eligible)],
    ["関連あり＋処理開始時の既存原稿", count(d.related)],
  ];
  const stopParts = summary
    ? ([
        summary.filterStoppedTotal > 0 ? `基準見送り ${count(summary.filterStoppedTotal)}` : "",
        summary.capStoppedTotal > 0 ? `枠上限 ${count(summary.capStoppedTotal)}` : "",
        summary.incompleteStoppedTotal > 0
          ? `処理未完了 ${count(summary.incompleteStoppedTotal)}`
          : "",
      ].filter(Boolean))
    : [];
  return (
    <section
      id="insights-pipeline"
      className={ui.stageSection}
      aria-labelledby="insights-pipeline-heading"
    >
      <div className={ui.stageHeader}>
        <h3 id="insights-pipeline-heading" className={ui.stageHeading} tabIndex={-1}>
          ② 選定・生成・照合（AI）
        </h3>
        <span className={ui.stageHint}>重複等を除いた初回の選定対象</span>
      </div>
      {!summary ? (
        <>
          <p className={ui.note}>
            {pending
              ? "選定・照合の内訳は処理が終わると表示されます。"
              : "この配信日には選定・照合の内訳が記録されていません。"}
          </p>
          {!pending && d.held != null && d.held > 0 && (
            <p className={ui.heldFallback}>
              AI段階で止まった 計 {count(d.held)}（内訳の記録なし）
            </p>
          )}
          {hasPostExclusionCounts && <Pairs rows={postExclusionPairs} />}
        </>
      ) : summary.selectedTotal === 0 ? (
        <>
          <p className={ui.note}>新たに選定した素材はありません。</p>
          {(summary.repaired > 0 || summary.previous > 0) && (
            <p className={ui.note}>
              {summary.repaired > 0 && (
                <>
                  自動修正を試みた原稿 {summary.repaired.toLocaleString("ja-JP")} 件（うち通過{" "}
                  {summary.repairedPassed.toLocaleString("ja-JP")} 件）。
                </>
              )}
              {summary.previous > 0 && (
                <>
                  {summary.repaired > 0 ? " " : ""}
                  処理開始時の既存原稿が {summary.previous.toLocaleString("ja-JP")} 件あります。
                </>
              )}
            </p>
          )}
        </>
      ) : (
        <>
          <dl className={ui.flowGrid}>
            <div>
              <dt>選定対象</dt>
              <dd>{count(summary.selectedTotal)}</dd>
            </div>
            <div>
              <dt>講義との関連あり</dt>
              <dd>{count(summary.selectedRelevant)}</dd>
            </div>
            <div>
              <dt>{summary.generatedLabel}</dt>
              <dd>{count(summary.generatedForCheck)}</dd>
            </div>
            <div>
              <dt>照合通過</dt>
              <dd>{count(summary.passed)}</dd>
            </div>
          </dl>
          {summary.stops.length ? (
            <details
              id="insights-pipeline-stops"
              className={ui.stopsDetails}
              open={stopsOpen}
              onToggle={(e) => onStopsOpenChange(e.currentTarget.open)}
            >
              <summary>
                見送り・未完了の内訳（計 {count(summary.stoppedTotal)}
                {stopParts.length > 0 ? `：${stopParts.join("・")}` : ""}）
              </summary>
              <div className={ui.stages}>
                {summary.selectionStops.length > 0 && (
                  <div className={ui.stageGroup}>
                    <h4>
                      {stageStopHeading(
                        "選定で見送り",
                        summary.selectionStops,
                        summary.selectionStoppedTotal,
                        summary.selectedTotal,
                        summary.selectedRelevant,
                      )}
                    </h4>
                    <StopPairs items={summary.selectionStops} />
                    {summary.selectionHoldCount > 0 && (
                      <p className={ui.note}>
                        AIの応答不備や通信エラーなどで関連を判定できず、今回は自動で見送りました（個別の操作は不要です）。
                      </p>
                    )}
                  </div>
                )}
                {summary.generationStops.length > 0 && (
                  <div className={ui.stageGroup}>
                    <h4>
                      {stageStopHeading(
                        "生成で見送り",
                        summary.generationStops,
                        summary.generationStoppedTotal,
                        summary.selectedRelevant,
                        summary.generatedForCheck,
                      )}
                    </h4>
                    <StopPairs items={summary.generationStops} />
                    {d.pipeline && d.pipeline.generation_hold > 0 && (
                      <p className={ui.note}>
                        原稿の生成に至らなかった理由　
                        {d.generation_summary ?? "この配信日の詳しい理由は記録から確認できません。"}
                      </p>
                    )}
                  </div>
                )}
                {summary.checkStops.length > 0 && (
                  <div className={ui.stageGroup}>
                    <h4>
                      {stageStopHeading(
                        "照合で見送り",
                        summary.checkStops,
                        summary.checkStoppedTotal,
                        summary.generatedForCheck,
                        summary.passed,
                      )}
                    </h4>
                    <StopPairs items={summary.checkStops} />
                    {d.pipeline && d.pipeline.validation_hold > 0 && (
                      <p className={ui.note}>
                        機械検査で不合格の理由　
                        {d.validation_summary ?? "この配信日の詳しい理由は記録から確認できません。"}
                      </p>
                    )}
                    {d.pipeline && d.pipeline.check_error > 0 && (
                      <p className={ui.note}>
                        照合・再修正が完了しなかった理由　
                        {d.check_error_summary ?? "この配信日の詳しい理由は記録から確認できません。"}
                      </p>
                    )}
                  </div>
                )}
              </div>
            </details>
          ) : (
            <p className={ui.note}>全件が照合を通過しました。</p>
          )}
          {(summary.repaired > 0 || summary.previous > 0) && (
            <p className={ui.note}>
              {summary.repaired > 0 && (
                <>
                  自動修正を試みた原稿 {summary.repaired.toLocaleString("ja-JP")} 件（うち通過{" "}
                  {summary.repairedPassed.toLocaleString("ja-JP")} 件）。
                </>
              )}
              {summary.previous > 0 && (
                <>
                  {summary.repaired > 0 ? " " : ""}
                  このほか、処理開始時の既存原稿が {summary.previous.toLocaleString("ja-JP")}{" "}
                  件あります（上の件数には含みません）。
                </>
              )}
            </p>
          )}
        </>
      )}
    </section>
  );
}

function CheckSummary({ days }: { days: Day[] }) {
  const records = days.flatMap((d) => (d.pipeline ? [d.pipeline] : []));
  if (!records.length) return null;
  const sum = (key: keyof Pipeline) => records.reduce((n, p) => n + p[key], 0);
  const reached = records.reduce((n, p) => n + checked(p), 0);
  return (
    <section className={ui.group} aria-label="自動照合の集計">
      <h2>自動照合の結果</h2>
      <p className={ui.note}>
        直近7配信日のうち内訳のある {records.length}{" "}
        日分。最後に完了した選定処理で原稿ごとに最終結果を1回数えます。人の評価による正確さは下の表で確認できます。
      </p>
      <div className={ui.steps}>
        <Pairs
          rows={[
            ["照合対象", count(reached)],
            ["照合通過", count(sum("passed"))],
            ["自動修正後の通過率", ratio(sum("repaired_passed"), sum("repaired"))],
          ]}
        />
        <Pairs
          rows={[
            [PIPELINE_LABELS.judge_hold, count(sum("judge_hold"))],
            [PIPELINE_LABELS.validation_hold, count(sum("validation_hold"))],
            [PIPELINE_LABELS.check_error, count(sum("check_error"))],
          ]}
        />
      </div>
    </section>
  );
}

function InterestSummary({ data }: { data: NonNullable<AdminDesk["interests"]> }) {
  const valid = (row: { primary: number; count: number }) =>
    Number.isInteger(row?.primary) && !!lectures[row.primary] && Number.isSafeInteger(row.count) && row.count > 0;
  if (!Array.isArray(data.articles) || !Array.isArray(data.lectures) ||
      !data.articles.every(a => valid(a) && typeof a.title === "string" && a.title.trim()) ||
      !data.lectures.every(valid) || !!data.articles.length !== !!data.lectures.length) return null;
  const articles = [...data.articles].sort((a, b) => a.primary - b.primary || a.title.localeCompare(b.title, "ja"));
  const byLecture = [...data.lectures].sort((a, b) => a.primary - b.primary);
  return (
    <section className={ui.group} aria-labelledby="interest-title">
      <h3 id="interest-title">興味あり（{data.scope === "manual" ? "本人の手動運転" : "通常配信"}・掲載中の版）</h3>
      {!articles.length ? <p>0 件</p> : <>
        <h4>主講義別</h4>
        <Pairs rows={byLecture.map(({ primary, count: n }) => [`第${primary}回　${lectures[primary]}`, count(n)])} />
        <details>
          <summary>記事別（主講義順）</summary>
          <dl className={ui.pairs}>
            {articles.map(a => <div key={a.entry_id}>
              <dt>第{a.primary}回　{a.title}</dt><dd>{count(a.count)}</dd>
            </div>)}
          </dl>
        </details>
      </>}
    </section>
  );
}

export function ReaderUsage({
  views,
  answers,
  early,
  sharedDaily,
  interests,
}: {
  views: number;
  answers: number;
  early?: boolean;
  sharedDaily?: boolean;
  interests?: AdminDesk["interests"];
}) {
  const times = (n: number) => n.toLocaleString("ja-JP") + " 回";
  return (
    <section className={ui.report} aria-labelledby="reader-usage">
      <h2 id="reader-usage">読者の利用状況（全期間）</h2>
      <Pairs
        rows={[
          ["記事詳細の閲覧", times(views)],
          ["理解度チェックの回答", times(answers)],
        ]}
      />
      <p className={ui.note}>
        {sharedDaily
          ? "この手動運転での本人の閲覧と回答を集計しています。同じ回答の再送は1回と数えます。"
          : early
            ? "現在は本人限定です。管理者が記事を開いたり回答したりしても、回数は増えません。"
            : "読者の再閲覧も含みます。同じ回答の再送は1回と数え、管理者の操作は集計に含みません。"}
      </p>
      {interests && <InterestSummary data={interests} />}
    </section>
  );
}

function SourceOutcomes({
  d,
  sources,
  discoveryStops,
  open,
  onOpenChange,
}: {
  d: Day;
  sources: NormalizedSourceOutcomes;
  discoveryStops: readonly [string, number][];
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const searchRows = d.search_counts
    ? ([
        ["ja", "日本語"],
        ["en", "英語"],
      ] as const).flatMap(([lang, label]): [string, string][] => {
        const stats = d.search_counts?.[lang];
        if (!stats) return [];
        const limits =
          stats.requested === undefined
            ? ""
            : `（API指定 ${stats.requested} 回、予約 ${stats.cap} 回分）`;
        const done =
          stats.completed === undefined ? "" : `、完了 ${stats.completed} 件`;
        return [
          [`Web検索の操作数・${label}`, `報告 ${stats.reported} 件${done}${limits}`],
        ];
      })
    : [];

  if (sources.mode === "none" && searchRows.length === 0 && discoveryStops.length === 0) {
    return null;
  }

  const orderedItems = orderSourceOutcomesForDisplay(sources.items);

  return (
    <details
      id="insights-sources"
      className={ui.sources}
      open={open}
      onToggle={(e) => onOpenChange(e.currentTarget.open)}
    >
      <summary>{formatSourcesSummaryLabel(sources)}</summary>
      {sources.mode === "none" && (
        <p className={ui.note}>情報源ごとの取得記録はありません。</p>
      )}
      {sources.mode === "unrecorded" && (
        <p className={ui.note}>旧記録のため、当日有効な情報源の一覧を確認できません。</p>
      )}
      {sources.mode === "structured" && orderedItems.length === 0 && (
        <p className={ui.note}>この配信日に有効な情報源はありませんでした。</p>
      )}
      {orderedItems.length > 0 && (
        <>
          <ul className={ui.sourceList}>
            {orderedItems.map((row) => {
              const countText = formatSourceCountText(row, sources.mode);
              const datedText = formatSourceDatedText(row, sources.mode);
              const reasonText = formatSourceReason(row, reason);
              return (
                <li key={row.sourceId} className={ui.sourceRow}>
                  <span className={ui.sourceName}>{row.displayName}</span>
                  <span
                    className={ui.sourceBadge}
                    data-severity={row.severity}
                    data-status={row.status}
                  >
                    {row.statusLabel}
                  </span>
                  <span className={ui.sourceCounts}>
                    {countText && <span>{countText}</span>}
                    {datedText && <span>{datedText}</span>}
                  </span>
                  {reasonText && <span className={ui.sourceMeta}>{reasonText}</span>}
                </li>
              );
            })}
          </ul>
          <p className={ui.note}>取得件数は単位が異なるため合算できません。</p>
          {sources.mode === "legacy" && (
            <p className={ui.note}>
              旧記録のため、一部経路の内訳・単位・初回に確認待ちになった原稿数は記録されていません。
            </p>
          )}
        </>
      )}
      {searchRows.length > 0 && (
        <details>
          <summary>Web検索の操作詳細</summary>
          <Pairs rows={searchRows} />
        </details>
      )}
      {discoveryStops.length > 0 && (
        <details
          key={`discovery-stops-${d.day}`}
          id="insights-discovery-stops"
          className={ui.discoveryStops}
        >
          <summary>ニュース候補の処理状況と停止理由</summary>
          <p className={ui.note}>
            ここではニュース候補だけを集計しています。『② 選定・生成・照合（AI）』とは集計対象が異なるため、見送り件数には加えられません。
          </p>
          <Pairs rows={discoveryStops.map(([label, n]) => [label, count(n)])} />
        </details>
      )}
    </details>
  );
}

const targetLabels: Record<AttentionTarget, string> = {
  sources: "情報源へ",
  pipeline: "内訳へ",
  ops: "費用・詳細へ",
  monitor: "監視詳細へ",
  review: "原稿へ",
  budget: "予算状態へ",
};

const snapshotClock = (ms: number): string | null => {
  if (!Number.isFinite(ms)) return null;
  const iso = new Date(ms + 9 * 3600_000).toISOString();
  return `${Number(iso.slice(5, 7))}/${Number(iso.slice(8, 10))} ${iso.slice(11, 16)}`;
};

function ReportHeading({
  kind,
  days,
  date,
  choose,
}: {
  kind: "配信";
  days: string[];
  date: string;
  choose: (day: string) => void;
}) {
  return (
    <header className={ui.report}>
      <div className={ui.heading}>
        <h2>{kind}実績</h2>
        <select
          aria-label={kind + "日"}
          value={date}
          onChange={(e) => choose(e.target.value)}
        >
          {days.map((day) => (
            <option key={day} value={day}>
              {day} {kind}分
            </option>
          ))}
        </select>
      </div>
    </header>
  );
}

export function Performance({
  data,
  selection,
  choose,
  snapshot,
  openTab,
  sharedDaily,
  budgetStatus,
}: {
  snapshot: number;
  sharedDaily?: boolean;
  budgetStatus?: AdminMetrics["budget_status"];
  openTab: (tab: "原稿") => void;
  data: Insights;
  selection: { day: string; jump?: boolean };
  choose: (day: string) => void;
}) {
  const notice = useRef<HTMLDivElement>(null);
  const [noticesOpen, setNoticesOpen] = useState(false);
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const [stopsOpen, setStopsOpen] = useState(false);
  const [opsOpen, setOpsOpen] = useState(false);

  useEffect(() => {
    if (!selection.jump) return;
    notice.current?.focus({ preventScroll: true });
    notice.current?.scrollIntoView({ block: "start" });
  }, [selection]);

  const date = selection.day;
  const { days } = data;
  const d = days.find((row) => row.day === date) ?? days[days.length - 1];
  if (!d)
    return (
      <section className={ui.report} aria-label="配信実績の空状態">
        <h2>配信実績</h2>
        <p className={ui.note}>
          配信日の記録はまだありません。初回の収集・選定や掲載が実行されると表示されます。
        </p>
      </section>
    );

  const isLatestDay = d.day === days[days.length - 1].day;
  // Note: BE excludes pre-start days for shared_daily; pass operationStartDay: null until API provides it.
  const operationStartDay: string | null = null;
  const showBudgetStatus = budgetStatus != null && sharedDaily !== true;
  const summary = evaluateDaySummary(d, {
    referenceNowMs: snapshot,
    budgetStatus: budgetStatus ?? null,
    sharedDaily: sharedDaily === true,
    isLatestDay,
    hasOpsSection: true,
    hasBudgetSection: showBudgetStatus,
    operationStartDay,
    legacyDisplayNames: names,
  });
  const initialEmpty = isInitialEmptySharedDay(
    days,
    d,
    sharedDaily,
    summary.schedule.publicationMissing || summary.schedule.monitorMissing,
  );
  const showTrend = shouldShowTrend(days, sharedDaily);
  const rates = summarizeRates(d);
  const monitorRate = summarizeMonitorRate(days, snapshot, operationStartDay);
  const todayKey = jstDateKey(snapshot);
  const todayRow =
    summary.schedule.editionRole === "next"
      ? days.find((row) => row.day === todayKey) ?? null
      : null;
  const todayInDays = todayRow ? todayRow.day : null;
  const todaySummary = todayRow
    ? evaluateDaySummary(todayRow, {
        referenceNowMs: snapshot,
        budgetStatus: null,
        sharedDaily: sharedDaily === true,
        isLatestDay: false,
        hasOpsSection: true,
        operationStartDay,
        legacyDisplayNames: names,
      })
    : null;
  const todayCriticalCount = todaySummary
    ? todaySummary.attention.filter((item) => item.severity === "critical").length
    : 0;
  const asOfClock = snapshotClock(snapshot);

  const unconfirmed = summary.schedule.publicationUnconfirmed;
  const explain = unconfirmed ? undefined :
    d.zero_reason || (d.drafts === 0 && !d.published ? firstRunReason(d) : undefined);

  const jumpTo = (target: AttentionTarget) => {
    if (target === "review") {
      openTab("原稿");
      return;
    }
    if (target === "monitor") {
      notice.current?.focus({ preventScroll: true });
      notice.current?.scrollIntoView({ block: "start" });
      return;
    }
    const openDetails = (id: string, setOpen: (open: boolean) => void) => {
      setOpen(true);
      window.requestAnimationFrame(() => {
        const el = document.getElementById(id);
        const summaryEl = el?.querySelector<HTMLElement>(":scope > summary");
        summaryEl?.focus({ preventScroll: true });
        el?.scrollIntoView({ block: "start" });
      });
    };
    if (target === "sources") {
      openDetails("insights-sources", setSourcesOpen);
      return;
    }
    if (target === "ops") {
      openDetails("insights-ops", setOpsOpen);
      return;
    }
    if (target === "budget") {
      const el = document.getElementById("insights-budget");
      el?.focus({ preventScroll: true });
      el?.scrollIntoView({ block: "start" });
      return;
    }
    setStopsOpen(true);
    window.requestAnimationFrame(() => {
      const section = document.getElementById("insights-pipeline");
      const headingEl = section?.querySelector("h3");
      headingEl?.focus({ preventScroll: true });
      section?.scrollIntoView({ block: "start" });
    });
  };

  const integrityText =
    unconfirmed && d.publication_integrity === "MISSING" ? "掲載対象あり・掲載結果は未確認" :
    d.publication_integrity && Object.hasOwn(integrityLabels, d.publication_integrity)
      ? integrityLabels[d.publication_integrity]
      : d.publication_integrity ?? "";
  const pubMetaParts: string[] = [];
  if (d.publication_limit != null) {
    pubMetaParts.push(`上限 ${count(d.publication_limit)}`);
  }
  if (integrityText) {
    pubMetaParts.push(integrityText);
  }

  const preExclusionNote = formatPreExclusionNote(d.received, d.eligible);
  const showReceivedFallback = d.pipeline == null && d.received != null;
  const initialReached = summarizeInitialReachedSources(summary.sources);
  const hasCutoffDiff =
    d.approved != null &&
    d.approved_at_cutoff != null &&
    d.approved !== d.approved_at_cutoff;
  const discoveryStops = validDiscoveryStops(d.discovery_stops);
  const hasSourcesBlock =
    summary.sources.mode !== "none" ||
    Boolean(d.search_counts) ||
    discoveryStops.length > 0;
  const budgetLabel =
    budgetStatus != null && Object.hasOwn(budgetLabels, budgetStatus)
      ? budgetLabels[budgetStatus]
      : budgetStatus ?? "";
  const severityLabel = (severity: "critical" | "warn" | "info") =>
    severity === "critical" ? "要対応" : severity === "info" ? "締切前" : "注意";

  return (
    <section className={ui.report}>
      <ReportHeading
        kind="配信"
        days={days.map((row) => row.day).reverse()}
        date={d.day}
        choose={choose}
      />
      {date && date !== d.day && (
        <p role="status">
          指定した配信日は表示期間外のため、最新の配信分を表示しています。
        </p>
      )}
      {initialEmpty ? (
        <section className={ui.result} aria-label="配信の状況" data-tone="normal">
          <div className={ui.lead}>
            <div aria-live="polite">
              <p className={ui.editionDate}>{d.day} 配信分</p>
              <h3>初日の実績はまだありません</h3>
              <p>初回の収集・選定や掲載が実行されると、ここに結果が表示されます。</p>
            </div>
          </div>
          <dl className={ui.milestones}>
            {summary.milestones.map((m) => (
              <div key={m.label}>
                <dt>{m.label}</dt>
                <dd>{m.value}</dd>
              </div>
            ))}
          </dl>
        </section>
      ) : (
        <>
          <section
            className={ui.result}
            aria-label="配信の状況"
            data-tone={summary.tone}
          >
            <div className={ui.lead}>
              <div aria-live="polite">
                <p className={ui.editionDate}>
                  <span>{d.day} 配信分</span>
                  {asOfClock && <span>（{asOfClock} 時点）</span>}
                  {summary.schedule.editionRole === "next" && (
                    <span className={ui.roleBadge}>次回配信の準備</span>
                  )}
                </p>
                <h3>{summary.headline}</h3>
                {todayInDays && todayCriticalCount > 0 && (
                  <p className={ui.todayAlert}>
                    本日分（{todayInDays}）に要対応が {todayCriticalCount} 件あります。配信日の選択欄から確認してください。
                  </p>
                )}
                {d.awaiting_primary && !summary.headline.includes("一次資料") && (
                  <p>一次資料の確認を待っています。</p>
                )}
                {explain && <p>{explain}</p>}
                {summary.schedule.needsRefresh && (
                  <p>
                    朝の記録が揃っていません。上部の「更新」で確認してください。
                  </p>
                )}
              </div>
            </div>
          </section>

          {summary.actionItems.length > 0 && (
            <section className={ui.attention} aria-label="確認・対応する項目">
              <h3>確認・対応する項目（{summary.actionItems.length}件）</h3>
              <ul className={ui.attentionList}>
                {summary.actionItems.map((item) => {
                  const isMonitorDetail = item.code === "MONITOR_CHECK_REQUIRED";
                  const showJump = item.targetSection && !isMonitorDetail;
                  return (
                    <li
                      key={item.code}
                      className={ui.attentionItem}
                      data-severity={item.severity}
                    >
                      <div
                        className={ui.attentionBody}
                        ref={isMonitorDetail ? notice : undefined}
                        tabIndex={isMonitorDetail ? -1 : undefined}
                        role={isMonitorDetail ? "region" : undefined}
                        aria-label={isMonitorDetail ? `${d.day} 日次処理の詳細` : undefined}
                      >
                        <div className={ui.attentionTitle}>
                          <span className={ui.severityBadge}>
                            {severityLabel(item.severity)}
                          </span>
                          <span>{item.title}</span>
                        </div>
                        <p>{item.reasonCode ? reason(item.reasonCode) : item.detail}</p>
                        {isMonitorDetail &&
                          d.pipeline &&
                          (d.pipeline.generation_hold > 0 || d.pipeline.check_error > 0) && (
                            <p className={ui.monitorDetailCounts}>
                              {d.pipeline.generation_hold > 0 && (
                                <span>
                                  {PIPELINE_LABELS.generation_hold}{" "}
                                  {count(d.pipeline.generation_hold)}
                                </span>
                              )}
                              {d.pipeline.check_error > 0 && (
                                <span>
                                  {PIPELINE_LABELS.check_error}{" "}
                                  {count(d.pipeline.check_error)}
                                </span>
                              )}
                            </p>
                          )}
                      </div>
                      {showJump && (
                        <button
                          type="button"
                          className={ui.attentionJump}
                          onClick={() => jumpTo(item.targetSection!)}
                        >
                          {targetLabels[item.targetSection!]}
                        </button>
                      )}
                    </li>
                  );
                })}
              </ul>
            </section>
          )}

          {summary.noticeItems.length > 0 && (
            <details
              id="insights-notices"
              className={ui.notices}
              open={noticesOpen}
              onToggle={(e) => setNoticesOpen(e.currentTarget.open)}
            >
              <summary>
                お知らせ（{summary.noticeItems.length}件・取得見送りや未記録の情報源）
              </summary>
              <ul className={ui.noticeList}>
                {summary.noticeItems.map((item) => (
                  <li key={item.code} className={ui.noticeItem}>
                    <div className={ui.attentionBody}>
                      <div className={ui.noticeTitle}>{item.title}</div>
                      <p>{item.reasonCode ? reason(item.reasonCode) : item.detail}</p>
                    </div>
                    {item.targetSection && (
                      <button
                        type="button"
                        className={ui.attentionJump}
                        onClick={() => jumpTo(item.targetSection!)}
                      >
                        {targetLabels[item.targetSection]}
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            </details>
          )}

          <div key={d.day} className={ui.diagnostics}>
            <section className={ui.flowSection} aria-label="記事の流れ">
              <h2 className={ui.sectionTitle}>記事の流れ</h2>

              <section id="insights-stage-collect" className={ui.stageSection} aria-label="収集">
                <h3 className={ui.stageHeading}>① 収集</h3>
                {hasSourcesBlock ? (
                  <SourceOutcomes
                    d={d}
                    sources={summary.sources}
                    discoveryStops={discoveryStops}
                    open={sourcesOpen}
                    onOpenChange={setSourcesOpen}
                  />
                ) : (
                  <p className={ui.note}>情報源ごとの取得記録はありません。</p>
                )}
                {preExclusionNote && <p className={ui.note}>{preExclusionNote}</p>}
                {!preExclusionNote && showReceivedFallback && (
                  <p className={ui.note}>
                    選定前の素材（論文・利用可能なニュース）　{count(d.received)}
                  </p>
                )}
              </section>

              <StageReport
                d={d}
                stopsOpen={stopsOpen}
                onStopsOpenChange={setStopsOpen}
              />

              <section
                id="insights-stage-review"
                className={ui.stageSection}
                aria-label="確認・承認の状況"
              >
                <div className={ui.stageHeader}>
                  <h3 className={ui.stageHeading}>③ 確認・承認（運営）</h3>
                  <span className={ui.stageHint}>この配信分の現在値（再開・補完を含む）</span>
                </div>
                <dl className={ui.reviewGrid}>
                  <div>
                    <dt>確認待ち</dt>
                    <dd>{count(d.pending)}</dd>
                  </div>
                  <div>
                    <dt>承認済み（掲載済みを含む）</dt>
                    <dd>{count(d.approved)}</dd>
                  </div>
                  {d.drafts != null && (
                    <div>
                      <dt>この配信分の原稿</dt>
                      <dd>{count(d.drafts)}</dd>
                    </div>
                  )}
                </dl>
                {initialReached.kind !== "hidden" && (
                  <div id="insights-initial-reached" className={ui.reachedBlock}>
                    <h4 className={ui.reachedHeading}>
                      初回に確認待ちになった原稿の情報源（重複あり）
                    </h4>
                    {initialReached.kind === "unmeasured" ? (
                      <p className={ui.reachedUnmeasured}>未測定</p>
                    ) : (
                      <ul className={ui.reachedList}>
                        {initialReached.items.map((item) => (
                          <li key={item.sourceId} className={ui.reachedItem}>
                            <span className={ui.reachedName}>{item.displayName}</span>
                            <span className={ui.reachedCount}>{count(item.reached)}</span>
                          </li>
                        ))}
                        {initialReached.hasUnmeasuredAcquired && (
                          <li className={ui.reachedPartialNote}>一部未測定</li>
                        )}
                      </ul>
                    )}
                    <p className={ui.note}>
                      発見経路別の初回実績です（現在値・「② 選定・生成・照合（AI）」の照合通過数・根拠出典の内訳ではなく、経路間で合算しません）。
                    </p>
                  </div>
                )}
                {hasCutoffDiff && (
                  <p className={ui.note}>
                    06:45 締切時の承認（{count(d.approved_at_cutoff)}）と現在の承認済み（
                    {count(d.approved)}）に差があります（締切後の承認・取り下げ等）。
                  </p>
                )}
                {d.fact_replay && (
                  <p className={ui.note}>
                    補完分（当日の原稿・承認・朝の掲載に含む／二重加算しません）：原稿{" "}
                    {count(d.fact_replay.drafts)}・承認済み {count(d.fact_replay.approved)}・
                    朝の掲載 {d.fact_replay.published !== null ? count(d.fact_replay.published)
                      : d.published !== null ? "未確定" : summary.schedule.publicationLabel}。初回集計には含みません。
                  </p>
                )}
              </section>

              <section
                id="insights-stage-publish"
                className={ui.stageSection}
                aria-label="掲載と監視"
              >
                <h3 className={ui.stageHeading}>④ 掲載と監視</h3>
                <dl className={ui.timeline}>
                  {summary.milestones.map((m) => (
                    <div key={m.key}>
                      <dt>{m.label}</dt>
                      <dd>
                        {m.key === "published" && pubMetaParts.length > 0
                          ? `${m.value}（${pubMetaParts.join("・")}）`
                          : m.value}
                      </dd>
                    </div>
                  ))}
                  <div>
                    <dt>現在公開中</dt>
                    <dd>{visibleSummary(d, summary.schedule)}</dd>
                  </div>
                </dl>
              </section>
            </section>

            <details
              id="insights-ops"
              className={ui.opsDetails}
              open={opsOpen}
              onToggle={(e) => setOpsOpen(e.currentTarget.open)}
            >
              <summary>
                <span className={ui.opsSummaryRow}>
                  <span>確認の手間と費用</span>
                  <span className={ui.opsSummary}>
                    確認時間 {d.seconds == null ? "未測定" : duration(d.seconds)}・推論費用（推定）{" "}
                    {money(d.cost ?? null)}
                  </span>
                </span>
              </summary>
              <div className={ui.split}>
                <Pairs
                  rows={[
                    ["確認した原稿", count(rates.reviewed)],
                    ["原稿・設問の修正率", rates.editRateLabel],
                    ["設問承認率", rates.questionApprovalRateLabel],
                  ]}
                />
                <Pairs
                  rows={[
                    [
                      "確認時間",
                      d.seconds == null ? "未測定" : duration(d.seconds),
                    ],
                    ["配信分の推論費用", money(d.cost ?? null)],
                    [
                      "掲載1件あたり",
                      d.published && d.cost != null
                        ? money(d.cost / d.published)
                        : unconfirmed ? "未確定" : "未測定",
                    ],
                  ]}
                />
              </div>
              <p className={ui.note}>
                確認した原稿は差し戻し後に確認待ちと重複し得るため、合算しません。確認時間は保存した操作の合計です。推論費用は失敗を含む配信分の推定額です。精算待ちの間は未確定です。
              </p>
            </details>
          </div>
        </>
      )}

      {(showTrend || showBudgetStatus) && (
        <>
          <div className={ui.scopeDivider}>
            <span>ここから下は、選択中の配信分に限らない数字</span>
          </div>
          <section
            className={ui.overallSection}
            aria-label={showTrend ? "全体の推移" : "本日の予算状態"}
          >
            <h2>
              {showTrend
                ? sharedDaily && days.length < 7
                  ? `開始からの配信日（${days.length}日）`
                  : "直近の7配信日"
                : "本日の予算状態"}
            </h2>
            {showTrend && (
              <p className={ui.note}>
                全期間の現在公開中　{data.visible_total.toLocaleString("ja-JP")} 件　　
                日次監視の正常率　{monitorRate.label}
              </p>
            )}
            {showBudgetStatus && (
              <p id="insights-budget" tabIndex={-1} className={ui.budgetLine}>
                本日（実日付）の予算状態：<strong>{budgetLabel}</strong>
                （日額上限は日本時間の予約日で集計するため、配信分費用とは直接比較しません）
              </p>
            )}
            {showTrend && (
              <Trend
                days={days}
                sharedDaily={sharedDaily}
                referenceNowMs={snapshot}
                operationStartDay={operationStartDay}
              />
            )}
          </section>
        </>
      )}
    </section>
  );
}

function Results({ title, m }: { title: string; m: Matrix }) {
  const r = scores(m);
  return (
    <section className={ui.group}>
      <h3>{title}</h3>
      <Pairs
        rows={[
          ["判定数", r.count + " 件"],
          ["一致率", r.agreement],
          ["誤り検出率", r.recall],
          ["見逃し率", r.missed],
          ["誤保留率", r.falsePositive],
        ]}
      />
    </section>
  );
}

export function Quality({ data }: { data: Insights }) {
  const q = data.quality,
    r = scores(q);
  const edits = Object.entries(q.field_counts).sort((a, b) => b[1] - a[1]);
  return (
    <section className={ui.report}>
      <CheckSummary days={data.days} />
      <h2>照合AIと人の判定</h2>
      <p className={ui.note}>
        直近7配信日で人が事実確認した原稿 {r.count} 件。承認や却下だけの原稿は含みません。
      </p>
      <div className={ui.split}>
        <table className={ui.matrix}>
          <caption>判定の内訳（件）</caption>
          <thead>
            <tr>
              <th scope="col">照合結果</th>
              <th scope="col">人が誤りあり</th>
              <th scope="col">人が誤りなし</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <th scope="row">AI保留</th>
              <td>
                {q.tp}
                <small>検出</small>
              </td>
              <td>
                {q.fp}
                <small>誤保留</small>
              </td>
            </tr>
            <tr>
              <th scope="row">AI通過</th>
              <td>
                {q.fn}
                <small>見逃し</small>
              </td>
              <td>
                {q.tn}
                <small>一致</small>
              </td>
            </tr>
          </tbody>
        </table>
        <Results title="判定した全原稿" m={q} />
      </div>
      <p className={ui.note}>
        人が誤りありとした原稿を基準に検出率と見逃し率を、誤りなしとした原稿を基準に誤保留率を算出します。設問だけの変更は同じ原稿として扱い、原稿の版ごとに最後の有効判定を採用し、分母が0なら未測定です。
      </p>
      <h2>原稿の修正前後</h2>
      <p className={ui.note}>
        同じ記事で初稿と修正後の両方を判定したものは {q.paired.count}{" "}
        件です。修正が複数回あるときは最後に判定した版と比べます。
      </p>
      {q.paired.count > 0 && (
        <Pairs
          rows={[
            ["誤りを解消", q.paired.fixed + " 件"],
            ["誤りが残った", q.paired.persistent + " 件"],
            ["修正後に誤りが発生", q.paired.introduced + " 件"],
            [
              "両方とも誤りなし",
              q.paired.count - q.paired.fixed - q.paired.persistent - q.paired.introduced + " 件",
            ],
          ]}
        />
      )}
      <p className={ui.note}>
        以下は片方だけ判定した原稿も含みます。対象が異なるため、率の差だけでは改善の効果を判断できません。
      </p>
      <div className={ui.split}>
        <Results title="初稿" m={q.before} />
        <Results title="修正後の各版" m={q.after} />
      </div>
      <h2>照合モデルと指示文の版別</h2>
      {Object.keys(q.profiles).length === 0 && (
        <p className={ui.note}>判定が記録されると版ごとの結果を表示します。</p>
      )}
      <div className={ui.split}>
        {Object.entries(q.profiles).map(([name, m]) => (
          <Results
            key={name}
            title={name.replace(/([a-f0-9]{10})[a-f0-9]{54}$/, "$1")}
            m={m}
          />
        ))}
      </div>
      <h2>修正した箇所</h2>
      <p className={ui.note}>
        保存した編集 {q.edits} 回　／　確認時間{" "}
        {q.measured ? duration(q.seconds) : "未測定"}（{q.measured} 操作）
      </p>
      <Pairs rows={edits.map(([name, n]) => [fields[name] ?? name, n + " 回"])} />
    </section>
  );
}
