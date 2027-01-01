import type { Detail } from "./api";
import type { Draft } from "./review-model";

export const sixFields = {
  title: "見出し",
  summary: "要約",
  detail: "詳しい内容",
  explanation: "講義とのつながり",
  focus: "着目ポイント",
  discussion: "考える問い",
} as const;
export const sixKeys = Object.keys(sixFields) as (keyof typeof sixFields)[];

export function isSix(value: object): value is { article_format: "six" } {
  return "article_format" in value && value.article_format === "six";
}

export function validSixText(key: string, value: unknown): boolean {
  return typeof value === "string" && !!value.trim() &&
    Array.from(value).length <= (key === "detail" ? 300 : 2000);
}

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function legacyDetails(body: object) {
  const keys = ["detail", "example", "significance"];
  return !keys.some(key => Object.hasOwn(body, key)) || (record(body) &&
    keys.every(key => typeof body[key] === "string" && body[key].trim()));
}

export function validSixBody(body: unknown) {
  return record(body) && body.article_format === "six" && sixKeys.every(key => validSixText(key, body[key])) &&
    !("example" in body || "significance" in body || "related_note" in body) &&
    body.question == null && !("question_issue" in body) &&
    (!("with_question" in body) || body.with_question === false);
}

function lecture(n: number) {
  return Number.isInteger(n) && n >= 1 && n <= 13;
}

export function validReaderFormat(item: Detail) {
  if (!record(item)) return false;
  if (!("article_format" in item)) {
    return item.body === undefined || (record(item.body) && legacyDetails(item.body) && "detail" in item.body);
  }
  if (!isSix(item) || item.kind !== "article" || !item.article || !item.commentary ||
      !record(item.body) || "question" in item || "operation" in item || "related_note" in item) return false;
  const { article, commentary, body } = item;
  return lecture(article.primary) && !!article.entry_id && !!article.entry_version &&
    Object.keys(body).length === 1 && validSixText("detail", body.detail) &&
    validSixText("title", article.title) && validSixText("summary", article.summary) &&
    validSixText("explanation", commentary.explanation) && validSixText("focus", commentary.focus) &&
    validSixText("discussion", commentary.discussion);
}

function validVersion(version: number) {
  return Number.isSafeInteger(version) && version > 0;
}

function validDailyId(id: string) {
  return typeof id === "string" && /^[a-f0-9]{64}$/.test(id);
}

export function canHideDamagedDraft(item: Draft, duplicateId: boolean) {
  return !duplicateId && (item.state === "APPROVED" || item.state === "PUBLISHED") &&
    validDailyId(item.id) && validVersion(item.version);
}

// Validate only the projection. The server determines which sentences need review.
function validWarnings(item: Draft) {
  if (!("warnings" in item)) return true;
  const rows = item.warnings;
  if (!isSix(item) || item.state !== "READY" || !Array.isArray(rows) || !rows.length) return false;
  const text = (s: unknown) => typeof s === "string" && !!s.trim();
  const highlights = (parts: unknown, original: string) => Array.isArray(parts) &&
    parts.every(part => text(part) && original.includes(part));
  const sources = (values: unknown) => Array.isArray(values) && values.every(s =>
    s && text(s.tag) && /^S[0-9]{3,}$/.test(s.tag) &&
    Number.isSafeInteger(s.fact) && s.fact >= 0 && s.fact < item.facts.length && text(s.text) &&
    (s.highlights === undefined || highlights(s.highlights, s.text)));
  return rows.every(w => w && validDailyId(w.id) &&
    ["FACT_SHORTAGE", "PREMISE_SHORTAGE", "NUMBER_MISMATCH", "COUNT_UNIT", "BARE_NUMBER"].includes(w.code) &&
    (w.verdict === undefined || ["一致", "不足", "妥当", "前提不足"].includes(w.verdict)) &&
    (w.machine_reason === undefined || text(w.machine_reason)) &&
    ["title", "summary", "detail", "explanation", "focus"].includes(w.field) &&
    Number.isSafeInteger(w.sentence) && w.sentence >= 0 && text(w.text) && text(w.reason) &&
    highlights(w.highlights, w.text) && w.highlights.length > 0 &&
    sources(w.citations) && sources(w.references)) &&
    new Set(rows.map(w => w.id)).size === rows.length;
}

const optionalText = (v: unknown) => v == null || typeof v === "string";
const optionalNumber = (v: unknown) => v == null || typeof v === "number";
const shownText = [
  "date", "approval_day", "approval_last", "source", "source_kind", "source_date", "source_version", "url",
  "topic", "why", "strength", "related_note", "issue", "last_reason", "question_issue",
  "question_scheduled_for", "question_missed_on",
] as const;

// The list also shows the slots above the rows, outside any single draft.
export function validSlots(slots: unknown) {
  return record(slots) && typeof slots.day === "string" && typeof slots.limit === "number" &&
    typeof slots.approved === "number" && optionalNumber(slots.rank);
}

// React throws on an object child, and one such row would take down the whole list.
// Check every value the review form prints. Absent optional values stay valid.
function printable(item: Draft) {
  const q = item.question;
  return typeof item.state === "string" && shownText.every(key => optionalText(item[key])) &&
    (item.original_title === undefined || typeof item.original_title === "string") &&
    optionalNumber(item.primary) && optionalNumber(item.edition) &&
    (item.related == null || item.related.every(n => typeof n === "number")) &&
    (item.slots == null || validSlots(item.slots)) &&
    (q == null || (optionalText(q.situation) && optionalText(q.rationale) &&
      q.answer.every(n => typeof n === "number") &&
      [q.choices, q.conditions, q.reasons].every(rows => rows.every(optionalText)))) &&
    item.claims.every(c => [c.field, c.kind, c.text, c.verdict, c.reason].every(optionalText)) &&
    item.flags.every(f => optionalNumber(f.claim)) &&
    (item.history == null || item.history.every(h =>
      optionalText(h.action) && optionalText(h.human) && h.fields.every(optionalText) &&
      optionalNumber(h.version) && optionalNumber(h.edition) && optionalNumber(h.seconds))) &&
    (item.findings == null || item.findings.every(f =>
      optionalText(f.field) && optionalNumber(f.position) && optionalText(f.category) && optionalText(f.reason))) &&
    (item.repair_comparison == null || (record(item.repair_comparison) &&
      Object.values(item.repair_comparison).every(optionalNumber))) &&
    (item.auto_repair == null || (record(item.auto_repair) &&
      optionalText(item.auto_repair.field) && optionalText(item.auto_repair.reason))) &&
    (item.previous == null || Object.values(item.previous).every(optionalText)) &&
    (item.evidence_sources == null || item.evidence_sources.every(s => optionalText(s.display_name)));
}

// Validate before reading provenance or mounting the full review form.
export function validDraftRow(item: Draft) {
  const preview = item.state === "PREVIEW" || item.state === "VERIFIED";
  const q = item.question;
  if (q != null && (!Array.isArray(q.answer) || !Array.isArray(q.choices) ||
      !Array.isArray(q.conditions) || !Array.isArray(q.reasons))) return false;
  return (preview ? typeof item.id === "string" && !!item.id.trim() : validDailyId(item.id)) &&
    validVersion(item.version) &&
    typeof item.title === "string" && !!item.title.trim() && typeof item.summary === "string" &&
    typeof item.explanation === "string" && typeof item.focus === "string" &&
    (item.discussion == null || typeof item.discussion === "string") &&
    Array.isArray(item.facts) && item.facts.every(f => typeof f === "string") &&
    Array.isArray(item.claims) && item.claims.every(c => record(c) &&
      Array.isArray(c.evidence) && (c.premise_ids == null || Array.isArray(c.premise_ids))) &&
    Array.isArray(item.flags) && item.flags.every(f => record(f) && typeof f.code === "string") &&
    (item.history == null || (Array.isArray(item.history) && item.history.every(h =>
      record(h) && Array.isArray(h.fields) && typeof h.at === "string" && Number.isFinite(Date.parse(h.at))))) &&
    (item.findings == null || (Array.isArray(item.findings) && item.findings.every(record))) &&
    (item.related == null || Array.isArray(item.related)) &&
    (item.discovery_source_ids == null || Array.isArray(item.discovery_source_ids)) &&
    (item.evidence_sources == null || (Array.isArray(item.evidence_sources) &&
      item.evidence_sources.every(s => record(s) && Array.isArray(s.fact_indices)))) &&
    printable(item) && validWarnings(item) && validDraftFormat(item);
}

// A projected brief can also be a six-field draft missing its marker and detail.
// The server checks the format and discussion against the stored version.
export function validDraftFormat(item: Draft) {
  const prior = item.previous;
  if (!("article_format" in item)) {
    return legacyDetails(item) && (prior === undefined ||
      (record(prior) && !("article_format" in prior) && legacyDetails(prior)));
  }
  if (!validSixBody(item) || !lecture(item.primary) ||
      (prior !== undefined && !validSixBody(prior)) ||
      item.with_question !== false || item.can_schedule_question ||
      item.question_scheduled_for !== undefined || item.question_missed_on !== undefined ||
      item.state === "PREVIEW" || item.state === "VERIFIED") return false;
  return Array.isArray(item.claims) && (item.state !== "READY" || item.claims.length > 0) &&
    item.claims.every(c => c && (c.field === undefined ||
      (Object.hasOwn(sixFields, c.field) && c.field !== "discussion"))) &&
    Array.isArray(item.flags) && item.flags.every(f => f && Number.isInteger(f.claim) &&
      f.claim > 0 && f.claim <= item.claims.length);
}
