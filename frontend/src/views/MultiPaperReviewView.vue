<template>
  <div class="review-page">
    <header class="page-intro">
      <div>
        <h1>多文献综述</h1>
        <p>
          选择多篇论文，围绕研究问题梳理方法、实验结果、核心结论与研究局限。
        </p>
      </div>
      <div class="page-actions">
        <span v-if="reviewSession" class="saved-state">
          {{ reviewSession.status === "completed" ? "已载入保存的综述" : "任务已恢复" }}
        </span>
        <el-button
          text
          :loading="loading"
          @click="loadSavedReview"
        >
          查看已保存综述
        </el-button>
        <el-button
          v-if="reviewSession || review || selectedPaperIds.length || topic"
          plain
          @click="startNewReview"
        >
          重新开始
        </el-button>
      </div>
    </header>

    <section class="page-card task-workspace">
      <div class="review-form-container">
        <el-form label-position="top" class="review-form">
          <section
            class="workflow-step topic-step"
            aria-labelledby="review-topic-title"
          >
            <header class="step-heading">
              <span class="step-label">第一步</span>
              <div>
                <h2 id="review-topic-title">确定你的研究主题</h2>
                <p>
                  围绕一个主题分析多篇论文的研究方法、实验结果、研究结论与研究局限。
                </p>
              </div>
            </header>
            <el-form-item class="topic-field">
            <el-input
              ref="topicInputRef"
              v-model="topic"
              type="textarea"
              :rows="2"
              maxlength="200"
              show-word-limit
              placeholder="例如：两类TCP拥塞控制方法在机制、实验结果和研究结论上有哪些异同？"
            />
            </el-form-item>
            <div class="topic-suggestions" aria-label="推荐研究主题">
              <span>推荐主题</span>
              <button
                v-for="suggestion in topicSuggestions"
                :key="suggestion"
                type="button"
                @click="applyTopicSuggestion(suggestion)"
              >
                {{ suggestion }}
              </button>
            </div>
          </section>

          <section
            class="workflow-step paper-picker"
            aria-labelledby="paper-picker-title"
          >
            <div class="step-heading">
              <span class="step-label">第二步</span>
              <div>
                <h2 id="paper-picker-title">选择参与综述的论文</h2>
                <p>从已经收集的文献中选择 2–5 篇进行比较分析。</p>
              </div>
              <span class="step-summary">
                已选 {{ selectedPaperIds.length }} / 5
              </span>
            </div>

            <div class="paper-picker-grid">
              <div class="paper-library-panel">
                <div class="library-heading">
                  <div>
                    <h4>我的论文库</h4>
                    <span>已导入论文</span>
                  </div>
                  <span v-if="!papersLoading && !paperLoadError">
                    {{ filteredLibraryPapers.length }} / {{ papers.length }}
                  </span>
                </div>

                <el-input
                  v-model="paperSearch"
                  clearable
                  class="paper-search"
                  placeholder="搜索论文标题或作者"
                  aria-label="搜索已导入论文"
                />
                <p class="search-scope-note">
                  支持按论文标题和作者搜索。
                </p>

                <div v-if="papersLoading" class="library-state">
                  <strong>正在加载论文库</strong>
                  <span>正在读取已导入并完成解析的论文。</span>
                </div>
                <div v-else-if="paperLoadError" class="library-state error-state">
                  <strong>论文库加载失败</strong>
                  <span>{{ paperLoadError }}</span>
                  <el-button link type="primary" @click="loadPaperLibrary">
                    重新加载
                  </el-button>
                </div>
                <div v-else-if="!papers.length" class="library-state">
                  <strong>论文库中还没有论文</strong>
                  <span>请先从发现页导入论文，完成解析后再回来选择。</span>
                </div>
                <div v-else-if="!filteredLibraryPapers.length" class="library-state">
                  <strong>没有找到匹配论文</strong>
                  <span>请尝试其他标题或作者关键词，或清除搜索条件。</span>
                </div>
                <div v-else class="paper-library-list">
                  <button
                    v-for="paper in filteredLibraryPapers"
                    :key="paper.id"
                    type="button"
                    class="paper-option"
                    :class="{
                      selected: isPaperSelected(paper.id),
                      disabled: atSelectionLimit && !isPaperSelected(paper.id),
                    }"
                    :disabled="atSelectionLimit && !isPaperSelected(paper.id)"
                    :aria-pressed="isPaperSelected(paper.id)"
                    @click="togglePaperSelection(paper.id)"
                  >
                    <span class="paper-option-content">
                      <strong>{{ paper.title }}</strong>
                      <small>{{ paperMeta(paper) }}</small>
                    </span>
                    <span class="paper-option-state">
                      {{
                        isPaperSelected(paper.id)
                          ? "已选择"
                          : atSelectionLimit
                            ? "已达上限"
                            : "选择"
                      }}
                    </span>
                  </button>
                </div>
              </div>

              <aside class="selected-papers">
                <div class="selected-heading">
                  <div>
                    <h4>已选论文</h4>
                    <span>{{ selectedPaperItems.length }} 篇</span>
                  </div>
                </div>
                <div v-if="!selectedPaperItems.length" class="empty-selection">
                  <strong>尚未选择论文</strong>
                  <span>请从论文库中选择 2–5 篇参与比较。</span>
                </div>
                <article v-for="paper in selectedPaperItems" :key="paper.id">
                  <div>
                    <strong>{{ paper.title }}</strong>
                    <span>{{ paperMeta(paper) }}</span>
                  </div>
                  <button
                    type="button"
                    class="remove-paper-button"
                    :aria-label="`移除论文：${paper.title}`"
                    @click="removePaper(paper.id)"
                  >
                    移除
                  </button>
                </article>
                <p v-if="atSelectionLimit" class="selection-limit-note">
                  已达到最多 5 篇。移除一篇论文后可重新选择。
                </p>
                <p class="selection-note">
                  仅使用当前本地论文；缺失证据会在对应维度中明确标注。
                </p>
              </aside>
            </div>

            <p class="discovery-guidance">
              还没有合适的论文？前往
              <router-link :to="{ name: 'discovery' }">
                每日推荐与 arXiv 搜索
              </router-link>
              ，发现并导入新文献后再回来分析。
            </p>
          </section>

          <div class="workflow-action-bar">
            <div class="action-step">
              <span class="step-label">第三步</span>
              <div>
                <h2>开始生成综述</h2>
                <p :class="{ ready: canGenerateReview }">
                  {{ generationReadinessMessage }}
                </p>
              </div>
            </div>
            <div class="action-controls">
              <el-checkbox v-model="includeFutureWork">
                包含未来研究方向
              </el-checkbox>
              <el-button
                type="primary"
                :loading="loading"
                :disabled="!canGenerateReview"
                @click="generateReview"
              >
                生成证据综述
              </el-button>
            </div>
          </div>
          <p v-if="loading" class="generation-status" aria-live="polite">
            正在检索并比较所选论文，已等待 {{ loadingElapsedText }}。
          </p>
        </el-form>
      </div>
    </section>

    <div v-if="errorMessage" class="page-card error-box">
      <span>{{ errorMessage }}</span>
      <el-button link type="primary" @click="retryReview">重试</el-button>
    </div>

    <section v-if="loading" class="page-card generation-loading" aria-live="polite">
      <div>
        <h2>正在构建多文献证据视图</h2>
        <p class="muted">
          已等待 {{ loadingElapsedText }}。系统会保留论文边界和证据出处，不用推断补足缺失证据。
        </p>
      </div>
      <el-skeleton :rows="5" animated />
    </section>

    <section
      v-if="!review && !loading && !errorMessage"
      class="empty-workspace"
    >
      <h2>从明确的研究问题开始</h2>
      <p>
        结果会先给出主题适配说明，再按研究方法、实验结果、研究结论和研究局限并列展示所选论文。
      </p>
    </section>

    <template v-if="review">
      <section class="page-card report-overview">
        <div class="report-heading">
          <p class="context-line">文献综述报告</p>
          <h1>{{ review.title }}</h1>
          <p class="report-topic">
            <span>研究主题</span>
            <strong>{{ review.topic }}</strong>
          </p>
        </div>
        <div class="report-facts">
          <span>{{ review.paper_coverage.length }} 篇参与论文</span>
          <span :class="{ 'fact-warning': Boolean(topicMismatchNotice) }">
            {{ topicMismatchNotice ? "主题不匹配" : "围绕研究主题展开比较" }}
          </span>
        </div>
        <p class="report-summary">{{ overviewText }}</p>
      </section>

      <section
        v-if="topicMismatchNotice"
        class="topic-mismatch"
        role="status"
      >
        <h2>主题与论文范围不匹配</h2>
        <p>{{ topicMismatchNotice }}</p>
        <p class="mismatch-boundary">
          以下内容仅反映所选论文实际研究的问题与发现，不应作为该主题领域的综述结论。
        </p>
      </section>

      <section class="page-card comparison-section">
        <div class="section-heading">
          <h2>四维比较</h2>
          <p class="muted">
            同一维度下并列呈现每篇论文。未由证据支持的关系不会自动写成共同点或差异。
          </p>
        </div>
        <div class="dimension-list">
          <article
            v-for="dimension in review.dimension_comparison"
            :key="dimension.dimension"
            class="dimension-block"
          >
            <header class="dimension-heading">
              <h3>{{ dimension.label }}</h3>
              <span>{{ dimensionCoverageLabel(dimension) }}</span>
            </header>
            <div class="paper-comparison-grid">
              <div
                v-for="item in dimension.items"
                :key="`${dimension.dimension}-${item.paper_id}`"
                class="comparison-item"
                :class="`claim-${item.claim_kind}`"
              >
                <div class="comparison-item-head">
                  <h4>{{ item.title }}</h4>
                  <span
                    class="claim-kind"
                    :class="`claim-kind-${item.claim_kind}`"
                  >
                    {{ claimKindLabel(item.claim_kind) }}
                  </span>
                </div>
                <p>{{ item.summary }}</p>
                <div v-if="item.citations.length" class="citation-list">
                  <el-button
                    v-for="(citation, citationIndex) in item.citations"
                    :key="`${citation.chunk_id}-${citationIndex}`"
                    link
                    type="primary"
                    class="citation-link"
                    @click="showCitation(citation)"
                  >
                    查看证据 {{ citationIndex + 1 }}
                  </el-button>
                </div>
              </div>
            </div>
          </article>
        </div>
      </section>

      <section class="page-card synthesis-section">
        <div class="section-heading">
          <h2>综合研究发现</h2>
          <p class="muted">以下内容将四维比较放回研究问题、方法脉络与证据边界中连续阅读。</p>
        </div>
        <div class="synthesis-flow">
          <article
            v-for="(section, sectionIndex) in review.sections"
            :key="`${section.heading}-${sectionIndex}`"
            class="synthesis-block"
          >
            <h3>{{ section.heading }}</h3>
            <p class="review-content">{{ section.content }}</p>
            <div v-if="section.citations.length" class="citation-list">
              <el-button
                v-for="(citation, citationIndex) in section.citations"
                :key="`${citation.chunk_id}-${citationIndex}`"
                link
                type="primary"
                class="citation-link"
                @click="showCitation(citation)"
              >
                查看证据 {{ citationIndex + 1 }}
              </el-button>
            </div>
          </article>
        </div>
      </section>

      <section class="page-card future-section">
        <div class="section-heading">
          <h2>未来研究方向</h2>
          <p class="muted">原文提出的方向与基于局限的系统推断分别呈现，来源性质不会混用。</p>
        </div>

        <div v-if="explicitFutureItems.length" class="future-group">
          <h3>作者提出的未来研究</h3>
          <article
            v-for="item in explicitFutureItems"
            :key="`explicit-${item.chunk_id}`"
            class="future-item"
          >
            <div class="future-head">
              <h4>{{ item.title }}</h4>
              <span class="future-kind future-kind-explicit">
                {{
                  futureLeadOnly(item)
                    ? "原文提及未来研究，方向未展开"
                    : "作者明确提出"
                }}
              </span>
            </div>
            <p>{{ item.summary }}</p>
            <p v-if="futureLeadOnly(item)" class="future-caution">
              当前原文在引导句处截断，尚未给出具体研究方向，不应据此扩展具体主题。
            </p>
            <details class="source-disclosure">
              <summary>查看原文证据</summary>
              <p>{{ item.original_evidence }}</p>
            </details>
            <el-button
              link
              type="primary"
              class="citation-link"
              @click="openFutureWork(item)"
            >
              定位至第 {{ item.page_number }} 页
            </el-button>
          </article>
        </div>

        <div v-if="inferredFutureItems.length" class="future-group inferred-group">
          <h3>基于研究局限推断的潜在方向</h3>
          <p class="group-note">以下内容不是作者原文结论，仅用于提示后续研究问题。</p>
          <article
            v-for="item in inferredFutureItems"
            :key="`inferred-${item.chunk_id}`"
            class="future-item future-item-inferred"
          >
            <div class="future-head">
              <h4>{{ item.title }}</h4>
              <span class="future-kind future-kind-inferred">
                系统推断
              </span>
            </div>
            <p>{{ item.summary }}</p>
            <details class="source-disclosure">
              <summary>查看推断所依据的原文局限</summary>
              <p>{{ item.original_evidence }}</p>
            </details>
            <el-button
              link
              type="primary"
              class="citation-link"
              @click="openFutureWork(item)"
            >
              定位至第 {{ item.page_number }} 页
            </el-button>
          </article>
        </div>

        <p v-if="!review.future_work.length" class="empty-note">
          当前证据未提供可区分的未来研究方向。
        </p>
      </section>

      <section class="page-card evidence-overview">
        <details>
          <summary>
            <div>
              <h2>证据详情与统计</h2>
              <p>查看可用证据、主题检索与最终引用来源，以及每篇论文的证据口径。</p>
            </div>
          </summary>
          <div class="evidence-overview-body">
            <div class="evidence-statistics">
              <div>
                <strong>{{ availableEvidenceTotal }}</strong>
                <span>可用证据</span>
              </div>
              <div>
                <strong>{{ topicEvidenceTotal ?? "—" }}</strong>
                <span>主题检索</span>
              </div>
              <div>
                <strong>{{ finalCitedSourceCount }}</strong>
                <span>最终引用来源</span>
              </div>
            </div>
            <div class="coverage-table" role="table" aria-label="论文证据覆盖">
              <div class="coverage-row coverage-header" role="row">
                <span role="columnheader">论文</span>
                <span role="columnheader">可用证据</span>
                <span role="columnheader">主题检索</span>
                <span role="columnheader">最终引用</span>
              </div>
              <div
                v-for="item in review.paper_coverage"
                :key="item.paper_id"
                class="coverage-row"
                role="row"
              >
                <strong role="cell">{{ item.title }}</strong>
                <span role="cell">{{ availableCountForPaper(item) ?? "—" }}</span>
                <span role="cell">{{ topicCountForPaper(item) ?? "—" }}</span>
                <span role="cell">{{ finalCitationCount(item.paper_id) }}</span>
              </div>
            </div>
            <dl class="technical-details">
              <div>
                <dt>生成模型</dt>
                <dd>{{ review.model }}</dd>
              </div>
              <div>
                <dt>统计说明</dt>
                <dd>
                  可用证据是进入本次模型上下文的全部唯一证据；主题检索和最终引用是不同口径。
                </dd>
              </div>
            </dl>
            <p class="disclaimer">{{ review.disclaimer }}</p>
          </div>
        </details>
      </section>
    </template>

    <el-dialog
      v-model="evidenceDialogVisible"
      width="min(720px, calc(100vw - 32px))"
      append-to-body
      class="evidence-dialog"
      title="证据详情"
    >
      <template v-if="activeCitation">
        <div class="dialog-evidence-head">
          <h3>{{ activeCitation.title }}</h3>
          <p>
            第 {{ activeCitation.page_number }} 页
            <span>Chunk ID {{ activeCitation.chunk_id }}</span>
          </p>
        </div>
        <details class="source-disclosure dialog-source">
          <summary>展开论文原文证据片段</summary>
          <p>{{ activeCitation.evidence }}</p>
        </details>
      </template>
      <template #footer>
        <div class="dialog-actions">
          <el-button @click="evidenceDialogVisible = false">关闭</el-button>
          <el-button
            type="primary"
            :disabled="!activeCitation"
            @click="openActiveCitation"
          >
            在论文中定位原文
          </el-button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { fetchPapers } from "@/api/papers";
import {
  createLiteratureReviewSession,
  fetchLatestLiteratureReviewSession,
  fetchLiteratureReviewSession,
  retryLiteratureReviewSession,
} from "@/api/citations";
import { ApiError } from "@/api/http";
import type { PaperListItem } from "@/types/paper";
import type {
  LiteratureReview,
  LiteratureReviewSession,
  ReviewDimensionComparison,
  ReviewEvidenceCitation,
  ReviewFutureWorkItem,
  ReviewPaperCoverage,
} from "@/types/citation";
import {
  buildReviewRequest,
  paperPageRoute,
  validateReviewPaperSelection,
} from "@/utils/citationGraph";
import { claimKindLabel } from "@/utils/multiPaperReview";

const router = useRouter();
const route = useRoute();
const papers = ref<PaperListItem[]>([]);
const papersLoading = ref(true);
const paperLoadError = ref("");
const paperSearch = ref("");
const topicInputRef = ref<{ focus: () => void } | null>(null);
const selectedPaperIds = ref<number[]>([]);
const topic = ref("");
const includeFutureWork = ref(true);
const review = ref<LiteratureReview | null>(null);
const reviewSession = ref<LiteratureReviewSession | null>(null);
const loading = ref(false);
const errorMessage = ref("");
const loadingElapsedMs = ref(0);
const activeCitation = ref<ReviewEvidenceCitation | null>(null);
const evidenceDialogVisible = ref(false);
let loadingTimer: ReturnType<typeof setInterval> | null = null;
let sessionPollTimer: ReturnType<typeof setTimeout> | null = null;

const selectionError = computed(() =>
  validateReviewPaperSelection(selectedPaperIds.value),
);
const canGenerateReview = computed(() =>
  topic.value.trim().length >= 3 && selectionError.value === null,
);
const generationReadinessMessage = computed(() => {
  if (topic.value.trim().length < 3) {
    return "请先在第 1 步填写至少 3 个字符的研究主题。";
  }
  if (selectionError.value) return selectionError.value;
  return `准备就绪：将围绕“${topic.value.trim()}”比较 ${selectedPaperIds.value.length} 篇论文。`;
});
const topicSuggestions = [
  "比较相关论文的研究方法，分析共同点与差异。",
  "总结相关论文的实验结果与主要结论。",
  "整理论文明确提出的研究局限和未来研究方向。",
];
const selectedPaperItems = computed(() =>
  selectedPaperIds.value
    .map((id) => papers.value.find((paper) => paper.id === id))
    .filter((paper): paper is PaperListItem => Boolean(paper)),
);
const atSelectionLimit = computed(() => selectedPaperIds.value.length >= 5);
const filteredLibraryPapers = computed(() => {
  const term = paperSearch.value
    .normalize("NFKC")
    .toLocaleLowerCase()
    .trim();
  if (!term) return papers.value;
  return papers.value.filter((paper) => {
    const searchable = `${paper.title} ${paper.authors ?? ""}`
      .normalize("NFKC")
      .toLocaleLowerCase();
    return searchable.includes(term);
  });
});
const hasDetailedCoverage = computed(() => {
  const coverage = review.value?.paper_coverage ?? [];
  return (
    coverage.length > 0
    && coverage.every(
      (item) => typeof item.topic_evidence_count === "number",
    )
  );
});
const availableEvidenceTotal = computed(() => {
  if (!review.value) return 0;
  return hasDetailedCoverage.value
    ? review.value.paper_coverage.reduce(
      (total, item) => total + item.evidence_count,
      0,
    )
    : review.value.sources.length;
});
const topicEvidenceTotal = computed<number | null>(() => {
  if (!review.value || !hasDetailedCoverage.value) return null;
  return review.value.paper_coverage.reduce(
    (total, item) => total + (item.topic_evidence_count ?? 0),
    0,
  );
});
const finalSourcesByPaper = computed(() => {
  const counts = new Map<number, number>();
  const seen = new Set<string>();
  for (const source of review.value?.sources ?? []) {
    const key = `${source.paper_id}:${source.chunk_id}`;
    if (seen.has(key)) continue;
    seen.add(key);
    counts.set(source.paper_id, (counts.get(source.paper_id) ?? 0) + 1);
  }
  return counts;
});
const finalCitedSourceCount = computed(() =>
  [...finalSourcesByPaper.value.values()].reduce(
    (total, count) => total + count,
    0,
  ),
);
const topicMismatchNotice = computed<string | null>(() => {
  const current = review.value;
  if (!current) return null;
  const negativePattern = new RegExp(
    "主题[^。！？]{0,100}(?:不匹配|证据不足|无法支持)"
    + "|没有任何一条涉及"
    + "|未涉及"
    + "|不应外推"
    + "|不应作为[^。！？]{0,80}(?:综述|领域)结论",
  );
  const texts = [
    ...current.sections.map((section) => section.content),
    ...current.dimension_comparison.flatMap((dimension) =>
      dimension.items.map((item) => item.summary),
    ),
  ];
  for (const text of texts) {
    const paragraphs = String(text || "").split(/\n{2,}/);
    const paragraph = paragraphs.find((candidate) => {
      const mentionsTopic = Boolean(
        current.topic && candidate.includes(current.topic),
      );
      return (
        negativePattern.test(candidate)
        && (mentionsTopic || candidate.includes("主题"))
      );
    });
    if (!paragraph) continue;
    const sentences = paragraph
      .split(/(?<=[。！？])/)
      .map((sentence) => sentence.trim())
      .filter(Boolean);
    const notice: string[] = [];
    for (const sentence of sentences.slice(0, 4)) {
      notice.push(sentence);
      if (/(?:本节以下|以下仅|下面仅)/.test(sentence)) break;
    }
    return notice.join("").slice(0, 560);
  }
  return null;
});
const overviewText = computed(() => {
  const current = review.value;
  if (!current) return "";
  if (topicMismatchNotice.value) {
    return "系统保留了主题适配说明，并将所选论文的实际研究内容与主题结论分开呈现。";
  }
  return `本报告围绕“${current.topic}”并列比较 ${current.paper_coverage.length} 篇论文，再将证据放回研究脉络中综合阅读。`;
});
const explicitFutureItems = computed(() =>
  (review.value?.future_work ?? []).filter(
    (item) => item.kind === "explicit",
  ),
);
const inferredFutureItems = computed(() =>
  (review.value?.future_work ?? []).filter(
    (item) => item.kind === "inferred",
  ),
);
const loadingElapsedText = computed(
  () => `${(loadingElapsedMs.value / 1000).toFixed(1)} s`,
);

function applyTopicSuggestion(suggestion: string) {
  topic.value = suggestion;
  void nextTick(() => topicInputRef.value?.focus());
}

function paperMeta(paper: PaperListItem): string {
  const parts: string[] = [];
  const authors = (paper.authors ?? "")
    .split(/[;,，；]/)
    .map((author) => author.trim())
    .filter((author) => author && !author.includes("未知"));
  if (authors.length) {
    const firstAuthor = authors[0].slice(0, 26);
    parts.push(authors.length > 1 ? `${firstAuthor} 等` : firstAuthor);
  }
  if (paper.publication_year) parts.push(String(paper.publication_year));
  if (paper.venue) parts.push(paper.venue);
  return parts.join(" · ") || "本地论文";
}

function availableCountForPaper(item: ReviewPaperCoverage): number | null {
  return typeof item.topic_evidence_count === "number"
    ? item.evidence_count
    : null;
}

function topicCountForPaper(item: ReviewPaperCoverage): number | null {
  return typeof item.topic_evidence_count === "number"
    ? item.topic_evidence_count
    : item.evidence_count;
}

function finalCitationCount(paperId: number): number {
  return finalSourcesByPaper.value.get(paperId) ?? 0;
}

function dimensionCoverageLabel(
  dimension: ReviewDimensionComparison,
): string {
  const covered = dimension.items.filter(
    (item) => item.evidence_status === "covered",
  ).length;
  if (covered === 0) return "当前证据不足";
  if (covered === dimension.items.length) {
    return `${covered} 篇均有证据`;
  }
  return `${covered} / ${dimension.items.length} 篇有证据`;
}

function futureLeadOnly(item: ReviewFutureWorkItem): boolean {
  const text = item.original_evidence.replace(/\s+/g, " ").trim();
  return (
    /(?:opportunities for (?:the )?future research in|future work in|future directions in|future research in)$/i.test(text)
    || /(?:in|to|for|of|about)$/i.test(text)
  );
}

function removePaper(paperId: number) {
  selectedPaperIds.value = selectedPaperIds.value.filter((id) => id !== paperId);
}

function isPaperSelected(paperId: number): boolean {
  return selectedPaperIds.value.includes(paperId);
}

function togglePaperSelection(paperId: number) {
  if (isPaperSelected(paperId)) {
    removePaper(paperId);
    return;
  }
  if (atSelectionLimit.value) {
    ElMessage.warning("最多选择 5 篇论文。");
    return;
  }
  selectedPaperIds.value = [...selectedPaperIds.value, paperId];
}

async function loadPaperLibrary() {
  papersLoading.value = true;
  paperLoadError.value = "";
  try {
    papers.value = await fetchPapers();
  } catch (error) {
    paperLoadError.value = error instanceof ApiError
      ? error.message
      : "无法读取本地论文库，请稍后重试。";
  } finally {
    papersLoading.value = false;
  }
}

function startLoadingClock() {
  const startedAt = performance.now();
  loadingElapsedMs.value = 0;
  if (loadingTimer) clearInterval(loadingTimer);
  loadingTimer = setInterval(() => {
    loadingElapsedMs.value = performance.now() - startedAt;
  }, 100);
}

function stopLoadingClock() {
  if (loadingTimer) clearInterval(loadingTimer);
  loadingTimer = null;
}

function stopSessionPolling() {
  if (sessionPollTimer) clearTimeout(sessionPollTimer);
  sessionPollTimer = null;
}

function syncSessionRoute(reviewId: string) {
  if (route.query.review === reviewId) return;
  void router.replace({
    name: "review",
    query: { ...route.query, review: reviewId },
  });
}

function applySession(session: LiteratureReviewSession) {
  reviewSession.value = session;
  selectedPaperIds.value = [...session.selected_paper_ids];
  topic.value = session.topic;
  includeFutureWork.value = session.include_future_work;
  review.value = session.result;
  errorMessage.value = session.status === "failed"
    ? session.error || "综述生成失败，请稍后重试。"
    : "";
  if (session.status === "queued" || session.status === "running") {
    loading.value = true;
    startLoadingClock();
  } else {
    loading.value = false;
    stopLoadingClock();
  }
}

async function pollSession(reviewId: string) {
  stopSessionPolling();
  try {
    const session = await fetchLiteratureReviewSession(reviewId);
    applySession(session);
    if (session.status === "queued" || session.status === "running") {
      sessionPollTimer = setTimeout(() => void pollSession(reviewId), 1500);
    }
  } catch (error) {
    errorMessage.value = error instanceof ApiError
      ? error.message
      : "综述任务状态读取失败。";
    sessionPollTimer = setTimeout(() => void pollSession(reviewId), 2500);
  }
}

async function restoreReviewSession(reviewId?: string) {
  try {
    const session = reviewId
      ? await fetchLiteratureReviewSession(reviewId)
      : await fetchLatestLiteratureReviewSession();
    if (!session) return;
    applySession(session);
    syncSessionRoute(session.review_id);
    if (session.status === "queued" || session.status === "running") {
      await pollSession(session.review_id);
    }
  } catch (error) {
    if (error instanceof ApiError && error.status === 404 && reviewId) {
      errorMessage.value = "上次综述任务已不存在，可重新开始。";
      return;
    }
    ElMessage.error(
      error instanceof ApiError ? error.message : "恢复综述任务失败。",
    );
  }
}

async function loadSavedReview() {
  await restoreReviewSession();
  if (!reviewSession.value && !errorMessage.value) {
    ElMessage.info("暂无可载入的已保存综述。");
  }
}

async function generateReview() {
  const validation = validateReviewPaperSelection(selectedPaperIds.value);
  if (validation) {
    ElMessage.warning(validation);
    return;
  }
  if (topic.value.trim().length < 3) {
    ElMessage.warning("请输入至少 3 个字符的综述主题。");
    return;
  }
  loading.value = true;
  errorMessage.value = "";
  startLoadingClock();
  try {
    const session = await createLiteratureReviewSession(
      buildReviewRequest(
        selectedPaperIds.value,
        topic.value,
        includeFutureWork.value,
      ),
    );
    applySession(session);
    syncSessionRoute(session.review_id);
    await pollSession(session.review_id);
  } catch (error) {
    errorMessage.value = error instanceof ApiError
      ? error.message
      : "生成综述失败，请稍后重试。";
  } finally {
    if (reviewSession.value?.status !== "queued"
      && reviewSession.value?.status !== "running") {
      stopLoadingClock();
      loading.value = false;
    }
  }
}

function retryReview() {
  if (reviewSession.value?.status === "failed") {
    loading.value = true;
    errorMessage.value = "";
    void retryLiteratureReviewSession(reviewSession.value.review_id)
      .then((session) => {
        applySession(session);
        return pollSession(session.review_id);
      })
      .catch((error) => {
        loading.value = false;
        errorMessage.value = error instanceof ApiError
          ? error.message
          : "综述重试失败。";
      });
    return;
  }
  void generateReview();
}

function startNewReview() {
  stopSessionPolling();
  stopLoadingClock();
  evidenceDialogVisible.value = false;
  activeCitation.value = null;
  reviewSession.value = null;
  review.value = null;
  selectedPaperIds.value = [];
  topic.value = "";
  paperSearch.value = "";
  includeFutureWork.value = true;
  loading.value = false;
  errorMessage.value = "";
  void router.replace({ name: "review" });
}

function openCitation(citation: ReviewEvidenceCitation) {
  router.push(paperPageRoute(citation.paper_id, citation.page_number));
}

function showCitation(citation: ReviewEvidenceCitation) {
  activeCitation.value = citation;
  evidenceDialogVisible.value = true;
}

function openActiveCitation() {
  if (!activeCitation.value) return;
  const citation = activeCitation.value;
  evidenceDialogVisible.value = false;
  openCitation(citation);
}

function openFutureWork(item: ReviewFutureWorkItem) {
  router.push(paperPageRoute(item.paper_id, item.page_number));
}

onMounted(async () => {
  await loadPaperLibrary();
  const requestedReviewId = typeof route.query.review === "string"
    ? route.query.review
    : undefined;
  await restoreReviewSession(requestedReviewId);
});

onUnmounted(() => {
  stopLoadingClock();
  stopSessionPolling();
});
</script>

<style scoped>
.review-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-width: 1180px;
  margin: 0 auto;
}

.review-workspace {
  padding: 20px;
}

.review-cover,
.coverage,
.comparison,
.review-section,
.empty-future {
  padding: 20px;
}

.review-form h2,
.review-section h3 {
  margin: 0 0 8px;
}

.workspace-heading {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.workspace-heading {
  margin-bottom: 18px;
}

.workspace-heading > div:first-child {
  min-width: 0;
}

.workspace-actions {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 8px;
}

.workspace-heading h2 {
  margin: 4px 0 5px;
  font-size: 22px;
  letter-spacing: -0.025em;
}

.workspace-heading p {
  margin: 0;
}

.review-form-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 300px;
  gap: 18px;
}

.review-form {
  min-width: 0;
}

.selected-papers {
  padding: 14px;
  background: var(--color-bg-subtle);
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-lg);
}

.selected-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 9px;
  border-bottom: 1px solid var(--color-border-subtle);
}

.selected-heading span {
  color: var(--color-text-tertiary);
  font-size: 11px;
}

.selected-papers article {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 9px 0;
  border-bottom: 1px solid var(--color-border-subtle);
}

.selected-papers article > div {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
}

.selected-papers article strong {
  display: -webkit-box;
  overflow: hidden;
  color: var(--color-text-primary);
  font-size: 12px;
  line-height: 1.45;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.selected-papers article span {
  color: var(--color-text-tertiary);
  font-size: 10px;
}

.selected-papers article button {
  width: 22px;
  height: 22px;
  flex: 0 0 auto;
  color: var(--color-text-tertiary);
  cursor: pointer;
  background: transparent;
  border: 0;
  border-radius: var(--radius-sm);
  font-size: 16px;
}

.selected-papers article button:hover {
  color: var(--color-danger);
  background: var(--color-danger-soft);
}

.selection-note {
  margin: 10px 0 0;
  color: var(--color-text-tertiary);
  font-size: 10px;
  line-height: 1.55;
}

.form-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.form-actions > div {
  display: flex;
  flex-direction: column;
}

.form-actions strong {
  font-size: 18px;
}

.form-actions span {
  color: var(--color-text-tertiary);
  font-size: 10px;
}

.form-error,
.error-box {
  color: var(--color-danger);
}

.error-box {
  display: flex;
  justify-content: space-between;
  background: var(--color-danger-soft);
}

.generation-status {
  padding: 10px 12px;
  margin: 10px 0 0;
  color: var(--color-warning);
  background: var(--color-warning-soft);
  border-radius: var(--radius-md);
  font-size: 12px;
}

.generation-loading {
  display: grid;
  grid-template-columns: 300px minmax(0, 1fr);
  gap: 24px;
  padding: 20px;
}

.generation-loading h3 {
  margin: 4px 0;
}

.generation-loading p {
  margin: 0;
}

.review-cover h2 {
  margin: 12px 0 6px;
  line-height: 1.35;
  overflow-wrap: anywhere;
  word-break: normal;
}

.review-cover {
  display: grid;
  min-width: 0;
  align-items: start;
  grid-template-columns: minmax(0, 1fr) minmax(280px, 380px);
  gap: 18px 24px;
}

.cover-heading {
  min-width: 0;
}

.cover-metrics {
  display: grid;
  min-width: 0;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}

.cover-metrics div {
  display: flex;
  min-width: 0;
  padding: 10px 12px;
  background: color-mix(in srgb, var(--color-surface) 72%, transparent);
  border-radius: var(--radius-md);
  flex-direction: column;
}

.cover-metrics strong {
  font-size: 20px;
}

.cover-metrics span {
  color: var(--color-text-tertiary);
  font-size: 10px;
  white-space: nowrap;
}

.disclaimer {
  grid-column: 1 / -1;
  margin: 0;
  color: var(--color-warning);
  background: var(--color-warning-soft);
  border-radius: 8px;
  padding: 10px 12px;
}

.review-content {
  white-space: pre-wrap;
  line-height: 1.8;
}

.citation-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.evidence-details {
  margin-top: 10px;
  padding: 10px 12px;
  background: var(--color-bg-subtle);
  border-radius: 8px;
}

.evidence-details p,
.future-item blockquote {
  white-space: pre-wrap;
  color: var(--color-text-secondary);
}

.comparison-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.comparison-card {
  min-width: 0;
  padding: 14px;
  background: var(--color-bg-subtle);
  border-radius: 10px;
}

.comparison-card h4 {
  margin: 0 0 10px;
}

.comparison-item {
  padding: 10px 0;
  border-top: 1px solid var(--line);
}

.comparison-item-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.comparison-item-head strong {
  min-width: 0;
  overflow-wrap: anywhere;
}

.comparison-item-head :deep(.el-tag) {
  flex: 0 0 auto;
}

.comparison-item p {
  line-height: 1.65;
  color: var(--color-text-secondary);
}

@media (max-width: 900px) {
  .review-form-grid,
  .generation-loading {
    grid-template-columns: 1fr;
  }

  .comparison-grid {
    grid-template-columns: 1fr;
  }

  .workspace-heading {
    flex-direction: column;
  }

  .workspace-actions {
    justify-content: flex-start;
  }

  .review-cover {
    grid-template-columns: 1fr;
  }

  .disclaimer {
    grid-column: auto;
  }
}

@media (max-width: 620px) {
  .review-workspace,
  .review-cover,
  .coverage,
  .comparison,
  .review-section,
  .empty-future {
    padding: 15px;
  }

  .cover-metrics {
    width: 100%;
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }

  .form-actions {
    align-items: stretch;
    flex-direction: column;
  }

  .form-actions :deep(.el-button) {
    width: 100%;
  }
}

@media (max-width: 420px) {
  .cover-metrics {
    grid-template-columns: 1fr;
  }

  .cover-metrics span {
    white-space: normal;
  }
}

.future-item + .future-item {
  border-top: 1px solid var(--line);
  margin-top: 16px;
  padding-top: 16px;
}

.future-head {
  display: flex;
  align-items: center;
  gap: 10px;
}

/* Reading workspace */
.review-page {
  gap: 24px;
  max-width: 1120px;
}

.page-intro {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 24px;
  padding: 2px 2px 0;
}

.page-intro h1 {
  margin: 0;
  color: var(--color-text-primary);
  font-size: clamp(28px, 3vw, 36px);
  font-weight: 680;
  letter-spacing: -0.04em;
  line-height: 1.15;
}

.page-intro p {
  max-width: 680px;
  margin: 10px 0 0;
  color: var(--color-text-secondary);
  font-size: 15px;
  line-height: 1.7;
}

.page-actions {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 6px;
}

.task-workspace,
.report-overview,
.comparison-section,
.synthesis-section,
.future-section,
.evidence-overview {
  padding: 24px;
}

.section-heading {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
  margin-bottom: 20px;
}

.section-heading > div {
  min-width: 0;
}

.section-heading h2 {
  margin: 0;
  color: var(--color-text-primary);
  font-size: 20px;
  letter-spacing: -0.02em;
}

.section-heading p {
  margin: 5px 0 0;
  line-height: 1.6;
}

.saved-state {
  flex: 0 0 auto;
  color: var(--color-text-tertiary);
  font-size: 12px;
}

.review-form-grid {
  grid-template-columns: minmax(0, 1fr) minmax(270px, 320px);
  gap: 28px;
  align-items: start;
}

.selected-papers {
  padding: 18px;
  background: var(--color-bg-subtle);
  border-color: var(--color-border-subtle);
  border-radius: var(--radius-lg);
}

.selected-papers article {
  gap: 12px;
  padding: 12px 0;
}

.selected-papers article strong {
  color: var(--color-text-primary);
  font-size: 13px;
  line-height: 1.5;
  -webkit-line-clamp: 3;
}

.selected-papers article span {
  margin-top: 4px;
  color: var(--color-text-tertiary);
  font-size: 11px;
  line-height: 1.4;
}

.selected-papers article button {
  width: 26px;
  height: 26px;
  border: 0;
  font-size: 18px;
  line-height: 1;
}

.empty-selection {
  display: flex;
  min-height: 112px;
  align-items: center;
  justify-content: center;
  padding: 18px 8px;
  color: var(--color-text-tertiary);
  text-align: center;
  flex-direction: column;
  gap: 5px;
}

.empty-selection strong {
  color: var(--color-text-secondary);
  font-size: 13px;
}

.empty-selection span,
.selection-note {
  font-size: 11px;
  line-height: 1.6;
}

.form-actions {
  padding-top: 2px;
}

.selection-count strong {
  font-size: 19px;
  font-weight: 650;
}

.selection-count span {
  margin-top: 2px;
  font-size: 11px;
}

.generation-loading {
  grid-template-columns: minmax(220px, 300px) minmax(0, 1fr);
  padding: 24px;
}

.generation-loading h2 {
  margin: 0;
  font-size: 20px;
}

.generation-loading p {
  margin-top: 8px;
  line-height: 1.65;
}

.empty-workspace {
  padding: 34px 24px;
  color: var(--color-text-secondary);
  text-align: center;
}

.empty-workspace h2 {
  margin: 0;
  color: var(--color-text-primary);
  font-size: 18px;
}

.empty-workspace p {
  max-width: 640px;
  margin: 8px auto 0;
  line-height: 1.7;
}

.report-overview {
  padding: 30px;
}

.report-heading {
  min-width: 0;
}

.context-line {
  margin: 0 0 10px;
  color: var(--color-primary);
  font-size: 12px;
  font-weight: 650;
  letter-spacing: 0.08em;
}

.report-heading h1 {
  max-width: 900px;
  margin: 0;
  color: var(--color-text-primary);
  font-size: clamp(24px, 3vw, 32px);
  line-height: 1.35;
  letter-spacing: -0.035em;
  overflow-wrap: anywhere;
}

.report-topic {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin: 16px 0 0;
}

.report-topic span {
  color: var(--color-text-tertiary);
  font-size: 12px;
}

.report-topic strong {
  color: var(--color-text-secondary);
  font-weight: 550;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.report-facts {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 18px;
  padding: 18px 0;
  margin-top: 20px;
  border-top: 1px solid var(--color-border-subtle);
  border-bottom: 1px solid var(--color-border-subtle);
  color: var(--color-text-secondary);
  font-size: 13px;
}

.report-facts span {
  position: relative;
}

.report-facts span + span::before {
  position: absolute;
  left: -10px;
  color: var(--color-border-strong, var(--color-text-tertiary));
  content: "·";
}

.report-facts .fact-warning {
  color: var(--color-warning);
  font-weight: 600;
}

.report-summary {
  max-width: 820px;
  margin: 18px 0 0;
  color: var(--color-text-secondary);
  font-size: 14px;
  line-height: 1.8;
}

.topic-mismatch {
  padding: 20px 22px;
  color: var(--color-text-primary);
  background: var(--color-warning-soft);
  border-left: 4px solid var(--color-warning);
  border-radius: var(--radius-md);
}

.topic-mismatch h2 {
  margin: 0 0 8px;
  color: var(--color-warning);
  font-size: 17px;
}

.topic-mismatch p {
  margin: 0;
  line-height: 1.75;
  overflow-wrap: anywhere;
}

.topic-mismatch .mismatch-boundary {
  margin-top: 8px;
  color: var(--color-text-secondary);
  font-size: 13px;
}

.dimension-list {
  display: flex;
  flex-direction: column;
}

.dimension-block {
  padding: 26px 0;
  border-top: 1px solid var(--color-border-subtle);
}

.dimension-block:first-child {
  padding-top: 4px;
  border-top: 0;
}

.dimension-block:last-child {
  padding-bottom: 0;
}

.dimension-heading {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
}

.dimension-heading h3 {
  margin: 0;
  color: var(--color-text-primary);
  font-size: 18px;
}

.dimension-heading span {
  color: var(--color-text-tertiary);
  font-size: 12px;
}

.paper-comparison-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 18px;
  align-items: stretch;
}

.comparison-item {
  display: flex;
  min-width: 0;
  padding: 16px 17px;
  background: var(--color-bg-subtle);
  border: 0;
  border-radius: var(--radius-lg);
  flex-direction: column;
}

.comparison-item.claim-inference {
  background: var(--color-warning-soft);
}

.comparison-item.claim-insufficient_evidence {
  background: transparent;
  box-shadow: inset 0 0 0 1px var(--color-border-subtle);
}

.comparison-item-head {
  align-items: flex-start;
  gap: 14px;
}

.comparison-item-head h4 {
  min-width: 0;
  margin: 0;
  color: var(--color-text-primary);
  font-size: 13px;
  font-weight: 650;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.comparison-item > p {
  margin: 10px 0 0;
  color: var(--color-text-secondary);
  font-size: 14px;
  line-height: 1.75;
  overflow-wrap: anywhere;
}

.claim-kind {
  flex: 0 0 auto;
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
}

.claim-kind-evidence {
  color: var(--color-success);
}

.claim-kind-inference {
  color: var(--color-warning);
}

.claim-kind-insufficient_evidence {
  color: var(--color-text-tertiary);
}

.citation-list {
  gap: 4px 12px;
  margin-top: 12px;
}

.citation-link {
  min-height: 0 !important;
  padding: 2px 0 !important;
  font-size: 12px !important;
  font-weight: 550;
}

.synthesis-flow {
  max-width: 860px;
  margin: 0 auto;
}

.synthesis-block {
  padding: 22px 0;
  border-top: 1px solid var(--color-border-subtle);
}

.synthesis-block:first-child {
  padding-top: 2px;
  border-top: 0;
}

.synthesis-block:last-child {
  padding-bottom: 0;
}

.synthesis-block h3 {
  margin: 0 0 10px;
  color: var(--color-text-primary);
  font-size: 17px;
}

.review-content {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: 15px;
  line-height: 1.9;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.future-section {
  padding-bottom: 12px;
}

.future-group {
  padding: 4px 0 22px;
}

.future-group + .future-group {
  padding-top: 24px;
  border-top: 1px solid var(--color-border-subtle);
}

.future-group > h3 {
  margin: 0 0 6px;
  color: var(--color-text-primary);
  font-size: 16px;
}

.group-note {
  margin: 0 0 14px;
  color: var(--color-warning);
  font-size: 12px;
  line-height: 1.6;
}

.future-item {
  padding: 18px 0;
  border-top: 1px solid var(--color-border-subtle);
}

.future-group > h3 + .future-item {
  border-top: 0;
}

.future-item + .future-item {
  padding-top: 18px;
  margin-top: 0;
}

.future-item-inferred {
  padding-right: 16px;
  padding-left: 16px;
  margin: 0 0 12px;
  background: var(--color-warning-soft);
  border: 0;
  border-radius: var(--radius-md);
}

.future-head {
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
}

.future-head h4 {
  min-width: 0;
  margin: 0;
  color: var(--color-text-primary);
  font-size: 13px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.future-kind {
  flex: 0 0 auto;
  font-size: 11px;
  font-weight: 600;
}

.future-kind-explicit {
  color: var(--color-success);
}

.future-kind-inferred {
  color: var(--color-warning);
}

.future-item > p {
  max-width: 800px;
  margin: 10px 0 0;
  color: var(--color-text-secondary);
  line-height: 1.75;
}

.future-caution {
  padding: 9px 11px;
  background: var(--color-bg-subtle);
  border-radius: var(--radius-sm);
  font-size: 12px;
}

.source-disclosure {
  margin-top: 12px;
  color: var(--color-text-tertiary);
  font-size: 12px;
}

.source-disclosure summary {
  width: fit-content;
  color: var(--color-text-tertiary);
  cursor: pointer;
}

.source-disclosure p {
  max-width: 800px;
  margin: 10px 0 0;
  padding: 12px 14px;
  color: var(--color-text-secondary);
  background: var(--color-bg-subtle);
  border-radius: var(--radius-md);
  font-family: Georgia, "Noto Serif SC", serif;
  font-size: 13px;
  line-height: 1.75;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.empty-note {
  margin: 4px 0 14px;
  color: var(--color-text-tertiary);
}

.evidence-overview {
  padding-top: 0;
  padding-bottom: 0;
}

.evidence-overview > details > summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  padding: 20px 0;
  cursor: pointer;
  list-style: none;
}

.evidence-overview > details > summary::-webkit-details-marker {
  display: none;
}

.evidence-overview > details > summary::after {
  color: var(--color-text-tertiary);
  content: "＋";
  font-size: 18px;
}

.evidence-overview > details[open] > summary::after {
  content: "－";
}

.evidence-overview summary > div {
  min-width: 0;
}

.evidence-overview summary h2 {
  margin: 0;
  color: var(--color-text-primary);
  font-size: 16px;
}

.evidence-overview summary p {
  margin: 4px 0 0;
  color: var(--color-text-tertiary);
  font-size: 12px;
  line-height: 1.55;
}

.evidence-overview-body {
  padding: 4px 0 22px;
  border-top: 1px solid var(--color-border-subtle);
}

.evidence-statistics {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  padding: 18px 0;
}

.evidence-statistics div {
  display: flex;
  min-width: 0;
  padding: 13px 14px;
  background: var(--color-bg-subtle);
  border-radius: var(--radius-md);
  flex-direction: column;
}

.evidence-statistics strong {
  color: var(--color-text-primary);
  font-size: 21px;
  font-weight: 650;
}

.evidence-statistics span {
  margin-top: 2px;
  color: var(--color-text-tertiary);
  font-size: 11px;
}

.coverage-table {
  overflow: hidden;
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-md);
}

.coverage-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 96px 96px 96px;
  gap: 12px;
  align-items: center;
  padding: 11px 14px;
  border-top: 1px solid var(--color-border-subtle);
  color: var(--color-text-secondary);
  font-size: 12px;
}

.coverage-row:first-child {
  border-top: 0;
}

.coverage-header {
  color: var(--color-text-tertiary);
  background: var(--color-bg-subtle);
  font-size: 11px;
}

.coverage-row strong {
  min-width: 0;
  color: var(--color-text-primary);
  font-weight: 550;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.coverage-row span:not(:first-child) {
  text-align: center;
}

.technical-details {
  display: grid;
  grid-template-columns: minmax(140px, 0.35fr) minmax(0, 1fr);
  gap: 12px 24px;
  margin: 18px 0 0;
}

.technical-details div {
  min-width: 0;
}

.technical-details dt {
  color: var(--color-text-tertiary);
  font-size: 11px;
}

.technical-details dd {
  margin: 4px 0 0;
  color: var(--color-text-secondary);
  font-size: 12px;
  line-height: 1.6;
}

.disclaimer {
  grid-column: auto;
  padding: 0;
  margin: 20px 0 0;
  color: var(--color-text-tertiary);
  background: transparent;
  font-size: 11px;
  line-height: 1.65;
}

.dialog-evidence-head h3 {
  margin: 0;
  color: var(--color-text-primary);
  font-size: 17px;
  line-height: 1.5;
}

.dialog-evidence-head p {
  margin: 6px 0 0;
  color: var(--color-text-tertiary);
  font-size: 12px;
}

.dialog-evidence-head p span {
  margin-left: 10px;
  opacity: 0.72;
}

.dialog-source {
  margin-top: 18px;
}

.dialog-source p {
  max-height: min(52vh, 480px);
  overflow-y: auto;
}

.dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

@media (max-width: 900px) {
  .page-intro,
  .section-heading {
    flex-direction: column;
  }

  .page-actions {
    align-self: flex-start;
  }

  .review-form-grid,
  .generation-loading {
    grid-template-columns: 1fr;
  }

  .paper-comparison-grid {
    grid-template-columns: 1fr;
  }

  .report-overview {
    padding: 24px;
  }
}

@media (max-width: 680px) {
  .review-page {
    gap: 18px;
  }

  .page-intro h1 {
    font-size: 28px;
  }

  .task-workspace,
  .report-overview,
  .comparison-section,
  .synthesis-section,
  .future-section {
    padding: 18px;
  }

  .evidence-statistics {
    grid-template-columns: 1fr;
  }

  .coverage-table {
    overflow-x: auto;
  }

  .coverage-row {
    min-width: 580px;
  }

  .technical-details {
    grid-template-columns: 1fr;
  }

  .future-head,
  .comparison-item-head {
    flex-direction: column;
  }

  .form-actions {
    align-items: stretch;
    flex-direction: column;
  }

  .form-actions :deep(.el-button) {
    width: 100%;
  }
}

/* Paper selection workspace */
.review-form-container {
  min-width: 0;
}

.paper-picker {
  padding: 4px 0 2px;
  margin-bottom: 14px;
}

.paper-picker-heading {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 12px;
}

.paper-picker-heading h3 {
  margin: 0;
  color: var(--color-text-primary);
  font-size: 16px;
}

.paper-picker-heading p {
  margin: 5px 0 0;
  color: var(--color-text-tertiary);
  font-size: 12px;
  line-height: 1.55;
}

.paper-picker-heading > span {
  flex: 0 0 auto;
  color: var(--color-text-tertiary);
  font-size: 12px;
}

.paper-picker-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.08fr) minmax(280px, 0.92fr);
  gap: 18px;
  align-items: start;
}

.paper-library-panel {
  min-width: 0;
  padding: 16px;
  background: var(--color-surface);
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-lg);
}

.library-heading,
.selected-heading {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--color-border-subtle);
}

.library-heading > div,
.selected-heading > div {
  display: flex;
  min-width: 0;
  flex-direction: column;
}

.library-heading h4,
.selected-heading h4 {
  margin: 0;
  color: var(--color-text-primary);
  font-size: 13px;
}

.library-heading span,
.selected-heading span {
  margin-top: 3px;
  color: var(--color-text-tertiary);
  font-size: 11px;
}

.paper-search {
  margin-top: 12px;
}

.search-scope-note {
  margin: 6px 0 0;
  color: var(--color-text-tertiary);
  font-size: 11px;
}

.paper-library-list {
  max-height: 430px;
  padding-top: 7px;
  margin-top: 10px;
  overflow-y: auto;
  scrollbar-width: thin;
}

.paper-option {
  display: grid;
  width: 100%;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 14px;
  align-items: center;
  padding: 11px 10px;
  color: inherit;
  text-align: left;
  cursor: pointer;
  background: transparent;
  border: 0;
  border-radius: var(--radius-md);
  transition:
    background-color 0.16s ease,
    color 0.16s ease;
}

.paper-option:hover {
  background: var(--color-bg-subtle);
}

.paper-option.selected {
  background: var(--color-primary-soft);
}

.paper-option.disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.paper-option-content {
  display: flex;
  min-width: 0;
  flex-direction: column;
}

.paper-option-content strong {
  display: -webkit-box;
  overflow: hidden;
  color: var(--color-text-primary);
  font-size: 13px;
  font-weight: 580;
  line-height: 1.45;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.paper-option-content small {
  margin-top: 4px;
  overflow: hidden;
  color: var(--color-text-tertiary);
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.paper-option-state {
  color: var(--color-primary);
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
}

.paper-option.disabled .paper-option-state {
  color: var(--color-text-tertiary);
}

.library-state {
  display: flex;
  min-height: 170px;
  align-items: center;
  justify-content: center;
  padding: 24px 16px;
  color: var(--color-text-tertiary);
  text-align: center;
  flex-direction: column;
  gap: 6px;
}

.library-state strong {
  color: var(--color-text-secondary);
  font-size: 13px;
}

.library-state span {
  max-width: 320px;
  font-size: 11px;
  line-height: 1.6;
}

.library-state.error-state strong {
  color: var(--color-danger);
}

.paper-picker-grid .selected-papers {
  min-width: 0;
  padding: 16px;
}

.paper-picker-grid .selected-papers article {
  align-items: flex-start;
  padding: 12px 0;
}

.paper-picker-grid .selected-papers article > div {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
}

.paper-picker-grid .selected-papers article strong {
  display: block;
  overflow: visible;
  color: var(--color-text-primary);
  font-size: 13px;
  line-height: 1.45;
  -webkit-line-clamp: unset;
}

.paper-picker-grid .selected-papers article span {
  margin-top: 4px;
  color: var(--color-text-tertiary);
  font-size: 11px;
}

.selected-papers .remove-paper-button {
  width: auto;
  height: auto;
  flex: 0 0 auto;
  padding: 3px 5px;
  color: var(--color-text-tertiary);
  font-size: 11px;
  line-height: 1.4;
}

.selected-papers .remove-paper-button:hover {
  color: var(--color-danger);
  background: var(--color-danger-soft);
}

.selection-limit-note {
  padding: 9px 10px;
  margin: 12px 0 0;
  color: var(--color-warning);
  background: var(--color-warning-soft);
  border-radius: var(--radius-sm);
  font-size: 11px;
  line-height: 1.5;
}

.discovery-guidance {
  padding-top: 14px;
  margin: 16px 0 0;
  color: var(--color-text-tertiary);
  border-top: 1px solid var(--color-border-subtle);
  font-size: 12px;
  line-height: 1.65;
}

.discovery-guidance a {
  color: var(--color-primary);
  font-weight: 600;
  text-decoration: none;
}

.discovery-guidance a:hover {
  text-decoration: underline;
}

@media (max-width: 900px) {
  .paper-picker-grid {
    grid-template-columns: 1fr;
  }

  .paper-library-list {
    max-height: 360px;
  }
}

@media (max-width: 560px) {
  .paper-picker-heading {
    flex-direction: column;
    gap: 5px;
  }

  .paper-option {
    gap: 8px;
    padding: 11px 8px;
  }
}

/* Three-step review workflow */
.review-page {
  gap: 18px;
}

.task-workspace {
  padding: 20px 22px;
}

.workflow-step {
  padding: 0 0 20px;
}

.topic-step {
  padding-bottom: 18px;
  border-bottom: 1px solid var(--color-border-subtle);
}

.workflow-step.paper-picker {
  padding: 20px 0 16px;
  margin: 0;
}

.step-heading {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  gap: 12px;
  align-items: start;
  margin-bottom: 14px;
}

.step-label {
  display: inline-flex;
  align-items: center;
  min-height: 24px;
  padding: 2px 9px;
  color: var(--color-primary);
  background: var(--color-primary-soft);
  border-radius: var(--radius-pill);
  font-size: 11px;
  font-weight: 650;
  white-space: nowrap;
}

.step-heading h2,
.action-step h2 {
  margin: 0;
  color: var(--color-text-primary);
  font-size: 18px;
  letter-spacing: -0.02em;
}

.step-heading p,
.action-step p {
  margin: 5px 0 0;
  color: var(--color-text-tertiary);
  font-size: 12px;
  line-height: 1.55;
}

.step-summary {
  align-self: center;
  color: var(--color-text-tertiary);
  font-size: 12px;
  white-space: nowrap;
}

.topic-field {
  margin-bottom: 10px;
}

.topic-field :deep(.el-form-item__content) {
  line-height: 1.4;
}

.topic-suggestions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
}

.topic-suggestions > span {
  margin-right: 2px;
  color: var(--color-text-tertiary);
  font-size: 11px;
}

.topic-suggestions button {
  padding: 5px 10px;
  color: var(--color-text-secondary);
  text-align: left;
  cursor: pointer;
  background: var(--color-bg-subtle);
  border: 1px solid transparent;
  border-radius: var(--radius-pill);
  font-size: 11px;
  line-height: 1.45;
  transition:
    color 0.16s ease,
    border-color 0.16s ease,
    background-color 0.16s ease;
}

.topic-suggestions button:hover {
  color: var(--color-primary);
  background: var(--color-primary-soft);
  border-color: var(--color-primary-border);
}

.workflow-step .paper-library-list {
  max-height: 340px;
}

.workflow-action-bar {
  position: sticky;
  bottom: 14px;
  z-index: 5;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
  padding: 13px 15px;
  margin: 0 0 12px;
  background: var(--color-surface-overlay, var(--color-surface));
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-lg);
  box-shadow: 0 7px 22px color-mix(in srgb, var(--color-text-primary) 10%, transparent);
}

.action-step {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 12px;
}

.action-step > div {
  min-width: 0;
}

.action-step h2 {
  font-size: 16px;
}

.action-step p {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.action-step p.ready {
  color: var(--color-success);
}

.action-controls {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 14px;
}

.action-controls :deep(.el-checkbox__label) {
  font-size: 12px;
}

@media (max-width: 900px) {
  .workflow-action-bar {
    position: static;
    align-items: stretch;
    flex-direction: column;
  }

  .action-controls {
    justify-content: space-between;
  }
}

@media (max-width: 680px) {
  .task-workspace {
    padding: 16px;
  }

  .step-heading {
    grid-template-columns: 1fr;
    gap: 7px;
  }

  .step-summary {
    justify-self: start;
  }

  .action-step {
    align-items: flex-start;
  }

  .action-step p {
    white-space: normal;
  }

  .action-controls {
    align-items: stretch;
    flex-direction: column;
  }

  .action-controls :deep(.el-button) {
    width: 100%;
  }
}
</style>
