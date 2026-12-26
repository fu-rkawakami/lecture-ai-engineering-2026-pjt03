import type { components } from "./generated/admin-api";

export type AdminCorrection = components["schemas"]["Correction"];
export type AdminCorrectionArticle = components["schemas"]["CorrectionArticle"];
export type AdminProposal = components["schemas"]["Proposal"];
export type AdminProposalSet = components["schemas"]["ProposalSet"];
export type AdminLastRevision = components["schemas"]["LastRevision"];
export type AdminRevisionDecision = components["schemas"]["RevisionDecision"];
export type AdminEditableField = components["schemas"]["EditableField"];
export type AdminEditableArticleBody = components["schemas"]["EditableArticleBody"];
export type AdminBlockedReason = components["schemas"]["BlockedReason"];
export type AdminProposalSetErrorCode = components["schemas"]["ProposalSetErrorCode"];
export type AdminCorrectionPhase = components["schemas"]["CorrectionPhase"];
export type AdminProposalSetState = components["schemas"]["ProposalSetState"];
export type AdminRevisionErrorCode = NonNullable<AdminCorrection["revision_error_code"]>;
export type AdminConflictError = components["schemas"]["ConflictError"];
export type AdminConflictCode = AdminConflictError["code"];
export type AdminBadRequestError = components["schemas"]["BadRequestError"];
export type AdminBadRequestCode = AdminBadRequestError["code"];
export type AdminProposalRequest = components["schemas"]["ProposalRequest"];
export type AdminRevisionRequest = components["schemas"]["RevisionRequest"];
export type AdminProposalQueuedResponse = components["schemas"]["ProposalQueuedResponse"];
export type AdminRevisionQueuedResponse = components["schemas"]["RevisionQueuedResponse"];
export type AdminRevisionUnchangedResponse = components["schemas"]["RevisionUnchangedResponse"];

export type DecisionChoice = "accept" | "skip";

export type EvaluatedDecisions = {
  total: number;
  accepted: number;
  skipped: number;
  undecided: number;
  trimmedInstruction: string;
  instructionLength: number;
  instructionTooLong: boolean;
  noOp: boolean;
  canSubmit: boolean;
  decisions: AdminRevisionDecision[] | null;
};

export type DiffRow = {
  field: AdminEditableField;
  label: string;
  before: string;
  after: string;
};

export const CORRECTION_LIMIT = 3;
export const INSTRUCTION_MAX_CODE_POINTS = 300;
export const CORRECTION_POLL_MS = 30_000;
export const EMPTY_REASON_FALLBACK = "理由を表示できません。該当箇所と出典の事実を確認してください。";

export const EDITABLE_FIELD_ORDER: readonly AdminEditableField[] = [
  "title",
  "summary",
  "explanation",
  "focus",
  "discussion",
  "detail",
  "example",
  "significance",
  "related_note",
];

export const EDITABLE_FIELD_LABELS: Record<AdminEditableField, string> = {
  title: "見出し",
  summary: "要約",
  explanation: "解説",
  focus: "着眼点",
  discussion: "議論の問い",
  detail: "詳しい内容",
  example: "活用例（架空）",
  significance: "注目する理由と注意点",
  related_note: "関連講義の視点",
};

const LOWER_HEX64 = /^[0-9a-f]{64}$/;
const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const JST_TIME = /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3]):[0-5]\d:[0-5]\d(\.\d+)?\+09:00$/;

const PHASE_MAP: Record<AdminCorrectionPhase, true> = {
  IDLE: true,
  PROPOSING: true,
  RECHECK: true,
  PAUSED: true,
};
const PROPOSAL_SET_STATE_MAP: Record<AdminProposalSetState, true> = {
  PROPOSING: true,
  READY_TO_REVIEW: true,
  FAILED: true,
  EXPIRED: true,
};
const PROPOSAL_SET_ERROR_MAP: Record<AdminProposalSetErrorCode, true> = {
  GENERATION_FAILED: true,
  VALIDATION_FAILED: true,
  BUDGET_LIMIT: true,
  WINDOW_CLOSED: true,
  DRAFT_LIMIT: true,
  STORAGE_LIMIT: true,
  PERMISSION_CHANGED: true,
  UNAVAILABLE: true,
};
const BLOCKED_REASON_MAP: Record<AdminBlockedReason, true> = {
  IN_PROGRESS: true,
  PAUSED: true,
  WINDOW_CLOSED: true,
  RECHECK_LIMIT: true,
  DRAFT_LIMIT: true,
  BUDGET_LIMIT: true,
  STORAGE_LIMIT: true,
  PERMISSION_CHANGED: true,
  INVALID_STATE: true,
};
const REVISION_ERROR_MAP: Record<AdminRevisionErrorCode, true> = {
  GENERATION_FAILED: true,
  VALIDATION_FAILED: true,
  TARGET_AMBIGUOUS: true,
  UNCHANGED: true,
  BUDGET_LIMIT: true,
  STORAGE_LIMIT: true,
  WINDOW_CLOSED: true,
  PERMISSION_CHANGED: true,
  UNAVAILABLE: true,
};
const ARTICLE_STATE_MAP: Record<AdminCorrectionArticle["state"], true> = {
  HELD: true,
  RECHECK: true,
  READY: true,
};
const EDITABLE_FIELD_SET = new Set<string>(EDITABLE_FIELD_ORDER);

function hasKey<T extends Record<string, true>>(map: T, value: unknown): value is keyof T {
  return typeof value === "string" && Object.hasOwn(map, value);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isVersion(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 1;
}

function isLimitCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 && value <= CORRECTION_LIMIT;
}

function isLowerHex64(value: unknown): value is string {
  return typeof value === "string" && LOWER_HEX64.test(value);
}

function isJstTime(value: unknown): value is string {
  return typeof value === "string" && JST_TIME.test(value) && Number.isFinite(Date.parse(value));
}

function isOptionalRetryAt(value: unknown): value is string | null {
  return value === null || isJstTime(value);
}

function isValidEditableBody(value: unknown): value is AdminEditableArticleBody {
  if (!isRecord(value)) return false;
  for (const key of ["title", "summary", "explanation", "focus", "discussion"]) {
    if (typeof value[key] !== "string") return false;
  }
  const detailFields = ["detail", "example", "significance"] as const;
  const presentCount = detailFields.filter((key) => value[key] !== undefined).length;
  if (presentCount !== 0 && presentCount !== detailFields.length) return false;
  for (const key of detailFields) {
    if (value[key] !== undefined && typeof value[key] !== "string") return false;
  }
  if (value.related_note !== undefined && typeof value.related_note !== "string") return false;
  return true;
}

function isValidProposal(value: unknown, factCount: number | null): value is AdminProposal {
  if (!isRecord(value)) return false;
  if (!isLowerHex64(value.proposal_id)) return false;
  if (typeof value.field !== "string" || !EDITABLE_FIELD_SET.has(value.field)) return false;
  if (typeof value.position !== "number" || !Number.isSafeInteger(value.position) || value.position < 1) return false;
  if (typeof value.before !== "string" || value.before.length === 0) return false;
  if (typeof value.after !== "string" || value.after.length === 0) return false;
  if (typeof value.category !== "string" || value.category.length === 0) return false;
  if (typeof value.reason !== "string") return false;
  if (!Array.isArray(value.fact_indices)) return false;
  const seen = new Set<number>();
  for (const idx of value.fact_indices) {
    if (!isCount(idx) || seen.has(idx)) return false;
    if (factCount !== null && idx >= factCount) return false;
    seen.add(idx);
  }
  return true;
}

function isValidProposalSet(value: unknown, factCount: number): value is AdminProposalSet {
  if (!isRecord(value)) return false;
  if (!isLowerHex64(value.id)) return false;
  if (!isVersion(value.base_version)) return false;
  if (!hasKey(PROPOSAL_SET_STATE_MAP, value.state)) return false;
  if (!Array.isArray(value.items) || value.items.length > 32) return false;
  if (!isOptionalRetryAt(value.retry_at)) return false;
  if (!isJstTime(value.expires_at)) return false;

  if (value.state === "READY_TO_REVIEW") {
    if (value.items.length < 1) return false;
  } else if (value.items.length !== 0) {
    return false;
  }

  if (value.state === "FAILED") {
    if (!hasKey(PROPOSAL_SET_ERROR_MAP, value.error_code)) return false;
  } else if (value.error_code !== null) {
    return false;
  }

  const seenIds = new Set<string>();
  for (const item of value.items) {
    if (!isValidProposal(item, factCount)) return false;
    if (seenIds.has(item.proposal_id)) return false;
    seenIds.add(item.proposal_id);
  }
  return true;
}

function isValidLastRevision(value: unknown): value is AdminLastRevision {
  if (!isRecord(value)) return false;
  if (!isLowerHex64(value.proposal_set_id)) return false;
  if (!isVersion(value.base_version) || !isVersion(value.revised_version)) return false;
  if (!isValidEditableBody(value.prior_body)) return false;
  if (!Array.isArray(value.decisions) || value.decisions.length < 1 || value.decisions.length > 32) return false;
  const seenDecisionIds = new Set<string>();
  for (const d of value.decisions) {
    if (!isRecord(d) || !isLowerHex64(d.proposal_id)) return false;
    if (d.decision !== "accept" && d.decision !== "skip") return false;
    if (seenDecisionIds.has(d.proposal_id)) return false;
    seenDecisionIds.add(d.proposal_id);
  }
  if (!Array.isArray(value.proposals) || value.proposals.length < 1 || value.proposals.length > 32) return false;
  const seenProposalIds = new Set<string>();
  for (const p of value.proposals) {
    if (!isValidProposal(p, null)) return false;
    if (seenProposalIds.has(p.proposal_id)) return false;
    seenProposalIds.add(p.proposal_id);
  }
  if (seenProposalIds.size !== seenDecisionIds.size) return false;
  for (const id of seenDecisionIds) {
    if (!seenProposalIds.has(id)) return false;
  }
  if (typeof value.instruction !== "string" || Array.from(value.instruction).length > INSTRUCTION_MAX_CODE_POINTS) {
    return false;
  }
  if (!isRecord(value.comparison)) return false;
  if (!isCount(value.comparison.resolved) || !isCount(value.comparison.persisting) || !isCount(value.comparison.added)) {
    return false;
  }
  if (value.revised_at !== undefined && !isJstTime(value.revised_at)) return false;
  if (value.expires_at !== undefined && !isJstTime(value.expires_at)) return false;
  return true;
}

function isValidCorrection(value: unknown, factCount: number): value is AdminCorrection {
  if (!isRecord(value)) return false;
  if (!hasKey(PHASE_MAP, value.phase)) return false;
  if (!isOptionalRetryAt(value.retry_at)) return false;
  if (!isJstTime(value.edit_until) || !isJstTime(value.approval_until)) return false;
  if (!isLimitCount(value.proposal_count) || !isLimitCount(value.manual_count)) return false;

  if (value.blocked_reason !== null && !hasKey(BLOCKED_REASON_MAP, value.blocked_reason)) return false;
  if (value.proposal_set !== null && !isValidProposalSet(value.proposal_set, factCount)) return false;
  if (value.previous_hold_id !== undefined && !isLowerHex64(value.previous_hold_id)) return false;
  if (value.last_revision !== undefined && !isValidLastRevision(value.last_revision)) return false;
  if (value.revision_error_code !== undefined && !hasKey(REVISION_ERROR_MAP, value.revision_error_code)) return false;

  const pset = value.proposal_set as AdminProposalSet | null;
  if (value.blocked_reason !== null && pset?.state === "READY_TO_REVIEW") return false;
  if (value.manual_count === CORRECTION_LIMIT && value.blocked_reason === null) return false;
  if (value.revision_error_code !== undefined && (value.phase !== "IDLE" || pset !== null)) return false;

  if (value.phase === "PROPOSING") {
    if (pset?.state !== "PROPOSING" || value.blocked_reason !== "IN_PROGRESS") return false;
  } else if (pset?.state === "PROPOSING") {
    return false;
  }
  if (value.phase === "RECHECK" && (value.blocked_reason !== "IN_PROGRESS" || pset !== null)) return false;
  if (value.phase === "PAUSED" && (value.blocked_reason !== "PAUSED" || pset !== null)) return false;
  if (value.phase === "IDLE" && (value.blocked_reason === "IN_PROGRESS" || value.blocked_reason === "PAUSED")) {
    return false;
  }
  return true;
}

/**
 * Runtime guard for OpenAPI 0.4.0 CorrectionArticle (including if/then invariants).
 * Returns false when `correction` is absent (legacy server / non-correction article) or malformed.
 */
export function isCorrectionArticle(item: unknown): item is AdminCorrectionArticle {
  if (!isRecord(item) || item.correction === undefined) return false;
  if (!isLowerHex64(item.id) || !isVersion(item.version)) return false;
  if (!hasKey(ARTICLE_STATE_MAP, item.state)) return false;
  for (const key of ["title", "summary", "explanation", "focus", "discussion"]) {
    if (typeof item[key] !== "string") return false;
  }
  for (const key of ["detail", "example", "significance", "related_note"]) {
    if (item[key] !== undefined && typeof item[key] !== "string") return false;
  }
  if (!Array.isArray(item.facts) || !item.facts.every((f) => typeof f === "string")) return false;
  if (!Array.isArray(item.claims)) return false;
  for (const claim of item.claims) {
    if (!isRecord(claim)) return false;
    if (
      typeof claim.text !== "string" ||
      typeof claim.verdict !== "string" ||
      typeof claim.reason !== "string" ||
      !Array.isArray(claim.evidence) ||
      !claim.evidence.every((idx) => isCount(idx))
    ) {
      return false;
    }
  }
  if (!isValidCorrection(item.correction, item.facts.length)) return false;
  const c = item.correction;
  if (item.state === "READY") {
    if (
      item.release_hold !== false ||
      c.previous_hold_id === undefined ||
      c.revision_error_code !== undefined ||
      c.phase !== "IDLE" ||
      c.blocked_reason !== "INVALID_STATE" ||
      c.proposal_set !== null
    ) {
      return false;
    }
  } else {
    if (item.release_hold !== true || c.previous_hold_id !== undefined) return false;
  }
  if (item.state === "RECHECK") {
    if (c.phase !== "RECHECK" && c.phase !== "PAUSED") return false;
  } else if (c.phase !== "IDLE" && c.phase !== "PROPOSING") {
    return false;
  }
  return true;
}

/** True when the server included `correction` but failed contract validation (must fail closed). */
export function hasMalformedCorrection(item: unknown): boolean {
  return isRecord(item) && item.correction !== undefined && !isCorrectionArticle(item);
}

export function isActiveCorrectionPhase(phase: AdminCorrectionPhase): boolean {
  return phase === "PROPOSING" || phase === "RECHECK" || phase === "PAUSED";
}

/** Auto-poll only in normal scheduled mode while at least one correction article is in progress or paused. */
export function shouldPollCorrection(articles: readonly unknown[] | undefined, sharedDaily: boolean): boolean {
  if (sharedDaily || !articles?.length) return false;
  return articles.some((item) => isCorrectionArticle(item) && isActiveCorrectionPhase(item.correction.phase));
}

export function canRequestProposals(article: AdminCorrectionArticle): boolean {
  const c = article.correction;
  return (
    article.state === "HELD" &&
    c.phase === "IDLE" &&
    c.blocked_reason === null &&
    c.proposal_count < CORRECTION_LIMIT &&
    c.manual_count < CORRECTION_LIMIT
  );
}

export function canSubmitRevisions(article: AdminCorrectionArticle): boolean {
  const c = article.correction;
  return (
    article.state === "HELD" &&
    c.phase === "IDLE" &&
    c.blocked_reason === null &&
    c.manual_count < CORRECTION_LIMIT &&
    c.proposal_set?.state === "READY_TO_REVIEW" &&
    c.proposal_set.items.length > 0
  );
}

/**
 * For release-hold articles with correction contract, proposal_count === 3 still allows direct edit;
 * manual_count === 3, non-IDLE phase, or any blocked_reason locks direct edit.
 */
export function canDirectEditHold(article: { editable?: boolean; release_hold?: boolean }): boolean {
  if (isCorrectionArticle(article) && article.release_hold === true) {
    const c = article.correction;
    return (
      article.state === "HELD" &&
      c.phase === "IDLE" &&
      c.blocked_reason === null &&
      c.manual_count < CORRECTION_LIMIT
    );
  }
  return article.editable === true;
}

export function evaluateProposalDecisions(
  proposals: readonly AdminProposal[],
  decisionsMap: Record<string, DecisionChoice | undefined>,
  instruction: string,
): EvaluatedDecisions {
  let accepted = 0;
  let skipped = 0;
  let undecided = 0;
  const rows: AdminRevisionDecision[] = [];

  for (const p of proposals) {
    const choice = decisionsMap[p.proposal_id];
    if (choice === "accept") {
      accepted++;
      rows.push({ proposal_id: p.proposal_id, decision: "accept" });
    } else if (choice === "skip") {
      skipped++;
      rows.push({ proposal_id: p.proposal_id, decision: "skip" });
    } else {
      undecided++;
    }
  }

  const trimmedInstruction = instruction.trim();
  const instructionLength = Array.from(trimmedInstruction).length;
  const instructionTooLong = instructionLength > INSTRUCTION_MAX_CODE_POINTS;
  const allDecided = proposals.length > 0 && undecided === 0;
  const noOp = allDecided && accepted === 0 && trimmedInstruction.length === 0;
  const canSubmit = allDecided && !noOp && !instructionTooLong;

  return {
    total: proposals.length,
    accepted,
    skipped,
    undecided,
    trimmedInstruction,
    instructionLength,
    instructionTooLong,
    noOp,
    canSubmit,
    decisions: allDecided ? rows : null,
  };
}

export function generateUuidV4(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === "function") {
    return c.randomUUID().toLowerCase();
  }
  const bytes = new Uint8Array(16);
  if (c && typeof c.getRandomValues === "function") {
    c.getRandomValues(bytes);
  } else {
    throw new Error("Secure random generator is unavailable");
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  const uuid = `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  if (!UUID_V4.test(uuid)) throw new Error("Failed to generate UUID v4");
  return uuid;
}

export function proposalReasonText(reason: string): string {
  return reason.trim() ? reason : EMPTY_REASON_FALLBACK;
}

export function safeHttpsHref(raw: string | null | undefined): string | null {
  if (!raw || !/^https:\/\/[^\s\\]+$/i.test(raw)) return null;
  try {
    const parsed = new URL(raw);
    if (parsed.protocol !== "https:" || parsed.username || parsed.password || parsed.port) return null;
    const labels = parsed.hostname.split(".");
    if (labels.length < 2 || !labels.every((s) => /^[a-z0-9-]+$/.test(s))) return null;
    if (/^(?:\d+|local|localhost|internal|lan)$/.test(labels[labels.length - 1])) return null;
    return parsed.href;
  } catch {
    return null;
  }
}

const jstFormatter = new Intl.DateTimeFormat("ja-JP", {
  timeZone: "Asia/Tokyo",
  month: "numeric",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

export function formatCorrectionTimeJst(iso: string | null | undefined): string {
  if (!iso) return "不明";
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return "不明";
  return jstFormatter.format(new Date(ms));
}

export function revisionDiffFields(
  priorBody: AdminEditableArticleBody,
  current: Partial<Record<AdminEditableField, string>>,
): DiffRow[] {
  const rows: DiffRow[] = [];
  for (const field of EDITABLE_FIELD_ORDER) {
    const before = priorBody[field];
    const after = current[field];
    if (before === undefined && after === undefined) continue;
    const beforeText = before ?? "";
    const afterText = after ?? "";
    if (beforeText === afterText) continue;
    rows.push({
      field,
      label: EDITABLE_FIELD_LABELS[field],
      before: beforeText,
      after: afterText,
    });
  }
  return rows;
}

export function blockedReasonMessage(reason: AdminBlockedReason, retryAt?: string | null): string {
  const retryText = retryAt ? `（次回目安 ${formatCorrectionTimeJst(retryAt)} JST）` : "";
  switch (reason) {
    case "IN_PROGRESS":
      return `AI処理が進行中のため、修正案の操作と直接編集をロックしています。${retryText}`;
    case "PAUSED":
      return `改稿・再照合が一時停止中です。再開時は受け付けた案を再選択する必要はありません。${retryText}`;
    case "WINDOW_CLOSED":
      return "修正受付の締切（配信日06:30 JST）を過ぎたため、提案・改稿・直接編集は受け付けません。";
    case "RECHECK_LIMIT":
      return "改稿・直接編集による再照合依頼が上限（3 / 3回）に達しました。";
    case "DRAFT_LIMIT":
      return "確認枠が上限に達しているため、現在この操作は受け付けられません。枠が空いてから再確認してください。";
    case "BUDGET_LIMIT":
      return `推論費用の枠に達しているため、一時的に実行できません。${retryText}`;
    case "STORAGE_LIMIT":
      return "保存容量の上限に達しているため、これ以上の変更を保存できません。";
    case "PERMISSION_CHANGED":
      return "出典の利用許可または条件が変更されたため、修正操作を停止しています。";
    case "INVALID_STATE":
      return "現在の原稿の状態では、AI修正案の操作は利用できません。";
  }
}

export function proposalErrorMessage(code: AdminProposalSetErrorCode | null, retryAt?: string | null): string {
  const retryText = retryAt ? `（目安 ${formatCorrectionTimeJst(retryAt)} JST）` : "";
  switch (code) {
    case "GENERATION_FAILED":
      return "AI修正案の生成に失敗しました。元稿は維持されています。";
    case "VALIDATION_FAILED":
      return "生成された修正案が検査に通らなかったため破棄しました。元稿は維持されています。";
    case "BUDGET_LIMIT":
      return `推論費用の枠に達したため修正案を生成できませんでした。${retryText}`;
    case "WINDOW_CLOSED":
      return "修正受付の締切を過ぎたため修正案を生成できませんでした。";
    case "DRAFT_LIMIT":
      return "確認枠に空きがないため修正案を生成できませんでした。";
    case "STORAGE_LIMIT":
      return "保存容量の上限により修正案を保存できませんでした。";
    case "PERMISSION_CHANGED":
      return "出典の利用許可が変更されたため修正案を保存できませんでした。";
    case "UNAVAILABLE":
    case null:
      return `一時的に利用できないため修正案を生成できませんでした。${retryText}`;
  }
}

export function revisionErrorMessage(code: AdminRevisionErrorCode): string {
  switch (code) {
    case "GENERATION_FAILED":
      return "AI改稿に失敗したため、元稿を維持しています。";
    case "VALIDATION_FAILED":
      return "改稿結果が検査に通らなかったため、元稿を維持しています。";
    case "TARGET_AMBIGUOUS":
      return "追加指示で修正対象の項目名・文番号を特定できなかったため、元稿を維持しています。";
    case "UNCHANGED":
      return "改稿で変更がなかったため、元稿を維持しています。";
    case "BUDGET_LIMIT":
      return "推論費用の枠に達したため改稿を完了できませんでした。元稿を維持しています。";
    case "STORAGE_LIMIT":
      return "保存容量の上限により改稿を保存できませんでした。元稿を維持しています。";
    case "WINDOW_CLOSED":
      return "承認締切（06:45 JST）以降の完了となったため、元稿を維持し確認待ちへ移行しませんでした。";
    case "PERMISSION_CHANGED":
      return "出典の利用許可が変更されたため、改稿結果を反映しませんでした。";
    case "UNAVAILABLE":
      return "一時的な障害により改稿を完了できませんでした。元稿を維持しています。";
  }
}

export function badRequestErrorMessage(code?: string): string {
  if (code === "INVALID_INSTRUCTION") {
    return "追加指示の形式または内容が受け付けられません（300字以内・禁止語や出典コピー不可）。内容を確認してください。";
  }
  return "入力内容または採否の形式が正しくありません。最新の状態を確認してやり直してください。";
}

export function conflictErrorMessage(code?: string, retryAt?: string | null): string {
  const retryText = retryAt ? `（次回目安 ${formatCorrectionTimeJst(retryAt)} JST）` : "";
  switch (code as AdminConflictCode | "CHECK_REQUIRED" | undefined) {
    case "REVISION_MISMATCH":
      return "原稿の版が更新されています。古い選択を破棄したため、最新状態を取得してから操作してください。";
    case "IDEMPOTENCY_CONFLICT":
      return "同じ送信キーで異なる内容が検出されました。最新状態を確認してからやり直してください。";
    case "PROPOSAL_SET_INVALID":
      return "この修正案セットはすでに無効または期限切れです。最新状態を取得してください。";
    case "PROPOSAL_LIMIT":
      return "この原稿の修正案生成が上限（3 / 3回）に達しました。";
    case "IN_PROGRESS":
      return `現在別のAI処理が進行中です。${retryText}`;
    case "PAUSED":
      return `改稿・再照合が一時停止中です。${retryText}`;
    case "WINDOW_CLOSED":
      return "修正受付の締切（配信日06:30 JST）を過ぎているため受け付けられません。";
    case "RECHECK_LIMIT":
      return "改稿・直接編集による再照合依頼が上限（3 / 3回）に達しました。";
    case "DRAFT_LIMIT":
      return "確認枠が上限に達しているため受け付けられません。枠が空いてから再確認してください。";
    case "BUDGET_LIMIT":
      return "推論費用の枠に達しているため受け付けられません。";
    case "STORAGE_LIMIT":
      return "保存容量の上限に達しているため受け付けられません。";
    case "PERMISSION_CHANGED":
      return "出典の利用許可または条件が変更されたため受け付けられません。";
    case "INVALID_STATE":
      return "現在の原稿の状態ではこの操作を受け付けられません。最新状態を取得してください。";
    case "CHECK_REQUIRED":
      return "運転状態が変化しました。最新状態を取得して確認してください。";
    default:
      return "状態が変わりました。最新の情報に更新してから操作してください。";
  }
}

export function shouldDiscardSelectionsOnConflict(code?: string): boolean {
  return code === "REVISION_MISMATCH" || code === "PROPOSAL_SET_INVALID" || code === "INVALID_STATE" || code === "CHECK_REQUIRED" || code === "IDEMPOTENCY_CONFLICT";
}

export function parseCorrectionErrorBody(raw: unknown): { code?: string; retry_at?: string | null } {
  if (!isRecord(raw)) return {};
  const code = typeof raw.code === "string" ? raw.code : undefined;
  const retry_at = isOptionalRetryAt(raw.retry_at) ? raw.retry_at : undefined;
  return { code, retry_at };
}
