// View model for API cost breakdown.
// The cost ledger (PROBE_DAY#) is always aggregated on JST real dates, even during manual runs.

export type CostLine = {
  today: number;
  reserved: number;
  month: number;
  month_reserved: number;
  ceiling: number;
};

export type CostPool = {
  reserved: number;
  spent: number;
};

export type ProviderAllocation = {
  daily: CostPool;
  development: CostPool;
  unallocated: CostPool;
  daily_available: number;
  development_limit: number;
  development_available: number;
};

export type ApiCosts = {
  allocation?: Record<"openai" | "google", ProviderAllocation> | null;
  day: string;
  providers: { openai: CostLine; google: CostLine };
  total: CostLine;
  incomplete: boolean;
};

export type CostSummaryRow = {
  key: keyof CostLine;
  label: string;
  openai: string;
  google: string;
  total: string;
};

export type AllocationRow = {
  key: string;
  label: string;
  spent: string;
  reserved: string;
  available: string;
};

export type CostTableViewModel = {
  caption: string;
  summaryRows: CostSummaryRow[];
  sharedDailyNote: string | null;
  allocation: {
    rows: AllocationRow[];
    limitSummary: string;
  } | null;
  incompleteNote: string | null;
};

const usd = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 6,
});

export function formatMicroUsd(microUsd: number): string {
  return usd.format(microUsd / 1_000_000);
}

const SUMMARY_ROWS: readonly [string, keyof CostLine][] = [
  ["本日", "today"],
  ["本日の未精算", "reserved"],
  ["日額上限", "ceiling"],
  ["今月累計", "month"],
  ["今月の未精算", "month_reserved"],
];

export function buildCostTableView(
  data: ApiCosts,
  sharedDaily = false,
): CostTableViewModel {
  const summaryRows: CostSummaryRow[] = SUMMARY_ROWS.map(([label, key]) => ({
    key,
    label: key === "ceiling" && sharedDaily ? "日額上限（実日付基準）" : label,
    openai: formatMicroUsd(data.providers.openai[key]),
    google: formatMicroUsd(data.providers.google[key]),
    total: formatMicroUsd(data.total[key]),
  }));

  const sharedDailyNote = sharedDaily
    ? `手動運転でも、費用の集計日（${data.day}）と日額上限はともに日本時間の実日付基準で集計・適用されます（仮想日ではありません）。`
    : null;

  let allocation: CostTableViewModel["allocation"] = null;
  if (data.allocation) {
    const rows: AllocationRow[] = [];
    for (const id of ["openai", "google"] as const) {
      const a = data.allocation[id];
      const name = id === "openai" ? "OpenAI" : "Gemini";
      for (const pool of ["daily", "development", "unallocated"] as const) {
        const { spent, reserved } = a[pool];
        if (pool === "unallocated" && !spent && !reserved) continue;
        rows.push({
          key: id + pool,
          label: `${name} ${pool === "daily" ? "定期" : pool === "development" ? "検証" : "未分類"}`,
          spent: formatMicroUsd(spent),
          reserved: formatMicroUsd(reserved),
          available:
            pool === "unallocated"
              ? "—"
              : formatMicroUsd(pool === "daily" ? a.daily_available : a.development_available),
        });
      }
    }
    allocation = {
      rows,
      limitSummary: `本日の検証上限は、OpenAI ${formatMicroUsd(data.allocation.openai.development_limit)}、Gemini ${formatMicroUsd(data.allocation.google.development_limit)}です。定期処理は検証の未使用分も使えます。予約可能額は共通の残り枠を含むため合算できません。未分類の過去分も検証の枠から差し引きます。`,
    };
  }

  return {
    caption: `API費用の内訳　${data.day}（日本時間・米ドル）`,
    summaryRows,
    sharedDailyNote,
    allocation,
    incompleteNote: data.incomplete ? "提供元が不明な費用は合計にのみ含みます。" : null,
  };
}
