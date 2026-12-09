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
  type SimilarityMatchedImageItem,
  type SimilarityPairOut,
  type SimilarityReportDetailOut,
  type SimilarityReportSummaryOut,
  type SimilarityRiskLevel,
  type SimilaritySharedPassageItem,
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
  groupName: string
  relHint?: string
}

interface PassageIndexEntry {
  key: string
  pair: SimilarityPairOut
  passage: SimilaritySharedPassageItem
  idxInPair: number
}

interface MatchedImageDialogEntry {
  key: string
  aLabel: string
  bLabel: string
  aGroup: string
  bGroup: string
  aFilename: string
  bFilename: string
  truncated: boolean
  totalMatchedCount: number
  image: SimilarityMatchedImageItem
}

const titleInput = ref('')
const tenderFile = ref<File | null>(null)
const pendingBids = ref<PendingBidItem[]>([])
const uploadMode = ref<'single' | 'grouped'>('single')
const targetGroup = ref<string>('商务组')
const customGroupInput = ref<string>('')
const customKeywordsInput = ref<string>('')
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
const selectedPassageKey = ref<string>('')

const imageDialogVisible = ref(false)
const currentImageIdx = ref(0)
const blobUrlCache = ref<Record<string, string>>({})
const blobLoadingKeys = ref<Record<string, boolean>>({})
const blobErrorKeys = ref<Record<string, boolean>>({})

let pollTimer: number | null = null

const DIMENSION_LABELS: Record<string, string> = {
  metadata_fingerprint: '元数据、软件与修订指纹',
  net_text_similarity: '净正文相似度',
  fingerprint_error: '异常指纹与外部串名',
  entity_collision: '主体与脱敏隐私号碰撞',
  price_regularity: '报价规律与异常零元同步',
  custom_keyword: '自定义敏感词碰撞',
  group_validation: '分组校验提示',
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

function clearMediaBlobCache(): void {
  for (const url of Object.values(blobUrlCache.value)) {
    try {
      window.URL.revokeObjectURL(url)
    } catch {
      // ignore
    }
  }
  blobUrlCache.value = {}
  blobLoadingKeys.value = {}
  blobErrorKeys.value = {}
}

function activeTargetGroupName(): string {
  if (uploadMode.value !== 'grouped') return '默认组'
  const g = (customGroupInput.value.trim() || targetGroup.value.trim() || '默认组').slice(0, 32)
  return g || '默认组'
}

const groupStatsList = computed(() => {
  const counts = new Map<string, number>()
  for (const item of pendingBids.value) {
    const g = uploadMode.value === 'grouped' ? (item.groupName.trim() || '默认组') : '默认组'
    counts.set(g, (counts.get(g) || 0) + 1)
  }
  return Array.from(counts.entries()).map(([groupName, count]) => ({ groupName, count }))
})

const hasComparableGroup = computed(() => groupStatsList.value.some((g) => g.count >= 2))

const singleFileWarningGroups = computed(() =>
  groupStatsList.value.filter((g) => g.count === 1).map((g) => g.groupName),
)

function appendPendingBidFiles(files: File[], fromFolder = false): void {
  const gName = activeTargetGroupName()
  let added = 0
  let skipped = 0
  let duplicated = 0
  for (const f of files) {
    const chk = validateUploadFile(f)
    if (!chk.valid) {
      if (!fromFolder) {
        ElMessage.warning(chk.message)
      }
      skipped += 1
      continue
    }
    const relPath = (f as File & { webkitRelativePath?: string }).webkitRelativePath || ''
    const exists = pendingBids.value.some(
      (it) => it.file.name === f.name && it.file.size === f.size && it.groupName === gName,
    )
    if (exists) {
      duplicated += 1
      continue
    }
    const stem = f.name.includes('.') ? f.name.slice(0, f.name.lastIndexOf('.')) : f.name
    pendingBids.value.push({
      id: `${f.name}-${f.size}-${Date.now()}-${Math.random()}`,
      file: f,
      label: stem.slice(0, 32) || `标书${pendingBids.value.length + 1}`,
      groupName: gName,
      relHint: relPath || undefined,
    })
    added += 1
  }
  if (fromFolder) {
    if (added > 0) {
      const skipMsg = skipped > 0 ? `，过滤非支持格式或异常文件 ${skipped} 份` : ''
      const dupMsg = duplicated > 0 ? `，跳过重复 ${duplicated} 份` : ''
      ElMessage.success(`已从文件夹导入 ${added} 份标书至「${gName}」${skipMsg}${dupMsg}`)
    } else {
      ElMessage.warning(`目录中未发现可比对的有效文件（仅支持 .docx / .pdf / .txt，跳过 ${skipped + duplicated} 项）`)
    }
  }
}

function onBidsSelect(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (files.length === 0) return
  appendPendingBidFiles(files, false)
}

function onBidsFolderSelect(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (files.length === 0) return
  appendPendingBidFiles(files, true)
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
  if (activeReport.value?.id !== detail.id) {
    clearMediaBlobCache()
    imageDialogVisible.value = false
    currentImageIdx.value = 0
  }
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
  if (!hasComparableGroup.value) {
    ElMessage.warning('当前所有分组均不足 2 份文件，请至少在同一分组下放置 2 份投标文件')
    return
  }
  comparing.value = true
  try {
    const effectiveGroups = pendingBids.value.map((x) =>
      uploadMode.value === 'grouped' ? x.groupName.trim() || '默认组' : '默认组',
    )
    const detail = await similarityApi.compare({
      bidFiles: pendingBids.value.map((x) => x.file),
      labels: pendingBids.value.map((x) => x.label.trim() || x.file.name),
      groups: effectiveGroups,
      customKeywords: customKeywordsInput.value.trim() || undefined,
      tenderFile: tenderFile.value,
      title: titleInput.value.trim() || undefined,
      enableAiReview: enableAiReview.value,
      asyncRun: true,
    })
    clearMediaBlobCache()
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
    clearMediaBlobCache()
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
    clearMediaBlobCache()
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

const hasMultipleGroups = computed(() => {
  const bidders = activeReport.value?.bidders || []
  const distinct = new Set(bidders.map((b) => b.group_name || '默认组'))
  return distinct.size > 1 || (distinct.size === 1 && !distinct.has('默认组'))
})

const passageIndexList = computed<PassageIndexEntry[]>(() => {
  const out: PassageIndexEntry[] = []
  filteredPairs.value.forEach((pr, pIdx) => {
    ;(pr.shared_passages || []).forEach((ps, sIdx) => {
      out.push({
        key: `${pr.a_index}-${pr.b_index}-${pIdx}-${sIdx}`,
        pair: pr,
        passage: ps,
        idxInPair: sIdx + 1,
      })
    })
  })
  return out
})

watch(
  passageIndexList,
  (list) => {
    if (list.length === 0) {
      selectedPassageKey.value = ''
      return
    }
    if (!list.some((it) => it.key === selectedPassageKey.value)) {
      selectedPassageKey.value = list[0].key
    }
  },
  { immediate: true },
)

const activePassageItem = computed<PassageIndexEntry | null>(() => {
  if (passageIndexList.value.length === 0) return null
  return (
    passageIndexList.value.find((it) => it.key === selectedPassageKey.value) ||
    passageIndexList.value[0]
  )
})

const bidderByLabelMap = computed(() => {
  const map = new Map<string, { filename: string; groupName: string }>()
  for (const b of activeReport.value?.bidders || []) {
    map.set(b.label, { filename: b.filename, groupName: b.group_name || '默认组' })
  }
  return map
})

const matchedImageEntries = computed<MatchedImageDialogEntry[]>(() => {
  const findings = activeReport.value?.findings || []
  const entries: MatchedImageDialogEntry[] = []
  for (const f of findings) {
    if (f.code !== 'SAME_EMBEDDED_IMAGE') continue
    if (selectedPairKey.value !== 'ALL') {
      const k1 = pairKey(f.a_label, f.b_label)
      const k2 = pairKey(f.b_label, f.a_label)
      if (k1 !== selectedPairKey.value && k2 !== selectedPairKey.value) continue
    }
    const detail = (f.detail || {}) as Record<string, unknown>
    const imgs = Array.isArray(detail.matched_images)
      ? (detail.matched_images as SimilarityMatchedImageItem[])
      : []
    const truncated = Boolean(detail.truncated)
    const totalMatchedCount = Number(detail.total_matched_count || detail.shared_count || imgs.length || 0)
    const metaA = bidderByLabelMap.value.get(f.a_label)
    const metaB = bidderByLabelMap.value.get(f.b_label)
    imgs.forEach((img, idx) => {
      entries.push({
        key: `${f.a_label}-${f.b_label}-${img.sha256_prefix}-${idx}`,
        aLabel: f.a_label,
        bLabel: f.b_label,
        aGroup: metaA?.groupName || String(detail.group_name || '默认组'),
        bGroup: metaB?.groupName || String(detail.group_name || '默认组'),
        aFilename: metaA?.filename || f.a_label,
        bFilename: metaB?.filename || f.b_label,
        truncated,
        totalMatchedCount,
        image: img,
      })
    })
  }
  return entries
})

const activeImageEntry = computed<MatchedImageDialogEntry | null>(() => {
  const list = matchedImageEntries.value
  if (list.length === 0) return null
  const idx = Math.max(0, Math.min(currentImageIdx.value, list.length - 1))
  return list[idx]
})

const summaryMetrics = computed(() => {
  const rep = activeReport.value
  if (!rep) {
    return {
      passages: 0,
      images: 0,
      keywords: 0,
      singleKeywordHits: 0,
      metadata: 0,
      price: 0,
    }
  }
  const passages = (rep.pair_matrix || []).reduce((acc, p) => acc + (p.shared_passage_count || 0), 0)
  let images = 0
  let kwCollisions = 0
  let metadata = 0
  let price = 0
  for (const f of rep.findings || []) {
    if (f.code === 'SAME_EMBEDDED_IMAGE') {
      const det = (f.detail || {}) as Record<string, unknown>
      images += Number(det.total_matched_count || det.shared_count || 0)
    } else if (f.dimension === 'custom_keyword') {
      kwCollisions += 1
    } else if (f.dimension === 'metadata_fingerprint') {
      metadata += 1
    } else if (f.dimension === 'price_regularity') {
      price += 1
    }
  }
  const singleKeywordHits = (rep.keyword_hits_summary || []).reduce((acc, s) => acc + (s.total_hits || 0), 0)
  return {
    passages,
    images,
    keywords: kwCollisions,
    singleKeywordHits,
    metadata,
    price,
  }
})

async function ensureImageLoaded(entry: MatchedImageDialogEntry | null): Promise<void> {
  if (!entry || !activeReport.value) return
  const imgKey = entry.image.image_key
  if (!entry.image.previewable || !imgKey) return
  if (blobUrlCache.value[imgKey] || blobLoadingKeys.value[imgKey]) return
  blobLoadingKeys.value = { ...blobLoadingKeys.value, [imgKey]: true }
  blobErrorKeys.value = { ...blobErrorKeys.value, [imgKey]: false }
  try {
    const objUrl = await similarityApi.fetchMediaObjectUrl(activeReport.value.id, imgKey)
    blobUrlCache.value = { ...blobUrlCache.value, [imgKey]: objUrl }
  } catch {
    blobErrorKeys.value = { ...blobErrorKeys.value, [imgKey]: true }
  } finally {
    blobLoadingKeys.value = { ...blobLoadingKeys.value, [imgKey]: false }
  }
}

watch(
  [imageDialogVisible, activeImageEntry],
  ([visible, entry]) => {
    if (visible && entry) {
      void ensureImageLoaded(entry)
    }
  },
)

function openImageCompareDialog(pairScope?: { aLabel: string; bLabel: string }): void {
  if (pairScope) {
    selectedPairKey.value = pairKey(pairScope.aLabel, pairScope.bLabel)
  }
  if (matchedImageEntries.value.length === 0) {
    ElMessage.info('当前筛选范围内暂无可对照的相同内嵌图片')
    return
  }
  currentImageIdx.value = 0
  imageDialogVisible.value = true
  void ensureImageLoaded(matchedImageEntries.value[0])
}

async function handleDownloadMatchedMedia(imageKey?: string | null): Promise<void> {
  if (!activeReport.value || !imageKey) return
  try {
    const fn = await similarityApi.downloadMediaFile(activeReport.value.id, imageKey)
    ElMessage.success(`已下载原始图文件：${fn}`)
  } catch {
    ElMessage.error('下载原始图文件失败')
  }
}

function jumpBySummaryCard(target: 'passages' | 'images' | 'keywords' | 'metadata' | 'price'): void {
  if (target === 'images') {
    openImageCompareDialog()
    return
  }
  if (target === 'passages') {
    activeTab.value = 'passages'
    return
  }
  activeTab.value = 'findings'
  if (target === 'keywords') dimFilter.value = 'custom_keyword'
  else if (target === 'metadata') dimFilter.value = 'metadata_fingerprint'
  else if (target === 'price') dimFilter.value = 'price_regularity'
}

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
  clearMediaBlobCache()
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
            :disabled="!hasComparableGroup"
            @click="handleRunCompare"
          >
            {{ comparing ? '正在提交后台队列…' : `开始交叉比对 (${pendingBids.length} 份)` }}
          </el-button>
        </div>
      </div>

      <div class="sim-upload-grid">
        <!-- 左：可选招标底稿与自定义敏感词 -->
        <div class="sim-drop-box tender-box">
          <div class="box-title">
            <span>① 可选参照：《招标文件》与重点敏感词</span>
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
            <div class="kw-input-wrap">
              <div class="kw-input-lbl">自定义重点排查敏感词（可选，逗号/顿号/换行分隔，最多 50 词）</div>
              <el-input
                v-model="customKeywordsInput"
                type="textarea"
                :rows="2"
                placeholder="例如：陪标代写人名、特定项目简称、历史业主名称…"
                resize="none"
              />
            </div>
          </div>
        </div>

        <!-- 右：不限份数参选投标书（支持分组与目录批量导入） -->
        <div class="sim-drop-box bids-box">
          <div class="box-title">
            <span>② 参选投标文件列表（支持分组与文件夹批量导入）</span>
            <div class="upload-btns-row">
              <label class="pick-btn primary">
                <span>+ 添加文件（多选）</span>
                <input
                  type="file"
                  multiple
                  accept=".docx,.pdf,.txt"
                  style="display: none"
                  @change="onBidsSelect"
                />
              </label>
              <label class="pick-btn">
                <span>批量导入文件夹</span>
                <input
                  type="file"
                  multiple
                  webkitdirectory
                  style="display: none"
                  @change="onBidsFolderSelect"
                />
              </label>
            </div>
          </div>

          <div class="group-mode-bar">
            <el-radio-group v-model="uploadMode" size="small">
              <el-radio-button value="single">单组全量比对</el-radio-button>
              <el-radio-button value="grouped">按组分别比对（商务 / 技术组）</el-radio-button>
            </el-radio-group>

            <div v-if="uploadMode === 'grouped'" class="group-target-row">
              <span class="gt-lbl">当前投入分组：</span>
              <el-button
                size="small"
                :type="targetGroup === '商务组' && !customGroupInput.trim() ? 'primary' : 'default'"
                @click="targetGroup = '商务组'; customGroupInput = ''"
              >
                商务组
              </el-button>
              <el-button
                size="small"
                :type="targetGroup === '技术组' && !customGroupInput.trim() ? 'primary' : 'default'"
                @click="targetGroup = '技术组'; customGroupInput = ''"
              >
                技术组
              </el-button>
              <el-input
                v-model="customGroupInput"
                size="small"
                placeholder="或输入自定义组名"
                style="width: 140px"
                clearable
              />
            </div>
          </div>

          <div v-if="uploadMode === 'grouped' && groupStatsList.length > 0" class="group-pills-summary">
            <el-tag
              v-for="gs in groupStatsList"
              :key="gs.groupName"
              size="small"
              :type="gs.count >= 2 ? 'success' : 'warning'"
              effect="plain"
            >
              {{ gs.groupName }}：{{ gs.count }} 份{{ gs.count < 2 ? '（不足2份将跳过）' : '' }}
            </el-tag>
          </div>

          <div v-if="singleFileWarningGroups.length > 0 && hasComparableGroup" class="group-warn-inline">
            提示：{{ singleFileWarningGroups.join('、') }} 仅 1 份文件，提交后将自动跳过该组组内配对。
          </div>

          <div v-if="pendingBids.length === 0" class="empty-bids-hint">
            尚未选择投标书，请在右上角多选文件或选择文件夹批量导入至少 2 份参选文件（支持 .docx / .pdf / .txt）。
          </div>
          <div v-else class="pending-bid-list">
            <div v-for="(item, idx) in pendingBids" :key="item.id" class="pending-bid-row">
              <span class="idx-badge mono-num">#{{ idx + 1 }}</span>
              <el-input
                v-if="uploadMode === 'grouped'"
                v-model="item.groupName"
                size="small"
                placeholder="组名"
                style="width: 96px"
              />
              <el-input
                v-model="item.label"
                size="small"
                placeholder="文件简称（如：单位A）"
                style="width: 145px"
              />
              <span class="fn-txt" :title="item.relHint || item.file.name">
                {{ item.relHint || item.file.name }}
              </span>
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

          <!-- E51 总览 5 联直跳卡片 -->
          <div class="sim-summary-cards">
            <button type="button" class="sum-jump-card" @click="jumpBySummaryCard('passages')">
              <span class="sjc-lbl">相同长句数（≥25字）</span>
              <strong class="sjc-val mono-num">{{ summaryMetrics.passages }}</strong>
              <span class="sjc-act">点击双栏高亮对照 →</span>
            </button>
            <button
              type="button"
              class="sum-jump-card"
              :class="{ 'is-alert': summaryMetrics.images > 0 }"
              @click="jumpBySummaryCard('images')"
            >
              <span class="sjc-lbl">相同内嵌图片数</span>
              <strong class="sjc-val mono-num">{{ summaryMetrics.images }}</strong>
              <span class="sjc-act">点击左右原图对照 →</span>
            </button>
            <button
              type="button"
              class="sum-jump-card"
              :class="{ 'is-alert': summaryMetrics.keywords > 0 }"
              @click="jumpBySummaryCard('keywords')"
            >
              <span class="sjc-lbl">敏感词碰撞 / 单标命中</span>
              <strong class="sjc-val mono-num">{{ summaryMetrics.keywords }} / {{ summaryMetrics.singleKeywordHits }}</strong>
              <span class="sjc-act">定位敏感词明细 →</span>
            </button>
            <button
              type="button"
              class="sum-jump-card"
              :class="{ 'is-alert': summaryMetrics.metadata > 0 }"
              @click="jumpBySummaryCard('metadata')"
            >
              <span class="sjc-lbl">文件属性与修订异常</span>
              <strong class="sjc-val mono-num">{{ summaryMetrics.metadata }}</strong>
              <span class="sjc-act">查看作者/工具/修订 →</span>
            </button>
            <button
              type="button"
              class="sum-jump-card"
              :class="{ 'is-alert': summaryMetrics.price > 0 }"
              @click="jumpBySummaryCard('price')"
            >
              <span class="sjc-lbl">报价规律与异常零元</span>
              <strong class="sjc-val mono-num">{{ summaryMetrics.price }}</strong>
              <span class="sjc-act">查看报价撞车证据 →</span>
            </button>
          </div>

          <div v-if="(activeReport.skipped_groups || []).length > 0" class="skipped-groups-banner">
            <el-alert
              type="info"
              :closable="false"
              show-icon
              :title="`分组跳过说明：${activeReport.skipped_groups!.map((g) => g.reason).join('；')}`"
            />
          </div>

          <!-- 两两 N x N 净相似度矩阵热力表 -->
          <div class="matrix-section">
            <div class="sec-sub-hd">
              <span>两两对比净相似度矩阵（点击非对角同组格子可按组合筛选下方明细）</span>
              <div class="sec-sub-actions">
                <el-button
                  v-if="matchedImageEntries.length > 0"
                  type="primary"
                  plain
                  size="small"
                  @click="openImageCompareDialog()"
                >
                  查看左右重复图片对照 ({{ matchedImageEntries.length }})
                </el-button>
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
            </div>

            <div class="matrix-scroll">
              <table class="sim-matrix-table">
                <thead>
                  <tr>
                    <th>参选文件</th>
                    <th v-for="b in activeReport.bidders" :key="b.index">
                      <div>{{ b.label }}</div>
                      <div v-if="hasMultipleGroups" class="th-group-sub">{{ b.group_name || '默认组' }}</div>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="rowB in activeReport.bidders" :key="rowB.index">
                    <td class="row-label">
                      <div>{{ rowB.label }}</div>
                      <div v-if="hasMultipleGroups" class="th-group-sub">{{ rowB.group_name || '默认组' }}</div>
                    </td>
                    <td
                      v-for="colB in activeReport.bidders"
                      :key="colB.index"
                      :class="[
                        rowB.index === colB.index
                          ? 'diag-cell'
                          : findPairCell(rowB.index, colB.index)
                            ? `risk-cell-${findPairCell(rowB.index, colB.index)!.risk_level}`
                            : 'cross-group-cell',
                        {
                          'is-selected':
                            rowB.index !== colB.index &&
                            Boolean(findPairCell(rowB.index, colB.index)) &&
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
                        <div v-if="(findPairCell(rowB.index, colB.index)!.shared_image_count || 0) > 0" class="cell-img-badge mono-num">
                          同图 {{ findPairCell(rowB.index, colB.index)!.shared_image_count }}
                        </div>
                      </template>
                      <template v-else>
                        <span class="cross-grp-txt">异组不比</span>
                      </template>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <!-- 证据明细页签 -->
          <el-tabs v-model="activeTab" class="sim-tabs">
            <el-tab-pane :label="`多维及围标证据 (${filteredFindings.length})`" name="findings">
              <div class="dim-filter-bar">
                <el-radio-group v-model="dimFilter" size="small">
                  <el-radio-button value="ALL">全部维度</el-radio-button>
                  <el-radio-button v-for="(lbl, key) in DIMENSION_LABELS" :key="key" :value="key">
                    {{ lbl }}
                  </el-radio-button>
                </el-radio-group>
              </div>

              <div
                v-if="(activeReport.custom_keywords || []).length > 0 && (dimFilter === 'ALL' || dimFilter === 'custom_keyword')"
                class="kw-summary-box"
              >
                <div class="kw-sum-hd">
                  <b>自定义敏感词单标排查结果</b>
                  <span class="kw-tags">
                    共排查 {{ activeReport.custom_keywords!.length }} 词：{{ activeReport.custom_keywords!.join('、') }}
                  </span>
                </div>
                <div v-if="(activeReport.keyword_hits_summary || []).length === 0" class="kw-none-tip">
                  所有参选文件正文均未检出上述自定义敏感词。
                </div>
                <div v-else class="kw-hits-grid">
                  <div v-for="(kh, ki) in activeReport.keyword_hits_summary" :key="ki" class="kw-hit-row">
                    <el-tag size="small" type="info">{{ kh.group_name }}</el-tag>
                    <b>{{ kh.label }}</b>
                    <span class="kw-hit-items">
                      <template v-for="(mk, mki) in kh.matched_keywords" :key="mki">
                        <span class="kw-chip mono-num">
                          「{{ mk.keyword }}」{{ mk.count }} 次（首次 {{ mk.first_page ? `P${mk.first_page}` : '定位中' }}）
                        </span>
                      </template>
                    </span>
                  </div>
                </div>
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
                    <span class="fc-pair">{{ f.a_label }}{{ f.b_label ? ` ↔ ${f.b_label}` : '' }}</span>
                    <el-button
                      v-if="f.code === 'SAME_EMBEDDED_IMAGE'"
                      type="primary"
                      link
                      size="small"
                      class="fc-img-btn"
                      @click="openImageCompareDialog({ aLabel: f.a_label, bLabel: f.b_label })"
                    >
                      左右原图对照 →
                    </el-button>
                  </div>
                  <div class="fc-msg">{{ f.message }}</div>
                </div>
              </div>
            </el-tab-pane>

            <el-tab-pane label="连续雷同原句双栏联动对照" name="passages">
              <el-empty
                v-if="passageIndexList.length === 0"
                description="剔除公共条款后当前筛选范围未检出 ≥25 字连续一致自编长句"
                :image-size="56"
              />
              <div v-else class="passage-split-layout">
                <!-- 左栏：可点击定位的命中片段索引 -->
                <div class="passage-index-list">
                  <div class="pil-hd mono-num">命中一致长句索引（{{ passageIndexList.length }} 处）</div>
                  <button
                    v-for="item in passageIndexList"
                    :key="item.key"
                    type="button"
                    class="passage-idx-btn"
                    :class="{ 'is-active': activePassageItem?.key === item.key }"
                    @click="selectedPassageKey = item.key"
                  >
                    <div class="pib-top">
                      <span class="pib-pair">{{ item.pair.a_label }} ↔ {{ item.pair.b_label }}</span>
                      <span class="pib-len mono-num">{{ item.passage.norm_chars }} 字</span>
                    </div>
                    <div class="pib-meta mono-num">
                      <span v-if="hasMultipleGroups">[{{ item.pair.group_name || '默认组' }}] </span>
                      <span>
                        A:{{ formatPageOrOffset(item.passage.a_page ?? null, item.passage.a_offset) }} /
                        B:{{ formatPageOrOffset(item.passage.b_page ?? null, item.passage.b_offset) }}
                      </span>
                    </div>
                    <div class="pib-preview">{{ item.passage.a_quote.slice(0, 48) }}…</div>
                  </button>
                </div>

                <!-- 右栏：同步双栏前后文与标红对照阅读区 -->
                <div v-if="activePassageItem" class="passage-sync-viewer">
                  <div class="psv-hd">
                    <div>
                      <b>{{ activePassageItem.pair.a_label }} ↔ {{ activePassageItem.pair.b_label }}</b>
                      <span class="psv-sub mono-num">
                        一致长度 {{ activePassageItem.passage.norm_chars }} 字 ｜
                        净相似度 {{ activePassageItem.pair.net_similarity_pct.toFixed(2) }}%
                      </span>
                    </div>
                    <el-tag v-if="hasMultipleGroups" size="small" type="info">
                      {{ activePassageItem.pair.group_name || '默认组' }}
                    </el-tag>
                  </div>

                  <div class="pc-cols psv-cols">
                    <div class="pc-col">
                      <div class="pc-col-head">
                        <div class="pc-col-label">
                          {{ activePassageItem.pair.a_label }}
                          （{{ formatPageOrOffset(activePassageItem.passage.a_page ?? null, activePassageItem.passage.a_offset) }}）
                        </div>
                        <CopyActionBtn :text="activePassageItem.passage.a_quote" :label="`${activePassageItem.pair.a_label}原文`" />
                      </div>
                      <div class="pc-quote psv-quote">
                        <span v-if="activePassageItem.passage.a_context_before" class="ctx-muted">{{ activePassageItem.passage.a_context_before }}</span>
                        <mark class="passage-hl">{{ activePassageItem.passage.a_quote }}</mark>
                        <span v-if="activePassageItem.passage.a_context_after" class="ctx-muted">{{ activePassageItem.passage.a_context_after }}</span>
                      </div>
                    </div>
                    <div class="pc-col">
                      <div class="pc-col-head">
                        <div class="pc-col-label">
                          {{ activePassageItem.pair.b_label }}
                          （{{ formatPageOrOffset(activePassageItem.passage.b_page ?? null, activePassageItem.passage.b_offset) }}）
                        </div>
                        <CopyActionBtn :text="activePassageItem.passage.b_quote" :label="`${activePassageItem.pair.b_label}原文`" />
                      </div>
                      <div class="pc-quote psv-quote">
                        <span v-if="activePassageItem.passage.b_context_before" class="ctx-muted">{{ activePassageItem.passage.b_context_before }}</span>
                        <mark class="passage-hl">{{ activePassageItem.passage.b_quote }}</mark>
                        <span v-if="activePassageItem.passage.b_context_after" class="ctx-muted">{{ activePassageItem.passage.b_context_after }}</span>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </el-tab-pane>

            <el-tab-pane :label="`文档指纹与报价概览 (${activeReport.bidders.length})`" name="bidders">
              <el-table :data="activeReport.bidders" border size="small" style="width: 100%">
                <el-table-column prop="label" label="简称" width="130" />
                <el-table-column label="所属分组" width="105">
                  <template #default="{ row }">
                    <el-tag size="small" effect="plain">{{ row.group_name || '默认组' }}</el-tag>
                  </template>
                </el-table-column>
                <el-table-column prop="filename" label="文件名" min-width="190" />
                <el-table-column label="总字数 / 净字数" width="140">
                  <template #default="{ row }">
                    <span class="mono-num">{{ row.chars }} / {{ row.net_chars }}</span>
                  </template>
                </el-table-column>
                <el-table-column label="文档作者 / 修改人 / 模板" min-width="190">
                  <template #default="{ row }">
                    <span>{{
                      [row.metadata?.author, row.metadata?.last_modified_by, row.metadata?.template]
                        .filter(Boolean)
                        .join(' / ') || '—'
                    }}</span>
                  </template>
                </el-table-column>
                <el-table-column prop="media_count" label="内嵌图片" width="85" align="center" />
                <el-table-column label="投标总价 (元)" width="145">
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

    <!-- E51：左右重复图片同屏对照弹窗 -->
    <el-dialog
      v-model="imageDialogVisible"
      title="左右重复内嵌图片同屏对照"
      width="920px"
      top="6vh"
      destroy-on-close
    >
      <template v-if="activeImageEntry">
        <el-alert
          v-if="activeImageEntry.truncated"
          type="warning"
          :closable="false"
          show-icon
          style="margin-bottom: 12px"
          :title="`该组共命中 ${activeImageEntry.totalMatchedCount} 张碰撞图片，受单报告 60 组媒体落盘上限限制，仅展示前 60 组内嵌图片实体。`"
        />

        <div class="img-cmp-toolbar">
          <div class="ict-info">
            <span class="ict-pair">{{ activeImageEntry.aLabel }} ↔ {{ activeImageEntry.bLabel }}</span>
            <el-tag size="small" effect="plain" class="mono-num">
              SHA256: {{ activeImageEntry.image.sha256_prefix }}
            </el-tag>
            <el-tag size="small" type="info" class="mono-num">
              .{{ activeImageEntry.image.ext.toUpperCase() }}
              <template v-if="activeImageEntry.image.width && activeImageEntry.image.height">
                · {{ activeImageEntry.image.width }}×{{ activeImageEntry.image.height }}
              </template>
            </el-tag>
          </div>
          <div class="ict-nav">
            <el-button size="small" :disabled="currentImageIdx <= 0" @click="currentImageIdx -= 1">
              上一张
            </el-button>
            <span class="mono-num">{{ currentImageIdx + 1 }} / {{ matchedImageEntries.length }}</span>
            <el-button
              size="small"
              :disabled="currentImageIdx >= matchedImageEntries.length - 1"
              @click="currentImageIdx += 1"
            >
              下一张
            </el-button>
          </div>
        </div>

        <div class="img-cmp-grid">
          <div class="img-cmp-pane">
            <div class="icp-hd">
              <div>
                <b>{{ activeImageEntry.aLabel }}</b>
                <el-tag size="small" effect="plain" style="margin-left: 6px">{{ activeImageEntry.aGroup }}</el-tag>
              </div>
              <span class="mono-num">
                {{ formatPageOrOffset(activeImageEntry.image.a_page ?? null, activeImageEntry.image.a_offset ?? 0) }}
              </span>
            </div>
            <div class="icp-fn">{{ activeImageEntry.aFilename }}</div>
            <div class="icp-body">
              <template v-if="!activeImageEntry.image.previewable">
                <div class="non-preview-box">
                  <div class="np-ext">.{{ activeImageEntry.image.ext.toUpperCase() }}</div>
                  <p>该图属于矢量或非网页直显格式，不支持浏览器直接渲染预览。</p>
                  <el-button
                    v-if="activeImageEntry.image.image_key"
                    size="small"
                    type="primary"
                    plain
                    @click="handleDownloadMatchedMedia(activeImageEntry.image.image_key)"
                  >
                    下载原始图片查验
                  </el-button>
                </div>
              </template>
              <template v-else-if="activeImageEntry.image.image_key && blobUrlCache[activeImageEntry.image.image_key]">
                <img
                  :src="blobUrlCache[activeImageEntry.image.image_key]"
                  :alt="`${activeImageEntry.aLabel} 碰撞图`"
                  class="cmp-preview-img"
                />
              </template>
              <template v-else-if="activeImageEntry.image.image_key && blobLoadingKeys[activeImageEntry.image.image_key]">
                <div class="non-preview-box">正在安全加载加密鉴权原图…</div>
              </template>
              <template v-else>
                <div class="non-preview-box">未落盘或原图暂不可用（SHA256: {{ activeImageEntry.image.sha256_prefix }}）</div>
              </template>
            </div>
          </div>

          <div class="img-cmp-pane">
            <div class="icp-hd">
              <div>
                <b>{{ activeImageEntry.bLabel }}</b>
                <el-tag size="small" effect="plain" style="margin-left: 6px">{{ activeImageEntry.bGroup }}</el-tag>
              </div>
              <span class="mono-num">
                {{ formatPageOrOffset(activeImageEntry.image.b_page ?? null, activeImageEntry.image.b_offset ?? 0) }}
              </span>
            </div>
            <div class="icp-fn">{{ activeImageEntry.bFilename }}</div>
            <div class="icp-body">
              <template v-if="!activeImageEntry.image.previewable">
                <div class="non-preview-box">
                  <div class="np-ext">.{{ activeImageEntry.image.ext.toUpperCase() }}</div>
                  <p>该图属于矢量或非网页直显格式，不支持浏览器直接渲染预览。</p>
                  <el-button
                    v-if="activeImageEntry.image.image_key"
                    size="small"
                    type="primary"
                    plain
                    @click="handleDownloadMatchedMedia(activeImageEntry.image.image_key)"
                  >
                    下载原始图片查验
                  </el-button>
                </div>
              </template>
              <template v-else-if="activeImageEntry.image.image_key && blobUrlCache[activeImageEntry.image.image_key]">
                <img
                  :src="blobUrlCache[activeImageEntry.image.image_key]"
                  :alt="`${activeImageEntry.bLabel} 碰撞图`"
                  class="cmp-preview-img"
                />
              </template>
              <template v-else-if="activeImageEntry.image.image_key && blobLoadingKeys[activeImageEntry.image.image_key]">
                <div class="non-preview-box">正在安全加载加密鉴权原图…</div>
              </template>
              <template v-else>
                <div class="non-preview-box">未落盘或原图暂不可用（SHA256: {{ activeImageEntry.image.sha256_prefix }}）</div>
              </template>
            </div>
          </div>
        </div>
      </template>
    </el-dialog>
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

.kw-input-wrap {
  margin-top: 4px;
}

.kw-input-lbl {
  font-size: 12px;
  color: var(--txt-sec);
  margin-bottom: 4px;
}

.upload-btns-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.group-mode-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin: 6px 0 10px 0;
}

.group-target-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.gt-lbl {
  font-size: 12px;
  color: var(--txt-sec);
}

.group-pills-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 8px;
}

.group-warn-inline {
  font-size: 12px;
  color: #b45309;
  background: #fffbeb;
  border: 1px solid #fde68a;
  border-radius: 6px;
  padding: 6px 10px;
  margin-bottom: 8px;
}

.sim-summary-cards {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}

@media (max-width: 1120px) {
  .sim-summary-cards {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.sum-jump-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid #e2e8f0;
  background: #f8fafc;
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.sum-jump-card:hover {
  border-color: var(--brand, #2563eb);
  background: #eff6ff;
}

.sum-jump-card.is-alert {
  border-color: #fecaca;
  background: #fef2f2;
}

.sjc-lbl {
  font-size: 12px;
  color: var(--txt-sec);
}

.sjc-val {
  font-size: 18px;
  font-weight: 800;
  color: var(--txt-strong);
}

.sjc-act {
  font-size: 11px;
  color: var(--brand, #2563eb);
}

.skipped-groups-banner {
  margin-bottom: 12px;
}

.sec-sub-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.th-group-sub {
  font-size: 11px;
  font-weight: 500;
  color: var(--txt-sec);
}

.cross-group-cell {
  background: #f1f5f9;
  color: #94a3b8;
  cursor: default !important;
}

.cross-grp-txt {
  font-size: 11px;
}

.cell-img-badge {
  margin-top: 2px;
  font-size: 11px;
  font-weight: 700;
  color: #b91c1c;
}

.kw-summary-box {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 12px;
}

.kw-sum-hd {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 8px;
  font-size: 12.5px;
  margin-bottom: 6px;
}

.kw-tags,
.kw-none-tip {
  font-size: 12px;
  color: var(--txt-sec);
}

.kw-hits-grid {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.kw-hit-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}

.kw-hit-items {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.kw-chip {
  background: #fff7ed;
  border: 1px solid #fed7aa;
  color: #9a3412;
  padding: 1px 6px;
  border-radius: 4px;
}

.fc-img-btn {
  margin-left: auto;
}

.passage-split-layout {
  display: grid;
  grid-template-columns: 310px 1fr;
  gap: 12px;
  align-items: start;
}

@media (max-width: 980px) {
  .passage-split-layout {
    grid-template-columns: 1fr;
  }
}

.passage-index-list {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #f8fafc;
  max-height: 520px;
  overflow-y: auto;
}

.pil-hd {
  padding: 8px 10px;
  font-size: 12px;
  font-weight: 700;
  border-bottom: 1px solid #e2e8f0;
  color: var(--txt-strong);
}

.passage-idx-btn {
  width: 100%;
  text-align: left;
  border: none;
  border-bottom: 1px solid #e2e8f0;
  background: transparent;
  padding: 9px 10px;
  cursor: pointer;
}

.passage-idx-btn:hover {
  background: #f1f5f9;
}

.passage-idx-btn.is-active {
  background: #eff6ff;
  border-left: 3px solid var(--brand, #2563eb);
}

.pib-top {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  font-weight: 700;
  color: var(--txt-strong);
  margin-bottom: 3px;
}

.pib-len {
  color: #b91c1c;
}

.pib-meta {
  font-size: 11px;
  color: var(--txt-sec);
  margin-bottom: 3px;
}

.pib-preview {
  font-size: 12px;
  color: #475569;
  line-height: 1.4;
}

.passage-sync-viewer {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 12px;
  background: #fff;
}

.psv-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
  padding-bottom: 8px;
  border-bottom: 1px solid #f1f5f9;
}

.psv-sub {
  margin-left: 10px;
  font-size: 12px;
  color: var(--txt-sec);
}

.psv-quote {
  line-height: 1.75;
}

.ctx-muted {
  color: #64748b;
}

.passage-hl {
  background: #fee2e2;
  color: #991b1b;
  padding: 1px 3px;
  border-radius: 3px;
  font-weight: 600;
}

.img-cmp-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 12px;
}

.ict-info,
.ict-nav {
  display: flex;
  align-items: center;
  gap: 8px;
}

.ict-pair {
  font-weight: 700;
  color: var(--txt-strong);
}

.img-cmp-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

@media (max-width: 768px) {
  .img-cmp-grid {
    grid-template-columns: 1fr;
  }
}

.img-cmp-pane {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 12px;
  background: #f8fafc;
}

.icp-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 13px;
  margin-bottom: 4px;
}

.icp-fn {
  font-size: 12px;
  color: var(--txt-sec);
  margin-bottom: 10px;
  word-break: break-all;
}

.icp-body {
  min-height: 260px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #fff;
  border: 1px dashed #cbd5e1;
  border-radius: 6px;
  padding: 10px;
}

.cmp-preview-img {
  max-width: 100%;
  max-height: 360px;
  object-fit: contain;
  border-radius: 4px;
}

.non-preview-box {
  text-align: center;
  color: #475569;
  font-size: 12.5px;
  padding: 16px;
}

.np-ext {
  font-size: 18px;
  font-weight: 800;
  color: #0f172a;
  margin-bottom: 6px;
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
