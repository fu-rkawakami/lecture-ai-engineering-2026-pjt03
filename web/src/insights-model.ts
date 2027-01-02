import type { components } from "./generated/admin-api.d.ts";

export type AdminDesk = components["schemas"]["Desk"];
export type AdminSettingsSnapshot = components["schemas"]["SettingsSnapshot"];
export type AdminMetrics = components["schemas"]["Metrics"];
export type AdminInsights = components["schemas"]["Insights"];
export type AdminDay = components["schemas"]["Day"];
export type AdminPipeline = components["schemas"]["Pipeline"];
export type AdminDiscoveryStops = components["schemas"]["DiscoveryStops"];
export type AdminRouteOutcome = components["schemas"]["RouteOutcome"];
export type AdminSourceOutcome = components["schemas"]["SourceOutcome"];
export type AdminEvidenceSource = components["schemas"]["EvidenceSource"];

export type DiscoveryStopKey = keyof AdminDiscoveryStops;

// Compile-time exhaustive registry synced with contracts/admin-openapi.yaml DiscoveryStops (25 keys).
const DISCOVERY_STOP_MAP: Record<DiscoveryStopKey, true> = {
  "利用許可・資料の確認待ち": true,
  "同日・同名の発表を確認": true,
  "Hub・公式発表との対応を確認": true,
  "公式リンク候補・資料の確認待ち": true,
  "公式発表のリンク未特定": true,
  "Hub・既出または初検出の対象外": true,
  "Hub・登録企業の新着を確認": true,
  "Hub・その他の新着を確認": true,
  "自動照合の取得先上限": true,
  "複数の許可に一致": true,
  "資料と一致せず": true,
  "既出・対象外": true,
  "出典未確定": true,
  "鮮度切れ": true,
  "原稿作成の許可・対象外": true,
  "照合不通過": true,
  "選定対象外": true,
  "作成枠の上限": true,
  "原稿作成保留": true,
  "選定の入力上限": true,
  "選定の出力上限": true,
  "原稿生成の出力上限": true,
  "照合の出力上限": true,
  "選定に進まず": true,
  "一覧上限で内訳未確定": true,
};

export const DISCOVERY_STOP_KEYS = Object.keys(DISCOVERY_STOP_MAP) as DiscoveryStopKey[];

export function validDiscoveryStops(
  stops?: AdminDiscoveryStops | Record<string, unknown> | null,
): [DiscoveryStopKey, number][] {
  if (!stops || typeof stops !== "object") return [];
  const entries: [DiscoveryStopKey, number, number][] = [];
  DISCOVERY_STOP_KEYS.forEach((key, order) => {
    const value = (stops as Record<string, unknown>)[key];
    if (typeof value === "number" && Number.isInteger(value) && value > 0) {
      entries.push([key, value, order]);
    }
  });
  entries.sort((a, b) => b[1] - a[1] || a[2] - b[2]);
  return entries.map(([key, value]) => [key, value]);
}

export type TrendMetricKey = "visible" | "published" | "received" | "seconds" | "cost";

export const TREND_METRIC_KEYS: readonly TrendMetricKey[] = [
  "visible",
  "published",
  "received",
  "seconds",
  "cost",
];

const hasNonEmptyText = (value?: string | null) => typeof value === "string" && value.length > 0;
const hasValue = (value: unknown) => value != null;

type DayActivityField = Exclude<keyof AdminDay, "day">;

// Compile-time exhaustive map: adding a field to AdminDay forces an explicit activity check here.
const DAY_ACTIVITY_CHECKS: Record<DayActivityField, (d: AdminDay) => boolean> = {
  state: (d) => hasNonEmptyText(d.state),
  monitor: (d) => hasNonEmptyText(d.monitor),
  updated_at: () => false,
  monitor_note: (d) => hasNonEmptyText(d.monitor_note),
  awaiting_primary: (d) => d.awaiting_primary === true,
  zero_reason: (d) => hasNonEmptyText(d.zero_reason),
  received: (d) => hasValue(d.received),
  eligible: (d) => hasValue(d.eligible),
  related: (d) => hasValue(d.related),
  held: (d) => hasValue(d.held),
  drafts: (d) => hasValue(d.drafts),
  approved: (d) => hasValue(d.approved),
  pending: (d) => hasValue(d.pending),
  reviewed: (d) => hasValue(d.reviewed),
  reviewed_edited: (d) => hasValue(d.reviewed_edited),
  approved_at_cutoff: (d) => hasValue(d.approved_at_cutoff),
  publishable_at_release: (d) => hasValue(d.publishable_at_release),
  publication_limit: () => false,
  publication_integrity: (d) => hasNonEmptyText(d.publication_integrity),
  published: (d) => hasValue(d.published),
  visible: (d) => hasValue(d.visible),
  features: (d) => d.features != null && d.features > 0,
  edited: (d) => hasValue(d.edited),
  questions: (d) => hasValue(d.questions),
  approved_questions: (d) => hasValue(d.approved_questions),
  seconds: (d) => hasValue(d.seconds),
  cost: (d) => hasValue(d.cost),
  generation_summary: (d) => hasNonEmptyText(d.generation_summary),
  check_error_summary: (d) => hasNonEmptyText(d.check_error_summary),
  validation_summary: (d) => hasNonEmptyText(d.validation_summary),
  durability_dated_count: (d) => hasValue(d.durability_dated_count),
  pipeline: (d) => !!d.pipeline,
  funnel: (d) => !!d.funnel,
  discovery: (d) => !!d.discovery,
  discovery_stops: (d) => validDiscoveryStops(d.discovery_stops).length > 0,
  route_outcomes: (d) => !!d.route_outcomes && Object.keys(d.route_outcomes).length > 0,
  search_counts: (d) => !!(d.search_counts?.ja || d.search_counts?.en),
  fact_replay: (d) => !!d.fact_replay,
  source_outcomes: (d) =>
    Array.isArray(d.source_outcomes) &&
    d.source_outcomes.some(
      (outcome) =>
        hasNonEmptyText(outcome?.status) &&
        outcome.status !== "NOT_RUN" &&
        outcome.status !== "UNRECORDED",
    ),
};

const DAY_ACTIVITY_CHECK_LIST = Object.values(DAY_ACTIVITY_CHECKS);

export function hasDayActivity(d: AdminDay): boolean {
  return DAY_ACTIVITY_CHECK_LIST.some((check) => check(d));
}

type IssueRecord = Pick<AdminDay, "published"> & { publication_integrity?: string | null };
type TrendRow = Pick<AdminDay, TrendMetricKey> & IssueRecord;

// Without an issue both are null. One in the older format has its count, but no integrity.
export const hasIssue = (d: IssueRecord) =>
  d.published != null || !!d.publication_integrity;

/** The issue was recorded, but this count of it cannot be confirmed. */
export const isUnconfirmed = (d: IssueRecord & Partial<TrendRow>, key: TrendMetricKey) =>
  (key === "published" || key === "visible") && d[key] == null && hasIssue(d);

/** A day with an integrity warning must not get an ordinary reason for zero as well. */
export const canExplainZero = (d: Partial<IssueRecord>) =>
  !d.publication_integrity || d.publication_integrity === "OK";

/** zero_reason explains the morning only, not why nothing is public now. */
export const morningZeroReason = (d: IssueRecord & Pick<AdminDay, "zero_reason">) =>
  (d.published === 0 && canExplainZero(d) && d.zero_reason) || undefined;

export function hasMetricData(
  days: readonly Pick<AdminDay, TrendMetricKey>[],
  key: TrendMetricKey,
): boolean {
  return days.some((d) => d[key] != null);
}

export function initialTrendMetric(
  days: readonly Pick<AdminDay, TrendMetricKey>[],
): TrendMetricKey {
  return TREND_METRIC_KEYS.find((k) => hasMetricData(days, k)) ?? "visible";
}

// An unconfirmed count is a record, too.
export function hasTrendRecord(days: readonly TrendRow[], key: TrendMetricKey): boolean {
  return hasMetricData(days, key) || days.some((d) => isUnconfirmed(d, key));
}

export function hasTrendData(days: readonly TrendRow[]): boolean {
  return TREND_METRIC_KEYS.some((k) => hasTrendRecord(days, k));
}

export function isInitialEmptySharedDay(
  days: readonly AdminDay[],
  d: AdminDay,
  sharedDaily?: boolean,
  missing?: boolean,
): boolean {
  return sharedDaily === true && days.length === 1 && !hasDayActivity(d) && !missing;
}

export function shouldShowTrend(
  days: readonly TrendRow[],
  sharedDaily?: boolean,
): boolean {
  return !sharedDaily ? days.length > 0 : days.length > 0 && hasTrendData(days);
}
