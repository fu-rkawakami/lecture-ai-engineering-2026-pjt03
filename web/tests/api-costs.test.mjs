import assert from "node:assert/strict";
import test from "node:test";
import { buildCostTableView, formatMicroUsd } from "../src/api-costs-model.ts";
import { parseSettingsSnapshot } from "../src/settings-snapshot.ts";

function makeCosts(overrides = {}) {
  return {
    day: "2027-01-14",
    incomplete: false,
    allocation: {
      openai: {
        daily: { spent: 300, reserved: 0 },
        development: { spent: 0, reserved: 0 },
        unallocated: { spent: 0, reserved: 0 },
        development_limit: 600_000,
        daily_available: 2_999_700,
        development_available: 600_000,
      },
      google: {
        daily: { spent: 200, reserved: 0 },
        development: { spent: 0, reserved: 500 },
        unallocated: { spent: 0, reserved: 0 },
        development_limit: 200_000,
        daily_available: 999_300,
        development_available: 199_500,
      },
    },
    providers: {
      openai: { today: 300, reserved: 0, ceiling: 3_000_000, month: 2_010_300, month_reserved: 0 },
      google: { today: 200, reserved: 500, ceiling: 1_000_000, month: 200, month_reserved: 500 },
    },
    total: { today: 500, reserved: 500, ceiling: 4_000_000, month: 2_010_500, month_reserved: 500 },
    ...overrides,
  };
}

test("1/14 -> 1/15 ceiling switch updates summary ceilings, allocation limits, and snapshot consistently", () => {
  const jan14 = makeCosts({
    day: "2027-01-14",
    providers: {
      openai: { today: 400_000, reserved: 50_000, ceiling: 3_000_000, month: 4_500_000, month_reserved: 50_000 },
      google: { today: 150_000, reserved: 25_000, ceiling: 1_000_000, month: 1_200_000, month_reserved: 25_000 },
    },
    total: { today: 550_000, reserved: 75_000, ceiling: 4_000_000, month: 5_700_000, month_reserved: 75_000 },
    allocation: {
      openai: {
        daily: { spent: 350_000, reserved: 50_000 },
        development: { spent: 50_000, reserved: 0 },
        unallocated: { spent: 0, reserved: 0 },
        development_limit: 600_000,
        daily_available: 2_550_000,
        development_available: 550_000,
      },
      google: {
        daily: { spent: 100_000, reserved: 25_000 },
        development: { spent: 50_000, reserved: 0 },
        unallocated: { spent: 0, reserved: 0 },
        development_limit: 200_000,
        daily_available: 825_000,
        development_available: 150_000,
      },
    },
  });

  // On 2027-01-15 the scheduled daily ceiling changes (e.g. $4.00 -> $2.50 total).
  const jan15 = makeCosts({
    day: "2027-01-15",
    providers: {
      openai: { today: 120_000, reserved: 0, ceiling: 1_750_000, month: 4_620_000, month_reserved: 0 },
      google: { today: 80_000, reserved: 10_000, ceiling: 750_000, month: 1_280_000, month_reserved: 10_000 },
    },
    total: { today: 200_000, reserved: 10_000, ceiling: 2_500_000, month: 5_900_000, month_reserved: 10_000 },
    allocation: {
      openai: {
        daily: { spent: 120_000, reserved: 0 },
        development: { spent: 0, reserved: 0 },
        unallocated: { spent: 0, reserved: 0 },
        development_limit: 350_000,
        daily_available: 1_630_000,
        development_available: 350_000,
      },
      google: {
        daily: { spent: 60_000, reserved: 10_000 },
        development: { spent: 20_000, reserved: 0 },
        unallocated: { spent: 0, reserved: 0 },
        development_limit: 150_000,
        daily_available: 660_000,
        development_available: 130_000,
      },
    },
  });

  const view14 = buildCostTableView(jan14, false);
  const view15 = buildCostTableView(jan15, false);

  assert.equal(view14.caption, "API費用の内訳　2027-01-14（日本時間・米ドル）");
  assert.equal(view15.caption, "API費用の内訳　2027-01-15（日本時間・米ドル）");

  const ceiling14 = view14.summaryRows.find((r) => r.key === "ceiling");
  const ceiling15 = view15.summaryRows.find((r) => r.key === "ceiling");
  assert.deepEqual(ceiling14, {
    key: "ceiling",
    label: "日額上限",
    openai: "$3.00",
    google: "$1.00",
    total: "$4.00",
  });
  assert.deepEqual(ceiling15, {
    key: "ceiling",
    label: "日額上限",
    openai: "$1.75",
    google: "$0.75",
    total: "$2.50",
  });

  assert.match(view14.allocation.limitSummary, /OpenAI \$0\.60、Gemini \$0\.20/);
  assert.match(view15.allocation.limitSummary, /OpenAI \$0\.35、Gemini \$0\.15/);
  assert.equal(
    view15.allocation.rows.find((r) => r.key === "openaidaily")?.available,
    "$1.63",
  );
  assert.equal(
    view15.allocation.rows.find((r) => r.key === "googledevelopment")?.available,
    "$0.13",
  );

  // Settings snapshot limit matches the switched 1/15 ceiling.
  const snap14 = parseSettingsSnapshot({ limit_micro_usd: 4_000_000, enabled: true });
  const snap15 = parseSettingsSnapshot({ limit_micro_usd: 2_500_000, enabled: true });
  assert.equal(formatMicroUsd(snap14.limit_micro_usd), ceiling14.total);
  assert.equal(formatMicroUsd(snap15.limit_micro_usd), ceiling15.total);
});

test("incomplete=true and allocation=null render partial totals safely without allocation table", () => {
  const partial = makeCosts({
    day: "2027-01-15",
    incomplete: true,
    allocation: null,
    providers: {
      openai: { today: 100_000, reserved: 0, ceiling: 1_750_000, month: 500_000, month_reserved: 0 },
      google: { today: 50_000, reserved: 0, ceiling: 750_000, month: 250_000, month_reserved: 0 },
    },
    // Total includes unattributed spend not assignable to OpenAI or Gemini.
    total: { today: 225_000, reserved: 10_000, ceiling: 2_500_000, month: 900_000, month_reserved: 10_000 },
  });

  const viewNull = buildCostTableView(partial, false);
  assert.equal(viewNull.allocation, null);
  assert.equal(viewNull.incompleteNote, "提供元が不明な費用は合計にのみ含みます。");
  assert.deepEqual(viewNull.summaryRows.find((r) => r.key === "today"), {
    key: "today",
    label: "本日",
    openai: "$0.10",
    google: "$0.05",
    total: "$0.225",
  });

  // allocation omitted (undefined) behaves identically to null.
  const { allocation: _omitted, ...withoutAllocation } = partial;
  const viewOmitted = buildCostTableView(withoutAllocation, true);
  assert.equal(viewOmitted.allocation, null);
  assert.equal(viewOmitted.incompleteNote, "提供元が不明な費用は合計にのみ含みます。");

  // Unallocated pool rows appear only when spent > 0 or reserved > 0, with "—" available.
  const withUnallocated = makeCosts({
    incomplete: false,
    allocation: {
      openai: {
        daily: { spent: 100_000, reserved: 0 },
        development: { spent: 0, reserved: 0 },
        unallocated: { spent: 12_500, reserved: 0 },
        development_limit: 350_000,
        daily_available: 1_637_500,
        development_available: 337_500,
      },
      google: {
        daily: { spent: 0, reserved: 0 },
        development: { spent: 0, reserved: 0 },
        unallocated: { spent: 0, reserved: 0 },
        development_limit: 150_000,
        daily_available: 750_000,
        development_available: 150_000,
      },
    },
  });
  const viewUnalloc = buildCostTableView(withUnallocated, false);
  assert.equal(viewUnalloc.incompleteNote, null);
  assert.deepEqual(
    viewUnalloc.allocation.rows.map((r) => r.key),
    ["openaidaily", "openaidevelopment", "openaiunallocated", "googledaily", "googledevelopment"],
  );
  assert.deepEqual(viewUnalloc.allocation.rows.find((r) => r.key === "openaiunallocated"), {
    key: "openaiunallocated",
    provider: "openai",
    pool: "unallocated",
    label: "OpenAI 未分類",
    spent: "$0.0125",
    reserved: "$0.00",
    available: "—",
    spentMicroUsd: 12_500,
    reservedMicroUsd: 0,
    availableMicroUsd: null,
  });
});

test("manual pool with active spend/reservations renders accurately and reconciles with provider and total sums", () => {
  // Mirrors allocations.py breakdown(): daily + manual + development + unallocated === provider,
  // and daily_available === manual_available === shared remaining room.
  const data = makeCosts({
    day: "2027-01-15",
    incomplete: false,
    providers: {
      openai: { today: 550_000, reserved: 150_000, ceiling: 3_000_000, month: 2_550_000, month_reserved: 150_000 },
      google: { today: 230_000, reserved: 70_000, ceiling: 1_000_000, month: 830_000, month_reserved: 70_000 },
    },
    total: { today: 780_000, reserved: 220_000, ceiling: 4_000_000, month: 3_380_000, month_reserved: 220_000 },
    allocation: {
      openai: {
        daily: { spent: 300_000, reserved: 50_000 },
        manual: { spent: 200_000, reserved: 100_000 },
        development: { spent: 50_000, reserved: 0 },
        unallocated: { spent: 0, reserved: 0 },
        daily_available: 2_300_000,
        manual_available: 2_300_000,
        development_limit: 600_000,
        development_available: 550_000,
      },
      google: {
        daily: { spent: 100_000, reserved: 20_000 },
        manual: { spent: 80_000, reserved: 40_000 },
        development: { spent: 40_000, reserved: 10_000 },
        unallocated: { spent: 10_000, reserved: 0 },
        daily_available: 700_000,
        manual_available: 700_000,
        development_limit: 200_000,
        development_available: 140_000,
      },
    },
  });

  const view = buildCostTableView(data, true);
  assert.ok(view.allocation);
  assert.deepEqual(
    view.allocation.rows.map((r) => r.key),
    [
      "openaidaily",
      "openaimanual",
      "openaidevelopment",
      "googledaily",
      "googlemanual",
      "googledevelopment",
      "googleunallocated",
    ],
  );
  assert.deepEqual(view.allocation.rows.find((r) => r.key === "openaimanual"), {
    key: "openaimanual",
    provider: "openai",
    pool: "manual",
    label: "OpenAI 手動運転",
    spent: "$0.20",
    reserved: "$0.10",
    available: "$2.30",
    spentMicroUsd: 200_000,
    reservedMicroUsd: 100_000,
    availableMicroUsd: 2_300_000,
  });
  assert.deepEqual(view.allocation.rows.find((r) => r.key === "googlemanual"), {
    key: "googlemanual",
    provider: "google",
    pool: "manual",
    label: "Gemini 手動運転",
    spent: "$0.08",
    reserved: "$0.04",
    available: "$0.70",
    spentMicroUsd: 80_000,
    reservedMicroUsd: 40_000,
    availableMicroUsd: 700_000,
  });
  assert.match(view.allocation.limitSummary, /定期処理・手動運転は検証の未使用分も使えます/);

  // Reconcile per-provider and grand totals against summary rows.
  for (const provider of ["openai", "google"]) {
    const providerRows = view.allocation.rows.filter((r) => r.provider === provider);
    const spentSum = providerRows.reduce((acc, r) => acc + r.spentMicroUsd, 0);
    const reservedSum = providerRows.reduce((acc, r) => acc + r.reservedMicroUsd, 0);
    assert.equal(spentSum, data.providers[provider].today, `${provider} spent sum`);
    assert.equal(reservedSum, data.providers[provider].reserved, `${provider} reserved sum`);
    const dailyRow = providerRows.find((r) => r.pool === "daily");
    const manualRow = providerRows.find((r) => r.pool === "manual");
    assert.equal(manualRow.availableMicroUsd, dailyRow.availableMicroUsd, `${provider} shared room`);
  }
  assert.equal(
    view.allocation.rows.reduce((acc, r) => acc + r.spentMicroUsd, 0),
    data.total.today,
  );
  assert.equal(
    view.allocation.rows.reduce((acc, r) => acc + r.reservedMicroUsd, 0),
    data.total.reserved,
  );
});

test("manual pool with zero usage renders $0.00 cleanly with shared remaining room", () => {
  const data = makeCosts({
    day: "2027-01-15",
    allocation: {
      openai: {
        daily: { spent: 300, reserved: 0 },
        manual: { spent: 0, reserved: 0 },
        development: { spent: 0, reserved: 0 },
        unallocated: { spent: 0, reserved: 0 },
        daily_available: 2_999_700,
        manual_available: 2_999_700,
        development_limit: 600_000,
        development_available: 600_000,
      },
      google: {
        daily: { spent: 200, reserved: 0 },
        manual: { spent: 0, reserved: 0 },
        development: { spent: 0, reserved: 500 },
        unallocated: { spent: 0, reserved: 0 },
        daily_available: 999_300,
        manual_available: 999_300,
        development_limit: 200_000,
        development_available: 199_500,
      },
    },
  });

  const view = buildCostTableView(data, false);
  const openaiManual = view.allocation.rows.find((r) => r.key === "openaimanual");
  const googleManual = view.allocation.rows.find((r) => r.key === "googlemanual");
  assert.deepEqual(openaiManual, {
    key: "openaimanual",
    provider: "openai",
    pool: "manual",
    label: "OpenAI 手動運転",
    spent: "$0.00",
    reserved: "$0.00",
    available: "$2.9997",
    spentMicroUsd: 0,
    reservedMicroUsd: 0,
    availableMicroUsd: 2_999_700,
  });
  assert.deepEqual(googleManual, {
    key: "googlemanual",
    provider: "google",
    pool: "manual",
    label: "Gemini 手動運転",
    spent: "$0.00",
    reserved: "$0.00",
    available: "$0.9993",
    spentMicroUsd: 0,
    reservedMicroUsd: 0,
    availableMicroUsd: 999_300,
  });
  assert.equal(
    view.allocation.rows.reduce((acc, r) => acc + r.spentMicroUsd, 0),
    data.total.today,
  );
  assert.equal(
    view.allocation.rows.reduce((acc, r) => acc + r.reservedMicroUsd, 0),
    data.total.reserved,
  );
});

test("legacy responses missing manual or manual_available fall back safely without crashing or NaN", () => {
  // 1) Pre-#172 response omitting both manual and manual_available.
  const legacy = makeCosts({ day: "2027-01-14" });
  const legacyView = buildCostTableView(legacy, false);
  assert.equal(legacyView.allocation.rows.some((r) => r.pool === "manual"), false);
  assert.match(legacyView.allocation.limitSummary, /定期処理は検証の未使用分も使えます/);
  for (const row of legacyView.allocation.rows) {
    assert.doesNotMatch(row.spent, /NaN/);
    assert.doesNotMatch(row.reserved, /NaN/);
    assert.doesNotMatch(row.available, /NaN/);
  }

  // 2) Explicit null manual / manual_available hides manual rows safely.
  const explicitNull = makeCosts({
    allocation: {
      openai: { ...legacy.allocation.openai, manual: null, manual_available: null },
      google: { ...legacy.allocation.google, manual: null, manual_available: null },
    },
  });
  const nullView = buildCostTableView(explicitNull, true);
  assert.equal(nullView.allocation.rows.some((r) => r.pool === "manual"), false);

  // 3) manual present while manual_available is missing / null / NaN falls back to "—",
  // and malformed numeric pool fields fall back to $0.00 instead of NaN.
  const partialManual = makeCosts({
    allocation: {
      openai: {
        ...legacy.allocation.openai,
        manual: { spent: 50_000, reserved: 10_000 },
        manual_available: undefined,
      },
      google: {
        ...legacy.allocation.google,
        manual: { spent: Number.NaN, reserved: undefined },
        manual_available: Number.NaN,
      },
    },
  });
  const partialView = buildCostTableView(partialManual, true);
  const openaiManual = partialView.allocation.rows.find((r) => r.key === "openaimanual");
  const googleManual = partialView.allocation.rows.find((r) => r.key === "googlemanual");
  assert.equal(openaiManual.spent, "$0.05");
  assert.equal(openaiManual.reserved, "$0.01");
  assert.equal(openaiManual.available, "—");
  assert.equal(openaiManual.availableMicroUsd, null);
  assert.equal(googleManual.spent, "$0.00");
  assert.equal(googleManual.reserved, "$0.00");
  assert.equal(googleManual.available, "—");
  assert.equal(googleManual.spentMicroUsd, 0);
  assert.equal(googleManual.reservedMicroUsd, 0);
  assert.equal(googleManual.availableMicroUsd, null);
});

test("manual-run (sharedDaily) and normal modes distinguish labels and state JST real-date aggregation accurately", () => {
  const data = makeCosts({ day: "2027-01-15" });
  const manualView = buildCostTableView(data, true);
  const normalView = buildCostTableView(data, false);

  // Manual run labels ceiling explicitly and explains that BOTH aggregation day and ceiling are JST real dates.
  assert.equal(manualView.summaryRows.find((r) => r.key === "ceiling")?.label, "日額上限（実日付基準）");
  assert.ok(manualView.sharedDailyNote);
  assert.match(manualView.sharedDailyNote, /費用の集計日（2027-01-15）と日額上限はともに日本時間の実日付基準/);
  assert.match(manualView.sharedDailyNote, /仮想日ではありません/);
  assert.doesNotMatch(manualView.sharedDailyNote, /仮想日の場合があり/);
  assert.doesNotMatch(manualView.sharedDailyNote, /同じ日の値とは限りません/);

  // Normal delivery uses the plain label and omits the manual-run note.
  assert.equal(normalView.summaryRows.find((r) => r.key === "ceiling")?.label, "日額上限");
  assert.equal(normalView.sharedDailyNote, null);

  // Both modes format micro-USD rows identically.
  assert.deepEqual(
    manualView.summaryRows.map(({ openai, google, total }) => ({ openai, google, total })),
    normalView.summaryRows.map(({ openai, google, total }) => ({ openai, google, total })),
  );
});
