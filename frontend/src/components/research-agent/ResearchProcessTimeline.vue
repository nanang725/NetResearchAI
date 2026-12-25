<template>
  <section class="page-card research-process">
    <div class="section-heading">
      <div>
        <p class="eyebrow">研究过程</p>
        <h3>本次研究如何推进</h3>
        <p class="muted">
          下列步骤均来自本次真实执行记录；未执行的步骤不会显示为已完成。
        </p>
      </div>
      <div class="process-counts">
        <el-tag effect="plain">{{ totalStepCount }} 个已记录步骤</el-tag>
        <el-tag type="success" effect="plain">
          {{ completedStepCount }} 个已完成
        </el-tag>
        <el-tag
          v-if="incompleteStepCount"
          type="warning"
          effect="plain"
        >
          {{ incompleteStepCount }} 个未完成
        </el-tag>
      </div>
    </div>

    <div
      v-if="incompleteNotices.length"
      class="incomplete-notices"
      :class="{ supplemental: runStatus === 'completed_with_warnings' }"
    >
      <div>
        <strong>{{ incompleteHeading }}</strong>
        <p>{{ incompleteExplanation }}</p>
      </div>
      <ul class="incomplete-step-index">
        <li
          v-for="notice in incompleteNotices"
          :key="notice.nodeKey"
        >
          <span>{{ notice.title }}</span>
          <el-tag
            size="small"
            :type="nodeStatusType(notice.status)"
          >
            {{ notice.statusLabel }}
          </el-tag>
        </li>
      </ul>
    </div>

    <div v-if="replanItems.length" class="replan-section">
      <div class="section-heading compact">
        <div>
          <p class="eyebrow">研究路线调整</p>
          <h4>为什么调整研究计划</h4>
        </div>
      </div>
      <div class="replan-list">
        <article
          v-for="item in replanItems"
          :key="`${item.decision.old_plan_version}-${item.decision.created_at}`"
          class="replan-card"
        >
          <header>
            <div>
              <strong>
                计划 v{{ item.decision.old_plan_version }}
                <span aria-hidden="true">→</span>
                {{
                  item.decision.new_plan_version === null
                    ? "未生成新计划"
                    : `v${item.decision.new_plan_version}`
                }}
              </strong>
              <p class="muted">{{ formatTime(item.decision.created_at) }}</p>
            </div>
            <el-tag :type="item.decision.accepted ? 'success' : 'warning'">
              {{ item.decision.accepted ? "已应用调整" : "未应用调整" }}
            </el-tag>
          </header>

          <dl class="replan-details">
            <div>
              <dt>为什么调整</dt>
              <dd>{{ item.decision.reason || "本次记录未提供调整原因" }}</dd>
            </div>
            <div>
              <dt>调整前的研究重点</dt>
              <dd>{{ item.beforeFocus }}</dd>
            </div>
            <div>
              <dt>调整后的研究重点</dt>
              <dd>{{ item.afterFocus }}</dd>
            </div>
            <div>
              <dt>调整后推进了什么</dt>
              <dd>
                <template v-if="item.outcomes.length">
                  <ul class="replan-outcomes">
                    <li
                      v-for="outcome in item.outcomes"
                      :key="outcome.nodeKey"
                    >
                      <span>{{ outcome.title }}</span>
                      <el-tag
                        size="small"
                        :type="nodeStatusType(outcome.status)"
                      >
                        {{ outcome.statusLabel }}
                      </el-tag>
                    </li>
                  </ul>
                </template>
                <span v-else-if="item.decision.accepted">
                  本次调整未新增研究步骤，继续按原计划推进。
                </span>
                <span v-else>
                  调整未被采用，因此没有新增或改变实际执行步骤。
                </span>
              </dd>
            </div>
          </dl>
        </article>
      </div>
    </div>

    <div v-if="totalStepCount" class="timeline-layout">
      <ol class="research-timeline">
        <li
          v-for="(node, index) in nodes"
          :key="node.id"
          class="timeline-item"
          :class="node.status"
        >
          <div class="timeline-marker" aria-hidden="true">
            {{ index + 1 }}
          </div>
          <article class="timeline-card">
            <header>
              <div>
                <h4>{{ researchStepTitle(node.tool_name) }}</h4>
                <p class="step-reason">
                  {{ node.reason || "本次执行记录未提供步骤说明。" }}
                </p>
              </div>
              <div class="step-tags">
                <el-tag
                  v-if="replannedNodeKeys.has(node.node_key)"
                  size="small"
                  type="warning"
                  effect="plain"
                >
                  重规划新增
                </el-tag>
                <el-tag size="small" :type="nodeStatusType(node.status)">
                  {{ researchStepStatusLabel(node.status) }}
                </el-tag>
              </div>
            </header>

            <p
              v-if="incompleteNoticeFor(node)"
              class="step-error"
            >
              未完成原因：{{ incompleteNoticeFor(node)?.reason }}
            </p>
            <p
              v-else-if="node.error"
              class="step-error"
            >
              未完成原因：{{ node.error }}
            </p>
            <p
              v-if="incompleteNoticeFor(node)"
              class="step-impact"
            >
              对研究结果的影响：{{ incompleteNoticeFor(node)?.impact }}
            </p>
            <p
              v-if="strategyDecisionReasonFor(node)"
              class="step-decision"
            >
              执行策略：{{ strategyDecisionReasonFor(node) }}
            </p>
          </article>
        </li>
        <li
          v-if="reportAvailable"
          class="timeline-item completed"
        >
          <div class="timeline-marker" aria-hidden="true">
            {{ nodes.length + 1 }}
          </div>
          <article class="timeline-card report-step">
            <header>
              <div>
                <h4>生成最终研究报告</h4>
                <p class="step-reason">
                  后端已生成并持久化最终报告。该成果独立于执行节点保存，并包含正文、引用与证据审计信息。
                </p>
              </div>
              <div class="step-tags">
                <el-tag size="small" type="success">
                  已生成并持久化
                </el-tag>
              </div>
            </header>
          </article>
        </li>
      </ol>
    </div>
    <el-empty
      v-else
      description="当前运行尚未记录可展示的研究步骤"
      :image-size="70"
    />
  </section>
</template>

<script setup lang="ts">
import { computed } from "vue";
import type {
  ResearchAgentNodeState,
  ResearchAgentPlan,
  ResearchAgentPlanHistoryEntry,
  ResearchAgentRun,
} from "@/api/researchAgent";
import {
  replanAfterFocus,
  replanBeforeFocus,
  replannedStepOutcomes,
  researchIncompleteStepNotices,
  researchStepStatusLabel,
  researchStepTitle,
} from "@/utils/researchAgentPresentation";
import { formatDateTime } from "@/utils/format";

const props = defineProps<{
  nodes: ResearchAgentNodeState[];
  replanDecisions: ResearchAgentRun["replan_decisions"];
  planHistory: ResearchAgentPlanHistoryEntry[];
  plan: ResearchAgentPlan | null;
  reportAvailable: boolean;
  runStatus: string;
}>();

const completedCount = computed(
  () => props.nodes.filter((node) => node.status === "completed").length,
);
const totalStepCount = computed(
  () => props.nodes.length + (props.reportAvailable ? 1 : 0),
);
const completedStepCount = computed(
  () => completedCount.value + (props.reportAvailable ? 1 : 0),
);
const incompleteNotices = computed(() =>
  researchIncompleteStepNotices(props.nodes, props.reportAvailable),
);
const incompleteStepCount = computed(
  () => incompleteNotices.value.length,
);
const incompleteNoticeByNodeKey = computed(
  () => new Map(
    incompleteNotices.value.map(
      (notice) => [notice.nodeKey, notice] as const,
    ),
  ),
);
const incompleteHeading = computed(() =>
  props.runStatus === "completed_with_warnings"
    ? "部分补充步骤未完成"
    : "未完成步骤及影响",
);
const incompleteExplanation = computed(() =>
  props.runStatus === "completed_with_warnings"
    ? "以下补充步骤没有按计划完成。已完成的研究和报告仍然保留，但具体缺少哪些补充内容及其影响，需要以每个步骤的说明为准。"
    : "以下步骤没有按计划完成。请结合真实原因与影响，判断当前结果能够回答的研究范围。",
);
const replannedNodeKeys = computed(
  () =>
    new Set(
      props.replanDecisions.flatMap((decision) => decision.added_nodes),
    ),
);
const replanItems = computed(() =>
  props.replanDecisions.map((decision) => ({
    decision,
    beforeFocus: replanBeforeFocus(
      decision,
      props.planHistory,
      props.plan,
    ),
    afterFocus: replanAfterFocus(
      decision,
      props.planHistory,
      props.plan,
    ),
    outcomes: replannedStepOutcomes(
      decision,
      props.nodes,
      props.plan,
    ),
  })),
);

function nodeStatusType(
  status: string,
): "success" | "warning" | "danger" | "info" {
  if (status === "completed") return "success";
  if (["failed", "blocked"].includes(status)) return "danger";
  if (
    ["running", "retry", "partial", "completed_with_warnings"].includes(status)
  ) {
    return "warning";
  }
  return "info";
}

function incompleteNoticeFor(node: ResearchAgentNodeState) {
  return incompleteNoticeByNodeKey.value.get(node.node_key);
}

function strategyDecisionReasonFor(node: ResearchAgentNodeState): string {
  const reason = node.strategy_decision?.reason?.trim() || "";
  if (!reason) return "";
  return reason === incompleteNoticeFor(node)?.reason ? "" : reason;
}

function formatTime(value: string | null): string {
  return value ? formatDateTime(value) : "时间未记录";
}
</script>

<style scoped>
.research-process {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.section-heading {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.section-heading.compact h4 {
  margin: 4px 0 0;
}

.process-counts,
.step-tags {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  flex-wrap: wrap;
}

.incomplete-notices {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
  border: 1px solid color-mix(
    in srgb,
    var(--color-warning) 26%,
    var(--color-border-subtle)
  );
  border-left: 3px solid var(--color-warning);
  border-radius: 10px;
  background: color-mix(
    in srgb,
    var(--color-warning-soft) 55%,
    var(--color-surface)
  );
}

.incomplete-notices > div > strong {
  color: var(--color-text-primary);
  font-size: 14px;
}

.incomplete-notices > div > p {
  margin: 4px 0 0;
  color: var(--color-text-secondary);
  font-size: 13px;
  line-height: 1.65;
}

.incomplete-step-index {
  display: flex;
  flex-wrap: wrap;
  gap: 7px 10px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.incomplete-step-index li {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 5px 8px;
  border: 1px solid var(--color-border-subtle);
  border-radius: 7px;
  background: var(--color-surface);
  font-size: 12px;
}

.replan-section {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
  border: 1px solid var(--el-color-warning-light-5);
  border-radius: 14px;
  background: var(--el-color-warning-light-9);
}

.replan-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.replan-card {
  padding: 14px;
  border: 1px solid var(--color-border-subtle);
  border-radius: 12px;
  background: var(--color-surface);
}

.replan-card > header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.replan-card header p {
  margin: 4px 0 0;
  font-size: 12px;
}

.replan-details {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  margin: 14px 0 0;
}

.replan-details > div {
  padding: 12px;
  border-radius: 10px;
  background: var(--color-bg-subtle);
}

.replan-details dt {
  margin-bottom: 6px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 600;
}

.replan-details dd {
  margin: 0;
  line-height: 1.65;
}

.replan-outcomes {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.replan-outcomes li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.research-timeline {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin: 0;
  padding: 0 0 0 38px;
  list-style: none;
}

.research-timeline::before {
  position: absolute;
  top: 12px;
  bottom: 12px;
  left: 14px;
  width: 2px;
  background: var(--line);
  content: "";
}

.timeline-item {
  position: relative;
}

.timeline-marker {
  position: absolute;
  top: 12px;
  left: -38px;
  z-index: 1;
  display: grid;
  width: 28px;
  height: 28px;
  color: var(--color-text-secondary);
  font-size: 12px;
  font-weight: 700;
  border: 2px solid var(--line);
  border-radius: 50%;
  background: var(--color-surface);
  place-items: center;
}

.timeline-item.completed .timeline-marker {
  color: var(--el-color-success);
  border-color: var(--el-color-success-light-5);
}

.timeline-item.failed .timeline-marker,
.timeline-item.blocked .timeline-marker {
  color: var(--el-color-danger);
  border-color: var(--el-color-danger-light-5);
}

.timeline-item.running .timeline-marker,
.timeline-item.retry .timeline-marker {
  color: var(--el-color-warning);
  border-color: var(--el-color-warning-light-5);
}

.timeline-card {
  padding: 14px 16px;
  border: 1px solid var(--color-border-subtle);
  border-radius: 12px;
  background: var(--color-surface);
}

.timeline-item.failed .timeline-card,
.timeline-item.blocked .timeline-card {
  border-color: var(--el-color-danger-light-5);
  background: var(--color-danger-soft);
}

.timeline-card > header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.timeline-card h4 {
  margin: 0;
}

.step-reason {
  margin: 6px 0 0;
  color: var(--color-text-secondary);
  line-height: 1.6;
}

.step-error,
.step-impact,
.step-decision {
  margin: 10px 0 0;
  line-height: 1.6;
}

.step-error {
  color: var(--el-color-danger);
}

.step-impact {
  padding: 8px 10px;
  border-left: 2px solid var(--color-warning);
  border-radius: 0 6px 6px 0;
  color: var(--color-text-secondary);
  background: var(--color-bg-subtle);
  font-size: 13px;
}

.step-decision {
  color: var(--muted);
  font-size: 13px;
}

@media (max-width: 720px) {
  .section-heading,
  .timeline-card > header {
    flex-direction: column;
  }

  .process-counts,
  .step-tags {
    justify-content: flex-start;
  }

  .replan-details {
    grid-template-columns: 1fr;
  }
}
</style>
