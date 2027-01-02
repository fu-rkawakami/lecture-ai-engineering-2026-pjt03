// Browser-local "read later" persistence storing ONLY public article entry IDs.
// Never store user identifiers, auth tokens, memos, or private data here.

export const SAVED_ARTICLES_STORAGE_KEY = "pjt03.saved_articles.v1";
export const MAX_SAVED_ARTICLES = 500;
const VALID_ENTRY_ID = /^[a-zA-Z0-9_-]{1,128}$/;

export type StorageLike = Pick<Storage, "getItem" | "setItem" | "removeItem">;

export type SavedLoadResult = {
  ids: string[];
  available: boolean;
  recoveredFromCorruption: boolean;
};

export type SavedWriteResult = {
  ids: string[];
  persisted: boolean;
};

export type SavedCatalogLike = {
  items: readonly { entry_id: string }[];
  total?: number;
  next_cursor?: string | null;
  status?: string;
};

export type SavedCatalogSummary = {
  complete: boolean;
  availableIds: string[];
  unavailableCount: number;
  badgeCount: number;
};

export function isValidSavedArticleId(value: unknown): value is string {
  return typeof value === "string" && VALID_ENTRY_ID.test(value);
}

export function normalizeSavedArticleIds(values: readonly unknown[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const value of values) {
    if (!isValidSavedArticleId(value) || seen.has(value)) continue;
    seen.add(value);
    out.push(value);
  }
  if (out.length > MAX_SAVED_ARTICLES) {
    return out.slice(out.length - MAX_SAVED_ARTICLES);
  }
  return out;
}

function resolveStorage(storage?: StorageLike | null): StorageLike | null {
  if (storage !== undefined) return storage;
  try {
    if (typeof globalThis === "undefined" || !("localStorage" in globalThis)) {
      return null;
    }
    const candidate = globalThis.localStorage;
    if (
      !candidate ||
      typeof candidate.getItem !== "function" ||
      typeof candidate.setItem !== "function" ||
      typeof candidate.removeItem !== "function"
    ) {
      return null;
    }
    return candidate;
  } catch {
    return null;
  }
}

export function parseSavedArticleIds(raw: string | null | undefined): {
  ids: string[];
  valid: boolean;
} {
  if (raw === null || raw === undefined || raw === "") {
    return { ids: [], valid: true };
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return { ids: [], valid: false };
  }
  if (Array.isArray(parsed)) {
    return { ids: normalizeSavedArticleIds(parsed), valid: true };
  }
  if (
    parsed &&
    typeof parsed === "object" &&
    !Array.isArray(parsed) &&
    (parsed as { v?: unknown }).v === 1 &&
    Array.isArray((parsed as { ids?: unknown }).ids)
  ) {
    return {
      ids: normalizeSavedArticleIds((parsed as { ids: unknown[] }).ids),
      valid: true,
    };
  }
  return { ids: [], valid: false };
}

export function loadSavedArticleIds(storage?: StorageLike | null): SavedLoadResult {
  const target = resolveStorage(storage);
  if (!target) {
    return { ids: [], available: false, recoveredFromCorruption: false };
  }
  let raw: string | null;
  try {
    raw = target.getItem(SAVED_ARTICLES_STORAGE_KEY);
  } catch {
    return { ids: [], available: false, recoveredFromCorruption: false };
  }
  const parsed = parseSavedArticleIds(raw);
  if (!parsed.valid) {
    try {
      target.removeItem(SAVED_ARTICLES_STORAGE_KEY);
    } catch {
      /* ignore cleanup error on read-only or restricted storage */
    }
    return { ids: [], available: true, recoveredFromCorruption: true };
  }
  return { ids: parsed.ids, available: true, recoveredFromCorruption: false };
}

export function saveSavedArticleIds(
  ids: readonly string[],
  storage?: StorageLike | null,
): SavedWriteResult {
  const normalized = normalizeSavedArticleIds(ids);
  const target = resolveStorage(storage);
  if (!target) {
    return { ids: normalized, persisted: false };
  }
  try {
    if (normalized.length === 0) {
      target.removeItem(SAVED_ARTICLES_STORAGE_KEY);
    } else {
      target.setItem(
        SAVED_ARTICLES_STORAGE_KEY,
        JSON.stringify({ v: 1, ids: normalized }),
      );
    }
    return { ids: normalized, persisted: true };
  } catch {
    return { ids: normalized, persisted: false };
  }
}

export function toggleSavedArticleId(
  current: readonly string[],
  entryId: string,
): string[] {
  const normalized = normalizeSavedArticleIds(current);
  if (!isValidSavedArticleId(entryId)) return normalized;
  if (normalized.includes(entryId)) {
    return normalized.filter((id) => id !== entryId);
  }
  return normalizeSavedArticleIds([...normalized, entryId]);
}

export function filterSavedCards<T extends { entry_id: string }>(
  items: readonly T[] | undefined,
  savedIds: readonly string[],
  savedTab: boolean,
): T[] {
  if (!items) return [];
  if (!savedTab) return [...items];
  if (savedIds.length === 0) return [];
  const savedSet = new Set(savedIds);
  return items.filter((item) => savedSet.has(item.entry_id));
}

export function isCompleteHealthyCatalog(
  data: SavedCatalogLike | undefined,
  filtered: boolean,
): boolean {
  if (!data || filtered) return false;
  if (
    data.status === "FAILED" ||
    data.status === "PARTIAL" ||
    data.status === "WITHHELD" ||
    data.status === "PENDING"
  ) {
    return false;
  }
  if (data.next_cursor) return false;
  if (typeof data.total === "number") return data.items.length >= data.total;
  return true;
}

export function savedCatalogSummary(
  savedIds: readonly string[],
  data: SavedCatalogLike | undefined,
  filtered: boolean,
): SavedCatalogSummary {
  const normalized = normalizeSavedArticleIds(savedIds);
  if (!isCompleteHealthyCatalog(data, filtered)) {
    return {
      complete: false,
      availableIds: normalized,
      unavailableCount: 0,
      badgeCount: normalized.length,
    };
  }
  const present = new Set(data!.items.map((item) => item.entry_id));
  const availableIds = normalized.filter((id) => present.has(id));
  return {
    complete: true,
    availableIds,
    unavailableCount: normalized.length - availableIds.length,
    badgeCount: availableIds.length,
  };
}
