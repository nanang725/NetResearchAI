<template>
  <div class="agent-page">
    <section class="workspace-intro">
      <p class="eyebrow">AUTONOMOUS RESEARCH WORKSPACE</p>
      <h2>研究成果工作台</h2>
      <p class="muted">
        输入值得探索的研究问题，由自主科研 Agent 检索文献、核验证据、推进研究步骤，并形成可追溯的最终报告。
      </p>
    </section>

    <section class="goal-card page-card">
      <div class="goal-heading">
        <div>
          <p class="eyebrow">开始一项研究</p>
          <h3>你希望研究什么问题？</h3>
          <p class="muted">
            描述研究主题、对象和希望回答的问题。目标越明确，检索与证据分析越容易形成可核验成果。
          </p>
        </div>
      </div>
      <el-input
        v-model="goal"
        type="textarea"
        :rows="4"
        maxlength="2000"
        show-word-limit
        placeholder="例如：比较图神经网络与 Transformer 在网络流量预测中的方法、实验结论与局限"
        @keydown.ctrl.enter="createPlan"
      />
      <div class="goal-actions">
        <span class="budget-note">
          本次研究将按当前预算运行：最多 8 个研究步骤、12 次资料工具调用、3 次外部文献请求和 180 秒执行时间。
        </span>
        <div class="goal-buttons">
          <el-button
            plain
            :loading="creating"
            :disabled="goal.trim().length < 5 || planCreating"
            @click="createRunAutomatically"
          >
            直接开始研究
          </el-button>
          <el-button
            type="primary"
            :loading="planCreating"
            :disabled="goal.trim().length < 5 || creating"
            @click="createPlan"
          >
            生成研究计划
          </el-button>
        </div>
      </div>
      <el-alert
        v-if="error"
        :title="error"
        type="error"
        show-icon
        :closable="false"
      />
    </section>

    <section v-if="!run && !creating" class="agent-empty page-card">
      <div class="empty-mark"><Cpu /></div>
      <div>
        <h3>从研究问题到可核验成果</h3>
        <p>
          提交研究目标后，你可以先查看研究计划，也可以直接让 Agent 开始工作。
          最终报告形成前，页面会持续展示真实研究进度；完成后，报告正文与证据来源将成为页面核心内容。
        </p>
        <div class="capability-list">
          <span>检索本地论文与外部文献</span>
          <span>核验来源与页码定位</span>
          <span>保留研究路线调整记录</span>
          <span>形成可追溯研究报告</span>
        </div>
        <ol class="agent-pipeline" aria-label="研究成果形成过程">
          <li><strong>明确问题</strong><span>梳理研究主题与关注维度</span></li>
          <li><strong>探索证据</strong><span>查找相关论文并核验可追溯来源</span></li>
          <li><strong>综合研究</strong><span>比较方法、发现证据缺口并调整路线</span></li>
          <li><strong>形成报告</strong><span>汇总结论、引用、局限与待研究问题</span></li>
        </ol>
      </div>
    </section>

    <template v-if="run">
      <section class="research-overview page-card">
        <div class="overview-main">
          <p class="eyebrow">研究概览</p>
          <div class="status-line">
            <el-tag :type="currentRunStatusType">
              {{ currentRunStatusLabel }}
            </el-tag>
            <el-tag
              v-if="run.plan?.edited_by_user"
              type="warning"
              effect="plain"
            >
              用户已调整计划
            </el-tag>
          </div>
          <div
            v-if="runStatusNotice"
            class="run-status-explanation"
            :class="runStatusNotice.tone"
            role="status"
          >
            <strong>{{ runStatusNotice.title }}</strong>
            <p>{{ runStatusNotice.description }}</p>
          </div>
          <h2>{{ run.topic || "正在明确本次研究主题…" }}</h2>
          <p class="muted">{{ run.research_question || run.goal }}</p>
          <div class="dimensions">
            <el-tag
              v-for="dimension in run.analysis_dimensions"
              :key="dimension"
              effect="plain"
            >
              {{ dimension }}
            </el-tag>
          </div>
          <div class="overview-actions">
            <div v-if="isDraft" class="draft-actions">
              <el-button plain @click="openPlanEditor">编辑研究计划</el-button>
              <el-button
                type="primary"
                :loading="confirmingPlan"
                @click="confirmPlan"
              >
                确认并开始执行
              </el-button>
            </div>
            <el-button
              v-else-if="canCancel"
              type="danger"
              plain
              :loading="cancelling"
              @click="cancelRun"
            >
              取消任务
            </el-button>
          </div>
        </div>

        <div class="research-stats">
          <article>
            <span>任务状态</span>
            <strong>{{ currentRunStatusLabel }}</strong>
            <small>
              {{ completedNodeCount }} / {{ run.nodes.length || run.budget.max_nodes }} 个研究步骤已完成
            </small>
          </article>
          <article>
            <span>报告生成状态</span>
            <strong>{{ reportGenerationStatusLabel }}</strong>
            <small>
              {{ report?.report.generation_mode === "fallback" ? "已明确标注证据缺失或降级生成" : "报告状态来自后端持久化记录" }}
            </small>
          </article>
          <article>
            <span>实际纳入论文</span>
            <strong>{{ includedPaperCount === null ? "—" : includedPaperCount }}</strong>
            <small>
              {{ includedPaperCount === null ? "仅在最终报告来源可可靠识别时统计" : "按最终报告中的论文或 arXiv 标识去重" }}
            </small>
          </article>
          <article>
            <span>报告采用的有效证据</span>
            <strong>{{ reportEvidenceCount === null ? "—" : reportEvidenceCount }}</strong>
            <small>
              {{ reportEvidenceCount === null ? "最终报告形成后显示" : "来自最终报告的 valid_source_count" }}
            </small>
          </article>
        </div>

        <div v-if="isActiveRun" class="run-progress">
          <div>
            <span>研究进度</span>
            <strong>
              {{ completedNodeCount }} / {{ run.nodes.length || run.budget.max_nodes }}
            </strong>
          </div>
          <el-progress
            :percentage="nodeCompletionPercent"
            :show-text="false"
            :stroke-width="7"
          />
        </div>
      </section>

      <el-alert
        v-if="isDraft"
        title="计划尚未启动"
        description="确认前不会创建执行线程。确认后由现有 Executor 按该版本执行。"
        type="info"
        show-icon
        :closable="false"
      />

      <el-alert
        v-if="run.error"
        :title="run.error"
        type="error"
        show-icon
        :closable="false"
      />

      <ResearchReportPanel
        :report="report"
        :load-state="reportLoadState"
        :error="reportError"
        :unavailable-title="reportUnavailableTitle"
        :unavailable-description="reportUnavailableDescription"
        @retry="retryReport"
      />

      <ResearchProcessTimeline
        :nodes="run.nodes"
        :replan-decisions="run.replan_decisions"
        :plan-history="run.plan_history"
        :plan="run.plan"
        :report-available="run.report_available"
        :run-status="run.status"
      />

      <details class="page-card advanced-details">
        <summary>
          <span class="advanced-summary-copy">
            <span class="eyebrow">技术信息 · 默认收起</span>
            <strong>高级技术详情</strong>
            <span>
              Planner 与计划版本、节点依赖、Binding 校验、工具调用、LLM 用量以及 Worker 租约与恢复记录。
            </span>
          </span>
          <span class="advanced-toggle" aria-hidden="true">展开查看</span>
        </summary>

        <div class="advanced-details-body">
          <section class="advanced-meta">
            <div>
              <span>运行 ID</span>
              <strong class="mono">{{ run.run_id }}</strong>
            </div>
            <div>
              <span>原始运行状态</span>
              <strong class="mono">{{ run.status }}</strong>
            </div>
            <div>
              <span>计划来源</span>
              <strong>{{ run.plan ? planSourceLabel(run.plan.generated_by) : "尚未生成" }}</strong>
            </div>
            <div>
              <span>计划版本</span>
              <strong>v{{ run.plan?.version || run.plan_version || 0 }}</strong>
            </div>
            <div>
              <span>动态重规划</span>
              <strong>
                {{ run.replan_count }} / {{ run.budget.max_replans }} 次
              </strong>
            </div>
            <div>
              <span>节点调用</span>
              <strong>
                {{ run.usage.nodes }} / {{ run.budget.max_nodes }} 次
              </strong>
            </div>
            <div>
              <span>工具调用</span>
              <strong>
                {{ run.usage.tool_calls }} / {{ run.budget.max_tool_calls }} 次
              </strong>
            </div>
            <div>
              <span>LLM 调用</span>
              <strong>
                {{ run.usage.llm_calls }} / {{ run.budget.max_llm_calls }} 次
              </strong>
            </div>
            <div>
              <span>arXiv 请求</span>
              <strong>
                {{ run.usage.arxiv_requests }} / {{ run.budget.max_arxiv_requests }} 次
              </strong>
            </div>
            <div>
              <span>执行耗时</span>
              <strong>
                {{
                  run.usage.elapsed_seconds === null
                    ? "尚未记录"
                    : `${run.usage.elapsed_seconds} 秒`
                }}
              </strong>
            </div>
            <div>
              <span>Worker 租约</span>
              <strong>{{ run.worker_state.lease_status }}</strong>
            </div>
            <div>
              <span>Worker Generation</span>
              <strong>{{ run.worker_state.lease_generation }}</strong>
            </div>
            <div>
              <span>任务恢复</span>
              <strong>{{ run.worker_state.resume_count }} 次</strong>
            </div>
            <div v-if="run.worker_state.heartbeat_at">
              <span>最近心跳</span>
              <strong>{{ formatDateTime(run.worker_state.heartbeat_at) }}</strong>
            </div>
            <div v-if="run.created_at">
              <span>创建时间</span>
              <strong>{{ formatDateTime(run.created_at) }}</strong>
            </div>
          </section>

          <section
            v-if="run.error || technicalNodeErrors.length"
            class="technical-errors"
          >
            <strong>运行错误与原始错误码</strong>
            <p v-if="run.error" class="technical-run-error">
              {{ run.error }}
            </p>
            <article
              v-for="error in technicalNodeErrors"
              :key="`${error.nodeKey}-${error.code || error.category || 'error'}`"
            >
              <header>
                <strong>
                  {{ researchStepTitle(error.toolName) }}
                  <span class="mono">{{ error.nodeKey }}</span>
                </strong>
                <el-tag
                  size="small"
                  type="danger"
                  effect="plain"
                >
                  {{ error.code || "无错误码" }}
                </el-tag>
              </header>
              <p>{{ error.message }}</p>
              <small>
                节点状态：{{ error.nodeStatus }}
                · 错误分类：{{ error.category || "未记录" }}
                <template v-if="error.retryable !== null">
                  · 可重试：{{ error.retryable ? "是" : "否" }}
                </template>
              </small>
            </article>
          </section>

          <section v-if="run.plan_estimate" class="plan-estimate">
            <strong>Planner 预估</strong>
            <span>{{ run.plan_estimate.node_count }} 节点</span>
            <span>{{ run.plan_estimate.tool_call_estimate }} 次工具调用</span>
            <span>{{ run.plan_estimate.arxiv_request_estimate }} 次 arXiv</span>
            <span>{{ run.plan_estimate.llm_call_estimate }} 次工具内 LLM 调用</span>
          </section>

          <section
            v-if="run.llm_diagnostics.length"
            class="technical-diagnostics"
          >
            <strong>LLM 诊断记录</strong>
            <pre>{{ JSON.stringify(run.llm_diagnostics, null, 2) }}</pre>
          </section>

      <el-collapse v-if="run.plan_history.length" class="page-card plan-history">
        <el-collapse-item
          :title="`计划变更记录（${run.plan_history.length} 个版本）`"
          name="history"
        >
          <article
            v-for="entry in run.plan_history"
            :key="`${entry.version}-${entry.created_at}`"
          >
            <div>
              <strong>v{{ entry.version }}</strong>
              <el-tag size="small" effect="plain">
                {{ planHistoryActionLabel(entry.action) }}
              </el-tag>
            </div>
            <p>{{ entry.change_reason }}</p>
            <small>{{ formatDateTime(entry.created_at) }}</small>
          </article>
        </el-collapse-item>
      </el-collapse>

      <el-collapse
        v-if="run.replan_decisions.length"
        class="page-card execution-history"
      >
        <el-collapse-item
          :title="`动态重规划记录（${run.replan_decisions.length}）`"
          name="replans"
        >
          <article
            v-for="(decision, index) in run.replan_decisions"
            :key="`${decision.created_at}-${index}`"
          >
            <div>
              <strong>
                v{{ decision.old_plan_version }}
                → {{ decision.new_plan_version ?? "拒绝" }}
              </strong>
              <el-tag
                size="small"
                :type="decision.accepted ? 'success' : 'warning'"
              >
                {{ decision.accepted ? "已应用" : "未应用" }}
              </el-tag>
            </div>
            <p>{{ decision.reason }}</p>
            <small>
              {{ decision.planner_source }} ·
              新增 {{ decision.added_nodes.length }} 节点 ·
              {{ formatDateTime(decision.created_at) }}
            </small>
          </article>
        </el-collapse-item>
      </el-collapse>

      <el-collapse
        v-if="run.recoveries.length"
        class="page-card execution-history"
      >
        <el-collapse-item
          :title="`任务恢复记录（${run.recoveries.length}）`"
          name="recoveries"
        >
          <article
            v-for="(recovery, index) in run.recoveries"
            :key="`${recovery.created_at}-${index}`"
          >
            <div>
              <strong>{{ recovery.reason }}</strong>
              <el-tag size="small" effect="plain">
                Generation {{ recovery.generation }}
              </el-tag>
            </div>
            <p>
              复用完成节点：{{ recovery.completed_nodes_reused.join(", ") || "无" }}
            </p>
            <p>
              待继续节点：{{ recovery.unfinished_nodes.join(", ") || "无" }}
            </p>
            <small>{{ formatDateTime(recovery.created_at) }}</small>
          </article>
        </el-collapse-item>
      </el-collapse>

      <section class="grid">
        <div class="page-card panel">
          <div class="panel-title">
            <div>
              <h3>持久化研究计划</h3>
              <p class="muted">依赖已满足的节点才会启动。</p>
            </div>
            <div class="plan-tags">
              <el-tag effect="plain">计划 v{{ run.plan_version || 0 }}</el-tag>
              <el-tag type="success" effect="plain">{{ completedNodeCount }} 完成</el-tag>
              <el-tag v-if="failedNodeCount" type="danger" effect="plain">
                {{ failedNodeCount }} 失败
              </el-tag>
              <el-tag v-if="run.replan_count" type="warning" effect="plain">
                {{ run.replan_count }} 次重规划
              </el-tag>
            </div>
          </div>
          <div v-if="run.nodes.length" class="node-list">
            <article
              v-for="node in run.nodes"
              :key="node.id"
              class="node"
              :class="node.status"
            >
              <div class="node-head">
                <div>
                  <span class="node-id mono">{{ node.node_key }}</span>
                  <strong>{{ node.tool_name }}</strong>
                </div>
                <el-tag size="small" :type="statusType(node.status)">
                  {{ statusLabel(node.status) }}
                </el-tag>
                <el-tag
                  v-if="node.structured_output"
                  size="small"
                  effect="plain"
                  :type="toolStatusType(node.structured_output.output.status)"
                >
                  {{ toolStatusLabel(node.structured_output.output.status) }}
                </el-tag>
                <el-tag
                  v-if="node.strategy_decision"
                  size="small"
                  effect="plain"
                  type="warning"
                >
                  {{ strategyLabel(node.strategy_decision.strategy) }}
                </el-tag>
              </div>
              <p>{{ node.reason }}</p>
              <div class="node-meta">
                <span>依赖：{{ node.depends_on.join(", ") || "无" }}</span>
                <span>重试：{{ node.retry_count }} / {{ node.retry_limit }}</span>
              </div>
              <el-collapse class="node-details">
                <el-collapse-item title="输入、输出与完成条件" :name="node.id">
                  <dl>
                    <div>
                      <dt>原始计划参数</dt>
                      <dd class="mono">{{ JSON.stringify(node.input) }}</dd>
                    </div>
                    <div>
                      <dt>最终执行参数</dt>
                      <dd class="mono">
                        {{ JSON.stringify(node.execution_input?.resolved_arguments ?? node.input) }}
                      </dd>
                    </div>
                    <div v-if="node.execution_input?.binding_sources.length">
                      <dt>数据绑定来源</dt>
                      <dd>
                        <ul class="binding-list">
                          <li
                            v-for="binding in node.execution_input.binding_sources"
                            :key="`${binding.argument}-${binding.source_node_id}-${binding.output_key}`"
                          >
                            <strong>{{ binding.argument }}</strong>
                            ← {{ binding.source_node_id }}.{{ binding.output_key }}
                            <span v-if="binding.item_count !== null">
                              （{{ binding.item_count }} 项）
                            </span>
                          </li>
                        </ul>
                      </dd>
                    </div>
                    <div>
                      <dt>完成条件</dt>
                      <dd>{{ node.completion_condition }}</dd>
                    </div>
                    <div>
                      <dt>输出定义</dt>
                      <dd>
                        {{ planNodeFor(node.node_key)?.output_definition.description || "由工具输出 Schema 定义" }}
                      </dd>
                    </div>
                    <div>
                      <dt>失败策略</dt>
                      <dd>
                        {{ planNodeFor(node.node_key)?.failure_strategy === "retry_then_fail" ? "重试后终止任务" : "工具默认策略" }}
                      </dd>
                    </div>
                    <div v-if="node.structured_output">
                      <dt>结构化输出</dt>
                      <dd>
                        <pre class="node-json-output">{{ JSON.stringify(node.structured_output.output, null, 2) }}</pre>
                      </dd>
                    </div>
                    <div v-if="node.error_output">
                      <dt>错误分类</dt>
                      <dd class="node-error">
                        {{ errorCategoryLabel(node.error_output.error.category) }}
                        · {{ node.error_output.error.code }}
                        <br />
                        {{ node.error_output.error.message }}
                      </dd>
                    </div>
                  </dl>
                </el-collapse-item>
              </el-collapse>
              <p v-if="node.error" class="node-error">{{ node.error }}</p>
            </article>
          </div>
          <el-empty v-else description="Planner 正在生成计划" :image-size="70" />
        </div>

        <div class="page-card panel">
          <div class="panel-title">
            <div>
              <h3>运行时证据</h3>
              <p class="muted">每条本地证据都由 SQLite 校验论文、页码和 Chunk。</p>
            </div>
            <el-tag effect="plain">{{ validEvidence.length }} 条有效</el-tag>
          </div>
          <div v-if="run.evidence.length" class="evidence-summary">
            <span>本地全文 {{ localEvidenceCount }}</span>
            <span>arXiv 摘要 {{ externalEvidenceCount }}</span>
            <span>校验失败 {{ invalidEvidenceCount }}</span>
          </div>
          <div v-if="run.evidence.length" class="evidence-list">
            <article
              v-for="item in run.evidence"
              :key="item.id"
              class="evidence"
              :class="{ invalid: !item.is_valid }"
            >
              <div class="evidence-head">
                <el-tag
                  size="small"
                  :type="item.source_type === 'local_full_text' ? 'success' : 'warning'"
                >
                  {{ evidenceLabel(item.source_type) }}
                </el-tag>
                <span class="mono">{{ evidenceLocator(item) }}</span>
              </div>
              <strong>{{ item.title || item.arxiv_id }}</strong>
              <p>{{ item.excerpt }}</p>
              <p v-if="item.validation_error" class="node-error">
                {{ item.validation_error }}
              </p>
            </article>
          </div>
          <el-empty v-else description="等待工具返回证据" :image-size="70" />
        </div>
      </section>

      <section class="page-card panel">
        <div class="panel-title">
          <div>
            <h3>工具调用与执行理由</h3>
            <p class="muted">失败调用、重试次数和耗时均持久化。</p>
          </div>
        </div>
        <el-table :data="run.tool_calls" size="small">
          <el-table-column prop="tool_name" label="工具" min-width="170" />
          <el-table-column label="状态" width="100">
            <template #default="{ row }">
              <el-tag size="small" :type="statusType(row.status)">
                {{ statusLabel(row.status) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="attempt" label="尝试" width="70" />
          <el-table-column label="耗时" width="90">
            <template #default="{ row }">
              {{ row.duration_ms == null ? "—" : `${row.duration_ms} ms` }}
            </template>
          </el-table-column>
          <el-table-column label="结果摘要" min-width="260">
            <template #default="{ row }">
              <span class="mono summary">
                {{ row.result_summary ? JSON.stringify(row.result_summary) : row.error || "执行中" }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="执行理由" min-width="320">
            <template #default="{ row }">
              {{ reasonForCall(row.node_id) }}
            </template>
          </el-table-column>
        </el-table>
      </section>

        </div>
      </details>

    </template>

    <el-dialog
      v-model="planEditorOpen"
      title="编辑研究计划草案"
      width="1000px"
      destroy-on-close
    >
      <div v-if="planForm" class="plan-editor">
        <el-form label-position="top">
          <div class="editor-grid">
            <el-form-item label="研究目标">
              <el-input
                v-model="planForm.goal"
                type="textarea"
                :rows="2"
                maxlength="2000"
                show-word-limit
              />
            </el-form-item>
            <el-form-item label="研究主题">
              <el-input v-model="planForm.topic" maxlength="200" />
            </el-form-item>
            <el-form-item label="核心研究问题">
              <el-input
                v-model="planForm.research_question"
                type="textarea"
                :rows="2"
                maxlength="1000"
              />
            </el-form-item>
            <el-form-item label="分析维度（逗号分隔）">
              <el-input v-model="planForm.analysisDimensionsText" />
            </el-form-item>
            <el-form-item label="时间范围">
              <el-input v-model="planForm.timeRange" placeholder="可留空" />
            </el-form-item>
            <el-form-item label="变更说明">
              <el-input v-model="planForm.changeReason" maxlength="500" />
            </el-form-item>
          </div>
        </el-form>

        <section class="budget-editor">
          <h4>执行预算</h4>
          <div>
            <label>
              <span>节点</span>
              <el-input-number v-model="planForm.budget.max_nodes" :min="1" :max="8" />
            </label>
            <label>
              <span>工具调用</span>
              <el-input-number
                v-model="planForm.budget.max_tool_calls"
                :min="1"
                :max="12"
              />
            </label>
            <label>
              <span>LLM 调用</span>
              <el-input-number
                v-model="planForm.budget.max_llm_calls"
                :min="0"
                :max="4"
              />
            </label>
            <label>
              <span>arXiv 请求</span>
              <el-input-number
                v-model="planForm.budget.max_arxiv_requests"
                :min="0"
                :max="3"
              />
            </label>
            <label>
              <span>重规划次数</span>
              <el-input-number
                v-model="planForm.budget.max_replans"
                :min="0"
                :max="3"
              />
            </label>
            <label>
              <span>最长秒数</span>
              <el-input-number
                v-model="planForm.budget.max_execution_seconds"
                :min="10"
                :max="600"
              />
            </label>
          </div>
        </section>

        <div class="node-editor-heading">
          <div>
            <h4>计划节点</h4>
            <p class="muted">工具、参数、依赖和预算将在保存时重新经过后端安全校验。</p>
          </div>
          <el-button plain @click="addPlanNode">添加节点</el-button>
        </div>

        <div class="node-editor-list">
          <article
            v-for="(node, index) in planForm.nodes"
            :key="index"
            class="node-editor-card"
          >
            <div class="node-editor-title">
              <strong>节点 {{ index + 1 }}</strong>
              <el-button
                link
                type="danger"
                :disabled="planForm.nodes.length === 1"
                @click="removePlanNode(index)"
              >
                删除
              </el-button>
            </div>
            <div class="node-editor-grid">
              <label>
                <span>节点 ID</span>
                <el-input v-model="node.id" maxlength="80" />
              </label>
              <label>
                <span>工具</span>
                <el-select v-model="node.tool_name" filterable>
                  <el-option
                    v-for="tool in toolCatalog"
                    :key="tool.name"
                    :label="tool.name"
                    :value="tool.name"
                  >
                    <div class="tool-option">
                      <strong>{{ tool.name }}</strong>
                      <small>{{ tool.description }}</small>
                    </div>
                  </el-option>
                </el-select>
              </label>
              <label>
                <span>依赖节点</span>
                <el-select v-model="node.depends_on" multiple collapse-tags>
                  <el-option
                    v-for="candidate in planForm.nodes.filter((_, candidateIndex) => candidateIndex !== index)"
                    :key="candidate.id"
                    :label="candidate.id"
                    :value="candidate.id"
                    :disabled="!candidate.id"
                  />
                </el-select>
              </label>
              <label>
                <span>重试上限</span>
                <el-input-number v-model="node.retry_limit" :min="0" :max="2" />
              </label>
              <label>
                <span>失败策略</span>
                <el-select v-model="node.failure_strategy">
                  <el-option label="重试后终止" value="retry_then_fail" />
                  <el-option
                    label="跳过非关键节点"
                    value="skip"
                    :disabled="node.critical"
                  />
                  <el-option label="使用替代工具" value="fallback_tool" />
                </el-select>
              </label>
              <label class="critical-field">
                <span>关键性</span>
                <el-checkbox v-model="node.critical">关键研究节点</el-checkbox>
              </label>
              <label v-if="node.failure_strategy === 'fallback_tool'">
                <span>替代工具</span>
                <el-select v-model="node.fallback_tool" clearable filterable>
                  <el-option
                    v-for="tool in toolCatalog.filter((item) => item.name !== node.tool_name)"
                    :key="tool.name"
                    :label="tool.name"
                    :value="tool.name"
                  />
                </el-select>
              </label>
            </div>
            <label class="full-field">
              <span>执行理由</span>
              <el-input v-model="node.reason" maxlength="1000" />
            </label>
            <label class="full-field">
              <span>完成条件</span>
              <el-input v-model="node.completion_condition" maxlength="1000" />
            </label>
            <label class="full-field">
              <span>工具参数 JSON</span>
              <el-input
                v-model="node.argumentsText"
                type="textarea"
                :rows="4"
                class="mono-input"
              />
            </label>
            <label class="full-field">
              <span>输出定义</span>
              <el-input
                v-model="node.output_definition.description"
                maxlength="1000"
                placeholder="说明该节点预期产生的结果，用于后续阶段数据流"
              />
            </label>
            <label
              v-if="node.failure_strategy === 'fallback_tool'"
              class="full-field"
            >
              <span>替代工具参数 JSON</span>
              <el-input
                v-model="node.fallback_arguments_text"
                type="textarea"
                :rows="3"
                class="mono-input"
              />
            </label>
            <div
              v-if="Object.keys(node.input_bindings).length"
              class="binding-preview"
            >
              <strong>数据流绑定</strong>
              <span
                v-for="(binding, argument) in node.input_bindings"
                :key="argument"
              >
                {{ argument }} ← {{ binding.source_node_id }}.{{ binding.output_key }}
              </span>
            </div>
          </article>
        </div>

        <el-alert
          v-if="planValidationError"
          :title="planValidationError"
          type="error"
          show-icon
          :closable="false"
        />
      </div>

      <template #footer>
        <el-button :disabled="savingPlan" @click="planEditorOpen = false">
          取消
        </el-button>
        <el-button
          type="primary"
          :loading="savingPlan"
          @click="savePlan"
        >
          保存新版本
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { Cpu } from "@element-plus/icons-vue";
import ResearchProcessTimeline from "@/components/research-agent/ResearchProcessTimeline.vue";
import ResearchReportPanel from "@/components/research-agent/ResearchReportPanel.vue";
import { ApiError } from "@/api/http";
import {
  cancelResearchAgentRun,
  confirmResearchAgentPlan,
  createResearchAgentPlan,
  createResearchAgentRun,
  fetchLatestResearchAgentRun,
  fetchResearchAgentTools,
  fetchResearchAgentReport,
  fetchResearchAgentRun,
  updateResearchAgentPlan,
  type ResearchAgentBudget,
  type ResearchAgentEvidence,
  type ResearchAgentPlanNode,
  type ResearchAgentReport,
  type ResearchAgentRun,
  type ResearchAgentToolCatalogItem,
} from "@/api/researchAgent";
import {
  createEditableNode,
  editableNodesToPlan,
  planNodesToEditable,
  type EditablePlanNode,
} from "@/utils/researchPlan";
import {
  countIncludedReportPapers,
  loadResearchAgentReport,
  type ResearchAgentReportLoadState,
} from "@/utils/researchAgentReport";
import {
  researchRunStatusLabel,
  researchRunStatusNotice,
  researchRunStatusType,
  researchStepTitle,
  researchTechnicalNodeErrors,
} from "@/utils/researchAgentPresentation";
import { formatDateTime } from "@/utils/format";

const defaultBudget: ResearchAgentBudget = {
  max_nodes: 8,
  max_tool_calls: 12,
  max_llm_calls: 4,
  max_arxiv_requests: 3,
  max_replans: 1,
  max_execution_seconds: 180,
};
const route = useRoute();
const router = useRouter();

interface PlanEditorForm {
  goal: string;
  topic: string;
  research_question: string;
  timeRange: string;
  analysisDimensionsText: string;
  budget: ResearchAgentBudget;
  nodes: EditablePlanNode[];
  changeReason: string;
}

const goal = ref("");
const run = ref<ResearchAgentRun | null>(null);
const report = ref<ResearchAgentReport | null>(null);
const reportLoadState = ref<ResearchAgentReportLoadState>("idle");
const reportError = ref("");
const creating = ref(false);
const planCreating = ref(false);
const cancelling = ref(false);
const savingPlan = ref(false);
const confirmingPlan = ref(false);
const planEditorOpen = ref(false);
const planValidationError = ref("");
const planForm = ref<PlanEditorForm | null>(null);
const toolCatalog = ref<ResearchAgentToolCatalogItem[]>([]);
const error = ref("");
let pollTimer: ReturnType<typeof setTimeout> | null = null;
let reportLoadVersion = 0;

const canCancel = computed(
  () => !!run.value && ["pending", "running"].includes(run.value.status),
);
const isDraft = computed(() => run.value?.status === "draft");
const validEvidence = computed(
  () => run.value?.evidence.filter((item) => item.is_valid) ?? [],
);
const completedNodeCount = computed(
  () => run.value?.nodes.filter((node) => node.status === "completed").length ?? 0,
);
const failedNodeCount = computed(
  () =>
    run.value?.nodes.filter(
      (node) => ["failed", "blocked"].includes(node.status),
    ).length ?? 0,
);
const nodeCompletionPercent = computed(() => {
  const total = run.value?.nodes.length ?? 0;
  return total ? Math.round((completedNodeCount.value / total) * 100) : 0;
});
const localEvidenceCount = computed(
  () =>
    run.value?.evidence.filter((item) => item.source_type === "local_full_text").length
    ?? 0,
);
const externalEvidenceCount = computed(
  () =>
    run.value?.evidence.filter(
      (item) => item.source_type === "external_arxiv_abstract",
    ).length ?? 0,
);
const invalidEvidenceCount = computed(
  () => run.value?.evidence.filter((item) => !item.is_valid).length ?? 0,
);
const reportUnavailableTitle = computed(() => {
  if (
    run.value
    && ["draft", "pending", "running", "cancelling"].includes(run.value.status)
  ) {
    return "最终研究报告尚未生成";
  }
  return "本次运行没有可用的最终报告";
});
const reportUnavailableDescription = computed(() => {
  if (
    run.value
    && ["draft", "pending", "running", "cancelling"].includes(run.value.status)
  ) {
    return "任务尚未完成最终收尾。运行结束后，只要后端存在持久化报告，此页面会自动加载并展示正文。";
  }
  return "后端运行详情明确返回 report_available=false。本次运行没有可展示的 final_report，这不是报告请求失败。";
});
const isActiveRun = computed(() =>
  !!run.value
  && ["pending", "running", "cancelling"].includes(run.value.status),
);
const currentRunStatusLabel = computed(() =>
  run.value ? researchRunStatusLabel(run.value.status) : "状态未知",
);
const currentRunStatusType = computed(() =>
  run.value ? researchRunStatusType(run.value.status) : "info",
);
const runStatusNotice = computed(() => {
  if (!run.value) return null;
  return researchRunStatusNotice({
    status: run.value.status,
    nodes: run.value.nodes,
    reportAvailable: run.value.report_available,
    reportGenerationMode: report.value?.report.generation_mode || null,
    error: run.value.error,
  });
});
const technicalNodeErrors = computed(() =>
  researchTechnicalNodeErrors(run.value?.nodes ?? []),
);
const reportEvidenceCount = computed<number | null>(() =>
  report.value ? report.value.valid_source_count : null,
);
const includedPaperCount = computed<number | null>(() => {
  if (!report.value) return null;
  const sources = report.value.report.sources;
  if (!sources) return 0;
  return countIncludedReportPapers(sources);
});
const reportGenerationStatusLabel = computed(() => {
  if (reportLoadState.value === "loading") return "加载中";
  if (reportLoadState.value === "error") return "加载失败";
  if (reportLoadState.value === "loaded") {
    return report.value?.report.generation_mode === "fallback"
      ? "已生成降级报告"
      : "已生成";
  }
  if (reportLoadState.value === "unavailable") {
    return run.value && ["draft", "pending", "running", "cancelling"].includes(run.value.status)
      ? "尚未生成"
      : "无可用报告";
  }
  return run.value?.report_available ? "等待加载" : "尚未生成";
});

function statusLabel(status: string): string {
  return (
    {
      draft: "计划草案",
      pending: "待调度",
      running: "执行中",
      cancelling: "取消中",
      retry: "重试中",
      completed: "已完成",
      completed_with_warnings: "已完成",
      partial: "部分完成",
      failed: "失败",
      cancelled: "已取消",
      skipped: "已跳过",
      blocked: "依赖阻塞",
      interrupted: "执行中断",
    }[status] || status
  );
}

function planSourceLabel(source: string): string {
  if (source === "llm") return "LLM Planner";
  if (source === "fallback") return "Fallback Planner";
  if (source === "controlled_replan") return "运行时重规划";
  return source;
}

function planHistoryActionLabel(action: string | null): string {
  if (action === "generated") return "生成";
  if (action === "edited") return "用户编辑";
  return action || "版本";
}

function planNodeFor(nodeKey: string): ResearchAgentPlanNode | undefined {
  return run.value?.plan?.nodes.find((node) => node.id === nodeKey);
}

function statusType(status: string): "success" | "warning" | "danger" | "info" {
  if (status === "completed") return "success";
  if (status === "failed" || status === "blocked") return "danger";
  if (
    status === "running"
    || status === "retry"
    || status === "cancelling"
    || status === "partial"
    || status === "completed_with_warnings"
  ) return "warning";
  if (status === "cancelled" || status === "skipped" || status === "interrupted") return "info";
  return "info";
}

function toolStatusLabel(status: "success" | "empty_result" | "error"): string {
  if (status === "empty_result") return "正常空结果";
  if (status === "error") return "执行失败";
  return "返回成功";
}

function toolStatusType(
  status: "success" | "empty_result" | "error",
): "success" | "warning" | "danger" {
  if (status === "empty_result") return "warning";
  if (status === "error") return "danger";
  return "success";
}

function errorCategoryLabel(category: string): string {
  return (
    {
      validation_error: "参数或绑定校验失败",
      not_found: "资源不存在",
      empty_result: "正常空结果",
      timeout: "执行超时",
      rate_limited: "外部服务限流",
      external_service_error: "外部服务异常",
      internal_error: "内部执行异常",
    }[category] || category
  );
}

function strategyLabel(strategy: string): string {
  return (
    {
      retry_then_fail: "重试后终止",
      skip: "失败后跳过",
      fallback_tool: "替代工具",
      dependency_block: "依赖阻塞",
    }[strategy] || strategy
  );
}

function evidenceLabel(sourceType: string): string {
  return sourceType === "local_full_text"
    ? "本地全文"
    : "arXiv 外部摘要";
}

function evidenceLocator(item: ResearchAgentEvidence): string {
  if (item.source_type === "local_full_text") {
    return `paper ${item.paper_id} · p.${item.page_number} · chunk ${item.chunk_id}`;
  }
  return `arXiv:${item.arxiv_id} · 无全文页码`;
}

function reasonForCall(nodeId: string): string {
  return run.value?.nodes.find((node) => node.id === nodeId)?.reason || "—";
}

function stopPolling() {
  if (pollTimer) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
}


function syncRunRoute(runId: string) {
  if (route.query.run === runId) return;
  void router.replace({
    name: "research-agent",
    query: { ...route.query, run: runId },
  });
}


function resetReportState() {
  reportLoadVersion += 1;
  report.value = null;
  reportLoadState.value = "idle";
  reportError.value = "";
}

function describeReportLoadError(cause: unknown): string {
  const message = cause instanceof ApiError
    ? cause.message
    : cause instanceof Error
      ? cause.message
      : "";
  return message
    ? `最终研究报告读取失败：${message}`
    : "最终研究报告读取失败，请检查网络或后端服务后重试。";
}

async function loadReport(runId: string) {
  const version = ++reportLoadVersion;
  const currentRun = run.value;
  await loadResearchAgentReport({
    reportAvailable:
      currentRun?.run_id === runId && currentRun.report_available === true,
    fetchReport: () => fetchResearchAgentReport(runId),
    formatError: describeReportLoadError,
    onStateChange(snapshot) {
      if (
        version !== reportLoadVersion
        || run.value?.run_id !== runId
      ) {
        return;
      }
      reportLoadState.value = snapshot.state;
      report.value = snapshot.report;
      reportError.value = snapshot.error;
    },
  });
}

async function retryReport() {
  if (!run.value) return;
  await loadReport(run.value.run_id);
}

async function poll(runId: string) {
  stopPolling();
  try {
    run.value = await fetchResearchAgentRun(runId);
    await loadReport(runId);
    if (["completed", "completed_with_warnings", "partial"].includes(run.value.status)) {
      return;
    }
    if (["failed", "cancelled"].includes(run.value.status)) return;
    pollTimer = setTimeout(() => poll(runId), 1500);
  } catch (cause) {
    error.value = cause instanceof ApiError ? cause.message : "任务状态读取失败。";
    pollTimer = setTimeout(() => poll(runId), 2500);
  }
}

async function createRunAutomatically() {
  if (goal.value.trim().length < 5 || creating.value) return;
  creating.value = true;
  error.value = "";
  resetReportState();
  stopPolling();
  try {
    run.value = await createResearchAgentRun(goal.value.trim(), defaultBudget);
    syncRunRoute(run.value.run_id);
    await poll(run.value.run_id);
  } catch (cause) {
    error.value = cause instanceof ApiError ? cause.message : "研究任务创建失败。";
  } finally {
    creating.value = false;
  }
}

async function createPlan() {
  if (goal.value.trim().length < 5 || planCreating.value) return;
  planCreating.value = true;
  error.value = "";
  resetReportState();
  stopPolling();
  try {
    run.value = await createResearchAgentPlan(goal.value.trim(), defaultBudget);
    syncRunRoute(run.value.run_id);
    await loadToolCatalog();
  } catch (cause) {
    error.value = cause instanceof ApiError ? cause.message : "研究计划生成失败。";
  } finally {
    planCreating.value = false;
  }
}

async function loadExistingRun(runId: string) {
  error.value = "";
  stopPolling();
  resetReportState();
  try {
    run.value = await fetchResearchAgentRun(runId);
    syncRunRoute(run.value.run_id);
    goal.value = run.value.goal;
    await loadReport(runId);
    if (["pending", "running", "cancelling"].includes(run.value.status)) {
      await poll(runId);
    }
  } catch (cause) {
    error.value = cause instanceof ApiError ? cause.message : "研究任务读取失败。";
  }
}

async function loadToolCatalog() {
  if (toolCatalog.value.length) return;
  try {
    toolCatalog.value = await fetchResearchAgentTools();
  } catch (cause) {
    error.value = cause instanceof ApiError ? cause.message : "工具白名单读取失败。";
  }
}

function openPlanEditor() {
  if (!run.value?.plan) return;
  const plan = run.value.plan;
  planValidationError.value = "";
  planForm.value = {
    goal: run.value.goal,
    topic: plan.topic,
    research_question: plan.research_question,
    timeRange: plan.time_range || "",
    analysisDimensionsText: plan.analysis_dimensions.join("，"),
    budget: {
      max_nodes: run.value.budget.max_nodes,
      max_tool_calls: run.value.budget.max_tool_calls,
      max_llm_calls: run.value.budget.max_llm_calls,
      max_arxiv_requests: run.value.budget.max_arxiv_requests,
      max_replans: run.value.budget.max_replans,
      max_execution_seconds: run.value.budget.max_execution_seconds,
    },
    nodes: planNodesToEditable(plan),
    changeReason: "用户调整研究计划",
  };
  void loadToolCatalog();
  planEditorOpen.value = true;
}

function addPlanNode() {
  if (!planForm.value) return;
  const toolName = toolCatalog.value[0]?.name;
  if (!toolName) {
    planValidationError.value = "工具白名单尚未加载，暂时不能添加节点。";
    return;
  }
  planForm.value.nodes.push(
    createEditableNode(toolName, planForm.value.nodes.length + 1),
  );
}

function removePlanNode(index: number) {
  if (!planForm.value || planForm.value.nodes.length <= 1) return;
  const removedId = planForm.value.nodes[index]?.id;
  planForm.value.nodes.splice(index, 1);
  if (removedId) {
    planForm.value.nodes.forEach((node) => {
      node.depends_on = node.depends_on.filter((id) => id !== removedId);
    });
  }
}

async function savePlan() {
  if (!run.value || !planForm.value || savingPlan.value) return;
  planValidationError.value = "";
  savingPlan.value = true;
  try {
    const nodes = editableNodesToPlan(planForm.value.nodes);
    run.value = await updateResearchAgentPlan(run.value.run_id, {
      goal: planForm.value.goal.trim(),
      topic: planForm.value.topic.trim(),
      research_question: planForm.value.research_question.trim(),
      time_range: planForm.value.timeRange.trim() || null,
      analysis_dimensions: planForm.value.analysisDimensionsText
        .split(/[,，]/)
        .map((item) => item.trim())
        .filter(Boolean)
        .slice(0, 8),
      nodes,
      budget: { ...planForm.value.budget },
      change_reason: planForm.value.changeReason.trim() || "用户调整研究计划",
    });
    goal.value = run.value.goal;
    planEditorOpen.value = false;
  } catch (cause) {
    planValidationError.value = cause instanceof Error
      ? cause.message
      : "计划保存失败。";
  } finally {
    savingPlan.value = false;
  }
}

async function confirmPlan() {
  if (!run.value || run.value.status !== "draft" || confirmingPlan.value) return;
  confirmingPlan.value = true;
  error.value = "";
  try {
    run.value = await confirmResearchAgentPlan(run.value.run_id);
    await poll(run.value.run_id);
  } catch (cause) {
    error.value = cause instanceof ApiError ? cause.message : "计划确认失败。";
  } finally {
    confirmingPlan.value = false;
  }
}

async function cancelRun() {
  if (!run.value || cancelling.value) return;
  cancelling.value = true;
  try {
    run.value = await cancelResearchAgentRun(run.value.run_id);
    stopPolling();
    await loadReport(run.value.run_id);
  } catch (cause) {
    error.value = cause instanceof ApiError ? cause.message : "取消任务失败。";
  } finally {
    cancelling.value = false;
  }
}

onMounted(() => {
  void loadToolCatalog();
  const requestedRunId = typeof route.query.run === "string"
    ? route.query.run
    : "";
  if (requestedRunId) {
    void loadExistingRun(requestedRunId);
    return;
  }
  void fetchLatestResearchAgentRun()
    .then((latest) => loadExistingRun(latest.run_id))
    .catch((cause) => {
      if (cause instanceof ApiError && cause.code === "RESEARCH_AGENT_NO_RUNS") {
        return;
      }
      error.value = cause instanceof ApiError
        ? cause.message
        : "最近研究任务读取失败。";
    });
});

onUnmounted(stopPolling);
</script>

<style scoped>
.agent-page {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.goal-card,
.research-overview,
.panel {
  padding: 22px;
}

.panel-title {
  display: flex;
  justify-content: space-between;
  gap: 20px;
  align-items: flex-start;
}

.panel-title h3,
.research-overview h2 {
  margin: 0 0 8px;
}

.workspace-intro {
  max-width: 860px;
  padding: 6px 2px 0;
}

.workspace-intro h2 {
  margin: 0 0 8px;
  font-size: clamp(26px, 3vw, 38px);
  letter-spacing: -0.03em;
}

.workspace-intro p:last-child {
  max-width: 760px;
  line-height: 1.75;
}

.eyebrow {
  margin: 0 0 8px;
  color: var(--accent-2);
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.14em;
}

.goal-card {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.goal-heading {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.goal-heading h3 {
  margin: 3px 0;
}

.goal-heading p {
  margin: 0;
}

.budget-note {
  max-width: 700px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.55;
}

.agent-empty {
  display: flex;
  align-items: flex-start;
  gap: 16px;
  padding: 22px;
}

.empty-mark {
  display: grid;
  width: 44px;
  height: 44px;
  flex: 0 0 auto;
  place-items: center;
  color: var(--color-primary);
  background: var(--color-primary-soft);
  border-radius: var(--radius-lg);
}

.empty-mark svg {
  width: 22px;
}

.agent-empty h3 {
  margin: 0 0 5px;
}

.agent-empty p {
  margin: 0;
  color: var(--color-text-secondary);
  line-height: 1.7;
}

.capability-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 12px;
}

.capability-list span {
  padding: 4px 8px;
  color: var(--color-text-secondary);
  background: var(--color-bg-subtle);
  border-radius: var(--radius-pill);
  font-size: 10px;
}

.agent-pipeline {
  display: grid;
  padding: 0;
  margin: 16px 0 0;
  list-style: none;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}

.agent-pipeline li {
  display: flex;
  min-width: 0;
  padding: 10px;
  background: var(--color-bg-subtle);
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-md);
  flex-direction: column;
  gap: 4px;
}

.agent-pipeline strong {
  color: var(--color-primary);
  font-family: var(--font-mono);
  font-size: 11px;
}

.agent-pipeline span {
  color: var(--color-text-tertiary);
  font-size: 10px;
  line-height: 1.45;
}

.goal-actions {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
}

.goal-buttons,
.draft-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
}

.overview {
  align-items: center;
}

.overview-main {
  flex: 1;
  min-width: 0;
}

.research-overview {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.research-overview h2 {
  font-size: clamp(22px, 2.5vw, 32px);
  line-height: 1.25;
}

.overview-actions {
  margin-top: 14px;
}

.run-status-explanation {
  margin-top: 12px;
  padding: 11px 13px;
  border: 1px solid var(--color-border-subtle);
  border-radius: 10px;
  background: var(--color-bg-subtle);
}

.run-status-explanation.warning {
  border-color: color-mix(
    in srgb,
    var(--color-warning) 28%,
    var(--color-border-subtle)
  );
  background: color-mix(
    in srgb,
    var(--color-warning-soft) 62%,
    var(--color-surface)
  );
}

.run-status-explanation.danger {
  border-color: color-mix(
    in srgb,
    var(--color-danger) 28%,
    var(--color-border-subtle)
  );
  background: color-mix(
    in srgb,
    var(--color-danger-soft) 62%,
    var(--color-surface)
  );
}

.run-status-explanation strong {
  display: block;
  color: var(--color-text-primary);
  font-size: 13px;
}

.run-status-explanation p {
  margin: 4px 0 0;
  color: var(--color-text-secondary);
  font-size: 13px;
  line-height: 1.65;
}

.research-stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.research-stats article {
  display: flex;
  min-height: 112px;
  padding: 14px;
  border: 1px solid var(--color-border-subtle);
  border-radius: 12px;
  background: var(--color-bg-subtle);
  flex-direction: column;
  gap: 5px;
}

.research-stats span {
  color: var(--muted);
  font-size: 11px;
}

.research-stats strong {
  color: var(--color-text-primary);
  font-size: 21px;
  line-height: 1.25;
}

.research-stats small {
  margin-top: auto;
  color: var(--color-text-tertiary);
  font-size: 11px;
  line-height: 1.45;
}

.advanced-details {
  padding: 0;
}

.advanced-details > summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  padding: 20px 22px;
  cursor: pointer;
  list-style: none;
}

.advanced-details > summary::-webkit-details-marker {
  display: none;
}

.advanced-details > summary strong,
.advanced-details > summary span {
  display: block;
}

.advanced-summary-copy {
  min-width: 0;
}

.advanced-summary-copy .eyebrow {
  margin-bottom: 5px;
}

.advanced-summary-copy > span:last-child {
  margin-top: 4px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.55;
}

.advanced-toggle {
  flex: 0 0 auto;
  color: var(--color-primary);
  font-size: 12px;
  font-weight: 600;
}

.advanced-details[open] .advanced-toggle {
  font-size: 0;
}

.advanced-details[open] .advanced-toggle::after {
  font-size: 12px;
  content: "收起";
}

.advanced-details-body {
  display: flex;
  padding: 0 22px 22px;
  border-top: 1px solid var(--line);
  flex-direction: column;
  gap: 16px;
}

.advanced-details-body > *:first-child {
  margin-top: 18px;
}

.advanced-meta {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}

.advanced-meta > div {
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid var(--color-border-subtle);
  border-radius: 10px;
  background: var(--color-bg-subtle);
}

.advanced-meta span,
.advanced-meta strong {
  display: block;
}

.advanced-meta span {
  margin-bottom: 4px;
  color: var(--muted);
  font-size: 10px;
}

.advanced-meta strong {
  overflow-wrap: anywhere;
  font-size: 12px;
}

.technical-diagnostics {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.technical-diagnostics pre {
  max-height: 320px;
  overflow: auto;
  padding: 12px;
  border-radius: 10px;
  background: var(--color-bg-subtle);
  font-size: 11px;
  white-space: pre-wrap;
}

.technical-errors {
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding: 14px;
  border: 1px solid color-mix(
    in srgb,
    var(--color-danger) 24%,
    var(--color-border-subtle)
  );
  border-radius: 10px;
  background: var(--color-danger-soft);
}

.technical-errors > strong {
  font-size: 13px;
}

.technical-run-error {
  margin: 0;
  color: var(--color-text-primary);
  font-size: 12px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.technical-errors article {
  padding-top: 10px;
  border-top: 1px solid color-mix(
    in srgb,
    var(--color-danger) 18%,
    transparent
  );
}

.technical-errors article header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.technical-errors article header strong {
  min-width: 0;
  font-size: 12px;
  overflow-wrap: anywhere;
}

.technical-errors article header strong span {
  color: var(--color-text-secondary);
  font-size: 11px;
  font-weight: 500;
}

.technical-errors article p {
  margin: 6px 0 4px;
  font-size: 12px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.technical-errors article small {
  color: var(--color-text-secondary);
  font-size: 11px;
}

.run-progress {
  max-width: 560px;
  margin-top: 12px;
}

.run-progress > div {
  display: flex;
  justify-content: space-between;
  margin-bottom: 5px;
  color: var(--color-text-tertiary);
  font-size: 10px;
}

.run-progress strong {
  color: var(--color-text-primary);
  font-family: var(--font-mono);
}

.plan-estimate {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  margin-top: 10px;
}

.plan-estimate span {
  padding: 3px 8px;
  color: var(--color-text-tertiary);
  background: var(--color-bg-subtle);
  border-radius: var(--radius-pill);
  font-size: 10px;
}

.worker-state {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 14px;
  padding-top: 9px;
  margin-top: 8px;
  color: var(--color-text-tertiary);
  border-top: 1px solid var(--color-border-subtle);
  font-size: 10px;
}

.status-line,
.dimensions,
.node-head,
.node-meta,
.evidence-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.run-id {
  color: var(--muted);
  font-size: 12px;
}

.metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(70px, 1fr));
  gap: 10px;
}

.metrics div {
  padding: 10px 12px;
  border-radius: 12px;
  background: var(--color-bg-subtle);
  text-align: center;
}

.metrics strong,
.metrics span {
  display: block;
}

.metrics span {
  color: var(--muted);
  font-size: 11px;
}

.grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 18px;
}

.plan-tags {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 5px;
}

.evidence-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 16px;
  padding: 9px 10px;
  margin-top: 12px;
  color: var(--color-text-tertiary);
  background: var(--color-bg-subtle);
  border-radius: var(--radius-md);
  font-size: 10px;
}

.node-list,
.evidence-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 16px;
}

.node,
.evidence {
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 13px;
  background: var(--color-bg-subtle);
}

.node.running {
  border-color: color-mix(in srgb, var(--color-warning) 38%, transparent);
  background: var(--color-warning-soft);
}

.node.completed {
  border-color: color-mix(in srgb, var(--color-success) 34%, transparent);
}

.node.failed,
.evidence.invalid {
  border-color: color-mix(in srgb, var(--color-danger) 34%, transparent);
  background: var(--color-danger-soft);
}

.node p,
.evidence p,
.report-section p,
.limitations p {
  line-height: 1.65;
}

.node-meta {
  color: var(--muted);
  font-size: 12px;
}

.node-details {
  margin-top: 10px;
  border-color: var(--color-border-subtle);
}

.node-details :deep(.el-collapse-item__header),
.node-details :deep(.el-collapse-item__wrap) {
  background: transparent;
  border-color: var(--color-border-subtle);
}

.node-details :deep(.el-collapse-item__header) {
  color: var(--color-text-tertiary);
  font-size: 11px;
}

.node-details dl {
  margin: 0;
}

.node-details dl > div {
  display: grid;
  grid-template-columns: 100px minmax(0, 1fr);
  gap: 8px;
  padding: 7px 0;
  border-top: 1px solid var(--color-border-subtle);
}

.node-details dt {
  color: var(--color-text-tertiary);
  font-size: 10px;
}

.node-details dd {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: 11px;
  overflow-wrap: anywhere;
}

.binding-list {
  padding-left: 16px;
  margin: 0;
}

.binding-list li {
  margin: 3px 0;
}

.binding-list strong {
  color: var(--color-primary);
}

.node-json-output {
  max-height: 260px;
  padding: 9px;
  margin: 0;
  overflow: auto;
  color: var(--color-text-secondary);
  background: var(--color-surface);
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-sm);
  font-size: 10px;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.plan-history {
  padding: 4px 16px;
}

.execution-history {
  padding: 4px 16px;
}

.plan-history article {
  padding: 9px 0;
  border-top: 1px solid var(--color-border-subtle);
}

.execution-history article {
  padding: 10px 0;
  border-top: 1px solid var(--color-border-subtle);
}

.execution-history article:first-child {
  border-top: 0;
}

.execution-history article > div {
  display: flex;
  align-items: center;
  gap: 8px;
}

.execution-history article p {
  margin: 5px 0;
  color: var(--color-text-secondary);
  font-size: 11px;
}

.execution-history article small {
  color: var(--color-text-tertiary);
  font-size: 10px;
}

.plan-history article:first-child {
  border-top: 0;
}

.plan-history article > div {
  display: flex;
  align-items: center;
  gap: 8px;
}

.plan-history article p {
  margin: 5px 0 2px;
  color: var(--color-text-secondary);
  font-size: 12px;
}

.plan-history article small {
  color: var(--color-text-tertiary);
  font-size: 10px;
}

.plan-editor {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.editor-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 14px;
}

.budget-editor {
  padding: 14px;
  background: var(--color-bg-subtle);
  border-radius: var(--radius-md);
}

.budget-editor h4,
.node-editor-heading h4 {
  margin: 0 0 10px;
}

.budget-editor > div {
  display: grid;
  grid-template-columns: repeat(3, minmax(110px, 1fr));
  gap: 10px;
}

.budget-editor label,
.node-editor-grid label,
.full-field {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 5px;
}

.budget-editor label span,
.node-editor-grid label span,
.full-field > span {
  color: var(--color-text-secondary);
  font-size: 11px;
}

.node-editor-heading {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.node-editor-heading p {
  margin: 0;
}

.node-editor-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.node-editor-card {
  display: flex;
  padding: 14px;
  background: var(--color-bg-subtle);
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-md);
  flex-direction: column;
  gap: 10px;
}

.node-editor-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.node-editor-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.critical-field :deep(.el-checkbox) {
  min-height: 32px;
}

.full-field {
  width: 100%;
}

.mono-input :deep(textarea) {
  font-family: var(--font-mono);
  font-size: 11px;
}

.binding-preview {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 9px 10px;
  background: var(--color-primary-soft);
  border-radius: var(--radius-sm);
  font-size: 10px;
}

.binding-preview span {
  color: var(--color-text-secondary);
  font-family: var(--font-mono);
}

.tool-option {
  display: flex;
  flex-direction: column;
  line-height: 1.35;
}

.tool-option small {
  overflow: hidden;
  color: var(--color-text-tertiary);
  font-size: 9px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.node-error {
  color: var(--danger);
}

.evidence-head {
  justify-content: space-between;
  font-size: 12px;
}

.summary {
  font-size: 12px;
  white-space: normal;
  word-break: break-word;
}

@media (max-width: 980px) {
  .grid {
    grid-template-columns: 1fr;
  }

  .overview {
    align-items: stretch;
    flex-direction: column;
  }

  .research-stats,
  .advanced-meta {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .budget-editor > div,
  .node-editor-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 720px) {
  .goal-heading,
  .goal-actions,
  .overview,
  .advanced-details > summary,
  .panel-title {
    align-items: flex-start;
    flex-direction: column;
  }

  .research-stats,
  .advanced-meta {
    grid-template-columns: 1fr;
  }

  .metrics {
    width: 100%;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .plan-tags {
    justify-content: flex-start;
  }

  .agent-empty {
    flex-direction: column;
  }

  .agent-pipeline {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .goal-buttons,
  .draft-actions {
    width: 100%;
    justify-content: stretch;
    flex-direction: column;
  }

  .goal-buttons :deep(.el-button),
  .draft-actions :deep(.el-button) {
    width: 100%;
  }

  .editor-grid,
  .budget-editor > div,
  .node-editor-grid {
    grid-template-columns: 1fr;
  }

  .node-editor-heading {
    align-items: stretch;
    flex-direction: column;
  }
}
</style>
