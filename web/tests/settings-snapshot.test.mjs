import assert from "node:assert/strict";
import test from "node:test";
import { formatSettingsUntilJst, parseSettingsSnapshot } from "../src/settings-snapshot.ts";

test("parseSettingsSnapshot accepts valid 4-key snapshot with optional fractional seconds and strips extra keys", () => {
  assert.deepEqual(
    parseSettingsSnapshot({
      until: "2026-12-28T00:00:00+09:00",
      limit_micro_usd: 3500000,
      enabled: true,
      live: true,
    }),
    {
      until: "2026-12-28T00:00:00+09:00",
      limit_micro_usd: 3500000,
      enabled: true,
      live: true,
    },
  );
  assert.deepEqual(
    parseSettingsSnapshot({
      until: "2026-12-25T23:59:59.123+09:00",
      limit_micro_usd: 0,
      enabled: false,
      live: false,
      revision: 9,
      source: "ignored",
    }),
    {
      until: "2026-12-25T23:59:59.123+09:00",
      limit_micro_usd: 0,
      enabled: false,
      live: false,
    },
  );
});

test("parseSettingsSnapshot rejects missing, malformed, non-JST, invalid-date, and wrong-typed values", () => {
  const valid = {
    until: "2026-12-28T00:00:00+09:00",
    limit_micro_usd: 1000,
    enabled: true,
    live: false,
  };
  for (const bad of [
    undefined,
    null,
    [],
    "string",
    {},
    { ...valid, until: null },
    { ...valid, until: "2026-12-28T00:00:00Z" },
    { ...valid, until: "2026-12-28T00:00:00+00:00" },
    { ...valid, until: "2026-02-30T12:00:00+09:00" },
    { ...valid, until: "2026-12-28" },
    { ...valid, limit_micro_usd: -1 },
    { ...valid, limit_micro_usd: 1.5 },
    { ...valid, limit_micro_usd: "1000" },
    { ...valid, enabled: "true" },
    { ...valid, live: 1 },
    { ...valid, live: null },
  ]) {
    assert.equal(parseSettingsSnapshot(bad), null, JSON.stringify(bad));
  }
});

test("parseSettingsSnapshot accepts a snapshot without a deadline or schedule flag", () => {
  assert.deepEqual(parseSettingsSnapshot({ limit_micro_usd: 3000000, enabled: true }),
    { limit_micro_usd: 3000000, enabled: true });
});

test("formatSettingsUntilJst formats JST ISO timestamp cleanly", () => {
  assert.equal(
    formatSettingsUntilJst("2026-12-25T23:59:59.500+09:00"),
    "2026-12-25 23:59:59 JST",
  );
  assert.equal(formatSettingsUntilJst("2026-12-28T00:00:00+09:00"), "2026-12-28 00:00:00 JST");
  assert.equal(formatSettingsUntilJst("fallback"), "fallback");
});
