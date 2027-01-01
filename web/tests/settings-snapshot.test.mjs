import assert from "node:assert/strict";
import test from "node:test";
import { parseSettingsSnapshot } from "../src/settings-snapshot.ts";

test("parseSettingsSnapshot keeps only the daily limit and the permission state", () => {
  for (const snapshot of [{ limit_micro_usd: 3500000, enabled: true }, { limit_micro_usd: 0, enabled: false }]) {
    assert.deepEqual(parseSettingsSnapshot(snapshot), snapshot);
    // A server from the previous release may still send its deadline for a moment.
    assert.deepEqual(parseSettingsSnapshot({ ...snapshot, until: "2026-12-28T00:00:00+09:00", live: true }), snapshot);
  }
});

test("parseSettingsSnapshot rejects missing, malformed and wrong-typed values", () => {
  const valid = { limit_micro_usd: 1000, enabled: true };
  for (const bad of [
    undefined,
    null,
    [],
    "string",
    {},
    { ...valid, limit_micro_usd: undefined },
    { ...valid, limit_micro_usd: -1 },
    { ...valid, limit_micro_usd: 1.5 },
    { ...valid, limit_micro_usd: "1000" },
    { ...valid, enabled: undefined },
    { ...valid, enabled: "true" },
  ]) {
    assert.equal(parseSettingsSnapshot(bad), null, JSON.stringify(bad));
  }
});
