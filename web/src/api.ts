import { ownerHeaders } from "./owner";
import type { components, operations } from "./generated/api";

type Models = components["schemas"];
export type StoryBody = Models["StoryBody"];
export type Card = Models["Card"];
export type PageData = Models["NewsPage"];
export type Detail = Models["NewsDetail"];
export type Exercise = Extract<Detail, { kind: "exercise" }>;
export type Result = Models["Feedback"];
export type Submission = Models["Submission"];
export type Index = Models["Index"];
export type Filter = NonNullable<operations["listNews"]["parameters"]["query"]>;

export class Failure extends Error {
  constructor(
    public status: number,
    public code: string,
  ) {
    super(code);
  }
}

let preview = false;

export function setPreview(enabled: boolean) {
  preview = enabled;
}

export async function ownerPreview() {
  const response = await fetch("/api/admin/pilot/status", {
    cache: "no-store", credentials: "omit", redirect: "error",
    signal: AbortSignal.timeout(15000), headers: ownerHeaders(),
  });
  if (!response.ok) throw Error();
  const { until } = await response.json();
  return typeof until === "number" && until > 0 ? until * 1000 : 0;
}

export async function request<T>(path: string, signal: AbortSignal, body?: object): Promise<T> {
  const base = preview && (path.startsWith("/news") || path.startsWith("/practice/"))
    ? "/api/admin/pilot"
    : "/api/v1";
  const response = await fetch(base + path, {
    cache: "no-store",
    credentials: "omit",
    redirect: "error",
    signal,
    method: body ? "POST" : "GET",
    headers: { ...ownerHeaders(), ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await response.json();
  if (!response.ok) throw new Failure(response.status, data.code);
  return data;
}

export type ListCache = { papers?: PageData };

export async function list(filters: Filter, signal: AbortSignal, needed: number, cache: ListCache) {
  const params = new URLSearchParams();
  for (const [key, val] of Object.entries(filters)) {
    if (val !== undefined && val !== "") params.set(key, String(val));
  }
  const page = cache.papers
    ? { ...cache.papers, items: [...cache.papers.items] }
    : await request<PageData>("/news?" + params, signal);
  const cursors = new Set<string>();
  // Older exports do not report totals. Only those and tab-local saved lists need every row.
  while (page.next_cursor && (page.total === undefined || page.items.length < needed)) {
    const cursor = page.next_cursor;
    if (cursors.has(cursor)) throw new Failure(500, "INVALID_RESPONSE");
    cursors.add(cursor);
    params.set("cursor", cursor);
    const more = await request<PageData>("/news?" + params, signal);
    page.items.push(...more.items);
    page.next_cursor = more.next_cursor;
  }
  if (!page.next_cursor) page.total = page.items.length;
  if (!signal.aborted) cache.papers = page;
  return page;
}

export function detail(entry: string, signal: AbortSignal, via?: string) {
  return request<Detail>(
    "/news/" + encodeURIComponent(entry) + (via ? "?" + new URLSearchParams({ via }) : ""),
    signal,
  );
}

export function answer(id: string, body: Submission, signal: AbortSignal) {
  return request<Result>("/practice/" + encodeURIComponent(id) + "/answers", signal, body);
}

export function dateLabel(day: string) {
  return new Intl.DateTimeFormat("ja-JP", {
    year: "numeric",
    month: "long",
    day: "numeric",
    weekday: "short",
    timeZone: "Asia/Tokyo",
  }).format(new Date(day + "T00:00:00+09:00"));
}

export function message(error: unknown) {
  if (error instanceof Failure) {
    if (error.status === 404) return "現在この記事は閲覧できません。";
    if (error.status === 401 || error.status === 403)
      return "閲覧権限を確認できません。入口から開き直してください。";
    if (error.code === "OPERATION_EXPIRED")
      return "回答期限が過ぎました。記事を再読み込みして、もう一度お試しください。";
    if (error.status === 409) return "設問が更新されました。記事を再読み込みしてください。";
    if (error.status === 400) return "検索条件または入力した内容をご確認ください。";
  }
  return "通信できませんでした。接続を確認して再度お試しください。";
}
