export interface SearchHighlightSegment {
  text: string;
  highlighted: boolean;
}

const KEYWORD_SEPARATOR = /\s+/u;

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export function splitSearchKeywords(query: string): string[] {
  const seen = new Set<string>();
  const keywords: string[] = [];

  for (const keyword of query.trim().split(KEYWORD_SEPARATOR)) {
    const normalized = keyword.trim();
    const identity = normalized.toLocaleLowerCase();
    if (!normalized || seen.has(identity)) continue;
    seen.add(identity);
    keywords.push(normalized);
  }

  // Prefer the longest literal when keywords overlap, such as "C" and "C++".
  return keywords.sort((left, right) => right.length - left.length);
}

export function highlightSearchText(
  text: string,
  query: string,
): SearchHighlightSegment[] {
  if (!text) return [];

  const keywords = splitSearchKeywords(query);
  if (!keywords.length) return [{ text, highlighted: false }];

  const pattern = new RegExp(
    keywords.map(escapeRegExp).join("|"),
    "giu",
  );
  const segments: SearchHighlightSegment[] = [];
  let cursor = 0;

  for (const match of text.matchAll(pattern)) {
    const start = match.index;
    if (start > cursor) {
      segments.push({
        text: text.slice(cursor, start),
        highlighted: false,
      });
    }
    segments.push({
      text: match[0],
      highlighted: true,
    });
    cursor = start + match[0].length;
  }

  if (cursor < text.length) {
    segments.push({
      text: text.slice(cursor),
      highlighted: false,
    });
  }

  return segments.length ? segments : [{ text, highlighted: false }];
}
