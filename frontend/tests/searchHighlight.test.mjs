import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import {
  highlightSearchText,
  splitSearchKeywords,
} from "../src/utils/searchHighlight.ts";

function highlightedTexts(segments) {
  return segments
    .filter((segment) => segment.highlighted)
    .map((segment) => segment.text);
}

test("highlights a single keyword without changing the source text", () => {
  const text = "Retrieval systems use retrieval augmentation.";
  const segments = highlightSearchText(text, "retrieval");

  assert.deepEqual(highlightedTexts(segments), ["Retrieval", "retrieval"]);
  assert.equal(segments.map((segment) => segment.text).join(""), text);
});

test("supports multiple keywords entered with whitespace", () => {
  assert.deepEqual(
    splitSearchKeywords("BM25 BGE-M3 BM25 RRF"),
    ["BGE-M3", "BM25", "RRF"],
  );
  const segments = highlightSearchText(
    "BM25 and BGE-M3 are combined by RRF for hybrid retrieval.",
    "BM25 BGE-M3 RRF",
  );

  assert.deepEqual(highlightedTexts(segments), ["BM25", "BGE-M3", "RRF"]);
});

test("treats regular expression metacharacters as literal text", () => {
  const text = "Use C++ (beta) with [a-z]+ and $price.";
  const segments = highlightSearchText(text, "C++ (beta) [a-z]+ $price.");

  assert.deepEqual(
    highlightedTexts(segments),
    ["C++", "(beta)", "[a-z]+", "$price."],
  );
  assert.equal(segments.map((segment) => segment.text).join(""), text);
});

test("returns the original text as plain content when nothing matches", () => {
  const text = "Transformer attention and retrieval augmented generation";

  assert.deepEqual(
    highlightSearchText(text, "semantic similarity"),
    [{ text, highlighted: false }],
  );
  assert.deepEqual(
    highlightSearchText(text, "   "),
    [{ text, highlighted: false }],
  );
});

test("keeps HTML special characters as source text for safe Vue interpolation", () => {
  const text = '<script>alert("search")</script> & <b>search</b>';
  const segments = highlightSearchText(text, "search");

  assert.equal(segments.map((segment) => segment.text).join(""), text);
  assert.deepEqual(highlightedTexts(segments), ["search", "search"]);

  const viewSource = readFileSync(
    new URL("../src/views/SearchView.vue", import.meta.url),
    "utf8",
  );
  assert.doesNotMatch(viewSource, /v-html|innerHTML/);
  assert.match(viewSource, /segment\.text/);
});

test("updates highlighted segments when the current search query changes", () => {
  const text = "TCP congestion control with BBR improves throughput.";
  const firstQuery = highlightSearchText(text, "TCP BBR");
  const updatedQuery = highlightSearchText(text, "throughput");

  assert.deepEqual(highlightedTexts(firstQuery), ["TCP", "BBR"]);
  assert.deepEqual(highlightedTexts(updatedQuery), ["throughput"]);
  assert.equal(
    firstQuery.map((segment) => segment.text).join(""),
    text,
  );
  assert.equal(
    updatedQuery.map((segment) => segment.text).join(""),
    text,
  );

  const viewSource = readFileSync(
    new URL("../src/views/SearchView.vue", import.meta.url),
    "utf8",
  );
  assert.match(viewSource, /highlightSegments\(item\.paper_title\)/);
  assert.match(viewSource, /highlightSegments\(item\.text\)/);
  assert.match(
    viewSource,
    /return highlightSearchText\(text, query\.value\)/,
  );
});

test("defines separate light and dark highlight colors", () => {
  const viewSource = readFileSync(
    new URL("../src/views/SearchView.vue", import.meta.url),
    "utf8",
  );
  assert.match(
    viewSource,
    /\.search-page\s*\{[\s\S]*?--search-highlight-bg:\s*rgba\(/,
  );
  assert.match(
    viewSource,
    /:global\(html\.dark\) \.search-page[\s\S]*?--search-highlight-bg:\s*rgba\(/,
  );
  assert.match(viewSource, /background:\s*var\(--search-highlight-bg\)/);
  assert.match(viewSource, /font-weight:\s*700/);
});
