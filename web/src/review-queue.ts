import type { Draft, WarningReview } from "./review-model";
import { reapprovalOf, validDraftRow } from "./article-format.ts";
import { hasMalformedCorrection } from "./correction-model.ts";

export type ReviewRow = { key: string; item: Draft; duplicateId: boolean };

// Only hiding is left for such a row, if anything.
export function damaged({ item, duplicateId }: Pick<ReviewRow, "item" | "duplicateId">): boolean {
  return duplicateId || !validDraftRow(item) ||
    ((item.state === "APPROVED" || item.state === "PUBLISHED") && hasMalformedCorrection(item));
}

function statusOf(row: ReviewRow): string {
  const status = draftStatus(row.item);
  // Nobody can approve a damaged row again, so it is not waiting for anyone.
  return status === "REAPPROVE" && damaged(row) ? "NO_CANDIDATE" : status;
}

function rowRank(row: ReviewRow): number {
  const status = statusOf(row);
  if (status === "READY" || status === "CARRIED") return 0;
  if (status === "REAPPROVE") return 1;
  if (status === "HELD") return 2;
  if (status === "RECHECK" || status === "REWRITE") return 3;
  if (status === "APPROVED" || status === "NO_CANDIDATE") return 4;
  if (status === "PUBLISHED") return 5;
  return 6;
}

export function reviewRows(drafts: Draft[]): ReviewRow[] {
  // Check the full desk before filtering or paging.
  const counts = new Map<string, number>();
  for (const item of drafts) {
    if (item?.id) counts.set(item.id, (counts.get(item.id) ?? 0) + 1);
  }
  const rows: ReviewRow[] = drafts.map((item, index) => {
    const duplicateId = (counts.get(item?.id) ?? 0) > 1;
    const key = !duplicateId && typeof item?.id === "string" && Number.isSafeInteger(item.version)
      ? `daily:${item.id}:${item.version}` : `invalid:${index}`;
    return { key, item: item ?? {}, duplicateId };
  });
  // Preserve the API's order within a state. Keep HELD before REWRITE/RECHECK and APPROVED before PUBLISHED.
  return rows.sort((a, b) => rowRank(a) - rowRank(b));
}


export type Bucket = "ready" | "held" | "published" | "history" | "all";

export type Filters = {
  bucket: Bucket;
  query: string;
  kind: "all" | "paper" | "product";
  from: string;
  to: string;
};

export function draftStatus(item: Draft): string {
  if (item.publication_closed) return "NOT_LISTED";
  if (item.expired || item.approval_closed) return "EXPIRED";
  if (item.state === "READY" && item.carried) return "CARRIED";
  if (item.state === "HELD") {
    // Waiting for a product review slot or proposal generation is temporary.
    const closed = item.release_hold
      ? item.correction
        ? item.correction.manual_count >= 3 ||
          item.correction.blocked_reason === "WINDOW_CLOSED" ||
          item.correction.blocked_reason === "RECHECK_LIMIT" ||
          item.correction.blocked_reason === "PERMISSION_CHANGED"
        : item.edit_closed || (item.manual_count ?? 0) >= 3
      : item.editable === false && !item.returnable;
    if (closed) return "EDIT_CLOSED";
  }
  if (reapprovalOf(item)) return "REAPPROVE";
  if (item.state === "APPROVED" && item.publication_day === null) return "NO_CANDIDATE";
  return item.state;
}

// Both ends are judged once, by the clocks of the same response. The last moment of
// approve_by still counts. That of valid_until does not.
export function withoutClosed(drafts: Draft[], business: number, real: number): Draft[] {
  return drafts.map(item => {
    const again = item?.reapproval;
    if (!again || !(Date.parse(again.approve_by) < business || Date.parse(again.valid_until) <= real)) return item;
    const { reapproval: _, ...rest } = item;
    return rest;
  });
}

export const unknownDay = "掲載候補日　不明";

export function publicationLabel(item: Draft): string {
  if (draftStatus(item) === "REAPPROVE") return `掲載候補日　${item.reapproval!.first_day}（予定）`;
  if (!["READY", "CARRIED", "APPROVED", "NO_CANDIDATE"].includes(draftStatus(item))) return "";
  if (item.publication_day === undefined) return unknownDay;
  return item.publication_day === null ? "掲載候補なし" : `掲載候補日　${item.publication_day}（予定）`;
}

// The server rechecks source rights, review expiry and the separate approved slot.
export function reserveLabel(item: Draft): string {
  if (draftStatus(item) !== "READY" || item.fact_replay || item.reserve_suggestion !== true ||
      !item.approval_day || !item.approval_last || item.approval_last <= item.approval_day) return "";
  return "翌日への繰越候補";
}

export function slotStatus(item: Draft): string {
  if (item.publication_closed) return "当日の掲載は見送りました。翌日には繰り越しません。";
  const slots = item.slots;
  if (!slots) return "";
  if (item.state === "APPROVED" && !reapprovalOf(item)) {
    if (!slots.rank) return "現在の掲載条件を満たしていません。";
    const position = slots.rank <= slots.limit ? "枠内" : "枠外";
    return `現在の順位は${slots.rank}位（${position}）です。`;
  }
  return slots.approved >= slots.limit ? "承認すると掲載枠を超え、順位で掲載が決まります。" : "";
}

// Count every warning as the server sent it, even when only the notation differs.
export function warningCounts(warnings: Draft["warnings"], decisions: Partial<Record<string, WarningReview["decision"]>>) {
  const open = (warnings ?? []).filter(w => !decisions[w.id]);
  const numbers = open.filter(w => ["NUMBER_MISMATCH", "COUNT_UNIT", "BARE_NUMBER"].includes(w.code)).length;
  return {
    open: open.length, numbers, evidence: open.length - numbers,
    fix: (warnings ?? []).filter(w => decisions[w.id] === "fix").length,
  };
}

// The same status as the badge on each row.
export const countStatus = (rows: ReviewRow[], status: string) =>
  rows.filter(row => statusOf(row) === status).length;

export function bucketOfStatus(state: string): Exclude<Bucket, "all"> {
  if (["READY", "CARRIED", "REAPPROVE"].includes(state)) return "ready";
  if (state === "HELD" || state === "RECHECK" || state === "REWRITE") return "held";
  if (["APPROVED", "NO_CANDIDATE", "PUBLISHED"].includes(state)) return "published";
  return "history";
}

export function toneOfStatus(state: string): Exclude<Bucket, "all"> | "revising" | "approved" | "rejected" {
  if (state === "REJECTED") return "rejected";
  if (state === "RECHECK" || state === "REWRITE") return "revising";
  if (state === "APPROVED") return "approved";
  if (state === "NO_CANDIDATE") return "history";
  return bucketOfStatus(state);
}

export function groupOf(row: ReviewRow): Exclude<Bucket, "all"> {
  return bucketOfStatus(statusOf(row));
}

export function rowDate(row: ReviewRow): string {
  if (!row.item.approval_closed && row.item.approval_day) {
    return row.item.approval_day;
  }
  return row.item.date;
}

function normalizeQuery(text: string): string {
  return typeof text === "string" ? text.normalize("NFKC").toLowerCase() : "";
}

export function filtered(rows: ReviewRow[], filters: Filters): ReviewRow[] {
  const terms = normalizeQuery(filters.query).trim().split(/\s+/).filter(Boolean);
  const from = filters.from.trim();
  const to = filters.to.trim();

  return rows.filter(row => {
    if (filters.bucket !== "all" && groupOf(row) !== filters.bucket) {
      return false;
    }
    // The daily desk sets release_granted for a NEWS row with a release.
    // Unmatched product holds are a separate log, never a reviewable paper.
    if (filters.kind !== "all") {
      const isProduct = Boolean(row.item.release_granted);
      if (filters.kind === "product" ? !isProduct : isProduct) {
        return false;
      }
    }
    if (from || to) {
      const date = rowDate(row);
      if (from && (!date || date < from)) return false;
      if (to && (!date || date > to)) return false;
    }
    if (terms.length > 0) {
      const text = `${normalizeQuery(row.item.title ?? "")}\n${normalizeQuery(row.item.summary ?? "")}`;
      if (!terms.every(term => text.includes(term))) {
        return false;
      }
    }
    return true;
  });
}
