export const MAX_SELECTED_CANDIDATES = 5;
export const TITLE_SUMMARY_CODE_POINTS = 48;

export type SelectableCandidate = {
  id: string;
  title: string;
  routes: string[];
  verified: boolean;
  reviewable: boolean;
  cited?: boolean;
  url: string | null;
  reason: string;
};

export type SelectedCandidateEntry<T extends SelectableCandidate = SelectableCandidate> = {
  item: T;
  number: number;
  routeLabel: string;
  fullTitle: string;
  shortTitle: string;
  truncated: boolean;
  offList: boolean;
};

// Replace newlines, tabs, C0/DEL/C1 controls, line/paragraph separators, and bidi controls with space.
const CONTROL_AND_BIDI_RE =
  /[\u0000-\u001F\u007F-\u009F\u061C\u200E\u200F\u2028\u2029\u202A-\u202E\u2066-\u2069]+/g;

export function sanitizeDisplayText(value: string): string {
  return value.replace(CONTROL_AND_BIDI_RE, " ").replace(/\s+/g, " ").trim();
}

export function formatCandidateTitle(value: string): string {
  return sanitizeDisplayText(value) || "（無題）";
}

export function truncateCodePoints(
  value: string,
  maxCodePoints = TITLE_SUMMARY_CODE_POINTS,
): { text: string; truncated: boolean } {
  const chars = Array.from(value);
  if (chars.length <= maxCodePoints) {
    return { text: value, truncated: false };
  }
  return {
    text: chars.slice(0, maxCodePoints).join("") + "…",
    truncated: true,
  };
}

export function formatRouteLabel(
  routes: readonly string[],
  routeNames: ReadonlyMap<string, string>,
): string {
  const labels = routes
    .map((route) => sanitizeDisplayText(routeNames.get(route) ?? route))
    .filter(Boolean);
  return labels.length > 0 ? labels.join(" · ") : "経路未設定";
}

export function isReviewableCandidate(canRegister: boolean, item: SelectableCandidate): boolean {
  return (
    canRegister === true &&
    item.reviewable === true &&
    !item.verified &&
    item.reason !== "AWAITING_VERIFICATION" &&
    !item.routes.includes("arxiv")
  );
}

export function candidateNumberMap<T extends { id: string }>(visible: readonly T[]): Map<string, number> {
  const map = new Map<string, number>();
  visible.forEach((item, index) => {
    map.set(item.id, index + 1);
  });
  return map;
}

export function resolveSelectedEntries<T extends SelectableCandidate>({
  selectedIds,
  visible,
  renderedIds,
  canRegister,
  routeNames,
}: {
  selectedIds: readonly string[];
  visible: readonly T[];
  renderedIds: ReadonlySet<string>;
  canRegister: boolean;
  routeNames: ReadonlyMap<string, string>;
}): {
  entries: SelectedCandidateEntry<T>[];
  activeIds: string[];
  droppedIds: string[];
  offListCount: number;
} {
  const numberById = candidateNumberMap(visible);
  const eligibleById = new Map<string, T>();
  if (canRegister === true) {
    for (const item of visible) {
      if (isReviewableCandidate(canRegister, item)) {
        eligibleById.set(item.id, item);
      }
    }
  }

  const seen = new Set<string>();
  const entries: SelectedCandidateEntry<T>[] = [];
  const activeIds: string[] = [];
  const droppedIds: string[] = [];
  let offListCount = 0;

  for (const id of selectedIds) {
    if (seen.has(id)) {
      droppedIds.push(id);
      continue;
    }
    seen.add(id);
    const item = eligibleById.get(id);
    const number = numberById.get(id);
    if (!item || number === undefined || entries.length >= MAX_SELECTED_CANDIDATES) {
      droppedIds.push(id);
      continue;
    }
    const fullTitle = formatCandidateTitle(item.title);
    const { text: shortTitle, truncated } = truncateCodePoints(fullTitle);
    const offList = !renderedIds.has(id);
    if (offList) offListCount += 1;
    activeIds.push(id);
    entries.push({
      item,
      number,
      routeLabel: formatRouteLabel(item.routes, routeNames),
      fullTitle,
      shortTitle,
      truncated,
      offList,
    });
  }

  return { entries, activeIds, droppedIds, offListCount };
}

export function computeNextSelectedIds(
  currentIds: readonly string[],
  targetId: string,
  checked: boolean,
  max = MAX_SELECTED_CANDIDATES,
): { nextIds: string[]; changed: boolean } {
  const includes = currentIds.includes(targetId);
  if (checked) {
    if (includes || currentIds.length >= max) {
      return { nextIds: [...currentIds], changed: false };
    }
    return { nextIds: [...currentIds, targetId], changed: true };
  }
  if (!includes) {
    return { nextIds: [...currentIds], changed: false };
  }
  return {
    nextIds: currentIds.filter((id) => id !== targetId),
    changed: true,
  };
}

export type SubmissionSnapshot = {
  day: string;
  ids: string[];
  allowDraft: boolean;
  entrySignatures: string[];
};

export function entryContentSignature(
  entry: Pick<SelectedCandidateEntry, "item" | "fullTitle" | "routeLabel">,
): string {
  return `${entry.item.id}\0${entry.fullTitle}\0${entry.routeLabel}`;
}

export function buildSelectionSnapshotKey({
  day,
  canDraft,
  entries,
}: {
  day: string;
  canDraft: boolean;
  entries: readonly Pick<SelectedCandidateEntry, "item" | "fullTitle" | "routeLabel">[];
}): string {
  return JSON.stringify([day, canDraft === true, entries.map(entryContentSignature)]);
}

export function validateSubmissionSnapshot<T extends SelectableCandidate>({
  snapshot,
  current,
}: {
  snapshot: SubmissionSnapshot;
  current: {
    day: string;
    activeIds: readonly string[];
    visible: readonly T[];
    canRegister: boolean;
    canDraft: boolean;
    routeNames: ReadonlyMap<string, string>;
  };
}): boolean {
  if (
    current.canRegister !== true ||
    snapshot.day !== current.day ||
    (snapshot.allowDraft && current.canDraft !== true) ||
    snapshot.ids.length < 1 ||
    snapshot.ids.length > MAX_SELECTED_CANDIDATES ||
    snapshot.ids.length !== current.activeIds.length ||
    snapshot.entrySignatures.length !== snapshot.ids.length
  ) {
    return false;
  }
  const seen = new Set<string>();
  const visibleById = new Map<string, T>();
  for (const item of current.visible) {
    visibleById.set(item.id, item);
  }
  for (let i = 0; i < snapshot.ids.length; i += 1) {
    const id = snapshot.ids[i];
    if (id !== current.activeIds[i] || seen.has(id)) {
      return false;
    }
    seen.add(id);
    const item = visibleById.get(id);
    if (!item || !isReviewableCandidate(current.canRegister, item)) {
      return false;
    }
    const sig = entryContentSignature({
      item,
      fullTitle: formatCandidateTitle(item.title),
      routeLabel: formatRouteLabel(item.routes, current.routeNames),
    });
    if (sig !== snapshot.entrySignatures[i]) {
      return false;
    }
  }
  return true;
}

export function validateSubmissionIds<T extends SelectableCandidate>({
  ids,
  activeIds,
  visible,
  canRegister,
}: {
  ids: readonly string[];
  activeIds: readonly string[];
  visible: readonly T[];
  canRegister: boolean;
}): boolean {
  if (
    canRegister !== true ||
    ids.length < 1 ||
    ids.length > MAX_SELECTED_CANDIDATES ||
    ids.length !== activeIds.length
  ) {
    return false;
  }
  const seen = new Set<string>();
  const visibleById = new Map<string, T>();
  for (const item of visible) {
    visibleById.set(item.id, item);
  }
  for (let i = 0; i < ids.length; i += 1) {
    const id = ids[i];
    if (id !== activeIds[i] || seen.has(id)) {
      return false;
    }
    seen.add(id);
    const item = visibleById.get(id);
    if (!item || !isReviewableCandidate(canRegister, item)) {
      return false;
    }
  }
  return true;
}
