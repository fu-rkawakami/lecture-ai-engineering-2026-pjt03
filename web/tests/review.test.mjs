import assert from "node:assert/strict";
import test from "node:test";
import { editableFields, repairLabel } from "../src/review-model.ts";
import { countStatus, draftStatus, filtered, groupOf, publicationLabel, reserveLabel, reviewRows, rowDate, slotStatus, toneOfStatus, warningCounts, withoutClosed } from "../src/review-queue.ts";

const daily = (id, overrides = {}) => ({
  key: `daily:${id}:1`,
  item: {
    id,
    version: 1,
    date: "2026-12-10",
    state: "READY",
    editable: true,
    title: `Title ${id}`,
    summary: `Summary ${id}`,
    explanation: "",
    focus: "",
    discussion: "",
    primary: 0,
    why: "",
    strength: "",
    original_title: `Original ${id}`,
    url: `https://example.test/${id}`,
    facts: [],
    source_version: "1",
    claims: [],
    flags: [],
    with_question: false,
    ...overrides,
  },
});

const filters = (overrides = {}) => ({
  bucket: "all",
  query: "",
  kind: "all",
  from: "",
  to: "",
  ...overrides,
});

const keys = (rows) => rows.map((row) => row.key);

test("daily duplicates across versions, filters and pages are flagged", () => {
  const id = "a".repeat(64);
  const drafts = [
    daily(id, {state: "APPROVED"}).item,
    ...Array.from({length: 12}, (_, i) => daily(String(i)).item),
    daily(id, {state: "APPROVED"}).item,
    daily(id, {state: "HIDDEN", version: 2}).item,
  ];
  const rows = reviewRows(drafts);
  assert.equal(new Set(keys(rows)).size, rows.length);
  assert.equal(rows.filter(r => r.duplicateId).length, 3);
  assert.ok(filtered(rows, filters({bucket: "published"})).every(r => r.duplicateId));
});

test("shared slot preview distinguishes eligible approvals from ended one-day replay", () => {
  const slots = { day: "2026-12-23", limit: 5, approved: 5 };
  const ready = daily("r", { fact_replay: true, slots });
  assert.match(slotStatus(ready.item), /掲載枠を超え/);
  const approved = daily("a", { state: "APPROVED", fact_replay: true, slots: { ...slots, approved: 6, rank: 6 } });
  assert.match(slotStatus(approved.item), /6位（枠外）/);
  assert.equal(groupOf(approved), "published");
  assert.match(slotStatus({ ...approved.item, slots: { ...slots, rank: 5 } }), /5位（枠内）/);
  const ended = daily("e", { state: "APPROVED", fact_replay: true, publication_closed: true });
  assert.equal(draftStatus(ended.item), "NOT_LISTED");
  assert.equal(groupOf(ended), "history");
  assert.match(slotStatus(ended.item), /繰り越しません/);
  assert.equal(slotStatus(daily("legacy").item), "");
});

test("groupOf maps daily states to buckets", () => {
  const cases = [
    [daily("r1", { state: "READY" }), "ready"],
    [daily("r2", { state: "READY", carried: true }), "ready"],
    [daily("r4", { state: "READY", expired: true }), "history"],
    [daily("r5", { state: "READY", carried: true, expired: true }), "history"],
    [daily("r6", { state: "READY", approval_closed: true }), "history"],
    [daily("expired", { state: "HELD", expired: true }), "history"],
    [daily("h1", { state: "HELD" }), "held"],
    [daily("h2", { state: "AUDIT" }), "history"],
    [daily("h3", { state: "RECHECK" }), "held"],
    [daily("h4", { state: "REWRITE" }), "held"],
    [daily("a1", { state: "APPROVED" }), "published"],
    [daily("p1", { state: "PUBLISHED" }), "published"],
    [daily("x1", { state: "REJECTED" }), "history"],
    [daily("x2", { state: "HIDDEN" }), "history"],
    [daily("x3", { state: "OTHER" }), "history"],
  ];

  for (const [row, expected] of cases) {
    assert.equal(groupOf(row), expected, row.key);
  }
});

test("rowDate uses approval_day for daily rows unless approval_closed", () => {
  assert.equal(rowDate(daily("d1", { date: "2026-12-08", approval_day: "2026-12-12" })), "2026-12-12");
  assert.equal(
    rowDate(daily("d2", { date: "2026-12-08", approval_day: "2026-12-12", approval_closed: true })),
    "2026-12-08",
  );
  assert.equal(rowDate(daily("d3", { date: "2026-12-08" })), "2026-12-08");
  assert.equal(rowDate(daily("d4", { date: "2026-12-08", approval_day: "" })), "2026-12-08");
});

test("filtered filters by bucket and preserves input order", () => {
  const held = daily("h", { state: "HELD" });
  const readyDaily = daily("rd", { state: "READY", carried: true });
  const published = daily("p", { state: "PUBLISHED" });
  const expired = daily("e", { state: "READY", expired: true });
  const approved = daily("a", { state: "APPROVED" });
  const rows = [held, readyDaily, published, expired, approved];

  assert.deepEqual(keys(filtered(rows, filters({ bucket: "all" }))), keys(rows));
  assert.deepEqual(keys(filtered(rows, filters({ bucket: "ready" }))), [readyDaily.key]);
  assert.deepEqual(keys(filtered(rows, filters({ bucket: "held" }))), [held.key]);
  assert.deepEqual(keys(filtered(rows, filters({ bucket: "published" }))), [published.key, approved.key]);
  assert.deepEqual(keys(filtered(rows, filters({ bucket: "history" }))), [expired.key]);
});

test("filtered treats release_granted daily rows as product", () => {
  const paper = daily("p", { release_granted: false });
  const unset = daily("u");
  const granted = daily("g", { release_granted: true });
  const rows = [paper, unset, granted];

  assert.deepEqual(keys(filtered(rows, filters({ kind: "product" }))), [granted.key]);
  assert.deepEqual(keys(filtered(rows, filters({ kind: "paper" }))), [paper.key, unset.key]);
  assert.deepEqual(keys(filtered(rows, filters({ kind: "all" }))), keys(rows));
});

test("filtered applies inclusive ISO date bounds using rowDate", () => {
  const byApproval = daily("1", { date: "2026-12-01", approval_day: "2026-12-10" });
  const closed = daily("2", { date: "2026-12-05", approval_day: "2026-12-10", approval_closed: true });
  const middle = daily("3", { date: "2026-12-12" });
  const after = daily("4", { date: "2026-12-13" });
  const rows = [byApproval, closed, middle, after];

  assert.deepEqual(
    keys(filtered(rows, filters({ from: "2026-12-10", to: "2026-12-12" }))),
    [byApproval.key, middle.key],
  );
  assert.deepEqual(keys(filtered(rows, filters({ from: "2026-12-12" }))), [middle.key, after.key]);
  assert.deepEqual(keys(filtered(rows, filters({ to: "2026-12-10" }))), [byApproval.key, closed.key]);
});

test("filtered matches query with NFKC, case-insensitive whitespace AND across title and summary", () => {
  const d1 = daily("1", { title: "ＡＩ Model Launch", summary: "Benchmark gains on 2026 suite" });
  const d2 = daily("2", { title: "AI Model", summary: "No metrics" });
  const d3 = daily("3", { title: "Release ａｉ", summary: "Fast ２０２６ rollout" });
  const rows = [d1, d2, d3];

  assert.deepEqual(keys(filtered(rows, filters({ query: "  ai\u30002026 " }))), [d1.key, d3.key]);
  assert.deepEqual(keys(filtered(rows, filters({ query: "ＡＩ BENCHMARK" }))), [d1.key]);
  assert.deepEqual(keys(filtered(rows, filters({ query: "ai rollout" }))), [d3.key]);
  assert.deepEqual(keys(filtered(rows, filters({ query: "  \u3000 " }))), keys(rows));
  assert.deepEqual(keys(filtered(rows, filters({ query: "missing" }))), []);
});

test("filtered combines bucket, kind, date range, and query", () => {
  const match = daily("m", {
    state: "READY",
    release_granted: true,
    date: "2026-12-01",
    approval_day: "2026-12-10",
    title: "Release Alpha",
    summary: "SDK 2.0",
  });
  const wrongKind = daily("k", {
    state: "READY",
    date: "2026-12-10",
    title: "Release Alpha",
    summary: "SDK 2.0",
  });
  const wrongBucket = daily("b", {
    state: "HELD",
    release_granted: true,
    date: "2026-12-10",
    title: "Release Alpha",
    summary: "SDK 2.0",
  });
  const wrongDate = daily("d", { state: "READY", release_granted: true, date: "2026-12-15", title: "Release Alpha", summary: "SDK 2.0" });
  const wrongQuery = daily("q", { state: "READY", release_granted: true, date: "2026-12-10", title: "Release Beta", summary: "SDK 2.0" });

  assert.deepEqual(
    keys(
      filtered(
        [wrongKind, wrongBucket, match, wrongDate, wrongQuery],
        filters({ bucket: "ready", kind: "product", from: "2026-12-10", to: "2026-12-10", query: "alpha sdk" }),
      ),
    ),
    [match.key],
  );
});

test("the editor preserves short and detailed article shapes with or without a related perspective", () => {
  for (const detail of [undefined, "本文"]) {
    const legacy = editableFields({ detail });
    assert.equal(Object.hasOwn(legacy, "detail"), !!detail);
    assert.equal(Object.hasOwn(legacy, "related_note"), false);
    const linked = editableFields({ detail, related_note: "費用の差も検討しよう。" });
    assert.deepEqual(linked, { ...legacy, related_note: "関連講義の視点" });
    assert.match(repairLabel({ field: "related_note", reason: "EVIDENCE_REQUIRED" }), /関連講義の視点/);
  }
});

test("only open corrections require action; the final recheck stays in progress", () => {
  const product = { state: "HELD", release_hold: true, editable: false };
  for (const flags of [{edit_closed: true}, {manual_count: 3}, {release_hold: false}]) {
    const row = daily("closed", {...product, ...flags});
    assert.equal(draftStatus(row.item), "EDIT_CLOSED");
    assert.equal(groupOf(row), "history");
  }
  assert.equal(groupOf(daily("waiting", product)), "held");
  assert.equal(groupOf(daily("return", {...product, release_hold: false, returnable: true})), "held");
  const checking = daily("final", {...product, state: "RECHECK", manual_count: 3, edit_closed: true});
  assert.equal(groupOf(checking), "held");
  assert.equal(toneOfStatus(checking.item.state), "revising");
  assert.equal(groupOf(daily("expired", {...checking.item, expired: true})), "history");
});

test("all includes each matching daily draft in exactly one of four groups with distinct tones", () => {
  const rows = reviewRows(
    ["AUDIT", "PUBLISHED", "APPROVED", "REWRITE", "HELD", "RECHECK", "READY"].map(
      state => daily(state, {state}).item
    )
  );
  const groups = ["ready", "held", "published", "history"];
  assert.deepEqual(rows.map(groupOf), ["ready", "held", "held", "held", "published", "published", "history"]);
  assert.deepEqual(rows.map(r => r.item.state), ["READY", "HELD", "REWRITE", "RECHECK", "APPROVED", "PUBLISHED", "AUDIT"]);
  assert.equal(toneOfStatus("RECHECK"), "revising");
  assert.equal(toneOfStatus("REWRITE"), "revising");
  assert.equal(toneOfStatus("APPROVED"), "approved");
  assert.equal(toneOfStatus("REJECTED"), "rejected");
  assert.equal(toneOfStatus("READY"), "ready");
  assert.equal(toneOfStatus("HELD"), "held");
  assert.equal(toneOfStatus("PUBLISHED"), "published");
  assert.equal(toneOfStatus("AUDIT"), "history");
  const closedRows = reviewRows([
    daily("exp_held", { state: "HELD", expired: true }).item,
    daily("closed_app", { state: "APPROVED", publication_closed: true }).item,
    daily("active_pub", { state: "PUBLISHED" }).item,
  ]);
  assert.deepEqual(closedRows.map(r => r.item.id), ["active_pub", "exp_held", "closed_app"]);
  assert.deepEqual(closedRows.map(groupOf), ["published", "history", "history"]);
  for (const kind of ["all", "paper", "product"]) {
    const parts = groups.flatMap(bucket => filtered(rows, filters({bucket, kind})));
    assert.deepEqual(keys(parts), keys(filtered(rows, filters({kind}))));
  }
});

import { firstRunReason, morning, outcome } from "../src/edition.ts";

const edition = {day: "2026-12-23", published: null, monitor: null, drafts: 0, approved: 0, state: "DONE"};
const jst = clock => Date.parse("2026-12-23T" + clock + "+09:00");

test("配信分の朝になるまで未記録の警告を出さず、掲載と動作確認を区別する", () => {
  const before = morning(edition, jst("06:59:59"));
  assert.equal(before.publication, "掲載前");
  assert.equal(before.check, "確認前");
  assert.equal(before.refresh, false);
  assert.equal(morning(edition, jst("07:00:00")).publication, "結果待ち");
  assert.equal(morning(edition, jst("07:17:59")).refresh, false);
  assert.equal(morning(edition, jst("07:18:00")).refresh, true);
  assert.equal(outcome(edition, jst("07:18:00")), "朝の掲載結果を確認できません");
  const zero = {...edition, published: 0, monitor: "OK"};
  assert.equal(morning(zero, jst("07:30:00")).publication, "0 件");
  assert.equal(outcome(zero, jst("07:30:00")), "朝の掲載はありませんでした");
  assert.equal(morning({...zero, monitor:null}, jst("07:30:00")).refresh, true);
});

test("初回の出典不足・鮮度・照合を分け、未計測や処理中から理由を推定しない", () => {
  const first = {...edition, funnel:{merged:50, evidence:0}};
  assert.match(firstRunReason(first), /候補50件.*出典資料/);
  assert.equal(firstRunReason({...first,state:"RUNNING"}), undefined);
  assert.equal(firstRunReason({...edition,funnel:{merged:50,evidence:null}}),undefined);
  assert.match(firstRunReason({...edition,funnel:{evidence:2,fresh:0}}), /鮮度/);
  assert.match(firstRunReason({...edition,funnel:{checked:2,drafted:0}}), /判定が出た2件/);
  assert.match(outcome({...first, drafts:1, approved:1}, jst("06:00:00")), /承認済み/);
  assert.match(outcome({...first, published:2, monitor:"CHECK_REQUIRED"}, jst("08:00:00")), /朝に2件掲載/);
});

test("reserve hint belongs only to a new, eligible, still open daily draft", () => {
  const item = daily("candidate", { state: "READY", approval_day: "2026-12-25",
    approval_last: "2026-12-26", reserve_suggestion: true }).item;
  assert.equal(reserveLabel(item), "翌日への繰越候補");
  for (const excluded of [{ state: "APPROVED" }, { carried: true }, { fact_replay: true },
    { approval_closed: true }, { expired: true }, { reserve_suggestion: false },
    { approval_last: "2026-12-25" }, { approval_day: undefined }]) {
    assert.equal(reserveLabel({ ...item, ...excluded }), "");
  }
});

import {
  DISCOVERY_STOP_KEYS,
  hasDayActivity,
  hasMetricData,
  hasTrendRecord,
  hasTrendData,
  initialTrendMetric,
  morningZeroReason,
  isInitialEmptySharedDay,
  shouldShowTrend,
  validDiscoveryStops,
} from "../src/insights-model.ts";

const ADDED_STOP_KEYS = ["選定の入力上限", "選定の出力上限", "照合の出力上限"];

const emptyDay = (day = "2026-12-18", overrides = {}) => ({
  day,
  state: null,
  monitor: null,
  received: null,
  eligible: null,
  related: null,
  held: null,
  drafts: null,
  approved: null,
  published: null,
  visible: null,
  features: 0,
  edited: null,
  questions: null,
  approved_questions: null,
  seconds: null,
  cost: null,
  updated_at: null,
  pending: null,
  reviewed: null,
  reviewed_edited: null,
  approved_at_cutoff: null,
  publishable_at_release: null,
  publication_limit: null,
  publication_integrity: null,
  source_outcomes: null,
  ...overrides,
});

test("validDiscoveryStops covers all 25 categories, sorts stably, and drops invalid or unknown entries", () => {
  assert.equal(DISCOVERY_STOP_KEYS.length, 25);
  assert.equal(new Set(DISCOVERY_STOP_KEYS).size, 25);
  for (const key of ADDED_STOP_KEYS) {
    assert.ok(DISCOVERY_STOP_KEYS.includes(key), key);
  }

  const allPositive = Object.fromEntries(DISCOVERY_STOP_KEYS.map((key) => [key, 2]));
  allPositive[ADDED_STOP_KEYS[1]] = 5;
  allPositive[ADDED_STOP_KEYS[0]] = 5;
  allPositive[ADDED_STOP_KEYS[2]] = 3;
  const sorted = validDiscoveryStops(allPositive);
  assert.equal(sorted.length, 25);
  assert.deepEqual(sorted.slice(0, 3), [
    [ADDED_STOP_KEYS[0], 5],
    [ADDED_STOP_KEYS[1], 5],
    [ADDED_STOP_KEYS[2], 3],
  ]);
  assert.deepEqual(
    sorted.slice(3).map(([key]) => key),
    DISCOVERY_STOP_KEYS.filter((key) => !ADDED_STOP_KEYS.includes(key)),
  );

  const mixed = {
    "選定の入力上限": 4,
    "選定の出力上限": 0,
    "照合の出力上限": 2,
    "鮮度切れ": -1,
    "既出・対象外": -5,
    "出典未確定": 1.5,
    "選定対象外": Number.NaN,
    "作成枠の上限": Number.POSITIVE_INFINITY,
    "原稿作成保留": "2",
    "照合不通過": null,
    "選定に進まず": undefined,
    "未知の停止理由": 9,
    private: 4,
  };
  assert.deepEqual(validDiscoveryStops(mixed), [
    ["選定の入力上限", 4],
    ["照合の出力上限", 2],
  ]);
  assert.deepEqual(validDiscoveryStops(undefined), []);
  assert.deepEqual(validDiscoveryStops(null), []);
  assert.deepEqual(validDiscoveryStops({}), []);
});

test("sharedDaily empty-day and empty-trend helpers distinguish initial empty state from activity", () => {
  const base = emptyDay();
  assert.equal(hasDayActivity(base), false);

  const activityCases = [
    { state: "DONE" },
    { monitor: "OK" },
    { monitor_note: "要確認" },
    { zero_reason: "承認なし" },
    { awaiting_primary: true },
    { generation_summary: "上限" },
    { check_error_summary: "失敗" },
    { validation_summary: "検査" },
    { durability_dated_count: 0 },
    { published: 0 },
    { visible: 0 },
    { drafts: 0 },
    { approved: 0 },
    { received: 0 },
    { eligible: 0 },
    { related: 0 },
    { held: 0 },
    { edited: 0 },
    { questions: 0 },
    { approved_questions: 0 },
    { seconds: 0 },
    { cost: 0 },
    { features: 1 },
    { funnel: { fetched: null, in_window: null, duplicates: null, merged: null, evidence: null, fresh: null, generated: null, checked: null, drafted: null, judge_hold: null, validation_hold: null } },
    { discovery: { merged: null, fresh: null, evidence: null, drafted: null } },
    { pipeline: { excluded: 0, selection_hold: 0, deferred: 0, generation_hold: 0, judge_hold: 0, validation_hold: 0, check_error: 0, passed: 0, repaired: 0, repaired_passed: 0, previous: 0 } },
    { route_outcomes: { hf_hub: { status: "EMPTY", count: 0, reason: "" } } },
    { search_counts: { ja: { reported: 1 } } },
    { search_counts: { en: { reported: 1 } } },
    { discovery_stops: { "鮮度切れ": 1 } },
    { fact_replay: { drafts: 0, approved: 0, published: null } },
  ];
  for (const overrides of activityCases) {
    assert.equal(hasDayActivity(emptyDay("2026-12-18", overrides)), true, JSON.stringify(overrides));
  }

  const inactiveCases = [
    { discovery_stops: {} },
    { discovery_stops: { "未知の理由": 3, "鮮度切れ": 0 } },
    { route_outcomes: {} },
    { search_counts: {} },
    { awaiting_primary: false },
    { zero_reason: "" },
  ];
  for (const overrides of inactiveCases) {
    assert.equal(hasDayActivity(emptyDay("2026-12-18", overrides)), false, JSON.stringify(overrides));
  }
  const omitted = { day: "2026-12-18", features: 0 };
  assert.equal(hasDayActivity(omitted), false);
  assert.equal(hasTrendData([omitted]), false);

  assert.equal(isInitialEmptySharedDay([base], base, true, false), true);
  assert.equal(isInitialEmptySharedDay([base], base, true, undefined), true);
  assert.equal(isInitialEmptySharedDay([base], base, false, false), false);
  assert.equal(isInitialEmptySharedDay([base], base, undefined, false), false);
  assert.equal(isInitialEmptySharedDay([base], base, true, true), false);
  assert.equal(isInitialEmptySharedDay([base, emptyDay("2026-12-19")], base, true, false), false);
  for (const active of [{ state: "DONE" }, { published: 0 }, { drafts: 0 }]) {
    const day = emptyDay("2026-12-18", active);
    assert.equal(isInitialEmptySharedDay([day], day, true, false), false, JSON.stringify(active));
  }

  assert.equal(shouldShowTrend([], true), false);
  assert.equal(hasTrendData([base]), false);
  assert.equal(shouldShowTrend([base], true), false);
  assert.equal(initialTrendMetric([]), "visible");
  assert.equal(initialTrendMetric([base]), "visible");

  const nonTrendActivity = emptyDay("2026-12-18", { state: "DONE", drafts: 0 });
  assert.equal(hasTrendData([nonTrendActivity]), false);
  assert.equal(shouldShowTrend([nonTrendActivity], true), false);

  for (const key of ["visible", "published", "received", "seconds", "cost"]) {
    const day = emptyDay("2026-12-18", { [key]: 0 });
    assert.equal(hasMetricData([day], key), true, key);
    assert.equal(hasTrendData([day]), true, key);
    assert.equal(shouldShowTrend([day], true), true, key);
    assert.equal(initialTrendMetric([day]), key, key);
  }
  assert.equal(hasMetricData([emptyDay("2026-12-18", { received: 5 })], "visible"), false);
  assert.equal(initialTrendMetric([emptyDay("2026-12-18", { received: 5 })]), "received");
  assert.equal(initialTrendMetric([emptyDay("2026-12-18", { published: 0, received: 5 })]), "published");
  assert.equal(initialTrendMetric([emptyDay("2026-12-18", { seconds: 10, cost: 5 })]), "seconds");
  assert.equal(initialTrendMetric([emptyDay("2026-12-18", { cost: 0 })]), "cost");

  // An issue whose counts are all unconfirmed still has a trend to show.
  for (const publication_integrity of ["UNKNOWN", "MISSING", "UNAPPROVED", "MISMATCH"]) {
    const day = emptyDay("2026-12-18", { publication_integrity });
    assert.equal(hasMetricData([day], "published"), false);
    for (const key of ["visible", "published"]) assert.equal(hasTrendRecord([day], key), true, key);
    for (const key of ["received", "seconds", "cost"]) assert.equal(hasTrendRecord([day], key), false, key);
    assert.equal(shouldShowTrend([day], true), true);
    assert.equal(initialTrendMetric([day]), "visible");
  }

  // The reason is about the morning. It needs a confirmed zero.
  const zero_reason = "承認なし";
  for (const visible of [null, 0, 1]) {
    assert.equal(morningZeroReason({ published: 0, visible, zero_reason }), zero_reason);
    for (const published of [null, 2]) {
      assert.equal(morningZeroReason({ published, visible, zero_reason }), undefined);
    }
  }
  assert.equal(morningZeroReason({ published: 0 }), undefined);
  for (const publication_integrity of [undefined, null, "OK"]) {
    assert.equal(morningZeroReason({ published: 0, zero_reason, publication_integrity }), zero_reason);
  }
  for (const publication_integrity of ["MISSING", "UNKNOWN", "UNAPPROVED", "MISMATCH", "PARTIAL"]) {
    assert.equal(morningZeroReason({ published: 0, zero_reason, publication_integrity }), undefined);
  }

  assert.equal(shouldShowTrend([], false), false);
  assert.equal(shouldShowTrend([base], false), true);
  assert.equal(shouldShowTrend([base], undefined), true);
});

test("BE-1 DAY_ACTIVITY_CHECKS ignores updated_at and publication_limit alone while preserving measured zeros", () => {
  const inactive = [
    emptyDay(),
    emptyDay("2026-12-18", { updated_at: "2026-12-18T07:00:00+09:00" }),
    emptyDay("2026-12-18", { publication_limit: 5 }),
    emptyDay("2026-12-18", { publication_limit: 0 }),
    emptyDay("2026-12-18", { updated_at: "2026-12-18T07:15:00+09:00", publication_limit: 5 }),
    emptyDay("2026-12-18", { publication_integrity: "" }),
  ];
  for (const day of inactive) {
    assert.equal(hasDayActivity(day), false, JSON.stringify(day));
    assert.equal(isInitialEmptySharedDay([day], day, true, false), true, JSON.stringify(day));
  }

  for (const key of [
    "pending",
    "reviewed",
    "reviewed_edited",
    "approved_at_cutoff",
    "publishable_at_release",
  ]) {
    const measuredZero = emptyDay("2026-12-18", { [key]: 0 });
    assert.equal(hasDayActivity(measuredZero), true, key);
    assert.equal(isInitialEmptySharedDay([measuredZero], measuredZero, true, false), false, key);
  }

  for (const status of ["OK", "PARTIAL", "MISSING", "UNAPPROVED", "MISMATCH", "UNKNOWN"]) {
    const day = emptyDay("2026-12-18", { publication_integrity: status });
    assert.equal(hasDayActivity(day), true, status);
    assert.equal(isInitialEmptySharedDay([day], day, true, false), false, status);
  }
});

const sourceOutcome = (source_id, status, overrides = {}) => ({
  source_id,
  display_name: source_id,
  status,
  count: null,
  unit: source_id.startsWith("web_search.") ? "SEARCH_RESULT" : "PAPER",
  reached: null,
  dated_count: null,
  reason_code: null,
  ...overrides,
});

test("BE-2 DAY_ACTIVITY_CHECKS ignores NOT_RUN/UNRECORDED only and keeps EMPTY and missing warnings", () => {
  const inactive = [
    emptyDay("2026-12-18", { source_outcomes: null }),
    emptyDay("2026-12-18", { source_outcomes: [] }),
    emptyDay("2026-12-18", { source_outcomes: [sourceOutcome("web_search.ja", "NOT_RUN")] }),
    emptyDay("2026-12-18", { source_outcomes: [sourceOutcome("web_search.en", "UNRECORDED")] }),
    emptyDay("2026-12-18", {
      updated_at: "2026-12-18T07:15:00+09:00",
      publication_limit: 5,
      source_outcomes: [
        sourceOutcome("web_search.ja", "NOT_RUN"),
        sourceOutcome("web_search.en", "UNRECORDED"),
      ],
    }),
    emptyDay("2026-12-18", { source_outcomes: [sourceOutcome("arxiv", "")] }),
  ];
  for (const day of inactive) {
    assert.equal(hasDayActivity(day), false, JSON.stringify(day));
    assert.equal(isInitialEmptySharedDay([day], day, true, false), true, JSON.stringify(day));
    assert.equal(isInitialEmptySharedDay([day], day, true, true), false, JSON.stringify(day));
  }

  for (const status of ["DONE", "EMPTY", "PARTIAL", "HELD", "FAILED", "PENDING"]) {
    const count = status === "EMPTY" ? 0 : null;
    const day = emptyDay("2026-12-18", {
      source_outcomes: [sourceOutcome("arxiv", status, { count })],
    });
    assert.equal(hasDayActivity(day), true, status);
    assert.equal(isInitialEmptySharedDay([day], day, true, false), false, status);
  }

  const mixed = emptyDay("2026-12-18", {
    source_outcomes: [
      sourceOutcome("web_search.ja", "NOT_RUN"),
      sourceOutcome("web_search.en", "EMPTY", { count: 0 }),
    ],
  });
  assert.equal(hasDayActivity(mixed), true);
  assert.equal(isInitialEmptySharedDay([mixed], mixed, true, false), false);
});

test("same article ID version transitions update reviewRows key separately from displayed edition (Refs #40)", () => {
  const id = "a".repeat(64);
  const approvedV1 = reviewRows([daily(id, { state: "APPROVED", version: 2, edition: 1 }).item]);
  const readyV2 = reviewRows([daily(id, { state: "READY", version: 3, edition: 2 }).item]);
  const readyV2Bumped = reviewRows([daily(id, { state: "READY", version: 4, edition: 2 }).item]);
  const reapprovedV2 = reviewRows([daily(id, { state: "APPROVED", version: 5, edition: 2 }).item]);

  assert.equal(approvedV1[0].key, `daily:${id}:2`);
  assert.equal(approvedV1[0].item.edition, 1);
  assert.equal(groupOf(approvedV1[0]), "published");
  assert.deepEqual(filtered(approvedV1, filters({ bucket: "published" })).map(r => r.key), [`daily:${id}:2`]);
  assert.deepEqual(filtered(approvedV1, filters({ bucket: "ready" })), []);

  assert.equal(readyV2[0].key, `daily:${id}:3`);
  assert.equal(readyV2[0].item.edition, 2);
  assert.notEqual(readyV2[0].key, approvedV1[0].key);
  assert.equal(groupOf(readyV2[0]), "ready");
  assert.deepEqual(filtered(readyV2, filters({ bucket: "ready" })).map(r => r.key), [`daily:${id}:3`]);
  assert.deepEqual(filtered(readyV2, filters({ bucket: "published" })), []);

  // Same displayed edition (2), incremented Store revision (version 3 -> 4) still changes key.
  assert.equal(readyV2Bumped[0].key, `daily:${id}:4`);
  assert.equal(readyV2Bumped[0].item.edition, 2);
  assert.notEqual(readyV2Bumped[0].key, readyV2[0].key);
  assert.equal(groupOf(readyV2Bumped[0]), "ready");
  assert.deepEqual(filtered(readyV2Bumped, filters({ bucket: "ready" })).map(r => r.key), [`daily:${id}:4`]);

  // Successful re-approval increments revision (version 4 -> 5) while edition remains 2.
  assert.equal(reapprovedV2[0].key, `daily:${id}:5`);
  assert.equal(reapprovedV2[0].item.edition, 2);
  assert.notEqual(reapprovedV2[0].key, readyV2Bumped[0].key);
  assert.equal(groupOf(reapprovedV2[0]), "published");
  assert.deepEqual(filtered(reapprovedV2, filters({ bucket: "published" })).map(r => r.key), [`daily:${id}:5`]);
  assert.deepEqual(filtered(reapprovedV2, filters({ bucket: "ready" })), []);
});

test("warning counts separate unjudged kinds from fixes and never skip a notation difference", () => {
  const codes = ["FACT_SHORTAGE", "PREMISE_SHORTAGE", "NUMBER_MISMATCH", "COUNT_UNIT", "BARE_NUMBER"];
  const warnings = codes.map((code, i) => ({ id: String(i), code }));
  assert.deepEqual(warningCounts(warnings, {}), { open: 5, evidence: 2, numbers: 3, fix: 0 });
  assert.deepEqual(warningCounts(warnings, { 0: "ok", 3: "fix" }), { open: 3, evidence: 1, numbers: 2, fix: 1 });
  assert.deepEqual(warningCounts(undefined, {}), { open: 0, evidence: 0, numbers: 0, fix: 0 });
});

test("an approved draft without a morning is not waiting, and an absent day is not the same", () => {
  const dated = daily("a", { state: "APPROVED", publication_day: "2027-02-10" });
  const none = daily("b", { state: "APPROVED", publication_day: null });
  const absent = daily("c", { state: "APPROVED" });
  const rows = [dated, none, absent, daily("d", { state: "AUDIT" }), daily("e", { state: "APPROVED", expired: true })];
  assert.deepEqual(["APPROVED", "NO_CANDIDATE", "AUDIT"].map(status => countStatus(rows, status)), [2, 1, 1]);
  assert.deepEqual([dated, none, absent].map(groupOf), ["published", "history", "published"]);
  assert.equal(publicationLabel(dated.item), "掲載候補日　2027-02-10（予定）");
  assert.equal(publicationLabel(none.item), "掲載候補なし");
  assert.equal(publicationLabel(absent.item), "掲載候補日　不明");
  assert.equal(publicationLabel(daily("f", { publication_day: null }).item), "掲載候補なし");
  assert.equal(publicationLabel(daily("g", { state: "PUBLISHED" }).item), "");
  assert.equal(draftStatus(daily("h", { publication_day: null }).item), "READY");
});

const again = (overrides = {}) => ({
  reason: "TARGET_CHANGED", confirmation: "f".repeat(64), first_day: "2026-12-20", last_day: "2026-12-21",
  approve_by: "2026-12-20T06:45:00+09:00", valid_until: "2027-01-31T23:59:58+09:00", ...overrides,
});
const lapsed = (id, overrides = {}) => daily(id.repeat(64), {
  state: "APPROVED", publication_day: null, reapproval: again(), ...overrides,
});

test("a draft to approve again waits behind the first approvals and is not counted as approved", () => {
  const items = [lapsed("a"), daily("b".repeat(64)), lapsed("c", { publication_day: "2026-12-20", reapproval: undefined })]
    .map(row => row.item);
  const rows = reviewRows(items);
  assert.deepEqual(rows.map(row => row.item.id[0]), ["b", "a", "c"]);
  assert.deepEqual(rows.map(groupOf), ["ready", "ready", "published"]);
  assert.deepEqual(["READY", "REAPPROVE", "APPROVED"].map(status => countStatus(rows, status)), [1, 1, 1]);
  assert.equal(publicationLabel(lapsed("a").item), "掲載候補日　2026-12-20（予定）");
  const slots = { day: "2026-12-20", limit: 5, approved: 5 };
  assert.equal(slotStatus(lapsed("a", { slots }).item), "承認すると掲載枠を超え、順位で掲載が決まります。");
  // Nobody can work on these, so they do not wait for anyone.
  for (const row of [lapsed("a", { claims: null }), { ...lapsed("a"), duplicateId: true }]) {
    assert.equal(groupOf(row), "history");
    assert.equal(countStatus([row], "REAPPROVE"), 0);
  }
  for (const closed of [{ expired: true }, { publication_closed: true }]) {
    assert.equal(groupOf(lapsed("a", closed)), "history");
  }
});

test("terms of a new approval that the page cannot show are ignored", () => {
  const states = values => values.map(value => draftStatus(lapsed("a", { reapproval: value }).item));
  assert.deepEqual(states([again(), again({ last_day: "2026-12-20" })]), ["REAPPROVE", "REAPPROVE"]);
  const bad = [null, "x", [], {}, again({ reason: "OTHER" }), again({ confirmation: "F".repeat(64) }),
    again({ first_day: "2026-02-30" }), again({ last_day: "2026-12-19" }), again({ warnings: [] }), again({ extra: 1 }),
    again({ approve_by: "2026-12-20T06:45:01+09:00" }), again({ valid_until: "2026-12-20T25:00:00+09:00" })];
  assert.deepEqual(new Set(states(bad)), new Set(["NO_CANDIDATE"]));
  assert.equal(draftStatus(lapsed("a", { state: "READY" }).item), "READY");
  assert.equal(draftStatus(lapsed("a", { state: "PUBLISHED" }).item), "PUBLISHED");
  assert.equal(draftStatus(lapsed("a", { publication_day: "2026-12-20" }).item), "APPROVED");
});

test("approve_by includes its last moment and valid_until does not", () => {
  const item = lapsed("a").item;
  const at = Date.parse, by = at(item.reapproval.approve_by), until = at(item.reapproval.valid_until);
  const open = (business, real) => "reapproval" in withoutClosed([item], business, real)[0];
  assert.deepEqual([open(by, until - 1), open(by + 1, until - 1), open(by, until)], [true, false, false]);
  const odd = [null, daily("b").item, lapsed("c", { reapproval: "x" }).item];
  assert.deepEqual(withoutClosed(odd, by + 1, until), odd);
});

test("one damaged draft never takes down the list, its counts or the drafts around it", () => {
  const warning = { id: "1".repeat(64), code: "BARE_NUMBER", field: "summary", sentence: 0, text: "要約", reason: "理由",
    highlights: ["要約"], citations: [{ tag: "S001", fact: 0, text: "X", highlights: ["X"] }], references: [] };
  const fields = Object.fromEntries(["title", "summary", "detail", "explanation", "focus", "discussion"].map(k => [k, "要約"]));
  const base = lapsed("a", { article_format: "six", ...fields, primary: 1, question: null, facts: ["X"], history: [], related: [1],
    claims: [{ field: "summary", kind: "fact", text: "要約", verdict: "一致", reason: "理由", evidence: [0], premise_ids: [] }],
    flags: [{ claim: 1, code: "actor" }], slots: { day: "2026-12-20", limit: 5, approved: 1 },
    evidence_sources: [{ display_name: "架空", fact_indices: [0] }], reapproval: again({ warnings: [warning] }) }).item;
  const places = (value, at = []) => value === null || typeof value !== "object" ? [at]
    : [...(at.length ? [at] : []), ...Object.keys(value).flatMap(key => places(value[key], [...at, key]))];
  const change = (at, value) => {
    const item = structuredClone(base);
    const owner = at.slice(0, -1).reduce((part, key) => part[key], item);
    if (value === undefined) delete owner[at.at(-1)]; else owner[at.at(-1)] = value;
    return item;
  };
  const sound = [lapsed("b").item, daily("c".repeat(64)).item];
  const list = item => {
    const rows = reviewRows(withoutClosed([item, ...sound], 0, 0));
    const shown = filtered(rows, filters({ query: "summary", from: "2026-01-01" }));
    for (const row of rows) [publicationLabel, reserveLabel, slotStatus].forEach(label => label(row.item));
    return { waiting: shown.filter(row => groupOf(row) === "ready").length, rows, status: countStatus(rows, "REAPPROVE") };
  };
  assert.equal(list(base).status, 2);
  const failed = [];
  for (const at of places(base)) {
    for (const value of [undefined, null, "x", 1, true, {}, [], [null]]) {
      try {
        assert.equal(list(change(at, value)).waiting, 2);
      } catch (error) {
        failed.push(`${at.join(".")} = ${JSON.stringify(value)}: ${error.message.split("\n")[0]}`);
      }
    }
  }
  assert.deepEqual(failed, []);
  for (const facts of [undefined, null, "X", {}]) {
    const { rows, status } = list(change(["facts"], facts));
    assert.equal(status, 1);
    assert.equal(groupOf(rows.find(row => row.item.id === base.id)), "history");
  }
});
