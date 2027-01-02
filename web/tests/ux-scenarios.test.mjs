import assert from "node:assert/strict";
import test from "node:test";
import { buildCostTableView, formatMicroUsd } from "../src/api-costs-model.ts";
import {
  badRequestErrorMessage,
  conflictErrorMessage,
  parseCorrectionErrorBody,
  shouldDiscardSelectionsOnConflict,
  shouldPollCorrection,
} from "../src/correction-model.ts";
import { extractAttentionItems } from "../src/insights-eval.ts";
import {
  currentRun,
  onRunConflict,
  parseManualRun,
  reportConflict,
  runHeaders,
  setCurrentRun,
} from "../src/manual-run.ts";
import {
  clearRowDraft,
  countUnsavedRows,
  operationsDraftKey,
  pruneOperationsDrafts,
  setCorrectionDraft,
  setDecisionReasonDraft,
  setEditorDraft,
} from "../src/operations-drafts.ts";
import {
  clearPending,
  discardOnFailure,
  operationFor,
  rememberOperation,
} from "../src/pending-answer.ts";
import { filtered, groupOf, reviewRows } from "../src/review-queue.ts";
import {
  SAVED_ARTICLES_STORAGE_KEY,
  filterSavedCards,
  loadSavedArticleIds,
  saveSavedArticleIds,
  savedCatalogSummary,
  toggleSavedArticleId,
} from "../src/saved-articles.ts";
import { parseSettingsSnapshot } from "../src/settings-snapshot.ts";

const RUN_A = "a".repeat(32);
const RUN_B = "b".repeat(32);
const ID_1 = "1".repeat(64);
const ID_2 = "2".repeat(64);
const PSET_1 = "3".repeat(64);
const PROP_1 = "4".repeat(64);

function makeStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: (key) => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => map.set(key, String(value)),
    removeItem: (key) => map.delete(key),
    size: () => map.size,
  };
}

const makeDraft = (id, overrides = {}) => ({
  id,
  version: 2,
  date: "2027-01-14",
  approval_day: "2027-01-15",
  state: "READY",
  editable: true,
  returnable: true,
  release_granted: true,
  title: `ニュース原稿 ${id.slice(0, 4)}`,
  summary: "AI評価ベンチマークの更新要約",
  explanation: "解説",
  focus: "着眼点",
  discussion: "問い",
  primary: 4,
  why: "選定理由",
  strength: "強",
  original_title: "Original",
  url: "https://example.test/news",
  facts: ["出典1"],
  source_version: "v1",
  claims: [],
  flags: [],
  with_question: false,
  ...overrides,
});

const makeHeldDraft = (id, psetId = PSET_1, version = 2) =>
  makeDraft(id, {
    version,
    state: "HELD",
    release_hold: true,
    findings: [{ field: "summary", position: 1, category: "VALUE_UNMATCHED", reason: "数値不一致" }],
    correction: {
      phase: "IDLE",
      proposal_set: {
        id: psetId,
        base_version: version,
        state: "READY_TO_REVIEW",
        items: [
          {
            proposal_id: PROP_1,
            field: "summary",
            position: 1,
            before: "元の要約",
            after: "修正要約",
            category: "VALUE_UNMATCHED",
            reason: "出典と一致させる",
            fact_indices: [0],
          },
        ],
        error_code: null,
        retry_at: null,
        expires_at: "2027-01-15T06:30:00+09:00",
      },
      blocked_reason: null,
      retry_at: null,
      edit_until: "2027-01-15T06:30:00+09:00",
      approval_until: "2027-01-15T06:45:00+09:00",
      proposal_count: 1,
      manual_count: 0,
    },
  });

test("409 conflict scenarios separate manual-run switch vs pause, correction discard vs retry, and reader answer retry vs reset", () => {
  const events = [];
  const sessionStore = makeStorage();
  Object.defineProperty(globalThis, "sessionStorage", { configurable: true, value: sessionStore });

  try {
    // 1) Manual-run pause vs switch via reportConflict + parseManualRun.
    const parsedA = parseManualRun({
      role: "operator",
      run_id: RUN_A,
      paused: false,
      shared_daily: true,
      private_features: true,
      manual_day: "2027-01-15",
      manual_now: "2027-01-15T06:00:00+09:00",
    });
    assert.deepEqual(parsedA, { id: RUN_A, paused: false });

    onRunConflict((switched) => events.push(switched));
    setCurrentRun(RUN_A);
    const headersA = runHeaders();

    // Pause conflict (CHECK_REQUIRED): notifies switched=false so same-run drafts can stay mounted behind pause notice.
    reportConflict(headersA, 409, "CHECK_REQUIRED");
    assert.deepEqual(events, [false]);
    assert.equal(currentRun(), RUN_A);

    // Run switch conflict (RUN_CHANGED): notifies switched=true; gate clears run & pending answer.
    const exercise = {
      article: { entry_id: ID_1, entry_version: "v1" },
      question: { question_version: "q1" },
      operation: { operation_id: "op-new", operation_expires_at: "2099-01-01T00:00:00Z" },
    };
    rememberOperation(exercise, { ...exercise.operation, operation_id: "op-run-a" });
    assert.equal(operationFor(exercise).operation_id, "op-run-a");

    reportConflict(headersA, 409, "RUN_CHANGED");
    assert.deepEqual(events, [false, true]);
    setCurrentRun(RUN_B);
    clearPending();
    assert.equal(operationFor(exercise).operation_id, "op-new");

    // Late 409 from old RUN_A after switching to RUN_B is ignored.
    reportConflict(headersA, 409, "RUN_CHANGED");
    assert.deepEqual(events, [false, true]);

    // 2) AI correction 409 conflicts: discard stale selections on version/set expiry, keep on temporary pause/budget.
    const held = makeHeldDraft(ID_2, PSET_1, 2);
    const heldKey = operationsDraftKey(held);
    let store = setEditorDraft({}, heldKey, "article", { values: { summary: "手動メモ" }, reason: "メモ" });
    store = setCorrectionDraft(store, heldKey, {
      proposalSetId: PSET_1,
      decisions: { [PROP_1]: "accept" },
      instruction: "語尾調整",
    });

    const tempErr = parseCorrectionErrorBody({ code: "BUDGET_LIMIT", retry_at: "2027-01-15T06:20:00+09:00" });
    assert.equal(shouldDiscardSelectionsOnConflict(tempErr.code), false);
    assert.match(conflictErrorMessage(tempErr.code, tempErr.retry_at), /推論費用の枠/);
    const pausedErr = parseCorrectionErrorBody({ code: "PAUSED", retry_at: "2027-01-15T06:20:00+09:00" });
    assert.equal(shouldDiscardSelectionsOnConflict(pausedErr.code), false);
    assert.match(conflictErrorMessage(pausedErr.code, pausedErr.retry_at), /一時停止中/);
    assert.ok(store[heldKey]?.correction);

    const staleErr = parseCorrectionErrorBody({ code: "REVISION_MISMATCH" });
    assert.equal(shouldDiscardSelectionsOnConflict(staleErr.code), true);
    assert.match(conflictErrorMessage(staleErr.code), /古い選択を破棄/);
    assert.equal(shouldDiscardSelectionsOnConflict("PROPOSAL_SET_INVALID"), true);
    store = clearRowDraft(store, heldKey, "correction");
    assert.equal(store[heldKey]?.correction, undefined);
    // Unrelated article draft on the same row is not silently wiped by correction-only conflict.
    assert.equal(store[heldKey]?.article?.values.summary, "手動メモ");

    // 3) Reader practice answer failure matrix: transient errors retry same operation_id, 409/403/404 discard it.
    for (const status of [401, 429, 503]) {
      assert.equal(discardOnFailure(status), false, String(status));
    }
    for (const status of [403, 404, 409]) {
      assert.equal(discardOnFailure(status), true, String(status));
    }
  } finally {
    onRunConflict(undefined);
    setCurrentRun(undefined);
    delete globalThis.sessionStorage;
  }
});

test("error-state consistency covers 400 validation codes, budget alerts, malformed snapshots, and degraded storage", () => {
  // Correction 400 messages distinguish invalid instruction from generic bad-request payload errors.
  assert.match(badRequestErrorMessage("INVALID_INSTRUCTION"), /追加指示の形式または内容が受け付けられません/);
  for (const code of ["INVALID_DECISIONS", "UNKNOWN_CODE", undefined]) {
    assert.match(badRequestErrorMessage(code), /入力内容または採否の形式が正しくありません/, String(code));
  }

  // Real-date budget alerts in insights stay aligned with real-date cost ceiling states.
  const baseDay = {
    day: "2027-01-15",
    state: "DONE",
    monitor: "OK",
    received: 10,
    eligible: 5,
    related: 3,
    held: 0,
    drafts: 2,
    approved: 2,
    published: 2,
    visible: 2,
    features: 0,
    edited: 0,
    questions: 1,
    approved_questions: 1,
    seconds: 60,
    cost: 120_000,
    updated_at: "2027-01-15T07:05:00+09:00",
    publication_integrity: "OK",
  };
  const refNow = Date.parse("2027-01-15T08:00:00+09:00");
  const exceeded = extractAttentionItems(baseDay, {
    referenceNowMs: refNow,
    isLatestDay: true,
    sharedDaily: false,
    budgetStatus: "EXCEEDED",
  });
  assert.ok(exceeded.some((a) => a.code === "BUDGET_EXCEEDED" && a.detail.includes("実日付の費用台帳")));
  const atLimit = extractAttentionItems(baseDay, {
    referenceNowMs: refNow,
    isLatestDay: true,
    sharedDaily: false,
    budgetStatus: "AT_LIMIT",
  });
  assert.ok(atLimit.some((a) => a.code === "BUDGET_AT_LIMIT"));
  const unknown = extractAttentionItems(baseDay, {
    referenceNowMs: refNow,
    isLatestDay: true,
    sharedDaily: false,
    budgetStatus: "UNKNOWN",
  });
  assert.ok(unknown.some((a) => a.code === "BUDGET_UNKNOWN"));
  const manualBudget = extractAttentionItems(baseDay, {
    referenceNowMs: refNow,
    isLatestDay: true,
    sharedDaily: true,
    budgetStatus: "EXCEEDED",
  });
  assert.equal(manualBudget.some((a) => a.code.startsWith("BUDGET_")), false);

  // Missing or malformed settings_snapshot never leaks stale values.
  for (const bad of [undefined, null, {}, { limit_micro_usd: -1, enabled: true }, { limit_micro_usd: "100", enabled: true }]) {
    assert.equal(parseSettingsSnapshot(bad), null);
  }

  // Reader saved-articles recovers from corrupted JSON and handles quota failures without crashing.
  const corrupted = makeStorage({ [SAVED_ARTICLES_STORAGE_KEY]: "{broken" });
  assert.deepEqual(loadSavedArticleIds(corrupted), {
    ids: [],
    available: true,
    recoveredFromCorruption: true,
  });
  const failingStorage = {
    getItem: () => null,
    setItem: () => {
      throw new Error("QuotaExceededError");
    },
    removeItem: () => {},
  };
  assert.deepEqual(saveSavedArticleIds(["entry_a"], failingStorage), {
    ids: ["entry_a"],
    persisted: false,
  });
});

test("reload and combined filter scenarios keep operator queue, unsaved edits, and reader saved list consistent", () => {
  // --- Operator scenario: filtered list + menu round-trip + reload with version bump ---
  const readyA = makeDraft(ID_1, { version: 2, title: "評価モデル発表", release_granted: true });
  const heldB = makeHeldDraft(ID_2, PSET_1, 2);
  const initialRows = reviewRows([readyA, heldB]);
  const keyA = operationsDraftKey(readyA);
  const keyB = operationsDraftKey(heldB);

  let draftStore = setEditorDraft({}, keyA, "article", { values: { summary: "Aの修正案" }, reason: "調整" });
  draftStore = setDecisionReasonDraft(draftStore, keyA, "承認前メモ");
  draftStore = setCorrectionDraft(draftStore, keyB, {
    proposalSetId: PSET_1,
    decisions: { [PROP_1]: "accept" },
    instruction: "Bの指示",
  });

  // Combined filter (bucket=ready, kind=product, date range, query) shows only readyA while heldB's draft stays tracked.
  const readyFiltered = filtered(initialRows, {
    bucket: "ready",
    kind: "product",
    from: "2027-01-15",
    to: "2027-01-15",
    query: "評価モデル",
  });
  assert.deepEqual(readyFiltered.map((r) => r.item.id), [ID_1]);
  assert.equal(countUnsavedRows(draftStore, initialRows), 2);
  const recheckingB = {
    ...heldB,
    state: "RECHECK",
    editable: false,
    correction: {
      ...heldB.correction,
      phase: "RECHECK",
      proposal_set: null,
      blocked_reason: "IN_PROGRESS",
    },
  };
  assert.equal(shouldPollCorrection([readyA, heldB], false), false);
  assert.equal(shouldPollCorrection([recheckingB], false), true);
  assert.equal(shouldPollCorrection([recheckingB], true), false);

  // Reload: readyA was approved -> version 3 APPROVED (moves to published bucket); heldB stays v2 HELD.
  const approvedA = makeDraft(ID_1, { version: 3, state: "APPROVED", publication_day: "2027-01-16" });
  const reloadedRows = reviewRows([approvedA, heldB]);
  draftStore = pruneOperationsDrafts(draftStore, reloadedRows);

  assert.equal(draftStore[keyA], undefined);
  assert.equal(draftStore[operationsDraftKey(approvedA)], undefined);
  assert.equal(groupOf(reloadedRows.find((r) => r.item.id === ID_1)), "published");
  assert.equal(draftStore[keyB]?.correction?.instruction, "Bの指示");
  assert.equal(countUnsavedRows(draftStore, reloadedRows), 1);

  // --- Reader scenario: save across pages -> reload -> combine filters -> clear filters -> prune deleted ---
  const storage = makeStorage();
  const catalog = [
    { entry_id: "story_eval_1", primary: 4, date: "2027-01-14", title: "評価ベンチマーク刷新" },
    { entry_id: "story_ops_2", primary: 7, date: "2027-01-15", title: "クラウド運用コスト設計" },
    { entry_id: "story_eval_3", primary: 4, date: "2027-01-15", title: "評価指標の落とし穴" },
  ];

  let saved = [];
  for (const id of ["story_eval_1", "story_ops_2", "story_deleted_9"]) {
    saved = toggleSavedArticleId(saved, id);
  }
  assert.equal(saveSavedArticleIds(saved, storage).persisted, true);

  // Simulated reload restores all 3 saved IDs.
  const restored = loadSavedArticleIds(storage).ids;
  assert.deepEqual(restored, ["story_eval_1", "story_ops_2", "story_deleted_9"]);

  // Combined filter (lecture 4 + date 2027-01-14) on saved tab intersects cleanly without marking story_ops_2 deleted.
  const apiFiltered = catalog.filter((c) => c.primary === 4 && c.date >= "2027-01-14" && c.date <= "2027-01-14");
  assert.deepEqual(
    filterSavedCards(apiFiltered, restored, true).map((c) => c.entry_id),
    ["story_eval_1"],
  );
  assert.deepEqual(
    savedCatalogSummary(restored, { items: apiFiltered, total: apiFiltered.length, status: "PUBLISHED" }, true),
    { complete: false, availableIds: restored, unavailableCount: 0, badgeCount: 3 },
  );

  // Clearing filters loads the complete healthy catalog: badge shows 2 available, 1 unavailable can be pruned cleanly.
  const fullSummary = savedCatalogSummary(
    restored,
    { items: catalog, total: catalog.length, status: "PUBLISHED" },
    false,
  );
  assert.deepEqual(fullSummary, {
    complete: true,
    availableIds: ["story_eval_1", "story_ops_2"],
    unavailableCount: 1,
    badgeCount: 2,
  });
  saveSavedArticleIds(fullSummary.availableIds, storage);
  assert.deepEqual(loadSavedArticleIds(storage).ids, ["story_eval_1", "story_ops_2"]);
});

test("manual-run cost scenario aligns session snapshot, JST real-date ceiling, and manual allocation rows", () => {
  const manualSession = parseManualRun({
    role: "operator",
    run_id: RUN_A,
    paused: false,
    shared_daily: true,
    private_features: true,
    manual_day: "2026-12-20",
    manual_now: "2026-12-20T06:15:00+09:00",
  });
  assert.deepEqual(manualSession, { id: RUN_A, paused: false });

  const snapshot = parseSettingsSnapshot({ limit_micro_usd: 4_000_000, enabled: true });
  assert.ok(snapshot);

  const costs = {
    day: "2027-01-15",
    incomplete: false,
    providers: {
      openai: { today: 450_000, reserved: 50_000, ceiling: 3_000_000, month: 1_450_000, month_reserved: 50_000 },
      google: { today: 150_000, reserved: 25_000, ceiling: 1_000_000, month: 350_000, month_reserved: 25_000 },
    },
    total: { today: 600_000, reserved: 75_000, ceiling: 4_000_000, month: 1_800_000, month_reserved: 75_000 },
    allocation: {
      openai: {
        daily: { spent: 150_000, reserved: 0 },
        manual: { spent: 250_000, reserved: 50_000 },
        development: { spent: 50_000, reserved: 0 },
        unallocated: { spent: 0, reserved: 0 },
        daily_available: 2_500_000,
        manual_available: 2_500_000,
        development_limit: 600_000,
        development_available: 550_000,
      },
      google: {
        daily: { spent: 50_000, reserved: 0 },
        manual: { spent: 100_000, reserved: 25_000 },
        development: { spent: 0, reserved: 0 },
        unallocated: { spent: 0, reserved: 0 },
        daily_available: 825_000,
        manual_available: 825_000,
        development_limit: 200_000,
        development_available: 200_000,
      },
    },
  };

  const view = buildCostTableView(costs, true);
  // Real-date cost ceiling matches the operator settings snapshot even when manual_day is a virtual date.
  assert.equal(view.summaryRows.find((r) => r.key === "ceiling")?.total, formatMicroUsd(snapshot.limit_micro_usd));
  assert.match(view.sharedDailyNote ?? "", /費用の集計日（2027-01-15）と日額上限はともに日本時間の実日付基準/);
  assert.equal(view.allocation?.rows.find((r) => r.key === "openaimanual")?.spent, "$0.25");
  assert.equal(view.allocation?.rows.find((r) => r.key === "openaimanual")?.reserved, "$0.05");
  assert.equal(view.allocation?.rows.find((r) => r.key === "openaimanual")?.available, "$2.50");
  assert.equal(view.allocation?.rows.find((r) => r.key === "googlemanual")?.spent, "$0.10");
  assert.equal(view.allocation?.rows.find((r) => r.key === "googlemanual")?.reserved, "$0.025");
  assert.equal(view.allocation?.rows.find((r) => r.key === "googlemanual")?.available, "$0.825");
  // Sum of allocation rows matches total today and total reserved.
  assert.equal(
    view.allocation?.rows.reduce((sum, row) => sum + row.spentMicroUsd, 0),
    costs.total.today,
  );
  assert.equal(
    view.allocation?.rows.reduce((sum, row) => sum + row.reservedMicroUsd, 0),
    costs.total.reserved,
  );
});
