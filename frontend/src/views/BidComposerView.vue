<script setup lang="ts">
import { computed, nextTick, onActivated, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import { ElMessageBox } from 'element-plus/es/components/message-box/index'
import { checksApi, composerApi, reportsApi, validateUploadFile } from '@/api'
import { useNotificationStore } from '@/stores/notifications'
import CopyActionBtn from '@/components/CopyActionBtn.vue'
import BidReformatPanel from '@/components/BidReformatPanel.vue'
import type {
  BidFindingOut,
  BidTaskOut,
  BizLineIndicatorOverviewOut,
  BizLineType,
  ChapterMediaCandidate,
  CleanBidExportOut,
  ComposeBidRole,
  ComposeBlueprintData,
  ComposeBlueprintSection,
  ComposeDensityPreset,
  ComposeDraftDetailOut,
  ComposeDraftSummaryOut,
  ComposeManualItem,
  ComposeModeType,
  ComposeScopeType,
  ComposeTableDensity,
  ComposerSkillOut,
  ComposerTemplateMode,
  ComposerTemplateOut,
  DraftMediaSelectionItem,
  SkillImportPreviewOut,
  SkillLayoutSpec,
} from '@/api/types'

defineOptions({ name: 'BidComposerView' })

const route = useRoute()
const notificationStore = useNotificationStore()
const mainTab = ref<'compose' | 'clean' | 'format'>('compose')
const setupCollapsed = ref(false)
const draftFocusPulse = ref(false)
let draftFocusTimer: number | null = null
let lastHandledComposerSeq = 0

function scrollComposerDetailFocus(): void {
  if (draftFocusTimer !== null) {
    window.clearTimeout(draftFocusTimer)
    draftFocusTimer = null
  }
  draftFocusPulse.value = false
  void nextTick(() => {
    document.getElementById('bg-composer-detail')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    draftFocusPulse.value = true
    draftFocusTimer = window.setTimeout(() => {
      draftFocusPulse.value = false
      draftFocusTimer = null
    }, 1700)
  })
}

// ── Skills 状态与 GitHub/Gitee/本地导入弹窗 ───────────────────────────────
const skillList = ref<ComposerSkillOut[]>([])
const selectedSkillId = ref<number | undefined>(undefined)
const skillModalVisible = ref(false)
const skillModalTab = ref<'list' | 'edit' | 'import'>('list')
const editingSkillId = ref<number | null>(null)
const savingSkill = ref(false)
const samplingSkillStyle = ref(false)
const skillSampleInputRef = ref<HTMLInputElement | null>(null)
const skillSampleHint = ref('')

const skillForm = reactive<{
  name: string
  description: string
  biz_line: BizLineType
  writing_instructions: string
  is_default: boolean
  layout_spec: SkillLayoutSpec
}>({
  name: '',
  description: '',
  biz_line: 'general',
  writing_instructions: '',
  is_default: false,
  layout_spec: {
    cover_style: 'gov_clean',
    font_zh: '仿宋',
    heading_font_zh: '黑体',
    font_size_pt: 11.5,
    line_spacing: 1.35,
    accent_color_hex: '0F172A',
    table_header_bg: 'F1F5F9',
    include_toc: true,
    append_checklist_at_end: false,
    target_section_words: 500,
    tone: 'formal_gov',
  },
})

const gitUrlInput = ref('')
const allowGiteeFallback = ref(true)
const previewingUrl = ref(false)
const importingUrl = ref(false)
const urlPreview = ref<SkillImportPreviewOut | null>(null)
const urlImportError = ref('')

// ── Tab 1: 正向智能编制初稿状态 ───────────────────────────────────────────
const tenderSourceType = ref<'upload' | 'task'>('upload')
const tenderFile = ref<File | null>(null)
const selectedSourceTaskId = ref<number | undefined>(undefined)
const composeTitle = ref('')
const packageNo = ref<number | undefined>(undefined)
const composeMode = ref<ComposeModeType>('skeleton_v1')
const composeScope = ref<ComposeScopeType>('full')
const targetSectionTopic = ref('')
const targetSectionGuidance = ref('')
const densityPreset = ref<ComposeDensityPreset>('standard')
const tableDensity = ref<ComposeTableDensity>('rich')
const bidRole = ref<ComposeBidRole>('backup')
const showScoringFocusPanel = ref(false)
const QUICK_SECTION_TOPICS = [
  '技术方案',
  '实施方案',
  '售后服务方案',
  '培训方案',
  '应急响应与保障方案',
  '项目团队与管理体系',
] as const
const useAi = ref(true)
const useIndicatorLibrary = ref(false)
const blindBidMode = ref(false)
const BLIND_RULE_OPTIONS = [
  { key: 'hide_bidder_name', label: '投标人或单位名称' },
  { key: 'hide_logo_media', label: 'Logo、商标、公章图片' },
  { key: 'hide_person_name', label: '人员真实姓名与签字' },
  { key: 'hide_contact_info', label: '联系方式、电话、邮箱' },
  { key: 'hide_external_project', label: '非本项目名称与编号' },
  { key: 'hide_past_cases', label: '历史项目或业绩案例' },
] as const
const blindRules = ref<string[]>(BLIND_RULE_OPTIONS.map((o) => o.key))
const blindCustomWords = ref<string[]>([])
const blindCustomInput = ref('')
const indicatorOverview = ref<BizLineIndicatorOverviewOut | null>(null)
const loadingIndicators = ref(false)
const showIndicatorPreview = ref(false)
const templateList = ref<ComposerTemplateOut[]>([])
const selectedTemplateId = ref<string>('')
const loadingTemplates = ref(false)
const uploadingTemplate = ref(false)
const updatingTemplateMode = ref(false)
const downloadingSampleTpl = ref(false)
const showTemplateAdvancedHelp = ref(false)
const templateInputRef = ref<HTMLInputElement | null>(null)
const knowledgeFiles = ref<File[]>([])
const generating = ref(false)
const cancellingDraft = ref(false)

const loadingDrafts = ref(false)
const draftList = ref<ComposeDraftSummaryOut[]>([])
const activeDraft = ref<ComposeDraftDetailOut | null>(null)
const showManualDrawer = ref(false)
const expandedSections = ref<string[]>([
  'sec_section_anchor',
  'sec_cover',
  'sec_qual',
  'sec_price',
  'sec_deviation',
  'sec_scoring',
])
const highlightedSectionId = ref<string>('')

let draftPollTimer: number | null = null

// ── Tab 2: 采纳整改导定稿状态 ─────────────────────────────────────────────
const loadingTasks = ref(false)
const taskList = ref<BidTaskOut[]>([])
const cleanTaskId = ref<number | undefined>(undefined)
const loadingAccepted = ref(false)
const acceptedFindings = ref<BidFindingOut[]>([])
const replacementDrafts = reactive<Record<number, string>>({})
const exportingClean = ref(false)
const cleanResult = ref<CleanBidExportOut | null>(null)

const selectedSkill = computed<ComposerSkillOut | null>(() => {
  if (!selectedSkillId.value) return null
  return skillList.value.find((s) => s.id === selectedSkillId.value) || null
})

function getTemplateMode(tpl: ComposerTemplateOut | null | undefined): ComposerTemplateMode {
  return tpl?.template_mode === 'style_only' ? 'style_only' : 'cover_and_style'
}

const selectedTemplate = computed<ComposerTemplateOut | null>(() => {
  if (!selectedTemplateId.value) return null
  return templateList.value.find((t) => t.template_id === selectedTemplateId.value) || null
})

const isCoverTemplateSelected = computed<boolean>(() =>
  Boolean(selectedTemplate.value && getTemplateMode(selectedTemplate.value) !== 'style_only'),
)

function isTemplateOptionDisabled(tpl: ComposerTemplateOut): boolean {
  return (blindBidMode.value || composeScope.value === 'section') && getTemplateMode(tpl) !== 'style_only'
}

const templateScopeHint = computed<string>(() => {
  if (blindBidMode.value) {
    return '暗标模式下仅可选「仅提取格式」母版，且暗标素颜规范（无封面/页眉/彩色/底纹）具有最高优先级；「保留封面/页眉」模式已锁定。'
  }
  if (composeScope.value === 'section') {
    return '单章节专项补写仅支持「仅提取格式」母版以复用字号与行距，「保留封面/页眉」全书模式已锁定。'
  }
  return ''
})

async function loadTemplates(): Promise<void> {
  loadingTemplates.value = true
  try {
    const res = await composerApi.listTemplates()
    templateList.value = res.items || []
    if (
      selectedTemplateId.value &&
      !templateList.value.some((t) => t.template_id === selectedTemplateId.value)
    ) {
      selectedTemplateId.value = ''
    }
  } finally {
    loadingTemplates.value = false
  }
}

async function handleUploadTemplateFile(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = ''
  if (!f) return
  if (!f.name.toLowerCase().endsWith('.docx')) {
    ElMessage.warning('企业投标母版仅支持 .docx 格式 Word 文件')
    return
  }
  uploadingTemplate.value = true
  try {
    const created = await composerApi.uploadTemplate(f)
    await loadTemplates()
    if (!isTemplateOptionDisabled(created)) {
      selectedTemplateId.value = created.template_id
    }
    if (getTemplateMode(created) === 'style_only' && (created.body_samples || 0) >= 10) {
      ElMessage.success(
        `已上传「${created.name}」：检测到 ${created.body_samples} 段历史正文，已自动设为「仅提取格式」防串稿`,
      )
    } else {
      ElMessage.success(`已上传企业母版「${created.name}」并自动提取版式`)
    }
  } finally {
    uploadingTemplate.value = false
  }
}

async function handleSwitchTemplateMode(
  tpl: ComposerTemplateOut,
  nextMode: ComposerTemplateMode,
): Promise<void> {
  if (updatingTemplateMode.value || getTemplateMode(tpl) === nextMode) return
  if (nextMode === 'cover_and_style') {
    if (blindBidMode.value) {
      ElMessage.warning('暗标模式不支持「保留封面/页眉」，请先切回通用明标模式')
      return
    }
    if (composeScope.value === 'section') {
      ElMessage.warning('单章节专项补写不支持「保留封面/页眉」，请先切回完整投标文件')
      return
    }
    if ((tpl.body_samples || 0) >= 10) {
      try {
        await ElMessageBox.confirm(
          `检测到该文档含 ${tpl.body_samples} 段历史正文。切换为「保留封面/页眉 + 提取格式」后，原文档内未清理的旧正文可能会随母版混入新标书。确认仍要切换吗？`,
          '确认切换母版模式（防串稿提示）',
          {
            type: 'warning',
            confirmButtonText: '确认切换',
            cancelButtonText: '保持仅提取格式',
          },
        )
      } catch {
        return
      }
    }
  }
  updatingTemplateMode.value = true
  try {
    const updated = await composerApi.updateTemplate(tpl.template_id, { template_mode: nextMode })
    const idx = templateList.value.findIndex((t) => t.template_id === tpl.template_id)
    if (idx >= 0) {
      templateList.value.splice(idx, 1, updated)
    }
    ElMessage.success(
      nextMode === 'style_only'
        ? '已切换为「仅提取格式」（全新空白文档渲染，零旧正文残留）'
        : '已切换为「保留封面/页眉 + 提取格式」',
    )
  } finally {
    updatingTemplateMode.value = false
  }
}

async function handleDownloadSampleTemplate(): Promise<void> {
  if (downloadingSampleTpl.value) return
  downloadingSampleTpl.value = true
  try {
    await composerApi.downloadSampleTemplate()
    ElMessage.success('已下载标准空白企业母版样例 (.docx)')
  } finally {
    downloadingSampleTpl.value = false
  }
}

async function handleDeleteTemplate(tpl: ComposerTemplateOut): Promise<void> {
  try {
    await ElMessageBox.confirm(`确认删除企业 Word 母版「${tpl.name}」吗？`, '删除企业母版', {
      type: 'warning',
      confirmButtonText: '确认删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  await composerApi.deleteTemplate(tpl.template_id)
  if (selectedTemplateId.value === tpl.template_id) {
    selectedTemplateId.value = ''
  }
  ElMessage.success('企业 Word 母版已删除')
  await loadTemplates()
}

function bizLineLabel(line?: string | null): string {
  if (line === 'security') return '网络安全与数据安全'
  if (line === 'maas') return '并行科技 MaaS 平台'
  return '通用政采'
}

function bizLineTagType(line?: string | null): 'info' | 'danger' | 'primary' {
  if (line === 'security') return 'danger'
  if (line === 'maas') return 'primary'
  return 'info'
}

function fillModeLabel(mode?: string | null): string {
  if (mode === 'deterministic') return '确定性填充'
  if (mode === 'cert_ledger') return '台账自动对账'
  if (mode === 'ai_skill_draft') return 'AI 动态撰稿'
  if (mode === 'outline_stub') return '大纲骨架'
  if (mode === 'knowledge_draft' || mode === 'rag_draft') return '方案库辅助'
  return mode || '标准填充'
}

function fillModeClass(mode?: string | null): string {
  if (mode === 'ai_skill_draft') return 'is-ok'
  if (mode === 'cert_ledger') return 'is-brand'
  return ''
}

async function loadIndicatorOverview(bizLine: BizLineType = 'general'): Promise<void> {
  loadingIndicators.value = true
  try {
    indicatorOverview.value = await composerApi.listIndicators(bizLine)
  } finally {
    loadingIndicators.value = false
  }
}

const activeBlueprint = computed<ComposeBlueprintData | null>(() => {
  if (!activeDraft.value || !activeDraft.value.blueprint) return null
  const bp = activeDraft.value.blueprint as ComposeBlueprintData
  if (!bp || !Array.isArray(bp.sections)) return null
  return bp
})

const draftHideMedia = computed<boolean>(() => {
  const bp = activeBlueprint.value
  if (!bp?.blind_bid_mode) return false
  const rules = bp.blind_rules || []
  return rules.length === 0 || rules.includes('hide_logo_media')
})

const chapterMediaThumbs = ref<Record<string, string>>({})
const loadingChapterMediaKeys = new Set<string>()
const mediaSelectionsDirty = ref(false)
const savingMediaSelections = ref(false)

function mediaThumbKey(mc: Pick<ChapterMediaCandidate, 'line' | 'indicator_id' | 'asset_id'>): string {
  return `${mc.line}::${mc.indicator_id}::${mc.asset_id}`
}

function blockMediaCandidates(blk: Record<string, unknown>): ChapterMediaCandidate[] {
  const raw = blk.media_candidates
  if (!Array.isArray(raw)) return []
  return raw.filter((item): item is ChapterMediaCandidate => Boolean(item && typeof item === 'object'))
}

const hasAnyMediaCandidates = computed<boolean>(() => {
  const secs = activeBlueprint.value?.sections || []
  return secs.some((sec) =>
    (sec.content_blocks || []).some((blk) => blockMediaCandidates(blk).length > 0),
  )
})

function toggleMediaCandidateSelection(mc: ChapterMediaCandidate, checked: boolean): void {
  mc.selected = checked
  mediaSelectionsDirty.value = true
}

async function preloadBlueprintMediaThumbs(bp: ComposeBlueprintData | null): Promise<void> {
  if (!bp || !Array.isArray(bp.sections)) return
  const queue: ChapterMediaCandidate[] = []
  for (const sec of bp.sections) {
    for (const blk of sec.content_blocks || []) {
      for (const mc of blockMediaCandidates(blk)) {
        const key = mediaThumbKey(mc)
        if (!chapterMediaThumbs.value[key] && !loadingChapterMediaKeys.has(key)) {
          queue.push(mc)
        }
      }
    }
  }
  await Promise.all(
    queue.slice(0, 32).map(async (mc) => {
      const key = mediaThumbKey(mc)
      loadingChapterMediaKeys.add(key)
      try {
        const url = await composerApi.fetchIndicatorMediaObjectUrl(
          mc.line,
          mc.indicator_id,
          mc.asset_id,
        )
        chapterMediaThumbs.value = { ...chapterMediaThumbs.value, [key]: url }
      } catch {
        // 租户无该图或已清理时回退纯文字占位展示
      } finally {
        loadingChapterMediaKeys.delete(key)
      }
    }),
  )
}

watch(
  activeBlueprint,
  (bp) => {
    mediaSelectionsDirty.value = false
    void preloadBlueprintMediaThumbs(bp)
  },
  { immediate: true },
)

async function handleSaveDraftMediaSelections(): Promise<void> {
  if (!activeDraft.value || !activeBlueprint.value || savingMediaSelections.value) return
  const selections: DraftMediaSelectionItem[] = []
  for (const sec of activeBlueprint.value.sections || []) {
    for (const blk of sec.content_blocks || []) {
      const bid = String(blk.chapter_id || blk.topic_id || blk.bookmark_name || '')
      for (const mc of blockMediaCandidates(blk)) {
        selections.push({
          section_id: sec.section_id,
          block_id: bid || null,
          indicator_id: mc.indicator_id,
          asset_id: mc.asset_id,
          selected: Boolean(mc.selected),
        })
      }
    }
  }
  savingMediaSelections.value = true
  try {
    const updated = await composerApi.updateDraftMediaSelections(activeDraft.value.id, { selections })
    activeDraft.value = updated
    mediaSelectionsDirty.value = false
    ElMessage.success('已保存配图选型确认，下载 .docx 将按最新勾选实时嵌图并写入 PAGEREF 域')
  } finally {
    savingMediaSelections.value = false
  }
}

const manualGroupStats = computed(() => {
  const items: ComposeManualItem[] = activeBlueprint.value?.manual_checklist || []
  let qual = 0
  let price = 0
  let deviation = 0
  let scoring = 0
  let cover = 0
  for (const m of items) {
    if (m.section_id === 'sec_qual') qual += 1
    else if (m.section_id === 'sec_price') price += 1
    else if (m.section_id === 'sec_deviation') deviation += 1
    else if (m.section_id === 'sec_scoring') scoring += 1
    else cover += 1
  }
  return { total: items.length, cover, qual, price, deviation, scoring }
})

const cleanSelectedTask = computed<BidTaskOut | null>(() => {
  if (cleanTaskId.value === undefined) return null
  return taskList.value.find((t) => t.id === cleanTaskId.value) || null
})

const cleanIsPdfTask = computed<boolean>(() => {
  const fn = (cleanSelectedTask.value?.bid_filename || '').toLowerCase()
  return fn.endsWith('.pdf')
})

function isRunningStatus(st?: string | null): boolean {
  return st === 'queued' || st === 'running'
}

function stopDraftPoll(): void {
  if (draftPollTimer !== null) {
    window.clearTimeout(draftPollTimer)
    draftPollTimer = null
  }
}

function scheduleDraftPoll(draftId: number): void {
  stopDraftPoll()
  draftPollTimer = window.setTimeout(async () => {
    try {
      const detail = await composerApi.getDraft(draftId)
      if (activeDraft.value?.id === draftId || !activeDraft.value) {
        activeDraft.value = detail
      }
      const listRes = await composerApi.listDrafts()
      draftList.value = listRes.items || []
      if (isRunningStatus(detail.status)) {
        scheduleDraftPoll(draftId)
      } else if (detail.status === 'completed') {
        notificationStore.notifyTaskTerminal({
          kind: 'composer',
          targetId: detail.id,
          title: detail.title,
          summary: '投标文件初稿已生成，可前往预览并下载 .docx',
          tone: 'success',
          routePath: '/composer',
          routeQuery: { draft_id: String(detail.id) },
          dedupSuffix: `completed:${detail.created_at || ''}`,
        })
      } else if (detail.status === 'failed') {
        notificationStore.notifyTaskTerminal({
          kind: 'composer',
          targetId: detail.id,
          title: detail.title,
          summary: detail.error_msg || '标书初稿生成失败',
          tone: 'error',
          routePath: '/composer',
          routeQuery: { draft_id: String(detail.id) },
          dedupSuffix: `failed:${detail.created_at || ''}`,
        })
      }
    } catch {
      stopDraftPoll()
    }
  }, 1500)
}

async function loadSkills(): Promise<void> {
  const res = await composerApi.listSkills()
  skillList.value = res.items || []
  if (
    !selectedSkillId.value ||
    !skillList.value.some((s) => s.id === selectedSkillId.value)
  ) {
    const def = skillList.value.find((s) => s.is_default) || skillList.value[0]
    selectedSkillId.value = def?.id
  }
}

function openSkillModal(tab: 'list' | 'edit' | 'import' = 'list'): void {
  skillModalTab.value = tab
  if (tab === 'edit' && editingSkillId.value === null) {
    resetSkillForm()
  }
  skillModalVisible.value = true
}

function resetSkillForm(): void {
  editingSkillId.value = null
  skillSampleHint.value = ''
  skillForm.name = ''
  skillForm.description = ''
  skillForm.biz_line = 'general'
  skillForm.writing_instructions = ''
  skillForm.is_default = false
  skillForm.layout_spec = {
    cover_style: 'gov_clean',
    font_zh: '仿宋',
    heading_font_zh: '黑体',
    font_size_pt: 11.5,
    line_spacing: 1.35,
    accent_color_hex: '0F172A',
    table_header_bg: 'F1F5F9',
    include_toc: true,
    append_checklist_at_end: false,
    target_section_words: 500,
    tone: 'formal_gov',
  }
}

async function handleSampleSkillStyle(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = ''
  if (!f) return
  if (!f.name.toLowerCase().endsWith('.docx')) {
    ElMessage.warning('样稿样式吸取仅支持 Word .docx 文件')
    return
  }
  samplingSkillStyle.value = true
  try {
    const res = await composerApi.sampleFormatStyle({ sampleFile: f, basePreset: 'gov_standard' })
    const patch = res.skill_patch
    skillForm.layout_spec.font_zh = patch.font_zh
    skillForm.layout_spec.heading_font_zh = patch.heading_font_zh
    skillForm.layout_spec.font_size_pt = patch.font_size_pt
    skillForm.layout_spec.line_spacing = patch.line_spacing
    skillForm.layout_spec.include_toc = Boolean(patch.include_toc)
    skillSampleHint.value =
      `已吸取「${res.source_filename}」：正文 ${patch.font_zh} ${patch.font_size_pt}pt / 行距 ${patch.line_spacing} / 标题 ${patch.heading_font_zh} / 目录 ${patch.include_toc ? '含' : '无'}`
    ElMessage.success('已从样稿吸取样式并预填，请核对后保存 Skill')
  } finally {
    samplingSkillStyle.value = false
  }
}

function startEditSkill(sk: ComposerSkillOut): void {
  editingSkillId.value = sk.id
  skillSampleHint.value = ''
  skillForm.name = sk.name
  skillForm.description = sk.description
  skillForm.biz_line = (sk.biz_line || 'general') as BizLineType
  skillForm.writing_instructions = sk.writing_instructions
  skillForm.is_default = sk.is_default
  skillForm.layout_spec = { ...sk.layout_spec }
  skillModalTab.value = 'edit'
}

async function handleSaveSkill(): Promise<void> {
  if (!skillForm.name.trim() || !skillForm.writing_instructions.trim()) {
    ElMessage.warning('请填写 Skill 名称和写作约束指令')
    return
  }
  savingSkill.value = true
  try {
    const payload = {
      name: skillForm.name.trim(),
      description: skillForm.description.trim(),
      biz_line: skillForm.biz_line,
      writing_instructions: skillForm.writing_instructions.trim(),
      layout_spec: { ...skillForm.layout_spec },
      is_default: skillForm.is_default,
    }
    const saved = editingSkillId.value
      ? await composerApi.updateSkill(editingSkillId.value, payload)
      : await composerApi.createSkill(payload)
    ElMessage.success(`Skill「${saved.name}」已保存`)
    await loadSkills()
    selectedSkillId.value = saved.id
    resetSkillForm()
    skillModalTab.value = 'list'
  } finally {
    savingSkill.value = false
  }
}

async function handleDeleteSkill(sk: ComposerSkillOut): Promise<void> {
  try {
    await ElMessageBox.confirm(`确认删除写作 Skill「${sk.name}」吗？`, '删除 Skill', {
      type: 'warning',
      confirmButtonText: '确认删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  await composerApi.deleteSkill(sk.id)
  ElMessage.success('已删除 Skill')
  await loadSkills()
}

async function handlePreviewSkillUrl(): Promise<void> {
  if (!gitUrlInput.value.trim() || previewingUrl.value) return
  previewingUrl.value = true
  urlImportError.value = ''
  urlPreview.value = null
  try {
    urlPreview.value = await composerApi.previewSkillUrl(
      gitUrlInput.value.trim(),
      allowGiteeFallback.value,
    )
    if (urlPreview.value.used_fallback) {
      ElMessage.info('GitHub 未直接命中，已自动降级从 Gitee 拉取预览')
    }
  } catch (err: unknown) {
    const msg =
      (err as { response?: { data?: { detail?: { message?: string } } } })?.response?.data?.detail
        ?.message || '外部托管拉取失败，请改用本地 .md/.json 文件导入或手动新建'
    urlImportError.value = msg
  } finally {
    previewingUrl.value = false
  }
}

async function handleConfirmImportUrl(): Promise<void> {
  if (!gitUrlInput.value.trim() || importingUrl.value) return
  importingUrl.value = true
  try {
    const created = await composerApi.importSkillUrl(
      gitUrlInput.value.trim(),
      allowGiteeFallback.value,
    )
    ElMessage.success(`已导入 Skill：${created.name}`)
    gitUrlInput.value = ''
    urlPreview.value = null
    urlImportError.value = ''
    await loadSkills()
    selectedSkillId.value = created.id
    skillModalTab.value = 'list'
  } finally {
    importingUrl.value = false
  }
}

async function handleLocalSkillFileChange(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = ''
  if (!f) return
  const created = await composerApi.importSkillFile(f)
  ElMessage.success(`已从本地文件导入 Skill：${created.name}`)
  await loadSkills()
  selectedSkillId.value = created.id
  skillModalTab.value = 'list'
}

function handleTenderFileChange(ev: Event): void {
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

function handleKnowledgeFilesChange(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  for (const f of files) {
    const chk = validateUploadFile(f)
    if (!chk.valid) {
      ElMessage.warning(chk.message)
      continue
    }
    if (knowledgeFiles.value.some((k) => k.name === f.name && k.size === f.size)) continue
    knowledgeFiles.value.push(f)
  }
}

function removeKnowledgeFile(idx: number): void {
  knowledgeFiles.value.splice(idx, 1)
}

async function loadDrafts(): Promise<void> {
  loadingDrafts.value = true
  try {
    const res = await composerApi.listDrafts()
    draftList.value = res.items || []
    const runningItem = draftList.value.find((d) => isRunningStatus(d.status))
    if (!activeDraft.value && draftList.value.length > 0) {
      await openDraftDetail(draftList.value[0].id)
    } else if (runningItem) {
      scheduleDraftPoll(runningItem.id)
    }
  } finally {
    loadingDrafts.value = false
  }
}

async function openDraftDetail(draftId: number): Promise<void> {
  const d = await composerApi.getDraft(draftId)
  activeDraft.value = d
  highlightedSectionId.value = ''
  if (isRunningStatus(d.status)) {
    scheduleDraftPoll(d.id)
  }
}

async function handleGenerateDraft(): Promise<void> {
  if (generating.value) return
  if (tenderSourceType.value === 'upload' && !tenderFile.value) {
    ElMessage.warning('请先选择上传一份招标文件（.docx / .pdf / .txt）')
    return
  }
  if (tenderSourceType.value === 'task' && !selectedSourceTaskId.value) {
    ElMessage.warning('请先选择一个已有体检任务作为招标依据')
    return
  }
  if (composeScope.value === 'section' && !targetSectionTopic.value.trim()) {
    ElMessage.warning('单章节专项补写模式下，请填写或点击快捷标签选择目标章节名称（如：培训方案）')
    return
  }
  generating.value = true
  try {
    const useRefFiles =
      composeMode.value === 'knowledge_draft_v2' || composeScope.value === 'section'
    const detail = await composerApi.generate({
      tenderFile: tenderSourceType.value === 'upload' ? tenderFile.value : null,
      taskId: tenderSourceType.value === 'task' ? selectedSourceTaskId.value : null,
      knowledgeFiles: useRefFiles ? knowledgeFiles.value : [],
      composeMode: composeMode.value,
      composeScope: composeScope.value,
      targetSectionTopic:
        composeScope.value === 'section' ? targetSectionTopic.value.trim() : undefined,
      targetSectionGuidance:
        composeScope.value === 'section' ? targetSectionGuidance.value.trim() : undefined,
      densityPreset: densityPreset.value,
      tableDensity: tableDensity.value,
      bidRole: bidRole.value,
      title: composeTitle.value.trim() || undefined,
      packageNo: packageNo.value || undefined,
      skillId: selectedSkillId.value,
      templateId:
        selectedTemplate.value && !isTemplateOptionDisabled(selectedTemplate.value)
          ? selectedTemplate.value.template_id
          : null,
      useAi: useAi.value,
      useIndicatorLibrary: useIndicatorLibrary.value,
      blindBidMode: blindBidMode.value,
      blindRules: blindBidMode.value ? blindRules.value : undefined,
      blindCustomWords: blindBidMode.value ? blindCustomWords.value : undefined,
      asyncRun: true,
    })
    activeDraft.value = detail
    const listRes = await composerApi.listDrafts()
    draftList.value = listRes.items || []
    if (isRunningStatus(detail.status)) {
      ElMessage.info('标书编制任务已在后台启动，切页不中断，完成后顶部将自动通知')
      notificationStore.registerTrackedJob({
        kind: 'composer',
        targetId: detail.id,
        title: detail.title,
        status: detail.status,
        progress: detail.progress,
        stageDetail: detail.stage_detail || '标书编制中…',
        routePath: '/composer',
        routeQuery: { draft_id: String(detail.id) },
      })
      scheduleDraftPoll(detail.id)
    } else {
      notificationStore.notifyTaskTerminal({
        kind: 'composer',
        targetId: detail.id,
        title: detail.title,
        summary: '投标文件初稿已生成，可前往预览并下载 .docx',
        tone: 'success',
        routePath: '/composer',
        routeQuery: { draft_id: String(detail.id) },
        dedupSuffix: `completed:${detail.created_at || ''}`,
      })
    }
  } finally {
    generating.value = false
  }
}

async function handleCancelDraft(): Promise<void> {
  if (!activeDraft.value || cancellingDraft.value) return
  cancellingDraft.value = true
  try {
    await composerApi.cancelDraft(activeDraft.value.id)
    notificationStore.untrackJob('composer', activeDraft.value.id)
    stopDraftPoll()
    await openDraftDetail(activeDraft.value.id)
    const listRes = await composerApi.listDrafts()
    draftList.value = listRes.items || []
    ElMessage.warning('已中断标书编制任务')
  } finally {
    cancellingDraft.value = false
  }
}

async function handleDownloadDraft(item: { id: number; title: string }): Promise<void> {
  await composerApi.downloadDraft(item.id, `${item.title}_投标文件初稿.docx`)
  ElMessage.success('已下载《投标文件初稿.docx》')
}

async function handleDeleteDraft(item: ComposeDraftSummaryOut): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `确认删除草稿「${item.title}」及服务器生成的初稿文档吗？`,
      '确认删除编制草稿',
      { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  await composerApi.deleteDraft(item.id)
  if (activeDraft.value?.id === item.id) {
    activeDraft.value = null
  }
  ElMessage.success('草稿已删除并清理磁盘文件')
  await loadDrafts()
}

function jumpToSection(sectionId: string): void {
  if (!expandedSections.value.includes(sectionId)) {
    expandedSections.value.push(sectionId)
  }
  highlightedSectionId.value = sectionId
  const el = document.getElementById(`composer-sec-${sectionId}`)
  if (el) {
    el.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
}

function sectionBlocks(sec: ComposeBlueprintSection, kind?: string): Array<Record<string, unknown>> {
  const list = sec.content_blocks || []
  return kind ? list.filter((b) => b.kind === kind) : list
}

function findOldTargetForFinding(f: Record<string, unknown> | BidFindingOut): string {
  const detail = ((f as BidFindingOut).detail_json || {}) as Record<string, unknown>
  return String(
    detail.wrong_text || detail.stale_name || (f as BidFindingOut).bid_quote || (f as BidFindingOut).quote || '',
  ).trim()
}

async function loadTasks(): Promise<void> {
  loadingTasks.value = true
  try {
    const res = await checksApi.list({ page: 1, page_size: 50, task_type: 'pre_check' })
    taskList.value = res.items || []
    if (!cleanTaskId.value && taskList.value.length > 0) {
      const preferred = taskList.value.find((t) => !(t.bid_filename || '').toLowerCase().endsWith('.pdf'))
      cleanTaskId.value = (preferred || taskList.value[0]).id
    }
    if (!selectedSourceTaskId.value && taskList.value.length > 0) {
      selectedSourceTaskId.value = taskList.value[0].id
    }
  } finally {
    loadingTasks.value = false
  }
}

async function loadAcceptedForClean(tid: number | undefined): Promise<void> {
  cleanResult.value = null
  acceptedFindings.value = []
  Object.keys(replacementDrafts).forEach((k) => {
    delete replacementDrafts[Number(k)]
  })
  if (!tid) return
  loadingAccepted.value = true
  try {
    const res = await checksApi.findings(tid)
    acceptedFindings.value = (res.items || []).filter((f) => f.feedback === 'accepted')
    for (const f of acceptedFindings.value) {
      const d = (f.detail_json || {}) as Record<string, unknown>
      const preset = d.target_project_name || d.expected_name || d.replacement
      if (typeof preset === 'string' && preset.trim()) {
        replacementDrafts[f.id] = preset.trim()
      }
    }
  } finally {
    loadingAccepted.value = false
  }
}

async function handleExportCleanBid(): Promise<void> {
  if (!cleanTaskId.value || exportingClean.value) return
  exportingClean.value = true
  try {
    const reps: Record<number, string> = {}
    for (const f of acceptedFindings.value) {
      const v = (replacementDrafts[f.id] || '').trim()
      if (v) {
        reps[f.id] = v
      }
    }
    const res = await reportsApi.exportCleanBid(cleanTaskId.value, { replacements: reps })
    cleanResult.value = res
    await reportsApi.downloadCleanBid(cleanTaskId.value, res.output_filename)
    ElMessage.success(
      `修订定稿导出成功：原位替换 ${res.applied_count} 处，待人工补写 ${res.manual_pending_count} 项`,
    )
  } finally {
    exportingClean.value = false
  }
}

watch(cleanTaskId, (nv) => {
  void loadAcceptedForClean(nv)
})

watch(
  selectedSkill,
  (sk) => {
    const bLine = (sk?.biz_line || 'general') as BizLineType
    useIndicatorLibrary.value = bLine !== 'general'
    void loadIndicatorOverview(bLine)
  },
  { immediate: true },
)

watch(blindBidMode, (isBlind) => {
  if (isBlind && isCoverTemplateSelected.value) {
    selectedTemplateId.value = ''
    ElMessage.info('开启暗标素颜模式后已自动取消「保留封面/页眉」企业母版选择')
  }
})

watch(composeScope, (sc) => {
  if (sc === 'section' && isCoverTemplateSelected.value) {
    selectedTemplateId.value = ''
    ElMessage.info('单章节专项补写不支持「保留封面/页眉」母版，已自动取消选择')
  }
})

function addBlindCustomWord(): void {
  const parts = blindCustomInput.value
    .split(/[,，;\n\s]+/)
    .map((s) => s.trim())
    .filter((s) => s.length >= 2)
  if (parts.length === 0) {
    ElMessage.warning('请输入至少 2 个字的屏蔽词（如公司简称、商标词）')
    return
  }
  const set = new Set(blindCustomWords.value)
  for (const p of parts) {
    if (set.size < 30) {
      set.add(p)
    }
  }
  blindCustomWords.value = Array.from(set)
  blindCustomInput.value = ''
}

function removeBlindCustomWord(idx: number): void {
  blindCustomWords.value = blindCustomWords.value.filter((_, i) => i !== idx)
}

function formatChapterCopyText(ch: Record<string, unknown>): string {
  const title = `${ch.chapter_no || ''} ${ch.title || ''}`.trim()
  const paras = Array.isArray(ch.paragraphs)
    ? (ch.paragraphs as unknown[]).map((p) => String(p ?? '').trim()).filter(Boolean)
    : []
  return [title, ...paras].filter(Boolean).join('\n\n')
}

function formatTopicCopyText(tp: Record<string, unknown>): string {
  const title = String(tp.title ?? '').trim()
  const lines = Array.isArray(tp.sub_outline)
    ? (tp.sub_outline as unknown[]).map((line) => String(line ?? '').trim()).filter(Boolean)
    : []
  return [title, ...lines].filter(Boolean).join('\n')
}

function applyRouteQueryPrefill(): void {
  if (route.query.tab === 'clean') {
    mainTab.value = 'clean'
  } else if (route.query.tab === 'format') {
    mainTab.value = 'format'
  }
  if (route.query.blind === '1') {
    blindBidMode.value = true
    const rawRules = typeof route.query.rules === 'string' ? route.query.rules : ''
    if (rawRules) {
      const validSet = new Set<string>(BLIND_RULE_OPTIONS.map((o) => o.key))
      const parsed = rawRules
        .split(',')
        .map((s) => s.trim())
        .filter((s) => validSet.has(s))
      if (parsed.length > 0) {
        blindRules.value = Array.from(new Set(parsed))
      }
    }
  }
  const qTaskId = Number(route.query.taskId)
  if (Number.isFinite(qTaskId) && qTaskId > 0) {
    cleanTaskId.value = qTaskId
    selectedSourceTaskId.value = qTaskId
    tenderSourceType.value = 'task'
  }
  const qScope = typeof route.query.compose_scope === 'string' ? route.query.compose_scope : ''
  const qTopic = typeof route.query.topic === 'string' ? route.query.topic.trim() : ''
  const qGuidance = typeof route.query.guidance === 'string' ? route.query.guidance.trim() : ''
  if (qScope === 'section' || qTopic) {
    mainTab.value = 'compose'
    composeScope.value = 'section'
    setupCollapsed.value = false
  }
  if (qTopic) {
    targetSectionTopic.value = qTopic
  }
  if (qGuidance) {
    targetSectionGuidance.value = qGuidance
  }
}

async function focusDraftTarget(rawDraftId: unknown): Promise<void> {
  if (route.path !== '/composer') return
  const draftId = Number(rawDraftId || 0)
  if (!Number.isFinite(draftId) || draftId <= 0) return
  mainTab.value = 'compose'
  await openDraftDetail(draftId).catch(() => undefined)
  scrollComposerDetailFocus()
}

watch(
  () => [route.query.taskId, route.query.compose_scope, route.query.topic, route.query.guidance, route.query.draft_id],
  () => {
    applyRouteQueryPrefill()
    if (Number(route.query.draft_id || 0) > 0) {
      void focusDraftTarget(route.query.draft_id)
    }
  },
)

watch(
  () => notificationStore.focusRequest.seq,
  (seq) => {
    if (!seq || seq <= lastHandledComposerSeq || notificationStore.focusRequest.path !== '/composer') return
    lastHandledComposerSeq = seq
    const qDraft = Number(notificationStore.focusRequest.query?.draft_id || 0)
    if (qDraft > 0) {
      void loadDrafts().then(() => focusDraftTarget(qDraft))
    } else {
      mainTab.value = 'compose'
      scrollComposerDetailFocus()
    }
  },
)

onMounted(async () => {
  applyRouteQueryPrefill()
  await Promise.all([loadSkills(), loadTemplates(), loadDrafts(), loadTasks()])
  if (Number(route.query.draft_id || 0) > 0) {
    await focusDraftTarget(route.query.draft_id)
  }
  if (cleanTaskId.value) {
    await loadAcceptedForClean(cleanTaskId.value)
  }
})

onActivated(() => {
  applyRouteQueryPrefill()
  const hasNewFocus =
    notificationStore.focusRequest.path === '/composer' &&
    notificationStore.focusRequest.seq > lastHandledComposerSeq
  if (hasNewFocus) {
    lastHandledComposerSeq = notificationStore.focusRequest.seq
  }
  const qDraft = Number(
    route.query.draft_id || (hasNewFocus ? notificationStore.focusRequest.query?.draft_id : 0) || 0,
  )
  if (qDraft > 0 && (hasNewFocus || activeDraft.value?.id !== qDraft)) {
    void loadDrafts().then(() => focusDraftTarget(qDraft))
  }
})

onUnmounted(() => {
  if (draftFocusTimer !== null) {
    window.clearTimeout(draftFocusTimer)
    draftFocusTimer = null
  }
  for (const url of Object.values(chapterMediaThumbs.value)) {
    if (url) window.URL.revokeObjectURL(url)
  }
  chapterMediaThumbs.value = {}
  stopDraftPoll()
})
</script>

<template>
  <div class="composer-page">
    <div class="page-intro">
      <div class="intro-text">
        <h2>标书编制输出与无损修订中心</h2>
        <p class="sub-desc">
          写作 Skill + AI 动态构章撰稿 + 报价/证照/覆盖三锁，一键输出独立排版初稿（.docx）或无损修订 Clean 定稿。
        </p>
      </div>
    </div>

    <el-tabs v-model="mainTab" class="composer-tabs">
      <!-- ── Tab 1: 正向智能编制初稿 ───────────────────────────────────── -->
      <el-tab-pane label="AI + Skill 智能编制初稿" name="compose">
        <div class="setup-panel" :class="{ collapsed: setupCollapsed }">
          <div v-show="!setupCollapsed" class="setup-grid">
            <!-- 左列：招标依据 + 生成范围与篇幅 + 编制模式 -->
            <div class="setup-col">
              <section class="cfg-section">
                <header class="cfg-sec-head">
                  <span class="cfg-step">01</span>
                  <span class="cfg-sec-title">招标依据来源</span>
                  <el-radio-group v-model="tenderSourceType" size="small" class="seg-group cfg-head-extra">
                    <el-radio-button value="upload">上传招标文件</el-radio-button>
                    <el-radio-button value="task">复用体检任务</el-radio-button>
                  </el-radio-group>
                </header>
                <label v-if="tenderSourceType === 'upload'" class="file-drop" :class="{ picked: !!tenderFile }">
                  <input type="file" accept=".docx,.pdf,.txt" class="file-drop-input" @change="handleTenderFileChange" />
                  <span class="file-drop-icon">{{ tenderFile ? '✓' : '+' }}</span>
                  <span class="file-drop-text">
                    <strong>{{ tenderFile ? tenderFile.name : '点击选择招标文件' }}</strong>
                    <small>{{ tenderFile ? '已就绪，点击可重新选择' : '支持 .docx / .pdf / .txt，自动提取限价、开标日、★▲条款与评分细则' }}</small>
                  </span>
                </label>
                <div v-else>
                  <el-select
                    v-model="selectedSourceTaskId"
                    placeholder="请选择一个已有体检任务"
                    style="width: 100%"
                    filterable
                  >
                    <el-option
                      v-for="t in taskList"
                      :key="t.id"
                      :label="`#${t.id} ${t.title}（${t.tender_filename}）`"
                      :value="t.id"
                    />
                  </el-select>
                </div>
                <div class="row-inputs">
                  <el-input v-model="composeTitle" placeholder="初稿标题（可选，默认带出招标项目名）" clearable />
                  <el-input-number
                    v-model="packageNo"
                    :min="1"
                    :max="99"
                    placeholder="分包号"
                    controls-position="right"
                    class="pkg-input"
                  />
                </div>
              </section>

              <section class="cfg-section">
                <header class="cfg-sec-head">
                  <span class="cfg-step">02</span>
                  <span class="cfg-sec-title">生成范围与篇幅密度</span>
                  <el-radio-group v-model="composeScope" size="small" class="seg-group cfg-head-extra">
                    <el-radio-button value="full">完整投标文件</el-radio-button>
                    <el-radio-button value="section">单章节专项补写</el-radio-button>
                  </el-radio-group>
                </header>
                <div v-if="composeScope === 'section'" class="wps-section-target-box">
                  <div class="wps-quick-topics">
                    <span class="wps-qt-label">快捷定位</span>
                    <button
                      v-for="tp in QUICK_SECTION_TOPICS"
                      :key="tp"
                      type="button"
                      class="wps-topic-chip"
                      :class="{ active: targetSectionTopic === tp }"
                      @click="targetSectionTopic = tp"
                    >
                      {{ tp }}
                    </button>
                  </div>
                  <el-input
                    v-model="targetSectionTopic"
                    size="small"
                    placeholder="填写目标章节或评分项名称（例如：培训方案 / 零信任架构方案）"
                    clearable
                  />
                  <el-input
                    v-model="targetSectionGuidance"
                    type="textarea"
                    :rows="2"
                    placeholder="专项补写指引或评分诊断缺口说明（可选，可从体检页评分面板一键带入）…"
                  />
                </div>
                <div class="wps-density-grid">
                  <div class="wps-density-row">
                    <span class="wps-d-label">篇幅密度</span>
                    <el-radio-group v-model="densityPreset" size="small" class="seg-group">
                      <el-radio-button value="concise">简明 ~320字</el-radio-button>
                      <el-radio-button value="standard">标准（默认）</el-radio-button>
                      <el-radio-button value="detailed">详尽 ~900字</el-radio-button>
                    </el-radio-group>
                  </div>
                  <div class="wps-density-row">
                    <span class="wps-d-label">表格配比</span>
                    <el-radio-group v-model="tableDensity" size="small" class="seg-group">
                      <el-radio-button value="rich">丰富表格</el-radio-button>
                      <el-radio-button value="moderate">适中表格</el-radio-button>
                      <el-radio-button value="none">纯文字无表</el-radio-button>
                    </el-radio-group>
                  </div>
                  <div class="wps-density-row">
                    <span class="wps-d-label">主副标定位</span>
                    <el-radio-group v-model="bidRole" size="small" class="seg-group">
                      <el-radio-button value="backup">副标（快速参考）</el-radio-button>
                      <el-radio-button value="main">主标（框校精编）</el-radio-button>
                    </el-radio-group>
                  </div>
                </div>
              </section>

              <section class="cfg-section cfg-section-fill">
                <header class="cfg-sec-head">
                  <span class="cfg-step">03</span>
                  <span class="cfg-sec-title">编制模式</span>
                </header>
                <el-radio-group v-model="composeMode" class="option-cards" :class="{ 'is-stretched': composeMode !== 'knowledge_draft_v2' && composeScope !== 'section' }">
                  <el-radio value="skeleton_v1">
                    <span class="radio-title">依据招标文件标准编制</span>
                    <span class="radio-desc">按 Skill 与评分结构规划正文，报价与缺证项严格锁定</span>
                  </el-radio>
                  <el-radio value="knowledge_draft_v2">
                    <span class="radio-title">结合企业参考方案库</span>
                    <span class="radio-desc">检索历史方案赋能撰写，无参考库时安全回退</span>
                  </el-radio>
                </el-radio-group>
                <div v-if="composeMode === 'knowledge_draft_v2' || composeScope === 'section'" class="knowledge-box">
                  <label class="file-drop file-drop-sm">
                    <input type="file" multiple accept=".docx,.pdf,.txt" class="file-drop-input" @change="handleKnowledgeFilesChange" />
                    <span class="file-drop-icon">+</span>
                    <span class="file-drop-text">
                      <strong>添加历史优秀标书 / 企业方案库 / 参考附件</strong>
                      <small>可多选，支持 .docx / .pdf / .txt（可选）</small>
                    </span>
                  </label>
                  <div v-if="knowledgeFiles.length > 0" class="kb-list">
                    <el-tag
                      v-for="(kf, idx) in knowledgeFiles"
                      :key="`${kf.name}-${idx}`"
                      closable
                      @close="removeKnowledgeFile(idx)"
                    >
                      {{ kf.name }}
                    </el-tag>
                  </div>
                </div>
              </section>
            </div>

            <!-- 右列：写作 Skill 与指标库 + 暗标设置 -->
            <div class="setup-col">
              <section class="cfg-section">
                <header class="cfg-sec-head">
                  <span class="cfg-step">04</span>
                  <span class="cfg-sec-title">写作 Skill 与指标库</span>
                  <el-button size="small" type="primary" link class="cfg-head-extra" @click="openSkillModal('list')">
                    管理 / 导入 Skills
                  </el-button>
                </header>
                <el-select v-model="selectedSkillId" placeholder="选择写作 Skill" style="width: 100%">
                  <el-option
                    v-for="sk in skillList"
                    :key="sk.id"
                    :label="`${sk.name}（${bizLineLabel(sk.biz_line)}）${sk.is_default ? '· 默认' : ''}`"
                    :value="sk.id"
                  >
                    <div class="skill-opt-row">
                      <span>{{ sk.name }}{{ sk.is_default ? '（默认）' : '' }}</span>
                      <el-tag size="small" :type="bizLineTagType(sk.biz_line)" effect="plain">
                        {{ bizLineLabel(sk.biz_line) }}
                      </el-tag>
                    </div>
                  </el-option>
                </el-select>
                <div v-if="selectedSkill" class="skill-summary-line">
                  <div class="skill-summary-top">
                    <span class="meta-pill">{{ bizLineLabel(selectedSkill.biz_line) }}</span>
                    <span class="skill-spec-inline">
                      {{ selectedSkill.layout_spec.font_zh }} {{ selectedSkill.layout_spec.font_size_pt }}pt · 行距 {{ selectedSkill.layout_spec.line_spacing }} · {{ selectedSkill.layout_spec.target_section_words }} 字/节
                    </span>
                  </div>
                  <div class="skill-desc-text">{{ selectedSkill.description }}</div>
                </div>
                <div class="toggle-group">
                  <div class="opt-row">
                    <div class="ind-switch-wrap">
                      <el-switch v-model="useAi" size="small" />
                      <span>启用 AI 动态构章撰稿</span>
                    </div>
                  </div>
                  <div class="opt-row">
                    <div class="ind-switch-wrap">
                      <el-switch v-model="useIndicatorLibrary" size="small" />
                      <span>引用公司常见指标与业务线标准应答库</span>
                    </div>
                    <el-button
                      size="small"
                      link
                      type="primary"
                      :loading="loadingIndicators"
                      @click="showIndicatorPreview = !showIndicatorPreview"
                    >
                      {{ showIndicatorPreview ? '收起指标参考' : `预览指标参考（${indicatorOverview?.total_indicators || 0} 项）` }}
                    </el-button>
                  </div>
                </div>
                <div v-if="showIndicatorPreview && indicatorOverview" class="indicator-preview-box">
                  <div class="ind-pv-head">
                    <strong>{{ indicatorOverview.biz_line_label }} · 核心指标与评分参考</strong>
                    <el-tag
                      size="small"
                      :type="indicatorOverview.review_status === 'reviewed' ? 'success' : 'warning'"
                      effect="plain"
                    >
                      {{ indicatorOverview.review_status === 'reviewed' ? '已人工终审' : '待人工终审口径（缺项均留槽位）' }}
                    </el-tag>
                  </div>

                  <div v-if="indicatorOverview.line_scoring_summary.length > 0" class="ind-score-summary">
                    <div class="ind-sub-title">典型评分标准维度与权重参考</div>
                    <div
                      v-for="(sd, sdi) in indicatorOverview.line_scoring_summary"
                      :key="sdi"
                      class="ind-score-row"
                    >
                      <el-tag size="small" effect="plain">{{ sd.dimension }}</el-tag>
                      <span class="ind-weight">{{ sd.typical_weight }}</span>
                      <span class="ind-focus">{{ sd.key_focus }}</span>
                    </div>
                  </div>

                  <div class="ind-sub-title mt-8">标准应答指标清单（含评分点与参数槽）</div>
                  <el-table
                    v-if="indicatorOverview.indicators.length > 0"
                    :data="indicatorOverview.indicators"
                    size="small"
                    border
                    max-height="230"
                  >
                    <el-table-column prop="category" label="分类" width="88" />
                    <el-table-column label="指标名称" min-width="160">
                      <template #default="{ row }">
                        <div>
                          <strong>{{ (row as Record<string, unknown>).indicator_name }}</strong>
                        </div>
                        <el-tag
                          size="small"
                          :type="(row as Record<string, unknown>).line === 'common' ? 'info' : bizLineTagType(String((row as Record<string, unknown>).line))"
                          effect="plain"
                        >
                          {{ (row as Record<string, unknown>).line === 'common' ? '通用底座' : bizLineLabel(String((row as Record<string, unknown>).line)) }}
                        </el-tag>
                      </template>
                    </el-table-column>
                    <el-table-column label="常见评分标准与高分提示" min-width="210">
                      <template #default="{ row }">
                        <div class="ind-cell-text">
                          <div>{{ ((row as Record<string, unknown>).scoring_ref as Record<string, unknown>)?.weight_hint || '—' }}</div>
                          <div class="ind-tip-line">
                            {{ ((row as Record<string, unknown>).scoring_ref as Record<string, unknown>)?.high_score_tips || '' }}
                          </div>
                        </div>
                      </template>
                    </el-table-column>
                    <el-table-column label="标准应答口径 / 待确认槽" min-width="230">
                      <template #default="{ row }">
                        <div class="ind-cell-text">
                          {{ String((row as Record<string, unknown>).standard_response || '').slice(0, 110) }}…
                        </div>
                      </template>
                    </el-table-column>
                  </el-table>
                  <div v-else class="ind-empty-note">当前业务线暂未收录标准应答指标条目。</div>
                </div>
              </section>

              <section class="cfg-section">
                <header class="cfg-sec-head">
                  <span class="cfg-step">05</span>
                  <span class="cfg-sec-title">企业 Word 母版 / 样式提取（可选）</span>
                  <div class="cfg-head-extra tpl-head-actions">
                    <input
                      ref="templateInputRef"
                      type="file"
                      accept=".docx"
                      style="display: none"
                      @change="handleUploadTemplateFile"
                    />
                    <el-button
                      size="small"
                      type="info"
                      link
                      :loading="downloadingSampleTpl"
                      @click="handleDownloadSampleTemplate"
                    >
                      下载标准空白母版
                    </el-button>
                    <el-button
                      size="small"
                      type="primary"
                      link
                      :loading="uploadingTemplate"
                      @click="templateInputRef?.click()"
                    >
                      + 上传 .docx 母版/样稿
                    </el-button>
                    <el-button
                      v-if="selectedTemplate"
                      size="small"
                      type="danger"
                      link
                      @click="handleDeleteTemplate(selectedTemplate)"
                    >
                      删除母版
                    </el-button>
                  </div>
                </header>
                <el-select
                  v-model="selectedTemplateId"
                  :loading="loadingTemplates"
                  clearable
                  placeholder="系统默认排版（不套用企业母版）"
                  style="width: 100%"
                >
                  <el-option label="系统默认排版（不套用企业母版）" value="" />
                  <el-option
                    v-for="tpl in templateList"
                    :key="tpl.template_id"
                    :disabled="isTemplateOptionDisabled(tpl)"
                    :label="`${tpl.name}（${getTemplateMode(tpl) === 'style_only' ? '仅提取格式' : '保留封面+格式'} · ${tpl.original_filename}）`"
                    :value="tpl.template_id"
                  />
                </el-select>
                <el-alert
                  v-if="templateScopeHint"
                  type="info"
                  :closable="false"
                  :title="templateScopeHint"
                />
                <div v-if="selectedTemplate" class="tpl-meta-box">
                  <div class="tpl-meta-row">
                    <span class="meta-pill is-brand">已选：{{ selectedTemplate.name }}</span>
                    <span
                      v-if="getTemplateMode(selectedTemplate) === 'style_only' && (selectedTemplate.body_samples || 0) >= 10"
                      class="meta-pill is-ok"
                    >
                      已过滤 {{ selectedTemplate.body_samples }} 段旧正文
                    </span>
                    <span
                      v-if="getTemplateMode(selectedTemplate) === 'cover_and_style' && selectedTemplate.has_header_footer"
                      class="meta-pill is-ok"
                    >
                      保留母版页眉页脚
                    </span>
                    <div class="tpl-mode-switch">
                      <button
                        type="button"
                        class="tpl-mode-btn"
                        :class="{ active: getTemplateMode(selectedTemplate) === 'style_only' }"
                        :disabled="updatingTemplateMode"
                        @click="handleSwitchTemplateMode(selectedTemplate, 'style_only')"
                      >
                        仅提取格式
                      </button>
                      <button
                        type="button"
                        class="tpl-mode-btn"
                        :class="{ active: getTemplateMode(selectedTemplate) === 'cover_and_style' }"
                        :disabled="updatingTemplateMode || blindBidMode || composeScope === 'section'"
                        @click="handleSwitchTemplateMode(selectedTemplate, 'cover_and_style')"
                      >
                        保留封面/页眉 + 格式
                      </button>
                    </div>
                  </div>
                  <div v-if="selectedTemplate.style_summary" class="tpl-style-summary">
                    已提取版式：{{ selectedTemplate.style_summary }}
                  </div>
                  <div
                    v-if="getTemplateMode(selectedTemplate) === 'style_only'"
                    class="tpl-ph-hint"
                  >
                    当前基于全新空白文档套用上述字体、字号、行距、页边距与标题样式，绝不混入原文件旧正文或旧图片。
                  </div>
                  <template v-else>
                    <div v-if="selectedTemplate.placeholders_detected.length > 0" class="tpl-ph-row">
                      <span class="tpl-ph-lbl">已识别占位符：</span>
                      <el-tag
                        v-for="ph in selectedTemplate.placeholders_detected"
                        :key="ph"
                        size="small"
                        :type="selectedTemplate.unknown_placeholders.includes(ph) ? 'warning' : 'success'"
                        effect="plain"
                      >
                        {{ ph }}
                      </el-tag>
                    </div>
                    <div v-else class="tpl-ph-hint">
                      未检测到正文插入锚点，将在母版封面末尾分页追加全部新章节并按提取样式渲染；如需精准指定插入位置，可在母版内写入 <code>【正文插入处】</code>。
                    </div>
                  </template>
                </div>
                <div v-else class="tpl-ph-hint">
                  <div>
                    支持直接上传历史优秀标书或公司空白封面模板（.docx），系统自动提取字体、字号、行距、页边距与标题样式；含历史正文时自动启用「仅提取格式」防串稿。
                    <button
                      type="button"
                      class="tpl-help-toggle"
                      @click="showTemplateAdvancedHelp = !showTemplateAdvancedHelp"
                    >
                      {{ showTemplateAdvancedHelp ? '收起占位符说明' : '自定义封面占位符说明' }}
                    </button>
                  </div>
                  <div v-if="showTemplateAdvancedHelp" class="tpl-help-drawer">
                    <div>
                      <strong>推荐中文占位符（零代码）：</strong>
                      <code>【项目名称】</code> <code>【项目编号】</code> <code>【采购人】</code> <code>【开标日期】</code>
                      <code>【正文插入处】</code> <code>【报价表插入处】</code> <code>【偏离表插入处】</code> <code>【资格证明插入处】</code>
                    </div>
                    <div>
                      可点击右上角「下载标准空白母版」直接替换公司 Logo 与封面文字，同时兼容旧版 <code v-pre>{{project_name}}</code> / <code v-pre>{{BIDGUARD_BODY}}</code> 写法。
                    </div>
                  </div>
                </div>
              </section>

              <section class="cfg-section cfg-section-fill" :class="{ 'is-danger': blindBidMode }">
                <header class="cfg-sec-head">
                  <span class="cfg-step">06</span>
                  <span class="cfg-sec-title">暗标设置</span>
                  <el-tag v-if="blindBidMode" size="small" type="danger" effect="plain" class="cfg-head-extra">
                    暗标保护已开启（{{ blindRules.length }}/6 项）
                  </el-tag>
                </header>
                <el-radio-group v-model="blindBidMode" class="option-cards" :class="{ 'is-stretched': !blindBidMode }">
                  <el-radio :value="false">
                    <span class="radio-title">按通用方式生成</span>
                    <span class="radio-desc">独立封面 · 目录 · Skill 底纹配色</span>
                  </el-radio>
                  <el-radio :value="true" :disabled="isCoverTemplateSelected">
                    <span class="radio-title">按暗标生成</span>
                    <span class="radio-desc">去封面与底纹粗斜体 · 隐去身份/Logo</span>
                  </el-radio>
                </el-radio-group>
                <el-alert
                  v-if="isCoverTemplateSelected"
                  type="info"
                  :closable="false"
                  title="当前母版处于「保留封面/页眉」模式，与暗标硬互斥；如需启用暗标，请将母版切为「仅提取格式」或切回系统默认排版。"
                />
                <el-alert
                  v-else-if="blindBidMode && selectedTemplate && getTemplateMode(selectedTemplate) === 'style_only'"
                  type="info"
                  :closable="false"
                  title="暗标模式下已选「仅提取格式」母版：暗标素颜规范（纯黑、无底纹、无粗斜体、无封面与页眉）具有最高优先级。"
                />
                <div v-if="blindBidMode" class="bmb-panel">
                  <el-alert
                    type="warning"
                    :closable="false"
                    class="mb-8"
                    title="暗标导出版面将清空页眉页脚、移除单元格底纹(w:shd)与粗斜体彩色样式、按招标规则移除禁止目录；历史业绩与外部编号等歧义文本仍请在人工清单终核。"
                  />
                  <div class="bmb-sub-title">启用保护规则：</div>
                  <el-checkbox-group v-model="blindRules" class="bmb-checks">
                    <el-checkbox
                      v-for="opt in BLIND_RULE_OPTIONS"
                      :key="opt.key"
                      :value="opt.key"
                    >
                      {{ opt.label }}
                    </el-checkbox>
                  </el-checkbox-group>

                  <div class="bmb-custom-row">
                    <el-input
                      v-model="blindCustomInput"
                      size="small"
                      placeholder="添加自定义屏蔽词（如公司简称/品牌词，回车或点击添加）"
                      style="max-width: 340px"
                      @keyup.enter="addBlindCustomWord"
                    />
                    <el-button size="small" @click="addBlindCustomWord">
                      + 添加自定义屏蔽词
                    </el-button>
                  </div>
                  <div v-if="blindCustomWords.length > 0" class="bmb-custom-tags">
                    <el-tag
                      v-for="(cw, idx) in blindCustomWords"
                      :key="`${cw}-${idx}`"
                      size="small"
                      type="danger"
                      closable
                      @close="removeBlindCustomWord(idx)"
                    >
                      {{ cw }}
                    </el-tag>
                  </div>
                </div>
              </section>
            </div>
          </div>

          <div class="setup-footer">
            <div class="summary-chips">
              <span class="sum-label">本次配置</span>
              <span class="sum-chip">{{ selectedSkill ? selectedSkill.name : '未选 Skill' }}</span>
              <span v-if="selectedTemplate" class="sum-chip on">
                {{ getTemplateMode(selectedTemplate) === 'style_only' ? '样式母版' : '封面母版' }}：{{ selectedTemplate.name }}
              </span>
              <span class="sum-chip">{{ composeScope === 'section' ? `单章：${targetSectionTopic || '未指定'}` : '完整投标文件' }}</span>
              <span class="sum-chip">{{ densityPreset === 'concise' ? '简明' : densityPreset === 'detailed' ? '详尽' : '标准' }}篇幅 · {{ tableDensity === 'rich' ? '丰富表格' : tableDensity === 'moderate' ? '适中表格' : '纯文字' }} · {{ bidRole === 'main' ? '主标精编' : '副标参考' }}</span>
              <span class="sum-chip" :class="{ on: useAi }">{{ useAi ? 'AI 撰稿' : '确定性骨架' }}</span>
              <span v-if="useIndicatorLibrary" class="sum-chip on">指标库</span>
              <span v-if="blindBidMode" class="sum-chip danger">暗标</span>
            </div>
            <div class="footer-actions">
              <el-button
                size="small"
                class="collapse-toggle-btn"
                @click="setupCollapsed = !setupCollapsed"
              >
                {{ setupCollapsed ? '展开修改配置' : '收起配置' }}
              </el-button>
              <el-button type="primary" class="primary-cta-btn" :loading="generating" @click="handleGenerateDraft">
                {{ useAi ? '发起 AI + Skill 标书编排与生成 (.docx)' : '生成确定性结构初稿 (.docx)' }}
              </el-button>
            </div>
          </div>
        </div>

        <div class="workspace-split">
          <!-- 左侧草稿历史列表 -->
          <el-card shadow="never" class="history-pane" v-loading="loadingDrafts">
            <template #header>
              <div class="pane-head">
                <span>历史编制草稿箱 <em class="count-badge">{{ draftList.length }}</em></span>
                <el-button size="small" text @click="loadDrafts">刷新</el-button>
              </div>
            </template>
            <el-empty v-if="draftList.length === 0" description="暂无编制草稿，请在上方发起生成" />
            <div v-else class="draft-list">
              <div
                v-for="item in draftList"
                :key="item.id"
                class="draft-item"
                :class="{ active: activeDraft?.id === item.id }"
                @click="openDraftDetail(item.id)"
              >
                <div class="draft-title">{{ item.title }}</div>
                <div class="draft-meta">
                  <span
                    class="status-dot-pill"
                    :class="isRunningStatus(item.status) ? 'is-running' : (item.status === 'failed' ? 'is-failed' : 'is-done')"
                  >
                    {{
                      isRunningStatus(item.status)
                        ? `运行中 ${item.progress || 0}%`
                        : item.status === 'failed'
                          ? '已中断/失败'
                          : item.ai_status === 'done'
                            ? 'AI 已撰稿'
                            : '结构初稿'
                    }}
                  </span>
                  <span class="draft-skill-name">{{ item.skill_name || '标准版' }}</span>
                </div>
                <div
                  v-if="
                    item.compose_scope === 'section' ||
                    Boolean((item.stats as Record<string, unknown>)?.compose_scope === 'section') ||
                    item.blind_bid_mode ||
                    Boolean((item.stats as Record<string, unknown>)?.blind_bid_applied) ||
                    Boolean(item.template_name || (item.stats as Record<string, unknown>)?.template_name)
                  "
                  class="draft-flags"
                >
                  <span
                    v-if="item.compose_scope === 'section' || Boolean((item.stats as Record<string, unknown>)?.compose_scope === 'section')"
                    class="meta-pill is-brand"
                  >
                    单章专项
                  </span>
                  <span
                    v-if="item.blind_bid_mode || Boolean((item.stats as Record<string, unknown>)?.blind_bid_applied)"
                    class="meta-pill is-danger"
                  >
                    暗标无痕
                  </span>
                  <span
                    v-if="Boolean(item.template_name || (item.stats as Record<string, unknown>)?.template_name)"
                    class="meta-pill is-ok"
                  >
                    母版：{{ item.template_name || (item.stats as Record<string, unknown>)?.template_name }}
                  </span>
                </div>
                <div class="draft-actions" @click.stop>
                  <el-button
                    v-if="!isRunningStatus(item.status) && item.status !== 'failed'"
                    size="small"
                    type="primary"
                    link
                    @click="handleDownloadDraft(item)"
                  >
                    下载 Word
                  </el-button>
                  <el-button
                    v-if="!isRunningStatus(item.status)"
                    size="small"
                    type="danger"
                    link
                    @click="handleDeleteDraft(item)"
                  >
                    删除
                  </el-button>
                </div>
              </div>
            </div>
          </el-card>

          <!-- 右侧蓝图详情 / 异步进度 / 折叠待办核对抽屉 -->
          <el-card
            id="bg-composer-detail"
            shadow="never"
            class="detail-pane"
            :class="{ 'bg-focus-flash': draftFocusPulse }"
          >
            <el-empty v-if="!activeDraft" description="请选择左侧草稿或生成新的标书初稿" />

            <template v-else-if="isRunningStatus(activeDraft.status)">
              <div class="async-status-card">
                <div class="async-top">
                  <div>
                    <h3>{{ activeDraft.title }}</h3>
                    <p class="async-sub">{{ activeDraft.stage_detail || '后台线程池编排生成中，切至其他页面不会中断…' }}</p>
                  </div>
                  <el-button
                    type="danger"
                    plain
                    size="small"
                    :loading="cancellingDraft"
                    @click="handleCancelDraft"
                  >
                    中断生成
                  </el-button>
                </div>
                <el-progress :percentage="activeDraft.progress || 10" :stroke-width="10" striped striped-flow />
              </div>
            </template>

            <template v-else-if="activeDraft.status === 'failed'">
              <el-alert
                type="error"
                :closable="false"
                show-icon
                :title="`生成任务未完成：${activeDraft.error_msg || '已中断或异常'}`"
              />
            </template>

            <template v-else-if="activeBlueprint">
              <div class="bp-header">
                <div class="bp-header-main">
                  <h3>{{ activeBlueprint.project_name }}</h3>
                  <div class="bp-sub">
                    <span>编号：{{ activeBlueprint.project_code }}</span>
                    <span class="bp-sep">·</span>
                    <span>开标日：{{ activeBlueprint.open_date || '待人工核对' }}</span>
                    <span class="bp-sep">·</span>
                    <span>参考限价：{{ activeBlueprint.price_cap ? `${activeBlueprint.price_cap} 元` : '未识别/待核对' }}</span>
                  </div>
                  <div class="bp-sub-tags">
                    <span class="meta-pill">Skill：{{ activeBlueprint.skill_name || activeDraft.skill_name }}</span>
                    <span v-if="activeDraft.template_name" class="meta-pill is-brand">母版：{{ activeDraft.template_name }}</span>
                    <span class="meta-pill">业务线：{{ bizLineLabel(activeDraft.biz_line) }}</span>
                    <span
                      v-if="activeBlueprint.compose_scope === 'section' || activeDraft.compose_scope === 'section'"
                      class="meta-pill is-brand"
                    >
                      单章专项：{{ activeBlueprint.target_section_topic || activeDraft.target_section_topic || '专项章节' }}
                    </span>
                    <span
                      v-if="activeBlueprint.blind_bid_mode || activeDraft.blind_bid_mode || Boolean((activeBlueprint.stats as Record<string, unknown>)?.blind_bid_applied)"
                      class="meta-pill is-danger"
                    >
                      暗标素颜（{{ (activeBlueprint.blind_rules || []).length || 6 }} 项屏蔽）
                    </span>
                    <span class="meta-pill">
                      {{
                        (activeBlueprint.bid_role || activeDraft.bid_role) === 'main'
                          ? '主标框校精编'
                          : '副标快速成稿'
                      }}
                    </span>
                    <span
                      v-if="activeDraft.use_indicator_library || Boolean((activeBlueprint.stats as Record<string, unknown>)?.use_indicator_library)"
                      class="meta-pill"
                    >
                      指标库已注入（命中 {{ (activeBlueprint.stats as Record<string, unknown>)?.indicator_matched_topics || 0 }} 节）
                    </span>
                    <span
                      class="meta-pill"
                      :class="activeBlueprint.ai_status === 'done' ? 'is-ok' : 'is-warn'"
                    >
                      {{
                        activeBlueprint.ai_status === 'done'
                          ? 'AI 动态规划与正文已生成'
                          : activeBlueprint.ai_status === 'partial'
                            ? 'AI 部分章节已生成'
                            : '0-Token 骨架模式'
                      }}
                    </span>
                  </div>
                </div>
                <div class="bp-header-actions">
                  <el-button
                    v-if="hasAnyMediaCandidates"
                    type="success"
                    plain
                    :loading="savingMediaSelections"
                    :disabled="!mediaSelectionsDirty || draftHideMedia"
                    @click="handleSaveDraftMediaSelections"
                  >
                    {{ mediaSelectionsDirty ? '保存配图确认并更新导出*' : '已保存配图选型' }}
                  </el-button>
                  <el-button
                    class="btn-download-docx"
                    @click="handleDownloadDraft(activeDraft)"
                  >
                    下载排版初稿 (.docx)
                  </el-button>
                </div>
              </div>

              <!-- 招标评分细则要点原文对照折叠面板 -->
              <div
                v-if="activeBlueprint.tender_scoring_focus && activeBlueprint.tender_scoring_focus.length > 0"
                class="info-strip is-info"
              >
                <div class="strip-head">
                  <div class="strip-title">
                    <strong>招标评分细则要点原文对照（共 {{ activeBlueprint.tender_scoring_focus.length }} 条匹配依据）</strong>
                    <span class="strip-sub">边对照招标评分原文边审校生成的章节正文</span>
                  </div>
                  <el-button
                    size="small"
                    link
                    type="primary"
                    @click="showScoringFocusPanel = !showScoringFocusPanel"
                  >
                    {{ showScoringFocusPanel ? '收起评分原文对照' : '展开评分原文对照' }}
                  </el-button>
                </div>
                <div v-if="showScoringFocusPanel" class="strip-body">
                  <el-table :data="activeBlueprint.tender_scoring_focus" size="small" border max-height="220">
                    <el-table-column prop="chapter" label="评分因素 / 章节" width="180" />
                    <el-table-column prop="score" label="分值" width="90" />
                    <el-table-column prop="criteria" label="招标评分标准与实质要求原文" min-width="280" />
                  </el-table>
                </div>
              </div>

              <!-- 紧凑分组人工待核对条 -->
              <div class="info-strip is-warn">
                <div class="strip-head">
                  <div class="mc-summary">
                    <strong>人工终核提醒（共 {{ manualGroupStats.total }} 项）</strong>
                    <span class="mc-stat is-danger">资格证照 <b>{{ manualGroupStats.qual }}</b></span>
                    <span class="mc-stat is-warn">报价锁定 <b>{{ manualGroupStats.price }}</b></span>
                    <span class="mc-stat">偏离核对 <b>{{ manualGroupStats.deviation }}</b></span>
                    <span class="mc-stat">方案审校 <b>{{ manualGroupStats.scoring }}</b></span>
                  </div>
                  <el-button size="small" link type="primary" @click="showManualDrawer = !showManualDrawer">
                    {{ showManualDrawer ? '收起待核对明细' : '展开待核对明细' }}
                  </el-button>
                </div>
                <div v-if="showManualDrawer" class="strip-body">
                  <el-table :data="activeBlueprint.manual_checklist" size="small" max-height="260" border>
                    <el-table-column prop="field" label="待处理项" min-width="180" />
                    <el-table-column prop="reason" label="原因说明" min-width="200" />
                    <el-table-column prop="hint" label="建议动作" min-width="200" />
                    <el-table-column label="定位" width="80" align="center">
                      <template #default="{ row }">
                        <el-button
                          link
                          type="primary"
                          size="small"
                          @click="jumpToSection(String((row as ComposeManualItem).section_id))"
                        >
                          跳转
                        </el-button>
                      </template>
                    </el-table-column>
                  </el-table>
                </div>
              </div>

              <el-collapse v-model="expandedSections" class="bp-sections">
                <el-collapse-item
                  v-for="sec in activeBlueprint.sections.filter((s) => s.slot_type !== 'cert_ledger_appendix')"
                  :key="sec.section_id"
                  :name="sec.section_id"
                  :id="`composer-sec-${sec.section_id}`"
                  :class="{ 'sec-highlighted': highlightedSectionId === sec.section_id }"
                >
                  <template #title>
                    <div class="sec-title-row">
                      <span>{{ sec.title }}</span>
                      <span class="meta-pill" :class="fillModeClass(sec.fill_mode)">{{ fillModeLabel(sec.fill_mode) }}</span>
                    </div>
                  </template>

                  <!-- Cover & Price & Single-Section Anchor KV -->
                  <template
                    v-if="
                      sec.slot_type === 'cover_and_letter' ||
                      sec.slot_type === 'price_placeholder' ||
                      sec.slot_type === 'section_focus_header'
                    "
                  >
                    <el-table
                      :data="sec.content_blocks.filter((b) => b.kind !== 'paragraph')"
                      size="small"
                      border
                    >
                      <el-table-column prop="label" label="字段" width="210" />
                      <el-table-column label="装配值 / 占位提示">
                        <template #default="{ row }">
                          <span :class="{ 'highlight-manual-text': Boolean((row as Record<string, unknown>).highlight) }">
                            {{ (row as Record<string, unknown>).value }}
                          </span>
                        </template>
                      </el-table-column>
                    </el-table>
                    <p
                      v-for="(pBlock, pi) in sectionBlocks(sec, 'paragraph')"
                      :key="pi"
                      class="bp-para"
                      :class="{ 'highlight-manual-text': Boolean(pBlock.highlight) }"
                    >
                      {{ pBlock.text }}
                    </p>
                  </template>

                  <!-- Qualification Checklist -->
                  <template v-else-if="sec.slot_type === 'qualification_checklist'">
                    <p class="bp-slot-tip">
                      导出 Word 后将在 2.0 总览索引表后逐项单列 2.1~2.N 独立附页（台账已上传图片原件将自动居中嵌图，未传原件则预留 A4 宽度扫描件粘贴装订框）。
                    </p>
                    <el-table :data="sectionBlocks(sec, 'cert_row')" size="small" border>
                      <el-table-column prop="cert_name" label="招标所需证照" min-width="170" />
                      <el-table-column label="角色级别" width="145">
                        <template #default="{ row }">
                          {{
                            (row as Record<string, unknown>).role_label ||
                            ((row as Record<string, unknown>).requirement_level === 'mandatory'
                              ? '必交资格项'
                              : '加分/参考项')
                          }}
                        </template>
                      </el-table-column>
                      <el-table-column prop="valid_until" label="台账有效期" width="110" />
                      <el-table-column label="附页形态" width="140">
                        <template #default="{ row }">
                          <el-tag
                            size="small"
                            :type="
                              (row as Record<string, unknown>).has_embedded_image
                                ? 'success'
                                : (row as Record<string, unknown>).has_attachment
                                  ? 'info'
                                  : 'warning'
                            "
                          >
                            {{
                              (row as Record<string, unknown>).has_embedded_image
                                ? 'Word 自动嵌图'
                                : (row as Record<string, unknown>).has_attachment
                                  ? 'PDF 原件装订框'
                                  : '全幅待粘贴框'
                            }}
                          </el-tag>
                        </template>
                      </el-table-column>
                      <el-table-column label="对账结果" min-width="220">
                        <template #default="{ row }">
                          <span :class="{ 'highlight-manual-text': (row as Record<string, unknown>).ledger_status !== 'valid' }">
                            {{ (row as Record<string, unknown>).display_status }}
                          </span>
                        </template>
                      </el-table-column>
                    </el-table>
                  </template>

                  <!-- Deviation Table -->
                  <template v-else-if="sec.slot_type === 'deviation_table'">
                    <el-table :data="sectionBlocks(sec, 'deviation_row')" size="small" border>
                      <el-table-column prop="clause_no" label="条款号" width="110" />
                      <el-table-column prop="tender_requirement" label="招标实质要求" min-width="220" />
                      <el-table-column prop="bid_response" label="我方响应（初稿）" min-width="200" />
                      <el-table-column prop="deviation" label="状态" width="130" />
                      <el-table-column label="投标响应位置（Word PAGEREF）" min-width="195">
                        <template #default="{ row }">
                          <div
                            v-if="(row as Record<string, unknown>).target_bookmark"
                            class="dev-target-cell"
                          >
                            <el-button
                              size="small"
                              link
                              type="primary"
                              @click="jumpToSection('sec_scoring')"
                            >
                              {{ (row as Record<string, unknown>).target_heading || '第五部分对应章节' }}
                            </el-button>
                            <span class="dev-pageref-hint">Word 打开/按 F9 自动带出实页码</span>
                          </div>
                          <span v-else class="dev-pageref-miss">[待人工核对页码]</span>
                        </template>
                      </el-table-column>
                    </el-table>
                  </template>

                  <!-- Dynamic AI Chapters OR Fallback Scoring Topics -->
                  <template v-else-if="sec.slot_type === 'scoring_response_outline'">
                    <!-- AI 动态规划并撰写正本章节 -->
                    <div
                      v-for="(ch, cidx) in sectionBlocks(sec, 'ai_chapter')"
                      :key="`ai-${cidx}`"
                      class="ai-chapter-card"
                    >
                      <div class="topic-head">
                        <strong>{{ ch.chapter_no }} {{ ch.title }}</strong>
                        <div class="topic-head-right">
                          <el-tag size="small" :type="ch.ai_generated ? 'success' : 'warning'" effect="plain">
                            {{ ch.ai_generated ? 'AI 草稿·待人工审定' : '结构兜底' }}
                          </el-tag>
                          <CopyActionBtn
                            :text="formatChapterCopyText(ch)"
                            label="章节草稿"
                            btn-text="复制章节"
                          />
                        </div>
                      </div>
                      <div v-if="(ch.covered_topics as string[])?.length" class="topic-quote">
                        覆盖评分要点：{{ (ch.covered_topics as string[]).join('；') }}
                      </div>
                      <p
                        v-for="(para, pi) in ((ch.paragraphs as string[]) || [])"
                        :key="pi"
                        class="ai-para"
                      >
                        {{ para }}
                      </p>
                      <div
                        v-if="ch.table && (ch.table as Record<string, unknown>).headers"
                        class="ai-table-wrap"
                      >
                        <div class="ai-table-title">{{ (ch.table as Record<string, unknown>).title }}</div>
                        <table class="mini-grid-tbl">
                          <thead>
                            <tr>
                              <th
                                v-for="(h, hi) in ((ch.table as Record<string, unknown>).headers as string[])"
                                :key="hi"
                              >
                                {{ h }}
                              </th>
                            </tr>
                          </thead>
                          <tbody>
                            <tr
                              v-for="(rvals, ri) in ((ch.table as Record<string, unknown>).rows as string[][])"
                              :key="ri"
                            >
                              <td v-for="(cv, ci) in rvals" :key="ci">{{ cv }}</td>
                            </tr>
                          </tbody>
                        </table>
                      </div>
                      <div
                        v-for="(sn, sidx) in ((ch.reference_snippets as Array<Record<string, unknown>>) || [])"
                        :key="sidx"
                        class="rag-snippet-box"
                      >
                        <div class="rag-notice-row">
                          <span class="rag-notice">{{ sn.notice }}</span>
                          <CopyActionBtn :text="String(sn.snippet || '')" label="参考片段" />
                        </div>
                        <div class="rag-body">{{ sn.snippet }}</div>
                      </div>
                      <div
                        v-if="blockMediaCandidates(ch).length > 0"
                        class="chap-media-panel"
                      >
                        <div class="chap-media-head">
                          <b>指标绑定功能截图候选（默认不盲插，勾选后导出 .docx 自动居中嵌图）</b>
                          <span v-if="draftHideMedia" class="chap-media-blind-warn">
                            已启用暗标隐图规则：导出时全部配图自动转为纯文字占位
                          </span>
                        </div>
                        <div class="chap-media-list">
                          <div
                            v-for="mc in blockMediaCandidates(ch)"
                            :key="mediaThumbKey(mc)"
                            class="chap-media-item"
                            :class="{ selected: mc.selected && !draftHideMedia }"
                          >
                            <el-checkbox
                              :model-value="Boolean(mc.selected)"
                              :disabled="draftHideMedia"
                              @change="(val: unknown) => toggleMediaCandidateSelection(mc, Boolean(val))"
                            />
                            <div class="chap-media-thumb">
                              <img
                                v-if="chapterMediaThumbs[mediaThumbKey(mc)]"
                                :src="chapterMediaThumbs[mediaThumbKey(mc)]"
                                :alt="mc.caption || mc.filename"
                              />
                              <span v-else class="chap-media-thumb-empty">预览</span>
                            </div>
                            <div class="chap-media-info">
                              <div class="chap-media-title">
                                {{ mc.caption || mc.indicator_name }}
                                <span class="chap-media-ind">（指标：{{ mc.indicator_name }}）</span>
                              </div>
                              <div class="chap-media-sub">
                                <el-tag
                                  size="small"
                                  :type="draftHideMedia ? 'info' : mc.selected ? 'success' : 'warning'"
                                  effect="plain"
                                >
                                  {{ draftHideMedia ? '暗标隐图' : mc.selected ? '已勾选嵌入 Word' : '未选：导出保留 [待人工插图]' }}
                                </el-tag>
                                <span v-for="(ft, fi) in (mc.feature_tags || []).slice(0, 4)" :key="fi" class="chap-media-tag">
                                  {{ ft }}
                                </span>
                              </div>
                            </div>
                          </div>
                        </div>
                      </div>
                    </div>

                    <!-- 0-LLM 兜底评分大纲 -->
                    <div
                      v-for="(tp, tidx) in sectionBlocks(sec, 'scoring_topic')"
                      :key="`tp-${tidx}`"
                      class="topic-card"
                    >
                      <div class="topic-head">
                        <strong>{{ tp.title }}</strong>
                        <div class="topic-head-right">
                          <el-tag size="small" type="warning" effect="plain">{{ tp.score_points }}</el-tag>
                          <CopyActionBtn
                            :text="formatTopicCopyText(tp)"
                            label="评分大纲"
                            btn-text="复制大纲"
                          />
                        </div>
                      </div>
                      <div v-if="tp.tender_quote" class="topic-quote">招标依据：{{ tp.tender_quote }}</div>
                      <ul class="topic-outline">
                        <li v-for="(line, li) in (tp.sub_outline as string[])" :key="li">{{ line }}</li>
                      </ul>
                      <div
                        v-for="(sn, sidx) in ((tp.reference_snippets as Array<Record<string, unknown>>) || [])"
                        :key="sidx"
                        class="rag-snippet-box"
                      >
                        <div class="rag-notice-row">
                          <span class="rag-notice">{{ sn.notice }}</span>
                          <CopyActionBtn :text="String(sn.snippet || '')" label="参考片段" />
                        </div>
                        <div class="rag-body">{{ sn.snippet }}</div>
                      </div>
                      <div
                        v-if="blockMediaCandidates(tp).length > 0"
                        class="chap-media-panel"
                      >
                        <div class="chap-media-head">
                          <b>指标绑定功能截图候选（默认不盲插，勾选后导出 .docx 自动居中嵌图）</b>
                          <span v-if="draftHideMedia" class="chap-media-blind-warn">
                            已启用暗标隐图规则：导出时全部配图自动转为纯文字占位
                          </span>
                        </div>
                        <div class="chap-media-list">
                          <div
                            v-for="mc in blockMediaCandidates(tp)"
                            :key="mediaThumbKey(mc)"
                            class="chap-media-item"
                            :class="{ selected: mc.selected && !draftHideMedia }"
                          >
                            <el-checkbox
                              :model-value="Boolean(mc.selected)"
                              :disabled="draftHideMedia"
                              @change="(val: unknown) => toggleMediaCandidateSelection(mc, Boolean(val))"
                            />
                            <div class="chap-media-thumb">
                              <img
                                v-if="chapterMediaThumbs[mediaThumbKey(mc)]"
                                :src="chapterMediaThumbs[mediaThumbKey(mc)]"
                                :alt="mc.caption || mc.filename"
                              />
                              <span v-else class="chap-media-thumb-empty">预览</span>
                            </div>
                            <div class="chap-media-info">
                              <div class="chap-media-title">
                                {{ mc.caption || mc.indicator_name }}
                                <span class="chap-media-ind">（指标：{{ mc.indicator_name }}）</span>
                              </div>
                              <div class="chap-media-sub">
                                <el-tag
                                  size="small"
                                  :type="draftHideMedia ? 'info' : mc.selected ? 'success' : 'warning'"
                                  effect="plain"
                                >
                                  {{ draftHideMedia ? '暗标隐图' : mc.selected ? '已勾选嵌入 Word' : '未选：导出保留 [待人工插图]' }}
                                </el-tag>
                                <span v-for="(ft, fi) in (mc.feature_tags || []).slice(0, 4)" :key="fi" class="chap-media-tag">
                                  {{ ft }}
                                </span>
                              </div>
                            </div>
                          </div>
                        </div>
                      </div>
                    </div>
                  </template>
                </el-collapse-item>
              </el-collapse>
            </template>
          </el-card>
        </div>
      </el-tab-pane>

      <!-- ── Tab 2: 采纳整改导定稿（Clean 无损修订导出）───────────────── -->
      <el-tab-pane label="采纳整改导定稿（无损修订版）" name="clean">
        <el-card shadow="never" class="setup-card" v-loading="loadingTasks">
          <div class="clean-toolbar">
            <div class="clean-picker">
              <span class="field-label">选择关联的体检任务：</span>
              <el-select
                v-model="cleanTaskId"
                placeholder="请选择已体检任务"
                filterable
                class="clean-task-select"
              >
                <el-option
                  v-for="t in taskList"
                  :key="t.id"
                  :label="`#${t.id} ${t.title}（${t.bid_filename}）`"
                  :value="t.id"
                />
              </el-select>
            </div>
            <el-button
              type="primary"
              class="primary-cta-btn"
              :disabled="!cleanTaskId || cleanIsPdfTask"
              :loading="exportingClean"
              @click="handleExportCleanBid"
            >
              生成并下载 Clean 修订定稿 (.docx)
            </el-button>
          </div>

          <el-alert
            v-if="cleanIsPdfTask"
            type="error"
            :closable="false"
            show-icon
            title="当前任务投标文件为 PDF 格式（PDF 原件受合规与签章完整性保护，禁止自动改写；请在 Word .docx 原件中修改后重新上传体检）"
            class="mt-12"
          />
          <el-alert
            v-else
            type="info"
            :closable="false"
            show-icon
            title="仅对在体检详情点击过「采纳整改」的发现执行安全原位替换，自动清除全文 w:comment 批注标记；大段漏应答若未填替换正文将诚实列入待人工补写清单。"
            class="mt-12"
          />
        </el-card>

        <el-card shadow="never" class="mt-12" v-loading="loadingAccepted">
          <template #header>
            <div class="pane-head">
              <span>已采纳整改项（{{ acceptedFindings.length }} 条）</span>
              <el-button v-if="cleanTaskId" size="small" text @click="loadAcceptedForClean(cleanTaskId)">
                刷新列表
              </el-button>
            </div>
          </template>
          <el-empty
            v-if="acceptedFindings.length === 0"
            description="该任务暂无标为「已采纳整改」的发现（请先在 F2-F4 体检详情页采纳对应问题）"
          />
          <el-table v-else :data="acceptedFindings" border size="small">
            <el-table-column prop="id" label="ID" width="70" />
            <el-table-column prop="code" label="规则代码" width="150" />
            <el-table-column prop="clause_no" label="条款" width="110" />
            <el-table-column label="待替换原文靶标" min-width="220">
              <template #default="{ row }">
                <div class="quote-preview">{{ findOldTargetForFinding(row as BidFindingOut) || '（无明确原文定位，需人工补页）' }}</div>
              </template>
            </el-table-column>
            <el-table-column label="安全替换目标文本（留空则安全计入待人工清单）" min-width="260">
              <template #default="{ row }">
                <el-input
                  v-model="replacementDrafts[(row as BidFindingOut).id]"
                  :placeholder="
                    (row as BidFindingOut).code === 'MISSING_RESPONSE'
                      ? '大段漏应答建议线下补写（可留空安全跳过）'
                      : '输入替换后的准确文本（例如本项目正式名称）'
                  "
                  clearable
                  size="small"
                />
              </template>
            </el-table-column>
          </el-table>
        </el-card>

        <el-card v-if="cleanResult" shadow="never" class="mt-12">
          <template #header>
            <div class="pane-head">
              <span>
                本次无损修订导出回执：已原位替换 {{ cleanResult.applied_count }} 处 ｜ 尚待人工补写 {{ cleanResult.manual_pending_count }} 项
              </span>
              <el-button
                size="small"
                class="btn-download-docx"
                @click="cleanTaskId && reportsApi.downloadCleanBid(cleanTaskId, cleanResult.output_filename)"
              >
                再次下载定稿 Word
              </el-button>
            </div>
          </template>
          <el-table
            v-if="cleanResult.applied_items.length > 0"
            :data="cleanResult.applied_items"
            border
            size="small"
            class="mb-12"
          >
            <el-table-column prop="code" label="已替换规则" width="160" />
            <el-table-column prop="old_text" label="原片段" min-width="200" />
            <el-table-column prop="new_text" label="替换为" min-width="200" />
            <el-table-column prop="occurrences" label="命中次数" width="90" />
          </el-table>

          <div v-if="cleanResult.manual_pending_items.length > 0">
            <div class="field-label">尚待人工补写 / 核对事项清单：</div>
            <el-table :data="cleanResult.manual_pending_items" border size="small">
              <el-table-column prop="code" label="规则代码" width="160" />
              <el-table-column prop="clause_no" label="条款" width="110" />
              <el-table-column prop="reason" label="跳过原因（宁缺毋滥保护）" min-width="220" />
              <el-table-column prop="suggestion" label="整改建议" min-width="220" />
            </el-table>
          </div>
        </el-card>
      </el-tab-pane>

      <!-- ── Tab 3: E53 百页合标智能排版（无损重排）────────────────────── -->
      <el-tab-pane label="百页合标智能排版（无损重排）" name="format">
        <BidReformatPanel :task-list="taskList" />
      </el-tab-pane>
    </el-tabs>

    <!-- ── AI 写作 Skills 管理与 GitHub / Gitee / 本地导入弹窗 ──────────── -->
    <el-dialog
      v-model="skillModalVisible"
      title="AI 标书写作 Skills 管理中心（支持 GitHub / Gitee / 本地导入）"
      width="780px"
      append-to-body
    >
      <el-tabs v-model="skillModalTab">
        <el-tab-pane label="已有 Skills 列表" name="list">
          <div class="skill-modal-bar">
            <el-button type="primary" size="small" @click="resetSkillForm(); skillModalTab = 'edit'">
              + 新建自定义 Skill
            </el-button>
            <el-button size="small" @click="skillModalTab = 'import'">
              从 GitHub / Gitee / 本地文件导入
            </el-button>
          </div>
          <el-table :data="skillList" border size="small">
            <el-table-column prop="name" label="名称" min-width="150" />
            <el-table-column label="所属业务线" width="145">
              <template #default="{ row }">
                <el-tag size="small" :type="bizLineTagType((row as ComposerSkillOut).biz_line)" effect="plain">
                  {{ bizLineLabel((row as ComposerSkillOut).biz_line) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="source_type" label="来源" width="85" />
            <el-table-column label="版式特征" min-width="155">
              <template #default="{ row }">
                <span>
                  {{ (row as ComposerSkillOut).layout_spec.font_zh }} /
                  {{ (row as ComposerSkillOut).layout_spec.cover_style }} /
                  {{ (row as ComposerSkillOut).layout_spec.target_section_words }}字
                </span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="150" align="center">
              <template #default="{ row }">
                <el-button link type="primary" size="small" @click="startEditSkill(row as ComposerSkillOut)">编辑</el-button>
                <el-button link type="danger" size="small" @click="handleDeleteSkill(row as ComposerSkillOut)">删除</el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>

        <el-tab-pane label="新建 / 编辑 Skill" name="edit">
          <el-form label-width="120px" size="small">
            <el-form-item label="Skill 名称" required>
              <el-input v-model="skillForm.name" placeholder="例如：政采医疗信息化高分模板" />
            </el-form-item>
            <el-form-item label="所属业务线">
              <el-select v-model="skillForm.biz_line" style="width: 240px">
                <el-option value="general" label="通用政采（仅挂载通用常见指标）" />
                <el-option value="security" label="网络安全与数据安全（专精+通用）" />
                <el-option value="maas" label="并行科技 MaaS 平台（专精+通用）" />
              </el-select>
            </el-form-item>
            <el-form-item label="适用场景说明">
              <el-input v-model="skillForm.description" placeholder="一句话说明写作风格与版式特点" />
            </el-form-item>
            <el-form-item label="AI 写作规范指令" required>
              <el-input
                v-model="skillForm.writing_instructions"
                type="textarea"
                :rows="5"
                placeholder="定义 AI 写作视角、应答格式、技术侧重与禁止事项…"
              />
            </el-form-item>
            <el-form-item label="样稿快速预填">
              <div class="skill-inline-grid">
                <input
                  ref="skillSampleInputRef"
                  type="file"
                  accept=".docx"
                  style="display: none"
                  @change="handleSampleSkillStyle"
                />
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :loading="samplingSkillStyle"
                  @click="skillSampleInputRef?.click()"
                >
                  从样稿 .docx 吸取样式
                </el-button>
                <span v-if="skillSampleHint" class="tpl-ph-hint">{{ skillSampleHint }}</span>
                <span v-else class="tpl-ph-hint">自动读取样稿正文字体、标题字体、字号、行距与目录并回填下方字段（0 Token）</span>
              </div>
            </el-form-item>
            <el-form-item label="封面与色调">
              <div class="skill-inline-grid">
                <el-select v-model="skillForm.layout_spec.cover_style" style="width: 150px">
                  <el-option value="gov_clean" label="政务公文风 (gov_clean)" />
                  <el-option value="navy_business" label="商务深青风 (navy_business)" />
                  <el-option value="tech_modern" label="现代科技风 (tech_modern)" />
                </el-select>
                <el-select v-model="skillForm.layout_spec.tone" style="width: 140px">
                  <el-option value="formal_gov" label="严谨政采风" />
                  <el-option value="technical_deep" label="深度技术架构风" />
                  <el-option value="concise_direct" label="简洁条文风" />
                </el-select>
              </div>
            </el-form-item>
            <el-form-item label="正文 / 标题字体">
              <div class="skill-inline-grid">
                <el-select v-model="skillForm.layout_spec.font_zh" style="width: 120px" placeholder="正文字体">
                  <el-option value="仿宋" label="仿宋" />
                  <el-option value="宋体" label="宋体" />
                  <el-option value="微软雅黑" label="微软雅黑" />
                  <el-option value="黑体" label="黑体" />
                  <el-option value="楷体" label="楷体" />
                </el-select>
                <el-select v-model="skillForm.layout_spec.heading_font_zh" style="width: 120px" placeholder="标题字体">
                  <el-option value="黑体" label="黑体" />
                  <el-option value="仿宋" label="仿宋" />
                  <el-option value="宋体" label="宋体" />
                  <el-option value="微软雅黑" label="微软雅黑" />
                  <el-option value="楷体" label="楷体" />
                </el-select>
              </div>
            </el-form-item>
            <el-form-item label="字号 / 行距 / 字数">
              <div class="skill-inline-grid">
                <el-input-number v-model="skillForm.layout_spec.font_size_pt" :min="9" :max="16" :step="0.5" />
                <el-input-number v-model="skillForm.layout_spec.line_spacing" :min="1" :max="2.2" :step="0.1" />
                <el-input-number v-model="skillForm.layout_spec.target_section_words" :min="150" :max="2000" :step="50" />
              </div>
            </el-form-item>
            <el-form-item label="版式开关">
              <div class="skill-inline-grid">
                <el-checkbox v-model="skillForm.layout_spec.include_toc">生成 Word 自动目录</el-checkbox>
                <el-checkbox v-model="skillForm.layout_spec.append_checklist_at_end">文末附内部核对附录</el-checkbox>
                <el-checkbox v-model="skillForm.is_default">设为默认 Skill</el-checkbox>
              </div>
            </el-form-item>
          </el-form>
          <div class="action-bar">
            <el-button @click="resetSkillForm">重置</el-button>
            <el-button type="primary" :loading="savingSkill" @click="handleSaveSkill">保存 Skill</el-button>
          </div>
        </el-tab-pane>

        <el-tab-pane label="GitHub / Gitee / 本地导入" name="import">
          <el-alert
            type="info"
            :closable="false"
            show-icon
            title="仅解析纯文本 SKILL.md / JSON 规则（严禁执行任何仓库脚本）。如客户处于无外网内网或未开代理，可直接下方上传本地文件导入。"
            class="mb-12"
          />
          <div class="import-url-row">
            <el-input
              v-model="gitUrlInput"
              placeholder="输入 GitHub / Gitee 链接或 owner/repo（如 owner/repo 或 .../blob/main/SKILL.md）"
              clearable
            />
            <el-button type="primary" :loading="previewingUrl" @click="handlePreviewSkillUrl">
              拉取预览
            </el-button>
          </div>
          <div class="mt-8">
            <el-checkbox v-model="allowGiteeFallback">
              GitHub 不可达或超时时自动优雅降级尝试 Gitee 同路径
            </el-checkbox>
          </div>

          <el-alert
            v-if="urlImportError"
            type="warning"
            :closable="false"
            show-icon
            :title="urlImportError"
            class="mt-12"
          />

          <div v-if="urlPreview" class="preview-box mt-12">
            <div class="pv-head">
              <strong>{{ urlPreview.name }}</strong>
              <el-tag size="small" type="success">来源：{{ urlPreview.fetched_from_provider || urlPreview.source_type }}</el-tag>
            </div>
            <p class="pv-desc">{{ urlPreview.description }}</p>
            <pre class="pv-body">{{ urlPreview.writing_instructions.slice(0, 600) }}</pre>
            <div class="action-bar">
              <el-button type="success" :loading="importingUrl" @click="handleConfirmImportUrl">
                确认导入此 Skill 到工作台
              </el-button>
            </div>
          </div>

          <el-divider>或直接上传本地 Skill 文件（内网离线兜底）</el-divider>
          <div class="local-skill-upload">
            <span>选择本地 <code>SKILL.md</code> / <code>.md</code> / <code>.json</code> 文件一键导入：</span>
            <input type="file" accept=".md,.markdown,.txt,.json" @change="handleLocalSkillFileChange" />
          </div>
        </el-tab-pane>
      </el-tabs>
    </el-dialog>
  </div>
</template>

<style scoped>
/* ── 全页主色统一对齐 main.css (--brand: #1d4ed8) ── */
.composer-page {
  --el-color-primary: var(--brand, #1d4ed8);
  --el-color-primary-light-3: #3b82f6;
  --el-color-primary-light-5: #93c5fd;
  --el-color-primary-light-7: #bfdbfe;
  --el-color-primary-light-8: #dbeafe;
  --el-color-primary-light-9: #eff6ff;
  --el-color-primary-dark-2: var(--brand-hover, #1e40af);
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.page-intro {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: 12px;
  flex-wrap: wrap;
}

.intro-text h2 {
  margin: 0 0 3px;
  font-size: 19px;
  font-weight: 700;
  color: var(--txt-strong, #0b1324);
  letter-spacing: -0.01em;
}

.sub-desc {
  margin: 0;
  font-size: 12.5px;
  color: var(--txt-muted, #64748b);
  line-height: 1.45;
}

.collapse-toggle-btn {
  border-color: var(--border-line, #dce3ec);
  color: var(--txt-sec, #475569);
  background: #ffffff;
}

.collapse-toggle-btn:hover {
  border-color: var(--brand-border, #bfdbfe);
  color: var(--brand, #1d4ed8);
  background: var(--brand-soft, #eff6ff);
}

.composer-tabs :deep(.el-tabs__header) {
  margin-bottom: 12px;
}

.composer-tabs :deep(.el-tabs__item) {
  font-weight: 500;
  color: var(--txt-sec, #475569);
}

.composer-tabs :deep(.el-tabs__item.is-active) {
  font-weight: 600;
  color: var(--brand, #1d4ed8);
}

/* ── 顶部配置面板：去“框套框”，采用统一精工面板 + 浅灰分格 ── */
.setup-panel {
  background: var(--bg-panel, #ffffff);
  border: 1px solid var(--border-line, #dce3ec);
  border-radius: 12px;
  box-shadow: var(--shadow-card, 0 2px 6px rgba(11, 19, 36, 0.04));
  overflow: hidden;
  margin-bottom: 14px;
}

.setup-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.04fr) minmax(0, 0.96fr);
  align-items: stretch;
  background: var(--border-line, #e2e8f0);
  gap: 1px;
}

@media (max-width: 1180px) {
  .setup-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

.setup-col {
  display: flex;
  flex-direction: column;
  background: var(--bg-panel, #ffffff);
  min-width: 0;
}

.cfg-section {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 18px;
  background: var(--bg-panel, #ffffff);
  border-bottom: 1px solid #eef2f6;
  transition: background-color 0.15s ease;
}

.cfg-section:last-child {
  border-bottom: none;
}

.cfg-section-fill {
  flex: 1;
}

.cfg-section.is-danger {
  background: #fffcfc;
}

.cfg-sec-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-height: 26px;
}

.cfg-step {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 1px 6px;
  border-radius: 5px;
  background: var(--brand-soft, #eff6ff);
  border: 1px solid #dbeafe;
  color: var(--brand, #1d4ed8);
  font-family: "JetBrains Mono", Consolas, monospace;
  font-size: 11px;
  font-weight: 700;
  line-height: 1.5;
  flex-shrink: 0;
}

.cfg-section.is-danger .cfg-step {
  background: var(--sev-error-bg, #fef2f2);
  border-color: var(--sev-error-border, #fecaca);
  color: var(--sev-error, #dc2626);
}

.cfg-sec-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--txt-strong, #0b1324);
}

.cfg-head-extra {
  margin-left: auto;
}

/* ── 现代 SaaS 浅灰轨道分段控件（消除满屏亮蓝块） ── */
.seg-group {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border-radius: 7px;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
  gap: 2px;
}

.seg-group :deep(.el-radio-button__inner) {
  border: none !important;
  background: transparent;
  color: #475569;
  font-weight: 500;
  font-size: 12px;
  padding: 4px 10px;
  border-radius: 5px !important;
  box-shadow: none !important;
  transition: color 0.15s, background-color 0.15s, box-shadow 0.15s;
}

.seg-group :deep(.el-radio-button__inner:hover) {
  color: #0f172a;
}

.seg-group :deep(.el-radio-button__original-radio:checked + .el-radio-button__inner) {
  background: #ffffff !important;
  color: var(--txt-strong, #0b1324) !important;
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08), 0 0 0 1px rgba(15, 23, 42, 0.04) !important;
}

/* ── 文件选择区（克制蓝灰质感，不再扎眼跳绿） ── */
.file-drop {
  display: flex;
  align-items: center;
  gap: 11px;
  padding: 10px 13px;
  border: 1px dashed #cbd5e1;
  border-radius: 8px;
  background: #f8fafc;
  cursor: pointer;
  transition: border-color 0.15s, background-color 0.15s;
}

.file-drop:hover {
  border-color: var(--brand, #1d4ed8);
  background: #f4f7ff;
}

.file-drop.picked {
  border-style: solid;
  border-color: #c7d7f4;
  background: #f5f8ff;
}

.file-drop-sm {
  padding: 8px 11px;
}

.file-drop-input {
  display: none;
}

.file-drop-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 6px;
  background: #e2e8f0;
  color: #334155;
  font-size: 14px;
  font-weight: 700;
  flex-shrink: 0;
}

.file-drop.picked .file-drop-icon {
  background: var(--brand, #1d4ed8);
  color: #ffffff;
}

.file-drop-text {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.file-drop-text strong {
  font-size: 13px;
  color: var(--txt-strong, #0b1324);
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-drop-text small {
  font-size: 11.5px;
  color: var(--txt-muted, #64748b);
}

.row-inputs {
  display: flex;
  gap: 8px;
  align-items: center;
}

.pkg-input {
  width: 114px;
  flex-shrink: 0;
}

/* ── 两列并排可选卡片（节省高度且配平左右双栏） ── */
.option-cards {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  align-items: stretch;
  width: 100%;
}

@media (max-width: 680px) {
  .option-cards {
    grid-template-columns: minmax(0, 1fr);
  }
}

.option-cards :deep(.el-radio) {
  height: auto;
  margin-right: 0;
  padding: 9px 11px;
  border-radius: 8px;
  border: 1px solid #e2e8f0;
  background: #fafbfd;
  align-items: flex-start;
  white-space: normal;
  transition: border-color 0.15s, background-color 0.15s, box-shadow 0.15s;
}

.option-cards :deep(.el-radio:hover) {
  border-color: #cbd5e1;
  background: #ffffff;
}

.option-cards :deep(.el-radio.is-checked) {
  border-color: var(--brand, #1d4ed8);
  background: #f5f8ff;
  box-shadow: 0 0 0 1px rgba(29, 78, 216, 0.12);
}

.cfg-section.is-danger .option-cards :deep(.el-radio.is-checked) {
  border-color: var(--sev-error, #dc2626);
  background: #fef2f2;
  box-shadow: 0 0 0 1px rgba(220, 38, 38, 0.1);
}

.option-cards :deep(.el-radio__input) {
  margin-top: 2px;
}

.option-cards :deep(.el-radio__label) {
  display: flex;
  flex-direction: column;
  gap: 2px;
  line-height: 1.4;
  padding-left: 7px;
}

.radio-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--txt-strong, #0b1324);
}

.radio-desc {
  font-size: 11.5px;
  color: var(--txt-muted, #64748b);
  font-weight: 400;
}

/* ── Skill 摘要与开关分组 ── */
.skill-summary-line {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 11px;
  border-radius: 7px;
  background: #f8fafc;
  border: 1px solid #e6ebf2;
}

.skill-summary-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.skill-spec-inline {
  font-size: 11.5px;
  color: var(--txt-muted, #64748b);
  font-family: "JetBrains Mono", Consolas, monospace;
}

.skill-desc-text {
  font-size: 12px;
  color: var(--txt-sec, #475569);
  line-height: 1.45;
}

.skill-opt-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  width: 100%;
}

.toggle-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 2px;
}

.opt-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-height: 24px;
}

.ind-switch-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--txt-body, #1e293b);
}

/* ── 底部操作条 ── */
.setup-footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding: 11px 18px;
  background: #f8fafc;
  border-top: 1px solid #e6ebf2;
}

.setup-panel.collapsed .setup-footer {
  border-top: none;
}

.summary-chips {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

.sum-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--txt-muted, #64748b);
  margin-right: 2px;
}

.sum-chip {
  padding: 2px 9px;
  border-radius: 6px;
  border: 1px solid #e2e8f0;
  background: #ffffff;
  font-size: 12px;
  color: #334155;
}

.sum-chip.on {
  border-color: #c7d7f4;
  background: #eff6ff;
  color: var(--brand, #1d4ed8);
  font-weight: 500;
}

.sum-chip.danger {
  border-color: var(--sev-error-border, #fecaca);
  background: var(--sev-error-bg, #fef2f2);
  color: var(--sev-error, #dc2626);
  font-weight: 500;
}

.footer-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.option-cards.is-stretched {
  flex: 1;
}

.option-cards.is-stretched :deep(.el-radio) {
  padding: 12px 13px;
}

.primary-cta-btn {
  font-weight: 600;
  padding-left: 18px;
  padding-right: 18px;
  border-radius: 8px;
}

/* ── 中性微胶囊（替代详情区彩虹标签墙） ── */
.meta-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 5px;
  font-size: 11.5px;
  font-weight: 500;
  line-height: 1.45;
  background: #f1f5f9;
  color: #334155;
  border: 1px solid #e2e8f0;
  white-space: nowrap;
}

.meta-pill.is-brand {
  background: #eff6ff;
  color: var(--brand, #1d4ed8);
  border-color: #dbeafe;
}

.meta-pill.is-ok {
  background: #ecfdf5;
  color: #047857;
  border-color: #a7f3d0;
}

.meta-pill.is-warn {
  background: #fffbeb;
  color: #b45309;
  border-color: #fde68a;
}

.meta-pill.is-danger {
  background: #fef2f2;
  color: #b91c1c;
  border-color: #fecaca;
}

/* ── 工作区拆分：左侧草稿箱 + 右侧蓝图预览 ── */
.workspace-split {
  display: grid;
  grid-template-columns: 280px minmax(0, 1fr);
  gap: 14px;
  align-items: start;
}

@media (max-width: 960px) {
  .workspace-split {
    grid-template-columns: minmax(0, 1fr);
  }
}

.history-pane,
.detail-pane,
.setup-card {
  border: 1px solid var(--border-line, #dce3ec);
  border-radius: 12px;
  box-shadow: var(--shadow-card, 0 2px 6px rgba(11, 19, 36, 0.04));
}

.history-pane {
  max-height: 76vh;
  overflow-y: auto;
}

.pane-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--txt-strong, #0b1324);
}

.count-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 20px;
  height: 18px;
  padding: 0 6px;
  margin-left: 4px;
  border-radius: 9px;
  background: #f1f5f9;
  color: var(--txt-sec, #475569);
  font-style: normal;
  font-size: 11.5px;
  font-weight: 600;
}

.draft-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.draft-item {
  padding: 10px 12px;
  border: 1px solid #e6ebf2;
  border-left: 3px solid transparent;
  border-radius: 8px;
  background: #ffffff;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.draft-item:hover {
  border-color: #cbd5e1;
  background: #f8fafc;
}

.draft-item.active {
  border-color: #c7d7f4;
  border-left-color: var(--brand, #1d4ed8);
  background: #f5f8ff;
}

.draft-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--txt-strong, #0b1324);
  margin-bottom: 6px;
  line-height: 1.4;
  word-break: break-word;
}

.draft-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 11.5px;
  color: var(--txt-muted, #64748b);
  margin-bottom: 6px;
}

.draft-skill-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.status-dot-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  font-weight: 600;
  white-space: nowrap;
}

.status-dot-pill::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

.status-dot-pill.is-done {
  color: #059669;
}

.status-dot-pill.is-running {
  color: #d97706;
}

.status-dot-pill.is-failed {
  color: #dc2626;
}

.draft-flags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-bottom: 6px;
}

.draft-actions {
  display: flex;
  gap: 10px;
  padding-top: 4px;
  border-top: 1px dashed #e6ebf2;
}

/* ── 右侧详情头部与收敛后的横幅条 ── */
.bp-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 14px;
  padding-bottom: 14px;
  margin-bottom: 12px;
  border-bottom: 1px solid #eef2f6;
}

.bp-header-main {
  min-width: 0;
}

.bp-header h3 {
  margin: 0 0 5px;
  font-size: 17px;
  font-weight: 700;
  color: var(--txt-strong, #0b1324);
}

.bp-sub {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
  color: var(--txt-muted, #64748b);
}

.bp-sep {
  color: #cbd5e1;
}

.bp-sub-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

/* 克制深炭灰下载主按钮，避免亮绿与亮蓝撞色 */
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

/* 统一轻边框语义条（替代整块蓝底/黄底叠加） */
.info-strip {
  margin-bottom: 10px;
  padding: 9px 13px;
  border-radius: 8px;
  border: 1px solid #e2e8f0;
  border-left-width: 3px;
  background: #ffffff;
}

.info-strip.is-info {
  border-left-color: var(--brand, #1d4ed8);
}

.info-strip.is-warn {
  border-left-color: #d97706;
  background: #fffdf9;
}

.strip-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.strip-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12.5px;
  color: var(--txt-strong, #0b1324);
}

.strip-sub {
  font-size: 12px;
  color: var(--txt-muted, #64748b);
}

.strip-body {
  margin-top: 10px;
}

.mc-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 12.5px;
  color: var(--txt-strong, #0b1324);
}

.mc-stat {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 8px;
  border-radius: 5px;
  background: #f1f5f9;
  color: #475569;
  font-size: 11.5px;
}

.mc-stat b {
  font-family: "JetBrains Mono", Consolas, monospace;
}

.mc-stat.is-danger {
  background: #fef2f2;
  color: #b91c1c;
}

.mc-stat.is-warn {
  background: #fff7ed;
  color: #c2410c;
}

/* ── 辅助面板与章节样式 ── */
.indicator-preview-box {
  padding: 10px 12px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #fafbfd;
}

.ind-pv-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
  font-size: 13px;
  color: var(--txt-strong, #0b1324);
}

.ind-score-summary {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin-bottom: 8px;
}

.ind-sub-title {
  font-size: 12px;
  font-weight: 600;
  color: #334155;
  margin-bottom: 4px;
}

.ind-score-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: #334155;
}

.ind-weight {
  font-weight: 600;
  color: var(--brand, #1d4ed8);
}

.ind-focus {
  color: #475569;
}

.ind-cell-text {
  font-size: 12px;
  color: #334155;
  line-height: 1.45;
}

.ind-tip-line {
  margin-top: 3px;
  color: #047857;
}

.ind-empty-note {
  font-size: 12px;
  color: var(--txt-muted, #64748b);
  padding: 6px 0;
}

.knowledge-box {
  padding: 8px 10px;
  border: 1px dashed #cbd5e1;
  border-radius: 8px;
  background: #f8fafc;
}

.kb-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.action-bar {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: auto;
}

.async-status-card {
  padding: 20px;
  border: 1px solid #bfdbfe;
  background: #f5f8ff;
  border-radius: 10px;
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
  color: var(--txt-strong, #0b1324);
}

.async-sub {
  margin: 0;
  font-size: 13px;
  color: var(--brand-hover, #1e40af);
}

.sec-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
}

.sec-highlighted {
  outline: 2px solid #f59e0b;
  border-radius: 6px;
}

.highlight-manual-text {
  background-color: #fef3c7;
  color: #b91c1c;
  padding: 1px 4px;
  border-radius: 3px;
  font-weight: 600;
}

.bp-para {
  margin: 10px 0 0;
  font-size: 13px;
  line-height: 1.6;
}

.bp-slot-tip {
  margin: 0 0 10px;
  font-size: 12px;
  color: #475569;
  background: #f8fafc;
  padding: 7px 10px;
  border-radius: 6px;
  border-left: 3px solid var(--brand, #1d4ed8);
}

.ai-chapter-card,
.topic-card {
  padding: 12px 14px;
  border: 1px solid #e6ebf2;
  border-radius: 8px;
  margin-bottom: 12px;
  background: #ffffff;
}

.topic-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 6px;
}

.topic-head-right {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.topic-quote {
  font-size: 12px;
  color: #475569;
  margin-bottom: 8px;
}

.ai-para {
  margin: 6px 0;
  font-size: 13px;
  line-height: 1.7;
  color: var(--txt-strong, #0b1324);
  text-indent: 2em;
}

.ai-table-wrap {
  margin: 10px 0;
}

.ai-table-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--txt-body, #1e293b);
  margin-bottom: 4px;
}

.mini-grid-tbl {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}

.mini-grid-tbl th,
.mini-grid-tbl td {
  border: 1px solid #dce3ec;
  padding: 5px 8px;
  text-align: left;
}

.mini-grid-tbl th {
  background: #f8fafc;
  font-weight: 600;
}

.topic-outline {
  margin: 0 0 8px;
  padding-left: 18px;
  font-size: 13px;
  color: var(--txt-body, #1e293b);
}

.rag-snippet-box {
  background: #f8fafc;
  border-left: 3px solid #d97706;
  padding: 8px 10px;
  margin-top: 6px;
  font-size: 12px;
  border-radius: 0 6px 6px 0;
}

.rag-notice-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 4px;
}

.rag-notice {
  color: #b45309;
  font-weight: 600;
}

.rag-body {
  color: #334155;
  white-space: pre-wrap;
}

.field-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--txt-body, #1e293b);
}

.clean-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}

.clean-picker {
  display: flex;
  align-items: center;
  gap: 8px;
}

.quote-preview {
  font-size: 12px;
  color: #334155;
  white-space: pre-wrap;
}

.skill-modal-bar {
  display: flex;
  gap: 8px;
  margin-bottom: 10px;
}

.skill-inline-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

.import-url-row {
  display: flex;
  gap: 8px;
}

.preview-box {
  padding: 12px;
  border: 1px solid #dce3ec;
  border-radius: 8px;
  background: #f8fafc;
}

.pv-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}

.pv-desc {
  margin: 0 0 6px;
  font-size: 12.5px;
  color: #475569;
}

.pv-body {
  margin: 0 0 10px;
  font-size: 12px;
  color: var(--txt-strong, #0b1324);
  white-space: pre-wrap;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  padding: 8px;
  border-radius: 6px;
  max-height: 180px;
  overflow-y: auto;
}

.local-skill-upload {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 13px;
}

.mb-8 {
  margin-bottom: 8px;
}

.mb-12 {
  margin-bottom: 12px;
}

.mt-8 {
  margin-top: 8px;
}

.mt-12 {
  margin-top: 12px;
}

.bmb-panel {
  margin-top: 4px;
  padding-top: 8px;
  border-top: 1px dashed #fca5a5;
}

.bmb-sub-title {
  font-size: 12px;
  color: #475569;
  margin-bottom: 4px;
}

.bmb-checks {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
}

.bmb-custom-row {
  margin-top: 8px;
  display: flex;
  align-items: center;
  gap: 8px;
}

.bmb-custom-tags {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

/* ── 单章专项补写与篇幅/表格密度 ── */
.wps-section-target-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 9px 11px;
  border-radius: 8px;
  border: 1px dashed #bfdbfe;
  background: #f5f8ff;
}

.wps-quick-topics {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}

.wps-qt-label {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--brand-hover, #1e40af);
  margin-right: 2px;
}

.wps-topic-chip {
  padding: 2px 8px;
  border-radius: 5px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 11.5px;
  cursor: pointer;
  transition: all 0.15s;
}

.wps-topic-chip:hover {
  border-color: var(--brand, #1d4ed8);
  color: var(--brand, #1d4ed8);
}

.wps-topic-chip.active {
  background: var(--brand, #1d4ed8);
  border-color: var(--brand, #1d4ed8);
  color: #ffffff;
}

.wps-density-grid {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.wps-density-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.wps-d-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--txt-sec, #475569);
  min-width: 52px;
}

/* ── E46 企业 Word 母版套打区 ── */
.tpl-head-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.tpl-meta-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  border-radius: 7px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.tpl-meta-row,
.tpl-ph-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.tpl-ph-lbl,
.tpl-ph-hint {
  font-size: 11.5px;
  color: var(--txt-muted, #64748b);
  line-height: 1.45;
}

.tpl-ph-hint code {
  font-family: "JetBrains Mono", Consolas, monospace;
  font-size: 11px;
  padding: 0 3px;
  border-radius: 3px;
  background: #f1f5f9;
  color: #334155;
}

.tpl-mode-switch {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border-radius: 6px;
  background: #e2e8f0;
  gap: 2px;
}

.tpl-mode-btn {
  border: none;
  background: transparent;
  color: #475569;
  font-size: 11.5px;
  font-weight: 500;
  padding: 2px 8px;
  border-radius: 5px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.tpl-mode-btn.active {
  background: #ffffff;
  color: var(--brand, #1d4ed8);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.tpl-mode-btn:disabled {
  opacity: 0.48;
  cursor: not-allowed;
}

.tpl-style-summary {
  font-size: 12px;
  color: #1e293b;
  font-weight: 500;
  line-height: 1.45;
  padding: 4px 7px;
  border-radius: 5px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
}

.tpl-help-toggle {
  border: none;
  background: transparent;
  color: var(--brand, #1d4ed8);
  font-size: 11.5px;
  cursor: pointer;
  padding: 0 2px;
  margin-left: 4px;
  text-decoration: underline;
}

.tpl-help-drawer {
  margin-top: 6px;
  padding: 7px 9px;
  border-radius: 6px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.clean-task-select {
  width: 380px;
  max-width: 100%;
}

.bp-header-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.dev-target-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
}

.dev-pageref-hint {
  font-size: 11px;
  color: var(--txt-muted, #64748b);
}

.dev-pageref-miss {
  font-size: 12px;
  color: #94a3b8;
}

.chap-media-panel {
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: 7px;
  background: #f8fafc;
  border: 1px dashed #cbd5e1;
}

.chap-media-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
  color: #1e293b;
  margin-bottom: 8px;
}

.chap-media-blind-warn {
  font-size: 11.5px;
  color: #b45309;
  font-weight: 600;
}

.chap-media-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.chap-media-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 10px;
  border-radius: 6px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
}

.chap-media-item.selected {
  border-color: #16a34a;
  background: #f0fdf4;
}

.chap-media-thumb {
  width: 56px;
  height: 44px;
  flex-shrink: 0;
  border-radius: 4px;
  overflow: hidden;
  border: 1px solid #e2e8f0;
  background: #f1f5f9;
  display: flex;
  align-items: center;
  justify-content: center;
}

.chap-media-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.chap-media-thumb-empty {
  font-size: 11px;
  color: #64748b;
}

.chap-media-info {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.chap-media-title {
  font-size: 12.5px;
  font-weight: 600;
  color: #0f172a;
}

.chap-media-ind {
  font-size: 11.5px;
  font-weight: 400;
  color: #64748b;
}

.chap-media-sub {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.chap-media-tag {
  padding: 1px 6px;
  border-radius: 4px;
  background: #f1f5f9;
  color: #475569;
  font-size: 11px;
}

@media (max-width: 768px) {
  .setup-footer {
    flex-direction: column;
    align-items: stretch;
  }

  .footer-actions {
    width: 100%;
    flex-wrap: wrap;
    justify-content: flex-start;
  }

  .footer-actions :deep(.el-button),
  .primary-cta-btn {
    margin-left: 0;
    width: 100%;
    max-width: 100%;
    white-space: normal;
    height: auto;
    line-height: 1.35;
    padding-top: 8px;
    padding-bottom: 8px;
  }

  .clean-picker {
    width: 100%;
    flex-wrap: wrap;
  }

  .clean-task-select {
    width: 100%;
  }

  .import-url-row {
    flex-direction: column;
  }

  .ai-para {
    text-indent: 1em;
  }
}
</style>
