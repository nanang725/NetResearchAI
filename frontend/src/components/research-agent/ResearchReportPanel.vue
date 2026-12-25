<template>
  <section
    v-if="loadState === 'loading'"
    class="page-card report report-state"
    aria-busy="true"
  >
    <div class="panel-title">
      <div>
        <p class="eyebrow">最终研究报告 · FINAL RESEARCH REPORT</p>
        <h3>正在加载最终研究报告</h3>
        <p class="report-origin">
          正在读取后端已持久化的最终报告，不属于执行计划或研究大纲。
        </p>
      </div>
    </div>
    <el-alert
      title="正在加载最终研究报告"
      description="报告返回后会在此处展示完整正文、文献引用与证据审计信息。"
      type="info"
      show-icon
      :closable="false"
    />
  </section>

  <section
    v-else-if="loadState === 'error'"
    class="page-card report report-state"
  >
    <div class="panel-title">
      <div>
        <p class="eyebrow">最终研究报告 · FINAL RESEARCH REPORT</p>
        <h3>最终研究报告加载失败</h3>
        <p class="report-origin">
          后端已有报告标记，但本次前端请求未成功；这不代表报告不存在。
        </p>
      </div>
    </div>
    <el-alert
      title="最终研究报告加载失败"
      :description="error"
      type="error"
      show-icon
      :closable="false"
    />
    <el-button
      class="report-retry"
      type="primary"
      plain
      @click="emit('retry')"
    >
      重新加载报告
    </el-button>
  </section>

  <section
    v-else-if="loadState === 'unavailable'"
    class="page-card report report-state"
  >
    <div class="panel-title">
      <div>
        <p class="eyebrow">最终研究报告 · FINAL RESEARCH REPORT</p>
        <h3>{{ unavailableTitle }}</h3>
      </div>
    </div>
    <el-alert
      :title="unavailableTitle"
      :description="unavailableDescription"
      type="info"
      show-icon
      :closable="false"
    />
  </section>

  <section v-else-if="report" class="page-card report report-document">
    <div class="report-header">
      <div class="report-title-group">
        <p class="eyebrow">最终研究报告 · FINAL RESEARCH REPORT</p>
        <h3 class="report-title">
          {{ report.report.report?.title || "最终研究报告" }}
        </h3>
        <p class="report-origin">
          本报告根据本次研究收集的文献证据生成，完整呈现研究结论、引用来源与证据局限。
        </p>
      </div>
      <div class="report-tags">
        <el-tag :type="report.valid_source_count > 0 ? 'success' : 'warning'">
          {{
            report.valid_source_count > 0
              ? `${report.valid_source_count} 条可用来源`
              : "缺失证据 · 降级报告"
          }}
        </el-tag>
        <el-tag
          v-if="report.report.generation_mode === 'fallback'"
          type="warning"
        >
          未使用生成模型
        </el-tag>
      </div>
    </div>

    <section class="report-summary" aria-labelledby="report-summary-heading">
      <h4 id="report-summary-heading">摘要</h4>
      <p class="summary-text">
        {{ report.report.report?.executive_summary }}
      </p>
    </section>

    <article
      v-for="section in report.report.report?.sections || []"
      :key="section.heading"
      class="report-section"
    >
      <div class="report-section-head">
        <h4>{{ section.heading }}</h4>
        <div class="report-labels">
          <el-tag size="small" effect="plain">
            {{ claimKindLabel(section.claim_kind) }}
          </el-tag>
          <el-tag
            size="small"
            :type="evidenceStatusType(section.evidence_status)"
          >
            {{ evidenceStatusLabel(section.evidence_status) }}
          </el-tag>
        </div>
      </div>
      <div
        class="report-section-content"
        v-html="renderResearchReportMarkdown(section.content)"
      />
      <p class="report-citations">
        文献引用：{{ section.citation_ids.join(", ") || "无" }}
      </p>
    </article>

    <div
      v-if="report.report.sources?.length"
      class="report-sources"
    >
      <h4>证据来源与可追溯定位</h4>
      <article
        v-for="source in report.report.sources"
        :key="source.source_id"
        class="report-source"
      >
        <div class="report-source-head">
          <strong>{{ source.source_id || "S?" }}</strong>
          <el-tag
            size="small"
            :type="evidenceStatusType(source.evidence_status)"
          >
            {{ evidenceStatusLabel(source.evidence_status) }}
          </el-tag>
          <span>{{ source.title || "未命名来源" }}</span>
        </div>
        <p class="mono">{{ reportSourceLocator(source) }}</p>
        <p v-if="source.relevance_reason" class="muted">
          {{ source.relevance_reason }}
        </p>
      </article>
    </div>

    <div
      v-if="report.report.evidence_quality?.missing?.length"
      class="missing-evidence"
    >
      <strong>缺失证据与未完成路径</strong>
      <p
        v-for="item in report.report.evidence_quality.missing"
        :key="`${item.node_key || 'scope'}-${item.description}`"
      >
        {{ item.description }}
      </p>
    </div>

    <div class="limitations">
      <strong>局限</strong>
      <p>{{ report.report.report?.limitations }}</p>
    </div>
  </section>
</template>

<script setup lang="ts">
import {
  type ResearchAgentReport,
  type ResearchAgentReportSource,
} from "@/api/researchAgent";
import { renderResearchReportMarkdown } from "@/utils/researchAgentReport";
import type { ResearchAgentReportLoadState } from "@/utils/researchAgentReport";

defineProps<{
  report: ResearchAgentReport | null;
  loadState: ResearchAgentReportLoadState;
  error: string;
  unavailableTitle: string;
  unavailableDescription: string;
}>();

const emit = defineEmits<{
  retry: [];
}>();

function claimKindLabel(kind?: string): string {
  return (
    {
      paper_evidence: "论文证据",
      agent_synthesis: "Agent 归纳",
      scope_explanation: "范围说明",
    }[kind || "paper_evidence"] || "论文证据"
  );
}

function evidenceStatusLabel(status?: string): string {
  return (
    {
      verified: "已验证证据",
      partial: "部分证据",
      missing: "缺失证据",
    }[status || "partial"] || "部分证据"
  );
}

function evidenceStatusType(
  status?: string,
): "success" | "warning" | "danger" {
  if (status === "verified") return "success";
  if (status === "missing") return "danger";
  return "warning";
}

function reportSourceLocator(source: ResearchAgentReportSource): string {
  if (source.source_type === "local_full_text") {
    return `paper ${source.paper_id} · p.${source.page_number} · chunk ${source.chunk_id}`;
  }
  return `arXiv:${source.arxiv_id} · 仅摘要，无全文页码`;
}
</script>

<style scoped>
.report {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.report-document {
  width: 100%;
  max-width: 1040px;
  max-width: min(1040px, calc(100vw - 32px));
  margin-inline: auto;
  padding: clamp(24px, 4vw, 52px);
  gap: 28px;
  border-radius: 10px;
  box-shadow: 0 2px 10px rgba(20, 30, 40, 0.05);
}

.report-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px 24px;
  min-width: 0;
  padding-bottom: 20px;
  border-bottom: 1px solid var(--color-border-subtle);
}

.report-title-group {
  min-width: 0;
}

.report-title-group .eyebrow {
  margin: 0 0 8px;
}

.report-title {
  margin: 0;
  color: var(--color-text-primary);
  font-size: clamp(1.75rem, 3vw, 2.1rem);
  font-weight: 680;
  letter-spacing: -0.025em;
  line-height: 1.28;
  overflow-wrap: anywhere;
}

.report-origin {
  max-width: 720px;
  margin: 8px 0 0;
  color: var(--color-text-secondary);
  font-size: 13px;
  line-height: 1.65;
}

.report-state {
  min-height: 180px;
}

.report-retry {
  align-self: flex-start;
}

.report-summary {
  padding: 18px 20px 16px;
  border: 1px solid var(--color-border-subtle);
  border-left: 3px solid var(--color-primary);
  border-radius: 6px;
  background: var(--color-bg-subtle);
}

.report-summary h4 {
  margin: 0 0 8px;
  color: var(--color-text-secondary);
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0.06em;
}

.summary-text {
  margin: 0;
  color: var(--color-text-primary);
  font-size: 17px;
  line-height: 1.8;
  overflow-wrap: anywhere;
}

.report-section {
  min-width: 0;
  padding-top: 24px;
  border-top: 1px solid var(--color-border-subtle);
}

.report-section:first-of-type {
  padding-top: 0;
  border-top: 0;
}

.report-section-content {
  min-width: 0;
  max-width: 100%;
  color: var(--color-text-primary);
  font-size: 17px;
  line-height: 1.8;
  overflow-wrap: anywhere;
}

.report-section-content :deep(p) {
  margin: 0 0 1.1em;
}

.report-section-content :deep(p:last-child),
.report-section-content :deep(ul:last-child),
.report-section-content :deep(ol:last-child),
.report-section-content :deep(blockquote:last-child),
.report-section-content :deep(pre:last-child),
.report-section-content :deep(table:last-child) {
  margin-bottom: 0;
}

.report-section-content :deep(h1),
.report-section-content :deep(h2),
.report-section-content :deep(h3),
.report-section-content :deep(h4) {
  color: var(--color-text-primary);
  font-weight: 660;
  letter-spacing: -0.012em;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.report-section-content :deep(h1) {
  margin: 1.55em 0 0.65em;
  font-size: 1.3em;
}

.report-section-content :deep(h2) {
  margin: 1.5em 0 0.6em;
  font-size: 1.18em;
}

.report-section-content :deep(h3) {
  margin: 1.35em 0 0.5em;
  font-size: 1.06em;
}

.report-section-content :deep(h4) {
  margin: 1.25em 0 0.45em;
  font-size: 1em;
}

.report-section-content :deep(> :first-child) {
  margin-top: 0;
}

.report-section-content :deep(strong) {
  color: var(--color-text-primary);
  font-weight: 680;
}

.report-section-content :deep(a) {
  color: var(--color-primary);
  text-decoration: underline;
  text-decoration-color: color-mix(
    in srgb,
    var(--color-primary) 40%,
    transparent
  );
  text-underline-offset: 0.18em;
  overflow-wrap: anywhere;
}

.report-section-content :deep(a:hover) {
  color: var(--color-primary-hover);
  text-decoration-color: currentColor;
}

.report-section-content :deep(ul),
.report-section-content :deep(ol) {
  margin: 0.9em 0 1.15em;
  padding-left: 1.55em;
}

.report-section-content :deep(li) {
  margin-bottom: 0.32em;
  padding-left: 0.15em;
}

.report-section-content :deep(li > p) {
  margin-bottom: 0.5em;
}

.report-section-content :deep(li::marker) {
  color: var(--color-text-secondary);
}

.report-section-content :deep(blockquote) {
  margin: 1.35em 0;
  padding: 0.1em 0 0.1em 1.15em;
  border-left: 3px solid var(--color-primary-border);
  color: var(--color-text-secondary);
}

.report-section-content :deep(blockquote > :last-child) {
  margin-bottom: 0;
}

.report-section-content :deep(hr) {
  margin: 2em 0;
  border: 0;
  border-top: 1px solid var(--color-border-default);
}

.report-section-content :deep(code) {
  max-width: 100%;
  padding: 0.12em 0.35em;
  border: 1px solid var(--color-border-subtle);
  border-radius: 4px;
  background: var(--color-bg-subtle);
  font-size: 0.9em;
  overflow-wrap: anywhere;
}

.report-section-content :deep(pre) {
  width: 100%;
  max-width: 100%;
  margin: 1.35em 0;
  overflow-x: auto;
  padding: 14px 16px;
  border: 1px solid var(--color-border-subtle);
  border-radius: 7px;
  background: var(--color-bg-subtle);
  line-height: 1.6;
  overscroll-behavior-inline: contain;
}

.report-section-content :deep(pre code) {
  padding: 0;
  border: 0;
  background: transparent;
  font-size: 0.87em;
  white-space: pre;
  overflow-wrap: normal;
}

.report-section-content :deep(table) {
  display: block;
  width: max-content;
  max-width: 100%;
  margin: 1.4em 0;
  overflow-x: auto;
  border-collapse: collapse;
  overscroll-behavior-inline: contain;
}

.report-section-content :deep(th),
.report-section-content :deep(td) {
  min-width: 7.5rem;
  padding: 9px 12px;
  border: 1px solid var(--color-border-default);
  text-align: left;
  vertical-align: top;
}

.report-section-content :deep(th) {
  background: var(--color-bg-subtle);
  font-size: 0.92em;
  font-weight: 650;
}

.report-citations {
  margin: 18px 0 0;
  padding-top: 10px;
  border-top: 1px dashed var(--color-border-default);
  color: var(--color-text-tertiary);
  font-size: 13px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.report-tags,
.report-labels,
.report-section-head,
.report-source-head {
  display: flex;
  align-items: center;
  gap: 10px;
}

.report-section-head,
.report-source-head {
  justify-content: space-between;
}

.report-tags {
  flex-shrink: 0;
  flex-wrap: wrap;
  justify-content: flex-end;
}

.report-section-head {
  align-items: flex-start;
  margin-bottom: 14px;
}

.report-section-head h4 {
  margin: 0;
  color: var(--color-text-primary);
  font-size: clamp(1.2rem, 2vw, 1.36rem);
  font-weight: 680;
  letter-spacing: -0.015em;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.report-labels {
  flex-wrap: wrap;
  justify-content: flex-end;
}

.report-sources {
  display: flex;
  flex-direction: column;
  gap: 0;
  padding-top: 24px;
  border-top: 1px solid var(--color-border-subtle);
}

.report-sources h4 {
  margin: 0 0 6px;
  color: var(--color-text-primary);
  font-size: clamp(1.2rem, 2vw, 1.36rem);
  font-weight: 680;
  letter-spacing: -0.015em;
  line-height: 1.4;
}

.report-source {
  min-width: 0;
  padding: 15px 0;
  border-bottom: 1px solid var(--color-border-subtle);
}

.report-source-head {
  justify-content: flex-start;
  flex-wrap: wrap;
  gap: 8px 10px;
}

.report-source-head strong {
  color: var(--color-primary);
  font-family: var(--font-mono);
  font-size: 13px;
}

.report-source-head > span:last-child {
  min-width: 0;
  font-weight: 600;
  overflow-wrap: anywhere;
}

.report-source p {
  margin: 7px 0 0;
  color: var(--color-text-secondary);
  font-size: 13px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.report-source p.mono {
  font-size: 12px;
}

.missing-evidence {
  padding: 16px 18px;
  border: 1px solid var(--color-border-subtle);
  border-left: 3px solid var(--color-warning);
  border-radius: 6px;
  background: var(--color-bg-subtle);
}

.missing-evidence strong,
.limitations strong {
  color: var(--color-text-primary);
  font-size: 15px;
}

.missing-evidence p {
  margin: 8px 0 0;
  color: var(--color-text-secondary);
  font-size: 15px;
  line-height: 1.7;
  overflow-wrap: anywhere;
}

.limitations {
  padding-top: 22px;
  border-top: 1px solid var(--color-border-subtle);
}

.limitations p {
  margin: 10px 0 0;
  color: var(--color-text-primary);
  font-size: 17px;
  line-height: 1.8;
  overflow-wrap: anywhere;
}

@media (max-width: 720px) {
  .report-document {
    padding: 24px 20px;
    gap: 22px;
    border-radius: 8px;
  }

  .report-header {
    flex-direction: column;
    padding-bottom: 16px;
  }

  .report-title {
    font-size: clamp(1.55rem, 8vw, 1.85rem);
  }

  .report-tags {
    justify-content: flex-start;
  }

  .report-summary {
    padding: 15px 16px 13px;
  }

  .summary-text,
  .report-section-content,
  .limitations p {
    font-size: 16px;
    line-height: 1.76;
  }

  .report-section {
    padding-top: 20px;
  }

  .report-section-head {
    flex-direction: column;
    gap: 9px;
    margin-bottom: 12px;
  }

  .report-labels {
    justify-content: flex-start;
  }

  .report-section-content :deep(h1) {
    font-size: 1.24em;
  }

  .report-section-content :deep(h2) {
    font-size: 1.15em;
  }

  .report-section-content :deep(pre) {
    padding: 12px;
  }

  .report-section-content :deep(th),
  .report-section-content :deep(td) {
    min-width: 6.5rem;
    padding: 8px 10px;
  }

  .report-sources {
    padding-top: 20px;
  }
}

@media (max-width: 420px) {
  .report-document {
    padding: 20px 15px;
  }

  .report-section-content :deep(ul),
  .report-section-content :deep(ol) {
    padding-left: 1.35em;
  }
}
</style>
