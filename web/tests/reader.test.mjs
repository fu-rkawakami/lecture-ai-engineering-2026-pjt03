import assert from "node:assert/strict";
import test from "node:test";
import { geminiNotes, sourceCredits } from "../src/source-credits.ts";
import { clearPending, discardOnFailure, operationFor, rememberOperation } from "../src/pending-answer.ts";
import { storySections } from "../src/story-sections-model.ts";

test("keep only retry identifiers across authentication for the same unexpired edition", () => {
  const storage = new Map();
  Object.defineProperty(globalThis, "sessionStorage", { configurable: true, value: {
    getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value),
    removeItem: key => storage.delete(key),
  } });
  const item = { article: { entry_id: "a", entry_version: "b" }, question: { question_version: "c" },
    operation: { operation_id: "new", operation_expires_at: "2099-01-01T00:00:00Z" } };
  const prior = { ...item.operation, operation_id: "prior" };
  for (const status of [401, 429, 503]) assert.equal(discardOnFailure(status), false);
  for (const status of [403, 404, 409]) assert.equal(discardOnFailure(status), true);
  rememberOperation(item, prior);
  assert.deepEqual(operationFor(item), prior);
  assert.deepEqual(Object.keys(JSON.parse([...storage.values()][0])).sort(),
    ["entry_id", "entry_version", "operation_expires_at", "operation_id", "question_version"]);
  for (const change of [{ article: { ...item.article, entry_id: "other" } },
    { article: { ...item.article, entry_version: "d" } }, { question: { question_version: "d" } }]) {
    rememberOperation(item, prior);
    assert.deepEqual(operationFor({ ...item, ...change }), item.operation);
    assert.equal(storage.size, 0);
  }
  rememberOperation(item, { ...prior, operation_expires_at: "2000-01-01T00:00:00Z" });
  assert.equal(operationFor(item), item.operation);
  rememberOperation(item, prior);
  clearPending();
  assert.equal(storage.size, 0);
  delete globalThis.sessionStorage;
});


test("review queue prioritizes actionable drafts and keeps source-specific versions", async () => {
  const { reviewRows } = await import("../src/review-queue.ts");
  const draft = { id: "same", version: 2, state: "READY", release_granted: true };
  const paper = { id: "old", version: 1, state: "PUBLISHED" };
  const product = { id: "same", state: "READY" };
  const batch = { items: [product], version: 7 };
  const rows = reviewRows([paper, draft], batch);
  assert.deepEqual(rows.map(r => r.key), ["daily:same:2", "feature:same:7", "daily:old:1"]);
  assert.equal(rows[1].batchVersion, 7);
  assert.equal(reviewRows([], batch)[0].item, product);
  assert.equal(reviewRows([draft], null)[0].item, draft);
});

test("credits match licensed article paths only and group repeated publishers", () => {
  const gcp = "https://docs.cloud.google.com/release-notes";
  const cf = "https://developers.cloudflare.com/changelog/post/";
  const k8s = "https://kubernetes.io/blog/";
  const tdc = "https://durabilitycurve.com/chart/";
  assert.deepEqual(sourceCredits([
    geminiNotes, gcp + "#December_21_2026", gcp, cf + "workers-ai-1.1/", cf + "gateway/",
    k8s + "2026/12/20/ai-gpu/", tdc,
  ]), [
    "Google Cloud「Gemini platform release notes」を日本語で要約・編集",
    "Google Cloud「Google Cloud release notes」を日本語で要約・編集",
    "Cloudflare「Changelog」を日本語で要約・編集",
    "Kubernetes「Kubernetes Blog」を日本語で要約・編集",
    "The Durability Curve の利用条件",
  ]);
  assert.deepEqual(sourceCredits([
    geminiNotes + "/other", gcp + "?other", cf + "../", k8s + "other/", tdc + "other",
    "https://kubernetes.io.example.org/blog/2026/12/20/ai-gpu/",
  ]), []);
});

test("storySections renders all three sections only when every field is present", () => {
  const full = {
    detail: "詳細本文",
    example: "活用例",
    significance: "注意点",
  };
  assert.deepEqual(storySections(full), [
    { key: "detail", heading: "詳しい内容", text: "詳細本文" },
    { key: "example", heading: "活用のイメージ", text: "活用例" },
    { key: "significance", heading: "注目する理由と注意点", text: "注意点" },
  ]);
  assert.deepEqual(storySections(undefined), []);
  assert.deepEqual(storySections({}), []);
  for (const partial of [
    { detail: "詳細のみ" },
    { detail: "詳細", example: "活用例" },
    { detail: "詳細", significance: "注意点" },
    { example: "活用例", significance: "注意点" },
    { ...full, detail: "" },
    { ...full, example: "" },
    { ...full, significance: "" },
  ]) {
    assert.deepEqual(storySections(partial), []);
  }
});
