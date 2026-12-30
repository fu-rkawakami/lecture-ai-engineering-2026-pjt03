import assert from "node:assert/strict";
import test from "node:test";
import {
  MAX_SELECTED_CANDIDATES,
  TITLE_SUMMARY_CODE_POINTS,
  buildSelectionSnapshotKey,
  candidateNumberMap,
  computeNextSelectedIds,
  entryContentSignature,
  formatCandidateTitle,
  formatRouteLabel,
  isReviewableCandidate,
  resolveSelectedEntries,
  sanitizeDisplayText,
  truncateCodePoints,
  validateSubmissionIds,
  validateSubmissionSnapshot,
} from "../src/discovery-selection.ts";

const ROUTE_NAMES = new Map([
  ["web_search", "OpenAI Web Search"],
  ["hf_hub", "Hugging Face Hub"],
  ["durability", "The Durability Curve"],
  ["arxiv", "arXiv"],
]);

function makeItem(overrides = {}) {
  return {
    id: "cand-1",
    title: "Example Model 1.0",
    routes: ["hf_hub"],
    verified: false,
    reviewable: true,
    cited: false,
    url: "https://huggingface.co/example/model-1",
    reason: "EVIDENCE_REQUIRED",
    ...overrides,
  };
}

test("sanitizeDisplayText replaces controls, newlines, C0/C1, separators, and bidi controls without HTML parsing", () => {
  const raw =
    "  Acme\r\nCore\t2.0\u0000\u0007\u001F\u007F\u0080\u009F\u061C\u200E\u200F\u2028\u2029\u202A\u202E\u2066\u2069  <b>x</b>   ";
  assert.equal(sanitizeDisplayText(raw), "Acme Core 2.0 <b>x</b>");
  assert.equal(formatCandidateTitle("\r\n\t\u202E\u0000  "), "（無題）");
  assert.equal(formatCandidateTitle("<img src=x onerror=alert(1)>"), "<img src=x onerror=alert(1)>");
});

test("truncateCodePoints counts Unicode code points accurately at 48-char boundary", () => {
  const ascii48 = "a".repeat(TITLE_SUMMARY_CODE_POINTS);
  assert.deepEqual(truncateCodePoints(ascii48), { text: ascii48, truncated: false });

  const ascii49 = "a".repeat(TITLE_SUMMARY_CODE_POINTS + 1);
  assert.deepEqual(truncateCodePoints(ascii49), { text: ascii48 + "…", truncated: true });

  const emoji48 = "😀".repeat(48);
  assert.deepEqual(truncateCodePoints(emoji48), { text: emoji48, truncated: false });

  const emoji49 = "😀".repeat(49);
  assert.deepEqual(truncateCodePoints(emoji49), { text: emoji48 + "…", truncated: true });
});

test("formatRouteLabel preserves all route labels without truncation", () => {
  assert.equal(
    formatRouteLabel(["web_search", "hf_hub"], ROUTE_NAMES),
    "OpenAI Web Search · Hugging Face Hub",
  );
  assert.equal(formatRouteLabel(["custom\nroute"], ROUTE_NAMES), "custom route");
  assert.equal(formatRouteLabel([], ROUTE_NAMES), "経路未設定");
});

test("candidateNumberMap and resolveSelectedEntries keep fixed numbers and purge invalid/hidden IDs", () => {
  const visible = [
    makeItem({ id: "v1", verified: true, reviewable: false, reason: "VERIFIED_DRAFT" }),
    makeItem({ id: "c2", title: "Alpha\nRelease", routes: ["web_search"], cited: true }),
    makeItem({ id: "c3", title: "Awaiting", reason: "AWAITING_VERIFICATION" }),
    makeItem({ id: "c4", title: "Arxiv", routes: ["arxiv"] }),
    makeItem({ id: "c5", title: "X".repeat(60), routes: ["hf_hub"] }),
    makeItem({ id: "c6", title: "Valid 6", routes: ["durability"] }),
  ];

  const numbers = candidateNumberMap(visible);
  assert.deepEqual(Array.from(numbers.entries()), [
    ["v1", 1],
    ["c2", 2],
    ["c3", 3],
    ["c4", 4],
    ["c5", 5],
    ["c6", 6],
  ]);
  assert.equal(isReviewableCandidate(false, visible[1]), false);
  assert.equal(isReviewableCandidate(true, visible[2]), false);
  assert.equal(isReviewableCandidate(true, visible[3]), false);

  const renderedIds = new Set(["c2"]);
  const resolved = resolveSelectedEntries({
    selectedIds: ["c5", "missing", "v1", "c3", "c4", "c2", "c2", "c6"],
    visible,
    renderedIds,
    canRegister: true,
    routeNames: ROUTE_NAMES,
  });
  assert.deepEqual(resolved.activeIds, ["c5", "c2", "c6"]);
  assert.deepEqual(resolved.droppedIds, ["missing", "v1", "c3", "c4", "c2"]);
  assert.equal(resolved.offListCount, 2);
  assert.equal(resolved.entries[0].number, 5);
  assert.equal(resolved.entries[0].truncated, true);
  assert.equal(Array.from(resolved.entries[0].shortTitle).length, 49);
  assert.equal(resolved.entries[0].offList, true);
  assert.equal(resolved.entries[1].number, 2);
  assert.equal(resolved.entries[1].fullTitle, "Alpha Release");
  assert.equal(resolved.entries[1].routeLabel, "OpenAI Web Search");
  assert.equal(resolved.entries[1].offList, false);

  const blocked = resolveSelectedEntries({
    selectedIds: ["c2", "c5"],
    visible,
    renderedIds,
    canRegister: false,
    routeNames: ROUTE_NAMES,
  });
  assert.deepEqual(blocked.activeIds, []);
  assert.deepEqual(blocked.entries, []);
  assert.deepEqual(blocked.droppedIds, ["c2", "c5"]);
  assert.equal(blocked.offListCount, 0);
});

test("resolveSelectedEntries caps active entries at MAX_SELECTED_CANDIDATES (5)", () => {
  const visible = Array.from({ length: 7 }, (_, i) => makeItem({ id: `id-${i + 1}` }));
  const resolved = resolveSelectedEntries({
    selectedIds: visible.map((v) => v.id),
    visible,
    renderedIds: new Set(visible.map((v) => v.id)),
    canRegister: true,
    routeNames: ROUTE_NAMES,
  });
  assert.equal(resolved.activeIds.length, MAX_SELECTED_CANDIDATES);
  assert.deepEqual(resolved.activeIds, ["id-1", "id-2", "id-3", "id-4", "id-5"]);
  assert.deepEqual(resolved.droppedIds, ["id-6", "id-7"]);
});

test("computeNextSelectedIds returns changed=false when capped or redundant", () => {
  const full = ["1", "2", "3", "4", "5"];
  assert.deepEqual(computeNextSelectedIds(full, "6", true), { nextIds: full, changed: false });
  assert.deepEqual(computeNextSelectedIds(full, "3", true), { nextIds: full, changed: false });
  assert.deepEqual(computeNextSelectedIds(["1", "2"], "9", false), {
    nextIds: ["1", "2"],
    changed: false,
  });
  assert.deepEqual(computeNextSelectedIds(["1", "2"], "1", false), {
    nextIds: ["2"],
    changed: true,
  });
  assert.deepEqual(computeNextSelectedIds(["1", "2"], "3", true), {
    nextIds: ["1", "2", "3"],
    changed: true,
  });
});

test("validateSubmissionIds enforces order, eligibility, permission, and exact ID match", () => {
  const visible = [
    makeItem({ id: "a" }),
    makeItem({ id: "b" }),
    makeItem({ id: "c", verified: true, reviewable: false, reason: "VERIFIED_DRAFT" }),
  ];
  assert.equal(
    validateSubmissionIds({ ids: ["b", "a"], activeIds: ["b", "a"], visible, canRegister: true }),
    true,
  );
  assert.equal(
    validateSubmissionIds({ ids: ["a", "b"], activeIds: ["b", "a"], visible, canRegister: true }),
    false,
  );
  assert.equal(
    validateSubmissionIds({ ids: ["a"], activeIds: ["a"], visible, canRegister: false }),
    false,
  );
  assert.equal(
    validateSubmissionIds({ ids: ["c"], activeIds: ["c"], visible, canRegister: true }),
    false,
  );
  assert.equal(
    validateSubmissionIds({ ids: [], activeIds: [], visible, canRegister: true }),
    false,
  );
});

test("buildSelectionSnapshotKey ignores offList changes and tracks day, canDraft, title, routes, and order", () => {
  const visible = [
    makeItem({ id: "a", title: "Alpha", routes: ["hf_hub"] }),
    makeItem({ id: "b", title: "Beta", routes: ["web_search"], cited: true }),
  ];
  const r1 = resolveSelectedEntries({
    selectedIds: ["a", "b"],
    visible,
    renderedIds: new Set(["a", "b"]),
    canRegister: true,
    routeNames: ROUTE_NAMES,
  });
  const r2 = resolveSelectedEntries({
    selectedIds: ["a", "b"],
    visible,
    renderedIds: new Set(),
    canRegister: true,
    routeNames: ROUTE_NAMES,
  });
  const keyBase = buildSelectionSnapshotKey({
    day: "2026-12-30",
    canDraft: true,
    entries: r1.entries,
  });
  assert.equal(
    buildSelectionSnapshotKey({ day: "2026-12-30", canDraft: true, entries: r2.entries }),
    keyBase,
  );
  assert.notEqual(
    buildSelectionSnapshotKey({ day: "2026-12-31", canDraft: true, entries: r1.entries }),
    keyBase,
  );
  assert.notEqual(
    buildSelectionSnapshotKey({ day: "2026-12-30", canDraft: false, entries: r1.entries }),
    keyBase,
  );
  assert.notEqual(
    buildSelectionSnapshotKey({
      day: "2026-12-30",
      canDraft: true,
      entries: [r1.entries[1], r1.entries[0]],
    }),
    keyBase,
  );
  const renamed = resolveSelectedEntries({
    selectedIds: ["a", "b"],
    visible: [makeItem({ id: "a", title: "Alpha Renamed", routes: ["hf_hub"] }), visible[1]],
    renderedIds: new Set(["a", "b"]),
    canRegister: true,
    routeNames: ROUTE_NAMES,
  });
  assert.notEqual(
    buildSelectionSnapshotKey({ day: "2026-12-30", canDraft: true, entries: renamed.entries }),
    keyBase,
  );
});

test("validateSubmissionSnapshot rejects can_draft revocation, day change, title/route change, and order mismatch", () => {
  const visible = [
    makeItem({ id: "a", title: "Alpha", routes: ["hf_hub"] }),
    makeItem({ id: "b", title: "Beta", routes: ["web_search"], cited: true }),
  ];
  const resolved = resolveSelectedEntries({
    selectedIds: ["a", "b"],
    visible,
    renderedIds: new Set(["a", "b"]),
    canRegister: true,
    routeNames: ROUTE_NAMES,
  });
  const baseSnapshot = {
    day: "2026-12-30",
    ids: ["a", "b"],
    allowDraft: true,
    entrySignatures: resolved.entries.map(entryContentSignature),
  };
  const current = {
    day: "2026-12-30",
    activeIds: ["a", "b"],
    visible,
    canRegister: true,
    canDraft: true,
    routeNames: ROUTE_NAMES,
  };
  assert.equal(validateSubmissionSnapshot({ snapshot: baseSnapshot, current }), true);
  assert.equal(
    validateSubmissionSnapshot({ snapshot: baseSnapshot, current: { ...current, canDraft: false } }),
    false,
  );
  assert.equal(
    validateSubmissionSnapshot({
      snapshot: { ...baseSnapshot, allowDraft: false },
      current: { ...current, canDraft: false },
    }),
    true,
  );
  assert.equal(
    validateSubmissionSnapshot({
      snapshot: baseSnapshot,
      current: { ...current, day: "2026-12-31" },
    }),
    false,
  );
  assert.equal(
    validateSubmissionSnapshot({
      snapshot: baseSnapshot,
      current: {
        ...current,
        visible: [makeItem({ id: "a", title: "Changed", routes: ["hf_hub"] }), visible[1]],
      },
    }),
    false,
  );
  assert.equal(
    validateSubmissionSnapshot({
      snapshot: baseSnapshot,
      current: {
        ...current,
        visible: [makeItem({ id: "a", title: "Alpha", routes: ["durability"] }), visible[1]],
      },
    }),
    false,
  );
  assert.equal(
    validateSubmissionSnapshot({
      snapshot: { ...baseSnapshot, ids: ["b", "a"] },
      current,
    }),
    false,
  );
});
