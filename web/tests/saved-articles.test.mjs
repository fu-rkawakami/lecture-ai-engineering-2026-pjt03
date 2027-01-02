import assert from "node:assert/strict";
import test from "node:test";
import {
  MAX_SAVED_ARTICLES,
  SAVED_ARTICLES_STORAGE_KEY,
  filterSavedCards,
  isValidSavedArticleId,
  loadSavedArticleIds,
  parseSavedArticleIds,
  saveSavedArticleIds,
  savedCatalogSummary,
  toggleSavedArticleId,
} from "../src/saved-articles.ts";

function memoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    map,
    getItem: (key) => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => {
      map.set(key, String(value));
    },
    removeItem: (key) => {
      map.delete(key);
    },
  };
}

test("read-later IDs persist across simulated page reloads and store only public entry IDs", () => {
  const storage = memoryStorage();
  const id1 = "a".repeat(64);
  const id2 = "product_feature-2027";

  let saved = loadSavedArticleIds(storage).ids;
  assert.deepEqual(saved, []);

  saved = toggleSavedArticleId(saved, id1);
  assert.deepEqual(saveSavedArticleIds(saved, storage), { ids: [id1], persisted: true });
  saved = toggleSavedArticleId(saved, id2);
  assert.deepEqual(saveSavedArticleIds(saved, storage), { ids: [id1, id2], persisted: true });

  // Verify raw localStorage payload has only schema version + public entry IDs (no PII/tokens).
  const raw = storage.getItem(SAVED_ARTICLES_STORAGE_KEY);
  assert.ok(raw);
  const parsedRaw = JSON.parse(raw);
  assert.deepEqual(Object.keys(parsedRaw).sort(), ["ids", "v"]);
  assert.deepEqual(parsedRaw, { v: 1, ids: [id1, id2] });

  // Simulated reload reads exact saved IDs back.
  const reloaded = loadSavedArticleIds(storage);
  assert.deepEqual(reloaded, {
    ids: [id1, id2],
    available: true,
    recoveredFromCorruption: false,
  });

  // Unsaving one keeps the other; unsaving the last removes the storage key cleanly.
  saved = toggleSavedArticleId(reloaded.ids, id1);
  saveSavedArticleIds(saved, storage);
  assert.deepEqual(loadSavedArticleIds(storage).ids, [id2]);

  saved = toggleSavedArticleId(saved, id2);
  saveSavedArticleIds(saved, storage);
  assert.equal(storage.getItem(SAVED_ARTICLES_STORAGE_KEY), null);
  assert.deepEqual(loadSavedArticleIds(storage).ids, []);
});

test("corrupted JSON, wrong schema shapes, and invalid/sensitive-looking values never crash", () => {
  const corruptedPayloads = [
    "{not valid json",
    "[1, 2,",
    "null",
    "42",
    '"plain-string"',
    "true",
    "{}",
    JSON.stringify({ v: 2, ids: ["valid_id"] }),
    JSON.stringify({ v: 1, ids: "not-an-array" }),
  ];

  for (const raw of corruptedPayloads) {
    const storage = memoryStorage({ [SAVED_ARTICLES_STORAGE_KEY]: raw });
    const loaded = loadSavedArticleIds(storage);
    assert.deepEqual(loaded, {
      ids: [],
      available: true,
      recoveredFromCorruption: true,
    }, raw);
    // Corrupted key is cleaned up automatically.
    assert.equal(storage.getItem(SAVED_ARTICLES_STORAGE_KEY), null, raw);
  }

  // Mixed array filters out JWT-like tokens, emails, URLs, empty strings, oversized strings, and duplicates.
  const mixed = JSON.stringify({
    v: 1,
    ids: [
      "valid_1",
      "eyJhbGciOiJIUzI1NiJ9.payload.sig",
      "user@example.test",
      "https://example.test/x",
      "",
      "x".repeat(129),
      null,
      99,
      { entry_id: "nope" },
      "valid_2",
      "valid_1",
    ],
  });
  assert.deepEqual(parseSavedArticleIds(mixed), {
    ids: ["valid_1", "valid_2"],
    valid: true,
  });
  assert.equal(isValidSavedArticleId("eyJ.a.b"), false);
  assert.equal(isValidSavedArticleId("user@example.test"), false);
  assert.equal(isValidSavedArticleId("abc_123-XYZ"), true);

  // Legacy plain array format is also accepted safely.
  assert.deepEqual(parseSavedArticleIds(JSON.stringify(["legacy_1", "bad.id", "legacy_2"])), {
    ids: ["legacy_1", "legacy_2"],
    valid: true,
  });
});

test("quota exceeded, throwing storage, and SSR/non-browser environments degrade safely", () => {
  // SSR / no localStorage in globalThis
  const hadStorage = "localStorage" in globalThis;
  const previousDescriptor = hadStorage
    ? Object.getOwnPropertyDescriptor(globalThis, "localStorage")
    : undefined;
  delete globalThis.localStorage;
  try {
    assert.deepEqual(loadSavedArticleIds(), {
      ids: [],
      available: false,
      recoveredFromCorruption: false,
    });
    assert.deepEqual(saveSavedArticleIds(["entry_1"]), {
      ids: ["entry_1"],
      persisted: false,
    });
  } finally {
    if (previousDescriptor) {
      Object.defineProperty(globalThis, "localStorage", previousDescriptor);
    }
  }

  // SecurityError on localStorage getter
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    get() {
      throw new Error("SecurityError: storage denied");
    },
  });
  try {
    assert.deepEqual(loadSavedArticleIds(), {
      ids: [],
      available: false,
      recoveredFromCorruption: false,
    });
    assert.deepEqual(saveSavedArticleIds(["entry_1"]), {
      ids: ["entry_1"],
      persisted: false,
    });
  } finally {
    delete globalThis.localStorage;
    if (previousDescriptor) {
      Object.defineProperty(globalThis, "localStorage", previousDescriptor);
    }
  }

  // QuotaExceededError on setItem does not throw and preserves normalized IDs for in-memory fallback.
  const quotaStorage = {
    getItem: () => null,
    setItem: () => {
      const err = new Error("QuotaExceededError");
      err.name = "QuotaExceededError";
      throw err;
    },
    removeItem: () => {
      throw new Error("ReadOnly");
    },
  };
  assert.deepEqual(saveSavedArticleIds(["entry_1", "entry_2"], quotaStorage), {
    ids: ["entry_1", "entry_2"],
    persisted: false,
  });
  assert.deepEqual(saveSavedArticleIds([], quotaStorage), {
    ids: [],
    persisted: false,
  });

  // Cap enforcement keeps newest MAX_SAVED_ARTICLES items.
  const many = Array.from({ length: MAX_SAVED_ARTICLES + 10 }, (_, i) => `id_${i}`);
  const store = memoryStorage();
  const written = saveSavedArticleIds(many, store);
  assert.equal(written.persisted, true);
  assert.equal(written.ids.length, MAX_SAVED_ARTICLES);
  assert.equal(written.ids[0], "id_10");
  assert.equal(written.ids.at(-1), `id_${MAX_SAVED_ARTICLES + 9}`);
});

test("deleted/hidden saved IDs and active filters combine safely without crashing or miscounting", () => {
  const cards = [
    { entry_id: "active_1", primary: 4, title: "評価モデル比較" },
    { entry_id: "active_2", primary: 7, title: "クラウド運用事例" },
    { entry_id: "other_3", primary: 4, title: "別の評価記事" },
  ];
  const saved = ["active_1", "deleted_99", "active_2"];

  // Unfiltered complete catalog: deleted_99 is ignored safely and reported as 1 unavailable.
  const unfilteredSaved = filterSavedCards(cards, saved, true);
  assert.deepEqual(unfilteredSaved.map((c) => c.entry_id), ["active_1", "active_2"]);
  assert.deepEqual(
    savedCatalogSummary(saved, { items: cards, total: cards.length, status: "PUBLISHED" }, false),
    {
      complete: true,
      availableIds: ["active_1", "active_2"],
      unavailableCount: 1,
      badgeCount: 2,
    },
  );

  // Filtered view (e.g. lecture_no=4): intersects saved IDs with API-filtered cards without marking active_2 as deleted.
  const lecture4Cards = cards.filter((c) => c.primary === 4);
  const filteredSaved = filterSavedCards(lecture4Cards, saved, true);
  assert.deepEqual(filteredSaved.map((c) => c.entry_id), ["active_1"]);
  assert.deepEqual(
    savedCatalogSummary(saved, { items: lecture4Cards, total: lecture4Cards.length, status: "PUBLISHED" }, true),
    {
      complete: false,
      availableIds: saved,
      unavailableCount: 0,
      badgeCount: 3,
    },
  );

  // Paginated or degraded API status (FAILED/PARTIAL/WITHHELD/PENDING) never drops saved counts.
  assert.deepEqual(
    savedCatalogSummary(saved, { items: cards.slice(0, 1), total: 25, status: "PUBLISHED" }, false),
    { complete: false, availableIds: saved, unavailableCount: 0, badgeCount: 3 },
  );
  for (const status of ["FAILED", "PARTIAL", "WITHHELD", "PENDING"]) {
    assert.deepEqual(
      savedCatalogSummary(saved, { items: [], total: 0, status }, false),
      { complete: false, availableIds: saved, unavailableCount: 0, badgeCount: 3 },
      status,
    );
  }

  // All saved IDs deleted in a healthy complete catalog: empty list, badgeCount 0, no crash.
  assert.deepEqual(filterSavedCards(cards, ["deleted_1", "deleted_2"], true), []);
  assert.deepEqual(
    savedCatalogSummary(["deleted_1", "deleted_2"], { items: cards, total: cards.length, status: "PUBLISHED" }, false),
    { complete: true, availableIds: [], unavailableCount: 2, badgeCount: 0 },
  );
});
