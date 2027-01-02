import type { DecisionChoice } from "./correction-model";
import { canDirectEditHold, hasMalformedCorrection, isCorrectionArticle } from "./correction-model.ts";
import { reapprovalOf } from "./article-format.ts";
import type { Draft } from "./review-model";
import { draftStatus, type ReviewRow } from "./review-queue.ts";

// Keep operator edits only in memory (React state lifted above menu tabs).
// Never persist unpublished article text, edit reasons, or operator memos to disk.

export type EditorInputKind = "changes" | "reason" | undefined;

export type EditorDraft = {
  values: Record<string, string>;
  reason: string;
};

export type CorrectionDraft = {
  proposalSetId: string;
  decisions: Record<string, DecisionChoice>;
  instruction: string;
};

export type RowDraft = {
  article?: EditorDraft;
  question?: EditorDraft;
  decisionReason?: string;
  correction?: CorrectionDraft;
};

export type OperationsDraftStore = Record<string, RowDraft>;

export type ClearDraftScope =
  | "all"
  | "article"
  | "question"
  | "decisionReason"
  | "correction"
  | "release_hold";

export type RowUnsavedIndicator = "edit" | "memo" | undefined;

/**
 * Derive an unambiguous per-revision key for in-memory draft storage.
 * Duplicate IDs or rows with invalid ID/version return null so drafts can never
 * collide or attach to the wrong article/revision.
 */
export function operationsDraftKey(
  item: Pick<Draft, "id" | "version">,
  duplicateId = false,
): string | null {
  if (
    duplicateId ||
    typeof item?.id !== "string" ||
    item.id.length === 0 ||
    !Number.isSafeInteger(item.version)
  ) {
    return null;
  }
  return `daily:${item.id}:${item.version}`;
}

export function editorInputKind(draft: EditorDraft | undefined): EditorInputKind {
  if (!draft) return undefined;
  if (Object.keys(draft.values).length > 0) return "changes";
  if (draft.reason.trim().length > 0) return "reason";
  return undefined;
}

export function activeProposalSetIdOf(item: Draft): string {
  if (!isCorrectionArticle(item)) return "";
  const pset = item.correction.proposal_set;
  return pset?.state === "READY_TO_REVIEW" ? pset.id : "";
}

export function hasCorrectionDraft(
  rowDraft: RowDraft | undefined,
  activeProposalSetId: string,
): boolean {
  const draft = rowDraft?.correction;
  if (!draft || !activeProposalSetId || draft.proposalSetId !== activeProposalSetId) {
    return false;
  }
  return Object.keys(draft.decisions).length > 0 || draft.instruction.trim().length > 0;
}

function normalizeEditorDraft(next: EditorDraft | null | undefined): EditorDraft | undefined {
  if (!next) return undefined;
  const values: Record<string, string> = {};
  for (const [k, v] of Object.entries(next.values)) {
    if (typeof v === "string") values[k] = v;
  }
  const reason = typeof next.reason === "string" ? next.reason : "";
  if (Object.keys(values).length === 0 && reason.length === 0) return undefined;
  return { values, reason };
}

function normalizeCorrectionDraft(
  next: CorrectionDraft | null | undefined,
): CorrectionDraft | undefined {
  if (!next || typeof next.proposalSetId !== "string" || !next.proposalSetId) {
    return undefined;
  }
  const decisions: Record<string, DecisionChoice> = {};
  for (const [id, choice] of Object.entries(next.decisions)) {
    if (choice === "accept" || choice === "skip") decisions[id] = choice;
  }
  const instruction = typeof next.instruction === "string" ? next.instruction : "";
  if (Object.keys(decisions).length === 0 && instruction.length === 0) return undefined;
  return {
    proposalSetId: next.proposalSetId,
    decisions,
    instruction,
  };
}

function isEmptyRowDraft(row: RowDraft | undefined): boolean {
  if (!row) return true;
  return (
    !row.article &&
    !row.question &&
    (!row.decisionReason || row.decisionReason.length === 0) &&
    !row.correction
  );
}

function withRowDraft(
  store: OperationsDraftStore,
  key: string | null,
  updater: (current: RowDraft | undefined) => RowDraft | undefined,
): OperationsDraftStore {
  if (!key) return store;
  const current = store[key];
  const next = updater(current);
  if (isEmptyRowDraft(next)) {
    if (!(key in store)) return store;
    const copy = { ...store };
    delete copy[key];
    return copy;
  }
  return { ...store, [key]: next! };
}

export function setEditorDraft(
  store: OperationsDraftStore,
  key: string | null,
  kind: "article" | "question",
  draft: EditorDraft | null,
): OperationsDraftStore {
  const normalized = normalizeEditorDraft(draft);
  return withRowDraft(store, key, (current) => {
    const next: RowDraft = { ...current };
    if (normalized) next[kind] = normalized;
    else delete next[kind];
    return next;
  });
}

export function setDecisionReasonDraft(
  store: OperationsDraftStore,
  key: string | null,
  reason: string,
): OperationsDraftStore {
  return withRowDraft(store, key, (current) => {
    const next: RowDraft = { ...current };
    if (reason.length > 0) next.decisionReason = reason;
    else delete next.decisionReason;
    return next;
  });
}

export function setCorrectionDraft(
  store: OperationsDraftStore,
  key: string | null,
  draft: CorrectionDraft | null,
): OperationsDraftStore {
  const normalized = normalizeCorrectionDraft(draft);
  return withRowDraft(store, key, (current) => {
    const next: RowDraft = { ...current };
    if (normalized) next.correction = normalized;
    else delete next.correction;
    return next;
  });
}

export function clearRowDraft(
  store: OperationsDraftStore,
  key: string | null,
  scope: ClearDraftScope = "all",
): OperationsDraftStore {
  if (!key || !(key in store)) return store;
  if (scope === "all") {
    const copy = { ...store };
    delete copy[key];
    return copy;
  }
  return withRowDraft(store, key, (current) => {
    if (!current) return undefined;
    const next: RowDraft = { ...current };
    if (scope === "article") {
      delete next.article;
    } else if (scope === "question") {
      delete next.question;
    } else if (scope === "decisionReason") {
      delete next.decisionReason;
    } else if (scope === "correction") {
      delete next.correction;
    } else if (scope === "release_hold") {
      delete next.article;
      delete next.correction;
    }
    return next;
  });
}

/**
 * Remove drafts belonging to articles/revisions no longer present in the latest desk,
 * strip whitespace-only drafts, and drop stale AI correction drafts when a proposal set changes.
 */
export function pruneOperationsDrafts(
  store: OperationsDraftStore,
  rows: readonly ReviewRow[],
): OperationsDraftStore {
  if (Object.keys(store).length === 0) return store;
  const active = new Map<string, ReviewRow>();
  for (const row of rows) {
    const key = operationsDraftKey(row.item, row.duplicateId);
    if (key) active.set(key, row);
  }
  let changed = false;
  const nextStore: OperationsDraftStore = {};
  for (const [key, entry] of Object.entries(store)) {
    const row = active.get(key);
    if (!row) {
      changed = true;
      continue;
    }
    const nextEntry: RowDraft = {};
    if (entry.article && editorInputKind(entry.article) !== undefined) {
      nextEntry.article = entry.article;
    } else if (entry.article) {
      changed = true;
    }
    if (entry.question && editorInputKind(entry.question) !== undefined) {
      nextEntry.question = entry.question;
    } else if (entry.question) {
      changed = true;
    }
    if (entry.decisionReason && entry.decisionReason.trim().length > 0) {
      nextEntry.decisionReason = entry.decisionReason;
    } else if (entry.decisionReason !== undefined) {
      changed = true;
    }
    if (entry.correction) {
      const psetId = activeProposalSetIdOf(row.item);
      const validIds = new Set(
        isCorrectionArticle(row.item) && row.item.correction.proposal_set?.state === "READY_TO_REVIEW"
          ? row.item.correction.proposal_set.items.map((p) => p.proposal_id)
          : [],
      );
      if (psetId && entry.correction.proposalSetId === psetId) {
        const filteredDecisions: Record<string, DecisionChoice> = {};
        let decisionsChanged = false;
        for (const [id, choice] of Object.entries(entry.correction.decisions)) {
          if (validIds.has(id) && (choice === "accept" || choice === "skip")) {
            filteredDecisions[id] = choice;
          } else {
            decisionsChanged = true;
          }
        }
        const instruction = entry.correction.instruction;
        if (Object.keys(filteredDecisions).length > 0 || instruction.trim().length > 0) {
          nextEntry.correction = decisionsChanged
            ? { proposalSetId: psetId, decisions: filteredDecisions, instruction }
            : entry.correction;
          if (decisionsChanged) changed = true;
        } else {
          changed = true;
        }
      } else {
        changed = true;
      }
    }
    if (!isEmptyRowDraft(nextEntry)) {
      nextStore[key] = nextEntry;
    } else {
      changed = true;
    }
  }
  return changed ? nextStore : store;
}

export function rowEditCapabilities(item: Draft): { canEdit: boolean; canEditQuestion: boolean } {
  const again = draftStatus(item) === "REAPPROVE" ? reapprovalOf(item) : undefined;
  const unreadable = item.state === "APPROVED" && item.reapproval !== undefined && !reapprovalOf(item);
  const audit = item.state === "AUDIT";
  const malformedCorrection = hasMalformedCorrection(item);
  const canEdit = !malformedCorrection && canDirectEditHold(item) && !audit && !unreadable;
  const canEditQuestion = canEdit && Boolean(item.question) && !again;
  return { canEdit, canEditQuestion };
}

/**
 * Determine the unsaved indicator for a single row.
 * - "edit": modified article/question fields, or a closed editor still holding typed input.
 * - "memo": decision/rewrite memo or unsaved AI proposal selections/instruction.
 */
export function rowUnsavedIndicator(
  row: ReviewRow,
  rowDraft: RowDraft | undefined,
): RowUnsavedIndicator {
  if (!rowDraft) return undefined;
  const { canEdit, canEditQuestion } = rowEditCapabilities(row.item);
  const articleKind = editorInputKind(rowDraft.article);
  const questionKind = editorInputKind(rowDraft.question);
  const hasArticleEdit = canEdit ? articleKind === "changes" : Boolean(articleKind);
  const hasQuestionEdit = canEditQuestion ? questionKind === "changes" : Boolean(questionKind);
  if (hasArticleEdit || hasQuestionEdit) return "edit";

  const hasMemo = Boolean(rowDraft.decisionReason?.trim());
  const hasCorrection = hasCorrectionDraft(rowDraft, activeProposalSetIdOf(row.item));
  if (hasMemo || hasCorrection) return "memo";
  return undefined;
}

export function countUnsavedRows(
  store: OperationsDraftStore,
  rows: readonly ReviewRow[],
): number {
  let count = 0;
  for (const row of rows) {
    const key = operationsDraftKey(row.item, row.duplicateId);
    if (!key) continue;
    if (rowUnsavedIndicator(row, store[key])) count++;
  }
  return count;
}
