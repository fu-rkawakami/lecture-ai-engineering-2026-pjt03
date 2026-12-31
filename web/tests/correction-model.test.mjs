import assert from "node:assert/strict";
import test from "node:test";
import {
  EMPTY_REASON_FALLBACK,
  badRequestErrorMessage,
  blockedReasonMessage,
  canDirectEditHold,
  canRequestProposals,
  canSubmitRevisions,
  conflictErrorMessage,
  evaluateProposalDecisions,
  formatCorrectionTimeJst,
  generateUuidV4,
  hasMalformedCorrection,
  isActiveCorrectionPhase,
  isCorrectionArticle,
  parseCorrectionErrorBody,
  proposalErrorMessage,
  proposalReasonText,
  revisionDiffFields,
  revisionErrorMessage,
  shouldDiscardSelectionsOnConflict,
  shouldPollCorrection,
} from "../src/correction-model.ts";
import { draftStatus, groupOf } from "../src/review-queue.ts";

const ID_1 = "1".repeat(64);
const ID_2 = "2".repeat(64);
const SET_ID = "3".repeat(64);
const PROP_1 = "a".repeat(64);
const PROP_2 = "b".repeat(64);
const EDIT_UNTIL = "2026-12-26T06:30:00+09:00";
const APPROVAL_UNTIL = "2026-12-26T06:45:00+09:00";
const EXPIRES_AT = "2026-12-26T06:30:00+09:00";
const RETRY_AT = "2026-12-26T06:20:00+09:00";

const makeProposal = (overrides = {}) => ({
  proposal_id: PROP_1,
  field: "summary",
  position: 1,
  before: "元の文です。",
  after: "修正後の文です。",
  category: "数値・単位不一致",
  reason: "数値が一致しません。",
  fact_indices: [0],
  ...overrides,
});

const makeProposalSet = (overrides = {}) => ({
  id: SET_ID,
  base_version: 2,
  state: "READY_TO_REVIEW",
  items: [makeProposal()],
  error_code: null,
  retry_at: null,
  expires_at: EXPIRES_AT,
  ...overrides,
});

const makeLastRevision = (overrides = {}) => ({
  proposal_set_id: SET_ID,
  base_version: 2,
  revised_version: 3,
  prior_body: {
    title: "見出し",
    summary: "元の文です。",
    explanation: "元の解説。",
    focus: "着眼点",
    discussion: "問い",
  },
  decisions: [{ proposal_id: PROP_1, decision: "accept" }],
  proposals: [makeProposal()],
  instruction: "語尾を整える",
  comparison: { resolved: 1, persisting: 0, added: 0 },
  revised_at: "2026-12-26T06:10:00+09:00",
  ...overrides,
});

const makeCorrection = (overrides = {}) => ({
  phase: "IDLE",
  proposal_set: null,
  blocked_reason: null,
  retry_at: null,
  edit_until: EDIT_UNTIL,
  approval_until: APPROVAL_UNTIL,
  proposal_count: 0,
  manual_count: 0,
  ...overrides,
});

const makeArticle = (overrides = {}) => ({
  id: ID_1,
  version: 2,
  state: "HELD",
  findings: [{field: "summary"}],
  release_hold: true,
  editable: true,
  title: "見出し",
  summary: "元の文です。",
  explanation: "元の解説。",
  focus: "着眼点",
  discussion: "問い",
  facts: ["事実1です。", "事実2です。"],
  claims: [{ text: "主張1", verdict: "一致", reason: "確認済み", evidence: [0] }],
  correction: makeCorrection(),
  ...overrides,
});

test("isCorrectionArticle validates legacy omission, valid states, and OpenAPI if/then invariants", () => {
  // Legacy article without correction field
  const legacy = makeArticle();
  delete legacy.correction;
  assert.equal(isCorrectionArticle(legacy), false);

  // Valid HELD articles
  assert.equal(isCorrectionArticle(makeArticle()), true);
  assert.equal(
    isCorrectionArticle(makeArticle({ correction: makeCorrection({ proposal_set: makeProposalSet() }) })),
    true,
  );
  assert.equal(
    isCorrectionArticle(
      makeArticle({
        correction: makeCorrection({
          phase: "PROPOSING",
          blocked_reason: "IN_PROGRESS",
          proposal_set: makeProposalSet({ state: "PROPOSING", items: [] }),
        }),
      }),
    ),
    true,
  );

  // Valid RECHECK / PAUSED articles
  assert.equal(
    isCorrectionArticle(
      makeArticle({
        state: "RECHECK",
        correction: makeCorrection({ phase: "RECHECK", blocked_reason: "IN_PROGRESS", proposal_set: null }),
      }),
    ),
    true,
  );
  assert.equal(
    isCorrectionArticle(
      makeArticle({
        state: "RECHECK",
        correction: makeCorrection({
          phase: "PAUSED",
          blocked_reason: "PAUSED",
          retry_at: RETRY_AT,
          proposal_set: null,
        }),
      }),
    ),
    true,
  );

  // Valid READY article passed from correction
  assert.equal(
    isCorrectionArticle(
      makeArticle({
        id: ID_2,
        version: 1,
        state: "READY",
        release_hold: false,
        summary: "修正後の文です。",
        correction: makeCorrection({
          phase: "IDLE",
          blocked_reason: "INVALID_STATE",
          proposal_set: null,
          previous_hold_id: ID_1,
          last_revision: makeLastRevision(),
        }),
      }),
    ),
    true,
  );

  // Invalid invariants must be rejected
  const invalidCases = [
    makeArticle({ id: "NOT_HEX" }),
    makeArticle({ version: 0 }),
    makeArticle({ release_hold: false }),
    makeArticle({ correction: makeCorrection({ previous_hold_id: ID_1 }) }),
    makeArticle({ correction: makeCorrection({ proposal_count: 4 }) }),
    makeArticle({ correction: makeCorrection({ manual_count: 3, blocked_reason: null }) }),
    makeArticle({
      correction: makeCorrection({
        blocked_reason: "DRAFT_LIMIT",
        proposal_set: makeProposalSet(),
      }),
    }),
    makeArticle({
      correction: makeCorrection({
        phase: "IDLE",
        proposal_set: makeProposalSet({ state: "PROPOSING", items: [] }),
      }),
    }),
    makeArticle({
      correction: makeCorrection({
        phase: "IDLE",
        blocked_reason: "IN_PROGRESS",
      }),
    }),
    makeArticle({
      correction: makeCorrection({
        proposal_set: makeProposalSet({ state: "FAILED", items: [], error_code: null }),
      }),
    }),
    makeArticle({
      correction: makeCorrection({
        proposal_set: makeProposalSet({
          items: [makeProposal({ fact_indices: [2] })],
        }),
      }),
    }),
    makeArticle({
      correction: makeCorrection({
        proposal_set: makeProposalSet({
          items: [makeProposal({ fact_indices: [0, 0] })],
        }),
      }),
    }),
    makeArticle({
      correction: makeCorrection({
        revision_error_code: "TARGET_AMBIGUOUS",
        proposal_set: makeProposalSet(),
      }),
    }),
    makeArticle({
      state: "READY",
      release_hold: false,
      correction: makeCorrection({
        phase: "IDLE",
        blocked_reason: "INVALID_STATE",
        proposal_set: null,
      }),
    }),
    makeArticle({
      state: "READY",
      release_hold: false,
      correction: makeCorrection({
        phase: "IDLE",
        blocked_reason: "INVALID_STATE",
        proposal_set: null,
        previous_hold_id: ID_1,
        revision_error_code: "UNCHANGED",
      }),
    }),
    makeArticle({
      correction: makeCorrection({
        last_revision: makeLastRevision({
          prior_body: {
            title: "見出し",
            summary: "要約",
            explanation: "解説",
            focus: "着眼点",
            discussion: "問い",
            detail: "詳しい内容のみ欠損",
          },
        }),
      }),
    }),
  ];
  for (const [idx, invalid] of invalidCases.entries()) {
    assert.equal(isCorrectionArticle(invalid), false, `invalid case #${idx} should fail`);
    assert.equal(hasMalformedCorrection(invalid), true, `invalid case #${idx} should fail closed`);
  }
  assert.equal(hasMalformedCorrection(legacy), false);
  assert.equal(hasMalformedCorrection(makeArticle()), false);

  // last_revision decisions/proposals ID-set mismatch and duplicate proposal IDs must fail
  assert.equal(
    hasMalformedCorrection(
      makeArticle({
        correction: makeCorrection({
          last_revision: makeLastRevision({
            decisions: [{ proposal_id: PROP_2, decision: "accept" }],
          }),
        }),
      }),
    ),
    true,
  );
  assert.equal(
    hasMalformedCorrection(
      makeArticle({
        correction: makeCorrection({
          last_revision: makeLastRevision({
            proposals: [makeProposal(), makeProposal()],
          }),
        }),
      }),
    ),
    true,
  );
});

test("operation eligibility enforces split proposal_count vs manual_count limits", () => {
  const readySet = makeProposalSet();
  const base = makeArticle({ correction: makeCorrection({ proposal_set: readySet }) });
  assert.equal(canRequestProposals(base), true);
  assert.equal(canSubmitRevisions(base), true);
  assert.equal(canDirectEditHold(base), true);

  // proposal_count === 3 blocks ONLY new proposal generation
  const propExhausted = makeArticle({
    correction: makeCorrection({ proposal_count: 3, manual_count: 1, proposal_set: readySet }),
  });
  assert.equal(canRequestProposals(propExhausted), false);
  assert.equal(canSubmitRevisions(propExhausted), true);
  assert.equal(canDirectEditHold(propExhausted), true);

  // manual_count === 3 blocks everything
  const manualExhausted = makeArticle({
    correction: makeCorrection({ proposal_count: 1, manual_count: 3, blocked_reason: "RECHECK_LIMIT" }),
  });
  assert.equal(canRequestProposals(manualExhausted), false);
  assert.equal(canSubmitRevisions(manualExhausted), false);
  assert.equal(canDirectEditHold(manualExhausted), false);

  // PROPOSING / RECHECK / PAUSED lock everything
  const proposing = makeArticle({
    correction: makeCorrection({
      phase: "PROPOSING",
      blocked_reason: "IN_PROGRESS",
      proposal_set: makeProposalSet({ state: "PROPOSING", items: [] }),
    }),
  });
  assert.equal(canRequestProposals(proposing), false);
  assert.equal(canSubmitRevisions(proposing), false);
  assert.equal(canDirectEditHold(proposing), false);

  // Legacy article falls back to editable flag
  assert.equal(canDirectEditHold({ editable: true, release_hold: true }), true);
  assert.equal(canDirectEditHold({ editable: false, release_hold: true }), false);
});

test("evaluateProposalDecisions handles undecided, partial accept, all-skip no-op, and 300 code points", () => {
  const proposals = [makeProposal({ proposal_id: PROP_1 }), makeProposal({ proposal_id: PROP_2 })];

  // Unselected initially
  const init = evaluateProposalDecisions(proposals, {}, "");
  assert.equal(init.undecided, 2);
  assert.equal(init.canSubmit, false);
  assert.equal(init.noOp, false);
  assert.equal(init.decisions, null);

  // Partial accept
  const partial = evaluateProposalDecisions(proposals, { [PROP_1]: "accept", [PROP_2]: "skip" }, " ");
  assert.equal(partial.accepted, 1);
  assert.equal(partial.skipped, 1);
  assert.equal(partial.noOp, false);
  assert.equal(partial.canSubmit, true);
  assert.deepEqual(partial.decisions, [
    { proposal_id: PROP_1, decision: "accept" },
    { proposal_id: PROP_2, decision: "skip" },
  ]);

  // All skip + empty instruction = no-op
  const noOp = evaluateProposalDecisions(proposals, { [PROP_1]: "skip", [PROP_2]: "skip" }, "   ");
  assert.equal(noOp.noOp, true);
  assert.equal(noOp.canSubmit, false);

  // All skip + explicit instruction = allowed
  const withNote = evaluateProposalDecisions(
    proposals,
    { [PROP_1]: "skip", [PROP_2]: "skip" },
    "要約の第1文を簡潔にする",
  );
  assert.equal(withNote.noOp, false);
  assert.equal(withNote.canSubmit, true);

  // Surrogate pair (emoji) counts as 1 Unicode code point
  const exactly300 = "😀".repeat(300);
  const ok300 = evaluateProposalDecisions(proposals, { [PROP_1]: "skip", [PROP_2]: "skip" }, exactly300);
  assert.equal(ok300.instructionLength, 300);
  assert.equal(ok300.instructionTooLong, false);
  assert.equal(ok300.canSubmit, true);

  const over301 = evaluateProposalDecisions(proposals, { [PROP_1]: "skip", [PROP_2]: "skip" }, "😀".repeat(301));
  assert.equal(over301.instructionLength, 301);
  assert.equal(over301.instructionTooLong, true);
  assert.equal(over301.canSubmit, false);
});

test("shouldPollCorrection polls only in normal mode with active phase", () => {
  assert.equal(isActiveCorrectionPhase("IDLE"), false);
  assert.equal(isActiveCorrectionPhase("PROPOSING"), true);
  assert.equal(isActiveCorrectionPhase("RECHECK"), true);
  assert.equal(isActiveCorrectionPhase("PAUSED"), true);

  const proposing = makeArticle({
    correction: makeCorrection({
      phase: "PROPOSING",
      blocked_reason: "IN_PROGRESS",
      proposal_set: makeProposalSet({ state: "PROPOSING", items: [] }),
    }),
  });
  const idle = makeArticle();
  assert.equal(shouldPollCorrection([idle], false), false);
  assert.equal(shouldPollCorrection([proposing], false), true);
  // Manual sharedDaily mode must never auto-poll
  assert.equal(shouldPollCorrection([proposing], true), false);
});

test("draftStatus and groupOf keep temporary correction locks in held and terminal locks in history", () => {
  const heldProposal = makeArticle({
    editable: false,
    correction: makeCorrection({ proposal_count: 3, manual_count: 1, blocked_reason: null }),
  });
  assert.equal(draftStatus(heldProposal), "HELD");
  assert.equal(groupOf({ kind: "daily", key: "k1", item: heldProposal }), "held");

  const draftLimit = makeArticle({
    editable: false,
    correction: makeCorrection({ blocked_reason: "DRAFT_LIMIT" }),
  });
  assert.equal(draftStatus(draftLimit), "HELD");

  for (const reason of ["WINDOW_CLOSED", "RECHECK_LIMIT", "PERMISSION_CHANGED"]) {
    const closed = makeArticle({
      editable: false,
      correction: makeCorrection({
        blocked_reason: reason,
        manual_count: reason === "RECHECK_LIMIT" ? 3 : 0,
      }),
    });
    assert.equal(draftStatus(closed), "EDIT_CLOSED", reason);
    assert.equal(groupOf({ kind: "daily", key: reason, item: closed }), "history", reason);
  }
});

test("helpers cover empty reason fallback, UUID v4, diffs, and all error messages", () => {
  assert.equal(proposalReasonText(""), EMPTY_REASON_FALLBACK);
  assert.equal(proposalReasonText("   "), EMPTY_REASON_FALLBACK);
  assert.equal(proposalReasonText("数値が不一致"), "数値が不一致");

  const uuid = generateUuidV4();
  assert.match(uuid, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);

  const diffs = revisionDiffFields(
    { title: "見出し", summary: "旧要約", explanation: "同じ", focus: "着眼点", discussion: "問い" },
    { title: "見出し", summary: "新要約", explanation: "同じ", focus: "着眼点", discussion: "問い", related_note: "追加メモ" },
  );
  assert.deepEqual(diffs, [
    { field: "summary", label: "要約", before: "旧要約", after: "新要約" },
    { field: "related_note", label: "関連講義の視点", before: "", after: "追加メモ" },
  ]);
  const removedDiff = revisionDiffFields(
    { title: "見出し", summary: "要約", explanation: "解説", focus: "着眼点", discussion: "問い", related_note: "削除予定" },
    { title: "見出し", summary: "要約", explanation: "解説", focus: "着眼点", discussion: "問い" },
  );
  assert.deepEqual(removedDiff, [
    { field: "related_note", label: "関連講義の視点", before: "削除予定", after: "" },
  ]);

  assert.match(formatCorrectionTimeJst("2026-12-26T06:30:00+09:00"), /12\/26.*06:30/);
  assert.equal(formatCorrectionTimeJst("invalid"), "不明");

  assert.match(badRequestErrorMessage("INVALID_INSTRUCTION"), /300字/);
  assert.match(badRequestErrorMessage("INVALID_INPUT"), /形式/);
  assert.match(blockedReasonMessage("WINDOW_CLOSED"), /06:30/);
  assert.match(proposalErrorMessage("VALIDATION_FAILED"), /検査/);
  assert.match(revisionErrorMessage("TARGET_AMBIGUOUS"), /項目名・文番号/);
  assert.match(conflictErrorMessage("REVISION_MISMATCH"), /破棄/);
  assert.match(conflictErrorMessage("CHECK_REQUIRED"), /運転状態/);
  assert.equal(shouldDiscardSelectionsOnConflict("REVISION_MISMATCH"), true);
  assert.equal(shouldDiscardSelectionsOnConflict("DRAFT_LIMIT"), false);
  assert.deepEqual(parseCorrectionErrorBody({ code: "PAUSED", retry_at: RETRY_AT }), {
    code: "PAUSED",
    retry_at: RETRY_AT,
  });
  assert.deepEqual(parseCorrectionErrorBody({ code: "PAUSED", retry_at: "bad" }), {
    code: "PAUSED",
    retry_at: undefined,
  });
});

test("discussion cannot trigger proposals or authorize a mixed set, but remains editable and readable", () => {
  const question = makeProposal({ field: "discussion" });
  const mixed = makeProposalSet({items: [question, makeProposal({proposal_id: PROP_2})]});
  for (const format of [{}, {article_format: "six", detail: "詳細"}]) {
    const article = makeArticle({ ...format, findings: [{field: "discussion"}] });
    assert.equal(canRequestProposals(article), false);
    assert.equal(canRequestProposals({...article, findings: [...article.findings, {field: "focus"}]}), true);
    const revision = makeLastRevision({proposals: [question], prior_body: {...makeLastRevision().prior_body, ...format}});
    const saved = {...article, correction: makeCorrection({proposal_set: mixed, last_revision: revision})};
    assert.ok(isCorrectionArticle(saved));
    assert.equal(canSubmitRevisions(saved), false);
    assert.ok(canDirectEditHold(saved));
  }
});

test("six-field corrections require a matching complete prior body and use the new labels", () => {
  const prior = { ...makeLastRevision().prior_body, article_format: "six", detail: "詳細" };
  const current = { ...prior, detail: "修正済み", explanation: "講義", focus: "着目", discussion: "問い？" };
  const row = (before, patch = {}) => makeArticle({
    ...current, correction: makeCorrection({ last_revision: makeLastRevision({ prior_body: before }) }), ...patch,
  });
  assert.ok(isCorrectionArticle(row(prior)));
  assert.deepEqual(revisionDiffFields(prior, current).map(x => x.label),
    ["詳しい内容", "講義とのつながり", "着目ポイント", "考える問い"]);
  for (const invalid of [makeLastRevision().prior_body, { ...prior, example: "旧" }, { ...prior, focus: " " }]) {
    assert.ok(hasMalformedCorrection(row(invalid)));
  }
  assert.ok(hasMalformedCorrection(row(prior, { significance: "旧" })));
  assert.ok(hasMalformedCorrection(makeArticle({ correction: row(prior).correction })));
  for (const field of ["example", "related_note", "significance"]) {
    const proposal_set = makeProposalSet({ items: [makeProposal({ field })] });
    assert.ok(hasMalformedCorrection(row(prior, { correction: makeCorrection({ proposal_set }) })));
  }
});
