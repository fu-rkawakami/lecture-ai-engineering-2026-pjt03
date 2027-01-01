import type { StoryBody } from "./api";
import { sixFields } from "./article-format.ts";
import type { AdminCorrection, AdminProposalRequest, AdminRevisionRequest } from "./correction-model";
import type { AdminEvidenceSource } from "./insights-model";
import type { components } from "./generated/admin-api";

export type WarningReview = NonNullable<components["schemas"]["SixApproval"]["warning_reviews"]>[number];

export type Question = {
  situation: string;
  choices: string[];
  reasons: string[];
  conditions: string[];
  rationale: string;
  answer: [number, number];
};

type Repair = { field: string; reason: string };

export type Draft = Partial<StoryBody> & {
  article_format?: "six";
  auto_repair?: Repair;
  judge?: "pass" | "hold" | "unknown";
  history?: { version: number; edition?: number; action: string; seconds: number | null; human: string; fields: string[]; at: string }[];
  id: string;
  version: number;
  date: string;
  state: string;
  editable: boolean;
  returnable?: boolean;
  edition?: number;
  previous?: Partial<Record<keyof typeof articleFields, string>> & { article_format?: "six" };
  release_granted?: boolean;
  fact_replay?: boolean;
  slots?: { day: string; limit: number; approved: number; rank?: number };
  publication_closed?: boolean;
  release_hold?: boolean;
  correction?: AdminCorrection;
  manual_count?: number;
  edit_closed?: boolean;
  findings?: { field: string; position: number; category: string; reason: string }[];
  repair_comparison?: { resolved: number; persisting: number; added: number };
  approval_day?: string;
  // The morning this draft can appear. null: none under the current terms. Absent: an older server.
  publication_day?: string | null;
  approval_last?: string;
  // An approval that no longer counts, and the terms on which it can be given again.
  reapproval?: components["schemas"]["Reapproval"];
  approval_closed?: boolean;
  freshness_hours?: components["schemas"]["DeskArticle"]["freshness_hours"];
  carried?: boolean;
  reserve_suggestion?: boolean;
  expired?: boolean;
  title: string;
  summary: string;
  explanation: string;
  related?: number[];
  related_note?: string;
  focus: string;
  discussion: string;
  primary: number;
  topic?: string;
  why: string;
  strength: string;
  original_title: string;
  source?: string;
  source_kind?: keyof typeof import("./source-footer").sourceKinds;
  source_date?: string;
  url: string;
  facts: string[];
  source_version: string;
  discovery_source_ids?: string[] | null;
  evidence_sources?: AdminEvidenceSource[] | null;
  claims: {
    field?: string;
    kind: string;
    text: string;
    verdict: string;
    reason: string;
    evidence: number[];
    premise_ids: number[];
  }[];
  flags: { claim: number; code: string }[];
  warnings?: components["schemas"]["DeskArticle"]["warnings"];
  issue?: string;
  last_reason?: string;
  with_question: boolean;
  can_schedule_question?: boolean;
  question_scheduled_for?: string;
  question_missed_on?: string;
  question?: Question | null;
  question_issue?: string;
};

export type ReviewArticle = Pick<Draft,
  "article_format" | "title" | "summary" | "explanation" | "related" | "related_note" | "focus" | "discussion" | keyof StoryBody
>;

export type ReviewRecord = {
  day: string;
  title: string;
  state: string;
  reason: string;
  check_origin?: "judge" | "validation";
  premise_summary?: string;
  auto_repair?: Repair;
};

// The form itself shows what is approved, so this replaces the browser's confirmation.
export type Approval = { title: string; edition: number; verb: "承認" | "再承認"; note?: string };

export type Send = (path: string, payload: object, confirmation: string | Approval, onSaved?: () => void) => Promise<void>;

export type CorrectionSendResult =
  | { cancelled: true }
  | { ok: true; status: 200 | 202; outcome: "queued" | "unchanged"; phase?: "PROPOSING" | "RECHECK"; version?: number }
  | { ok: false; status: number; code?: string; retry_at?: string | null; retrySameKey?: boolean };

export type SendCorrection = (
  path: "release/proposals" | "release/revisions",
  payload: AdminProposalRequest | AdminRevisionRequest,
  confirmText: string,
) => Promise<CorrectionSendResult>;

const baseFields = {
  title: "見出し",
  summary: "要約",
  explanation: "解説",
  focus: "着眼点",
  discussion: "議論の問い",
};
const detailedFields = {
  ...baseFields,
  detail: "詳しい内容",
  example: "活用例（架空）",
  significance: "注目する理由と注意点",
};
export const articleFields = { ...detailedFields, related_note: "関連講義の視点" };

export function editableFields(item: Pick<Draft, "article_format" | "detail" | "related_note">) {
  if (item.article_format === "six") return sixFields;
  const fields = item.detail ? detailedFields : baseFields;
  return item.related_note === undefined ? fields : { ...fields, related_note: articleFields.related_note };
}

export const questionFields = {
  situation: "状況",
  choices: "判断の選択肢",
  reasons: "理由の選択肢",
  conditions: "各案の条件",
  answer: "正解の番号（判断・理由の順に各1行、1〜3）",
  rationale: "解説",
};

export function repairLabel(repair: Repair, fields: Record<string, string> = articleFields) {
  const field = Object.hasOwn(fields, repair.field) ? fields[repair.field] : "本文";
  const issue = new Map([
    ["NUMBER_MISMATCH", "数値・単位の不一致"],
    ["EVIDENCE_REQUIRED", "根拠不足"],
    ["CONTRADICTION", "出典との矛盾"],
    ["PREMISE_REQUIRED", "考察の前提不足"],
    ["INVALID_INFERENCE", "考察の飛躍"],
  ]).get(repair.reason) ?? "照合保留";
  return field + "の" + issue;
}
