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
  manual?: CostPool | null;
  development: CostPool;
  unallocated: CostPool;
  daily_available: number;
  manual_available?: number | null;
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

export type AllocationPoolKey = "daily" | "manual" | "development" | "unallocated";

export type AllocationRow = {
  key: string;
  provider: "openai" | "google";
  pool: AllocationPoolKey;
  label: string;
  spent: string;
  reserved: string;
  available: string;
  spentMicroUsd: number;
  reservedMicroUsd: number;
  availableMicroUsd: number | null;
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

function finiteMicroUsd(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function safeMicroUsd(value: unknown): number {
  return finiteMicroUsd(value) ?? 0;
}

function parsePool(raw: unknown): CostPool | null {
  if (raw == null || typeof raw !== "object" || Array.isArray(raw)) return null;
  const obj = raw as { spent?: unknown; reserved?: unknown };
  return {
    spent: safeMicroUsd(obj.spent),
    reserved: safeMicroUsd(obj.reserved),
  };
}

export function formatMicroUsd(microUsd: number): string {
  return usd.format(safeMicroUsd(microUsd) / 1_000_000);
}

const SUMMARY_ROWS: readonly [string, keyof CostLine][] = [
  ["本日", "today"],
  ["本日の未精算", "reserved"],
  ["日額上限", "ceiling"],
  ["今月累計", "month"],
  ["今月の未精算", "month_reserved"],
];

const POOL_LABELS: Record<AllocationPoolKey, string> = {
  daily: "定期",
  manual: "手動運転",
  development: "検証",
  unallocated: "未分類",
};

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
    let hasManualPool = false;
    for (const id of ["openai", "google"] as const) {
      const a = data.allocation[id];
      if (!a) continue;
      const name = id === "openai" ? "OpenAI" : "Gemini";
      for (const pool of ["daily", "manual", "development", "unallocated"] as const) {
        const parsed = parsePool(a[pool]);
        if (pool === "manual") {
          if (!parsed) continue;
          hasManualPool = true;
        }
        const { spent, reserved } = parsed ?? { spent: 0, reserved: 0 };
        if (pool === "unallocated" && !spent && !reserved) continue;

        let availableMicroUsd: number | null;
        if (pool === "unallocated") {
          availableMicroUsd = null;
        } else if (pool === "daily") {
          availableMicroUsd = finiteMicroUsd(a.daily_available);
        } else if (pool === "manual") {
          availableMicroUsd = finiteMicroUsd(a.manual_available);
        } else {
          availableMicroUsd = finiteMicroUsd(a.development_available);
        }

        rows.push({
          key: id + pool,
          provider: id,
          pool,
          label: `${name} ${POOL_LABELS[pool]}`,
          spent: formatMicroUsd(spent),
          reserved: formatMicroUsd(reserved),
          available: availableMicroUsd === null ? "—" : formatMicroUsd(availableMicroUsd),
          spentMicroUsd: spent,
          reservedMicroUsd: reserved,
          availableMicroUsd,
        });
      }
    }
    const sharedRoomSubject = hasManualPool ? "定期処理・手動運転" : "定期処理";
    allocation = {
      rows,
      limitSummary: `本日の検証上限は、OpenAI ${formatMicroUsd(data.allocation.openai?.development_limit ?? 0)}、Gemini ${formatMicroUsd(data.allocation.google?.development_limit ?? 0)}です。${sharedRoomSubject}は検証の未使用分も使えます。予約可能額は共通の残り枠を含むため合算できません。未分類の過去分も検証の枠から差し引きます。`,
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
