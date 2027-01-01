import assert from "node:assert/strict";
import test from "node:test";
import {
  currentRun, onRunConflict, parseManualRun, reportConflict, runHeaders, setCurrentRun,
} from "../src/manual-run.ts";
import { operationFor, rememberOperation } from "../src/pending-answer.ts";

const A = "0123456789abcdef0123456789abcdef";
const B = "f".repeat(32);
const running = { role: "operator", run_id: A, paused: false, shared_daily: true, manual_day: "2027-01-05",
  manual_now: "2027-01-05T18:03:00+09:00", private_features: true, early: true };

test("session separates normal delivery, a legacy manual run, no run, a running run and a pause", () => {
  for (const role of ["operator", "reader", "trial"]) assert.equal(parseManualRun({ role }), undefined);
  assert.equal(parseManualRun({ role: "operator", shared_daily: true, manual_day: "2026-12-19", private_features: true }), undefined);
  assert.equal(parseManualRun({ role: "operator", run_id: null }), null);
  assert.deepEqual(parseManualRun(running), { id: A, paused: false });
  assert.deepEqual(parseManualRun({ ...running, paused: true }), { id: A, paused: true });
});

test("session rejects incomplete or contradictory manual fields", () => {
  for (const change of [{ run_id: "" }, { run_id: A.toUpperCase() }, { run_id: A + "0" }, { run_id: 1 },
    { run_id: undefined }, { run_id: null }, { paused: undefined }, { paused: "false" }, { shared_daily: false },
    { private_features: undefined }, { manual_day: undefined }, { manual_now: "18:03" }, { role: "reader" }])
    assert.throws(() => parseManualRun({ ...running, ...change }), JSON.stringify(change));
  assert.throws(() => parseManualRun({ role: "reader", run_id: null }));
});

test("only a held run names itself in the header", () => {
  assert.deepEqual(runHeaders(), {});
  setCurrentRun(A);
  assert.deepEqual(runHeaders(), { "X-Manual-Run": A });
  setCurrentRun();
  assert.deepEqual(runHeaders(), {});
});

test("conflicts are reported once per held run and late replies are ignored", () => {
  const seen = [];
  onRunConflict(switched => seen.push(switched));
  reportConflict({}, 409, "CHECK_REQUIRED"); // normal delivery
  reportConflict({}, 409);
  assert.deepEqual(seen, []);
  reportConflict({}, 409, "RUN_CHANGED"); // the server started to require the header
  setCurrentRun(A);
  const sent = runHeaders();
  reportConflict(sent, 409, "CHECK_REQUIRED");
  reportConflict(sent, 409, "RUN_CHANGED");
  reportConflict(sent, 403, "RUN_CHANGED");
  setCurrentRun(B);
  reportConflict(sent, 409, "RUN_CHANGED");
  assert.deepEqual(seen, [true, false, true]);
  onRunConflict();
  setCurrentRun();
  assert.equal(currentRun(), undefined);
});

test("an unfinished answer never moves to another run", () => {
  const storage = new Map();
  Object.defineProperty(globalThis, "sessionStorage", { configurable: true, value: {
    getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value),
    removeItem: key => storage.delete(key),
  } });
  const item = { article: { entry_id: "a", entry_version: "b" }, question: { question_version: "c" },
    operation: { operation_id: "new", operation_expires_at: "2099-01-01T00:00:00Z" } };
  const prior = { ...item.operation, operation_id: "prior" };
  for (const [from, to] of [[A, B], [undefined, A], [A, undefined]]) {
    setCurrentRun(from);
    assert.equal("run_id" in rememberOperation(item, prior), false);
    assert.deepEqual(operationFor(item), prior);
    setCurrentRun(to);
    assert.equal(operationFor(item), item.operation);
    assert.equal(storage.size, 0);
  }
  setCurrentRun();
  delete globalThis.sessionStorage;
});
