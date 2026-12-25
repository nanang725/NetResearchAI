export const SEARCH_HISTORY_STORAGE_KEY = "netresearch-search-history";
export const MAX_SEARCH_HISTORY_ITEMS = 20;

export type SearchHistoryStorage = Pick<Storage, "getItem" | "setItem">;

function browserStorage(): SearchHistoryStorage | null {
  try {
    if (typeof window === "undefined") return null;
    return window.localStorage;
  } catch {
    return null;
  }
}

function saveSearchHistory(
  history: string[],
  storage: SearchHistoryStorage | null,
): void {
  if (!storage) return;
  try {
    storage.setItem(SEARCH_HISTORY_STORAGE_KEY, JSON.stringify(history));
  } catch {
    // Storage can be disabled or full; the current search must still work.
  }
}

export function loadSearchHistory(
  storage: SearchHistoryStorage | null = browserStorage(),
): string[] {
  if (!storage) return [];
  try {
    const raw = storage.getItem(SEARCH_HISTORY_STORAGE_KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];

    const seen = new Set<string>();
    const history: string[] = [];
    for (const item of parsed) {
      if (typeof item !== "string") continue;
      const normalized = item.trim();
      if (!normalized || seen.has(normalized)) continue;
      seen.add(normalized);
      history.push(normalized);
      if (history.length >= MAX_SEARCH_HISTORY_ITEMS) break;
    }
    return history;
  } catch {
    return [];
  }
}

export function addSearchHistoryItem(
  history: string[],
  query: string,
  storage: SearchHistoryStorage | null = browserStorage(),
): string[] {
  const normalized = query.trim();
  if (!normalized) return history.slice(0, MAX_SEARCH_HISTORY_ITEMS);

  const next = [
    normalized,
    ...history.filter((item) => item !== normalized),
  ].slice(0, MAX_SEARCH_HISTORY_ITEMS);
  saveSearchHistory(next, storage);
  return next;
}

export function removeSearchHistoryItem(
  history: string[],
  query: string,
  storage: SearchHistoryStorage | null = browserStorage(),
): string[] {
  const next = history.filter((item) => item !== query);
  saveSearchHistory(next, storage);
  return next;
}

export function clearSearchHistory(
  storage: SearchHistoryStorage | null = browserStorage(),
): string[] {
  saveSearchHistory([], storage);
  return [];
}
