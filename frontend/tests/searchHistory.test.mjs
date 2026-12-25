import assert from "node:assert/strict";
import test from "node:test";

import {
  MAX_SEARCH_HISTORY_ITEMS,
  SEARCH_HISTORY_STORAGE_KEY,
  addSearchHistoryItem,
  clearSearchHistory,
  loadSearchHistory,
  removeSearchHistoryItem,
} from "../src/utils/searchHistory.ts";

function memoryStorage() {
  const values = new Map();
  return {
    getItem(key) {
      return values.has(key) ? values.get(key) : null;
    },
    setItem(key, value) {
      values.set(key, String(value));
    },
  };
}

test("saves newest searches first, deduplicates them, and keeps at most 20", () => {
  const storage = memoryStorage();
  let history = [];
  for (let index = 1; index <= 25; index += 1) {
    history = addSearchHistoryItem(history, `  query ${index}  `, storage);
  }

  assert.equal(history.length, MAX_SEARCH_HISTORY_ITEMS);
  assert.equal(history[0], "query 25");
  assert.equal(history.at(-1), "query 6");

  history = addSearchHistoryItem(history, "query 12", storage);
  assert.equal(history[0], "query 12");
  assert.equal(history.filter((item) => item === "query 12").length, 1);
  assert.deepEqual(
    loadSearchHistory(storage),
    history,
  );
  assert.ok(storage.getItem(SEARCH_HISTORY_STORAGE_KEY));
});

test("ignores empty, malformed, or incompatible stored history", () => {
  const storage = memoryStorage();
  assert.deepEqual(loadSearchHistory(storage), []);

  storage.setItem(SEARCH_HISTORY_STORAGE_KEY, "{not-json");
  assert.deepEqual(loadSearchHistory(storage), []);

  storage.setItem(
    SEARCH_HISTORY_STORAGE_KEY,
    JSON.stringify(["  TCP  ", "", null, 7, "TCP"]),
  );
  assert.deepEqual(loadSearchHistory(storage), ["TCP"]);
});

test("supports removing one search and clearing all history", () => {
  const storage = memoryStorage();
  storage.setItem(
    SEARCH_HISTORY_STORAGE_KEY,
    JSON.stringify(["BBR", "CUBIC", "Reno"]),
  );

  assert.deepEqual(
    removeSearchHistoryItem(loadSearchHistory(storage), "CUBIC", storage),
    ["BBR", "Reno"],
  );
  assert.deepEqual(clearSearchHistory(storage), []);
  assert.deepEqual(loadSearchHistory(storage), []);
});

test("continues searching when localStorage is unavailable", () => {
  const unavailable = {
    getItem() {
      throw new Error("storage blocked");
    },
    setItem() {
      throw new Error("storage blocked");
    },
  };

  assert.deepEqual(loadSearchHistory(unavailable), []);
  const history = addSearchHistoryItem([], "TCP congestion", unavailable);
  assert.deepEqual(history, ["TCP congestion"]);
  assert.doesNotThrow(() =>
    removeSearchHistoryItem(history, "TCP congestion", unavailable),
  );
  assert.doesNotThrow(() => clearSearchHistory(unavailable));
});
