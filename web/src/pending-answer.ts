import type { Exercise } from "./api";
import { currentRun } from "./manual-run.ts";

// A 401 permits authentication and a manual retry. A 403 ends the operation.
export function discardOnFailure(status: number) {
  return status === 403 || status === 404 || status === 409;
}

const marker = "pjt03.private.pending";
export function clearPending() {
  try {
    sessionStorage.removeItem(marker);
  } catch {
    /* storage may be disabled */
  }
}

export function operationFor(item: Exercise) {
  try {
    const prior = JSON.parse(sessionStorage.getItem(marker) || "null");
    if (
      prior?.entry_id === item.article.entry_id &&
      prior?.entry_version === item.article.entry_version &&
      prior?.question_version === item.question.question_version &&
      // The same article can appear in a later run under the same identifiers.
      prior?.run_id === currentRun() &&
      typeof prior.operation_id === "string" &&
      Date.parse(prior.operation_expires_at) > Date.now()
    ) {
      return { operation_id: prior.operation_id, operation_expires_at: prior.operation_expires_at };
    }
  } catch {
    /* no persisted answer is required */
  }
  clearPending();
  return item.operation;
}

export function rememberOperation(item: Exercise, operation: Exercise["operation"]) {
  const ids = {
    entry_id: item.article.entry_id,
    entry_version: item.article.entry_version,
    question_version: item.question.question_version,
    operation_id: operation.operation_id,
  };
  try {
    sessionStorage.setItem(
      marker,
      JSON.stringify({ ...ids, run_id: currentRun(), operation_expires_at: operation.operation_expires_at }),
    );
  } catch {
    /* the in-memory operation can still be reused */
  }
  return ids;
}
