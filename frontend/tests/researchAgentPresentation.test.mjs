import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

import {
  planFocusLabel,
  replanAfterFocus,
  replanBeforeFocus,
  replannedStepOutcomes,
  researchIncompleteStepNotices,
  researchRunStatusLabel,
  researchRunStatusNotice,
  researchRunStatusType,
  researchStepStatusLabel,
  researchStepTitle,
  researchTechnicalNodeErrors,
} from "../src/utils/researchAgentPresentation.ts";

const firstPlan = {
  version: 1,
  topic: "网络流量预测",
  research_question: "比较现有方法与证据局限",
  analysis_dimensions: ["方法", "评价指标"],
  nodes: [],
};

const secondPlan = {
  version: 2,
  topic: "网络流量预测中的方法比较与证据缺口",
  research_question: "补充外部文献并识别未解决问题",
  analysis_dimensions: ["方法", "局限"],
  nodes: [
    {
      id: "dynamic_external_search",
      tool_name: "search_arxiv",
      reason: "本地证据不足",
    },
  ],
};

const decision = {
  old_plan_version: 1,
  new_plan_version: 2,
  reason: "本地证据不足，需要补充外部文献",
  added_nodes: ["dynamic_external_search"],
  accepted: true,
};

test("maps execution tools to researcher-facing research step names", () => {
  assert.equal(
    researchStepTitle("search_local_papers"),
    "检索本地论文库",
  );
  assert.equal(
    researchStepTitle("compare_papers"),
    "比较研究方法",
  );
  assert.equal(
    researchStepTitle("generate_research_outline"),
    "整理研究大纲",
  );
  assert.equal(researchStepStatusLabel("completed"), "已完成");
  assert.equal(researchStepStatusLabel("failed"), "执行失败");
});

test("maps run states to researcher-facing status labels", () => {
  assert.equal(researchRunStatusLabel("completed"), "研究已完成");
  assert.equal(
    researchRunStatusLabel("completed_with_warnings"),
    "研究已完成",
  );
  assert.equal(researchRunStatusLabel("partial"), "研究部分完成");
  assert.equal(researchRunStatusLabel("failed"), "研究未能完成");
  assert.equal(researchRunStatusLabel("running"), "正在研究");
  assert.equal(researchRunStatusLabel("unexpected_state"), "状态未知");
  assert.equal(researchRunStatusType("completed_with_warnings"), "success");
  assert.equal(researchRunStatusType("partial"), "warning");
  assert.equal(researchRunStatusType("failed"), "danger");
});

test("completed_with_warnings keeps the completed outcome while explaining a failed supplement", () => {
  const nodes = [{
    node_key: "external_literature",
    tool_name: "search_arxiv",
    status: "failed",
    error: "arXiv 服务请求过于频繁，请稍后重试。",
    error_output: {
      error: {
        category: "rate_limited",
        code: "ARXIV_RATE_LIMITED",
        message: "arXiv 服务请求过于频繁，请稍后重试。",
        retryable: false,
      },
    },
  }];

  const notice = researchRunStatusNotice({
    status: "completed_with_warnings",
    nodes,
    reportAvailable: true,
    reportGenerationMode: "llm",
  });
  const incomplete = researchIncompleteStepNotices(nodes, true);

  assert.equal(notice?.title, "研究已完成，部分补充步骤未完成");
  assert.match(notice?.description || "", /外部文献补充因服务限流未成功/);
  assert.match(notice?.description || "", /已生成报告仍可查看/);
  assert.equal(incomplete.length, 1);
  assert.equal(incomplete[0].title, "补充外部文献");
  assert.equal(incomplete[0].statusLabel, "执行失败");
  assert.match(incomplete[0].reason, /请求过于频繁/);
  assert.match(incomplete[0].impact, /外部文献补充未成功/);
  assert.match(incomplete[0].impact, /已生成报告仍可查看/);
});

test("completed_with_warnings does not dismiss report-generation problems", () => {
  const notice = researchRunStatusNotice({
    status: "completed_with_warnings",
    nodes: [],
    reportAvailable: true,
    reportGenerationMode: "fallback",
  });
  const unknownCause = researchRunStatusNotice({
    status: "completed_with_warnings",
    nodes: [],
    reportAvailable: true,
    reportGenerationMode: "llm",
  });

  assert.equal(notice?.title, "研究已完成，报告采用降级方式生成");
  assert.match(notice?.description || "", /部分自动归纳或生成环节没有正常使用/);
  assert.equal(
    unknownCause?.title,
    "研究已完成，执行过程中有需要关注的情况",
  );
  assert.match(unknownCause?.description || "", /未正常完成的环节/);
});

test("partial and failed states retain concrete failure reasons", () => {
  const nodes = [{
    node_key: "compare",
    tool_name: "compare_papers",
    status: "failed",
    error: "比较输入绑定失败：MISSING_COMPARE_SOURCES",
    error_output: {
      error: {
        category: "validation_error",
        code: "MISSING_COMPARE_SOURCES",
        message: "比较输入绑定失败：MISSING_COMPARE_SOURCES",
        retryable: false,
      },
    },
  }];

  const partial = researchRunStatusNotice({
    status: "partial",
    nodes,
    reportAvailable: true,
  });
  const failed = researchRunStatusNotice({
    status: "failed",
    nodes,
    reportAvailable: false,
    error: "执行预算耗尽，关键研究步骤未能启动。",
  });

  assert.equal(partial?.title, "研究部分完成");
  assert.match(partial?.description || "", /MISSING_COMPARE_SOURCES/);
  assert.equal(failed?.title, "研究未能完成");
  assert.match(failed?.description || "", /执行预算耗尽/);
  assert.equal(
    researchRunStatusNotice({
      status: "running",
      nodes: [],
      reportAvailable: false,
    }),
    null,
  );
});

test("technical details retain raw node error codes and messages", () => {
  const errors = researchTechnicalNodeErrors([{
    node_key: "external_literature",
    tool_name: "search_arxiv",
    status: "failed",
    error: "arXiv 服务请求过于频繁，请稍后重试。",
    error_output: {
      error: {
        category: "rate_limited",
        code: "ARXIV_RATE_LIMITED",
        message: "arXiv 服务请求过于频繁，请稍后重试。",
        retryable: false,
      },
    },
  }]);

  assert.deepEqual(errors, [{
    nodeKey: "external_literature",
    toolName: "search_arxiv",
    nodeStatus: "failed",
    category: "rate_limited",
    code: "ARXIV_RATE_LIMITED",
    message: "arXiv 服务请求过于频繁，请稍后重试。",
    retryable: false,
  }]);
});

test("persisted and reopened report snapshots produce the same status explanation", () => {
  const persisted = {
    status: "completed_with_warnings",
    reportAvailable: true,
    reportGenerationMode: "llm",
    nodes: [{
      node_key: "external_literature",
      tool_name: "search_arxiv",
      status: "failed",
      error: "arXiv 服务请求过于频繁，请稍后重试。",
      error_output: {
        error: {
          category: "rate_limited",
          code: "ARXIV_RATE_LIMITED",
          message: "arXiv 服务请求过于频繁，请稍后重试。",
          retryable: false,
        },
      },
    }],
  };
  const reopened = JSON.parse(JSON.stringify(persisted));

  assert.deepEqual(
    researchRunStatusNotice(reopened),
    researchRunStatusNotice(persisted),
  );
});

test("explains a replan before and after focus using persisted plan history", () => {
  const history = [
    { version: 1, plan: firstPlan },
    { version: 2, plan: secondPlan },
  ];

  assert.equal(planFocusLabel(firstPlan), "网络流量预测；比较现有方法与证据局限");
  assert.equal(
    replanBeforeFocus(decision, history, secondPlan),
    "网络流量预测；比较现有方法与证据局限",
  );
  assert.equal(
    replanAfterFocus(decision, history, secondPlan),
    "网络流量预测中的方法比较与证据缺口；补充外部文献并识别未解决问题",
  );
});

test("reports only actual added steps and their real execution status", () => {
  const outcomes = replannedStepOutcomes(
    decision,
    [
      {
        node_key: "dynamic_external_search",
        tool_name: "search_arxiv",
        status: "failed",
      },
    ],
    secondPlan,
  );

  assert.deepEqual(outcomes, [
    {
      nodeKey: "dynamic_external_search",
      title: "补充外部文献",
      status: "failed",
      statusLabel: "执行失败",
    },
  ]);
});

test("a rejected replan is not presented as an applied research change", () => {
  const rejected = {
    old_plan_version: 1,
    new_plan_version: null,
    reason: "现有证据已经足够",
    added_nodes: [],
    accepted: false,
  };
  const history = [{ version: 1, plan: firstPlan }];

  assert.equal(
    replanAfterFocus(rejected, history, firstPlan),
    "未应用新计划，继续沿用计划 v1",
  );
  assert.deepEqual(replannedStepOutcomes(rejected, [], firstPlan), []);
});

test("the workspace keeps researcher-facing findings ahead of collapsed technical details", async () => {
  const [view, timeline] = await Promise.all([
    readFile(
      new URL("../src/views/ResearchAgentView.vue", import.meta.url),
      "utf8",
    ),
    readFile(
      new URL(
        "../src/components/research-agent/ResearchProcessTimeline.vue",
        import.meta.url,
      ),
      "utf8",
    ),
  ]);

  assert.ok(view.indexOf("<ResearchReportPanel") < view.indexOf("<ResearchProcessTimeline"));
  assert.ok(
    view.indexOf("<ResearchProcessTimeline")
      < view.indexOf("<details class=\"page-card advanced-details\">"),
  );
  assert.doesNotMatch(
    view,
    /<details class="page-card advanced-details"\s+open/,
  );
  assert.match(view, /Planner 与计划版本/);
  assert.match(view, /Binding 校验/);
  assert.match(view, /Worker 租约/);
  assert.match(view, /run\.plan_history/);
  assert.match(view, /run\.tool_calls/);
  assert.match(view, /run\.recoveries/);
  assert.match(view, /currentRunStatusLabel/);
  assert.match(view, /researchRunStatusNotice/);
  assert.match(view, /原始运行状态/);
  assert.match(view, /\{\{\s*run\.status\s*\}\}/);
  assert.match(view, /technicalNodeErrors/);
  assert.match(view, /error\.code/);
  assert.doesNotMatch(view, /完成（有警告）/);

  assert.match(timeline, /为什么调整/);
  assert.match(timeline, /调整前的研究重点/);
  assert.match(timeline, /调整后的研究重点/);
  assert.match(timeline, /调整后推进了什么/);
  assert.match(timeline, /生成最终研究报告/);
  assert.match(timeline, /runStatus === "completed_with_warnings"/);
  assert.match(timeline, /部分补充步骤未完成/);
  assert.match(timeline, /对研究结果的影响/);
});
