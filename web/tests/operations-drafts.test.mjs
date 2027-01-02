import assert from "node:assert/strict";
import test from "node:test";
import {
  activeProposalSetIdOf,
  clearRowDraft,
  countUnsavedRows,
  editorInputKind,
  hasCorrectionDraft,
  operationsDraftKey,
  pruneOperationsDrafts,
  rowUnsavedIndicator,
  setCorrectionDraft,
  setDecisionReasonDraft,
  setEditorDraft,
} from "../src/operations-drafts.ts";
import { reviewRows } from "../src/review-queue.ts";

const ID_A = "a".repeat(64);
const ID_B = "b".repeat(64);
const PSET_1 = "1".repeat(64);
const PSET_2 = "2".repeat(64);
const PROP_1 = "c".repeat(64);
const PROP_2 = "d".repeat(64);

const makeDraft = (id, overrides = {}) => ({
  id,
  version: 3,
  date: "2027-02-09",
  state: "READY",
  editable: true,
  returnable: true,
  title: `記事 ${id.slice(0, 4)}`,
  summary: "元の要約",
  explanation: "元の解説",
  focus: "元の着眼点",
  discussion: "元の問い",
  primary: 4,
  why: "選定理由",
  strength: "強",
  original_title: "Original",
  url: "https://example.test/article",
  facts: ["出典1"],
  source_version: "v1",
  claims: [],
  flags: [],
  with_question: false,
  question: {
    situation: "元の状況",
    choices: ["案1", "案2", "案3"],
    reasons: ["理由1", "理由2", "理由3"],
    conditions: ["条件1", "条件2", "条件3"],
    rationale: "元の解答解説",
    answer: [0, 1],
  },
  ...overrides,
});

const makeHeldWithProposals = (id, psetId = PSET_1, version = 2) =>
  makeDraft(id, {
    version,
    state: "HELD",
    release_hold: true,
    editable: true,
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
            after: "修正後の要約",
            category: "VALUE_UNMATCHED",
            reason: "出典に合わせる",
            fact_indices: [0],
          },
          {
            proposal_id: PROP_2,
            field: "explanation",
            position: 1,
            before: "元の解説",
            after: "修正後の解説",
            category: "UNIT_DIFFERENCE",
            reason: "単位を合わせる",
            fact_indices: [0],
          },
        ],
        error_code: null,
        retry_at: null,
        expires_at: "2027-02-09T06:30:00+09:00",
      },
      blocked_reason: null,
      retry_at: null,
      edit_until: "2027-02-09T06:30:00+09:00",
      approval_until: "2027-02-09T06:45:00+09:00",
      proposal_count: 1,
      manual_count: 0,
    },
  });

test("operations drafts survive menu round-trips for article edits, question edits, memos, and AI proposals without touching browser storage", () => {
  const storageTouched = [];
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: (k) => storageTouched.push(["get", k]),
      setItem: (k, v) => storageTouched.push(["set", k, v]),
      removeItem: (k) => storageTouched.push(["remove", k]),
    },
  });

  try {
    const draftA = makeDraft(ID_A, { version: 3 });
    const draftB = makeHeldWithProposals(ID_B, PSET_1, 2);
    const rows = reviewRows([draftA, draftB]);
    const keyA = operationsDraftKey(draftA);
    const keyB = operationsDraftKey(draftB);
    assert.equal(keyA, `daily:${ID_A}:3`);
    assert.equal(keyB, `daily:${ID_B}:2`);

    let store = {};
    // Operator edits article + question + rewrite memo on A, and AI proposal choices on B.
    store = setEditorDraft(store, keyA, "article", {
      values: { summary: "編集途中の要約" },
      reason: "表現を整理",
    });
    store = setEditorDraft(store, keyA, "question", {
      values: { situation: "編集途中の設問状況" },
      reason: "設問も調整",
    });
    store = setDecisionReasonDraft(store, keyA, "差し戻し用の確認メモ");
    store = setCorrectionDraft(store, keyB, {
      proposalSetId: PSET_1,
      decisions: { [PROP_1]: "accept" },
      instruction: "語尾を整える",
    });

    // Simulate switching away from 原稿 -> 運転実績 -> AI評価 -> 設定 -> 原稿 (remount reads same lifted store).
    const afterReturn = pruneOperationsDrafts(store, rows);
    assert.equal(afterReturn, store);
    assert.deepEqual(afterReturn[keyA]?.article, {
      values: { summary: "編集途中の要約" },
      reason: "表現を整理",
    });
    assert.deepEqual(afterReturn[keyA]?.question, {
      values: { situation: "編集途中の設問状況" },
      reason: "設問も調整",
    });
    assert.equal(afterReturn[keyA]?.decisionReason, "差し戻し用の確認メモ");
    assert.deepEqual(afterReturn[keyB]?.correction, {
      proposalSetId: PSET_1,
      decisions: { [PROP_1]: "accept" },
      instruction: "語尾を整える",
    });

    const rowA = rows.find((r) => r.item.id === ID_A);
    const rowB = rows.find((r) => r.item.id === ID_B);
    assert.equal(rowUnsavedIndicator(rowA, afterReturn[keyA]), "edit");
    assert.equal(rowUnsavedIndicator(rowB, afterReturn[keyB]), "memo");
    assert.equal(countUnsavedRows(afterReturn, rows), 2);
    assert.equal(hasCorrectionDraft(afterReturn[keyB], activeProposalSetIdOf(draftB)), true);
    assert.deepEqual(storageTouched, []);
  } finally {
    delete globalThis.localStorage;
  }
});

test("saving or explicitly discarding clears only the targeted unsaved edits cleanly", () => {
  const draftA = makeDraft(ID_A, { version: 3 });
  const draftB = makeHeldWithProposals(ID_B, PSET_1, 2);
  const rows = reviewRows([draftA, draftB]);
  const keyA = operationsDraftKey(draftA);
  const keyB = operationsDraftKey(draftB);

  let store = {};
  store = setEditorDraft(store, keyA, "article", { values: { title: "新見出し" }, reason: "理由" });
  store = setEditorDraft(store, keyA, "question", { values: { rationale: "新解説" }, reason: "理由" });
  store = setDecisionReasonDraft(store, keyA, "判断メモ");
  store = setEditorDraft(store, keyB, "article", { values: { summary: "直接修正" }, reason: "数値修正" });
  store = setCorrectionDraft(store, keyB, {
    proposalSetId: PSET_1,
    decisions: { [PROP_1]: "accept", [PROP_2]: "skip" },
    instruction: "追加指示",
  });

  // Saving article edit on A clears only A's article edit; question edit & memo remain until saved/discarded.
  store = clearRowDraft(store, keyA, "article");
  assert.equal(store[keyA]?.article, undefined);
  assert.equal(store[keyA]?.question?.values.rationale, "新解説");
  assert.equal(store[keyA]?.decisionReason, "判断メモ");

  // Explicitly discarding question edit and memo removes keyA completely.
  store = setEditorDraft(store, keyA, "question", null);
  store = setDecisionReasonDraft(store, keyA, "");
  assert.equal(keyA in store, false);

  // Saving a release_hold direct edit clears BOTH article edit AND invalidated AI proposals on B.
  store = clearRowDraft(store, keyB, "release_hold");
  assert.equal(keyB in store, false);
  assert.equal(countUnsavedRows(store, rows), 0);
});

test("switching articles and loading a newer version or new proposal set never leaks stale edits", () => {
  const draftAv3 = makeDraft(ID_A, { version: 3 });
  const draftBv2 = makeHeldWithProposals(ID_B, PSET_1, 2);
  const keyAv3 = operationsDraftKey(draftAv3);
  const keyBv2 = operationsDraftKey(draftBv2);

  let store = {};
  store = setEditorDraft(store, keyAv3, "article", { values: { summary: "A v3の編集" }, reason: "A理由" });
  store = setDecisionReasonDraft(store, keyAv3, "Aの差し戻しメモ");
  store = setEditorDraft(store, keyBv2, "article", { values: { summary: "B v2の編集" }, reason: "B理由" });
  store = setCorrectionDraft(store, keyBv2, {
    proposalSetId: PSET_1,
    decisions: { [PROP_1]: "accept" },
    instruction: "Bの追加指示",
  });

  // Article A reloads as version 4; Article B stays at version 2 but gets a new proposal_set (PSET_2).
  const draftAv4 = makeDraft(ID_A, { version: 4, summary: "サーバー最新要約" });
  const draftBv2NewPset = makeHeldWithProposals(ID_B, PSET_2, 2);
  const nextRows = reviewRows([draftAv4, draftBv2NewPset]);
  const keyAv4 = operationsDraftKey(draftAv4);

  const pruned = pruneOperationsDrafts(store, nextRows);
  // A v3 is purged and never leaks onto A v4.
  assert.equal(pruned[keyAv3], undefined);
  assert.equal(pruned[keyAv4], undefined);
  // B v2 keeps its article edit (same revision) while dropping stale PSET_1 selections.
  assert.deepEqual(pruned[keyBv2]?.article, { values: { summary: "B v2の編集" }, reason: "B理由" });
  assert.equal(pruned[keyBv2]?.correction, undefined);
  assert.equal(hasCorrectionDraft(pruned[keyBv2], PSET_2), false);
  assert.equal(countUnsavedRows(pruned, nextRows), 1);

  // Duplicate IDs or malformed rows never receive a draft key.
  assert.equal(operationsDraftKey(draftAv4, true), null);
  assert.equal(operationsDraftKey({ id: "", version: 1 }), null);
  assert.equal(operationsDraftKey({ id: ID_A, version: Number.NaN }), null);
});

test("reason-only editor input respects open vs closed status and prunes whitespace-only text", () => {
  const openDraft = makeDraft(ID_A, { version: 3, editable: true });
  const closedDraft = makeDraft(ID_A, { version: 3, editable: false });
  const openRow = reviewRows([openDraft])[0];
  const closedRow = reviewRows([closedDraft])[0];
  const key = operationsDraftKey(openDraft);

  // Only reason typed while editor is still open: preserved in store, not flagged as "edit" ("未保存").
  let store = setEditorDraft({}, key, "article", { values: {}, reason: "先に書いた理由" });
  assert.equal(editorInputKind(store[key]?.article), "reason");
  assert.equal(rowUnsavedIndicator(openRow, store[key]), undefined);

  // Same revision reloads with editable=false: preserved so user can inspect and explicitly discard.
  const keptOnClose = pruneOperationsDrafts(store, [closedRow]);
  assert.equal(keptOnClose[key]?.article?.reason, "先に書いた理由");
  assert.equal(rowUnsavedIndicator(closedRow, keptOnClose[key]), "edit");

  // Whitespace-only reason or memo is pruned on reload and never triggers unsaved indicators.
  let wsStore = setEditorDraft({}, key, "article", { values: {}, reason: " \n　" });
  wsStore = setDecisionReasonDraft(wsStore, key, "  \t ");
  assert.equal(editorInputKind(wsStore[key]?.article), undefined);
  assert.equal(rowUnsavedIndicator(closedRow, wsStore[key]), undefined);
  assert.deepEqual(pruneOperationsDrafts(wsStore, [closedRow]), {});
});
