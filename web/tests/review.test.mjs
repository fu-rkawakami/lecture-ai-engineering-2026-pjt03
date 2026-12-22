import assert from "node:assert/strict";
import test from "node:test";
import { editableFields, repairLabel } from "../src/review-model.ts";
import { draftStatus, filtered, groupOf, reviewRows, rowDate, slotStatus } from "../src/review-queue.ts";

const daily = (id, overrides = {}) => ({
  kind: "daily",
  key: `daily:${id}:1`,
  item: {
    id,
    version: 1,
    date: "2026-12-10",
    state: "READY",
    editable: true,
    title: `Title ${id}`,
    summary: `Summary ${id}`,
    explanation: "",
    focus: "",
    discussion: "",
    primary: 0,
    why: "",
    strength: "",
    original_title: `Original ${id}`,
    url: `https://example.test/${id}`,
    facts: [],
    source_version: "1",
    claims: [],
    flags: [],
    with_question: false,
    ...overrides,
  },
});

const feature = (id, overrides = {}, articleOverrides = {}) => ({
  kind: "feature",
  key: `feature:${id}:1`,
  batchVersion: 1,
  item: {
    id,
    state: "READY",
    date: "2026-12-11",
    primary: 0,
    route: "product",
    sources: {},
    ...overrides,
    article: {
      title: `Feature ${id}`,
      summary: `Release ${id}`,
      explanation: "",
      focus: "",
      discussion: "",
      ...articleOverrides,
    },
    q: {
      situation: "",
      choices: [],
      reasons: [],
      conditions: [],
      rationale: "",
      answer: [0, 1],
    },
  },
});

const filters = (overrides = {}) => ({
  bucket: "all",
  query: "",
  kind: "all",
  from: "",
  to: "",
  ...overrides,
});

const keys = (rows) => rows.map((row) => row.key);

test("shared slot preview distinguishes eligible approvals from ended one-day replay", () => {
  const slots = { day: "2026-12-23", limit: 5, approved: 5 };
  const ready = daily("r", { fact_replay: true, slots });
  assert.match(slotStatus(ready.item), /掲載枠を超え/);
  const approved = daily("a", { state: "APPROVED", fact_replay: true, slots: { ...slots, approved: 6, rank: 6 } });
  assert.match(slotStatus(approved.item), /6位（枠外）/);
  assert.equal(groupOf(approved), "approved");
  assert.match(slotStatus({ ...approved.item, slots: { ...slots, rank: 5 } }), /5位（枠内）/);
  const ended = daily("e", { state: "APPROVED", fact_replay: true, publication_closed: true });
  assert.equal(draftStatus(ended.item), "NOT_LISTED");
  assert.equal(groupOf(ended), "history");
  assert.match(slotStatus(ended.item), /繰り越しません/);
  assert.equal(slotStatus(daily("legacy").item), "");
});

test("groupOf maps daily and feature states to buckets", () => {
  const cases = [
    [daily("r1", { state: "READY" }), "ready"],
    [daily("r2", { state: "READY", carried: true }), "ready"],
    [daily("r3", { state: "PREVIEW" }), "ready"],
    [daily("r4", { state: "READY", expired: true }), "history"],
    [daily("r5", { state: "READY", carried: true, expired: true }), "history"],
    [daily("r6", { state: "READY", approval_closed: true }), "history"],
    [daily("r7", { state: "PREVIEW", expired: true }), "history"],
    [daily("r8", { state: "PREVIEW", approval_closed: true }), "history"],
    [daily("expired", { state: "HELD", expired: true }), "history"],
    [daily("h1", { state: "HELD" }), "held"],
    [daily("h2", { state: "AUDIT" }), "history"],
    [daily("h3", { state: "RECHECK" }), "revising"],
    [daily("h4", { state: "REWRITE" }), "revising"],
    [daily("a1", { state: "APPROVED" }), "approved"],
    [daily("p1", { state: "PUBLISHED" }), "published"],
    [daily("x1", { state: "REJECTED" }), "history"],
    [daily("x2", { state: "HIDDEN" }), "history"],
    [daily("x3", { state: "OTHER" }), "history"],
    [feature("f1", { state: "READY" }), "ready"],
    [feature("f2", { state: "PUBLISHED" }), "published"],
    [feature("f3", { state: "REJECTED" }), "history"],
    [feature("f4", { state: "HIDDEN" }), "history"],
  ];

  for (const [row, expected] of cases) {
    assert.equal(groupOf(row), expected, row.key);
  }
});

test("rowDate uses approval_day for daily rows unless approval_closed", () => {
  assert.equal(rowDate(daily("d1", { date: "2026-12-08", approval_day: "2026-12-12" })), "2026-12-12");
  assert.equal(
    rowDate(daily("d2", { date: "2026-12-08", approval_day: "2026-12-12", approval_closed: true })),
    "2026-12-08",
  );
  assert.equal(rowDate(daily("d3", { date: "2026-12-08" })), "2026-12-08");
  assert.equal(rowDate(daily("d4", { date: "2026-12-08", approval_day: "" })), "2026-12-08");
  assert.equal(rowDate(feature("f1", { date: "2026-12-09" })), "2026-12-09");
});

test("filtered filters by bucket and preserves input order", () => {
  const held = daily("h", { state: "HELD" });
  const readyDaily = daily("rd", { state: "READY", carried: true });
  const published = daily("p", { state: "PUBLISHED" });
  const readyFeature = feature("rf", { state: "READY" });
  const expired = daily("e", { state: "READY", expired: true });
  const approved = daily("a", { state: "APPROVED" });
  const rows = [held, readyDaily, published, readyFeature, expired, approved];

  assert.deepEqual(keys(filtered(rows, filters({ bucket: "all" }))), keys(rows));
  assert.deepEqual(keys(filtered(rows, filters({ bucket: "ready" }))), [readyDaily.key, readyFeature.key]);
  assert.deepEqual(keys(filtered(rows, filters({ bucket: "held" }))), [held.key]);
  assert.deepEqual(keys(filtered(rows, filters({ bucket: "approved" }))), [approved.key]);
  assert.deepEqual(keys(filtered(rows, filters({ bucket: "published" }))), [published.key]);
  assert.deepEqual(keys(filtered(rows, filters({ bucket: "history" }))), [expired.key]);
});

test("filtered treats feature or release_granted daily rows as product", () => {
  const paper = daily("p", { release_granted: false });
  const unset = daily("u");
  const granted = daily("g", { release_granted: true });
  const feat = feature("f");
  const rows = [paper, unset, granted, feat];

  assert.deepEqual(keys(filtered(rows, filters({ kind: "product" }))), [granted.key, feat.key]);
  assert.deepEqual(keys(filtered(rows, filters({ kind: "paper" }))), [paper.key, unset.key]);
  assert.deepEqual(keys(filtered(rows, filters({ kind: "all" }))), keys(rows));
});

test("filtered applies inclusive ISO date bounds using rowDate", () => {
  const byApproval = daily("1", { date: "2026-12-01", approval_day: "2026-12-10" });
  const closed = daily("2", { date: "2026-12-05", approval_day: "2026-12-10", approval_closed: true });
  const feat = feature("3", { date: "2026-12-12" });
  const after = daily("4", { date: "2026-12-13" });
  const rows = [byApproval, closed, feat, after];

  assert.deepEqual(
    keys(filtered(rows, filters({ from: "2026-12-10", to: "2026-12-12" }))),
    [byApproval.key, feat.key],
  );
  assert.deepEqual(keys(filtered(rows, filters({ from: "2026-12-12" }))), [feat.key, after.key]);
  assert.deepEqual(keys(filtered(rows, filters({ to: "2026-12-10" }))), [byApproval.key, closed.key]);
});

test("filtered matches query with NFKC, case-insensitive whitespace AND across title and summary", () => {
  const d1 = daily("1", { title: "ＡＩ Model Launch", summary: "Benchmark gains on 2026 suite" });
  const d2 = daily("2", { title: "AI Model", summary: "No metrics" });
  const f1 = feature("3", {}, { title: "Release ａｉ", summary: "Fast ２０２６ rollout" });
  const rows = [d1, d2, f1];

  assert.deepEqual(keys(filtered(rows, filters({ query: "  ai\u30002026 " }))), [d1.key, f1.key]);
  assert.deepEqual(keys(filtered(rows, filters({ query: "ＡＩ BENCHMARK" }))), [d1.key]);
  assert.deepEqual(keys(filtered(rows, filters({ query: "ai rollout" }))), [f1.key]);
  assert.deepEqual(keys(filtered(rows, filters({ query: "  \u3000 " }))), keys(rows));
  assert.deepEqual(keys(filtered(rows, filters({ query: "missing" }))), []);
});

test("filtered combines bucket, kind, date range, and query", () => {
  const match = daily("m", {
    state: "READY",
    release_granted: true,
    date: "2026-12-01",
    approval_day: "2026-12-10",
    title: "Release Alpha",
    summary: "SDK 2.0",
  });
  const wrongKind = daily("k", {
    state: "READY",
    date: "2026-12-10",
    title: "Release Alpha",
    summary: "SDK 2.0",
  });
  const wrongBucket = daily("b", {
    state: "HELD",
    release_granted: true,
    date: "2026-12-10",
    title: "Release Alpha",
    summary: "SDK 2.0",
  });
  const wrongDate = feature("d", { state: "READY", date: "2026-12-15" }, { title: "Release Alpha", summary: "SDK 2.0" });
  const wrongQuery = feature("q", { state: "READY", date: "2026-12-10" }, { title: "Release Beta", summary: "SDK 2.0" });

  assert.deepEqual(
    keys(
      filtered(
        [wrongKind, wrongBucket, match, wrongDate, wrongQuery],
        filters({ bucket: "ready", kind: "product", from: "2026-12-10", to: "2026-12-10", query: "alpha sdk" }),
      ),
    ),
    [match.key],
  );
});

test("the editor preserves short and detailed article shapes with or without a related perspective", () => {
  for (const detail of [undefined, "本文"]) {
    const legacy = editableFields({ detail });
    assert.equal(Object.hasOwn(legacy, "detail"), !!detail);
    assert.equal(Object.hasOwn(legacy, "related_note"), false);
    const linked = editableFields({ detail, related_note: "費用の差も検討しよう。" });
    assert.deepEqual(linked, { ...legacy, related_note: "関連講義の視点" });
    assert.match(repairLabel({ field: "related_note", reason: "EVIDENCE_REQUIRED" }), /関連講義の視点/);
  }
});

test("only open corrections require action; the final recheck stays in progress", () => {
  const product = { state: "HELD", release_hold: true, editable: false };
  for (const flags of [{edit_closed: true}, {manual_count: 3}, {release_hold: false}]) {
    const row = daily("closed", {...product, ...flags});
    assert.equal(draftStatus(row.item), "EDIT_CLOSED");
    assert.equal(groupOf(row), "history");
  }
  assert.equal(groupOf(daily("waiting", product)), "held");
  assert.equal(groupOf(daily("return", {...product, release_hold: false, returnable: true})), "held");
  const checking = daily("final", {...product, state: "RECHECK", manual_count: 3, edit_closed: true});
  assert.equal(groupOf(checking), "revising");
  assert.equal(groupOf(daily("expired", {...checking.item, expired: true})), "history");
});

test("all includes each matching daily or feature draft in exactly one of six groups", () => {
  const rows = reviewRows(
    ["AUDIT", "PUBLISHED", "APPROVED", "REWRITE", "HELD", "RECHECK", "READY"].map(
      state => daily(state, {state}).item
    ), {version: 1, items: [feature("news").item]}
  );
  const groups = ["ready", "held", "revising", "approved", "published", "history"];
  assert.deepEqual(rows.map(groupOf), ["ready", "ready", "held", "revising", "revising", "approved", "published", "history"]);
  for (const kind of ["all", "paper", "product"]) {
    const parts = groups.flatMap(bucket => filtered(rows, filters({bucket, kind})));
    assert.deepEqual(keys(parts), keys(filtered(rows, filters({kind}))));
  }
});
