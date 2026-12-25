import type { AdminDay, AdminPipeline, AdminRouteOutcome, TrendMetricKey } from "./insights-model";

export type DayState = "RUNNING" | "WAITING" | "DONE" | "PARTIAL" | "FAILED" | null;
export type MonitorState = "OK" | "CHECK_REQUIRED" | null;
export type PublicationIntegrity =
  | "OK"
  | "PARTIAL"
  | "MISSING"
  | "UNAPPROVED"
  | "MISMATCH"
  | "UNKNOWN"
  | null;
export type BudgetStatus = "OK" | "AT_LIMIT" | "EXCEEDED" | "UNKNOWN" | null;
export type SourceOutcomeStatus =
  | "DONE"
  | "EMPTY"
  | "PARTIAL"
  | "HELD"
  | "FAILED"
  | "PENDING"
  | "NOT_RUN"
  | "UNRECORDED";

export type SourceOutcome = {
  source_id: string;
  display_name: string;
  status: SourceOutcomeStatus | (string & {});
  count: number | null;
  unit: string;
  reached: number | null;
  dated_count: number | null;
  reason_code: string | null;
};

export type ArticleEvidenceSource = {
  display_name: string;
  url: string | null;
  fact_indices: number[];
};

export type InsightsEvalDay = Omit<AdminDay, "state" | "monitor"> & {
  state: string | null;
  monitor: string | null;
  updated_at?: string | null;
  pending?: number | null;
  reviewed?: number | null;
  reviewed_edited?: number | null;
  approved_at_cutoff?: number | null;
  publishable_at_release?: number | null;
  publication_limit?: number | null;
  publication_integrity?: string | null;
  source_outcomes?: readonly SourceOutcome[] | null;
};

export type Severity = "critical" | "warn";
export type SourceSeverity = "critical" | "warn" | "normal";
export type BannerTone = "critical" | "warn" | "success" | "normal";
export type EditionRole = "today" | "next" | "past" | "unknown";
export type AttentionTarget = "sources" | "pipeline" | "ops" | "review";

export type RateSummary = {
  ratio: number;
  numerator: number;
  denominator: number;
  label: string;
};

export type ScheduleEvaluation = {
  editionRole: EditionRole;
  isCutoffPassed: boolean;
  isBeforeRelease: boolean;
  isBeforeMonitor: boolean;
  isMissingConfirmed: boolean;
  publicationMissing: boolean;
  monitorMissing: boolean;
  publicationLabel: string;
  monitorLabel: string;
  needsRefresh: boolean;
};

export type PipelineSummary = {
  selectedTotal: number;
  generatedForCheck: number;
  generatedLabel: "原稿を生成して照合へ";
  passed: number;
  stops: { label: string; count: number }[];
  repaired: number;
  repairedPassed: number;
  previous: number;
};

export type NormalizedSourceItem = {
  sourceId: string;
  displayName: string;
  status: string;
  statusLabel: string;
  severity: SourceSeverity;
  count: number | null;
  unit: string;
  reached: number | null;
  datedCount: number | null;
  reasonCode: string | null;
};

export type NormalizedSourceOutcomes = {
  mode: "structured" | "unrecorded" | "legacy" | "none";
  items: NormalizedSourceItem[];
};

export type AttentionItem = {
  code: string;
  severity: Severity;
  title: string;
  detail: string;
  targetSection?: AttentionTarget;
};

export type MilestoneItem = {
  label: string;
  value: string;
};

export type DaySummaryEvaluation = {
  schedule: ScheduleEvaluation;
  attention: AttentionItem[];
  tone: BannerTone;
  headline: string;
  milestones: MilestoneItem[];
};

export type TrendCellClassification =
  | { kind: "value"; value: number }
  | { kind: "before"; label: "掲載前" }
  | { kind: "waiting"; label: "待ち" }
  | { kind: "missing"; label: "欠測" }
  | { kind: "unmeasured"; label: "—" };

export type ResolvedDiscoverySource = {
  id: string;
  label: string;
};

export type ResolvedEvidenceSource = {
  displayName: string;
  url: string | null;
  factIndices: number[];
};

export type ArticleProvenance = {
  discoverySources: ResolvedDiscoverySource[] | null;
  evidenceSources: ResolvedEvidenceSource[] | null;
};

const JST_OFFSET_MS = 9 * 3600_000;
const DAY_MS = 86_400_000;
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

const DAY_STATE_LABELS: Record<string, string> = {
  RUNNING: "処理中",
  WAITING: "再開待ち",
  DONE: "完了",
  PARTIAL: "一部未完了",
  FAILED: "失敗",
};

const MONITOR_STATE_LABELS: Record<string, string> = {
  OK: "正常終了",
  CHECK_REQUIRED: "要確認",
};

const SOURCE_STATUS_META: Record<string, { label: string; severity: SourceSeverity }> = {
  DONE: { label: "取得済み", severity: "normal" },
  EMPTY: { label: "該当なし", severity: "normal" },
  PARTIAL: { label: "一部取得", severity: "warn" },
  HELD: { label: "保留", severity: "warn" },
  FAILED: { label: "取得失敗", severity: "critical" },
  PENDING: { label: "待機中", severity: "normal" },
  NOT_RUN: { label: "未実行", severity: "normal" },
  UNRECORDED: { label: "未記録", severity: "warn" },
};

const parseIsoMs = (value?: string | null): number | null => {
  if (typeof value !== "string" || value.length === 0) return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
};

const parseDayBoundaryMs = (day: string, clock: string): number | null => {
  if (!ISO_DATE_RE.test(day)) return null;
  const parsed = Date.parse(`${day}T${clock}+09:00`);
  return Number.isFinite(parsed) ? parsed : null;
};

const monitorStatusLabel = (monitor: string): string =>
  MONITOR_STATE_LABELS[monitor] ?? (monitor || "記録なし");

const dayStateLabel = (state?: string | null): string =>
  state ? DAY_STATE_LABELS[state] ?? state : "未実行";

const isValidHttpUrl = (value: string | null): value is string => {
  if (typeof value !== "string" || value.length === 0) return false;
  try {
    const parsed = new URL(value);
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
};

const formatRatio = (numerator: number, denominator: number): RateSummary => ({
  ratio: numerator / denominator,
  numerator,
  denominator,
  label: `${((100 * numerator) / denominator).toFixed(1)}%（${numerator}/${denominator}）`,
});

export function jstDateKey(ms: number): string {
  if (!Number.isFinite(ms)) return "";
  return new Date(ms + JST_OFFSET_MS).toISOString().slice(0, 10);
}

export function resolveReferenceNowMs(
  desk: { server_now?: string | null; manual_now?: string | null; shared_daily?: boolean },
  fallbackSnapshotMs?: number,
): number | null {
  if (desk.shared_daily === true) {
    return parseIsoMs(desk.manual_now);
  }
  const serverNow = parseIsoMs(desk.server_now);
  if (serverNow !== null) return serverNow;
  return typeof fallbackSnapshotMs === "number" && Number.isFinite(fallbackSnapshotMs)
    ? fallbackSnapshotMs
    : null;
}

export function evaluateSchedule(
  day: string,
  referenceNowMs: number | null,
  published: number | null,
  monitor: string | null,
): ScheduleEvaluation {
  const cutoffMs = parseDayBoundaryMs(day, "06:45:00");
  const releaseMs = parseDayBoundaryMs(day, "07:00:00");
  const monitorMs = parseDayBoundaryMs(day, "07:15:00");
  const missingMs = parseDayBoundaryMs(day, "07:18:00");
  const hasClock =
    referenceNowMs !== null &&
    Number.isFinite(referenceNowMs) &&
    cutoffMs !== null &&
    releaseMs !== null &&
    monitorMs !== null &&
    missingMs !== null;

  const refDate = hasClock ? jstDateKey(referenceNowMs) : "";
  const editionRole: EditionRole = !hasClock
    ? "unknown"
    : day > refDate
      ? "next"
      : day === refDate
        ? "today"
        : "past";

  const isCutoffPassed = hasClock && referenceNowMs > cutoffMs;
  const isBeforeRelease = hasClock && referenceNowMs < releaseMs;
  const isBeforeMonitor = hasClock && referenceNowMs < monitorMs;
  const isMissingConfirmed = hasClock && referenceNowMs >= missingMs;

  const publicationMissing = published === null && (isMissingConfirmed || monitor !== null);
  const monitorMissing = monitor === null && isMissingConfirmed;

  const publicationLabel =
    published !== null
      ? `${published.toLocaleString("ja-JP")} 件`
      : publicationMissing
        ? "記録なし"
        : isBeforeRelease
          ? "掲載前"
          : "結果待ち";

  const monitorLabel =
    monitor !== null
      ? monitorStatusLabel(monitor)
      : monitorMissing
        ? "記録なし"
        : isBeforeMonitor
          ? "確認前"
          : "結果待ち";

  return {
    editionRole,
    isCutoffPassed,
    isBeforeRelease,
    isBeforeMonitor,
    isMissingConfirmed,
    publicationMissing,
    monitorMissing,
    publicationLabel,
    monitorLabel,
    needsRefresh: publicationMissing || monitorMissing,
  };
}

export function isStaleUpdate(
  updatedAt: string | null | undefined,
  referenceNowMs: number | null,
  opts: { sharedDaily?: boolean; isLatestDay: boolean },
): boolean {
  if (opts.sharedDaily === true || !opts.isLatestDay) return false;
  if (referenceNowMs === null || !Number.isFinite(referenceNowMs)) return false;
  const updatedMs = parseIsoMs(updatedAt);
  if (updatedMs === null) return false;
  return referenceNowMs - updatedMs > DAY_MS;
}

export function summarizePipeline(p: AdminPipeline | null | undefined): PipelineSummary | null {
  if (!p) return null;
  const outcomes: { label: string; count: number }[] = [
    { label: "講義との関連なし", count: p.excluded },
    { label: "選定を保留", count: p.selection_hold },
    { label: "作成枠の上限", count: p.deferred },
    { label: "照合前に生成を保留", count: p.generation_hold },
    { label: "照合AIが指摘", count: p.judge_hold },
    { label: "プログラムの検査で保留", count: p.validation_hold },
    { label: "照合・再修正が未完了", count: p.check_error },
  ];
  const selectedTotal = outcomes.reduce((sum, item) => sum + item.count, p.passed);
  const generatedForCheck = p.passed + p.judge_hold + p.validation_hold + p.check_error;
  return {
    selectedTotal,
    generatedForCheck,
    generatedLabel: "原稿を生成して照合へ",
    passed: p.passed,
    stops: outcomes.filter((item) => item.count > 0),
    repaired: p.repaired,
    repairedPassed: p.repaired_passed,
    previous: p.previous,
  };
}

export function summarizeRates(
  d: Pick<
    InsightsEvalDay,
    "pending" | "reviewed" | "reviewed_edited" | "questions" | "approved_questions"
  >,
): {
  pending: number | null;
  reviewed: number | null;
  reviewedEdited: number | null;
  editRate: RateSummary | null;
  editRateLabel: string;
  questionApprovalRate: RateSummary | null;
  questionApprovalRateLabel: string;
} {
  const pending = d.pending ?? null;
  const reviewed = d.reviewed ?? null;
  const reviewedEdited = d.reviewed_edited ?? null;

  const editRate =
    reviewed == null || reviewed === 0 || reviewedEdited == null
      ? null
      : formatRatio(reviewedEdited, reviewed);

  const questionApprovalRate =
    reviewed == null ||
    reviewed === 0 ||
    d.questions == null ||
    d.questions === 0 ||
    d.approved_questions == null
      ? null
      : formatRatio(d.approved_questions, d.questions);

  return {
    pending,
    reviewed,
    reviewedEdited,
    editRate,
    editRateLabel: editRate?.label ?? "未測定",
    questionApprovalRate,
    questionApprovalRateLabel: questionApprovalRate?.label ?? "未測定",
  };
}

export function summarizeMonitorRate(
  days: readonly Pick<InsightsEvalDay, "day" | "state" | "monitor">[],
  referenceNowMs: number | null,
): {
  eligibleDays: number;
  okDays: number;
  missingDays: number;
  rate: number | null;
  label: string;
} {
  const hasRef = referenceNowMs !== null && Number.isFinite(referenceNowMs);
  const refDate = hasRef ? jstDateKey(referenceNowMs) : "";
  let eligibleDays = 0;
  let okDays = 0;
  let missingDays = 0;

  for (const d of days) {
    if (hasRef && d.day > refDate) continue;
    const missingMs = parseDayBoundaryMs(d.day, "07:18:00");
    if (hasRef && missingMs !== null && referenceNowMs < missingMs && d.monitor === null) continue;
    eligibleDays += 1;
    if (d.state === "DONE" && d.monitor === "OK") {
      okDays += 1;
    } else if (d.monitor === null) {
      missingDays += 1;
    }
  }

  if (eligibleDays === 0) {
    return { eligibleDays: 0, okDays: 0, missingDays: 0, rate: null, label: "未測定" };
  }

  const rate = okDays / eligibleDays;
  const pct = (rate * 100).toFixed(1);
  const label =
    missingDays > 0
      ? `${pct}%（${okDays}/${eligibleDays}日・欠測${missingDays}日）`
      : `${pct}%（${okDays}/${eligibleDays}日）`;

  return { eligibleDays, okDays, missingDays, rate, label };
}

const mapLegacyRoute = (
  sourceId: string,
  row: AdminRouteOutcome,
  durabilityDatedCount?: number,
): NormalizedSourceItem => {
  const meta = SOURCE_STATUS_META[row.status] ?? {
    label: row.status || "未確認",
    severity: "warn" as const,
  };
  return {
    sourceId,
    displayName: sourceId,
    status: row.status,
    statusLabel: meta.label,
    severity: meta.severity,
    count: row.count,
    unit: "",
    reached: null,
    datedCount:
      sourceId === "durability" && typeof durabilityDatedCount === "number"
        ? durabilityDatedCount
        : null,
    reasonCode: row.reason || null,
  };
};

export function normalizeSourceOutcomes(
  d: Pick<InsightsEvalDay, "source_outcomes" | "route_outcomes" | "durability_dated_count">,
): NormalizedSourceOutcomes {
  if (d.source_outcomes === null) {
    return { mode: "unrecorded", items: [] };
  }
  if (Array.isArray(d.source_outcomes)) {
    return {
      mode: "structured",
      items: d.source_outcomes.map((row) => {
        const meta = SOURCE_STATUS_META[row.status] ?? {
          label: row.status || "未確認",
          severity: "warn" as const,
        };
        return {
          sourceId: row.source_id,
          displayName: row.display_name,
          status: row.status,
          statusLabel: meta.label,
          severity: meta.severity,
          count: row.count,
          unit: row.unit,
          reached: row.reached,
          datedCount: row.dated_count,
          reasonCode: row.reason_code,
        };
      }),
    };
  }
  const legacyEntries = d.route_outcomes ? Object.entries(d.route_outcomes) : [];
  if (legacyEntries.length > 0) {
    return {
      mode: "legacy",
      items: legacyEntries.map(([id, row]) => mapLegacyRoute(id, row, d.durability_dated_count)),
    };
  }
  return { mode: "none", items: [] };
}

export function extractAttentionItems(
  d: InsightsEvalDay,
  opts: {
    referenceNowMs: number | null;
    budgetStatus?: string | null;
    sharedDaily?: boolean;
    isLatestDay: boolean;
    hasOpsSection?: boolean;
  },
): AttentionItem[] {
  const schedule = evaluateSchedule(d.day, opts.referenceNowMs, d.published, d.monitor);
  const sources = normalizeSourceOutcomes(d);
  const hasSourcesSection = sources.items.length > 0;
  const hasPipelineSection = d.pipeline != null;
  const hasOpsSection = opts.hasOpsSection !== false;

  const target = (kind: AttentionTarget): AttentionTarget | undefined => {
    if (kind === "sources") return hasSourcesSection ? "sources" : undefined;
    if (kind === "pipeline") return hasPipelineSection ? "pipeline" : undefined;
    if (kind === "ops") return hasOpsSection ? "ops" : undefined;
    return "review";
  };

  const items: AttentionItem[] = [];
  const push = (
    code: string,
    severity: Severity,
    title: string,
    detail: string,
    section?: AttentionTarget,
  ) => {
    const resolvedTarget = section ? target(section) : undefined;
    items.push(
      resolvedTarget
        ? { code, severity, title, detail, targetSection: resolvedTarget }
        : { code, severity, title, detail },
    );
  };

  const integrity = d.publication_integrity;
  if (integrity === "UNAPPROVED") {
    push(
      "PUBLICATION_UNAPPROVED",
      "critical",
      "未承認版の公開を検出",
      "掲載時に有効な承認を持たない版の公開を確認しました。",
      "review",
    );
  } else if (integrity === "MISMATCH") {
    push(
      "PUBLICATION_MISMATCH",
      "critical",
      "掲載内容の不一致",
      "掲載対象と実際の掲載結果に不一致があります。",
      "review",
    );
  } else if (integrity === "MISSING") {
    push(
      "PUBLICATION_INTEGRITY_MISSING",
      "critical",
      "朝の掲載が0件",
      "掲載対象が1件以上ありましたが、確定した掲載件数が0件でした。",
      "review",
    );
  } else if (integrity === "PARTIAL") {
    push(
      "PUBLICATION_PARTIAL",
      "warn",
      "一部のみ掲載",
      "掲載対象の一部のみが掲載されました。",
      "review",
    );
  } else if (integrity === "UNKNOWN") {
    push(
      "PUBLICATION_UNKNOWN",
      "warn",
      "掲載整合性を確認できません",
      "検証に必要な記録が不足しています。",
      "review",
    );
  } else if (typeof integrity === "string" && integrity.length > 0 && integrity !== "OK") {
    push(
      "PUBLICATION_INTEGRITY_OTHER",
      "warn",
      "掲載整合性の状態を確認",
      `未定義の判定状態（${integrity}）を受信しました。`,
      "review",
    );
  }

  const budget = opts.budgetStatus;
  if (budget === "EXCEEDED") {
    push(
      "BUDGET_EXCEEDED",
      "critical",
      "日額の費用上限を超過",
      "実日付の費用台帳で精算済み額が上限を超えています。",
      "ops",
    );
  } else if (budget === "AT_LIMIT") {
    push(
      "BUDGET_AT_LIMIT",
      "warn",
      "日額の費用上限に到達",
      "未精算の予約を含めると残枠が0以下です。",
      "ops",
    );
  } else if (budget === "UNKNOWN") {
    push(
      "BUDGET_UNKNOWN",
      "warn",
      "費用上限を判定できません",
      "対象台帳の不整合等で判定できない状態です。",
      "ops",
    );
  } else if (typeof budget === "string" && budget.length > 0 && budget !== "OK") {
    push(
      "BUDGET_OTHER",
      "warn",
      "費用上限の状態を確認",
      `未定義の判定状態（${budget}）を受信しました。`,
      "ops",
    );
  }

  if (d.state === "FAILED") {
    push("STATE_FAILED", "critical", "日次処理が失敗", "収集・選定・原稿作成の処理が失敗しました。", "pipeline");
  } else if (d.state === "PARTIAL") {
    push("STATE_PARTIAL", "warn", "日次処理が一部未完了", "収集または選定・生成の一部が完了していません。", "pipeline");
  } else if (
    (d.state === "RUNNING" || d.state === "WAITING") &&
    schedule.editionRole !== "next" &&
    !schedule.isBeforeRelease
  ) {
    push(
      "STATE_INCOMPLETE_AFTER_RELEASE",
      "warn",
      "掲載開始時刻を過ぎても処理中",
      `現在の状態は「${dayStateLabel(d.state)}」です。`,
      "pipeline",
    );
  } else if (
    typeof d.state === "string" &&
    d.state.length > 0 &&
    !Object.hasOwn(DAY_STATE_LABELS, d.state)
  ) {
    push("STATE_UNKNOWN", "warn", "日次処理の状態を確認", `未定義の状態（${d.state}）を受信しました。`, "pipeline");
  }

  if (d.monitor === "CHECK_REQUIRED") {
    push(
      "MONITOR_CHECK_REQUIRED",
      "critical",
      "日次監視で要確認",
      d.monitor_note ?? "朝の監視で確認が必要な項目がありました。",
      "ops",
    );
  } else if (schedule.monitorMissing) {
    push(
      "MONITOR_MISSING",
      "warn",
      "日次監視の記録なし",
      "07:18を過ぎても監視記録を確認できません。",
      "ops",
    );
  } else if (
    typeof d.monitor === "string" &&
    d.monitor.length > 0 &&
    !Object.hasOwn(MONITOR_STATE_LABELS, d.monitor)
  ) {
    push("MONITOR_UNKNOWN", "warn", "監視状態を確認", `未定義の監視状態（${d.monitor}）を受信しました。`, "ops");
  }

  if (schedule.publicationMissing && integrity !== "MISSING") {
    push(
      "PUBLICATION_RECORD_MISSING",
      "warn",
      "朝の掲載記録なし",
      "07:18を過ぎても朝の掲載結果を確認できません。",
      "ops",
    );
  }

  if (isStaleUpdate(d.updated_at, opts.referenceNowMs, { sharedDaily: opts.sharedDaily, isLatestDay: opts.isLatestDay })) {
    push(
      "STALE_UPDATE",
      "warn",
      "更新が24時間を超えて停止",
      "最新の運転記録の更新時刻から24時間以上経過しています。",
      "ops",
    );
  }

  if (sources.mode === "structured") {
    const expectedRunDay =
      d.state === "DONE" ||
      d.state === "PARTIAL" ||
      (schedule.editionRole !== "next" && !schedule.isBeforeRelease);
    for (const row of sources.items) {
      if (row.status === "FAILED") {
        push(
          `SOURCE_FAILED:${row.sourceId}`,
          "critical",
          `${row.displayName}で取得失敗`,
          row.reasonCode ? `理由コード: ${row.reasonCode}` : "情報源の取得に失敗しました。",
          "sources",
        );
      } else if (row.status === "PARTIAL" || row.status === "HELD" || row.status === "UNRECORDED") {
        push(
          `SOURCE_${row.status}:${row.sourceId}`,
          "warn",
          `${row.displayName}が${row.statusLabel}`,
          row.reasonCode ? `理由コード: ${row.reasonCode}` : "情報源の状態を確認してください。",
          "sources",
        );
      } else if (row.status === "NOT_RUN" && expectedRunDay) {
        push(
          `SOURCE_NOT_RUN:${row.sourceId}`,
          "warn",
          `${row.displayName}が未実行`,
          "対象配信日で未実行が確認されました。",
          "sources",
        );
      } else if (!Object.hasOwn(SOURCE_STATUS_META, row.status)) {
        push(
          `SOURCE_UNKNOWN:${row.sourceId}`,
          "warn",
          `${row.displayName}の状態を確認`,
          `未定義の状態（${row.status}）を受信しました。`,
          "sources",
        );
      }
    }
  } else if (sources.mode === "legacy") {
    for (const row of sources.items) {
      if (row.status === "PARTIAL" || row.status === "HELD") {
        push(
          `LEGACY_ROUTE_${row.status}:${row.sourceId}`,
          "warn",
          `${row.displayName}が${row.statusLabel}`,
          row.reasonCode ? `理由コード: ${row.reasonCode}` : "情報源の状態を確認してください。",
          "sources",
        );
      }
    }
  }

  if (d.pipeline) {
    if (d.pipeline.check_error > 0) {
      push(
        "PIPELINE_CHECK_ERROR",
        "warn",
        `照合・再修正が未完了 ${d.pipeline.check_error}件`,
        d.check_error_summary ?? "詳細は選定と照合の内訳を確認してください。",
        "pipeline",
      );
    }
    if (d.pipeline.generation_hold > 0) {
      push(
        "PIPELINE_GENERATION_HOLD",
        "warn",
        `生成保留 ${d.pipeline.generation_hold}件`,
        d.generation_summary ?? "詳細は選定と照合の内訳を確認してください。",
        "pipeline",
      );
    }
  }

  const criticalItems = items.filter((item) => item.severity === "critical");
  const warnItems = items.filter((item) => item.severity === "warn");
  return [...criticalItems, ...warnItems];
}

export function evaluateDaySummary(
  d: InsightsEvalDay,
  opts: {
    referenceNowMs: number | null;
    budgetStatus?: string | null;
    sharedDaily?: boolean;
    isLatestDay: boolean;
    hasOpsSection?: boolean;
  },
): DaySummaryEvaluation {
  const schedule = evaluateSchedule(d.day, opts.referenceNowMs, d.published, d.monitor);
  const attention = extractAttentionItems(d, opts);
  const hasCritical = attention.some((item) => item.severity === "critical");
  const hasWarn = attention.some((item) => item.severity === "warn");

  const tone: BannerTone = hasCritical
    ? "critical"
    : hasWarn
      ? "warn"
      : d.published !== null && d.published > 0 && d.publication_integrity !== "PARTIAL"
        ? "success"
        : "normal";

  let headline: string;
  if (schedule.editionRole === "next") {
    headline =
      d.state === "FAILED"
        ? "次回配信の準備で失敗が発生しました"
        : d.state === "DONE"
          ? "次回配信の準備が完了しました"
          : d.state === "PARTIAL"
            ? "次回配信の準備が一部未完了です"
            : d.state === "RUNNING" || d.state === "WAITING"
              ? "次回配信を準備中です"
              : "次回配信の準備状況（まだ開始前）";
  } else if (d.publication_integrity === "UNAPPROVED") {
    headline = "未承認版の公開が検出されました";
  } else if (d.published !== null) {
    headline =
      d.published === 0
        ? "朝の掲載はありませんでした"
        : `朝に${d.published.toLocaleString("ja-JP")}件掲載しました`;
  } else if (schedule.publicationMissing) {
    headline = "朝の掲載結果を確認できません";
  } else if (d.state === "FAILED") {
    headline = "原稿作成の処理が失敗しました";
  } else if (d.awaiting_primary) {
    headline = "一次資料の確認を待っています";
  } else if (d.state === "RUNNING" || d.state === "WAITING") {
    headline = "原稿の準備中です";
  } else if (d.approved) {
    headline = `日次原稿を${d.approved.toLocaleString("ja-JP")}件承認済みです`;
  } else if (d.drafts === 0) {
    headline = "日次原稿はまだありません";
  } else {
    headline = "日次原稿の結果を確認してください";
  }

  const cutoffValue =
    d.approved_at_cutoff != null
      ? `承認 ${d.approved_at_cutoff.toLocaleString("ja-JP")} 件`
      : schedule.isCutoffPassed
        ? "締切経過（未記録）"
        : "締切前";

  const milestones: MilestoneItem[] = [
    { label: "06:45 締切", value: cutoffValue },
    { label: "07:00 掲載", value: schedule.publicationLabel },
    { label: "07:15 監視", value: schedule.monitorLabel },
  ];

  return { schedule, attention, tone, headline, milestones };
}

export function classifyTrendCell(
  d: Pick<InsightsEvalDay, "day" | TrendMetricKey>,
  key: TrendMetricKey,
  referenceNowMs: number | null,
): TrendCellClassification {
  const value = d[key];
  if (value != null) {
    return { kind: "value", value };
  }
  if (
    (key === "published" || key === "visible") &&
    referenceNowMs !== null &&
    Number.isFinite(referenceNowMs)
  ) {
    const releaseMs = parseDayBoundaryMs(d.day, "07:00:00");
    const missingMs = parseDayBoundaryMs(d.day, "07:18:00");
    if (releaseMs !== null && missingMs !== null) {
      if (referenceNowMs < releaseMs) return { kind: "before", label: "掲載前" };
      if (referenceNowMs < missingMs) return { kind: "waiting", label: "待ち" };
      return { kind: "missing", label: "欠測" };
    }
  }
  return { kind: "unmeasured", label: "—" };
}

export function resolveArticleProvenance(
  article: {
    facts: readonly string[];
    discovery_source_ids?: readonly string[] | null;
    evidence_sources?: readonly ArticleEvidenceSource[] | null;
  },
  sourceDisplayNames?: ReadonlyMap<string, string>,
): ArticleProvenance {
  let discoverySources: ResolvedDiscoverySource[] | null = null;
  if (Array.isArray(article.discovery_source_ids)) {
    const seen = new Set<string>();
    discoverySources = [];
    for (const id of article.discovery_source_ids) {
      if (typeof id !== "string" || id.length === 0 || seen.has(id)) continue;
      seen.add(id);
      discoverySources.push({ id, label: sourceDisplayNames?.get(id) ?? id });
    }
  }

  let evidenceSources: ResolvedEvidenceSource[] | null = null;
  if (Array.isArray(article.evidence_sources)) {
    const maxIndex = article.facts.length;
    evidenceSources = article.evidence_sources.map((src) => {
      const uniqueIndices = new Set<number>();
      for (const idx of src.fact_indices) {
        if (typeof idx === "number" && Number.isInteger(idx) && idx >= 0 && idx < maxIndex) {
          uniqueIndices.add(idx);
        }
      }
      const factIndices = Array.from(uniqueIndices).sort((a, b) => a - b);
      return {
        displayName: src.display_name,
        url: isValidHttpUrl(src.url) ? src.url : null,
        factIndices,
      };
    });
  }

  return { discoverySources, evidenceSources };
}
