import type { Draft } from "./operations";
import type { StoryBody } from "./api";

export type Question = {
  situation: string;
  choices: string[];
  reasons: string[];
  conditions: string[];
  rationale: string;
  answer: [number, number];
};

export type ReviewArticle = Pick<Draft,
  "title" | "summary" | "explanation" | "focus" | "discussion" | keyof StoryBody
>;

// Only the operator endpoint returns the full article, answer and rationale.
type FeatureDraft = {
  id: string;
  state: "READY" | "PUBLISHED" | "REJECTED" | "HIDDEN";
  date: string;
  primary: number;
  route: string;
  sources: Record<string, string>;
  article: ReviewArticle;
  q: Question;
};
export type FeatureBatch = { items: FeatureDraft[]; version: number };
export type FeatureRow = { kind: "feature"; key: string; item: FeatureDraft; batchVersion: number };
type ReviewRow = FeatureRow | { kind: "daily"; key: string; item: Draft };

const priority: Record<string, number> = {
  READY: 0, PREVIEW: 0, HELD: 1, AUDIT: 1, RECHECK: 1, REWRITE: 1, APPROVED: 2, PUBLISHED: 3,
};

export function reviewRows(drafts: Draft[], batch?: FeatureBatch | null): ReviewRow[] {
  const rows: ReviewRow[] = drafts.map(item => ({
    kind: "daily", key: `daily:${item.id}:${item.version}`, item,
  }));
  if (batch) {
    for (const item of batch.items) {
      rows.push({ kind: "feature", key: `feature:${item.id}:${batch.version}`, item, batchVersion: batch.version });
    }
  }
  // Preserve each API's order within a state. Announcement and issue dates differ.
  return rows.sort((a, b) => (priority[a.item.state] ?? 4) - (priority[b.item.state] ?? 4));
}
