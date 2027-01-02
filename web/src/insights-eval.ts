import type {
  AdminDay,
  AdminEvidenceSource,
  AdminPipeline,
  AdminRouteOutcome,
  AdminSourceOutcome,
  TrendMetricKey,
} from "./insights-model";
import { hasIssue, isUnconfirmed } from "./insights-model.ts";

export type DayState = AdminDay["state"];
export type MonitorState = AdminDay["monitor"];
export type SourceOutcomeStatus = AdminSourceOutcome["status"];
export type SourceOutcomeUnit = AdminSourceOutcome["unit"];

export type SourceOutcome = Omit<AdminSourceOutcome, "status" | "unit"> & {
  status: SourceOutcomeStatus | (string & {});
  unit: SourceOutcomeUnit | (string & {});
};

export type ArticleEvidenceSource = AdminEvidenceSource;

type EvalOverrideKeys = keyof Pick<
  AdminDay,
  | "state"
  | "monitor"
  | "updated_at"
  | "pending"
  | "reviewed"
  | "reviewed_edited"
  | "approved_at_cutoff"
  | "publishable_at_release"
  | "publication_limit"
  | "publication_integrity"
  | "source_outcomes"
>;

export type InsightsEvalDay = Omit<AdminDay, EvalOverrideKeys> & {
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

export type Severity = "critical" | "warn" | "info";
export type AttentionBucket = "action" | "notice";
export type SourceSeverity = "critical" | "warn" | "normal";
export type BannerTone = "critical" | "warn" | "success" | "normal";
export type EditionRole = "today" | "next" | "past" | "unknown";
export type AttentionTarget = "sources" | "pipeline" | "ops" | "monitor" | "review" | "budget";
export type PipelineStopKind = "filter" | "cap" | "incomplete";

export type PipelineStopItem = {
  key: keyof typeof PIPELINE_LABELS;
  label: string;
  count: number;
  kind: PipelineStopKind;
};

export type RateSummary = {
  ratio: number;
  numerator: number;
  denominator: number;
  label: string;
};

export type ScheduleEvaluation = {
  editionRole: EditionRole;
  isBeforeOperationStart: boolean;
  isCutoffPassed: boolean;
  isBeforeRelease: boolean;
  isBeforeMonitor: boolean;
  isMissingConfirmed: boolean;
  publicationMissing: boolean;
  /** The issue was recorded, but how many it published cannot be confirmed. */
  publicationUnconfirmed: boolean;
  monitorMissing: boolean;
  publicationLabel: string;
  monitorLabel: string;
  /** True only for today's edition when expected morning records are missing (avoids permanent true on past days). */
  needsRefresh: boolean;
};

export const PIPELINE_LABELS = {
  excluded: "講義との関連なし",
  selection_hold: "関連を自動判定できず",
  deferred: "作成枠の上限",
  generation_hold: "原稿の生成に至らず",
  judge_hold: "照合AIが指摘",
  validation_hold: "機械検査で不合格",
  check_error: "照合・再修正が完了せず",
} as const;

export type PipelineSummary = {
  selectedTotal: number;
  selectedRelevant: number;
  generatedForCheck: number;
  generatedLabel: "照合に回した原稿";
  passed: number;
  stoppedTotal: number;
  filterStoppedTotal: number;
  capStoppedTotal: number;
  incompleteStoppedTotal: number;
  selectionStoppedTotal: number;
  selectionStops: PipelineStopItem[];
  selectionHoldCount: number;
  generationStoppedTotal: number;
  generationStops: PipelineStopItem[];
  checkStoppedTotal: number;
  checkStops: PipelineStopItem[];
  stops: PipelineStopItem[];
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
  unitLabel: string;
  reached: number | null;
  datedCount: number | null;
  reasonCode: string | null;
};

export type NormalizedSourceOutcomes = {
  mode: "structured" | "unrecorded" | "legacy" | "none";
  unrecordedStructured: boolean;
  items: NormalizedSourceItem[];
};

export type AttentionItem = {
  code: string;
  severity: Severity;
  bucket: AttentionBucket;
  title: string;
  detail: string;
  reasonCode?: string;
  targetSection?: AttentionTarget;
};

export type MilestoneItem = {
  key: "cutoff" | "published" | "monitor";
  label: string;
  value: string;
};

export type DaySummaryEvaluation = {
  schedule: ScheduleEvaluation;
  sources: NormalizedSourceOutcomes;
  expectedRunDay: boolean;
  attention: AttentionItem[];
  actionItems: AttentionItem[];
  noticeItems: AttentionItem[];
  tone: BannerTone;
  headline: string;
  milestones: MilestoneItem[];
};

export type TrendCellClassification =
  | { kind: "value"; value: number }
  | { kind: "before"; label: "掲載前" }
  | { kind: "waiting"; label: "待ち" }
  | { kind: "missing"; label: "欠測" }
  | { kind: "unconfirmed"; label: "未確定" }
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

export type DayEvalOptions = {
  referenceNowMs: number | null;
  budgetStatus?: string | null;
  sharedDaily: boolean;
  isLatestDay: boolean;
  hasOpsSection?: boolean;
  hasBudgetSection?: boolean;
  operationStartDay?: string | null;
  legacyDisplayNames?: ReadonlyMap<string, string>;
};

const JST_OFFSET_MS = 9 * 3600_000;
const DAY_MS = 86_400_000;
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

const DAY_STATE_LABELS = {
  RUNNING: "処理中",
  WAITING: "再開待ち",
  DONE: "完了",
  PARTIAL: "一部未完了",
  FAILED: "失敗",
} satisfies Record<NonNullable<DayState>, string>;

const MONITOR_STATE_LABELS = {
  OK: "正常終了",
  CHECK_REQUIRED: "要確認",
} satisfies Record<NonNullable<MonitorState>, string>;

const SOURCE_STATUS_META = {
  DONE: { label: "取得済み", severity: "normal" },
  EMPTY: { label: "該当なし", severity: "normal" },
  PARTIAL: { label: "一部取得", severity: "warn" },
  HELD: { label: "取得見送り", severity: "warn" },
  FAILED: { label: "取得失敗", severity: "warn" },
  PENDING: { label: "待機中", severity: "normal" },
  NOT_RUN: { label: "未実行", severity: "normal" },
  UNRECORDED: { label: "未記録", severity: "warn" },
} satisfies Record<SourceOutcomeStatus, { label: string; severity: SourceSeverity }>;

export const UNIT_LABELS = {
  PAPER: "論文",
  MODEL: "モデル",
  SEARCH_RESULT: "検索結果",
  UPDATE: "更新項目",
} satisfies Record<SourceOutcomeUnit, string>;

const OFFICIAL_SEVEN_DAY_FEED_IDS = new Set([
  "cloud_notes",
  "bulletin.gcp",
  "bulletin.workers",
  "bulletin.gateway",
  "bulletin.kubernetes",
]);

export function isOfficialSevenDayFeed(sourceId: string): boolean {
  return OFFICIAL_SEVEN_DAY_FEED_IDS.has(sourceId);
}

const hasOwn = <T extends object>(obj: T, key: string): key is keyof T & string =>
  Object.hasOwn(obj, key);

const nonEmpty = (value?: string | null): string | null =>
  typeof value === "string" && value.length > 0 ? value : null;

const parseIsoMs = (value?: string | null): number | null => {
  const text = nonEmpty(value);
  if (text === null) return null;
  const parsed = Date.parse(text);
  return Number.isFinite(parsed) ? parsed : null;
};

const parseDayBoundaryMs = (day: string, clock: string): number | null => {
  if (!ISO_DATE_RE.test(day)) return null;
  const parsed = Date.parse(`${day}T${clock}+09:00`);
  return Number.isFinite(parsed) ? parsed : null;
};

const isBeforeStart = (day: string, operationStartDay?: string | null): boolean =>
  typeof operationStartDay === "string" &&
  ISO_DATE_RE.test(operationStartDay) &&
  ISO_DATE_RE.test(day) &&
  day < operationStartDay;

const monitorStatusLabel = (monitor: string): string =>
  hasOwn(MONITOR_STATE_LABELS, monitor) ? MONITOR_STATE_LABELS[monitor] : nonEmpty(monitor) ?? "記録なし";

const dayStateLabel = (state?: string | null): string => {
  const text = nonEmpty(state);
  if (text === null) return "未実行";
  return hasOwn(DAY_STATE_LABELS, text) ? DAY_STATE_LABELS[text] : text;
};

const unitLabelOf = (unit: string): string =>
  hasOwn(UNIT_LABELS, unit) ? UNIT_LABELS[unit] : unit;

const isSafeSourceUrl = (value: string | null): value is string => {
  const text = nonEmpty(value);
  if (text === null || !/^https:\/\/[^\s\\]+$/i.test(text)) return false;
  try {
    const parsed = new URL(text);
    if (parsed.username || parsed.password || parsed.port) return false;
    const labels = parsed.hostname.split(".");
    if (labels.length < 2 || !labels.every((s) => /^[a-z0-9-]+$/.test(s))) return false;
    if (/^(?:\d+|local|localhost|internal|lan)$/.test(labels[labels.length - 1])) return false;
    return true;
  } catch {
    return false;
  }
};

const formatJstDateTime = (value?: string | null): string | null => {
  const ms = parseIsoMs(value);
  if (ms === null) return null;
  const iso = new Date(ms + JST_OFFSET_MS).toISOString();
  return `${iso.slice(0, 10)} ${iso.slice(11, 16)} JST`;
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
  operationStartDay?: string | null,
  integrity?: string | null,
): ScheduleEvaluation {
  const isBeforeOperationStart = isBeforeStart(day, operationStartDay);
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

  const publicationUnconfirmed = isUnconfirmed(
    { published, publication_integrity: integrity },
    "published",
  );
  const publicationMissing =
    !isBeforeOperationStart && published === null && !publicationUnconfirmed &&
    (isMissingConfirmed || monitor !== null);
  const monitorMissing = !isBeforeOperationStart && monitor === null && isMissingConfirmed;

  const publicationLabel =
    published !== null
      ? `${published.toLocaleString("ja-JP")} 件`
      : publicationUnconfirmed
        ? "未確定"
        : isBeforeOperationStart
          ? "開始前"
          : publicationMissing
            ? "記録なし"
            : !hasClock
              ? "未確定"
              : isCutoffPassed && isBeforeRelease
                ? "締切済み・掲載待ち"
                : isBeforeRelease
                  ? "掲載前"
                  : "結果待ち";

  const monitorLabel =
    monitor !== null
      ? monitorStatusLabel(monitor)
      : isBeforeOperationStart
        ? "開始前"
        : monitorMissing
          ? "記録なし"
          : !hasClock
            ? "未確認"
            : isBeforeMonitor
              ? "確認前"
              : "結果待ち";

  return {
    editionRole,
    isBeforeOperationStart,
    isCutoffPassed,
    isBeforeRelease,
    isBeforeMonitor,
    isMissingConfirmed,
    publicationMissing,
    publicationUnconfirmed,
    monitorMissing,
    publicationLabel,
    monitorLabel,
    needsRefresh:
      !isBeforeOperationStart && editionRole === "today" && (publicationMissing || monitorMissing),
  };
}

export function isStaleUpdate(
  updatedAt: string | null | undefined,
  referenceNowMs: number | null,
  opts: { sharedDaily: boolean; isLatestDay: boolean },
): boolean {
  if (opts.sharedDaily || !opts.isLatestDay) return false;
  if (referenceNowMs === null || !Number.isFinite(referenceNowMs)) return false;
  const updatedMs = parseIsoMs(updatedAt);
  if (updatedMs === null) return false;
  return referenceNowMs - updatedMs > DAY_MS;
}

export function formatPreExclusionNote(
  received: number | null | undefined,
  eligible: number | null | undefined,
): string | null {
  if (
    typeof received === "number" &&
    typeof eligible === "number" &&
    Number.isFinite(received) &&
    Number.isFinite(eligible) &&
    received > eligible
  ) {
    return `選定前の素材 ${received.toLocaleString("ja-JP")} 件のうち ${(received - eligible).toLocaleString("ja-JP")} 件は、選定前に対象外となりました（鮮度切れ・除外記録・処理済み・重複など）。`;
  }
  return null;
}

export function summarizePipeline(p: AdminPipeline | null | undefined): PipelineSummary | null {
  if (!p) return null;
  const selectionOutcomes: PipelineStopItem[] = [
    { key: "excluded", label: PIPELINE_LABELS.excluded, count: p.excluded, kind: "filter" },
    {
      key: "selection_hold",
      label: PIPELINE_LABELS.selection_hold,
      count: p.selection_hold,
      kind: "incomplete",
    },
  ];
  const generationOutcomes: PipelineStopItem[] = [
    { key: "deferred", label: PIPELINE_LABELS.deferred, count: p.deferred, kind: "cap" },
    {
      key: "generation_hold",
      label: PIPELINE_LABELS.generation_hold,
      count: p.generation_hold,
      kind: "incomplete",
    },
  ];
  const checkOutcomes: PipelineStopItem[] = [
    { key: "judge_hold", label: PIPELINE_LABELS.judge_hold, count: p.judge_hold, kind: "filter" },
    {
      key: "validation_hold",
      label: PIPELINE_LABELS.validation_hold,
      count: p.validation_hold,
      kind: "filter",
    },
    {
      key: "check_error",
      label: PIPELINE_LABELS.check_error,
      count: p.check_error,
      kind: "incomplete",
    },
  ];
  const selectionStoppedTotal = selectionOutcomes.reduce((sum, item) => sum + item.count, 0);
  const generationStoppedTotal = generationOutcomes.reduce((sum, item) => sum + item.count, 0);
  const checkStoppedTotal = checkOutcomes.reduce((sum, item) => sum + item.count, 0);
  const generatedForCheck = p.passed + checkStoppedTotal;
  const selectedRelevant = generationStoppedTotal + generatedForCheck;
  const selectedTotal = selectionStoppedTotal + selectedRelevant;
  const selectionStops = selectionOutcomes.filter((item) => item.count > 0);
  const generationStops = generationOutcomes.filter((item) => item.count > 0);
  const checkStops = checkOutcomes.filter((item) => item.count > 0);
  const stops = [...selectionStops, ...generationStops, ...checkStops];
  const filterStoppedTotal = stops
    .filter((item) => item.kind === "filter")
    .reduce((sum, item) => sum + item.count, 0);
  const capStoppedTotal = stops
    .filter((item) => item.kind === "cap")
    .reduce((sum, item) => sum + item.count, 0);
  const incompleteStoppedTotal = stops
    .filter((item) => item.kind === "incomplete")
    .reduce((sum, item) => sum + item.count, 0);
  return {
    selectedTotal,
    selectedRelevant,
    generatedForCheck,
    generatedLabel: "照合に回した原稿",
    passed: p.passed,
    stoppedTotal: filterStoppedTotal + capStoppedTotal + incompleteStoppedTotal,
    filterStoppedTotal,
    capStoppedTotal,
    incompleteStoppedTotal,
    selectionStoppedTotal,
    selectionStops,
    selectionHoldCount: p.selection_hold,
    generationStoppedTotal,
    generationStops,
    checkStoppedTotal,
    checkStops,
    stops,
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
  operationStartDay?: string | null,
): {
  eligibleDays: number;
  okDays: number;
  missingDays: number;
  rate: number | null;
  label: string;
} {
  const hasRef = referenceNowMs !== null && Number.isFinite(referenceNowMs);
  if (!hasRef) {
    return { eligibleDays: 0, okDays: 0, missingDays: 0, rate: null, label: "未測定" };
  }
  const refDate = jstDateKey(referenceNowMs);
  let eligibleDays = 0;
  let okDays = 0;
  let missingDays = 0;

  for (const d of days) {
    if (isBeforeStart(d.day, operationStartDay)) continue;
    if (d.day > refDate) continue;
    const missingMs = parseDayBoundaryMs(d.day, "07:18:00");
    if (missingMs !== null && referenceNowMs < missingMs && d.monitor === null) continue;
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

const sourceMetaFor = (
  status: string,
  expectedRunDay: boolean,
): { label: string; severity: SourceSeverity } => {
  if (!hasOwn(SOURCE_STATUS_META, status)) {
    return { label: nonEmpty(status) ?? "未確認", severity: "warn" };
  }
  const base = SOURCE_STATUS_META[status];
  if (expectedRunDay && (status === "NOT_RUN" || status === "PENDING")) {
    return { label: base.label, severity: "warn" };
  }
  return base;
};

const mapLegacyRoute = (
  sourceId: string,
  row: AdminRouteOutcome,
  expectedRunDay: boolean,
  durabilityDatedCount?: number,
  legacyDisplayNames?: ReadonlyMap<string, string>,
): NormalizedSourceItem => {
  const meta = sourceMetaFor(row.status, expectedRunDay);
  return {
    sourceId,
    displayName: legacyDisplayNames?.get(sourceId) ?? sourceId,
    status: row.status,
    statusLabel: meta.label,
    severity: meta.severity,
    count: row.count,
    unit: "",
    unitLabel: "",
    reached: null,
    datedCount:
      sourceId === "durability" && typeof durabilityDatedCount === "number"
        ? durabilityDatedCount
        : null,
    reasonCode: nonEmpty(row.reason),
  };
};

export function normalizeSourceOutcomes(
  d: Pick<InsightsEvalDay, "source_outcomes" | "route_outcomes" | "durability_dated_count">,
  opts?: { expectedRunDay?: boolean; legacyDisplayNames?: ReadonlyMap<string, string> },
): NormalizedSourceOutcomes {
  const expectedRunDay = opts?.expectedRunDay === true;
  if (d.source_outcomes != null) {
    return {
      mode: "structured",
      unrecordedStructured: false,
      items: d.source_outcomes.map((row) => {
        const meta = sourceMetaFor(row.status, expectedRunDay);
        return {
          sourceId: row.source_id,
          displayName: row.display_name,
          status: row.status,
          statusLabel: meta.label,
          severity: meta.severity,
          count: row.count,
          unit: row.unit,
          unitLabel: unitLabelOf(row.unit),
          reached: row.reached,
          datedCount: row.dated_count,
          reasonCode: nonEmpty(row.reason_code),
        };
      }),
    };
  }
  const unrecordedStructured = d.source_outcomes === null;
  const legacyEntries = d.route_outcomes ? Object.entries(d.route_outcomes) : [];
  if (legacyEntries.length > 0) {
    return {
      mode: "legacy",
      unrecordedStructured,
      items: legacyEntries.map(([id, row]) =>
        mapLegacyRoute(id, row, expectedRunDay, d.durability_dated_count, opts?.legacyDisplayNames),
      ),
    };
  }
  if (unrecordedStructured) {
    return { mode: "unrecorded", unrecordedStructured: true, items: [] };
  }
  return { mode: "none", unrecordedStructured: false, items: [] };
}

const sourceDisplayTier = (status: string): number => {
  if (status === "DONE" || status === "PARTIAL") return 0;
  if (status === "EMPTY") return 1;
  return 2;
};

export function orderSourceOutcomesForDisplay(
  items: readonly NormalizedSourceItem[],
): NormalizedSourceItem[] {
  return items
    .map((item, index) => ({ item, index, tier: sourceDisplayTier(item.status) }))
    .sort((a, b) => a.tier - b.tier || a.index - b.index)
    .map((entry) => entry.item);
}

export function formatSourceDatedText(
  row: Pick<NormalizedSourceItem, "sourceId" | "unitLabel" | "count" | "datedCount">,
  mode: NormalizedSourceOutcomes["mode"],
): string {
  if (mode !== "structured" || row.sourceId === "durability" || row.unitLabel === "") {
    return "";
  }
  if (row.count === null) {
    return row.datedCount !== null
      ? `日付確認済み ${row.datedCount.toLocaleString("ja-JP")} 件`
      : "";
  }
  if (row.count === 0) {
    return "";
  }
  if (row.datedCount === null) {
    return "日付確認 未測定";
  }
  if (row.datedCount === row.count) {
    return "";
  }
  return `日付確認済み ${row.datedCount.toLocaleString("ja-JP")} 件`;
}

export type InitialReachedItem = {
  sourceId: string;
  displayName: string;
  reached: number;
};

export type InitialReachedSummary = {
  kind: "entries" | "unmeasured" | "hidden";
  items: InitialReachedItem[];
  hasUnmeasuredAcquired: boolean;
};

export function formatSourcesSummaryLabel(sources: NormalizedSourceOutcomes): string {
  const hasFailed = sources.items.some((row) => row.status === "FAILED");
  const hasHeld = sources.items.some((row) => row.status === "HELD");
  const hasPartial = sources.items.some((row) => row.status === "PARTIAL");
  const issueFlags: string[] = [];
  if (hasFailed) issueFlags.push("失敗あり");
  if (hasHeld) issueFlags.push("見送りあり");
  if (hasPartial) issueFlags.push("一部取得あり");

  if (sources.mode === "none") return "情報源の取得状況（記録なし）";
  if (sources.mode === "unrecorded") return "情報源の取得状況（未記録）";
  if (sources.mode === "structured" && sources.items.length === 0) {
    return "情報源の取得状況（有効な情報源なし）";
  }
  if (sources.mode === "legacy") {
    return `情報源の取得状況（${["旧記録", ...issueFlags].join("・")}）`;
  }
  return issueFlags.length > 0
    ? `情報源の取得状況（${issueFlags.join("・")}）`
    : "情報源の取得状況";
}

export function summarizeInitialReachedSources(
  sources: NormalizedSourceOutcomes,
): InitialReachedSummary {
  if (sources.mode !== "structured") {
    return { kind: "hidden", items: [], hasUnmeasuredAcquired: false };
  }
  const ordered = orderSourceOutcomesForDisplay(sources.items);
  const items: InitialReachedItem[] = [];
  for (const row of ordered) {
    if (typeof row.reached === "number" && Number.isFinite(row.reached) && row.reached > 0) {
      items.push({
        sourceId: row.sourceId,
        displayName: row.displayName,
        reached: row.reached,
      });
    }
  }
  const hasUnmeasuredAcquired = ordered.some(
    (row) => (row.status === "DONE" || row.status === "PARTIAL") && row.reached === null,
  );
  if (items.length > 0) {
    return { kind: "entries", items, hasUnmeasuredAcquired };
  }
  if (hasUnmeasuredAcquired) {
    return { kind: "unmeasured", items: [], hasUnmeasuredAcquired: true };
  }
  return { kind: "hidden", items: [], hasUnmeasuredAcquired: false };
}

export function formatSourceCountText(
  row: Pick<NormalizedSourceItem, "sourceId" | "unitLabel" | "count" | "datedCount">,
  mode: NormalizedSourceOutcomes["mode"],
): string {
  if (row.count === null) return "";
  const fmtCount = (n: number) => `${n.toLocaleString("ja-JP")} 件`;
  if (row.sourceId === "durability") {
    const inWindow = row.datedCount ?? (row.count === 0 ? 0 : null);
    if (inWindow === null) return "期間内件数は未記録";
    return `${row.unitLabel ? `${row.unitLabel} ` : ""}期間内 ${fmtCount(inWindow)}`;
  }
  if (mode === "structured" && isOfficialSevenDayFeed(row.sourceId)) {
    return `更新項目 ${fmtCount(row.count)}（直近7日・処理済みを含む）`;
  }
  return `${row.unitLabel ? `${row.unitLabel} ` : ""}${fmtCount(row.count)}`;
}

export function formatSourceReason(
  row: Pick<NormalizedSourceItem, "status" | "reasonCode">,
  lookup: (code: string) => string,
): string {
  if (row.reasonCode === "TEMPORARY_FAILURE") {
    return row.status === "PARTIAL"
      ? "通信エラーや一時的な障害により、一部を取得できませんでした。続く場合は確認してください。"
      : "取得先との通信エラーや一時的な障害により取得できませんでした。続く場合は確認してください。";
  }
  if (row.reasonCode === "INVALID_RESPONSE") {
    return row.status === "PARTIAL"
      ? "一部の取得内容を確認できなかったため、その分の取り込みを見送りました。続く場合は取得処理を確認してください。"
      : "取得内容を確認できなかったため、今回の取り込みを見送りました。続く場合は取得処理を確認してください。";
  }
  if (row.reasonCode) {
    return lookup(row.reasonCode);
  }
  if (row.status === "HELD") {
    return "詳しい理由は記録されていません。今回は取り込みを見送りました。";
  }
  if (row.status === "FAILED") {
    return "詳しい理由は記録されていません。今回は取り込めませんでした。";
  }
  if (row.status === "PARTIAL") {
    return "一部のみ取得しました（詳しい理由は記録されていません）。";
  }
  return "";
}

export function isExpectedRunDay(
  d: Pick<InsightsEvalDay, "day" | "state" | "published" | "publication_integrity" | "monitor">,
  opts: Pick<DayEvalOptions, "referenceNowMs" | "operationStartDay">,
): boolean {
  const schedule = evaluateSchedule(
    d.day,
    opts.referenceNowMs,
    d.published,
    d.monitor,
    opts.operationStartDay,
    d.publication_integrity,
  );
  if (schedule.isBeforeOperationStart) return false;
  const releasePassed = schedule.editionRole !== "unknown" && !schedule.isBeforeRelease;
  return d.state === "DONE" || d.state === "PARTIAL" || releasePassed;
}

export function extractAttentionItems(d: InsightsEvalDay, opts: DayEvalOptions): AttentionItem[] {
  const schedule = evaluateSchedule(
    d.day,
    opts.referenceNowMs,
    d.published,
    d.monitor,
    opts.operationStartDay,
    d.publication_integrity,
  );
  const beforeStart = schedule.isBeforeOperationStart;
  const releasePassed =
    !beforeStart && schedule.editionRole !== "unknown" && !schedule.isBeforeRelease;
  const expectedRunDay =
    !beforeStart && (d.state === "DONE" || d.state === "PARTIAL" || releasePassed);

  const sources = normalizeSourceOutcomes(d, {
    expectedRunDay,
    legacyDisplayNames: opts.legacyDisplayNames,
  });
  const hasSourcesSection = sources.items.length > 0;
  const hasPipelineSection = d.pipeline != null;
  const hasOpsSection = opts.hasOpsSection !== false;
  // Budget status reflects the real JST date, so attach alerts only on the latest day of live runs.
  const budget = opts.isLatestDay && !opts.sharedDaily ? opts.budgetStatus : null;

  const target = (kind: AttentionTarget): AttentionTarget | undefined => {
    if (kind === "sources") return hasSourcesSection ? "sources" : undefined;
    if (kind === "pipeline") return hasPipelineSection ? "pipeline" : undefined;
    if (kind === "ops") return hasOpsSection ? "ops" : undefined;
    if (kind === "budget") {
      return opts.hasBudgetSection !== false && budget != null ? "budget" : undefined;
    }
    if (kind === "monitor") return d.monitor === "CHECK_REQUIRED" ? "monitor" : undefined;
    return "review";
  };

  const items: AttentionItem[] = [];
  const push = (
    code: string,
    severity: Severity,
    title: string,
    detail: string,
    section?: AttentionTarget,
    reasonCode?: string,
    bucket: AttentionBucket = "action",
  ) => {
    const resolvedTarget = section ? target(section) : undefined;
    const entry: AttentionItem = { code, severity, bucket, title, detail };
    if (reasonCode) entry.reasonCode = reasonCode;
    if (resolvedTarget) entry.targetSection = resolvedTarget;
    items.push(entry);
  };

  if (
    !beforeStart &&
    (schedule.editionRole === "today" || schedule.editionRole === "next") &&
    !schedule.isCutoffPassed &&
    d.pending != null &&
    d.pending > 0
  ) {
    push(
      "PENDING_BEFORE_CUTOFF",
      "info",
      `確認待ち ${d.pending.toLocaleString("ja-JP")}件`,
      "06:45 の承認締切までに原稿タブで確認・承認してください。",
      "review",
    );
  }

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
      d.published === 0 ? "朝の掲載が0件" : "朝の掲載結果を確認できません",
      d.published === 0
        ? "掲載対象が1件以上ありましたが、確定した掲載件数が0件でした。"
        : "掲載対象が1件以上ありましたが、朝の掲載結果を確認できません。",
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

  if (budget === "EXCEEDED") {
    push(
      "BUDGET_EXCEEDED",
      "critical",
      "日額の費用上限を超過",
      "実日付の費用台帳で精算済み額が上限を超えています。",
      "budget",
    );
  } else if (budget === "AT_LIMIT") {
    push(
      "BUDGET_AT_LIMIT",
      "warn",
      "日額の費用上限に到達",
      "未精算の予約を含めると残枠が0以下です。",
      "budget",
    );
  } else if (budget === "UNKNOWN") {
    push(
      "BUDGET_UNKNOWN",
      "warn",
      "費用上限を判定できません",
      "対象台帳の不整合等で判定できない状態です。",
      "budget",
    );
  } else if (typeof budget === "string" && budget.length > 0 && budget !== "OK") {
    push(
      "BUDGET_OTHER",
      "warn",
      "費用上限の状態を確認",
      `未定義の判定状態（${budget}）を受信しました。`,
      "budget",
    );
  }

  if (d.state === "FAILED") {
    push("STATE_FAILED", "critical", "日次処理が失敗", "収集・選定・原稿作成の処理が失敗しました。", "pipeline");
  } else if (d.state === "PARTIAL") {
    push("STATE_PARTIAL", "warn", "日次処理が一部未完了", "収集または選定・生成の一部が完了していません。", "pipeline");
  } else if ((d.state === "RUNNING" || d.state === "WAITING") && releasePassed) {
    push(
      "STATE_INCOMPLETE_AFTER_RELEASE",
      "warn",
      "掲載開始時刻を過ぎても処理中",
      `現在の状態は「${dayStateLabel(d.state)}」です。`,
      "pipeline",
    );
  } else if (d.state === null && releasePassed) {
    push(
      "STATE_UNRUN_AFTER_RELEASE",
      "warn",
      "掲載開始時刻を過ぎても処理未記録",
      "収集・作成処理の実行記録を確認できません。",
      "pipeline",
    );
  } else if (typeof d.state === "string" && d.state.length > 0 && !hasOwn(DAY_STATE_LABELS, d.state)) {
    push("STATE_UNKNOWN", "warn", "日次処理の状態を確認", `未定義の状態（${d.state}）を受信しました。`, "pipeline");
  }

  if (d.monitor === "CHECK_REQUIRED") {
    push(
      "MONITOR_CHECK_REQUIRED",
      "critical",
      "日次監視で要確認",
      nonEmpty(d.monitor_note) ?? "朝の監視で確認が必要な項目がありました。",
      "monitor",
    );
  } else if (!beforeStart && schedule.monitorMissing) {
    push(
      "MONITOR_MISSING",
      "warn",
      "日次監視の記録なし",
      "07:18を過ぎても監視記録を確認できません。",
    );
  } else if (
    typeof d.monitor === "string" &&
    d.monitor.length > 0 &&
    !hasOwn(MONITOR_STATE_LABELS, d.monitor)
  ) {
    push("MONITOR_UNKNOWN", "warn", "監視状態を確認", `未定義の監視状態（${d.monitor}）を受信しました。`);
  }

  if (!beforeStart && schedule.publicationMissing && integrity !== "MISSING") {
    const missingDetail = schedule.isMissingConfirmed
      ? "07:18を過ぎても朝の掲載結果を確認できません。"
      : "監視記録はありますが、朝の掲載記録を確認できません。";
    push("PUBLICATION_RECORD_MISSING", "warn", "朝の掲載記録なし", missingDetail);
  }

  if (isStaleUpdate(d.updated_at, opts.referenceNowMs, { sharedDaily: opts.sharedDaily, isLatestDay: opts.isLatestDay })) {
    const lastText = formatJstDateTime(d.updated_at);
    push(
      "STALE_UPDATE",
      "warn",
      "更新が24時間を超えて停止",
      lastText
        ? `最終更新（${lastText}）から24時間を超えて経過しています。`
        : "最新の運転記録の更新時刻から24時間を超えて経過しています。",
    );
  }

  if (sources.mode === "structured" || sources.mode === "legacy") {
    const unrecordedNames: string[] = [];
    for (const row of sources.items) {
      if (row.status === "FAILED") {
        push(
          `SOURCE_FAILED:${row.sourceId}`,
          "warn",
          `${row.displayName}で取得失敗`,
          row.reasonCode ? `理由コード: ${row.reasonCode}` : "情報源の取得に失敗しました。",
          "sources",
          row.reasonCode ?? undefined,
        );
      } else if (row.status === "PARTIAL" || row.status === "HELD") {
        push(
          `SOURCE_${row.status}:${row.sourceId}`,
          "warn",
          row.status === "HELD"
            ? `${row.displayName}の取得を見送り`
            : `${row.displayName}が${row.statusLabel}`,
          row.reasonCode ? `理由コード: ${row.reasonCode}` : "情報源の状態を確認してください。",
          "sources",
          row.reasonCode ?? undefined,
          row.status === "HELD" ? "notice" : "action",
        );
      } else if (row.status === "UNRECORDED") {
        unrecordedNames.push(row.displayName);
      } else if (row.status === "NOT_RUN" && expectedRunDay) {
        push(
          `SOURCE_NOT_RUN:${row.sourceId}`,
          "warn",
          `${row.displayName}が未実行`,
          "対象配信日で未実行が確認されました。",
          "sources",
        );
      } else if (row.status === "PENDING" && expectedRunDay) {
        push(
          `SOURCE_PENDING_STALLED:${row.sourceId}`,
          "warn",
          `${row.displayName}が待機中のまま`,
          "処理完了または掲載開始時刻を過ぎても取得が完了していません。",
          "sources",
        );
      } else if (!hasOwn(SOURCE_STATUS_META, row.status)) {
        push(
          `SOURCE_UNKNOWN:${row.sourceId}`,
          "warn",
          `${row.displayName}の状態を確認`,
          `未定義の状態（${row.status || "空文字"}）を受信しました。`,
          "sources",
        );
      }
    }
    if (unrecordedNames.length > 0) {
      push(
        "SOURCE_UNRECORDED",
        "warn",
        `未記録の情報源が${unrecordedNames.length}件`,
        `対象: ${unrecordedNames.join("、")}`,
        "sources",
        undefined,
        "notice",
      );
    }
  }

  if (d.pipeline) {
    if (d.pipeline.check_error > 0) {
      push(
        "PIPELINE_CHECK_ERROR",
        "warn",
        `照合・再修正が完了せず ${d.pipeline.check_error}件`,
        nonEmpty(d.check_error_summary) ?? "詳細は「② 選定・生成・照合（AI）」を確認してください。",
        "pipeline",
      );
    }
    if (d.pipeline.generation_hold > 0) {
      push(
        "PIPELINE_GENERATION_HOLD",
        "warn",
        `原稿の生成に至らず ${d.pipeline.generation_hold}件`,
        nonEmpty(d.generation_summary) ?? "詳細は「② 選定・生成・照合（AI）」を確認してください。",
        "pipeline",
      );
    }
  }

  const criticalItems = items.filter((item) => item.severity === "critical");
  const infoItems = items.filter((item) => item.severity === "info");
  const warnItems = items.filter((item) => item.severity === "warn");
  return [...criticalItems, ...infoItems, ...warnItems];
}

export function evaluateDaySummary(d: InsightsEvalDay, opts: DayEvalOptions): DaySummaryEvaluation {
  const schedule = evaluateSchedule(
    d.day,
    opts.referenceNowMs,
    d.published,
    d.monitor,
    opts.operationStartDay,
    d.publication_integrity,
  );
  const beforeStart = schedule.isBeforeOperationStart;
  const expectedRunDay = isExpectedRunDay(d, opts);
  const sources = normalizeSourceOutcomes(d, {
    expectedRunDay,
    legacyDisplayNames: opts.legacyDisplayNames,
  });
  const attention = extractAttentionItems(d, opts);
  const actionItems = attention.filter((item) => item.bucket === "action");
  const noticeItems = attention.filter((item) => item.bucket === "notice");
  const hasCritical = actionItems.some((item) => item.severity === "critical");
  const hasWarn = actionItems.some((item) => item.severity === "warn");

  const tone: BannerTone = hasCritical
    ? "critical"
    : hasWarn
      ? "warn"
      : d.published !== null && d.published > 0
        ? "success"
        : "normal";

  let headline: string;
  if (schedule.editionRole === "next") {
    if (d.state === "FAILED") {
      headline = "次回配信の準備で失敗が発生しました";
    } else if (d.awaiting_primary) {
      headline = "次回配信は一次資料の確認待ちです";
    } else if (d.state === "DONE") {
      headline =
        d.pending != null && d.pending > 0
          ? `確認待ちの原稿が${d.pending.toLocaleString("ja-JP")}件あります（締切 06:45）`
          : "次回配信の収集・選定が完了しました";
    } else if (d.state === "PARTIAL") {
      headline = "次回配信の準備が一部未完了です";
    } else if (d.state === "RUNNING" || d.state === "WAITING") {
      headline = "次回配信を準備中です";
    } else if (d.state === null) {
      headline = "次回配信の準備状況（まだ開始前）";
    } else {
      headline = "次回配信の状態を確認してください";
    }
  } else if (beforeStart && !hasIssue(d) && d.state === null && d.drafts === null) {
    headline = "運転開始前の配信日です";
  } else if (d.publication_integrity === "UNAPPROVED") {
    headline = "未承認版の公開が検出されました";
  } else if (d.publication_integrity === "MISMATCH") {
    headline = "掲載内容に不一致が検出されました";
  } else if (d.publication_integrity === "MISSING") {
    headline =
      d.published === 0
        ? "掲載対象がありましたが、朝の掲載は0件でした"
        : "掲載対象がありましたが、朝の掲載結果を確認できません";
  } else if (d.publication_integrity === "PARTIAL") {
    headline =
      d.published !== null
        ? `一部のみ掲載しました（${d.published.toLocaleString("ja-JP")}件）`
        : "一部のみ掲載されました";
  } else if (schedule.publicationUnconfirmed) {
    headline = "朝の掲載件数を確定できません";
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
  } else if (schedule.editionRole === "today" && !schedule.isCutoffPassed && d.pending != null && d.pending > 0) {
    headline = `確認待ちの原稿が${d.pending.toLocaleString("ja-JP")}件あります（締切 06:45）`;
  } else if (schedule.editionRole === "today" && schedule.isCutoffPassed && schedule.isBeforeRelease) {
    if (d.drafts === 0) {
      headline = "承認締切を過ぎました（日次原稿はありません）";
    } else if (d.approved_at_cutoff === 0) {
      headline = "承認締切を過ぎました（締切時の承認 0 件・朝の掲載は確定待ち）";
    } else if (d.approved_at_cutoff != null && d.approved_at_cutoff > 0) {
      headline = `承認締切を過ぎました（締切時の承認 ${d.approved_at_cutoff.toLocaleString("ja-JP")} 件・07:00の掲載待ち）`;
    } else {
      headline = "承認締切を過ぎました。朝の掲載結果は未確定です";
    }
  } else if (d.approved) {
    headline = `日次原稿を${d.approved.toLocaleString("ja-JP")}件承認済みです`;
  } else if (d.drafts === 0) {
    headline = "日次原稿はまだありません";
  } else if (d.drafts && d.approved === 0) {
    headline = `日次原稿${d.drafts.toLocaleString("ja-JP")}件のうち、承認済みは0件です`;
  } else {
    headline = "日次原稿の結果を確認してください";
  }

  const cutoffValue =
    d.approved_at_cutoff != null
      ? `承認 ${d.approved_at_cutoff.toLocaleString("ja-JP")} 件`
      : beforeStart
        ? "開始前"
        : schedule.editionRole === "unknown"
          ? "時刻不明"
          : schedule.isCutoffPassed
            ? "締切経過（未記録）"
            : "締切前";

  const milestones: MilestoneItem[] = [
    { key: "cutoff", label: "06:45 締切時の承認", value: cutoffValue },
    { key: "published", label: "07:00 朝の掲載", value: schedule.publicationLabel },
    { key: "monitor", label: "07:15 日次監視", value: schedule.monitorLabel },
  ];

  return {
    schedule,
    sources,
    expectedRunDay,
    attention,
    actionItems,
    noticeItems,
    tone,
    headline,
    milestones,
  };
}

/** Why nothing is counted as public now, in the same cases as classifyTrendCell. */
export function missingVisibleLabel(
  d: Pick<InsightsEvalDay, "published" | "publication_integrity">,
  schedule: ScheduleEvaluation,
): string {
  if (hasIssue(d)) return "未確定";
  // Without a start or a clock, no time-based label.
  const untimed =
    schedule.isBeforeOperationStart ||
    (schedule.editionRole === "unknown" && !schedule.publicationMissing);
  return untimed ? "配信・追加なし" : schedule.publicationLabel;
}

export function classifyTrendCell(
  d: Pick<InsightsEvalDay, "day" | "monitor" | "publication_integrity" | TrendMetricKey>,
  key: TrendMetricKey,
  referenceNowMs: number | null,
  operationStartDay?: string | null,
): TrendCellClassification {
  const value = d[key];
  if (value != null) {
    return { kind: "value", value };
  }
  if (isUnconfirmed(d, key)) {
    return { kind: "unconfirmed", label: "未確定" };
  }
  if (isBeforeStart(d.day, operationStartDay)) {
    return { kind: "unmeasured", label: "—" };
  }
  const isPublication = key === "published" || key === "visible";
  if (isPublication && d.monitor != null) {
    return { kind: "missing", label: "欠測" };
  }
  if (isPublication && referenceNowMs !== null && Number.isFinite(referenceNowMs)) {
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
  if (article.discovery_source_ids != null) {
    const seen = new Set<string>();
    discoverySources = [];
    for (const id of article.discovery_source_ids) {
      if (typeof id !== "string" || id.length === 0 || seen.has(id)) continue;
      seen.add(id);
      discoverySources.push({ id, label: sourceDisplayNames?.get(id) ?? id });
    }
  }

  let evidenceSources: ResolvedEvidenceSource[] | null = null;
  if (article.evidence_sources != null) {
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
        url: isSafeSourceUrl(src.url) ? src.url : null,
        factIndices,
      };
    });
  }

  return { discoverySources, evidenceSources };
}
