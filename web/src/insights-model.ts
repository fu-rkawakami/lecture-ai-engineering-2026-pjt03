import type { components } from "./generated/admin-api.d.ts";

export type AdminDesk = components["schemas"]["Desk"];
export type AdminMetrics = components["schemas"]["Metrics"];
export type AdminInsights = components["schemas"]["Insights"];
export type AdminDay = components["schemas"]["Day"];
export type AdminPipeline = components["schemas"]["Pipeline"];
export type AdminFunnel = components["schemas"]["Funnel"];
export type AdminDiscovery = components["schemas"]["Discovery"];
export type AdminDiscoveryStops = components["schemas"]["DiscoveryStops"];
export type AdminRouteOutcome = components["schemas"]["RouteOutcome"];
export type AdminSearch = components["schemas"]["Search"];
export type AdminQuality = components["schemas"]["Quality"];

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

// Every Day field except the `day` identifier participates in activity detection.
export function hasDayActivity(d: AdminDay): boolean {
  return (
    hasNonEmptyText(d.state) ||
    hasNonEmptyText(d.monitor) ||
    hasNonEmptyText(d.monitor_note) ||
    hasNonEmptyText(d.zero_reason) ||
    hasNonEmptyText(d.generation_summary) ||
    hasNonEmptyText(d.check_error_summary) ||
    hasNonEmptyText(d.validation_summary) ||
    d.awaiting_primary === true ||
    d.published != null ||
    d.visible != null ||
    d.drafts != null ||
    d.approved != null ||
    d.received != null ||
    d.eligible != null ||
    d.related != null ||
    d.held != null ||
    d.edited != null ||
    d.questions != null ||
    d.approved_questions != null ||
    d.seconds != null ||
    d.cost != null ||
    d.durability_dated_count != null ||
    (d.features != null && d.features > 0) ||
    !!d.funnel ||
    !!d.discovery ||
    !!d.pipeline ||
    !!d.fact_replay ||
    (!!d.route_outcomes && Object.keys(d.route_outcomes).length > 0) ||
    !!(d.search_counts?.ja || d.search_counts?.en) ||
    validDiscoveryStops(d.discovery_stops).length > 0
  );
}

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

export function hasTrendData(days: readonly Pick<AdminDay, TrendMetricKey>[]): boolean {
  return TREND_METRIC_KEYS.some((k) => hasMetricData(days, k));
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
  days: readonly Pick<AdminDay, TrendMetricKey>[],
  sharedDaily?: boolean,
): boolean {
  return !sharedDaily ? days.length > 0 : days.length > 0 && hasTrendData(days);
}
