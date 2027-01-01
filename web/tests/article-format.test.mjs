import assert from "node:assert/strict";
import test from "node:test";
import { canHideDamagedDraft, validDraftFormat, validDraftRow, validReaderFormat, validSixText, validSlots } from "../src/article-format.ts";
import { editableFields } from "../src/review-model.ts";

const body = {
  article_format: "six", title: "架空図書館の検索", summary: "試験を行った。", detail: "延長条件は別ページにある。",
  explanation: "検索結果の評価に関係する。", focus: "必要な情報が揃っているか？", discussion: "どう見せますか？",
};
const draft = {
  ...body, primary: 4, state: "READY", with_question: false,
  claims: [{ field: "focus", text: body.focus }], flags: [{ claim: 1 }],
};
const reader = {
  article_format: "six", kind: "article", record_events: false,
  article: { entry_id: "a", entry_version: "b", primary: 4, title: body.title, summary: body.summary },
  body: { detail: body.detail },
  commentary: { relation: "評価", explanation: body.explanation, focus: body.focus, discussion: body.discussion },
};

test("reader accepts six in both recording modes and preserves old briefs and exercises", () => {
  assert.ok(validReaderFormat(reader));
  assert.ok(validReaderFormat({ ...reader, record_events: true, event_token: "token" }));
  for (const change of [
    { article_format: null }, { article_format: "future" }, { kind: "pending" }, { kind: "exercise" },
    { body: {} }, { body: { detail: " " } }, { body: { ...reader.body, example: "旧" } },
    { article: { ...reader.article, primary: 0 } }, { commentary: { ...reader.commentary, focus: "" } },
    { question: null }, { related_note: "旧補足" }, { operation: {} },
  ]) assert.equal(validReaderFormat({ ...reader, ...change }), false, JSON.stringify(change));
  const old = { ...reader };
  delete old.article_format;
  assert.equal(validReaderFormat(old), false);
  delete old.body;
  assert.ok(validReaderFormat(old));
  assert.ok(validReaderFormat({ kind: "exercise", body: { detail: "詳細", example: "例", significance: "意義" } }));
});

test("six edits use exactly six ordered fields, with code point limits", () => {
  const labels = editableFields(draft);
  assert.deepEqual(Object.keys(labels), ["title", "summary", "detail", "explanation", "focus", "discussion"]);
  assert.deepEqual(Object.values(labels), ["見出し", "要約", "詳しい内容", "講義とのつながり", "着目ポイント", "考える問い"]);
  for (const field of Object.keys(labels)) {
    const limit = field === "detail" ? 300 : 2000;
    assert.ok(validSixText(field, "𠮷".repeat(limit)));
    for (const invalid of [null, undefined, "　 ", "字".repeat(limit + 1)]) {
      assert.equal(validDraftFormat({ ...draft, [field]: invalid }), false, field);
    }
  }
});

test("only an unambiguous published or approved version permits emergency withdrawal", () => {
  const row = {id: "a".repeat(64), version: 1, state: "APPROVED"};
  for (const state of ["APPROVED", "PUBLISHED"]) {
    const item = {...row, state};
    assert.ok(canHideDamagedDraft(item, false));
    assert.ok(canHideDamagedDraft({...item, version: Number.MAX_SAFE_INTEGER}, false));
    assert.equal(canHideDamagedDraft(item, true), false);
    for (const id of [null, undefined, "a", "A".repeat(64), "g".repeat(64), [item.id]]) {
      assert.equal(canHideDamagedDraft({...item, id}, false), false);
    }
    for (const version of [null, undefined, "2", true, 0, -1, 1.5, NaN, Infinity, 2 ** 53]) {
      assert.equal(canHideDamagedDraft({...item, version}, false), false);
    }
  }
  for (const state of [null, "READY", "HELD", "RECHECK", "HIDDEN", "AUDIT"]) {
    assert.equal(canHideDamagedDraft({...row, state}, false), false);
  }
});

test("retired preview states are rejected and expired evidence retains its review path", () => {
  const legacy = { ...body, version: 1, flags: [], facts: ["資料"], claims: [{kind: "fact", evidence: [0]}] };
  delete legacy.article_format;
  delete legacy.detail;
  for (const state of ["PREVIEW", "VERIFIED"]) {
    assert.equal(validDraftRow({ ...legacy, state, id: "preview-1" }), false);
  }
  const expired = { ...legacy, id: "a".repeat(64), state: "PUBLISHED",
    original_title: "審査期限終了", facts: [], discovery_source_ids: null, evidence_sources: null };
  assert.ok(validDraftRow(expired));
  assert.equal(validDraftRow({...expired, facts: undefined}), false);
  assert.equal(validDraftRow({...expired, history: [{at: "bad", fields: []}]}), false);
});

test("warning reviews need distinct IDs and usable source and highlight references", () => {
  const row = { ...draft, id: "b".repeat(64), version: 1, facts: ["資料"], flags: [],
    claims: [{ kind: "inference", field: "focus", evidence: [], premise_ids: [] }] };
  const w = { id: "c".repeat(64), code: "PREMISE_SHORTAGE", field: "focus", sentence: 7,
    text: body.focus, highlights: [body.focus], reason: "前提を確認", citations: [], references: [] };
  const source = { tag: "S001", fact: 0, text: "資料" };
  assert.ok(validDraftRow({ ...row, warnings: [w] }));
  assert.ok(validDraftRow({ ...row, warnings: [{ ...w, references: [source] }] }));
  for (const field of ["title", "summary", "detail", "explanation", "focus"]) {
    const fact = { ...w, field, code: "FACT_SHORTAGE", verdict: "不足" };
    const machine = { ...fact, id: "d".repeat(64), code: "NUMBER_MISMATCH", verdict: "一致",
      machine_reason: "単位を確認", citations: [{ ...source, highlights: ["資料"] }],
      references: [{ ...source, tag: "S002", highlights: [] }] };
    assert.ok(validDraftRow({ ...row, warnings: [fact, machine] }));
  }
  for (const highlights of [null, "資料", [1], [""], ["別の原文"]]) {
    for (const key of ["citations", "references"]) {
      const warning = { ...w, [key]: [{ ...source, highlights }] };
      assert.equal(validDraftRow({ ...row, warnings: [warning] }), false);
    }
  }
  for (const warnings of [null, [], [null], [w, w], [{ ...w, id: "" }], [{ ...w, field: "discussion" }],
    [{ ...w, code: "UNKNOWN" }], [{ ...w, verdict: "矛盾" }], [{ ...w, machine_reason: 1 }],
    [{ ...w, highlights: [""] }], [{ ...w, highlights: ["不在"] }], [{ ...w, sentence: -1 }],
    [{ ...w, citations: [{ ...source, fact: 1 }] }], [{ ...w, references: [null] }]]) {
    assert.equal(validDraftRow({ ...row, warnings }), false);
  }
  assert.equal(validDraftRow({ ...row, state: "HELD", warnings: [w] }), false);
});

test("unusable holds cannot mount review actions, even when six fields are complete", () => {
  const row = { ...draft, state: "HELD", id: "b".repeat(64), version: 1, facts: [], claims: [], flags: [] };
  const legacy = { ...row };
  delete legacy.article_format;
  delete legacy.detail;
  for (const item of [legacy, row]) {
    assert.ok(validDraftRow(item));
    for (const change of [
      {id: ""}, {id: "invalid"}, {version: 0}, {version: 1.5}, {version: undefined},
      {facts: null}, {facts: [null]}, {claims: [{}]}, {flags: [null]},
      {evidence_sources: [{}]}, {history: [{}]}, {findings: [null]}, {question: {}},
    ]) assert.equal(validDraftRow({...item, ...change}), false);
  }
});

test("a value that React cannot print marks only its own draft as damaged", () => {
  const six = { ...draft, state: "HELD", id: "b".repeat(64), version: 1, facts: [], claims: [], flags: [] };
  const legacy = { ...six };
  delete legacy.article_format;
  delete legacy.detail;
  const broken = { text: "架空" };
  const claim = { kind: "fact", text: "主張", verdict: "一致", reason: "理由", evidence: [] };
  const question = { situation: "状況", rationale: "解説", answer: [0, 1], choices: ["案"], conditions: ["条件"], reasons: ["理由"] };
  const history = { version: 1, edition: 1, action: "approve", seconds: 1, human: "unknown", fields: [], at: "2027-01-01T00:00:00+09:00" };
  const finding = { field: "title", position: 1, category: "矛盾", reason: "理由" };
  const slots = { day: "2027-01-01", limit: 5, approved: 1, rank: 1 };
  const source = { display_name: "架空", url: "https://example.test/", fact_indices: [] };
  for (const item of [legacy, six]) {
    for (const state of ["READY", "HELD", "REJECTED", "APPROVED", "PUBLISHED"]) {
      const row = { ...item, state, claims: [claim] };
      assert.ok(validDraftRow(row));
      assert.ok(validDraftRow({ ...row, original_title: "審査期限終了" }));
      for (const original_title of [broken, ["架空"], 1, true, null]) {
        assert.equal(validDraftRow({ ...row, original_title }), false, state);
      }
    }
    const shown = { primary: 4, edition: 1, related: [5], slots, claims: [claim], history: [history], findings: [finding],
      repair_comparison: { resolved: 1, persisting: 0, added: 0 }, auto_repair: { field: "title", reason: "CONTRADICTION" },
      evidence_sources: [source], flags: [{ claim: 1, code: "actor" }] };
    assert.ok(validDraftRow({ ...item, ...shown }));
    for (const key of ["state", "date", "approval_day", "approval_last", "source", "source_kind", "source_date",
      "source_version", "url", "topic", "why", "strength", "related_note", "issue", "last_reason", "question_issue",
      "question_scheduled_for", "question_missed_on", "primary", "edition", "slots", "repair_comparison", "auto_repair"]) {
      assert.equal(validDraftRow({ ...item, [key]: broken, ...(key === "slots" && { slots: { ...slots, day: broken } }),
        ...(key === "repair_comparison" && { repair_comparison: { resolved: broken } }),
        ...(key === "auto_repair" && { auto_repair: { field: broken } }) }), false, key);
    }
    for (const [list, entry, keys] of [
      ["claims", claim, ["field", "kind", "text", "verdict", "reason"]], ["history", history, ["version", "edition", "action", "human", "seconds"]],
      ["findings", finding, ["field", "position", "category", "reason"]], ["evidence_sources", source, ["display_name"]],
      ["flags", { claim: 1, code: "actor" }, ["claim", "code"]],
    ]) for (const key of keys) {
      assert.equal(validDraftRow({ ...item, ...shown, [list]: [{ ...entry, [key]: broken }] }), false, list + "." + key);
    }
    assert.equal(validDraftRow({ ...item, related: [broken] }), false);
  }
  assert.ok(validDraftRow({ ...legacy, question, previous: { title: "旧" } }));
  assert.equal(validDraftRow({ ...legacy, previous: { title: broken } }), false);
  for (const [key, value] of Object.entries(question)) {
    assert.equal(validDraftRow({ ...legacy, question: { ...question, [key]: Array.isArray(value) ? [broken] : broken } }), false, key);
  }
  assert.ok(validSlots(slots));
  for (const value of [null, "5", [], { ...slots, day: broken }, { ...slots, limit: broken }, { ...slots, approved: null }]) {
    assert.equal(validSlots(value), false);
  }
});

test("desk rejects mixed formats and broken references, allows a hold without a proof", () => {
  assert.ok(validDraftFormat({ ...draft, previous: body, question: null }));
  assert.ok(validDraftFormat({ ...draft, state: "HELD", flags: [], claims: [] }));
  for (const change of [
    { article_format: "future" }, { article_format: null }, { example: "例" }, { significance: "旧" },
    { related_note: "別の視点" }, { previous: { ...body, detail: "" } }, { previous: { title: "旧" } },
    { previous: { ...body, question: {} } }, { previous: { ...body, with_question: true } },
    { question: {} }, { with_question: true }, { question_issue: "NO_TOPIC" }, { can_schedule_question: true },
    { flags: [{ claim: 0 }] }, { flags: [{ claim: 2 }] }, { claims: [{ field: "discussion" }] },
    { flags: [], claims: [] }, { primary: 14 },
  ]) assert.equal(validDraftFormat({ ...draft, ...change }), false, JSON.stringify(change));
  const old = { ...draft };
  delete old.article_format;
  assert.equal(validDraftFormat(old), false);
  delete old.detail;
  assert.ok(validDraftFormat(old));
  assert.equal(validDraftFormat({ ...old, previous: body }), false);
  assert.equal(validDraftFormat({ ...old, detail: "詳細", example: null, significance: null }), false);
  assert.ok(validDraftFormat({ ...old, detail: "詳細", significance: "意義", example: "例", related_note: "補足" }));
});
