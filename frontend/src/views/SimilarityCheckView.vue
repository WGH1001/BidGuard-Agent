<script setup lang="ts">
import { computed, nextTick, onActivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { ElMessageBox } from 'element-plus/es/components/message-box/index'
import { similarityApi, validateUploadFile } from '@/api'
import { useNotificationStore } from '@/stores/notifications'
import CopyActionBtn from '@/components/CopyActionBtn.vue'
import {
  formatMoneyDisplay,
  formatPageOrOffset,
  type SimilarityPairOut,
  type SimilarityReportDetailOut,
  type SimilarityReportSummaryOut,
  type SimilarityRiskLevel,
} from '@/api/types'

defineOptions({ name: 'SimilarityCheckView' })

const route = useRoute()
const notificationStore = useNotificationStore()
const reportFocusPulse = ref(false)
let reportFocusTimer: number | null = null
let lastHandledSimSeq = 0

function scrollSimilarityDetailFocus(): void {
  if (reportFocusTimer !== null) {
    window.clearTimeout(reportFocusTimer)
    reportFocusTimer = null
  }
  reportFocusPulse.value = false
  void nextTick(() => {
    document.getElementById('bg-similarity-detail')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    reportFocusPulse.value = true
    reportFocusTimer = window.setTimeout(() => {
      reportFocusPulse.value = false
      reportFocusTimer = null
    }, 1700)
  })
}

interface PendingBidItem {
  id: string
  file: File
  label: string
}

const titleInput = ref('')
const tenderFile = ref<File | null>(null)
const pendingBids = ref<PendingBidItem[]>([])
const enableAiReview = ref(true)
const comparing = ref(false)
const cancelling = ref(false)
const exporting = ref(false)

const loadingHistory = ref(false)
const historyList = ref<SimilarityReportSummaryOut[]>([])
const activeReport = ref<SimilarityReportDetailOut | null>(null)

const activeTab = ref<'findings' | 'passages' | 'bidders'>('findings')
const dimFilter = ref<string>('ALL')
const selectedPairKey = ref<string>('ALL')

let pollTimer: number | null = null

const DIMENSION_LABELS: Record<string, string> = {
  metadata_fingerprint: '元数据与内嵌图片',
  net_text_similarity: '净正文相似度',
  fingerprint_error: '异常指纹与外部串名',
  entity_collision: '主体与脱敏隐私号碰撞',
  price_regularity: '报价规律性关联',
  ai_semantic_review: 'AI 语义深层复核',
}

function riskLabel(level: SimilarityRiskLevel | string): string {
  if (level === 'high') return '高风险'
  if (level === 'medium') return '中风险'
  return '低风险'
}

function riskPillClass(level: SimilarityRiskLevel | string): string {
  if (level === 'high') return 'error'
  if (level === 'medium') return 'warning'
  return 'ok'
}

function severityPillClass(sev: string): string {
  if (sev === 'error') return 'error'
  if (sev === 'warning') return 'warning'
  return 'neutral'
}

function formatDateTime(iso?: string | null): string {
  if (!iso) return '—'
  const clean = iso.endsWith('Z') || iso.includes('+') ? iso : `${iso}Z`
  const dt = new Date(clean)
  if (Number.isNaN(dt.getTime())) return iso.slice(0, 19).replace('T', ' ')
  return dt.toLocaleString('zh-CN', { hour12: false })
}

function onTenderSelect(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = ''
  if (!f) return
  const chk = validateUploadFile(f)
  if (!chk.valid) {
    ElMessage.warning(chk.message)
    return
  }
  tenderFile.value = f
}

function stopPolling(): void {
  if (pollTimer !== null) {
    window.clearTimeout(pollTimer)
    pollTimer = null
  }
}

function isRunningStatus(status?: string | null): boolean {
  return status === 'queued' || status === 'running'
}

function schedulePoll(reportId: number): void {
  stopPolling()
  pollTimer = window.setTimeout(async () => {
    try {
      const detail = await similarityApi.detail(reportId)
      if (activeReport.value?.id === reportId || !activeReport.value) {
        activeReport.value = detail
      }
      const listRes = await similarityApi.list()
      historyList.value = listRes.items || []
      if (isRunningStatus(detail.status)) {
        schedulePoll(reportId)
      } else if (detail.status === 'completed') {
        notificationStore.notifyTaskTerminal({
          kind: 'similarity',
          targetId: detail.id,
          title: detail.title,
          summary: `最高净文本相似度 ${detail.max_similarity_pct}%（风险等级：${detail.risk_level}）`,
          tone: detail.risk_level === 'high' ? 'warning' : 'success',
          routePath: '/similarity',
          routeQuery: { report_id: String(detail.id) },
          dedupSuffix: `completed:${detail.created_at || ''}`,
        })
      } else if (detail.status === 'failed') {
        notificationStore.notifyTaskTerminal({
          kind: 'similarity',
          targetId: detail.id,
          title: detail.title,
          summary: detail.error_msg || '多标书交叉比对失败',
          tone: 'error',
          routePath: '/similarity',
          routeQuery: { report_id: String(detail.id) },
          dedupSuffix: `failed:${detail.created_at || ''}`,
        })
      }
    } catch {
      stopPolling()
    }
  }, 1500)
}

function onBidsSelect(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (files.length === 0) return

  for (const f of files) {
    const chk = validateUploadFile(f)
    if (!chk.valid) {
      ElMessage.warning(chk.message)
      continue
    }
    const stem = f.name.includes('.') ? f.name.slice(0, f.name.lastIndexOf('.')) : f.name
    pendingBids.value.push({
      id: `${f.name}-${f.size}-${Date.now()}-${Math.random()}`,
      file: f,
      label: stem.slice(0, 32) || `标书${pendingBids.value.length + 1}`,
    })
  }
}

function removePendingBid(idx: number): void {
  pendingBids.value.splice(idx, 1)
}

async function fetchHistory(): Promise<void> {
  loadingHistory.value = true
  try {
    const res = await similarityApi.list()
    historyList.value = res.items || []
    const runningItem = historyList.value.find((it) => isRunningStatus(it.status))
    if (!activeReport.value && historyList.value.length > 0) {
      await loadReportDetail(historyList.value[0].id)
    } else if (runningItem) {
      schedulePoll(runningItem.id)
    }
  } finally {
    loadingHistory.value = false
  }
}

async function loadReportDetail(reportId: number): Promise<void> {
  const detail = await similarityApi.detail(reportId)
  activeReport.value = detail
  dimFilter.value = 'ALL'
  selectedPairKey.value = 'ALL'
  if (isRunningStatus(detail.status)) {
    schedulePoll(detail.id)
  }
}

async function handleRunCompare(): Promise<void> {
  if (pendingBids.value.length < 2) {
    ElMessage.warning('请至少上传 2 份参选投标文件进行交叉比对')
    return
  }
  comparing.value = true
  try {
    const detail = await similarityApi.compare({
      bidFiles: pendingBids.value.map((x) => x.file),
      labels: pendingBids.value.map((x) => x.label.trim() || x.file.name),
      tenderFile: tenderFile.value,
      title: titleInput.value.trim() || undefined,
      enableAiReview: enableAiReview.value,
      asyncRun: true,
    })
    activeReport.value = detail
    dimFilter.value = 'ALL'
    selectedPairKey.value = 'ALL'
    activeTab.value = 'findings'
    const listRes = await similarityApi.list()
    historyList.value = listRes.items || []
    if (isRunningStatus(detail.status)) {
      ElMessage.info('交叉比对任务已在后台启动，切页不中断，完成后顶部将自动通知')
      notificationStore.registerTrackedJob({
        kind: 'similarity',
        targetId: detail.id,
        title: detail.title,
        status: detail.status,
        progress: detail.progress,
        stageDetail: detail.stage_detail || '交叉比对分析中…',
        routePath: '/similarity',
        routeQuery: { report_id: String(detail.id) },
      })
      schedulePoll(detail.id)
    } else {
      notificationStore.notifyTaskTerminal({
        kind: 'similarity',
        targetId: detail.id,
        title: detail.title,
        summary: `最高净文本相似度 ${detail.max_similarity_pct}%（风险等级：${detail.risk_level}）`,
        tone: detail.risk_level === 'high' ? 'warning' : 'success',
        routePath: '/similarity',
        routeQuery: { report_id: String(detail.id) },
        dedupSuffix: `completed:${detail.created_at || ''}`,
      })
    }
  } finally {
    comparing.value = false
  }
}

async function handleCancelActive(): Promise<void> {
  if (!activeReport.value || cancelling.value) return
  cancelling.value = true
  try {
    await similarityApi.cancel(activeReport.value.id)
    notificationStore.untrackJob('similarity', activeReport.value.id)
    stopPolling()
    await loadReportDetail(activeReport.value.id)
    const listRes = await similarityApi.list()
    historyList.value = listRes.items || []
    ElMessage.warning('已中断当前交叉比对任务')
  } finally {
    cancelling.value = false
  }
}

const rerunning = ref(false)
async function handleRerunActive(): Promise<void> {
  if (!activeReport.value || rerunning.value) return
  rerunning.value = true
  try {
    const detail = await similarityApi.rerun(activeReport.value.id, enableAiReview.value)
    activeReport.value = detail
    const listRes = await similarityApi.list()
    historyList.value = listRes.items || []
    notificationStore.registerTrackedJob({
      kind: 'similarity',
      targetId: detail.id,
      title: detail.title,
      status: detail.status,
      progress: detail.progress,
      stageDetail: detail.stage_detail || '交叉比对分析中…',
      routePath: '/similarity',
      routeQuery: { report_id: String(detail.id) },
    })
    schedulePoll(detail.id)
    ElMessage.success('已重新发起交叉比对')
  } finally {
    rerunning.value = false
  }
}

async function handleExportDocx(): Promise<void> {
  if (!activeReport.value) return
  exporting.value = true
  try {
    const fn = await similarityApi.downloadReport(
      activeReport.value.id,
      `${activeReport.value.title}_交叉比对分析报告.docx`,
    )
    ElMessage.success(`已导出对比报告：${fn}`)
  } finally {
    exporting.value = false
  }
}

async function handleDeleteReport(item: SimilarityReportSummaryOut): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `确认删除比对记录「${item.title}」及关联的上传标书文件吗？此操作不可撤销。`,
      '确认删除比对记录',
      {
        type: 'warning',
        confirmButtonText: '确认删除',
        cancelButtonText: '取消',
      },
    )
  } catch {
    return
  }
  await similarityApi.remove(item.id)
  ElMessage.success('已删除比对记录')
  if (activeReport.value?.id === item.id) {
    activeReport.value = null
  }
  await fetchHistory()
}

function pairKey(aLabel: string, bLabel: string): string {
  return `${aLabel}__vs__${bLabel}`
}

function findPairCell(idxA: number, idxB: number): SimilarityPairOut | null {
  if (!activeReport.value || idxA === idxB) return null
  const lo = Math.min(idxA, idxB)
  const hi = Math.max(idxA, idxB)
  return (
    activeReport.value.pair_matrix.find((p) => p.a_index === lo && p.b_index === hi) || null
  )
}

function selectPairFromMatrix(pair: SimilarityPairOut | null): void {
  if (!pair) return
  const key = pairKey(pair.a_label, pair.b_label)
  selectedPairKey.value = selectedPairKey.value === key ? 'ALL' : key
  activeTab.value = pair.shared_passage_count > 0 ? 'passages' : 'findings'
}

const filteredFindings = computed(() => {
  const list = activeReport.value?.findings || []
  return list.filter((f) => {
    if (dimFilter.value !== 'ALL' && f.dimension !== dimFilter.value) return false
    if (selectedPairKey.value !== 'ALL') {
      const k1 = pairKey(f.a_label, f.b_label)
      const k2 = pairKey(f.b_label, f.a_label)
      if (k1 !== selectedPairKey.value && k2 !== selectedPairKey.value) return false
    }
    return true
  })
})

const filteredPairs = computed(() => {
  const pairs = activeReport.value?.pair_matrix || []
  if (selectedPairKey.value === 'ALL') return pairs
  return pairs.filter((p) => pairKey(p.a_label, p.b_label) === selectedPairKey.value)
})

async function focusSimilarityReportTarget(rawReportId: unknown): Promise<void> {
  if (route.path !== '/similarity') return
  const reportId = Number(rawReportId || 0)
  if (!Number.isFinite(reportId) || reportId <= 0) {
    scrollSimilarityDetailFocus()
    return
  }
  await loadReportDetail(reportId).catch(() => undefined)
  scrollSimilarityDetailFocus()
}

watch(
  () => route.query.report_id,
  (rawReportId) => {
    if (Number(rawReportId || 0) > 0) {
      void focusSimilarityReportTarget(rawReportId)
    }
  },
)

watch(
  () => notificationStore.focusRequest.seq,
  (seq) => {
    if (!seq || seq <= lastHandledSimSeq || notificationStore.focusRequest.path !== '/similarity') return
    lastHandledSimSeq = seq
    const qId = notificationStore.focusRequest.query?.report_id
    void fetchHistory().then(() => focusSimilarityReportTarget(qId))
  },
)

onMounted(async () => {
  await fetchHistory()
  if (Number(route.query.report_id || 0) > 0) {
    await focusSimilarityReportTarget(route.query.report_id)
  }
})

onActivated(() => {
  const hasNewFocus =
    notificationStore.focusRequest.path === '/similarity' &&
    notificationStore.focusRequest.seq > lastHandledSimSeq
  if (hasNewFocus) {
    lastHandledSimSeq = notificationStore.focusRequest.seq
  }
  const qReport = Number(
    route.query.report_id || (hasNewFocus ? notificationStore.focusRequest.query?.report_id : 0) || 0,
  )
  if (qReport > 0 && (hasNewFocus || activeReport.value?.id !== qReport)) {
    void fetchHistory().then(() => focusSimilarityReportTarget(qReport))
  }
})

onUnmounted(() => {
  if (reportFocusTimer !== null) {
    window.clearTimeout(reportFocusTimer)
    reportFocusTimer = null
  }
  stopPolling()
})
</script>

<template>
  <div class="similarity-view">
    <!-- 顶部上传与比对控制台 -->
    <section class="bg-panel sim-upload-card">
      <div class="sim-hd">
        <div>
          <h2>多标书交叉比对与相似度分析</h2>
          <p>
            上传至少 2 份参选投标文件（不限数量，.docx / .pdf / .txt），建议附带《招标文件》以剥离公共条款消除误报；支持后台异步跑批与可选 AI 语义同构深层复核。
          </p>
        </div>
        <div class="sim-hd-actions">
          <el-checkbox v-model="enableAiReview">启用 AI 语义深层复核</el-checkbox>
          <el-input
            v-model="titleInput"
            placeholder="可选：输入本次比对任务名称"
            style="width: 220px"
            clearable
          />
          <el-button
            type="primary"
            class="sim-run-btn"
            :loading="comparing"
            :disabled="pendingBids.length < 2"
            @click="handleRunCompare"
          >
            {{ comparing ? '正在提交后台队列…' : `开始交叉比对 (${pendingBids.length} 份)` }}
          </el-button>
        </div>
      </div>

      <div class="sim-upload-grid">
        <!-- 左：可选招标底稿 -->
        <div class="sim-drop-box tender-box">
          <div class="box-title">
            <span>① 可选参照：《招标文件》</span>
            <el-tag size="small" type="info">防误报核心</el-tag>
          </div>
          <p class="box-desc">上传招标书后，比对引擎会自动扣除招标原条款与格式要求，只算真正自编正文的净相似度。</p>
          <div class="box-controls">
            <label class="pick-btn">
              <span>{{ tenderFile ? '更换招标文件' : '+ 选择招标文件 (.docx/.pdf/.txt)' }}</span>
              <input type="file" accept=".docx,.pdf,.txt" style="display: none" @change="onTenderSelect" />
            </label>
            <div v-if="tenderFile" class="picked-chip">
              <span class="fn">{{ tenderFile.name }}</span>
              <el-button link type="danger" size="small" @click="tenderFile = null">移除</el-button>
            </div>
          </div>
        </div>

        <!-- 右：2~6 份参选投标书 -->
        <div class="sim-drop-box bids-box">
          <div class="box-title">
            <span>② 参选投标文件列表（至少 2 份，不限上限）</span>
            <label class="pick-btn primary">
              <span>+ 添加投标书（可多选）</span>
              <input
                type="file"
                multiple
                accept=".docx,.pdf,.txt"
                style="display: none"
                @change="onBidsSelect"
              />
            </label>
          </div>

          <div v-if="pendingBids.length === 0" class="empty-bids-hint">
            尚未选择投标书，请点击右上角选择至少 2 份参选文件（支持任意数量与自定义简称）。
          </div>
          <div v-else class="pending-bid-list">
            <div v-for="(item, idx) in pendingBids" :key="item.id" class="pending-bid-row">
              <span class="idx-badge mono-num">#{{ idx + 1 }}</span>
              <el-input
                v-model="item.label"
                size="small"
                placeholder="文件简称（如：单位A）"
                style="width: 150px"
              />
              <span class="fn-txt" :title="item.file.name">{{ item.file.name }}</span>
              <el-button link type="danger" size="small" @click="removePendingBid(idx)">移除</el-button>
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- 主工作区：左历史列表 + 右对比总览与五维证据 -->
    <div class="sim-workspace">
      <aside class="bg-panel sim-history-pane" v-loading="loadingHistory">
        <div class="pane-hd">
          <span>历史比对记录 ({{ historyList.length }})</span>
          <el-button link type="primary" size="small" @click="fetchHistory">刷新</el-button>
        </div>

        <el-empty v-if="historyList.length === 0" description="暂无比对记录" :image-size="56" />
        <div v-else class="history-items">
          <div
            v-for="item in historyList"
            :key="item.id"
            class="history-item"
            :class="{ 'is-active': activeReport?.id === item.id }"
            @click="loadReportDetail(item.id)"
          >
            <div class="hi-top">
              <span class="hi-title">{{ item.title }}</span>
              <span class="sev-pill" :class="riskPillClass(item.risk_level)">
                {{ riskLabel(item.risk_level) }}
              </span>
            </div>
            <div class="hi-meta mono-num">
              <span>{{ item.bidder_count }} 份标书</span>
              <span>最高净相似 {{ item.max_similarity_pct.toFixed(2) }}%</span>
            </div>
            <div class="hi-foot">
              <span class="hi-time">{{ formatDateTime(item.created_at) }}</span>
              <el-button link type="danger" size="small" @click.stop="handleDeleteReport(item)">
                删除
              </el-button>
            </div>
          </div>
        </div>
      </aside>

      <main id="bg-similarity-detail" class="bg-panel sim-detail-pane" :class="{ 'bg-focus-flash': reportFocusPulse }">
        <el-empty
          v-if="!activeReport"
          description="请上传至少 2 份投标文件发起比对，或从左侧选择历史记录查看分析结果"
        />

        <template v-else-if="isRunningStatus(activeReport.status)">
          <div class="async-status-card">
            <div class="async-top">
              <div>
                <h3>{{ activeReport.title }}</h3>
                <p class="async-sub">{{ activeReport.stage_detail || '后台比对队列运行中，切换到其他页面不会中断…' }}</p>
              </div>
              <el-button type="danger" plain size="small" :loading="cancelling" @click="handleCancelActive">
                中断比对
              </el-button>
            </div>
            <el-progress :percentage="activeReport.progress || 10" :stroke-width="10" striped striped-flow />
          </div>
        </template>

        <template v-else-if="activeReport.status === 'failed'">
          <el-alert
            type="error"
            :closable="false"
            show-icon
            :title="`比对任务未完成：${activeReport.error_msg || '已取消或解析异常'}`"
          >
            <template #default>
              <div style="margin-top: 10px; display: flex; align-items: center; gap: 10px;">
                <el-button type="primary" size="small" :loading="rerunning" @click="handleRerunActive">
                  重新比对
                </el-button>
                <span style="font-size: 12px; color: var(--el-text-color-secondary);">
                  将直接复用已上传的原件重新执行交叉比对，无需重新上传
                </span>
              </div>
            </template>
          </el-alert>
        </template>

        <template v-else>
          <div class="report-hd">
            <div class="rh-main">
              <div class="rh-title-row">
                <h3>{{ activeReport.title }}</h3>
                <span class="sev-pill" :class="riskPillClass(activeReport.risk_level)">
                  {{ riskLabel(activeReport.risk_level) }} · 最高净相似度 {{ activeReport.max_similarity_pct.toFixed(2) }}%
                </span>
                <el-tag v-if="activeReport.tender_filename" size="small" type="success">
                  已剔除招标底稿：{{ activeReport.tender_filename }}
                </el-tag>
                <el-tag v-else size="small" type="warning">
                  未上传招标底稿（含公共条款）
                </el-tag>
              </div>
            </div>
            <el-button class="btn-download-docx" :loading="exporting" @click="handleExportDocx">
              导出比对分析报告 (.docx)
            </el-button>
          </div>

          <div
            v-if="activeReport.ai_review && activeReport.ai_review.status === 'done'"
            class="ai-review-banner"
          >
            <div class="ai-rv-title">AI 语义深层复核与误报排查综述</div>
            <div class="ai-rv-summary">{{ activeReport.ai_review.summary }}</div>
            <div v-if="activeReport.ai_review.false_positive_notes.length > 0" class="ai-rv-notes">
              <span v-for="(nt, ni) in activeReport.ai_review.false_positive_notes" :key="ni" class="ai-note-pill">
                {{ nt }}
              </span>
            </div>
          </div>

          <!-- 两两 N x N 净相似度矩阵热力表 -->
          <div class="matrix-section">
            <div class="sec-sub-hd">
              <span>两两对比净相似度矩阵（点击非对角格子可按组合筛选下方明细）</span>
              <el-button
                v-if="selectedPairKey !== 'ALL'"
                link
                type="primary"
                size="small"
                @click="selectedPairKey = 'ALL'"
              >
                清除组合筛选
              </el-button>
            </div>

            <div class="matrix-scroll">
              <table class="sim-matrix-table">
                <thead>
                  <tr>
                    <th>参选文件</th>
                    <th v-for="b in activeReport.bidders" :key="b.index">{{ b.label }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="rowB in activeReport.bidders" :key="rowB.index">
                    <td class="row-label">{{ rowB.label }}</td>
                    <td
                      v-for="colB in activeReport.bidders"
                      :key="colB.index"
                      :class="[
                        rowB.index === colB.index
                          ? 'diag-cell'
                          : `risk-cell-${findPairCell(rowB.index, colB.index)?.risk_level || 'low'}`,
                        {
                          'is-selected':
                            rowB.index !== colB.index &&
                            pairKey(
                              findPairCell(rowB.index, colB.index)?.a_label || '',
                              findPairCell(rowB.index, colB.index)?.b_label || '',
                            ) === selectedPairKey,
                        },
                      ]"
                      @click="selectPairFromMatrix(findPairCell(rowB.index, colB.index))"
                    >
                      <template v-if="rowB.index === colB.index">—</template>
                      <template v-else-if="findPairCell(rowB.index, colB.index)">
                        <div class="cell-net mono-num">
                          净 {{ findPairCell(rowB.index, colB.index)!.net_similarity_pct.toFixed(2) }}%
                        </div>
                        <div class="cell-raw mono-num">
                          原文 {{ findPairCell(rowB.index, colB.index)!.raw_similarity_pct.toFixed(2) }}%
                        </div>
                      </template>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <!-- 证据明细页签 -->
          <el-tabs v-model="activeTab" class="sim-tabs">
            <el-tab-pane :label="`五维检测证据 (${filteredFindings.length})`" name="findings">
              <div class="dim-filter-bar">
                <el-radio-group v-model="dimFilter" size="small">
                  <el-radio-button value="ALL">全部维度</el-radio-button>
                  <el-radio-button v-for="(lbl, key) in DIMENSION_LABELS" :key="key" :value="key">
                    {{ lbl }}
                  </el-radio-button>
                </el-radio-group>
              </div>

              <el-empty v-if="filteredFindings.length === 0" description="当前筛选下暂无异常撞车提示" :image-size="56" />
              <div v-else class="findings-list">
                <div v-for="(f, idx) in filteredFindings" :key="idx" class="finding-card">
                  <div class="fc-top">
                    <span class="sev-pill" :class="severityPillClass(f.severity)">
                      {{ f.severity === 'error' ? '高危异常' : f.severity === 'warning' ? '关注预警' : '提示' }}
                    </span>
                    <span class="fc-dim">{{ DIMENSION_LABELS[f.dimension] || f.dimension }}</span>
                    <span class="fc-code mono-num">{{ f.code }}</span>
                    <span class="fc-pair">{{ f.a_label }} ↔ {{ f.b_label }}</span>
                  </div>
                  <div class="fc-msg">{{ f.message }}</div>
                </div>
              </div>
            </el-tab-pane>

            <el-tab-pane label="连续雷同原句双栏对照" name="passages">
              <div v-for="pr in filteredPairs" :key="`${pr.a_index}-${pr.b_index}`" class="pair-passages-block">
                <div class="pp-hd">
                  <b>{{ pr.a_label }} ↔ {{ pr.b_label }}</b>
                  <span class="mono-num">
                    净相似度 {{ pr.net_similarity_pct.toFixed(2) }}% ｜ 共 {{ pr.shared_passage_count }} 处 ≥25 字一致自编句段
                  </span>
                </div>
                <div v-if="pr.shared_passages.length === 0" class="muted-empty">
                  剔除公共条款后未检出 ≥25 字连续一致自编长句。
                </div>
                <div v-else class="passage-cards">
                  <div v-for="(ps, pIdx) in pr.shared_passages" :key="pIdx" class="passage-card">
                    <div class="pc-head mono-num">
                      <span>一致长句 #{{ pIdx + 1 }}（连续 {{ ps.norm_chars }} 字）</span>
                      <span>
                        {{ pr.a_label }}: {{ formatPageOrOffset(ps.a_page ?? null, ps.a_offset) }}
                        ｜ {{ pr.b_label }}: {{ formatPageOrOffset(ps.b_page ?? null, ps.b_offset) }}
                      </span>
                    </div>
                    <div class="pc-cols">
                      <div class="pc-col">
                        <div class="pc-col-head">
                          <div class="pc-col-label">{{ pr.a_label }} 原文</div>
                          <CopyActionBtn :text="ps.a_quote" :label="`${pr.a_label}原文`" />
                        </div>
                        <div class="pc-quote">{{ ps.a_quote }}</div>
                      </div>
                      <div class="pc-col">
                        <div class="pc-col-head">
                          <div class="pc-col-label">{{ pr.b_label }} 原文</div>
                          <CopyActionBtn :text="ps.b_quote" :label="`${pr.b_label}原文`" />
                        </div>
                        <div class="pc-quote">{{ ps.b_quote }}</div>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </el-tab-pane>

            <el-tab-pane :label="`文档指纹与报价概览 (${activeReport.bidders.length})`" name="bidders">
              <el-table :data="activeReport.bidders" border size="small" style="width: 100%">
                <el-table-column prop="label" label="简称" width="140" />
                <el-table-column prop="filename" label="文件名" min-width="200" />
                <el-table-column label="总字数 / 净字数" width="145">
                  <template #default="{ row }">
                    <span class="mono-num">{{ row.chars }} / {{ row.net_chars }}</span>
                  </template>
                </el-table-column>
                <el-table-column label="文档作者 / 修改人" min-width="170">
                  <template #default="{ row }">
                    <span>{{
                      [row.metadata?.author, row.metadata?.last_modified_by].filter(Boolean).join(' / ') || '—'
                    }}</span>
                  </template>
                </el-table-column>
                <el-table-column prop="media_count" label="内嵌图片" width="90" align="center" />
                <el-table-column label="投标总价 (元)" width="150">
                  <template #default="{ row }">
                    <span class="mono-num">{{ formatMoneyDisplay(row.bid_total) }}</span>
                  </template>
                </el-table-column>
              </el-table>
            </el-tab-pane>
          </el-tabs>
        </template>
      </main>
    </div>
  </div>
</template>

<style scoped>
.similarity-view {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.sim-upload-card {
  padding: 18px 22px;
}

.sim-hd {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 14px;
  margin-bottom: 14px;
}

.sim-hd h2 {
  margin: 0 0 4px 0;
  font-size: 16px;
  font-weight: 800;
  color: var(--txt-strong);
}

.sim-hd p {
  margin: 0;
  font-size: 12.5px;
  color: var(--txt-sec);
}

.sim-hd-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.sim-upload-grid {
  display: grid;
  grid-template-columns: 320px 1fr;
  gap: 14px;
}

@media (max-width: 960px) {
  .sim-upload-grid {
    grid-template-columns: 1fr;
  }
}

.sim-drop-box {
  border: 1px dashed #cbd5e1;
  border-radius: 8px;
  padding: 12px 14px;
  background: #f8fafc;
}

.box-title {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-weight: 700;
  font-size: 13px;
  color: var(--txt-strong);
  margin-bottom: 6px;
}

.box-desc {
  font-size: 12px;
  color: var(--txt-sec);
  margin: 0 0 10px 0;
  line-height: 1.45;
}

.box-controls {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.pick-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 5px 12px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #fff;
  color: #334155;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.pick-btn.primary {
  border-color: var(--brand);
  color: var(--brand);
}

.picked-chip {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 4px 8px;
  background: #fff;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  font-size: 12px;
}

.picked-chip .fn {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.empty-bids-hint {
  font-size: 12px;
  color: #64748b;
  padding: 14px 0;
}

.pending-bid-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 8px;
}

.pending-bid-row {
  display: flex;
  align-items: center;
  gap: 8px;
  background: #fff;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 5px 8px;
}

.idx-badge {
  font-size: 11px;
  font-weight: 700;
  color: #64748b;
  width: 24px;
}

.fn-txt {
  flex: 1;
  font-size: 12px;
  color: #334155;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sim-workspace {
  display: grid;
  grid-template-columns: 300px 1fr;
  gap: 16px;
  align-items: start;
}

@media (max-width: 1024px) {
  .sim-workspace {
    grid-template-columns: 1fr;
  }
}

.sim-history-pane {
  padding: 14px;
  min-height: 420px;
}

.pane-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 13px;
  font-weight: 700;
  margin-bottom: 10px;
}

.history-items {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.history-item {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px;
  cursor: pointer;
  background: #fff;
  transition: border-color 0.15s;
}

.history-item.is-active {
  border-color: var(--brand);
  background: var(--brand-soft);
}

.hi-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 6px;
  margin-bottom: 4px;
}

.hi-title {
  font-size: 13px;
  font-weight: 700;
  color: var(--txt-strong);
  word-break: break-word;
}

.hi-meta {
  display: flex;
  justify-content: space-between;
  font-size: 11.5px;
  color: #475569;
  margin-bottom: 4px;
}

.hi-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.hi-time {
  font-size: 11px;
  color: #94a3b8;
}

.sim-detail-pane {
  padding: 18px 20px;
  min-width: 0;
  min-height: 420px;
}

.report-hd {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 12px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--border-line);
  margin-bottom: 14px;
}

.rh-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.rh-title-row h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 800;
  color: var(--txt-strong);
}

.matrix-section {
  margin-bottom: 16px;
}

.sec-sub-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 12.5px;
  font-weight: 700;
  color: #334155;
  margin-bottom: 8px;
}

.matrix-scroll {
  overflow-x: auto;
}

.sim-matrix-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
  text-align: center;
}

.sim-matrix-table th,
.sim-matrix-table td {
  border: 1px solid #cbd5e1;
  padding: 8px 10px;
}

.sim-matrix-table th {
  background: #f1f5f9;
  font-weight: 700;
  color: #0f172a;
}

.row-label {
  background: #f8fafc;
  font-weight: 700;
  text-align: left !important;
}

.diag-cell {
  background: #f8fafc;
  color: #94a3b8;
}

.risk-cell-low {
  background: #ecfdf5;
  color: #065f46;
  cursor: pointer;
}

.risk-cell-medium {
  background: #fffbeb;
  color: #92400e;
  cursor: pointer;
}

.risk-cell-high {
  background: #fef2f2;
  color: #991b1b;
  cursor: pointer;
}

.is-selected {
  outline: 2px solid var(--brand);
  outline-offset: -2px;
}

.cell-net {
  font-weight: 700;
}

.cell-raw {
  font-size: 11px;
  opacity: 0.8;
}

.dim-filter-bar {
  margin-bottom: 12px;
}

.findings-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.finding-card {
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 10px 12px;
  background: #fff;
}

.fc-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 4px;
}

.fc-dim {
  font-size: 12px;
  font-weight: 700;
  color: #334155;
}

.fc-code {
  font-size: 11px;
  color: #64748b;
}

.fc-pair {
  font-size: 12px;
  color: #0f172a;
  font-weight: 600;
}

.fc-msg {
  font-size: 13px;
  color: #1e293b;
  line-height: 1.5;
}

.pair-passages-block {
  margin-bottom: 16px;
}

.pp-hd {
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 13px;
  padding: 6px 10px;
  background: #f1f5f9;
  border-radius: 6px;
  margin-bottom: 8px;
}

.muted-empty {
  font-size: 12px;
  color: #64748b;
  padding: 6px 10px;
}

.passage-cards {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.passage-card {
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 10px;
  background: #fff;
}

.pc-head {
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 11.5px;
  color: #475569;
  margin-bottom: 8px;
}

.pc-cols {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}

@media (max-width: 820px) {
  .pc-cols {
    grid-template-columns: 1fr;
  }
}

.pc-col {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 4px;
  padding: 8px;
}

.pc-col-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-bottom: 4px;
}

.pc-col-label {
  font-size: 11.5px;
  font-weight: 700;
  color: #334155;
}

.pc-quote {
  font-size: 12.5px;
  color: #0f172a;
  line-height: 1.5;
  word-break: break-word;
}

.async-status-card {
  padding: 20px;
  border: 1px solid #bfdbfe;
  background: #eff6ff;
  border-radius: 8px;
}

.async-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 14px;
}

.async-top h3 {
  margin: 0 0 4px;
  font-size: 16px;
  color: #0f172a;
}

.async-sub {
  margin: 0;
  font-size: 13px;
  color: #1e40af;
}

.ai-review-banner {
  background: #f8fafc;
  border: 1px solid #cbd5e1;
  border-left: 4px solid #2563eb;
  border-radius: 6px;
  padding: 12px 14px;
  margin-bottom: 14px;
}

.ai-rv-title {
  font-size: 13px;
  font-weight: 700;
  color: #1e3a8a;
  margin-bottom: 4px;
}

.ai-rv-summary {
  font-size: 13px;
  color: #1e293b;
  line-height: 1.55;
}

.ai-rv-notes {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.ai-note-pill {
  font-size: 12px;
  color: #334155;
  background: #e2e8f0;
  padding: 2px 8px;
  border-radius: 4px;
}

.sim-hd-actions {
  width: 100%;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.sim-run-btn {
  margin-left: auto;
}

.report-hd {
  flex-wrap: nowrap;
}

.rh-main {
  flex: 1;
  min-width: 0;
}

.btn-download-docx {
  background: #0f172a;
  border-color: #0f172a;
  color: #ffffff;
  font-weight: 600;
  border-radius: 8px;
  flex-shrink: 0;
}

.btn-download-docx:hover,
.btn-download-docx:focus {
  background: #1e293b;
  border-color: #1e293b;
  color: #ffffff;
}

.history-item {
  border-left: 3px solid transparent;
}

.history-item.is-active {
  border-left-color: var(--brand, #1d4ed8);
  background: #f5f8ff;
}

@media (max-width: 768px) {
  .report-hd {
    flex-wrap: wrap;
    gap: 10px;
  }

  .sim-run-btn {
    margin-left: 0;
  }

  .pending-bid-row {
    flex-wrap: wrap;
    gap: 6px;
  }
}
</style>
