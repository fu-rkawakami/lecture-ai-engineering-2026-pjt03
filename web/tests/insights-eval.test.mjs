import assert from "node:assert/strict";
import test from "node:test";
import {
  PIPELINE_LABELS,
  UNIT_LABELS,
  classifyTrendCell,
  evaluateDaySummary,
  evaluateSchedule,
  extractAttentionItems,
  formatPreExclusionNote,
  formatSourceCountText,
  formatSourceDatedText,
  formatSourceReason,
  formatSourcesSummaryLabel,
  isOfficialSevenDayFeed,
  isStaleUpdate,
  jstDateKey,
  missingVisibleLabel,
  normalizeSourceOutcomes,
  orderSourceOutcomesForDisplay,
  resolveArticleProvenance,
  resolveReferenceNowMs,
  summarizeInitialReachedSources,
  summarizeMonitorRate,
  summarizePipeline,
  summarizeRates,
} from "../src/insights-eval.ts";

const jst = (day, clock) => Date.parse(`${day}T${clock}+09:00`);

const baseDay = (day = "2026-12-23", overrides = {}) => ({
  day,
  state: "DONE",
  monitor: "OK",
  updated_at: null,
  received: null,
  eligible: null,
  related: null,
  held: null,
  drafts: null,
  approved: null,
  pending: null,
  reviewed: null,
  reviewed_edited: null,
  approved_at_cutoff: null,
  publishable_at_release: null,
  publication_limit: null,
  publication_integrity: null,
  published: null,
  visible: null,
  features: 0,
  edited: null,
  questions: null,
  approved_questions: null,
  seconds: null,
  cost: null,
  source_outcomes: null,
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

const liveOpts = (ref, extra = {}) => ({
  referenceNowMs: ref,
  sharedDaily: false,
  isLatestDay: true,
  ...extra,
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
  assert.equal(resolveReferenceNowMs({ shared_daily: true, server_now: server, manual_now: null }, fallback), null);
  assert.equal(resolveReferenceNowMs({ shared_daily: true, server_now: server, manual_now: "bad" }, fallback), null);
});

test("evaluateSchedule checks JST boundaries, unknown clock, and today-only needsRefresh", () => {
  const day = "2026-12-23";
  const cases = [
    ["06:44:59", { role: "today", cutoff: false, beforeRel: true, beforeMon: true, missing: false, pub: "掲載前", mon: "確認前", refresh: false }],
    ["06:45:00", { role: "today", cutoff: false, beforeRel: true, beforeMon: true, missing: false, pub: "掲載前", mon: "確認前", refresh: false }],
    ["06:45:01", { role: "today", cutoff: true, beforeRel: true, beforeMon: true, missing: false, pub: "締切済み・掲載待ち", mon: "確認前", refresh: false }],
    ["06:59:59", { role: "today", cutoff: true, beforeRel: true, beforeMon: true, missing: false, pub: "締切済み・掲載待ち", mon: "確認前", refresh: false }],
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
  assert.equal(earlyMonitor.needsRefresh, true);

  // Unknown clock must not assert "掲載前"/"確認前"/"結果待ち" (S9)
  const noClock = evaluateSchedule(day, null, null, null);
  assert.equal(noClock.editionRole, "unknown");
  assert.equal(noClock.publicationLabel, "未確定");
  assert.equal(noClock.monitorLabel, "未確認");
  assert.equal(noClock.needsRefresh, false);

  // Past missing day keeps publicationMissing/monitorMissing true, but needsRefresh stays false (S10)
  const pastMissing = evaluateSchedule("2026-12-22", jst(day, "08:00:00"), null, null);
  assert.equal(pastMissing.editionRole, "past");
  assert.equal(pastMissing.publicationMissing, true);
  assert.equal(pastMissing.monitorMissing, true);
  assert.equal(pastMissing.needsRefresh, false);

  // Constructor-like unknown monitor label stays safe (Nit)
  assert.equal(evaluateSchedule(day, jst(day, "08:00:00"), 1, "constructor").monitorLabel, "constructor");
});

test("isStaleUpdate checks strict > 24h boundary and skips sharedDaily and non-latest days", () => {
  const ref = jst("2026-12-23", "10:00:00");
  const exactly24h = "2026-12-22T10:00:00.000+09:00";
  const over24hBy1ms = "2026-12-22T09:59:59.999+09:00";

  assert.equal(isStaleUpdate(exactly24h, ref, { sharedDaily: false, isLatestDay: true }), false);
  assert.equal(isStaleUpdate(over24hBy1ms, ref, { sharedDaily: false, isLatestDay: true }), true);
  assert.equal(isStaleUpdate(over24hBy1ms, ref, { sharedDaily: true, isLatestDay: true }), false);
  assert.equal(isStaleUpdate(over24hBy1ms, ref, { sharedDaily: false, isLatestDay: false }), false);
  assert.equal(isStaleUpdate(over24hBy1ms, null, { sharedDaily: false, isLatestDay: true }), false);
  assert.equal(isStaleUpdate(null, ref, { sharedDaily: false, isLatestDay: true }), false);
  assert.equal(isStaleUpdate("not-a-date", ref, { sharedDaily: false, isLatestDay: true }), false);
});

test("unknown clock never triggers post-release warnings or fake missing monitor rate (M1, M2, S9)", () => {
  const day = baseDay("2026-12-23", {
    state: "RUNNING",
    monitor: null,
    published: null,
    source_outcomes: [sourceRow({ source_id: "arxiv", status: "NOT_RUN" })],
  });
  const alerts = extractAttentionItems(day, { referenceNowMs: null, sharedDaily: true, isLatestDay: true });
  assert.equal(alerts.some((a) => a.code === "STATE_INCOMPLETE_AFTER_RELEASE"), false);
  assert.equal(alerts.some((a) => a.code === "SOURCE_NOT_RUN:arxiv"), false);
  assert.equal(alerts.some((a) => a.code === "MONITOR_MISSING"), false);

  const summary = evaluateDaySummary(baseDay("2026-12-23", { state: null, monitor: null, published: null }), {
    referenceNowMs: null,
    sharedDaily: true,
    isLatestDay: true,
  });
  assert.equal(summary.milestones[0].value, "時刻不明");
  assert.equal(summary.milestones[1].value, "未確定");
  assert.equal(summary.milestones[2].value, "未確認");

  assert.equal(summarizeMonitorRate([baseDay("2026-12-23", { monitor: null })], null).label, "未測定");
});

test("operationStartDay excludes pre-operation days from monitor rate, alerts, and trend missing (M3)", () => {
  const ref = jst("2026-12-23", "08:00:00");
  const start = "2026-12-21";
  const days = [
    baseDay("2026-12-19", { state: null, monitor: null }), // before start
    baseDay("2026-12-20", { state: null, monitor: null }), // before start
    baseDay("2026-12-21", { state: "DONE", monitor: "OK" }),
    baseDay("2026-12-22", { state: "DONE", monitor: null }), // missing after start
    baseDay("2026-12-23", { state: "DONE", monitor: "OK" }),
  ];
  const rate = summarizeMonitorRate(days, ref, start);
  assert.equal(rate.label, "66.7%（2/3日・欠測1日）");

  const preAlerts = extractAttentionItems(days[0], liveOpts(ref, { isLatestDay: false, operationStartDay: start }));
  assert.equal(preAlerts.length, 0);

  const preSummary = evaluateDaySummary(days[0], liveOpts(ref, { isLatestDay: false, operationStartDay: start }));
  assert.equal(preSummary.schedule.isBeforeOperationStart, true);
  assert.equal(preSummary.schedule.publicationMissing, false);
  assert.equal(preSummary.schedule.monitorMissing, false);
  assert.equal(preSummary.schedule.needsRefresh, false);
  assert.equal(preSummary.headline, "運転開始前の配信日です");
  assert.equal(preSummary.milestones[0].value, "開始前");
  assert.equal(preSummary.milestones[1].value, "開始前");
  assert.equal(preSummary.milestones[2].value, "開始前");

  // Pre-start day with actual published value keeps real value instead of "開始前" (Should-1)
  const preWithPub = evaluateDaySummary(
    baseDay("2026-12-20", { state: "DONE", monitor: null, published: 2 }),
    liveOpts(ref, { isLatestDay: false, operationStartDay: start }),
  );
  assert.equal(preWithPub.headline, "朝に2件掲載しました");
  assert.equal(preWithPub.milestones[1].value, "2 件");
  assert.equal(preWithPub.milestones[2].value, "開始前");

  // Tomorrow operationStartDay on today past 07:18 keeps needsRefresh false (Should-1)
  const tomorrowStart = evaluateSchedule("2026-12-23", ref, null, null, "2026-12-24");
  assert.equal(tomorrowStart.needsRefresh, false);
  assert.equal(tomorrowStart.publicationLabel, "開始前");

  assert.deepEqual(classifyTrendCell(days[0], "published", ref, start), { kind: "unmeasured", label: "—" });
  assert.deepEqual(classifyTrendCell(days[3], "published", ref, start), { kind: "missing", label: "欠測" });

  // Unknown clock with monitor present still marks published missing (Nit-1)
  assert.deepEqual(classifyTrendCell(baseDay("2026-12-23", { monitor: "OK" }), "published", null), {
    kind: "missing",
    label: "欠測",
  });
  // M1: with an issue, visible: null could not be confirmed. It is never "欠測" or 0
  assert.deepEqual(
    classifyTrendCell(baseDay("2026-12-23", { published: 0, visible: null, monitor: "OK" }), "visible", ref),
    { kind: "unconfirmed", label: "未確定" },
  );
});

test("現在公開中 without a count reads the same in the detail and the trend", () => {
  const day = "2026-12-23";
  const words = {
    unconfirmed: ["未確定"],
    missing: ["記録なし"],
    before: ["掲載前", "締切済み・掲載待ち"],
    waiting: ["結果待ち"],
    unmeasured: ["配信・追加なし"],
  };
  for (const clock of [null, "06:30:00", "06:59:59", "07:00:00", "07:15:00", "07:18:00"]) {
    for (const monitor of [null, "OK", "CHECK_REQUIRED"]) {
      for (const publication_integrity of [null, "UNKNOWN"]) {
        for (const start of [null, "2026-12-24"]) {
          const ref = clock && jst(day, clock);
          const d = baseDay(day, { monitor, publication_integrity });
          const { schedule } = evaluateDaySummary(d, liveOpts(ref, { operationStartDay: start }));
          const { kind } = classifyTrendCell(d, "visible", ref, start);
          const name = [clock, monitor, publication_integrity, start].join(" ");
          assert.ok(words[kind].includes(missingVisibleLabel(d, schedule)), name);
          assert.equal(classifyTrendCell(d, "published", ref, start).kind, kind, name);
        }
      }
    }
  }
  // No issue, but the monitor ran: 07:15 and an unknown clock are both a missing record.
  for (const ref of [jst(day, "07:15:00"), null]) {
    assert.equal(classifyTrendCell(baseDay(day), "visible", ref).kind, "missing");
  }
});

test("an issue without a confirmed count is 未確定 in the summary, schedule and trend, and keeps its warning", () => {
  const day = "2026-12-23";
  const warnings = {
    UNKNOWN: ["朝の掲載件数を確定できません", "warn"],
    OK: ["朝の掲載件数を確定できません", null],
    MISSING: ["掲載対象がありましたが、朝の掲載結果を確認できません", "critical"],
    UNAPPROVED: ["未承認版の公開が検出されました", "critical"],
    MISMATCH: ["掲載内容に不一致が検出されました", "critical"],
    PARTIAL: ["一部のみ掲載されました", "warn"],
  };
  const integrityItems = (summary) =>
    summary.attention.filter((item) => item.code.startsWith("PUBLICATION_"));
  const published = (summary) => summary.milestones.find((m) => m.key === "published").value;
  for (const [integrity, [headline, severity]] of Object.entries(warnings)) {
    for (const clock of ["06:59:59", "07:00:00", "07:17:59", "07:18:00"]) {
      for (const monitor of [null, "OK"]) {
        for (const visible of [null, 0, 1]) {
          const name = [integrity, clock, monitor, visible].join(" ");
          const ref = jst(day, clock);
          const d = baseDay(day, { publication_integrity: integrity, monitor, visible });
          const summary = evaluateDaySummary(d, liveOpts(ref));
          assert.equal(summary.headline, headline, name);
          assert.equal(published(summary), "未確定", name);
          assert.equal(summary.schedule.publicationMissing, false, name);
          assert.deepEqual(
            integrityItems(summary).map((item) => item.severity),
            severity ? [severity] : [],
            name,
          );
          const cell = { kind: "unconfirmed", label: "未確定" };
          assert.deepEqual(classifyTrendCell(d, "published", ref), cell, name);
          assert.deepEqual(
            classifyTrendCell(d, "visible", ref),
            visible === null ? cell : { kind: "value", value: visible },
            name,
          );

          // A confirmed count, 0 included, is shown with the same warning.
          for (const n of [0, 2]) {
            const counted = { ...d, published: n };
            const result = evaluateDaySummary(counted, liveOpts(ref));
            assert.equal(published(result), `${n} 件`, name);
            assert.equal(result.schedule.publicationUnconfirmed, false, name);
            assert.deepEqual(
              integrityItems(result).map((item) => item.severity),
              severity ? [severity] : [],
              name,
            );
            assert.deepEqual(classifyTrendCell(counted, "published", ref), { kind: "value", value: n }, name);
          }
        }
      }
    }
  }

  // No issue, or a normal one in the older format: unchanged.
  for (const [clock, label, kind] of [
    ["06:30:00", "掲載前", "before"],
    ["07:00:00", "結果待ち", "waiting"],
    ["07:18:00", "記録なし", "missing"],
  ]) {
    const ref = jst(day, clock);
    const none = baseDay(day, { monitor: null });
    assert.equal(published(evaluateDaySummary(none, liveOpts(ref))), label);
    assert.equal(classifyTrendCell(none, "published", ref).kind, kind);
    assert.equal(classifyTrendCell(none, "visible", ref).kind, kind);
    const older = baseDay(day, { published: 2, visible: 2 });
    const summary = evaluateDaySummary(older, liveOpts(ref));
    assert.equal(summary.headline, "朝に2件掲載しました");
    assert.equal(published(summary), "2 件");
    assert.deepEqual(integrityItems(summary), []);
  }

  // The record of an issue also wins over "開始前".
  const early = evaluateDaySummary(
    baseDay(day, { state: null, publication_integrity: "UNKNOWN" }),
    liveOpts(jst(day, "08:00:00"), { operationStartDay: "2026-12-24" }),
  );
  assert.equal(early.headline, "朝の掲載件数を確定できません");
  assert.equal(published(early), "未確定");
});

test("summarizePipeline models 4-stage funnel and 3 stop groups with exact invariants", () => {
  assert.equal(summarizePipeline(null), null);
  assert.equal(summarizePipeline(undefined), null);

  const realCase = summarizePipeline({
    excluded: 21,
    selection_hold: 3,
    deferred: 34,
    generation_hold: 0,
    judge_hold: 0,
    validation_hold: 0,
    check_error: 4,
    passed: 2,
    repaired: 4,
    repaired_passed: 0,
    previous: 0,
  });
  assert.equal(realCase.selectedTotal, 64);
  assert.equal(realCase.selectedRelevant, 40);
  assert.equal(realCase.generatedForCheck, 6);
  assert.equal(realCase.generatedLabel, "照合に回した原稿");
  assert.equal(realCase.passed, 2);
  assert.equal(realCase.selectionStoppedTotal, 24);
  assert.equal(realCase.selectionHoldCount, 3);
  assert.equal(realCase.generationStoppedTotal, 34);
  assert.equal(realCase.checkStoppedTotal, 4);
  assert.deepEqual(realCase.selectionStops, [
    { key: "excluded", label: PIPELINE_LABELS.excluded, count: 21, kind: "filter" },
    { key: "selection_hold", label: PIPELINE_LABELS.selection_hold, count: 3, kind: "incomplete" },
  ]);
  assert.deepEqual(realCase.generationStops, [
    { key: "deferred", label: PIPELINE_LABELS.deferred, count: 34, kind: "cap" },
  ]);
  assert.deepEqual(realCase.checkStops, [
    { key: "check_error", label: PIPELINE_LABELS.check_error, count: 4, kind: "incomplete" },
  ]);
  assert.equal(realCase.stoppedTotal, 62);
  assert.equal(realCase.filterStoppedTotal, 21);
  assert.equal(realCase.capStoppedTotal, 34);
  assert.equal(realCase.incompleteStoppedTotal, 7);

  const withPrevious = summarizePipeline({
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
    previous: 7,
  });
  assert.equal(withPrevious.selectedTotal, 20);
  assert.equal(withPrevious.selectedRelevant, 14);
  assert.equal(withPrevious.generatedForCheck, 10);
  assert.equal(withPrevious.passed, 5);
  assert.equal(withPrevious.previous, 7);
  assert.equal(
    withPrevious.selectedTotal - withPrevious.selectedRelevant,
    withPrevious.selectionStoppedTotal,
  );
  assert.equal(
    withPrevious.selectedRelevant - withPrevious.generatedForCheck,
    withPrevious.generationStoppedTotal,
  );
  assert.equal(
    withPrevious.generatedForCheck - withPrevious.passed,
    withPrevious.checkStoppedTotal,
  );
  assert.deepEqual(withPrevious.selectionStops, [
    { key: "excluded", label: PIPELINE_LABELS.excluded, count: 4, kind: "filter" },
    { key: "selection_hold", label: PIPELINE_LABELS.selection_hold, count: 2, kind: "incomplete" },
  ]);
  assert.deepEqual(withPrevious.generationStops, [
    { key: "deferred", label: PIPELINE_LABELS.deferred, count: 1, kind: "cap" },
    { key: "generation_hold", label: PIPELINE_LABELS.generation_hold, count: 3, kind: "incomplete" },
  ]);
  assert.deepEqual(withPrevious.checkStops, [
    { key: "judge_hold", label: PIPELINE_LABELS.judge_hold, count: 2, kind: "filter" },
    { key: "validation_hold", label: PIPELINE_LABELS.validation_hold, count: 1, kind: "filter" },
    { key: "check_error", label: PIPELINE_LABELS.check_error, count: 2, kind: "incomplete" },
  ]);
  assert.equal(withPrevious.stoppedTotal, 15);
  assert.equal(withPrevious.filterStoppedTotal, 7);
  assert.equal(withPrevious.capStoppedTotal, 1);
  assert.equal(withPrevious.incompleteStoppedTotal, 7);
  assert.equal(withPrevious.stops.length, 7);

  const generationOnly = summarizePipeline({
    excluded: 2,
    selection_hold: 0,
    deferred: 0,
    generation_hold: 1,
    judge_hold: 0,
    validation_hold: 0,
    check_error: 0,
    passed: 0,
    repaired: 0,
    repaired_passed: 0,
    previous: 0,
  });
  assert.equal(generationOnly.selectedTotal, 3);
  assert.equal(generationOnly.selectedRelevant, 1);
  assert.equal(generationOnly.generatedForCheck, 0);
  assert.deepEqual(generationOnly.generationStops, [
    { key: "generation_hold", label: PIPELINE_LABELS.generation_hold, count: 1, kind: "incomplete" },
  ]);
  assert.deepEqual(generationOnly.checkStops, []);

  const allSelectionHold = summarizePipeline({
    excluded: 0,
    selection_hold: 5,
    deferred: 0,
    generation_hold: 0,
    judge_hold: 0,
    validation_hold: 0,
    check_error: 0,
    passed: 0,
    repaired: 0,
    repaired_passed: 0,
    previous: 0,
  });
  assert.equal(allSelectionHold.selectedTotal, 5);
  assert.equal(allSelectionHold.selectedRelevant, 0);
  assert.equal(allSelectionHold.generatedForCheck, 0);
  assert.equal(allSelectionHold.selectionHoldCount, 5);
  assert.deepEqual(allSelectionHold.selectionStops, [
    { key: "selection_hold", label: PIPELINE_LABELS.selection_hold, count: 5, kind: "incomplete" },
  ]);
  assert.deepEqual(allSelectionHold.generationStops, []);
  assert.deepEqual(allSelectionHold.checkStops, []);

  const checkOnly = summarizePipeline({
    excluded: 0,
    selection_hold: 0,
    deferred: 0,
    generation_hold: 0,
    judge_hold: 1,
    validation_hold: 0,
    check_error: 2,
    passed: 3,
    repaired: 0,
    repaired_passed: 0,
    previous: 0,
  });
  assert.equal(checkOnly.selectionStoppedTotal, 0);
  assert.equal(checkOnly.generationStoppedTotal, 0);
  assert.deepEqual(checkOnly.selectionStops, []);
  assert.deepEqual(checkOnly.generationStops, []);
  assert.equal(checkOnly.checkStoppedTotal, 3);
  assert.equal(checkOnly.selectedRelevant, checkOnly.selectedTotal);
  assert.equal(checkOnly.generatedForCheck - checkOnly.passed, 3);

  const allPassed = summarizePipeline({
    excluded: 0,
    selection_hold: 0,
    deferred: 0,
    generation_hold: 0,
    judge_hold: 0,
    validation_hold: 0,
    check_error: 0,
    passed: 2,
    repaired: 0,
    repaired_passed: 0,
    previous: 0,
  });
  assert.equal(allPassed.selectedTotal, 2);
  assert.equal(allPassed.selectedRelevant, 2);
  assert.equal(allPassed.generatedForCheck, 2);
  assert.deepEqual(allPassed.stops, []);

  const empty = summarizePipeline({
    excluded: 0,
    selection_hold: 0,
    deferred: 0,
    generation_hold: 0,
    judge_hold: 0,
    validation_hold: 0,
    check_error: 0,
    passed: 0,
    repaired: 0,
    repaired_passed: 0,
    previous: 0,
  });
  assert.equal(empty.selectedTotal, 0);
  assert.equal(empty.selectedRelevant, 0);
  assert.equal(empty.generatedForCheck, 0);
  assert.deepEqual(empty.stops, []);
});

test("formatPreExclusionNote renders only when received exceeds eligible", () => {
  assert.equal(
    formatPreExclusionNote(80, 64),
    "選定前の素材 80 件のうち 16 件は、選定前に対象外となりました（鮮度切れ・除外記録・処理済み・重複など）。",
  );
  assert.equal(formatPreExclusionNote(64, 64), null);
  assert.equal(formatPreExclusionNote(60, 64), null);
  assert.equal(formatPreExclusionNote(null, 64), null);
  assert.equal(formatPreExclusionNote(80, null), null);
  assert.equal(formatPreExclusionNote(undefined, undefined), null);
  assert.equal(formatPreExclusionNote(Number.NaN, 10), null);
});

test("summarizeRates keeps edit and question approval rates unmeasured when reviewed is 0 or null", () => {
  const unreviewed = summarizeRates({ pending: 3, reviewed: 0, reviewed_edited: 0, questions: 4, approved_questions: 2 });
  assert.equal(unreviewed.editRate, null);
  assert.equal(unreviewed.editRateLabel, "未測定");
  assert.equal(unreviewed.questionApprovalRateLabel, "未測定");

  const nullReviewed = summarizeRates({ pending: null, reviewed: null, reviewed_edited: 1, questions: 2, approved_questions: 1 });
  assert.equal(nullReviewed.editRateLabel, "未測定");
  assert.equal(nullReviewed.questionApprovalRateLabel, "未測定");

  const measuredZero = summarizeRates({ pending: 1, reviewed: 4, reviewed_edited: 0, questions: 2, approved_questions: 0 });
  assert.equal(measuredZero.editRateLabel, "0.0%（0/4）");
  assert.equal(measuredZero.questionApprovalRateLabel, "0.0%（0/2）");

  const zeroQuestions = summarizeRates({ pending: 0, reviewed: 5, reviewed_edited: 2, questions: 0, approved_questions: 0 });
  assert.equal(zeroQuestions.editRateLabel, "40.0%（2/5）");
  assert.equal(zeroQuestions.questionApprovalRateLabel, "未測定");
});

test("summarizeMonitorRate excludes future and pre-07:18 unmonitored days and formats missing count", () => {
  assert.equal(summarizeMonitorRate([], jst("2026-12-23", "08:00:00")).label, "未測定");
  const preMonitorOnly = [
    baseDay("2026-12-23", { state: "DONE", monitor: null }),
    baseDay("2026-12-24", { state: null, monitor: null }),
  ];
  assert.equal(summarizeMonitorRate(preMonitorOnly, jst("2026-12-23", "07:17:59")).label, "未測定");

  const fiveDays = [
    baseDay("2026-12-19", { state: "DONE", monitor: "OK" }),
    baseDay("2026-12-20", { state: "DONE", monitor: "OK" }),
    baseDay("2026-12-21", { state: "DONE", monitor: "OK" }),
    baseDay("2026-12-22", { state: "DONE", monitor: "OK" }),
    baseDay("2026-12-23", { state: "DONE", monitor: null }),
    baseDay("2026-12-24", { state: "DONE", monitor: null }),
  ];
  assert.equal(summarizeMonitorRate(fiveDays, jst("2026-12-23", "07:18:00")).label, "80.0%（4/5日・欠測1日）");

  const nonOk = [
    baseDay("2026-12-19", { state: "PARTIAL", monitor: "OK" }),
    baseDay("2026-12-20", { state: "FAILED", monitor: "OK" }),
    baseDay("2026-12-21", { state: "DONE", monitor: "CHECK_REQUIRED" }),
    baseDay("2026-12-22", { state: "DONE", monitor: "OK" }),
  ];
  assert.equal(summarizeMonitorRate(nonOk, jst("2026-12-23", "06:00:00")).label, "25.0%（1/4日）");
});

test("extractAttentionItems handles publication_integrity, budget_status (latest-only), state, monitor, stale, and pipeline", () => {
  const ref = jst("2026-12-23", "08:00:00");

  for (const [value, expected] of [
    ["OK", null],
    [null, null],
    ["PARTIAL", "warn"],
    ["UNKNOWN", "warn"],
    ["MISSING", "critical"],
    ["UNAPPROVED", "critical"],
    ["MISMATCH", "critical"],
    ["FUTURE_STATE", "warn"],
  ]) {
    const items = extractAttentionItems(
      baseDay("2026-12-23", { published: value === "MISSING" ? 0 : 1, publication_integrity: value }),
      liveOpts(ref),
    );
    const hit = items.find((i) => i.code.startsWith("PUBLICATION_"));
    assert.equal(hit?.severity ?? null, expected, String(value));
  }

  // MISSING with published: null must not emit duplicate PUBLICATION_RECORD_MISSING
  const missingNull = extractAttentionItems(
    baseDay("2026-12-23", { published: null, publication_integrity: "MISSING" }),
    liveOpts(ref),
  );
  assert.deepEqual(
    missingNull.filter((i) => i.code.startsWith("PUBLICATION_")).map((i) => i.code),
    ["PUBLICATION_INTEGRITY_MISSING"],
  );

  // Publication missing before 07:18 (with monitor present) uses non-07:18 message (S4)
  const earlyPubMissing = extractAttentionItems(
    baseDay("2026-12-23", { published: null, monitor: "OK" }),
    liveOpts(jst("2026-12-23", "07:16:00")),
  );
  assert.match(earlyPubMissing.find((i) => i.code === "PUBLICATION_RECORD_MISSING").detail, /監視記録はありますが/);
  assert.deepEqual(classifyTrendCell(baseDay("2026-12-23", { monitor: "OK" }), "published", jst("2026-12-23", "07:16:00")), {
    kind: "missing",
    label: "欠測",
  });

  // High Day.cost never creates budget alert, and budget_status is suppressed on past days and sharedDaily (S1)
  assert.equal(
    extractAttentionItems(baseDay("2026-12-23", { published: 1, cost: 999_999_999 }), liveOpts(ref, { budgetStatus: null }))
      .some((i) => i.code.startsWith("BUDGET_")),
    false,
  );
  assert.equal(
    extractAttentionItems(baseDay("2026-12-22", { published: 1 }), liveOpts(ref, { isLatestDay: false, budgetStatus: "EXCEEDED" }))
      .some((i) => i.code.startsWith("BUDGET_")),
    false,
  );
  assert.equal(
    extractAttentionItems(baseDay("2026-12-23", { published: 1 }), { referenceNowMs: ref, sharedDaily: true, isLatestDay: true, budgetStatus: "EXCEEDED" })
      .some((i) => i.code.startsWith("BUDGET_")),
    false,
  );
  assert.equal(
    extractAttentionItems(baseDay("2026-12-23", { published: 1 }), liveOpts(ref, { budgetStatus: "EXCEEDED" }))
      .find((i) => i.code === "BUDGET_EXCEEDED")?.targetSection,
    "budget",
  );
  assert.equal(
    extractAttentionItems(baseDay("2026-12-23", { published: 1 }), liveOpts(ref, { budgetStatus: "EXCEEDED" }))
      .find((i) => i.code === "BUDGET_EXCEEDED")?.severity,
    "critical",
  );
  assert.equal(
    extractAttentionItems(baseDay("2026-12-23", { published: 1 }), liveOpts(ref, { budgetStatus: "AT_LIMIT" }))
      .find((i) => i.code === "BUDGET_AT_LIMIT")?.severity,
    "warn",
  );

  // All state values including null after release (S6) and unknown
  assert.equal(extractAttentionItems(baseDay("2026-12-23", { published: 1, state: "FAILED" }), liveOpts(ref)).find((i) => i.code === "STATE_FAILED")?.severity, "critical");
  assert.equal(extractAttentionItems(baseDay("2026-12-23", { published: 1, state: "PARTIAL" }), liveOpts(ref)).find((i) => i.code === "STATE_PARTIAL")?.severity, "warn");
  assert.equal(extractAttentionItems(baseDay("2026-12-23", { published: 1, state: "WAITING" }), liveOpts(ref)).find((i) => i.code === "STATE_INCOMPLETE_AFTER_RELEASE")?.severity, "warn");
  assert.equal(extractAttentionItems(baseDay("2026-12-23", { published: 1, state: null }), liveOpts(jst("2026-12-23", "07:05:00"))).find((i) => i.code === "STATE_UNRUN_AFTER_RELEASE")?.severity, "warn");
  assert.equal(extractAttentionItems(baseDay("2026-12-23", { published: 1, state: "NEW_STATE" }), liveOpts(ref)).find((i) => i.code === "STATE_UNKNOWN")?.severity, "warn");

  // Monitor CHECK_REQUIRED empty note fallback (Nit), MONITOR_MISSING, unknown
  const checkReq = extractAttentionItems(baseDay("2026-12-23", { published: 1, monitor: "CHECK_REQUIRED", monitor_note: "" }), liveOpts(ref));
  assert.equal(checkReq.find((i) => i.code === "MONITOR_CHECK_REQUIRED")?.severity, "critical");
  assert.match(checkReq.find((i) => i.code === "MONITOR_CHECK_REQUIRED").detail, /確認が必要な項目/);
  assert.equal(extractAttentionItems(baseDay("2026-12-23", { published: 1, monitor: null }), liveOpts(ref)).some((i) => i.code === "MONITOR_MISSING"), true);
  assert.equal(extractAttentionItems(baseDay("2026-12-23", { published: 1, monitor: "UNKNOWN_MON" }), liveOpts(ref)).some((i) => i.code === "MONITOR_UNKNOWN"), true);

  // STALE_UPDATE wording ("24時間を超えて") and PIPELINE_*
  const staleAndPipe = extractAttentionItems(
    baseDay("2026-12-23", {
      published: 1,
      updated_at: "2026-12-22T07:59:59.999+09:00",
      generation_summary: "",
      check_error_summary: "上限",
      pipeline: { excluded: 0, selection_hold: 0, deferred: 0, generation_hold: 1, judge_hold: 0, validation_hold: 0, check_error: 2, passed: 1, repaired: 0, repaired_passed: 0, previous: 0 },
    }),
    liveOpts(ref),
  );
  assert.match(staleAndPipe.find((i) => i.code === "STALE_UPDATE").detail, /24時間を超えて/);
  assert.match(staleAndPipe.find((i) => i.code === "STALE_UPDATE").detail, /2026-12-22 07:59 JST/);
  assert.equal(staleAndPipe.find((i) => i.code === "STALE_UPDATE").targetSection, undefined);
  assert.equal(checkReq.find((i) => i.code === "MONITOR_CHECK_REQUIRED").targetSection, "monitor");
  assert.equal(staleAndPipe.find((i) => i.code === "PIPELINE_CHECK_ERROR").title, "照合・再修正が完了せず 2件");
  assert.equal(staleAndPipe.find((i) => i.code === "PIPELINE_CHECK_ERROR").detail, "上限");
  assert.equal(staleAndPipe.find((i) => i.code === "PIPELINE_GENERATION_HOLD").title, "原稿の生成に至らず 1件");
  assert.match(staleAndPipe.find((i) => i.code === "PIPELINE_GENERATION_HOLD").detail, /詳細は「② 選定・生成・照合（AI）」/);

  // targetSection omitted when ops/budget unavailable
  const noOps = extractAttentionItems(
    baseDay("2026-12-23", { published: 1, monitor: "CHECK_REQUIRED" }),
    liveOpts(ref, { hasOpsSection: false, hasBudgetSection: false, budgetStatus: "EXCEEDED" }),
  );
  assert.equal(noOps.some((i) => i.targetSection === "ops" || i.targetSection === "budget"), false);
  // Ordering: critical -> info (PENDING_BEFORE_CUTOFF) -> warn
  const orderedAlerts = extractAttentionItems(
    baseDay("2026-12-23", {
      state: "PARTIAL",
      monitor: "CHECK_REQUIRED",
      published: null,
      pending: 2,
    }),
    liveOpts(jst("2026-12-23", "06:30:00")),
  );
  assert.equal(orderedAlerts[0].severity, "critical");
  assert.equal(orderedAlerts[1].severity, "info");
  assert.equal(orderedAlerts[1].code, "PENDING_BEFORE_CUTOFF");
  assert.equal(orderedAlerts[2].severity, "warn");
});

test("normalizeSourceOutcomes and extractAttentionItems handle 8 statuses, aggregation, PENDING stall, legacy FAILED, and null fallback", () => {
  const ref = jst("2026-12-23", "08:00:00");
  assert.deepEqual(UNIT_LABELS, { PAPER: "論文", MODEL: "モデル", SEARCH_RESULT: "検索結果", UPDATE: "更新項目" });
  assert.deepEqual(normalizeSourceOutcomes(baseDay("2026-12-23", { source_outcomes: null })), {
    mode: "unrecorded",
    unrecordedStructured: true,
    items: [],
  });
  assert.deepEqual(normalizeSourceOutcomes(baseDay("2026-12-23", { source_outcomes: [] })), {
    mode: "structured",
    unrecordedStructured: false,
    items: [],
  });
  assert.equal(extractAttentionItems(baseDay("2026-12-23", { published: 1, source_outcomes: null }), liveOpts(ref)).length, 0);
  assert.equal(extractAttentionItems(baseDay("2026-12-23", { published: 1, source_outcomes: [] }), liveOpts(ref)).length, 0);

  const structuredDay = baseDay("2026-12-23", {
    published: 1,
    source_outcomes: [
      sourceRow({ source_id: "arxiv", display_name: "arXiv", status: "DONE" }),
      sourceRow({ source_id: "web_search.ja", display_name: "Web検索（日本語）", status: "EMPTY", count: 0, unit: "SEARCH_RESULT" }),
      sourceRow({ source_id: "web_search.en", display_name: "Web検索（英語）", status: "FAILED", count: null, unit: "SEARCH_RESULT", reason_code: "TIMEOUT" }),
      sourceRow({ source_id: "hf_hub", display_name: "HF Hub", status: "PARTIAL", count: 1, unit: "MODEL" }),
      sourceRow({ source_id: "gcp", display_name: "GCP Feed", status: "HELD", count: null, unit: "UPDATE" }),
      sourceRow({ source_id: "cf", display_name: "Cloudflare", status: "PENDING", count: null, unit: "UPDATE" }),
      sourceRow({ source_id: "k8s", display_name: "Kubernetes", status: "NOT_RUN", count: null, unit: "UPDATE" }),
      sourceRow({ source_id: "dc", display_name: "Durability", status: "UNRECORDED", count: null, unit: "UPDATE" }),
      sourceRow({ source_id: "rss", display_name: "Custom RSS", status: "UNRECORDED", count: null, unit: "UPDATE" }),
      sourceRow({ source_id: "weird", display_name: "Weird", status: "FUTURE_STATUS", count: null, unit: "UPDATE" }),
    ],
  });
  const norm = normalizeSourceOutcomes(structuredDay, { expectedRunDay: true });
  assert.equal(norm.items[1].unitLabel, "検索結果");
  assert.equal(norm.items[1].severity, "normal");
  assert.equal(norm.items[2].severity, "warn"); // S12: SOURCE_FAILED is warn
  assert.equal(norm.items[4].statusLabel, "取得見送り");
  assert.equal(norm.items[6].severity, "warn"); // S7: NOT_RUN matches alert severity on expectedRunDay

  const alerts = extractAttentionItems(structuredDay, liveOpts(ref));
  assert.equal(alerts.some((a) => a.code.includes("web_search.ja")), false); // EMPTY never flagged
  assert.equal(alerts.find((a) => a.code === "SOURCE_FAILED:web_search.en")?.severity, "warn");
  assert.equal(alerts.some((a) => a.code === "SOURCE_PARTIAL:hf_hub"), true);
  assert.equal(alerts.find((a) => a.code === "SOURCE_HELD:gcp")?.title, "GCP Feedの取得を見送り");
  assert.equal(alerts.find((a) => a.code === "SOURCE_HELD:gcp")?.bucket, "notice");
  assert.equal(alerts.find((a) => a.code === "SOURCE_FAILED:web_search.en")?.bucket, "action");
  assert.equal(alerts.some((a) => a.code === "SOURCE_PENDING_STALLED:cf"), true); // S5
  assert.equal(alerts.some((a) => a.code === "SOURCE_NOT_RUN:k8s"), true);
  assert.equal(alerts.some((a) => a.code === "SOURCE_UNKNOWN:weird"), true);
  // S8: Multiple UNRECORDED entries aggregated into one notice alert
  const unrecorded = alerts.filter((a) => a.code === "SOURCE_UNRECORDED");
  assert.equal(unrecorded.length, 1);
  assert.equal(unrecorded[0].title, "未記録の情報源が2件");
  assert.equal(unrecorded[0].bucket, "notice");

  // S11 + M4: source_outcomes === null with non-empty route_outcomes keeps legacy info and flags FAILED + unknown
  const legacyDay = baseDay("2026-12-23", {
    published: 1,
    source_outcomes: null,
    durability_dated_count: 2,
    route_outcomes: {
      durability: { status: "DONE", count: 10, reason: "" },
      hf_hub: { status: "FAILED", count: null, reason: "TIMEOUT" },
      web_search: { status: "LEGACY_UNKNOWN", count: null, reason: "" },
    },
  });
  const legacyNorm = normalizeSourceOutcomes(legacyDay);
  assert.equal(legacyNorm.mode, "legacy");
  assert.equal(legacyNorm.unrecordedStructured, true);
  assert.equal(legacyNorm.items[0].datedCount, 2);
  const legacyAlerts = extractAttentionItems(legacyDay, liveOpts(ref));
  assert.deepEqual(
    legacyAlerts.map((a) => a.code),
    ["SOURCE_FAILED:hf_hub", "SOURCE_UNKNOWN:web_search"],
  );
});

test("evaluateDaySummary handles next edition, publication_integrity headlines, published===0, and sharedDaily", () => {
  const evening = jst("2026-12-23", "18:00:00");
  assert.equal(
    evaluateDaySummary(baseDay("2026-12-24", { state: "RUNNING", monitor: null }), liveOpts(evening)).headline,
    "次回配信を準備中です",
  );
  assert.equal(
    evaluateDaySummary(baseDay("2026-12-24", { state: null, monitor: null }), liveOpts(evening)).headline,
    "次回配信の準備状況（まだ開始前）",
  );
  assert.equal(
    evaluateDaySummary(baseDay("2026-12-24", { state: "UNKNOWN_NEXT", monitor: null }), liveOpts(evening)).headline,
    "次回配信の状態を確認してください",
  );
  // Next edition with DONE and pending > 0 surfaces pending count in headline & actionItems without warn tone
  const nextPending = evaluateDaySummary(
    baseDay("2026-12-24", { state: "DONE", monitor: null, pending: 3, approved: 0 }),
    liveOpts(evening),
  );
  assert.equal(nextPending.headline, "確認待ちの原稿が3件あります（締切 06:45）");
  assert.equal(nextPending.tone, "normal");
  assert.equal(nextPending.actionItems.find((i) => i.code === "PENDING_BEFORE_CUTOFF")?.targetSection, "review");
  assert.equal(nextPending.actionItems.find((i) => i.code === "PENDING_BEFORE_CUTOFF")?.severity, "info");
  // Next edition with DONE and pending === 0 stays on completion headline
  assert.equal(
    evaluateDaySummary(
      baseDay("2026-12-24", { state: "DONE", monitor: null, pending: 0, approved: 0 }),
      liveOpts(evening),
    ).headline,
    "次回配信の収集・選定が完了しました",
  );
  // Today between 06:45 and 07:00 distinguishes approved_at_cutoff (frozen at release) from current approved
  assert.equal(
    evaluateDaySummary(
      baseDay("2026-12-23", { state: "DONE", monitor: null, published: null, drafts: 0, pending: 0, approved: 0 }),
      liveOpts(jst("2026-12-23", "06:50:00")),
    ).headline,
    "承認締切を過ぎました（日次原稿はありません）",
  );
  // Both null (unconfirmed cutoff and current approved)
  assert.equal(
    evaluateDaySummary(
      baseDay("2026-12-23", { state: "DONE", monitor: null, published: null, drafts: 2, pending: null, approved: null, approved_at_cutoff: null }),
      liveOpts(jst("2026-12-23", "06:50:00")),
    ).headline,
    "承認締切を過ぎました。朝の掲載結果は未確定です",
  );
  // Cutoff unconfirmed (null), current approved === 0
  assert.equal(
    evaluateDaySummary(
      baseDay("2026-12-23", { state: "DONE", monitor: null, published: null, drafts: 2, pending: 2, approved: 0, approved_at_cutoff: null }),
      liveOpts(jst("2026-12-23", "06:50:00")),
    ).headline,
    "承認締切を過ぎました。朝の掲載結果は未確定です",
  );
  // Cutoff unconfirmed (null), current approved === 1
  assert.equal(
    evaluateDaySummary(
      baseDay("2026-12-23", { state: "DONE", monitor: null, published: null, drafts: 2, pending: 1, approved: 1, approved_at_cutoff: null }),
      liveOpts(jst("2026-12-23", "06:50:00")),
    ).headline,
    "承認締切を過ぎました。朝の掲載結果は未確定です",
  );
  // Cutoff === 0, current approved === 1 (e.g. post-cutoff approval)
  assert.equal(
    evaluateDaySummary(
      baseDay("2026-12-23", { state: "DONE", monitor: null, published: null, drafts: 2, pending: 1, approved: 1, approved_at_cutoff: 0 }),
      liveOpts(jst("2026-12-23", "06:50:00")),
    ).headline,
    "承認締切を過ぎました（締切時の承認 0 件・朝の掲載は確定待ち）",
  );
  // Cutoff === 1
  assert.equal(
    evaluateDaySummary(
      baseDay("2026-12-23", { state: "DONE", monitor: null, published: null, drafts: 2, pending: 1, approved: 1, approved_at_cutoff: 1 }),
      liveOpts(jst("2026-12-23", "06:50:00")),
    ).headline,
    "承認締切を過ぎました（締切時の承認 1 件・07:00の掲載待ち）",
  );
  // PENDING_BEFORE_CUTOFF boundaries: 06:45:00 fires, 06:45:01 does not, unknown clock does not
  assert.equal(
    extractAttentionItems(
      baseDay("2026-12-23", { state: "DONE", monitor: null, published: null, pending: 2 }),
      liveOpts(jst("2026-12-23", "06:45:00")),
    ).some((i) => i.code === "PENDING_BEFORE_CUTOFF"),
    true,
  );
  assert.equal(
    extractAttentionItems(
      baseDay("2026-12-23", { state: "DONE", monitor: null, published: null, pending: 2 }),
      liveOpts(jst("2026-12-23", "06:45:01")),
    ).some((i) => i.code === "PENDING_BEFORE_CUTOFF"),
    false,
  );
  assert.equal(
    extractAttentionItems(
      baseDay("2026-12-23", { state: "DONE", monitor: null, published: null, pending: 2 }),
      { referenceNowMs: null, sharedDaily: false, isLatestDay: true },
    ).some((i) => i.code === "PENDING_BEFORE_CUTOFF"),
    false,
  );
  // Today before 06:45 with pending > 0 surfaces pending headline and action item
  const todayPending = evaluateDaySummary(
    baseDay("2026-12-23", { state: "DONE", monitor: null, published: null, pending: 2, approved: 0 }),
    liveOpts(jst("2026-12-23", "06:30:00")),
  );
  assert.equal(todayPending.headline, "確認待ちの原稿が2件あります（締切 06:45）");
  assert.equal(todayPending.actionItems.some((i) => i.code === "PENDING_BEFORE_CUTOFF"), true);
  // Past edition never raises PENDING_BEFORE_CUTOFF
  const pastPending = evaluateDaySummary(
    baseDay("2026-12-22", { state: "DONE", monitor: "OK", published: 1, pending: 2 }),
    liveOpts(jst("2026-12-23", "06:30:00")),
  );
  assert.equal(pastPending.actionItems.some((i) => i.code === "PENDING_BEFORE_CUTOFF"), false);
  // Notice-only (HELD / UNRECORDED) does not turn banner tone to warn
  const noticeOnly = evaluateDaySummary(
    baseDay("2026-12-23", {
      state: "DONE",
      monitor: "OK",
      published: 1,
      source_outcomes: [
        sourceRow({ source_id: "dc", display_name: "Durability", status: "HELD", count: null }),
        sourceRow({ source_id: "k8s", display_name: "Kubernetes", status: "UNRECORDED", count: null }),
      ],
    }),
    liveOpts(jst("2026-12-23", "08:00:00")),
  );
  assert.equal(noticeOnly.tone, "success");
  assert.equal(noticeOnly.actionItems.length, 0);
  assert.equal(noticeOnly.noticeItems.length, 2);
  assert.equal(
    evaluateDaySummary(
      baseDay("2026-12-24", { state: "DONE", monitor: null, awaiting_primary: true }),
      liveOpts(evening),
    ).headline,
    "次回配信は一次資料の確認待ちです",
  );

  // S3: Distinct headlines for MISSING / MISMATCH / UNAPPROVED / PARTIAL
  const ref = jst("2026-12-23", "08:00:00");
  const missingSum = evaluateDaySummary(baseDay("2026-12-23", { published: 0, publication_integrity: "MISSING" }), liveOpts(ref));
  assert.equal(missingSum.tone, "critical");
  assert.equal(missingSum.headline, "掲載対象がありましたが、朝の掲載は0件でした");

  // MISSING with published === null must not assert "0件" (Should-3)
  const missingNullSum = evaluateDaySummary(baseDay("2026-12-23", { published: null, publication_integrity: "MISSING" }), liveOpts(ref));
  assert.equal(missingNullSum.tone, "critical");
  assert.equal(missingNullSum.headline, "掲載対象がありましたが、朝の掲載結果を確認できません");
  assert.equal(missingNullSum.attention.find((i) => i.code === "PUBLICATION_INTEGRITY_MISSING").title, "朝の掲載結果を確認できません");

  // DaySummaryEvaluation includes normalized sources consistent with attention severity (Should-2)
  const evalWithNotRun = evaluateDaySummary(
    baseDay("2026-12-23", { published: 1, source_outcomes: [sourceRow({ source_id: "k8s", status: "NOT_RUN" })] }),
    liveOpts(ref),
  );
  assert.equal(evalWithNotRun.expectedRunDay, true);
  assert.equal(evalWithNotRun.sources.items[0].severity, "warn");

  // legacyDisplayNames maps raw legacy IDs to friendly display names (Nit-5)
  const evalLegacyNamed = evaluateDaySummary(
    baseDay("2026-12-23", {
      published: 1,
      source_outcomes: null,
      route_outcomes: { hf_hub: { status: "PARTIAL", count: 1, reason: "" } },
    }),
    liveOpts(ref, { legacyDisplayNames: new Map([["hf_hub", "Hugging Face Hub"]]) }),
  );
  assert.equal(evalLegacyNamed.sources.items[0].displayName, "Hugging Face Hub");
  assert.match(evalLegacyNamed.attention[0].title, /Hugging Face Hub/);

  const mismatchSum = evaluateDaySummary(baseDay("2026-12-23", { published: 2, publication_integrity: "MISMATCH" }), liveOpts(ref));
  assert.equal(mismatchSum.tone, "critical");
  assert.equal(mismatchSum.headline, "掲載内容に不一致が検出されました");

  const unapprovedSum = evaluateDaySummary(baseDay("2026-12-23", { published: 1, publication_integrity: "UNAPPROVED" }), liveOpts(ref));
  assert.equal(unapprovedSum.tone, "critical");
  assert.equal(unapprovedSum.headline, "未承認版の公開が検出されました");

  const zeroOk = evaluateDaySummary(baseDay("2026-12-23", { published: 0, publication_integrity: "OK" }), liveOpts(ref));
  assert.equal(zeroOk.tone, "normal");
  assert.equal(zeroOk.headline, "朝の掲載はありませんでした");

  const zeroNull = evaluateDaySummary(baseDay("2026-12-23", { published: 0, publication_integrity: null }), liveOpts(ref));
  assert.equal(zeroNull.tone, "normal");
  assert.equal(zeroNull.headline, "朝の掲載はありませんでした");

  const draftsNoApproval = evaluateDaySummary(
    baseDay("2026-12-23", { state: "DONE", monitor: null, published: null, drafts: 2, approved: 0 }),
    liveOpts(jst("2026-12-23", "06:30:00")),
  );
  assert.equal(draftsNoApproval.headline, "日次原稿2件のうち、承認済みは0件です");

  // sharedDaily suppresses stale and budget warnings in evaluateDaySummary
  const shared = evaluateDaySummary(
    baseDay("2026-12-23", { published: 2, updated_at: "2026-12-20T00:00:00+09:00", publication_integrity: "OK" }),
    { referenceNowMs: ref, sharedDaily: true, isLatestDay: true, budgetStatus: "EXCEEDED" },
  );
  assert.equal(shared.tone, "success");
  assert.equal(shared.attention.length, 0);
});

test("resolveArticleProvenance preserves null, filters fact_indices, blocks non-http URLs, and never infers evidence", () => {
  const names = new Map([["arxiv", "arXiv"]]);
  assert.deepEqual(
    resolveArticleProvenance({ facts: ["f0"], discovery_source_ids: null, evidence_sources: null }, names),
    { discoverySources: null, evidenceSources: null },
  );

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
        { display_name: "HTTP URL", url: "http://example.test/doc", fact_indices: [0] },
        { display_name: "Userinfo URL", url: "https://trusted.example@evil.example/doc", fact_indices: [0] },
        { display_name: "Bad URL", url: "not-a-url", fact_indices: [] },
      ],
    },
    names,
  );
  assert.deepEqual(full.discoverySources, [{ id: "arxiv", label: "arXiv" }]);
  assert.deepEqual(full.evidenceSources, [
    { displayName: "Safe Source", url: "https://example.test/doc", factIndices: [0, 2] },
    { displayName: "JS URL", url: null, factIndices: [1] },
    { displayName: "HTTP URL", url: null, factIndices: [0] },
    { displayName: "Userinfo URL", url: null, factIndices: [0] },
    { displayName: "Bad URL", url: null, factIndices: [] },
  ]);
});

test("resolveArticleProvenance preserves duplicate-URL evidence sources in order", () => {
  const sharedUrl = "https://example.test/bulletin";
  const duplicateSources = resolveArticleProvenance({
    facts: ["f0", "f1"],
    discovery_source_ids: ["web_search.ja"],
    evidence_sources: [
      { display_name: "Lead Source", url: sharedUrl, fact_indices: [0, 1] },
      { display_name: "Cross-Referenced Source", url: sharedUrl, fact_indices: [] },
    ],
  });
  assert.deepEqual(duplicateSources.evidenceSources, [
    { displayName: "Lead Source", url: sharedUrl, factIndices: [0, 1] },
    { displayName: "Cross-Referenced Source", url: sharedUrl, factIndices: [] },
  ]);
});

test("orderSourceOutcomesForDisplay stably orders DONE/PARTIAL before EMPTY before others", () => {
  const input = [
    { sourceId: "failed", status: "FAILED" },
    { sourceId: "held", status: "HELD" },
    { sourceId: "empty1", status: "EMPTY" },
    { sourceId: "partial", status: "PARTIAL" },
    { sourceId: "not_run", status: "NOT_RUN" },
    { sourceId: "done1", status: "DONE" },
    { sourceId: "pending", status: "PENDING" },
    { sourceId: "empty2", status: "EMPTY" },
    { sourceId: "unrecorded", status: "UNRECORDED" },
    { sourceId: "weird", status: "FUTURE_STATUS" },
    { sourceId: "done2", status: "DONE" },
  ];
  const snapshot = input.map((r) => r.sourceId);
  const ordered = orderSourceOutcomesForDisplay(input);
  assert.deepEqual(input.map((r) => r.sourceId), snapshot);
  assert.deepEqual(orderSourceOutcomesForDisplay([]), []);
  assert.deepEqual(
    ordered.map((r) => r.sourceId),
    [
      "partial",
      "done1",
      "done2",
      "empty1",
      "empty2",
      "failed",
      "held",
      "not_run",
      "pending",
      "unrecorded",
      "weird",
    ],
  );
});

test("formatSourcesSummaryLabel distinguishes issue hints, legacy, empty, unrecorded, and none without claiming normal", () => {
  assert.equal(
    formatSourcesSummaryLabel({
      mode: "structured",
      unrecordedStructured: false,
      items: [{ status: "DONE" }, { status: "EMPTY" }],
    }),
    "情報源の取得状況",
  );
  assert.equal(
    formatSourcesSummaryLabel({
      mode: "structured",
      unrecordedStructured: false,
      items: [{ status: "UNRECORDED" }, { status: "NOT_RUN" }, { status: "PENDING" }],
    }),
    "情報源の取得状況",
  );
  assert.equal(
    formatSourcesSummaryLabel({
      mode: "structured",
      unrecordedStructured: false,
      items: [
        { status: "PARTIAL" },
        { status: "HELD" },
        { status: "FAILED" },
        { status: "FAILED" },
      ],
    }),
    "情報源の取得状況（失敗あり・見送りあり・一部取得あり）",
  );
  assert.equal(
    formatSourcesSummaryLabel({
      mode: "structured",
      unrecordedStructured: false,
      items: [{ status: "HELD" }],
    }),
    "情報源の取得状況（見送りあり）",
  );
  assert.equal(
    formatSourcesSummaryLabel({
      mode: "structured",
      unrecordedStructured: false,
      items: [],
    }),
    "情報源の取得状況（有効な情報源なし）",
  );
  assert.equal(
    formatSourcesSummaryLabel({
      mode: "unrecorded",
      unrecordedStructured: true,
      items: [],
    }),
    "情報源の取得状況（未記録）",
  );
  assert.equal(
    formatSourcesSummaryLabel({
      mode: "none",
      unrecordedStructured: false,
      items: [],
    }),
    "情報源の取得状況（記録なし）",
  );
  assert.equal(
    formatSourcesSummaryLabel({
      mode: "legacy",
      unrecordedStructured: true,
      items: [{ status: "DONE" }, { status: "EMPTY" }],
    }),
    "情報源の取得状況（旧記録）",
  );
  assert.equal(
    formatSourcesSummaryLabel({
      mode: "legacy",
      unrecordedStructured: true,
      items: [{ status: "FAILED" }, { status: "PARTIAL" }, { status: "DONE" }],
    }),
    "情報源の取得状況（旧記録・失敗あり・一部取得あり）",
  );
});

test("summarizeInitialReachedSources handles positive, non-acquired positive, mixed unmeasured, and omission cases", () => {
  const row = (sourceId, status, reached, displayName = sourceId) => ({
    sourceId,
    displayName,
    status,
    reached,
  });

  // Positive DONE/PARTIAL without null
  assert.deepEqual(
    summarizeInitialReachedSources({
      mode: "structured",
      unrecordedStructured: false,
      items: [row("arxiv", "DONE", 2, "arXiv"), row("hf_hub", "PARTIAL", 1, "HF Hub")],
    }),
    {
      kind: "entries",
      items: [
        { sourceId: "arxiv", displayName: "arXiv", reached: 2 },
        { sourceId: "hf_hub", displayName: "HF Hub", reached: 1 },
      ],
      hasUnmeasuredAcquired: false,
    },
  );

  // Mixed positive + DONE/PARTIAL null -> entries + hasUnmeasuredAcquired=true
  assert.deepEqual(
    summarizeInitialReachedSources({
      mode: "structured",
      unrecordedStructured: false,
      items: [
        row("failed", "FAILED", 1, "失敗経路"),
        row("held", "HELD", 2, "見送り経路"),
        row("empty", "EMPTY", 3, "該当なし経路"),
        row("not_run", "NOT_RUN", 4, "未実行経路"),
        row("weird", "FUTURE_STATUS", 5, "未知状態経路"),
        row("partial_null", "PARTIAL", null, "一部取得未測定"),
        row("done_zero", "DONE", 0, "完了ゼロ"),
      ],
    }),
    {
      kind: "entries",
      items: [
        { sourceId: "empty", displayName: "該当なし経路", reached: 3 },
        { sourceId: "failed", displayName: "失敗経路", reached: 1 },
        { sourceId: "held", displayName: "見送り経路", reached: 2 },
        { sourceId: "not_run", displayName: "未実行経路", reached: 4 },
        { sourceId: "weird", displayName: "未知状態経路", reached: 5 },
      ],
      hasUnmeasuredAcquired: true,
    },
  );

  // Positive on FAILED + null on FAILED (no DONE/PARTIAL null) -> hasUnmeasuredAcquired=false
  assert.deepEqual(
    summarizeInitialReachedSources({
      mode: "structured",
      unrecordedStructured: false,
      items: [row("f1", "FAILED", 1), row("f2", "FAILED", null)],
    }),
    {
      kind: "entries",
      items: [{ sourceId: "f1", displayName: "f1", reached: 1 }],
      hasUnmeasuredAcquired: false,
    },
  );

  // No positive + DONE/PARTIAL null -> unmeasured
  assert.deepEqual(
    summarizeInitialReachedSources({
      mode: "structured",
      unrecordedStructured: false,
      items: [row("done_zero", "DONE", 0), row("partial_null", "PARTIAL", null)],
    }),
    { kind: "unmeasured", items: [], hasUnmeasuredAcquired: true },
  );

  // Omission cases: all 0, mixed 0 + non-acquired nulls, empty [], legacy, unrecorded, none
  assert.deepEqual(
    summarizeInitialReachedSources({
      mode: "structured",
      unrecordedStructured: false,
      items: [row("a", "DONE", 0), row("b", "PARTIAL", 0)],
    }),
    { kind: "hidden", items: [], hasUnmeasuredAcquired: false },
  );
  assert.deepEqual(
    summarizeInitialReachedSources({
      mode: "structured",
      unrecordedStructured: false,
      items: [
        row("a", "DONE", 0),
        row("b", "FAILED", null),
        row("c", "NOT_RUN", null),
        row("d", "UNRECORDED", null),
        row("e", "HELD", null),
        row("f", "PENDING", null),
      ],
    }),
    { kind: "hidden", items: [], hasUnmeasuredAcquired: false },
  );
  assert.deepEqual(
    summarizeInitialReachedSources({ mode: "structured", unrecordedStructured: false, items: [] }),
    { kind: "hidden", items: [], hasUnmeasuredAcquired: false },
  );
  assert.deepEqual(
    summarizeInitialReachedSources({
      mode: "legacy",
      unrecordedStructured: true,
      items: [row("a", "DONE", 2)],
    }),
    { kind: "hidden", items: [], hasUnmeasuredAcquired: false },
  );
  assert.deepEqual(
    summarizeInitialReachedSources({ mode: "unrecorded", unrecordedStructured: true, items: [] }),
    { kind: "hidden", items: [], hasUnmeasuredAcquired: false },
  );
  assert.deepEqual(
    summarizeInitialReachedSources({ mode: "none", unrecordedStructured: false, items: [] }),
    { kind: "hidden", items: [], hasUnmeasuredAcquired: false },
  );
});

test("formatSourceCountText covers regular units, official feeds, Durability Curve, and null counts", () => {
  assert.equal(
    formatSourceCountText({ sourceId: "arxiv", unitLabel: "論文", count: 5, datedCount: 5 }, "structured"),
    "論文 5 件",
  );
  assert.equal(
    formatSourceCountText({ sourceId: "cloud_notes", unitLabel: "更新項目", count: 3, datedCount: 3 }, "structured"),
    "更新項目 3 件（直近7日・処理済みを含む）",
  );
  assert.equal(
    formatSourceCountText({ sourceId: "cloud_notes", unitLabel: "", count: 3, datedCount: null }, "legacy"),
    "3 件",
  );
  assert.equal(
    formatSourceCountText({ sourceId: "durability", unitLabel: "モデル", count: 222, datedCount: 1 }, "structured"),
    "モデル 期間内 1 件",
  );
  assert.equal(
    formatSourceCountText({ sourceId: "durability", unitLabel: "モデル", count: 222, datedCount: 0 }, "structured"),
    "モデル 期間内 0 件",
  );
  assert.equal(
    formatSourceCountText({ sourceId: "durability", unitLabel: "モデル", count: 0, datedCount: null }, "structured"),
    "モデル 期間内 0 件",
  );
  assert.equal(
    formatSourceCountText({ sourceId: "durability", unitLabel: "モデル", count: 222, datedCount: null }, "structured"),
    "期間内件数は未記録",
  );
  assert.equal(
    formatSourceCountText({ sourceId: "durability", unitLabel: "", count: 222, datedCount: 1 }, "legacy"),
    "期間内 1 件",
  );
  assert.equal(
    formatSourceCountText({ sourceId: "durability", unitLabel: "", count: 222, datedCount: 0 }, "legacy"),
    "期間内 0 件",
  );
  assert.equal(
    formatSourceCountText({ sourceId: "durability", unitLabel: "", count: 222, datedCount: null }, "legacy"),
    "期間内件数は未記録",
  );
  assert.equal(
    formatSourceCountText({ sourceId: "web_search.en", unitLabel: "検索結果", count: null, datedCount: null }, "structured"),
    "",
  );
});

test("isOfficialSevenDayFeed and formatSourceDatedText", () => {
  for (const id of [
    "cloud_notes",
    "bulletin.gcp",
    "bulletin.workers",
    "bulletin.gateway",
    "bulletin.kubernetes",
  ]) {
    assert.equal(isOfficialSevenDayFeed(id), true, id);
  }
  assert.equal(isOfficialSevenDayFeed("arxiv"), false);
  assert.equal(isOfficialSevenDayFeed("durability"), false);

  // formatSourceDatedText distinguishes match (omitted), null (未測定), 0件, partial count, durability, and legacy
  assert.equal(
    formatSourceDatedText({ sourceId: "arxiv", unitLabel: "論文", count: 5, datedCount: 5 }, "structured"),
    "",
  );
  assert.equal(
    formatSourceDatedText({ sourceId: "hf_hub", unitLabel: "モデル", count: 6, datedCount: null }, "structured"),
    "日付確認 未測定",
  );
  assert.equal(
    formatSourceDatedText({ sourceId: "arxiv", unitLabel: "論文", count: 5, datedCount: 0 }, "structured"),
    "日付確認済み 0 件",
  );
  assert.equal(
    formatSourceDatedText({ sourceId: "arxiv", unitLabel: "論文", count: 5, datedCount: 3 }, "structured"),
    "日付確認済み 3 件",
  );
  assert.equal(
    formatSourceDatedText({ sourceId: "web_search.ja", unitLabel: "検索結果", count: 0, datedCount: null }, "structured"),
    "",
  );
  assert.equal(
    formatSourceDatedText({ sourceId: "durability", unitLabel: "モデル", count: 5, datedCount: null }, "structured"),
    "",
  );
  assert.equal(
    formatSourceDatedText({ sourceId: "hf_hub", unitLabel: "モデル", count: 6, datedCount: null }, "legacy"),
    "",
  );
});

test("formatSourceReason explains temporary failure, invalid response, partial status, and missing reason fallbacks", () => {
  const lookup = (code) => `fallback:${code}`;
  assert.equal(
    formatSourceReason({ status: "FAILED", reasonCode: "TEMPORARY_FAILURE" }, lookup),
    "取得先との通信エラーや一時的な障害により取得できませんでした。続く場合は確認してください。",
  );
  assert.equal(
    formatSourceReason({ status: "PARTIAL", reasonCode: "TEMPORARY_FAILURE" }, lookup),
    "通信エラーや一時的な障害により、一部を取得できませんでした。続く場合は確認してください。",
  );
  assert.equal(
    formatSourceReason({ status: "HELD", reasonCode: "INVALID_RESPONSE" }, lookup),
    "取得内容を確認できなかったため、今回の取り込みを見送りました。続く場合は取得処理を確認してください。",
  );
  assert.equal(
    formatSourceReason({ status: "PARTIAL", reasonCode: "INVALID_RESPONSE" }, lookup),
    "一部の取得内容を確認できなかったため、その分の取り込みを見送りました。続く場合は取得処理を確認してください。",
  );
  assert.equal(
    formatSourceReason({ status: "FAILED", reasonCode: "TIMEOUT" }, lookup),
    "fallback:TIMEOUT",
  );
  assert.equal(
    formatSourceReason({ status: "HELD", reasonCode: null }, lookup),
    "詳しい理由は記録されていません。今回は取り込みを見送りました。",
  );
  assert.equal(
    formatSourceReason({ status: "FAILED", reasonCode: null }, lookup),
    "詳しい理由は記録されていません。今回は取り込めませんでした。",
  );
  assert.equal(
    formatSourceReason({ status: "PARTIAL", reasonCode: null }, lookup),
    "一部のみ取得しました（詳しい理由は記録されていません）。",
  );
  assert.equal(formatSourceReason({ status: "DONE", reasonCode: null }, lookup), "");
  assert.equal(formatSourceReason({ status: "EMPTY", reasonCode: null }, lookup), "");
  assert.equal(formatSourceReason({ status: "NOT_RUN", reasonCode: null }, lookup), "");
});
