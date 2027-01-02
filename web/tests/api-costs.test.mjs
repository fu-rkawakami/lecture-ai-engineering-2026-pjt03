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
    label: "OpenAI 未分類",
    spent: "$0.0125",
    reserved: "$0.00",
    available: "—",
  });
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
