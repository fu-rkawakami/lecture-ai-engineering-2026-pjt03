import type { Draft, Question, ReviewArticle } from "./review-model";

// Only the operator endpoint returns the full article, answer and rationale.
type FeatureDraft = {
  id: string;
  state: "READY" | "APPROVED" | "PUBLISHED" | "REJECTED" | "HIDDEN";
  date: string;
  primary: number;
  route: string;
  sources: Record<string, string>;
  article: ReviewArticle;
  q: Question;
};
export type FeatureBatch = { items: FeatureDraft[]; version: number };
export type FeatureRow = { kind: "feature"; key: string; item: FeatureDraft; batchVersion: number };
export type ReviewRow = FeatureRow | { kind: "daily"; key: string; item: Draft; duplicateId: boolean };

function statusOf(row: ReviewRow): string {
  return row.kind === "daily" ? draftStatus(row.item) : row.item.state;
}

function rowRank(row: ReviewRow): number {
  const status = statusOf(row);
  if (status === "READY" || status === "PREVIEW" || status === "CARRIED") return 0;
  if (status === "HELD") return 1;
  if (status === "RECHECK" || status === "REWRITE") return 2;
  if (status === "APPROVED") return 3;
  if (status === "PUBLISHED") return 4;
  return 5;
}

export function reviewRows(drafts: Draft[], batch?: FeatureBatch | null): ReviewRow[] {
  // Check the full desk before filtering or paging. Features use a different endpoint.
  const counts = new Map<string, number>();
  for (const item of drafts) {
    if (item?.id) counts.set(item.id, (counts.get(item.id) ?? 0) + 1);
  }
  const rows: ReviewRow[] = drafts.map((item, index) => {
    const duplicateId = (counts.get(item?.id) ?? 0) > 1;
    const key = !duplicateId && typeof item?.id === "string" && Number.isSafeInteger(item.version)
      ? `daily:${item.id}:${item.version}` : `invalid:${index}`;
    return { kind: "daily", key, item: item ?? {}, duplicateId };
  });
  if (batch) {
    for (const item of batch.items) {
      rows.push({ kind: "feature", key: `feature:${item.id}:${batch.version}`, item, batchVersion: batch.version });
    }
  }
  // Preserve each API's order within a state. Keep HELD before REWRITE/RECHECK and APPROVED before PUBLISHED.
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
  return item.state;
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
  if (item.state === "APPROVED") {
    if (!slots.rank) return "現在の掲載条件を満たしていません。";
    const position = slots.rank <= slots.limit ? "枠内" : "枠外";
    return `現在の順位は${slots.rank}位（${position}）です。`;
  }
  return slots.approved >= slots.limit ? "承認すると掲載枠を超え、順位で掲載が決まります。" : "";
}

export function bucketOfStatus(state: string): Exclude<Bucket, "all"> {
  if (state === "READY" || state === "PREVIEW" || state === "CARRIED") return "ready";
  if (state === "HELD" || state === "RECHECK" || state === "REWRITE") return "held";
  if (state === "APPROVED" || state === "PUBLISHED") return "published";
  return "history";
}

export function toneOfStatus(state: string): Exclude<Bucket, "all"> | "revising" | "approved" | "rejected" {
  if (state === "REJECTED") return "rejected";
  if (state === "RECHECK" || state === "REWRITE") return "revising";
  if (state === "APPROVED") return "approved";
  return bucketOfStatus(state);
}

export function groupOf(row: ReviewRow): Exclude<Bucket, "all"> {
  return bucketOfStatus(statusOf(row));
}

export function rowDate(row: ReviewRow): string {
  if (row.kind === "daily" && !row.item.approval_closed && row.item.approval_day) {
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
      const isProduct = row.kind === "feature" || Boolean(row.item.release_granted);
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
      const article = row.kind === "feature" ? row.item.article : row.item;
      const text = `${normalizeQuery(article.title ?? "")}\n${normalizeQuery(article.summary ?? "")}`;
      if (!terms.every(term => text.includes(term))) {
        return false;
      }
    }
    return true;
  });
}
