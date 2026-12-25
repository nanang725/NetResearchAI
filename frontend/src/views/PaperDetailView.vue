<template>
  <div class="detail" v-loading="loading">
    <template v-if="paper">
      <section class="page-card document-hero">
        <div>
          <p class="eyebrow">PAPER READER · PERSISTED STRUCTURE</p>
          <h2>{{ paper.title }}</h2>
          <p class="authors">
            {{ paper.authors || "PDF 元数据中未提供作者信息" }}
          </p>
          <div class="metadata-tags">
            <el-tag v-if="paper.publication_year" effect="plain">
              {{ paper.publication_year }}
            </el-tag>
            <el-tag v-if="paper.venue" effect="plain">{{ paper.venue }}</el-tag>
            <el-tag :type="paper.index_status === 'indexed' ? 'success' : 'info'" effect="plain">
              索引 {{ statusLabel(paper.index_status) }}
            </el-tag>
          </div>
        </div>
        <div class="hero-actions">
          <span class="filename mono">{{ paper.original_filename }}</span>
          <el-button plain :icon="Back" @click="router.push({ name: 'library' })">
            返回论文库
          </el-button>
        </div>
      </section>

      <div class="reader-layout">
        <section class="page-card reader">
          <div class="reader-head">
            <div>
              <p class="eyebrow">READING SURFACE</p>
              <h3>第 {{ currentPage }} / {{ paper.page_count }} 页</h3>
              <p class="muted">
                默认显示原始 PDF；结构化与纯文本模式用于辅助阅读。
              </p>
            </div>
            <el-pagination
              v-if="paper.pages.length"
              layout="prev, pager, next, jumper"
              :page-size="1"
              :total="paper.pages.length"
              v-model:current-page="currentPage"
              background
            />
          </div>

          <div v-if="paper" class="reader-toolbar">
            <el-radio-group v-model="viewMode" size="small">
              <el-radio-button value="pdf">原始 PDF</el-radio-button>
              <el-radio-button value="structured">结构化阅读</el-radio-button>
              <el-radio-button value="text">纯文本阅读</el-radio-button>
            </el-radio-group>

            <div v-if="current" class="translation-controls">
              <el-select v-model="translationDirection" size="small" style="width: 150px">
                <el-option label="英文 → 中文" value="en_to_zh" />
                <el-option label="中文 → 英文" value="zh_to_en" />
              </el-select>
              <el-button
                type="primary"
                size="small"
                :loading="translationLoading[pageTranslationKey]"
                @click="translatePage"
              >
                翻译整页
              </el-button>
            </div>
          </div>

          <article v-if="current && viewMode !== 'pdf'" class="page-content">
            <header class="page-header">
              <div>
                <strong>Page {{ current.page_number }}</strong>
                <span>{{ current.char_count }} 字符 · {{ statusLabel(current.parse_status) }}</span>
              </div>
              <el-tag :type="current.parse_status === 'parsed' ? 'success' : 'warning'" effect="plain">
                {{ statusLabel(current.parse_status) }}
              </el-tag>
            </header>
            <div v-if="current.ocr_error" class="reader-alert warning">
              {{ current.ocr_error }}
            </div>

            <div v-if="translationErrors[pageTranslationKey]" class="translation-error">
              <span>整页翻译失败：{{ translationErrors[pageTranslationKey] }}</span>
              <el-button link type="primary" @click="translatePage">重试</el-button>
            </div>
            <section
              v-if="translations[pageTranslationKey]"
              class="page-translation"
            >
              <div>
                <h4>页面原文</h4>
                <pre>{{ translations[pageTranslationKey].original_text }}</pre>
              </div>
              <div>
                <h4>{{ translations[pageTranslationKey].target_language }}译文</h4>
                <pre>{{ translations[pageTranslationKey].translated_text }}</pre>
              </div>
              <p class="translation-disclaimer">
                {{ translations[pageTranslationKey].disclaimer }}
              </p>
            </section>

            <pre v-if="viewMode === 'text'">{{ current.text || `（本页没有可用文本：${statusLabel(current.parse_status)}。）` }}</pre>

            <template v-else>
              <div v-if="orderedElements.length" class="element-list">
                <section
                  v-for="element in orderedElements"
                  :id="`element-${element.id}`"
                  :key="element.id"
                  class="element-item"
                  :class="`element-${element.element_type}`"
                >
                  <h4 v-if="element.element_type === 'section'" class="section-title">
                    {{ element.text || "该元素没有可显示文本。" }}
                  </h4>

                  <div
                    v-else-if="element.element_type === 'table' && tableRows(element).length"
                    class="table-extraction"
                    role="group"
                    aria-label="表格解析文本"
                  >
                    <div class="element-kind-label">表格解析文本</div>
                    <p class="table-extraction-note">
                      以下内容仅按解析结果展示，不代表原始表格排版。
                    </p>
                    <div class="table-extraction-scroll">
                      <div
                        v-for="(row, rowIndex) in tableRows(element)"
                        :key="rowIndex"
                        class="table-extraction-row"
                      >
                        <span
                          v-for="(cell, cellIndex) in row"
                          :key="cellIndex"
                        >{{ cell }}</span>
                      </div>
                    </div>
                  </div>

                  <div
                    v-else-if="element.element_type === 'figure'"
                    class="figure-unavailable"
                    role="note"
                  >
                    <p class="figure-unavailable-title">图片资源不可用</p>
                    <p>当前解析结果未提供可直接展示的图像资源。</p>
                  </div>

                  <pre
                    v-else-if="element.element_type === 'formula'"
                    class="formula-preview"
                  >{{ element.text || "该公式没有可显示文本。" }}</pre>

                  <p
                    v-else
                    class="element-text"
                    :class="{ 'element-caption': element.element_type === 'figure_caption' }"
                  >
                    {{ element.text || "该元素没有可显示文本。" }}
                  </p>

                  <div
                    v-if="translationErrors[elementTranslationKey(element.id)]"
                    class="translation-error"
                  >
                    <span>{{ translationErrors[elementTranslationKey(element.id)] }}</span>
                    <el-button link type="primary" @click="translateElement(element)">重试</el-button>
                  </div>
                  <section
                    v-if="translations[elementTranslationKey(element.id)]"
                    class="element-translation"
                  >
                    <h4>{{ translations[elementTranslationKey(element.id)].target_language }}译文</h4>
                    <pre>{{ translations[elementTranslationKey(element.id)].translated_text }}</pre>
                    <p class="translation-disclaimer">
                      {{ translations[elementTranslationKey(element.id)].disclaimer }}
                    </p>
                  </section>

                  <div class="element-tools">
                    <details class="element-technical-details">
                      <summary>元素详情</summary>
                      <dl>
                        <div>
                          <dt>解析类型</dt>
                          <dd>{{ elementTypeLabel(element.element_type) }}</dd>
                        </div>
                        <div>
                          <dt>页码与序号</dt>
                          <dd class="mono">
                            Page {{ current.page_number }} · #{{ element.element_index + 1 }}
                          </dd>
                        </div>
                        <div>
                          <dt>元素 ID</dt>
                          <dd class="mono">{{ element.id }}</dd>
                        </div>
                        <div v-if="element.section_path">
                          <dt>结构路径</dt>
                          <dd>{{ element.section_path }}</dd>
                        </div>
                        <div v-if="element.bbox">
                          <dt>bbox</dt>
                          <dd class="mono">{{ formatBbox(element.bbox) }}</dd>
                        </div>
                        <div>
                          <dt>提取状态</dt>
                          <dd class="mono">{{ element.extraction_status }}</dd>
                        </div>
                        <div>
                          <dt>置信度</dt>
                          <dd class="mono">
                            {{ element.confidence === null ? "未提供" : element.confidence.toFixed(2) }}
                          </dd>
                        </div>
                        <div v-if="figureMetadata(element)">
                          <dt>图像元数据</dt>
                          <dd class="mono">{{ figureMetadata(element) }}</dd>
                        </div>
                      </dl>
                    </details>

                    <el-button
                      v-if="element.text.trim()"
                      link
                      type="primary"
                      class="element-translate"
                      :loading="translationLoading[elementTranslationKey(element.id)]"
                      @click="translateElement(element)"
                    >
                      翻译此段
                    </el-button>
                  </div>
                </section>
              </div>
              <el-empty
                v-else
                description="当前页面没有结构化元素，可切换到纯文本视图。"
              />
            </template>
          </article>

          <section
            v-if="paper && viewMode === 'pdf'"
            class="pdf-reader-region"
            aria-label="原始 PDF 阅读器"
          >
            <div v-if="pdfLoading" class="pdf-reader-state" role="status">
              正在加载原始 PDF…
            </div>
            <div v-else-if="pdfError" class="pdf-reader-error" role="alert">
              <h4>原始 PDF 无法显示</h4>
              <p>{{ pdfError }}</p>
              <el-button
                v-if="paper.pages.length"
                type="primary"
                @click="openStructuredReading"
              >
                切换到结构化阅读
              </el-button>
            </div>
            <iframe
              v-else-if="pdfReady"
              :src="pdfFrameUrl"
              class="pdf-reader-frame"
              :title="`${paper.original_filename} 原始 PDF`"
              @error="handlePdfFrameError"
            ></iframe>
          </section>
        </section>

        <aside class="context-column">
          <section class="page-card context-card">
            <div class="context-heading">
              <div>
                <p class="eyebrow">DOCUMENT</p>
                <h3>阅读信息</h3>
              </div>
              <el-tag :type="translationState.type" effect="plain">
                {{ translationState.label }}
              </el-tag>
            </div>
            <div class="document-stats">
              <div><span>页数</span><strong>{{ paper.page_count }}</strong></div>
              <div><span>字符</span><strong>{{ compactNumber(paper.char_count) }}</strong></div>
              <div><span>大小</span><strong>{{ formatBytes(paper.file_size) }}</strong></div>
              <div><span>元素</span><strong>{{ orderedElements.length }}</strong></div>
            </div>
            <dl class="document-facts">
              <div>
                <dt>原始文件</dt>
                <dd class="mono">{{ paper.original_filename }}</dd>
              </div>
              <div>
                <dt>上传时间</dt>
                <dd>{{ formatDateTime(paper.created_at) }}</dd>
              </div>
              <div>
                <dt>翻译方向</dt>
                <dd>{{ translationDirection === "en_to_zh" ? "英文 → 中文" : "中文 → 英文" }}</dd>
              </div>
            </dl>
          </section>

          <section v-if="current" class="page-card context-card structure-card">
            <div class="context-heading">
              <div>
                <p class="eyebrow">STRUCTURE</p>
                <h3>页面结构定位</h3>
              </div>
              <span class="context-count">{{ currentSections.length }} 项</span>
            </div>
            <div v-if="currentSections.length" class="section-jump-list">
              <button
                v-for="element in currentSections"
                :key="element.id"
                type="button"
                @click="scrollToElement(element.id)"
              >
                <span>{{ element.section_path || element.text.slice(0, 30) }}</span>
                <small>#{{ element.element_index + 1 }}</small>
              </button>
            </div>
            <el-empty
              v-else
              description="本页未解析出章节标题"
              :image-size="54"
            />
            <div class="location-legend">
              <span>这里按解析类型列出本页定位点，不代表可靠目录。</span>
            </div>
          </section>
        </aside>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { Back } from "@element-plus/icons-vue";
import { fetchPaper, translatePaperText } from "@/api/papers";
import { ApiError } from "@/api/http";
import type {
  PaperDetail,
  PaperElement,
  TranslationDirection,
  TranslationResult,
} from "@/types/paper";
import { formatBytes, formatDateTime, statusLabel } from "@/utils/format";
import {
  buildTranslationRequest,
  orderedPageElements,
  translationScopeKey,
} from "@/utils/translationReader";

const route = useRoute();
const router = useRouter();
const paper = ref<PaperDetail | null>(null);
const loading = ref(false);
const currentPage = ref(1);
const viewMode = ref<"pdf" | "structured" | "text">("pdf");
const pdfLoading = ref(false);
const pdfReady = ref(false);
const pdfError = ref("");
const translationDirection = ref<TranslationDirection>("en_to_zh");
const translations = ref<Record<string, TranslationResult>>({});
const translationErrors = ref<Record<string, string>>({});
const translationLoading = ref<Record<string, boolean>>({});
let translationGeneration = 0;
let pdfProbeController: AbortController | null = null;

const current = computed(
  () => paper.value?.pages.find((item) => item.page_number === currentPage.value) ?? null,
);
const pdfUrl = computed(() =>
  paper.value ? `/api/papers/${paper.value.id}/pdf` : "",
);
const pdfFrameUrl = computed(() =>
  pdfUrl.value ? `${pdfUrl.value}#page=${currentPage.value}` : "",
);
const orderedElements = computed(() => orderedPageElements(current.value?.elements ?? []));
const pageTranslationKey = computed(() =>
  translationScopeKey(currentPage.value),
);
const currentSections = computed(() =>
  orderedElements.value.filter(
    (element) => element.element_type === "section" && element.text.trim(),
  ),
);
const translationState = computed<{
  label: string;
  type: "success" | "warning" | "danger" | "info";
}>(() => {
  const key = pageTranslationKey.value;
  if (translationLoading.value[key]) {
    return { label: "整页翻译中", type: "warning" };
  }
  if (translationErrors.value[key]) {
    return { label: "翻译失败", type: "danger" };
  }
  if (translations.value[key]) {
    return { label: "整页已翻译", type: "success" };
  }
  return { label: "未翻译", type: "info" };
});

function elementTranslationKey(elementId: number): string {
  return translationScopeKey(currentPage.value, elementId);
}

function resetTranslations() {
  translationGeneration += 1;
  translations.value = {};
  translationErrors.value = {};
  translationLoading.value = {};
}

function elementTypeLabel(type: string): string {
  const labels: Record<string, string> = {
    section: "章节",
    paragraph: "段落",
    table: "表格",
    formula: "公式",
    figure: "图像",
    figure_caption: "图注",
    reference: "参考文献",
  };
  return labels[type] ?? type;
}

function tableRows(element: PaperElement): string[][] {
  const data = element.data;
  if (!data || Array.isArray(data) || typeof data !== "object") return [];
  const rows = (data as Record<string, unknown>).rows;
  if (!Array.isArray(rows)) return [];
  return rows.map((row) =>
    Array.isArray(row) ? row.map((cell) => String(cell ?? "")) : [],
  );
}

function figureMetadata(element: PaperElement): string {
  const data = element.data;
  if (!data || Array.isArray(data) || typeof data !== "object") return "";
  const values = data as Record<string, unknown>;
  const dimensions =
    values.width && values.height
      ? `${String(values.width)} × ${String(values.height)}`
      : "";
  const xref = values.xref ? `xref ${String(values.xref)}` : "";
  return [dimensions, xref].filter(Boolean).join(" · ");
}

function formatBbox(bbox: number[]): string {
  return bbox.map((value) => Number(value).toFixed(1)).join(", ");
}

function compactNumber(value: number): string {
  return new Intl.NumberFormat("zh-CN", {
    notation: value >= 10_000 ? "compact" : "standard",
    maximumFractionDigits: 1,
  }).format(value);
}

function scrollToElement(elementId: number) {
  document.getElementById(`element-${elementId}`)?.scrollIntoView({
    behavior: "smooth",
    block: "start",
  });
}

async function requestTranslation(
  key: string,
  elementId?: number,
) {
  if (!paper.value || !current.value) return;
  const requestGeneration = translationGeneration;
  translationLoading.value = { ...translationLoading.value, [key]: true };
  translationErrors.value = { ...translationErrors.value, [key]: "" };
  try {
    const result = await translatePaperText(
      paper.value.id,
      buildTranslationRequest(
        current.value.page_number,
        translationDirection.value,
        elementId,
      ),
    );
    if (requestGeneration !== translationGeneration) return;
    translations.value = { ...translations.value, [key]: result };
  } catch (error) {
    if (requestGeneration !== translationGeneration) return;
    const message = error instanceof ApiError ? error.message : "翻译失败，请稍后重试。";
    translationErrors.value = { ...translationErrors.value, [key]: message };
  } finally {
    if (requestGeneration === translationGeneration) {
      translationLoading.value = { ...translationLoading.value, [key]: false };
    }
  }
}

function translatePage() {
  void requestTranslation(pageTranslationKey.value);
}

function translateElement(element: PaperElement) {
  if (!element.text.trim()) return;
  void requestTranslation(elementTranslationKey(element.id), element.id);
}

function resetPdfReader() {
  pdfProbeController?.abort();
  pdfProbeController = null;
  pdfLoading.value = false;
  pdfReady.value = false;
  pdfError.value = "";
}

function pdfRequestError(status: number): string {
  if (status === 404) return "原始 PDF 文件不存在，无法显示原始排版。";
  if (status === 403) return "原始 PDF 路径不在允许的存储目录内。";
  if (status === 415) return "原始文件不是有效的 PDF。";
  return `原始 PDF 加载失败（HTTP ${status}）。`;
}

async function preparePdfReader() {
  const activePaper = paper.value;
  if (!activePaper) return;

  resetPdfReader();
  const mediaType = activePaper.content_type.split(";")[0].trim().toLowerCase();
  if (mediaType !== "application/pdf" || activePaper.file_size <= 0) {
    pdfError.value = "该论文没有可用的原始 PDF 文件。";
    viewMode.value = "structured";
    return;
  }

  const controller = new AbortController();
  pdfProbeController = controller;
  pdfLoading.value = true;

  try {
    const response = await fetch(`/api/papers/${activePaper.id}/pdf`, {
      headers: { Range: "bytes=0-4" },
      cache: "no-store",
      signal: controller.signal,
    });

    if (!response.ok) {
      throw new Error(pdfRequestError(response.status));
    }

    const responseType = response.headers
      .get("content-type")
      ?.split(";")[0]
      .trim()
      .toLowerCase();
    if (responseType !== "application/pdf") {
      throw new Error("服务端未返回有效的 PDF 文件。");
    }

    const header = new Uint8Array(await response.arrayBuffer());
    const isPdfHeader =
      header.length >= 5
      && header[0] === 0x25
      && header[1] === 0x50
      && header[2] === 0x44
      && header[3] === 0x46
      && header[4] === 0x2d;
    if (!isPdfHeader) {
      throw new Error("服务端返回的文件不是有效的 PDF。");
    }

    if (!controller.signal.aborted) {
      pdfReady.value = true;
    }
  } catch (error) {
    if (!controller.signal.aborted) {
      pdfError.value = error instanceof Error && error.message.startsWith("原始")
        ? error.message
        : error instanceof Error && error.message.startsWith("服务端")
          ? error.message
          : "无法加载原始 PDF，请检查文件或服务状态后重试。";
    }
  } finally {
    if (pdfProbeController === controller) {
      pdfProbeController = null;
      pdfLoading.value = false;
    }
  }
}

function openStructuredReading() {
  viewMode.value = "structured";
}

function handlePdfFrameError() {
  pdfReady.value = false;
  pdfError.value = "浏览器无法显示原始 PDF，请切换到结构化阅读。";
}

async function loadDetail(id: number) {
  loading.value = true;
  resetTranslations();
  resetPdfReader();
  try {
    paper.value = await fetchPaper(id);
    const requestedPage = Number(route.query.page);
    currentPage.value = (
      Number.isInteger(requestedPage)
      && requestedPage >= 1
      && requestedPage <= paper.value.pages.length
    )
      ? requestedPage
      : 1;
    viewMode.value = "pdf";
    void preparePdfReader();
  } catch (error) {
    const message = error instanceof ApiError ? error.message : "加载论文详情失败";
    ElMessage.error(message);
    router.push({ name: "library" });
  } finally {
    loading.value = false;
  }
}

watch([currentPage, translationDirection], resetTranslations);

watch(
  () => route.query.page,
  (value) => {
    const requestedPage = Number(value);
    if (
      paper.value
      && Number.isInteger(requestedPage)
      && requestedPage >= 1
      && requestedPage <= paper.value.pages.length
    ) {
      currentPage.value = requestedPage;
    }
  },
);

onMounted(() => {
  const id = Number(route.params.id);
  if (!Number.isInteger(id)) {
    ElMessage.error("无效的论文编号");
    router.push({ name: "library" });
    return;
  }
  void loadDetail(id);
});

watch(
  () => route.params.id,
  (value) => {
    const id = Number(value);
    if (Number.isInteger(id)) void loadDetail(id);
  },
);
</script>

<style scoped>
.detail {
  min-width: 0;
}

.document-hero {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 24px;
  padding: 24px;
  margin-bottom: 16px;
}

.document-hero > div:first-child {
  min-width: 0;
}

.document-hero h2 {
  max-width: 920px;
  margin: 5px 0 8px;
  font-size: clamp(22px, 2.5vw, 31px);
  line-height: 1.3;
  letter-spacing: -0.03em;
}

.authors {
  margin: 0;
  color: var(--color-text-secondary);
  line-height: 1.6;
}

.metadata-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  margin-top: 14px;
}

.hero-actions {
  display: flex;
  max-width: 240px;
  flex: 0 0 auto;
  align-items: flex-end;
  gap: 10px;
  flex-direction: column;
}

.filename {
  overflow: hidden;
  max-width: 100%;
  color: var(--color-text-tertiary);
  font-size: 10px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.reader-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 310px;
  align-items: start;
  gap: 16px;
}

.reader {
  min-width: 0;
  padding: 0;
  overflow: clip;
}

.reader-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 20px;
  padding: 20px 22px;
  border-bottom: 1px solid var(--color-border-subtle);
}

.reader-head h3 {
  margin: 3px 0;
  font-size: 18px;
}

.reader-head p {
  margin: 0;
}

.reader-toolbar {
  position: sticky;
  top: var(--layout-topbar-height);
  z-index: 4;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 11px 22px;
  background: var(--color-bg-subtle);
  border-bottom: 1px solid var(--color-border-subtle);
  backdrop-filter: blur(12px);
}

.translation-controls {
  display: flex;
  align-items: center;
  gap: 8px;
}

.page-content > pre,
.page-translation pre,
.element-translation pre {
  white-space: pre-wrap;
  word-break: break-word;
  background: var(--color-bg-subtle);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 16px;
  min-height: 220px;
  line-height: 1.7;
}

.page-content {
  padding: 22px;
}

.pdf-reader-region {
  min-width: 0;
  background: var(--color-bg-subtle);
  border-top: 1px solid var(--color-border-subtle);
}

.pdf-reader-frame {
  display: block;
  width: 100%;
  height: clamp(
    680px,
    calc(100vh - var(--layout-topbar-height) - 24px),
    1200px
  );
  min-height: 68vh;
  background: #fff;
  border: 0;
}

.pdf-reader-state,
.pdf-reader-error {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 360px;
  padding: 32px;
}

.pdf-reader-state {
  color: var(--color-text-tertiary);
  font-size: 13px;
}

.pdf-reader-error {
  flex-direction: column;
  gap: 10px;
  text-align: center;
}

.pdf-reader-error h4 {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: 17px;
}

.pdf-reader-error p {
  max-width: 520px;
  margin: 0;
  color: var(--color-text-tertiary);
  font-size: 13px;
  line-height: 1.65;
}

.pdf-reader-error .el-button {
  margin-top: 6px;
}

.page-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 14px;
  margin-bottom: 16px;
  border-bottom: 1px solid var(--color-border-subtle);
}

.page-header > div {
  display: flex;
  flex-direction: column;
}

.page-header strong {
  font-size: 14px;
}

.page-header span {
  color: var(--color-text-tertiary);
  font-size: 11px;
}

.reader-alert {
  padding: 10px 12px;
  margin-bottom: 14px;
  border-radius: var(--radius-md);
  font-size: 12px;
}

.reader-alert.warning {
  color: var(--color-warning);
  background: var(--color-warning-soft);
  border: 1px solid color-mix(in srgb, var(--color-warning) 24%, transparent);
}

.page-translation {
  display: flex;
  flex-direction: column;
  gap: 12px;
  margin-bottom: 20px;
}

.page-translation h4,
.element-translation h4 {
  margin: 0 0 8px;
}

.translation-disclaimer {
  color: var(--color-warning);
  background: var(--color-warning-soft);
  border: 1px solid color-mix(in srgb, var(--color-warning) 24%, transparent);
  border-radius: 8px;
  padding: 8px 10px;
  margin: 0;
  font-size: 12px;
}

.element-list {
  display: flex;
  flex-direction: column;
  gap: 0;
}

.element-item {
  min-width: 0;
  scroll-margin-top: 150px;
  padding: 0 0 18px;
}

.element-section {
  padding-top: 18px;
}

.element-table,
.element-formula {
  margin: 6px 0 20px;
}

.element-reference {
  padding-bottom: 12px;
}

.section-title {
  max-width: 78ch;
  margin: 0;
  padding-left: 12px;
  border-left: 3px solid var(--color-accent);
  font-size: 19px;
  line-height: 1.45;
  letter-spacing: -0.01em;
}

.element-text {
  max-width: 78ch;
  margin: 0;
  color: var(--color-text-secondary);
  font-size: 15px;
  line-height: 1.82;
  overflow-wrap: anywhere;
}

.element-paragraph {
  padding-bottom: 14px;
}

.element-caption {
  padding-left: 14px;
  border-left: 2px solid var(--color-border-strong);
  font-size: 14px;
  line-height: 1.72;
}

.element-kind-label {
  color: var(--color-info);
  font-size: 11px;
  font-weight: 650;
  letter-spacing: 0.02em;
}

.table-extraction {
  width: 100%;
  min-width: 0;
  padding: 14px;
  background: var(--color-bg-subtle);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.table-extraction-note {
  margin: 4px 0 0;
  color: var(--color-text-tertiary);
  font-size: 11px;
  line-height: 1.5;
}

.table-extraction-scroll {
  max-width: 100%;
  margin-top: 12px;
  overflow-x: auto;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--color-surface);
}

.table-extraction-row {
  display: grid;
  grid-auto-flow: column;
  grid-auto-columns: minmax(9rem, 18rem);
  width: max-content;
  min-width: 100%;
}

.table-extraction-row + .table-extraction-row {
  border-top: 1px solid var(--line);
}

.table-extraction-row span {
  min-width: 0;
  padding: 8px 10px;
  border-right: 1px solid var(--line);
  color: var(--color-text-secondary);
  font-size: 12px;
  line-height: 1.55;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.table-extraction-row span:last-child {
  border-right: 0;
}

.figure-unavailable {
  max-width: 78ch;
  padding: 16px;
  color: var(--color-text-tertiary);
  background: var(--color-bg-subtle);
  border: 1px dashed var(--color-border-strong);
  border-radius: 10px;
}

.figure-unavailable p {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
}

.figure-unavailable .figure-unavailable-title {
  margin-bottom: 3px;
  color: var(--color-text-secondary);
  font-size: 14px;
  font-weight: 650;
}

.formula-preview {
  max-width: 100%;
  margin: 0;
  overflow-x: auto;
  background: var(--color-bg-subtle);
  border-left: 3px solid var(--color-info);
  border-radius: 6px;
  padding: 14px;
  color: var(--color-text-secondary);
  font-size: 13px;
  line-height: 1.7;
  white-space: pre;
}

.element-tools {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  max-width: 78ch;
  margin-top: 9px;
}

.element-technical-details {
  flex: 1;
  min-width: 0;
  color: var(--color-text-tertiary);
  font-size: 11px;
}

.element-technical-details summary {
  width: max-content;
  cursor: pointer;
  user-select: none;
}

.element-technical-details summary:hover {
  color: var(--color-accent);
}

.element-technical-details dl {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 10px 18px;
  margin: 10px 0 0;
  padding: 12px;
  background: var(--color-bg-subtle);
  border: 1px solid var(--color-border-subtle);
  border-radius: 8px;
}

.element-technical-details dl > div {
  min-width: 0;
}

.element-technical-details dt {
  margin-bottom: 2px;
  color: var(--color-text-tertiary);
  font-size: 10px;
}

.element-technical-details dd {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: 11px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.element-translate {
  flex: 0 0 auto;
  margin-left: auto;
}

.element-translation {
  margin-top: 14px;
  border-top: 1px dashed var(--line);
  padding-top: 12px;
}

.translation-error {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  color: var(--color-danger);
  background: var(--color-danger-soft);
  border: 1px solid color-mix(in srgb, var(--color-danger) 24%, transparent);
  border-radius: 8px;
  padding: 8px 10px;
  margin: 12px 0;
}

.context-column {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.context-card {
  padding: 18px;
}

.context-heading {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}

.context-heading h3 {
  margin: 3px 0 0;
  font-size: 16px;
}

.context-count {
  color: var(--color-text-tertiary);
  font-size: 11px;
}

.document-stats {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.document-stats div {
  display: flex;
  padding: 10px;
  background: var(--color-bg-subtle);
  border-radius: var(--radius-md);
  flex-direction: column;
}

.document-stats span {
  color: var(--color-text-tertiary);
  font-size: 10px;
}

.document-stats strong {
  overflow: hidden;
  font-size: 15px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.document-facts {
  margin: 14px 0 0;
}

.document-facts > div {
  padding: 9px 0;
  border-top: 1px solid var(--color-border-subtle);
}

.document-facts dt {
  color: var(--color-text-tertiary);
  font-size: 10px;
}

.document-facts dd {
  margin: 2px 0 0;
  overflow-wrap: anywhere;
  color: var(--color-text-secondary);
  font-size: 11px;
}

.section-jump-list {
  display: flex;
  max-height: 300px;
  overflow-y: auto;
  flex-direction: column;
}

.section-jump-list button {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 9px 0;
  text-align: left;
  cursor: pointer;
  background: transparent;
  border: 0;
  border-top: 1px solid var(--color-border-subtle);
}

.section-jump-list button:first-child {
  border-top: 0;
}

.section-jump-list button:hover span {
  color: var(--color-primary);
}

.section-jump-list span {
  overflow: hidden;
  color: var(--color-text-secondary);
  font-size: 12px;
  line-height: 1.5;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.section-jump-list small {
  color: var(--color-text-tertiary);
  font-family: var(--font-mono);
  font-size: 9px;
}

.location-legend {
  padding: 10px;
  margin-top: 12px;
  color: var(--color-text-tertiary);
  background: var(--color-bg-subtle);
  border-radius: var(--radius-sm);
  font-size: 10px;
  line-height: 1.55;
}

@media (max-width: 900px) {
  .document-hero,
  .reader-head,
  .reader-toolbar {
    align-items: flex-start;
    flex-direction: column;
  }

  .hero-actions {
    width: 100%;
    max-width: none;
    align-items: flex-start;
  }

  .reader-layout {
    grid-template-columns: 1fr;
  }

  .reader-toolbar {
    position: static;
  }

  .page-translation {
    gap: 12px;
  }

  .context-column {
    display: grid;
    grid-template-columns: 1fr 1fr;
  }
}

@media (max-width: 620px) {
  .page-content,
  .reader-head,
  .reader-toolbar {
    padding: 15px;
  }

  .pdf-reader-frame {
    height: calc(100dvh - 72px);
    min-height: 560px;
  }

  .pdf-reader-state,
  .pdf-reader-error {
    min-height: 280px;
    padding: 24px 18px;
  }

  .context-column {
    grid-template-columns: 1fr;
  }

  .translation-controls {
    width: 100%;
    align-items: stretch;
    flex-direction: column;
  }

  .translation-controls :deep(.el-select) {
    width: 100% !important;
  }
}
</style>
