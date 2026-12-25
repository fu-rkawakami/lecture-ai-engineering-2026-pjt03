import assert from "node:assert/strict";
import test from "node:test";
import {
  classifyTrendCell,
  evaluateDaySummary,
  evaluateSchedule,
  extractAttentionItems,
  isStaleUpdate,
  jstDateKey,
  normalizeSourceOutcomes,
  resolveArticleProvenance,
  resolveReferenceNowMs,
  summarizeMonitorRate,
  summarizePipeline,
  summarizeRates,
} from "../src/insights-eval.ts";

const jst = (day, clock) => Date.parse(`${day}T${clock}+09:00`);

const baseDay = (day = "2026-12-23", overrides = {}) => ({
  day,
  state: "DONE",
  monitor: "OK",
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
  ...overrides,
});

const sourceRow = (overrides = {}) => ({
  source_id: "arxiv",
  display_name: "arXiv",
  status: "DONE",
  count: 5,
  unit: "PAPER",
  reached: 2,
  dated_count: 5,
  reason_code: null,
  ...overrides,
});

test("jstDateKey and resolveReferenceNowMs respect server_now and shared_daily manual_now", () => {
  assert.equal(jstDateKey(jst("2026-12-23", "00:00:00")), "2026-12-23");
  assert.equal(jstDateKey(jst("2026-12-23", "23:59:59")), "2026-12-23");
  assert.equal(jstDateKey(Number.NaN), "");

  const server = "2026-12-23T07:10:00+09:00";
  const manual = "2026-12-20T06:30:00+09:00";
  const fallback = jst("2026-12-22", "08:00:00");

  assert.equal(resolveReferenceNowMs({ server_now: server, manual_now: manual }, fallback), Date.parse(server));
  assert.equal(resolveReferenceNowMs({ server_now: null, manual_now: manual }, fallback), fallback);
  assert.equal(resolveReferenceNowMs({ server_now: "invalid" }, fallback), fallback);
  assert.equal(resolveReferenceNowMs({ server_now: null }, undefined), null);
  assert.equal(resolveReferenceNowMs({ server_now: null }, Number.NaN), null);

  assert.equal(
    resolveReferenceNowMs({ shared_daily: true, server_now: server, manual_now: manual }, fallback),
    Date.parse(manual),
  );
  assert.equal(
    resolveReferenceNowMs({ shared_daily: true, server_now: server, manual_now: null }, fallback),
    null,
  );
  assert.equal(
    resolveReferenceNowMs({ shared_daily: true, server_now: server, manual_now: "bad" }, fallback),
    null,
  );
});

test("evaluateSchedule checks all JST boundaries including 06:45:00 inclusive cutoff and 07:18:00 missing", () => {
  const day = "2026-12-23";
  const cases = [
    ["06:44:59", { role: "today", cutoff: false, beforeRel: true, beforeMon: true, missing: false, pub: "掲載前", mon: "確認前", refresh: false }],
    ["06:45:00", { role: "today", cutoff: false, beforeRel: true, beforeMon: true, missing: false, pub: "掲載前", mon: "確認前", refresh: false }],
    ["06:45:01", { role: "today", cutoff: true, beforeRel: true, beforeMon: true, missing: false, pub: "掲載前", mon: "確認前", refresh: false }],
    ["06:59:59", { role: "today", cutoff: true, beforeRel: true, beforeMon: true, missing: false, pub: "掲載前", mon: "確認前", refresh: false }],
    ["07:00:00", { role: "today", cutoff: true, beforeRel: false, beforeMon: true, missing: false, pub: "結果待ち", mon: "確認前", refresh: false }],
    ["07:14:59", { role: "today", cutoff: true, beforeRel: false, beforeMon: true, missing: false, pub: "結果待ち", mon: "確認前", refresh: false }],
    ["07:15:00", { role: "today", cutoff: true, beforeRel: false, beforeMon: false, missing: false, pub: "結果待ち", mon: "結果待ち", refresh: false }],
    ["07:17:59", { role: "today", cutoff: true, beforeRel: false, beforeMon: false, missing: false, pub: "結果待ち", mon: "結果待ち", refresh: false }],
    ["07:18:00", { role: "today", cutoff: true, beforeRel: false, beforeMon: false, missing: true, pub: "記録なし", mon: "記録なし", refresh: true }],
  ];
  for (const [clock, exp] of cases) {
    const res = evaluateSchedule(day, jst(day, clock), null, null);
    assert.equal(res.editionRole, exp.role, clock);
    assert.equal(res.isCutoffPassed, exp.cutoff, clock);
    assert.equal(res.isBeforeRelease, exp.beforeRel, clock);
    assert.equal(res.isBeforeMonitor, exp.beforeMon, clock);
    assert.equal(res.isMissingConfirmed, exp.missing, clock);
    assert.equal(res.publicationLabel, exp.pub, clock);
    assert.equal(res.monitorLabel, exp.mon, clock);
    assert.equal(res.needsRefresh, exp.refresh, clock);
  }

  // monitor present with published === null marks publication missing even before 07:18
  const earlyMonitor = evaluateSchedule(day, jst(day, "07:16:00"), null, "OK");
  assert.equal(earlyMonitor.publicationMissing, true);
  assert.equal(earlyMonitor.publicationLabel, "記録なし");
  assert.equal(earlyMonitor.monitorMissing, false);
  assert.equal(earlyMonitor.monitorLabel, "正常終了");

  // unknown edition role when clock missing
  const noClock = evaluateSchedule(day, null, 2, null);
  assert.equal(noClock.editionRole, "unknown");
  assert.equal(noClock.publicationLabel, "2 件");
  assert.equal(noClock.needsRefresh, false);

  // next and past roles
  assert.equal(evaluateSchedule("2026-12-24", jst(day, "18:00:00"), null, null).editionRole, "next");
  assert.equal(evaluateSchedule("2026-12-22", jst(day, "06:00:00"), 1, "OK").editionRole, "past");
});

test("isStaleUpdate checks strict > 24h boundary and skips sharedDaily and non-latest days", () => {
  const ref = jst("2026-12-23", "10:00:00");
  const exactly24h = "2026-12-22T10:00:00.000+09:00";
  const over24hBy1ms = "2026-12-22T09:59:59.999+09:00";

  assert.equal(isStaleUpdate(exactly24h, ref, { isLatestDay: true }), false);
  assert.equal(isStaleUpdate(over24hBy1ms, ref, { isLatestDay: true }), true);
  assert.equal(isStaleUpdate(over24hBy1ms, ref, { sharedDaily: true, isLatestDay: true }), false);
  assert.equal(isStaleUpdate(over24hBy1ms, ref, { isLatestDay: false }), false);
  assert.equal(isStaleUpdate(over24hBy1ms, null, { isLatestDay: true }), false);
  assert.equal(isStaleUpdate(null, ref, { isLatestDay: true }), false);
  assert.equal(isStaleUpdate("not-a-date", ref, { isLatestDay: true }), false);
});

test("summarizePipeline totals all 8 exclusive outcomes and includes check_error in generatedForCheck", () => {
  assert.equal(summarizePipeline(null), null);
  assert.equal(summarizePipeline(undefined), null);

  const summary = summarizePipeline({
    excluded: 4,
    selection_hold: 2,
    deferred: 1,
    generation_hold: 3,
    judge_hold: 2,
    validation_hold: 1,
    check_error: 2,
    passed: 5,
    repaired: 3,
    repaired_passed: 2,
    previous: 1,
  });
  assert.equal(summary.selectedTotal, 20);
  assert.equal(summary.generatedForCheck, 10);
  assert.equal(summary.generatedLabel, "原稿を生成して照合へ");
  assert.equal(summary.passed, 5);
  assert.equal(summary.stops.length, 7);
  assert.equal(summary.repaired, 3);
  assert.equal(summary.repairedPassed, 2);
  assert.equal(summary.previous, 1);

  const noStops = summarizePipeline({
    excluded: 0,
    selection_hold: 0,
    deferred: 0,
    generation_hold: 0,
    judge_hold: 0,
    validation_hold: 0,
    check_error: 0,
    passed: 3,
    repaired: 0,
    repaired_passed: 0,
    previous: 0,
  });
  assert.deepEqual(noStops.stops, []);
  assert.equal(noStops.selectedTotal, 3);
  assert.equal(noStops.generatedForCheck, 3);
});

test("summarizeRates keeps edit and question approval rates unmeasured when reviewed is 0 or null", () => {
  const unreviewed = summarizeRates({ pending: 3, reviewed: 0, reviewed_edited: 0, questions: 4, approved_questions: 2 });
  assert.equal(unreviewed.editRate, null);
  assert.equal(unreviewed.editRateLabel, "未測定");
  assert.equal(unreviewed.questionApprovalRate, null);
  assert.equal(unreviewed.questionApprovalRateLabel, "未測定");

  const nullReviewed = summarizeRates({ pending: null, reviewed: null, reviewed_edited: 1, questions: 2, approved_questions: 1 });
  assert.equal(nullReviewed.editRateLabel, "未測定");
  assert.equal(nullReviewed.questionApprovalRateLabel, "未測定");

  const measuredZero = summarizeRates({ pending: 1, reviewed: 4, reviewed_edited: 0, questions: 2, approved_questions: 0 });
  assert.equal(measuredZero.editRate.ratio, 0);
  assert.equal(measuredZero.editRateLabel, "0.0%（0/4）");
  assert.equal(measuredZero.questionApprovalRate.ratio, 0);
  assert.equal(measuredZero.questionApprovalRateLabel, "0.0%（0/2）");

  const zeroQuestions = summarizeRates({ pending: 0, reviewed: 5, reviewed_edited: 2, questions: 0, approved_questions: 0 });
  assert.equal(zeroQuestions.editRateLabel, "40.0%（2/5）");
  assert.equal(zeroQuestions.questionApprovalRateLabel, "未測定");

  const missingEdited = summarizeRates({ pending: 0, reviewed: 5, reviewed_edited: null, questions: 2, approved_questions: 1 });
  assert.equal(missingEdited.editRateLabel, "未測定");
  assert.equal(missingEdited.questionApprovalRateLabel, "50.0%（1/2）");
});

test("summarizeMonitorRate excludes future days and pre-07:18 unmonitored days and formats missing count", () => {
  assert.equal(summarizeMonitorRate([], jst("2026-12-23", "08:00:00")).label, "未測定");

  const preMonitorOnly = [
    baseDay("2026-12-23", { state: "DONE", monitor: null }),
    baseDay("2026-12-24", { state: null, monitor: null }),
  ];
  assert.equal(summarizeMonitorRate(preMonitorOnly, jst("2026-12-23", "07:17:59")).label, "未測定");

  // Exactly at 07:18:00, monitor === null counts as missing in denominator
  const atMissing = summarizeMonitorRate([baseDay("2026-12-23", { state: "DONE", monitor: null })], jst("2026-12-23", "07:18:00"));
  assert.deepEqual(atMissing, {
    eligibleDays: 1,
    okDays: 0,
    missingDays: 1,
    rate: 0,
    label: "0.0%（0/1日・欠測1日）",
  });

  // 4/5 days OK with 1 missing day => 80.0%（4/5日・欠測1日）
  const fiveDays = [
    baseDay("2026-12-19", { state: "DONE", monitor: "OK" }),
    baseDay("2026-12-20", { state: "DONE", monitor: "OK" }),
    baseDay("2026-12-21", { state: "DONE", monitor: "OK" }),
    baseDay("2026-12-22", { state: "DONE", monitor: "OK" }),
    baseDay("2026-12-23", { state: "DONE", monitor: null }),
    baseDay("2026-12-24", { state: "DONE", monitor: null }), // future excluded
  ];
  const res = summarizeMonitorRate(fiveDays, jst("2026-12-23", "07:18:00"));
  assert.equal(res.label, "80.0%（4/5日・欠測1日）");

  // PARTIAL+OK, FAILED+OK, DONE+CHECK_REQUIRED count in denominator but not okDays
  const nonOk = [
    baseDay("2026-12-19", { state: "PARTIAL", monitor: "OK" }),
    baseDay("2026-12-20", { state: "FAILED", monitor: "OK" }),
    baseDay("2026-12-21", { state: "DONE", monitor: "CHECK_REQUIRED" }),
    baseDay("2026-12-22", { state: "DONE", monitor: "OK" }),
  ];
  const nonOkRes = summarizeMonitorRate(nonOk, jst("2026-12-23", "06:00:00"));
  assert.equal(nonOkRes.label, "25.0%（1/4日）");
});

test("extractAttentionItems handles all publication_integrity and budget_status values without comparing Day.cost", () => {
  const ref = jst("2026-12-23", "08:00:00");
  const baseOpts = { referenceNowMs: ref, isLatestDay: true };

  const integrityCases = [
    ["OK", null],
    [null, null],
    [undefined, null],
    ["PARTIAL", "warn"],
    ["UNKNOWN", "warn"],
    ["MISSING", "critical"],
    ["UNAPPROVED", "critical"],
    ["MISMATCH", "critical"],
    ["FUTURE_STATE", "warn"],
  ];
  for (const [value, expectedSeverity] of integrityCases) {
    const items = extractAttentionItems(
      baseDay("2026-12-23", { published: value === "MISSING" ? 0 : 1, publication_integrity: value }),
      baseOpts,
    );
    const hit = items.find((i) => i.code.startsWith("PUBLICATION_"));
    if (expectedSeverity === null) {
      assert.equal(hit, undefined, String(value));
    } else {
      assert.equal(hit?.severity, expectedSeverity, String(value));
    }
  }

  // High Day.cost alone never creates a budget alert
  const costOnly = extractAttentionItems(
    baseDay("2026-12-23", { published: 1, cost: 999_999_999 }),
    { ...baseOpts, budgetStatus: null },
  );
  assert.equal(costOnly.some((i) => i.code.startsWith("BUDGET_")), false);

  const budgetCases = [
    ["OK", null],
    [null, null],
    ["AT_LIMIT", "warn"],
    ["UNKNOWN", "warn"],
    ["EXCEEDED", "critical"],
    ["NEW_BUDGET", "warn"],
  ];
  for (const [value, expectedSeverity] of budgetCases) {
    const items = extractAttentionItems(
      baseDay("2026-12-23", { published: 1 }),
      { ...baseOpts, budgetStatus: value },
    );
    const hit = items.find((i) => i.code.startsWith("BUDGET_"));
    if (expectedSeverity === null) {
      assert.equal(hit, undefined, String(value));
    } else {
      assert.equal(hit?.severity, expectedSeverity, String(value));
    }
  }

  // targetSection is omitted when destination section is unavailable
  const noOps = extractAttentionItems(
    baseDay("2026-12-23", { published: 1, monitor: "CHECK_REQUIRED" }),
    { ...baseOpts, hasOpsSection: false, budgetStatus: "EXCEEDED" },
  );
  for (const item of noOps) {
    assert.notEqual(item.targetSection, "ops");
  }
});

test("normalizeSourceOutcomes and extractAttentionItems handle all 8 statuses, web_search languages, and legacy fallback", () => {
  const ref = jst("2026-12-23", "08:00:00");
  assert.deepEqual(normalizeSourceOutcomes(baseDay("2026-12-23", { source_outcomes: null })), {
    mode: "unrecorded",
    items: [],
  });
  assert.deepEqual(normalizeSourceOutcomes(baseDay("2026-12-23", { source_outcomes: [] })), {
    mode: "structured",
    items: [],
  });

  const structuredDay = baseDay("2026-12-23", {
    published: 1,
    source_outcomes: [
      sourceRow({ source_id: "arxiv", display_name: "arXiv", status: "DONE" }),
      sourceRow({ source_id: "web_search.ja", display_name: "Web検索（日本語）", status: "EMPTY", count: 0 }),
      sourceRow({ source_id: "web_search.en", display_name: "Web検索（英語）", status: "FAILED", count: null, reason_code: "TIMEOUT" }),
      sourceRow({ source_id: "hf_hub", display_name: "HF Hub", status: "PARTIAL", count: 1 }),
      sourceRow({ source_id: "gcp", display_name: "GCP Feed", status: "HELD", count: null }),
      sourceRow({ source_id: "cf", display_name: "Cloudflare", status: "PENDING", count: null }),
      sourceRow({ source_id: "k8s", display_name: "Kubernetes", status: "NOT_RUN", count: null }),
      sourceRow({ source_id: "dc", display_name: "Durability", status: "UNRECORDED", count: null }),
    ],
  });
  const norm = normalizeSourceOutcomes(structuredDay);
  assert.equal(norm.mode, "structured");
  assert.equal(norm.items.length, 8);
  assert.equal(norm.items[1].statusLabel, "該当なし");
  assert.equal(norm.items[1].severity, "normal");
  assert.equal(norm.items[2].severity, "critical");

  const alerts = extractAttentionItems(structuredDay, { referenceNowMs: ref, isLatestDay: true });
  // EMPTY is never flagged as an issue
  assert.equal(alerts.some((a) => a.code.includes("web_search.ja")), false);
  // FAILED comes first as critical
  assert.equal(alerts[0].code, "SOURCE_FAILED:web_search.en");
  assert.equal(alerts[0].severity, "critical");
  assert.equal(alerts.some((a) => a.code === "SOURCE_PARTIAL:hf_hub"), true);
  assert.equal(alerts.some((a) => a.code === "SOURCE_HELD:gcp"), true);
  assert.equal(alerts.some((a) => a.code === "SOURCE_NOT_RUN:k8s"), true);
  assert.equal(alerts.some((a) => a.code === "SOURCE_UNRECORDED:dc"), true);
  assert.equal(alerts.some((a) => a.code.includes("cf")), false);

  // Legacy route_outcomes fallback only when source_outcomes is undefined
  const legacyDay = baseDay("2026-12-23", {
    published: 1,
    durability_dated_count: 2,
    route_outcomes: {
      durability: { status: "DONE", count: 10, reason: "" },
      hf_hub: { status: "PARTIAL", count: 1, reason: "TEMPORARY_FAILURE" },
      web_search: { status: "EMPTY", count: 0, reason: "" },
    },
  });
  const legacyNorm = normalizeSourceOutcomes(legacyDay);
  assert.equal(legacyNorm.mode, "legacy");
  assert.equal(legacyNorm.items[0].datedCount, 2);
  const legacyAlerts = extractAttentionItems(legacyDay, { referenceNowMs: ref, isLatestDay: true });
  assert.deepEqual(
    legacyAlerts.map((a) => a.code),
    ["LEGACY_ROUTE_PARTIAL:hf_hub"],
  );
});

test("evaluateDaySummary separates next-edition preparation from today publication results", () => {
  const evening = jst("2026-12-23", "18:00:00");
  const next = evaluateDaySummary(
    baseDay("2026-12-24", { state: "RUNNING", monitor: null, published: null }),
    { referenceNowMs: evening, isLatestDay: true },
  );
  assert.equal(next.schedule.editionRole, "next");
  assert.equal(next.tone, "normal");
  assert.equal(next.headline, "次回配信を準備中です");
  assert.equal(next.attention.length, 0);

  const runningAfterRelease = evaluateDaySummary(
    baseDay("2026-12-23", { state: "RUNNING", monitor: null, published: null }),
    { referenceNowMs: jst("2026-12-23", "07:05:00"), isLatestDay: true },
  );
  assert.equal(runningAfterRelease.tone, "warn");
  assert.equal(runningAfterRelease.attention.some((a) => a.code === "STATE_INCOMPLETE_AFTER_RELEASE"), true);

  const success = evaluateDaySummary(
    baseDay("2026-12-23", { state: "DONE", monitor: "OK", published: 3, approved_at_cutoff: 3, publication_integrity: "OK" }),
    { referenceNowMs: jst("2026-12-23", "08:00:00"), budgetStatus: "OK", isLatestDay: true },
  );
  assert.equal(success.tone, "success");
  assert.equal(success.headline, "朝に3件掲載しました");
  assert.equal(success.milestones[0].value, "承認 3 件");
});

test("classifyTrendCell distinguishes value, before, waiting, missing, and unmeasured", () => {
  const day = "2026-12-23";
  assert.deepEqual(classifyTrendCell(baseDay(day, { published: 0 }), "published", jst(day, "08:00:00")), {
    kind: "value",
    value: 0,
  });
  assert.deepEqual(classifyTrendCell(baseDay(day), "published", jst(day, "06:59:59")), {
    kind: "before",
    label: "掲載前",
  });
  assert.deepEqual(classifyTrendCell(baseDay(day), "visible", jst(day, "07:00:00")), {
    kind: "waiting",
    label: "待ち",
  });
  assert.deepEqual(classifyTrendCell(baseDay(day), "published", jst(day, "07:17:59")), {
    kind: "waiting",
    label: "待ち",
  });
  assert.deepEqual(classifyTrendCell(baseDay(day), "published", jst(day, "07:18:00")), {
    kind: "missing",
    label: "欠測",
  });
  assert.deepEqual(classifyTrendCell(baseDay(day), "cost", jst(day, "08:00:00")), {
    kind: "unmeasured",
    label: "—",
  });
  assert.deepEqual(classifyTrendCell(baseDay(day), "published", null), {
    kind: "unmeasured",
    label: "—",
  });
});

test("resolveArticleProvenance preserves null, filters fact_indices, blocks non-http URLs, and never infers evidence", () => {
  const names = new Map([["arxiv", "arXiv"]]);
  const nullBoth = resolveArticleProvenance(
    { facts: ["f0"], discovery_source_ids: null, evidence_sources: null },
    names,
  );
  assert.deepEqual(nullBoth, { discoverySources: null, evidenceSources: null });

  // Discovery present without evidence must NOT infer evidence_sources
  const discoveryOnly = resolveArticleProvenance(
    { facts: ["f0"], discovery_source_ids: ["arxiv", "arxiv", "custom_id"], evidence_sources: null },
    names,
  );
  assert.deepEqual(discoveryOnly.discoverySources, [
    { id: "arxiv", label: "arXiv" },
    { id: "custom_id", label: "custom_id" },
  ]);
  assert.equal(discoveryOnly.evidenceSources, null);

  const full = resolveArticleProvenance(
    {
      facts: ["f0", "f1", "f2"],
      discovery_source_ids: ["arxiv", ""],
      evidence_sources: [
        { display_name: "Safe Source", url: "https://example.test/doc", fact_indices: [2, -1, 0, 2, 1.5, 3] },
        { display_name: "JS URL", url: "javascript:alert(1)", fact_indices: [1] },
        { display_name: "Bad URL", url: "not-a-url", fact_indices: [] },
      ],
    },
    names,
  );
  assert.deepEqual(full.discoverySources, [{ id: "arxiv", label: "arXiv" }]);
  assert.deepEqual(full.evidenceSources, [
    { displayName: "Safe Source", url: "https://example.test/doc", factIndices: [0, 2] },
    { displayName: "JS URL", url: null, factIndices: [1] },
    { displayName: "Bad URL", url: null, factIndices: [] },
  ]);
});
