import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

import {
  countIncludedReportPapers,
  loadResearchAgentReport,
  renderResearchReportMarkdown,
} from "../src/utils/researchAgentReport.ts";

function reportFor(status) {
  return {
    run_id: "run-report",
    status,
    valid_source_count: 2,
    report: {
      report: {
        title: "最终研究报告",
        executive_summary: "报告摘要",
        sections: [
          {
            heading: "研究结论",
            content: "**关键结论**与可追溯证据。",
            citation_ids: ["S1", "S2"],
            claim_kind: "paper_evidence",
            evidence_status: "verified",
          },
        ],
        limitations: "测试局限",
      },
      markdown: "# 最终研究报告\n\n**关键结论**与可追溯证据。",
      sources: [
        {
          source_id: "S1",
          title: "来源论文",
          evidence_status: "verified",
        },
      ],
      evidence_quality: {
        missing: [{ description: "arXiv 节点失败", status: "failed" }],
      },
      generation_mode: "llm",
    },
    created_at: "2026-12-20T04:36:39",
  };
}

for (const status of [
  "completed",
  "completed_with_warnings",
  "partial",
]) {
  test(`${status} + report_available=true loads the complete report body`, async () => {
    const states = [];
    let calls = 0;
    const persisted = reportFor(status);

    const result = await loadResearchAgentReport({
      reportAvailable: true,
      fetchReport: async () => {
        calls += 1;
        return persisted;
      },
      formatError: () => "unexpected error",
      onStateChange: (snapshot) => states.push(snapshot.state),
    });

    assert.equal(calls, 1);
    assert.deepEqual(states, ["loading", "loaded"]);
    assert.equal(result.state, "loaded");
    assert.equal(result.requestIssued, true);
    assert.equal(result.report?.report.report?.title, "最终研究报告");
    assert.equal(
      result.report?.report.report?.sections[0].content,
      "**关键结论**与可追溯证据。",
    );
    assert.equal(result.report?.report.sources.length, 1);
    assert.equal(result.report?.report.evidence_quality.missing.length, 1);
  });
}

test("report_available=false does not request a report", async () => {
  const states = [];
  let calls = 0;

  const result = await loadResearchAgentReport({
    reportAvailable: false,
    fetchReport: async () => {
      calls += 1;
      return reportFor("completed");
    },
    formatError: () => "unexpected error",
    onStateChange: (snapshot) => states.push(snapshot),
  });

  assert.equal(calls, 0);
  assert.deepEqual(states.map((item) => item.state), ["unavailable"]);
  assert.equal(result.state, "unavailable");
  assert.equal(result.requestIssued, false);
  assert.equal(result.error, "");
});

test("a failed report request remains an error and does not become unavailable", async () => {
  const states = [];

  const result = await loadResearchAgentReport({
    reportAvailable: true,
    fetchReport: async () => {
      throw new Error("503 backend unavailable");
    },
    formatError: (cause) => `最终研究报告读取失败：${cause.message}`,
    onStateChange: (snapshot) => states.push(snapshot.state),
  });

  assert.deepEqual(states, ["loading", "error"]);
  assert.equal(result.state, "error");
  assert.equal(result.requestIssued, true);
  assert.equal(result.report, null);
  assert.match(result.error, /最终研究报告读取失败/);
  assert.notEqual(result.state, "unavailable");
});

test("the loading state is emitted before a pending report request settles", async () => {
  const states = [];
  let resolveReport;
  const pending = loadResearchAgentReport({
    reportAvailable: true,
    fetchReport: () => new Promise((resolve) => {
      resolveReport = resolve;
    }),
    formatError: () => "unexpected error",
    onStateChange: (snapshot) => states.push(snapshot.state),
  });

  assert.deepEqual(states, ["loading"]);
  resolveReport(reportFor("completed_with_warnings"));
  const result = await pending;

  assert.deepEqual(states, ["loading", "loaded"]);
  assert.equal(result.state, "loaded");
});

test("reopening a completed-with-warnings historical run renders its report body", async () => {
  const reopenedRun = {
    run_id: "historical-run",
    status: "completed_with_warnings",
    report_available: true,
  };
  const result = await loadResearchAgentReport({
    reportAvailable: reopenedRun.report_available,
    fetchReport: async () => reportFor(reopenedRun.status),
    formatError: () => "unexpected error",
  });

  const firstSection = result.report?.report.report?.sections[0];
  assert.equal(result.state, "loaded");
  assert.ok(firstSection);
  assert.match(
    renderResearchReportMarkdown(firstSection.content),
    /<strong>关键结论<\/strong>/,
  );
  assert.equal(firstSection.citation_ids.includes("S1"), true);
  assert.equal(result.report?.report.sources.length, 1);
  assert.equal(result.report?.report.evidence_quality.missing.length, 1);
});

test("chapter content is rendered as Markdown", () => {
  const rendered = renderResearchReportMarkdown(
    "## 章节标题\n\n**关键结论**\n\n- S1\n- S2",
  );

  assert.match(rendered, /<h2>章节标题<\/h2>/);
  assert.match(rendered, /<strong>关键结论<\/strong>/);
  assert.match(rendered, /<li>S1<\/li>/);
});

test("included paper counts use unique final-report source identities", () => {
  assert.equal(
    countIncludedReportPapers([
      { source_type: "local_full_text", paper_id: 15 },
      { source_type: "local_full_text", paper_id: 15 },
      { source_type: "local_full_text", paper_id: 16 },
      { source_type: "external_arxiv_abstract", arxiv_id: "2601.00001" },
    ]),
    3,
  );
  assert.equal(
    countIncludedReportPapers([
      { source_type: "external_arxiv_abstract", arxiv_id: "2601.00001" },
      { source_type: "external_arxiv_abstract", arxiv_id: "2601.00001" },
    ]),
    1,
  );
  assert.equal(countIncludedReportPapers([]), 0);
  assert.equal(
    countIncludedReportPapers([{ source_type: "unknown" }]),
    null,
  );
});

test("the research agent workspace loads reports and renders states and body", async () => {
  const viewUrl = new URL(
    "../src/views/ResearchAgentView.vue",
    import.meta.url,
  );
  const source = await readFile(viewUrl, "utf8");
  const reportUrl = new URL(
    "../src/components/research-agent/ResearchReportPanel.vue",
    import.meta.url,
  );
  const reportSource = await readFile(reportUrl, "utf8");

  assert.match(source, /currentRun\.report_available === true/);
  assert.match(source, /await loadReport\(runId\)/);
  assert.doesNotMatch(
    source,
    /if \(run\.value\.status === "completed"\)\s*\{\s*await loadReport/,
  );
  assert.match(source, /本次运行没有可用的最终报告/);
  assert.match(source, /<ResearchReportPanel/);
  assert.match(source, /<ResearchProcessTimeline/);
  assert.ok(
    source.indexOf("<ResearchReportPanel")
      < source.indexOf("<ResearchProcessTimeline"),
  );
  assert.ok(
    source.indexOf("<ResearchProcessTimeline")
      < source.indexOf("<details class=\"page-card advanced-details\">"),
  );
  assert.match(source, /实际纳入论文/);
  assert.match(source, /报告采用的有效证据/);
  assert.match(source, /<details class="page-card advanced-details">/);
  assert.doesNotMatch(
    source,
    /<details class="page-card advanced-details"\s+open/,
  );

  assert.match(reportSource, /loadState === 'loading'/);
  assert.match(reportSource, /loadState === 'error'/);
  assert.match(reportSource, /loadState === 'unavailable'/);
  assert.match(reportSource, /最终研究报告加载失败/);
  assert.match(
    reportSource,
    /v-html="renderResearchReportMarkdown\(section\.content\)"/,
  );
  assert.match(reportSource, /report\.report\.report\?\.title/);
  assert.match(reportSource, /section\.citation_ids\.join/);
  assert.match(reportSource, /report\.report\.sources/);
  assert.match(reportSource, /report\.report\.evidence_quality\?\.missing/);
});
