"use client";

import { useEffect, useRef, useState } from "react";
import { scores, type Matrix } from "./scores";
import { duration } from "./review";
import { names, reason } from "./discovery";
import { firstRunReason } from "./edition";
import {
  evaluateDaySummary,
  jstDateKey,
  summarizeMonitorRate,
  summarizePipeline,
  summarizeRates,
  type AttentionTarget,
  type NormalizedSourceOutcomes,
} from "./insights-eval";
import {
  isInitialEmptySharedDay,
  shouldShowTrend,
  validDiscoveryStops,
  type AdminDay,
  type AdminInsights,
  type AdminMetrics,
  type AdminPipeline,
} from "./insights-model";
import { Trend } from "./trend";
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
const visibleSummary = (d: Day, publicationMissing: boolean) => {
  if (d.visible == null) return publicationMissing ? "記録なし" : "配信・追加なし";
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

function StageReport({ d }: { d: Day }) {
  const summary = summarizePipeline(d.pipeline);
  const pending = d.state === "RUNNING" || d.state === "WAITING";
  const hasIntakeCounts = d.received != null || d.eligible != null || d.related != null;
  const intakePairs: [string, string][] = [
    ["選定前の素材（論文・利用可能な製品発表）", count(d.received)],
    ["除外後の選定対象", count(d.eligible)],
    ["講義との関連あり・既存原稿", count(d.related)],
  ];
  return (
    <section id="insights-pipeline" className={ui.group} aria-label="選定と照合の内訳">
      <h3 tabIndex={-1}>選定と照合の内訳</h3>
      {!summary ? (
        <>
          <p className={ui.note}>
            {pending
              ? "選定・照合の内訳は処理が終わると表示されます。"
              : "この配信日には選定・照合の内訳が記録されていません。"}
          </p>
          {hasIntakeCounts && <Pairs rows={intakePairs} />}
        </>
      ) : (
        <>
          <dl className={ui.flowGrid}>
            <div>
              <dt>今回の選定対象</dt>
              <dd>{count(summary.selectedTotal)}</dd>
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
          <div className={ui.steps}>
            <div>
              {summary.stops.length ? (
                <Pairs rows={summary.stops.map((s) => [s.label, count(s.count)])} />
              ) : (
                <p className={ui.note}>
                  {summary.selectedTotal
                    ? "全件が照合を通過しました。"
                    : "新たに選定した素材はありません。"}
                </p>
              )}
            </div>
            <div>
              <Pairs rows={intakePairs} />
            </div>
          </div>
          {d.pipeline && d.pipeline.generation_hold > 0 && (
            <p className={ui.note}>
              生成保留の内訳　
              {d.generation_summary ?? "この配信日の詳しい理由は記録から確認できません。"}
            </p>
          )}
          {d.pipeline && d.pipeline.check_error > 0 && (
            <p className={ui.note}>
              照合・再修正が未完了の内訳　
              {d.check_error_summary ?? "この配信日の詳しい理由は記録から確認できません。"}
            </p>
          )}
          {d.pipeline && d.pipeline.validation_hold > 0 && (
            <p className={ui.note}>
              機械検査の内訳　
              {d.validation_summary ?? "この配信日の詳しい理由は記録から確認できません。"}
            </p>
          )}
          <p className={ui.note}>
            自動修正を試みた原稿 {summary.repaired} 件（うち通過 {summary.repairedPassed} 件）。
            処理開始時の既存原稿 {summary.previous} 件は上の内訳に含みません。
          </p>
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
            ["照合AIが指摘", count(sum("judge_hold"))],
            ["プログラムの検査で保留", count(sum("validation_hold"))],
            ["照合・再修正が未完了", count(sum("check_error"))],
          ]}
        />
      </div>
    </section>
  );
}

export function ReaderUsage({
  views,
  answers,
  early,
  sharedDaily,
}: {
  views: number;
  answers: number;
  early?: boolean;
  sharedDaily?: boolean;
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
    </section>
  );
}

function SourceOutcomes({
  d,
  sources,
}: {
  d: Day;
  sources: NormalizedSourceOutcomes;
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

  if (sources.mode === "none" && searchRows.length === 0) return null;

  return (
    <section id="insights-sources" className={ui.sources} aria-label="情報源別の取得結果">
      <h3 tabIndex={-1}>情報源別の取得結果</h3>
      {sources.mode === "unrecorded" && (
        <p className={ui.note}>旧記録のため、当日有効な情報源の一覧を確認できません。</p>
      )}
      {sources.mode === "structured" && sources.items.length === 0 && (
        <p className={ui.note}>この配信日に有効な情報源はありませんでした。</p>
      )}
      {sources.items.length > 0 && (
        <>
          <ul className={ui.sourceList}>
            {sources.items.map((row) => {
              const countText =
                row.count === null
                  ? ""
                  : row.sourceId === "durability" && row.unitLabel === ""
                    ? "全期間 " +
                      count(row.count) +
                      (row.datedCount !== null
                        ? "　直近 " + count(row.datedCount)
                        : "")
                    : (row.unitLabel ? row.unitLabel + " " : "") + count(row.count);
              const datedText =
                row.unitLabel !== "" && row.datedCount !== null
                  ? `日付確認済み ${count(row.datedCount)}`
                  : "";
              const reachedText =
                sources.mode === "structured"
                  ? `確認待ち到達 ${row.reached === null ? "未測定" : "原稿 " + count(row.reached)}`
                  : "";
              const reasonText = row.reasonCode ? reason(row.reasonCode) : "";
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
                    {reachedText && <span>{reachedText}</span>}
                  </span>
                  {reasonText && <span className={ui.sourceMeta}>{reasonText}</span>}
                </li>
              );
            })}
          </ul>
          <p className={ui.note}>
            {sources.mode === "structured"
              ? "取得件数は各情報源の単位（論文・モデル・検索結果・更新項目）で集計しています。確認待ち到達（原稿単位）は複数経路に重複する原稿を含むため、経路間で合算しません。"
              : "各情報源の取得件数には、ほかの情報源と重複する候補も含みます。"}
            {sources.mode === "legacy" && sources.unrecordedStructured && (
              <>　旧記録のため、経路別の確認待ち到達数や一部経路の内訳は記録されていません。</>
            )}
          </p>
        </>
      )}
      {searchRows.length > 0 && (
        <details>
          <summary>Web検索の操作詳細</summary>
          <Pairs rows={searchRows} />
        </details>
      )}
    </section>
  );
}

function Intake({ d }: { d: Day }) {
  const f = d.funnel;
  const old = d.discovery;
  const reasons = validDiscoveryStops(d.discovery_stops);
  if (!f && !old && !reasons.length) return null;
  // Older editions carry eligible as discovery.evidence. It is not proof of source availability.
  const legacy = old && f?.fetched == null && f?.evidence == null;
  const flow: [string, number | null][] =
    f && !legacy
      ? [
          ["各情報源の取得数（重複含む）", f.fetched],
          ...(f.in_window != null && f.in_window !== f.fetched
            ? [["対象期間内", f.in_window] as [string, number]]
            : []),
          ["統合後の候補", f.merged],
          ["出典資料を確認できた候補", f.evidence],
          ["鮮度の条件を満たす候補", f.fresh],
          ["生成して照合に進んだ原稿", f.generated],
          ["照合結果あり（保留含む）", f.checked],
          ["確認待ちに到達した原稿", f.drafted],
        ]
      : old
        ? [
            ["統合後の候補", old.merged],
            ["日時条件を確認", old.fresh],
            ["選定対象", old.evidence],
            ["確認待ちに到達した原稿", old.drafted],
          ]
        : [];
  const stop = flow.findIndex(
    ([, n], i) => n === 0 && i > 0 && (flow[i - 1][1] ?? 0) > 0,
  );
  const tail =
    stop >= 0 && flow.slice(stop + 1).every(([, n]) => n === 0)
      ? flow.length - stop - 1
      : 0;
  const labels: Record<string, string> = {
    "Hub・その他の新着を確認": "Hubの新着・出典資料待ち（その他）",
    "Hub・登録企業の新着を確認": "Hubの新着・出典資料待ち（登録企業候補）",
    "Hub・既出または初検出の対象外": "Hubで確認済み、または新着の対象外",
    "公式リンク候補・資料の確認待ち": "公式リンク候補あり・資料の確認待ち",
  };
  const rows = (from: number, to: number) => (
    <dl className={ui.sequence}>
      {flow.slice(from, to).map(([label, n], i) => (
        <div key={label} data-stop={i + from === stop}>
          <dt>{label}</dt>
          <dd>{count(n)}</dd>
        </div>
      ))}
    </dl>
  );
  const reasonRows = (list: [string, number][]) => (
    <Pairs rows={list.map(([label, n]) => [labels[label] ?? label, count(n)])} />
  );
  return (
    <section className={ui.intake} aria-label="初回集計">
      <div>
        <h3>収集から原稿作成まで</h3>
        {rows(0, flow.length - tail)}
        {tail > 0 && (
          <details>
            <summary>以降の{tail}工程はすべて0件</summary>
            {rows(flow.length - tail, flow.length)}
          </details>
        )}
      </div>
      {!!reasons.length && (
        <div>
          <h3>原稿に進まなかった理由</h3>
          {reasonRows(reasons.slice(0, 3))}
          {reasons.length > 3 && (
            <details>
              <summary>ほかの理由を表示（{reasons.length - 3}項目）</summary>
              {reasonRows(reasons.slice(3))}
            </details>
          )}
        </div>
      )}
      <p className={ui.note}>
        初回集計のみ。確認待ちに進んだ後の承認・却下で件数は変わりません。
      </p>
    </section>
  );
}

const targetLabels: Record<AttentionTarget, string> = {
  sources: "情報源へ",
  pipeline: "内訳へ",
  ops: "費用・詳細へ",
  monitor: "監視詳細へ",
  review: "原稿へ",
};

const snapshotClock = (ms: number): string | null => {
  if (!Number.isFinite(ms)) return null;
  const iso = new Date(ms + 9 * 3600_000).toISOString();
  return `${Number(iso.slice(5, 7))}/${Number(iso.slice(8, 10))} ${iso.slice(11, 16)}`;
};

export function ReportHeading({
  kind,
  days,
  date,
  choose,
}: {
  kind: "配信" | "収集";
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
  showSources,
  sharedDaily,
  budgetStatus,
  onRefresh,
}: {
  snapshot: number;
  sharedDaily?: boolean;
  budgetStatus?: AdminMetrics["budget_status"];
  onRefresh?: () => void;
  openTab: (tab: "原稿" | "情報源") => void;
  showSources: boolean;
  data: Insights;
  selection: { day: string; jump?: boolean };
  choose: (day: string) => void;
}) {
  const notice = useRef<HTMLDivElement>(null);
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
  const summary = evaluateDaySummary(d, {
    referenceNowMs: snapshot,
    budgetStatus: budgetStatus ?? null,
    sharedDaily: sharedDaily === true,
    isLatestDay,
    hasOpsSection: true,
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
  const reached = d.funnel?.drafted ?? d.discovery?.drafted ?? null;
  const hasIntake = !!(
    d.funnel ||
    d.discovery ||
    validDiscoveryStops(d.discovery_stops).length > 0
  );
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

  const explain =
    d.zero_reason || (d.drafts === 0 && !d.published ? firstRunReason(d) : undefined);
  const tabLink = d.drafts
    ? "原稿"
    : showSources &&
        (d.awaiting_primary || validDiscoveryStops(d.discovery_stops).length > 0)
      ? "情報源"
      : null;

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
    if (target === "ops") {
      setOpsOpen(true);
      window.requestAnimationFrame(() => {
        const el = document.getElementById("insights-ops");
        const headingEl = el?.querySelector("summary");
        headingEl?.focus({ preventScroll: true });
        el?.scrollIntoView({ block: "start" });
      });
      return;
    }
    const id = target === "sources" ? "insights-sources" : "insights-pipeline";
    const section = document.getElementById(id);
    const headingEl = section?.querySelector("h3");
    headingEl?.focus({ preventScroll: true });
    section?.scrollIntoView({ block: "start" });
  };

  const pendingSubParts: string[] = [];
  if (d.drafts != null) {
    pendingSubParts.push(`原稿総数 ${count(d.drafts)}`);
  }
  if (d.funnel || d.discovery || reached != null) {
    pendingSubParts.push(`初回到達 ${count(reached)}`);
  }
  if (rates.reviewed != null) {
    pendingSubParts.push(`確認済み ${count(rates.reviewed)}`);
  }
  const approvedSubParts: string[] = [];
  if (d.approved_at_cutoff != null) {
    approvedSubParts.push(`6:45締切内 ${count(d.approved_at_cutoff)}`);
  }
  if (d.publication_limit != null) {
    approvedSubParts.push(`掲載上限 ${count(d.publication_limit)}`);
  }
  const integrityText =
    d.publication_integrity && Object.hasOwn(integrityLabels, d.publication_integrity)
      ? integrityLabels[d.publication_integrity]
      : d.publication_integrity ?? "";

  const showBudgetStatus =
    budgetStatus != null && isLatestDay && sharedDaily !== true;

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
                {d.awaiting_primary && !summary.headline.includes("一次資料") && (
                  <p>一次資料の確認を待っています。</p>
                )}
                {explain && <p>{explain}</p>}
                {summary.schedule.needsRefresh && (
                  <p>
                    朝の記録が揃っていません。「最新の結果を取得」または上部の「更新」で確認してください。
                  </p>
                )}
              </div>
              <div className={ui.leadActions}>
                {todayInDays && (
                  <button
                    type="button"
                    data-alert={todayCriticalCount > 0 ? "critical" : undefined}
                    onClick={() => choose(todayInDays)}
                  >
                    本日分（{todayInDays}）を見る
                    {todayCriticalCount > 0 && `（要対応 ${todayCriticalCount}件）`}
                  </button>
                )}
                {summary.schedule.needsRefresh && onRefresh && (
                  <button type="button" onClick={onRefresh}>
                    最新の結果を取得
                  </button>
                )}
                {tabLink && (
                  <button type="button" onClick={() => openTab(tabLink)}>
                    {tabLink === "原稿" ? "原稿一覧へ" : "情報源へ"} →
                  </button>
                )}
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

          {d.monitor === "CHECK_REQUIRED" && (
            <div
              className={ui.monitorNotice}
              tabIndex={-1}
              ref={notice}
              role="region"
              aria-label={`${d.day} 日次処理の詳細`}
            >
              <strong>
                {d.day} 配信分　
                {d.monitor_note ?? "朝の監視で確認が必要な項目がありました。"}
              </strong>
              {d.pipeline &&
                (d.pipeline.generation_hold > 0 || d.pipeline.check_error > 0) && (
                  <div>
                    {d.pipeline.generation_hold > 0 && (
                      <span>生成保留 {count(d.pipeline.generation_hold)}　</span>
                    )}
                    {d.pipeline.check_error > 0 && (
                      <span>照合・再修正が未完了 {count(d.pipeline.check_error)}</span>
                    )}
                  </div>
                )}
            </div>
          )}

          {summary.attention.length > 0 && (
            <section className={ui.attention} aria-label="要確認の項目">
              <h3>要確認の項目（{summary.attention.length}件）</h3>
              <ul className={ui.attentionList}>
                {summary.attention.map((item) => (
                  <li
                    key={item.code}
                    className={ui.attentionItem}
                    data-severity={item.severity}
                  >
                    <div className={ui.attentionBody}>
                      <div className={ui.attentionTitle}>
                        <span className={ui.severityBadge}>
                          {item.severity === "critical" ? "要対応" : "注意"}
                        </span>
                        <span>{item.title}</span>
                      </div>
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
            </section>
          )}

          <dl className={ui.kpis} aria-label="当日の主要指標">
            <div>
              <dt>確認待ち（現在）</dt>
              <dd>{count(d.pending)}</dd>
              {pendingSubParts.length > 0 && (
                <dd className={ui.kpiSub}>{pendingSubParts.join("・")}</dd>
              )}
            </div>
            <div>
              <dt>承認済み（現在）</dt>
              <dd>{count(d.approved)}</dd>
              {approvedSubParts.length > 0 && (
                <dd className={ui.kpiSub}>{approvedSubParts.join("・")}</dd>
              )}
            </div>
            <div>
              <dt>朝の掲載</dt>
              <dd>{summary.schedule.publicationLabel}</dd>
              {integrityText && (
                <dd className={ui.kpiSub}>{integrityText}</dd>
              )}
            </div>
            <div>
              <dt>現在公開中</dt>
              <dd>{visibleSummary(d, summary.schedule.publicationMissing)}</dd>
            </div>
          </dl>

          {d.fact_replay && (
            <p className={ui.note}>
              うち補完分　原稿 {count(d.fact_replay.drafts)}　承認済み{" "}
              {count(d.fact_replay.approved)}　朝の掲載{" "}
              {count(d.fact_replay.published)}。初回集計には含みません。
            </p>
          )}

          <div key={d.day} className={ui.diagnostics}>
            <SourceOutcomes d={d} sources={summary.sources} />
            <StageReport d={d} />
            {hasIntake && (
              <details>
                <summary>参考：製品ニュース探索の詳細（別集計）</summary>
                <Intake d={d} />
              </details>
            )}
            <details
              id="insights-ops"
              open={opsOpen}
              onToggle={(e) => setOpsOpen(e.currentTarget.open)}
            >
              <summary>確認時間・修正率・推論費用</summary>
              <div className={ui.split}>
                <Pairs
                  rows={[
                    ["保留", count(d.held)],
                    ["確認済み原稿", count(rates.reviewed)],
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
                        : "未測定",
                    ],
                    ...(showBudgetStatus
                      ? [
                          [
                            "本日（実日付）の予算状態",
                            Object.hasOwn(budgetLabels, budgetStatus)
                              ? budgetLabels[budgetStatus]
                              : budgetStatus,
                          ] as [string, string],
                        ]
                      : []),
                  ]}
                />
              </div>
              <p className={ui.note}>
                確認時間は保存した操作の合計です。推論費用は失敗を含む配信分の推定額です。精算待ちの間は未確定です。日額上限は日本時間の予約日で集計するため、配信分費用とは直接比較しません。
              </p>
            </details>
          </div>
        </>
      )}

      {showTrend && (
        <>
          <h2>
            {sharedDaily && days.length < 7
              ? `開始からの配信日（${days.length}日）`
              : "直近の7配信日"}
          </h2>
          <p className={ui.note}>
            全期間の現在公開中　{data.visible_total.toLocaleString("ja-JP")} 件　　
            日次監視の正常率　{monitorRate.label}
          </p>
          <Trend
            days={days}
            sharedDaily={sharedDaily}
            referenceNowMs={snapshot}
            operationStartDay={operationStartDay}
          />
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
