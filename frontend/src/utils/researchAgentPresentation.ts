export interface PresentationPlanNode {
  id: string;
  tool_name: string;
  reason?: string;
}

export interface PresentationPlan {
  version: number;
  topic: string;
  research_question: string;
  analysis_dimensions: string[];
  nodes: PresentationPlanNode[];
}

export interface PresentationPlanHistoryEntry {
  version: number | null;
  plan: PresentationPlan | null;
}

export interface PresentationReplanDecision {
  old_plan_version: number;
  new_plan_version: number | null;
  reason: string;
  added_nodes: string[];
  accepted: boolean;
}

export interface PresentationNodeState {
  node_key: string;
  tool_name: string | null;
  status: string;
}

export interface PresentationRunNode extends PresentationNodeState {
  error?: string | null;
  error_output?: {
    error: {
      category: string;
      code: string;
      message: string;
      retryable?: boolean;
    };
  } | null;
  structured_output?: {
    output: {
      error: {
        category: string;
        code: string;
        message: string;
        retryable?: boolean;
      } | null;
    };
  } | null;
  strategy_decision?: {
    strategy: string;
    reason: string;
    outcome: string;
    error_category: string | null;
  } | null;
}

export type ResearchRunStatusTone =
  | "success"
  | "warning"
  | "danger"
  | "info";

export interface ResearchRunStatusNotice {
  tone: Exclude<ResearchRunStatusTone, "success">;
  title: string;
  description: string;
}

export interface ResearchIncompleteStepNotice {
  nodeKey: string;
  toolName: string | null;
  title: string;
  status: string;
  statusLabel: string;
  reason: string;
  impact: string;
}

export interface ResearchTechnicalNodeError {
  nodeKey: string;
  toolName: string | null;
  nodeStatus: string;
  category: string | null;
  code: string | null;
  message: string;
  retryable: boolean | null;
}

export interface ReplannedStepOutcome {
  nodeKey: string;
  title: string;
  status: string;
  statusLabel: string;
}

const STEP_TITLES: Record<string, string> = {
  inspect_local_library: "了解本地论文库",
  search_local_papers: "检索本地论文库",
  search_arxiv: "补充外部文献",
  compare_papers: "比较研究方法",
  analyze_paper_evidence: "分析关键证据",
  explore_research_gaps: "探索研究空白",
  explore_knowledge_graph: "探索知识图谱",
  compare_knowledge_methods: "比较研究方法",
  find_knowledge_path: "追踪知识关系",
  get_citation_graph: "分析引用关系",
  get_paper_structure: "阅读论文结构",
  get_verifiable_references: "核验参考文献",
  generate_research_outline: "整理研究大纲",
};

const STATUS_LABELS: Record<string, string> = {
  draft: "计划草案",
  pending: "等待执行",
  running: "正在执行",
  retry: "准备重试",
  completed: "已完成",
  completed_with_warnings: "已完成",
  partial: "部分完成",
  failed: "执行失败",
  cancelled: "已取消",
  skipped: "已跳过",
  blocked: "依赖未满足",
  interrupted: "执行中断",
  not_started: "尚未执行",
};

const RUN_STATUS_LABELS: Record<string, string> = {
  ...STATUS_LABELS,
  running: "正在研究",
  completed: "研究已完成",
  completed_with_warnings: "研究已完成",
  partial: "研究部分完成",
  failed: "研究未能完成",
  cancelling: "正在取消研究",
};

const INCOMPLETE_STEP_STATUSES = new Set([
  "failed",
  "skipped",
  "blocked",
  "interrupted",
]);

export function researchStepTitle(
  toolName: string | null | undefined,
): string {
  if (!toolName) return "执行研究步骤";
  return STEP_TITLES[toolName] || "执行研究步骤";
}

export function researchStepStatusLabel(status: string): string {
  return STATUS_LABELS[status] || status;
}

export function researchRunStatusLabel(status: string): string {
  return RUN_STATUS_LABELS[status] || "状态未知";
}

export function researchRunStatusType(
  status: string,
): ResearchRunStatusTone {
  if (status === "completed" || status === "completed_with_warnings") {
    return "success";
  }
  if (status === "partial") return "warning";
  if (status === "failed") return "danger";
  if (
    status === "running"
    || status === "pending"
    || status === "retry"
    || status === "cancelling"
  ) {
    return "warning";
  }
  return "info";
}

function structuredNodeError(
  node: PresentationRunNode,
): NonNullable<PresentationRunNode["error_output"]>["error"] | null {
  return (
    node.error_output?.error
    || node.structured_output?.output.error
    || null
  );
}

function isRateLimitedNode(node: PresentationRunNode): boolean {
  const error = structuredNodeError(node);
  const category = (
    error?.category
    || node.strategy_decision?.error_category
    || ""
  ).toLowerCase();
  const detail = [
    error?.code,
    error?.message,
    node.error,
  ].filter(Boolean).join(" ");
  return (
    category === "rate_limited"
    || /RATE_LIMIT|RATE_LIMITED/i.test(detail)
    || detail.includes("限流")
  );
}

function incompleteStepImpact(
  node: PresentationRunNode,
  reportAvailable: boolean,
): string {
  const externalRateLimit = (
    node.tool_name === "search_arxiv"
    && isRateLimitedNode(node)
  );
  if (externalRateLimit) {
    return reportAvailable
      ? "外部文献补充未成功；已完成步骤和已生成报告仍可查看，但报告可能缺少外部文献的补充证据。"
      : "外部文献补充未成功；已完成步骤的记录仍保留，最终报告是否可用以报告区域为准。";
  }
  if (isRateLimitedNode(node)) {
    return reportAvailable
      ? "外部服务限流导致该步骤未完成；相关补充内容未纳入本次报告，已完成步骤和已生成报告仍可查看。"
      : "外部服务限流导致该步骤未完成；相关补充内容未计入本次研究，最终报告是否可用以报告区域为准。";
  }
  if (node.status === "skipped") {
    return reportAvailable
      ? "该步骤按执行策略跳过，其结果未纳入本次报告；已完成步骤、已记录证据和报告正文仍单独保留。"
      : "该步骤按执行策略跳过，其结果未计入本次研究；最终报告是否可用以报告区域为准。";
  }
  if (node.status === "blocked") {
    return reportAvailable
      ? "该步骤因前置依赖未满足而没有执行，其结果未纳入本次报告；已完成步骤和已生成报告仍可查看。"
      : "该步骤因前置依赖未满足而没有执行；已完成步骤的记录仍保留，最终报告是否可用以报告区域为准。";
  }
  if (node.status === "interrupted") {
    return reportAvailable
      ? "该步骤执行被中断，后续结果未纳入本次报告；已完成步骤和已生成报告仍可查看。"
      : "该步骤执行被中断，后续结果未计入本次研究；最终报告是否可用以报告区域为准。";
  }
  return reportAvailable
    ? "该步骤未完成，其可补充的内容未纳入本次报告；已完成步骤、已记录证据和已生成报告仍可查看，具体结论范围以报告中的证据局限为准。"
    : "该步骤未完成，其可补充的内容未计入本次研究；最终报告是否可用以报告区域为准。";
}

export function researchIncompleteStepNotices(
  nodes: PresentationRunNode[],
  reportAvailable: boolean,
): ResearchIncompleteStepNotice[] {
  return nodes
    .filter((node) => INCOMPLETE_STEP_STATUSES.has(node.status))
    .map((node) => {
      const error = structuredNodeError(node);
      const reason = (
        node.error
        || error?.message
        || node.strategy_decision?.reason
        || "本次执行记录未提供更具体的未完成原因"
      ).trim();
      return {
        nodeKey: node.node_key,
        toolName: node.tool_name,
        title: researchStepTitle(node.tool_name),
        status: node.status,
        statusLabel: researchStepStatusLabel(node.status),
        reason,
        impact: incompleteStepImpact(node, reportAvailable),
      };
    });
}

export function researchRunStatusNotice(input: {
  status: string;
  nodes: PresentationRunNode[];
  reportAvailable: boolean;
  reportGenerationMode?: string | null;
  error?: string | null;
}): ResearchRunStatusNotice | null {
  const incompleteSteps = researchIncompleteStepNotices(
    input.nodes,
    input.reportAvailable,
  );
  const runError = input.error?.trim() || "";
  if (input.status === "completed_with_warnings") {
    if (incompleteSteps.length) {
      const hasExternalRateLimit = input.nodes.some((node) =>
        node.tool_name === "search_arxiv" && isRateLimitedNode(node)
      );
      const supplementExplanation = hasExternalRateLimit
        ? "其中，外部文献补充因服务限流未成功；已完成的研究与已生成报告仍可查看，但可能缺少一部分外部文献证据。"
        : "这些情况可能缩小补充证据的覆盖范围，具体影响以每一步的说明为准。";
      return {
        tone: "warning",
        title: "研究已完成，部分补充步骤未完成",
        description: `共有 ${incompleteSteps.length} 个步骤未按计划完成。${supplementExplanation} 详细原因与影响见研究过程。`,
      };
    }
    if (input.reportGenerationMode === "fallback") {
      return {
        tone: "warning",
        title: "研究已完成，报告采用降级方式生成",
        description: "最终报告与已记录证据仍可查看，但部分自动归纳或生成环节没有正常使用；具体原因保留在高级技术详情中。",
      };
    }
    return {
      tone: "warning",
      title: "研究已完成，执行过程中有需要关注的情况",
      description: "最终报告与已完成步骤仍然保留，但本次执行记录了未正常完成的环节；请结合研究过程、报告局限和高级技术详情判断结论范围。",
    };
  }

  if (input.status === "partial") {
    const firstReason = runError || incompleteSteps[0]?.reason;
    return {
      tone: "warning",
      title: "研究部分完成",
      description: firstReason
        ? `现有研究记录与证据已保留，但仍有步骤未完成。原因：${firstReason}。相关影响见研究过程。`
        : "现有研究记录与证据已保留，但仍有步骤未完成；具体原因和影响可在研究过程与高级技术详情中查看。",
    };
  }

  if (input.status === "failed") {
    return {
      tone: "danger",
      title: "研究未能完成",
      description: runError
        ? `运行记录给出的失败原因：${runError}`
        : incompleteSteps[0]?.reason
          ? `首个未完成步骤的原因：${incompleteSteps[0].reason}。详细信息见研究过程。`
          : "执行记录未提供更具体的失败原因；请查看研究过程与高级技术详情中的原始错误信息。",
    };
  }

  return null;
}

export function researchTechnicalNodeErrors(
  nodes: PresentationRunNode[],
): ResearchTechnicalNodeError[] {
  return nodes.flatMap((node) => {
    const error = structuredNodeError(node);
    const message = (node.error || error?.message || "").trim();
    if (!error && !message) return [];
    return [{
      nodeKey: node.node_key,
      toolName: node.tool_name,
      nodeStatus: node.status,
      category: error?.category || node.strategy_decision?.error_category || null,
      code: error?.code || null,
      message: message || "本次执行记录未提供错误说明",
      retryable: error?.retryable ?? null,
    }];
  });
}

export function planFocusLabel(plan: PresentationPlan | null): string {
  if (!plan) return "计划重点尚未记录";
  const focus = [plan.topic, plan.research_question]
    .map((value) => value?.trim())
    .filter(Boolean);
  return focus.length ? focus.join("；") : "计划未记录具体研究重点";
}

function planForVersion(
  version: number | null,
  history: PresentationPlanHistoryEntry[],
  currentPlan: PresentationPlan | null,
): PresentationPlan | null {
  if (version === null) return null;
  const historyPlan = history.find(
    (entry) => entry.version === version && entry.plan,
  )?.plan;
  if (historyPlan) return historyPlan;
  return currentPlan?.version === version ? currentPlan : null;
}

export function replanBeforeFocus(
  decision: PresentationReplanDecision,
  history: PresentationPlanHistoryEntry[],
  currentPlan: PresentationPlan | null,
): string {
  const before = planForVersion(
    decision.old_plan_version,
    history,
    currentPlan,
  );
  return before
    ? planFocusLabel(before)
    : `计划 v${decision.old_plan_version} 的详细重点未保存`;
}

export function replanAfterFocus(
  decision: PresentationReplanDecision,
  history: PresentationPlanHistoryEntry[],
  currentPlan: PresentationPlan | null,
): string {
  if (!decision.accepted || decision.new_plan_version === null) {
    return `未应用新计划，继续沿用计划 v${decision.old_plan_version}`;
  }
  const after = planForVersion(
    decision.new_plan_version,
    history,
    currentPlan,
  );
  return after
    ? planFocusLabel(after)
    : `计划 v${decision.new_plan_version} 的详细重点未保存`;
}

export function replannedStepOutcomes(
  decision: PresentationReplanDecision,
  nodes: PresentationNodeState[],
  currentPlan: PresentationPlan | null,
): ReplannedStepOutcome[] {
  if (!decision.accepted) return [];
  return decision.added_nodes.map((nodeKey) => {
    const actualNode = nodes.find((node) => node.node_key === nodeKey);
    const plannedNode = currentPlan?.nodes.find(
      (node) => node.id === nodeKey,
    );
    const status = actualNode?.status || "not_started";
    return {
      nodeKey,
      title: researchStepTitle(
        actualNode?.tool_name || plannedNode?.tool_name,
      ),
      status,
      statusLabel: researchStepStatusLabel(status),
    };
  });
}
