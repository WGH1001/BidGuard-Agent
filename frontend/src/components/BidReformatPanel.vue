<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index'
import { ElMessageBox } from 'element-plus/es/components/message-box/index'
import { composerApi } from '@/api'
import type {
  BidTaskOut,
  DocLayoutSpec,
  FormatEvidenceItemOut,
  FormatJobOut,
  FormatPresetOut,
  FormatSampleEvidenceItemOut,
} from '@/api/types'

defineOptions({ name: 'BidReformatPanel' })

const props = withDefaults(
  defineProps<{
    taskList?: BidTaskOut[]
  }>(),
  {
    taskList: () => [],
  },
)

const FONT_OPTIONS = [
  '仿宋',
  '仿宋_GB2312',
  '宋体',
  '黑体',
  '楷体',
  '楷体_GB2312',
  '微软雅黑',
  '思源黑体',
]

const loadingPresets = ref(false)
const presets = ref<FormatPresetOut[]>([])
const cnSizeHints = ref<Record<string, number>>({})
const selectedPresetId = ref('gov_standard')
const editableSpec = ref<DocLayoutSpec | null>(null)

const tenderSource = ref<'upload' | 'task'>('upload')
const tenderExtractFile = ref<File | null>(null)
const selectedTaskId = ref<number | undefined>(undefined)
const useAiExtract = ref(true)
const extractingSpec = ref(false)
const extractionMode = ref<string>('')
const matchedWindowCount = ref(0)
const evidenceItems = ref<FormatEvidenceItemOut[]>([])

const samplingStyle = ref(false)
const sampleStyleInputRef = ref<HTMLInputElement | null>(null)
const sampleStyleSource = ref('')
const sampleStyleEvidence = ref<FormatSampleEvidenceItemOut[]>([])
const sampleStyleWarnings = ref<string[]>([])
const sampleHasHeaderFooter = ref(false)

const bidDocxFile = ref<File | null>(null)
const applyingFormat = ref(false)
const loadingJobs = ref(false)
const formatJobs = ref<FormatJobOut[]>([])
const activeJob = ref<FormatJobOut | null>(null)

const activePresetMeta = computed<FormatPresetOut | null>(() => {
  return presets.value.find((p) => p.preset_id === selectedPresetId.value) || null
})

function cloneSpec(raw: DocLayoutSpec): DocLayoutSpec {
  return JSON.parse(JSON.stringify(raw)) as DocLayoutSpec
}

async function loadPresets(): Promise<void> {
  loadingPresets.value = true
  try {
    const res = await composerApi.getFormatPresets()
    presets.value = res.presets || []
    cnSizeHints.value = res.cn_font_size_pt_map || {}
    if (!editableSpec.value && presets.value.length > 0) {
      const def =
        presets.value.find((p) => p.preset_id === selectedPresetId.value) || presets.value[0]
      selectedPresetId.value = def.preset_id
      editableSpec.value = cloneSpec(def.spec)
    }
  } finally {
    loadingPresets.value = false
  }
}

async function loadJobs(autoSelectLatest = false): Promise<void> {
  loadingJobs.value = true
  try {
    const res = await composerApi.listFormatJobs()
    formatJobs.value = res.items || []
    if (autoSelectLatest && !activeJob.value && formatJobs.value.length > 0) {
      activeJob.value = formatJobs.value[0]
    }
  } finally {
    loadingJobs.value = false
  }
}

function handlePresetChange(presetId: string): void {
  const hit = presets.value.find((p) => p.preset_id === presetId)
  if (!hit) return
  editableSpec.value = cloneSpec(hit.spec)
  extractionMode.value = ''
  evidenceItems.value = []
  sampleStyleSource.value = ''
  sampleStyleEvidence.value = []
  sampleStyleWarnings.value = []
  sampleHasHeaderFooter.value = false
}

function handleTenderExtractFileChange(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = ''
  if (!f) return
  const low = f.name.toLowerCase()
  if (!low.endsWith('.docx') && !low.endsWith('.pdf') && !low.endsWith('.txt')) {
    ElMessage.warning('规范抽取支持 .docx / .pdf / .txt 招标文件')
    return
  }
  tenderExtractFile.value = f
}

function handleBidDocxFileChange(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = ''
  if (!f) return
  if (!f.name.toLowerCase().endsWith('.docx')) {
    ElMessage.warning('无损排版仅支持上传 Word .docx 合标文件（不支持 .pdf）')
    return
  }
  if (f.size > 100 * 1024 * 1024) {
    ElMessage.warning('待排版文件大小不能超过 100MB')
    return
  }
  bidDocxFile.value = f
}

async function handleSampleStyleFileChange(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = ''
  if (!f) return
  if (!f.name.toLowerCase().endsWith('.docx')) {
    ElMessage.warning('样稿样式吸取仅支持 Word .docx 文件')
    return
  }
  if (f.size > 100 * 1024 * 1024) {
    ElMessage.warning('样稿文件大小不能超过 100MB')
    return
  }
  samplingStyle.value = true
  try {
    const res = await composerApi.sampleFormatStyle({
      sampleFile: f,
      basePreset: selectedPresetId.value,
    })
    selectedPresetId.value = res.preset_id
    editableSpec.value = cloneSpec(res.spec)
    extractionMode.value = 'sample_docx'
    evidenceItems.value = []
    sampleStyleSource.value = res.source_filename
    sampleStyleEvidence.value = res.evidence || []
    sampleStyleWarnings.value = res.stats?.warnings || []
    sampleHasHeaderFooter.value = Boolean(res.has_header_footer)
    ElMessage.success(
      `已从样稿吸取样式（正文 ${res.stats?.body_samples || 0} 段 / 表格 ${res.stats?.table_samples || 0} 格），请核对微调`,
    )
  } finally {
    samplingStyle.value = false
  }
}

function sampleConfTagType(conf: string): 'success' | 'warning' | 'info' {
  if (conf === 'high') return 'success'
  if (conf === 'medium' || conf === 'low') return 'warning'
  return 'info'
}

function sampleConfLabel(conf: string): string {
  if (conf === 'high') return '高置信'
  if (conf === 'medium') return '中置信'
  if (conf === 'low') return '低置信'
  return '预设回退'
}

async function handleExtractFromTender(): Promise<void> {
  if (extractingSpec.value) return
  if (tenderSource.value === 'upload' && !tenderExtractFile.value) {
    ElMessage.warning('请先选择招标文件（.docx / .pdf / .txt）')
    return
  }
  if (tenderSource.value === 'task' && !selectedTaskId.value) {
    ElMessage.warning('请先选择已有体检任务')
    return
  }
  extractingSpec.value = true
  try {
    const res = await composerApi.extractFormatSpec({
      tenderFile: tenderSource.value === 'upload' ? tenderExtractFile.value : null,
      taskId: tenderSource.value === 'task' ? selectedTaskId.value : null,
      basePreset: selectedPresetId.value,
      useAi: useAiExtract.value,
    })
    selectedPresetId.value = res.preset_id
    editableSpec.value = cloneSpec(res.spec)
    extractionMode.value = res.extraction_mode
    matchedWindowCount.value = res.matched_window_count || 0
    evidenceItems.value = res.evidence_items || []
    if (res.extraction_mode === 'preset_fallback') {
      ElMessage.info('该招标文件未约定明确字号/边距，已回退国标/所选预设参数，可在下方微调')
    } else {
      ElMessage.success(`已从招标文件提取 ${evidenceItems.value.length} 项格式依据并加载可编辑规范`)
    }
  } finally {
    extractingSpec.value = false
  }
}

async function handleApplyFormat(): Promise<void> {
  if (applyingFormat.value) return
  if (!bidDocxFile.value) {
    ElMessage.warning('请先上传需要重排的百页合标 .docx 文件')
    return
  }
  applyingFormat.value = true
  try {
    const job = await composerApi.applyFormatReformat({
      bidFile: bidDocxFile.value,
      spec: editableSpec.value,
      basePreset: selectedPresetId.value,
    })
    activeJob.value = job
    await loadJobs(false)
    if (job.audit_report.integrity_check.passed) {
      ElMessage.success(`排版重排完成（耗时 ${job.elapsed_ms} ms），正文/图片/表格 100% 守恒！`)
    } else {
      ElMessage.warning('排版重排已完成，请注意核查审计报告中的提示信息')
    }
  } finally {
    applyingFormat.value = false
  }
}

async function handleDownloadJob(job: FormatJobOut): Promise<void> {
  await composerApi.downloadFormatJob(job.job_id, job.output_filename)
  ElMessage.success(`已下载《${job.output_filename}》`)
}

async function handleDeleteJob(job: FormatJobOut): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `确认删除排版作业「${job.output_filename}」及服务器暂存副本吗？`,
      '确认清理排版副本',
      { type: 'warning', confirmButtonText: '确认清理', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  await composerApi.deleteFormatJob(job.job_id)
  if (activeJob.value?.job_id === job.job_id) {
    activeJob.value = null
  }
  ElMessage.success('排版副本已删除')
  await loadJobs(true)
}

function formatSizeMb(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 KB'
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
  return `${Math.max(1, Math.round(bytes / 1024))} KB`
}

onMounted(async () => {
  await Promise.all([loadPresets(), loadJobs(true)])
})
</script>

<template>
  <div class="reformat-panel">
    <el-alert
      type="info"
      :closable="false"
      show-icon
      class="mb-12"
      title="百页合标动态无损排版：上传的原件逐字节保留、严禁 LLM 改写正文，自动跳过保护封面/横向节/全页图/w:numPr 自动编号/PAGEREF 书签域，默认隔离正文与宽表字号并导出全新规范副本（临时作业 24h 后自动清理）。"
    />

    <div class="fmt-grid">
      <!-- 左栏：阶段 A 规范来源与参数确认 -->
      <el-card shadow="never" class="fmt-card" v-loading="loadingPresets">
        <template #header>
          <div class="fmt-card-head">
            <span>① 确定排版规范（国标预设 / 招标文件抽取）</span>
            <el-tag v-if="extractionMode" size="small" :type="extractionMode === 'preset_fallback' ? 'info' : 'success'">
              {{
                extractionMode === 'tender_llm'
                  ? '招标 AI+溯源匹配'
                  : extractionMode === 'tender_regex'
                    ? '招标规则提取'
                    : extractionMode === 'sample_docx'
                      ? '样稿 XML 吸取'
                      : '国标/预设兜底'
              }}
            </el-tag>
          </div>
        </template>

        <div class="fmt-section">
          <div class="fmt-row-label">基础预设模板</div>
          <el-select
            v-model="selectedPresetId"
            style="width: 100%"
            @change="handlePresetChange"
          >
            <el-option
              v-for="p in presets"
              :key="p.preset_id"
              :label="p.preset_name"
              :value="p.preset_id"
            />
          </el-select>
          <div v-if="activePresetMeta?.description" class="fmt-hint mt-4">
            {{ activePresetMeta.description }}
          </div>
        </div>

        <div class="fmt-extract-box">
          <div class="fmt-extract-top">
            <span class="fmt-row-label">从招标文件自动提取格式要求（可选）</span>
            <el-radio-group v-model="tenderSource" size="small">
              <el-radio-button value="upload">上传招标书</el-radio-button>
              <el-radio-button value="task">复用体检任务</el-radio-button>
            </el-radio-group>
          </div>
          <div v-if="tenderSource === 'upload'" class="fmt-file-row">
            <label class="fmt-file-btn">
              <input
                type="file"
                accept=".docx,.pdf,.txt"
                style="display: none"
                @change="handleTenderExtractFileChange"
              />
              <span>{{ tenderExtractFile ? tenderExtractFile.name : '选择 .docx / .pdf 招标文件…' }}</span>
            </label>
          </div>
          <el-select
            v-else
            v-model="selectedTaskId"
            placeholder="选择关联体检任务"
            filterable
            style="width: 100%"
          >
            <el-option
              v-for="t in props.taskList"
              :key="t.id"
              :label="`#${t.id} ${t.title}（${t.tender_filename}）`"
              :value="t.id"
            />
          </el-select>
          <div class="fmt-extract-actions">
            <el-checkbox v-model="useAiExtract">辅以局部窗口 AI 校验（过 verify_quote）</el-checkbox>
            <el-button
              size="small"
              type="primary"
              plain
              :loading="extractingSpec"
              @click="handleExtractFromTender"
            >
              抽取规范并预填
            </el-button>
          </div>

          <div v-if="evidenceItems.length > 0" class="fmt-evidence-box">
            <div class="fmt-ev-title">招标格式原文溯源（命中 {{ matchedWindowCount }} 处局部窗口 · 已核验 {{ evidenceItems.length }} 项）：</div>
            <div v-for="(ev, idx) in evidenceItems" :key="idx" class="fmt-ev-item">
              <el-tag size="small" type="success">{{ ev.summary }}</el-tag>
              <span class="fmt-ev-quote">{{ ev.quote }}</span>
            </div>
          </div>
        </div>

        <div class="fmt-extract-box">
          <div class="fmt-extract-top">
            <span class="fmt-row-label">或从写好的标书样稿吸取真实样式（.docx）</span>
            <input
              ref="sampleStyleInputRef"
              type="file"
              accept=".docx"
              style="display: none"
              @change="handleSampleStyleFileChange"
            />
            <el-button
              size="small"
              type="primary"
              plain
              :loading="samplingStyle"
              @click="sampleStyleInputRef?.click()"
            >
              上传样稿并吸取
            </el-button>
          </div>
          <div class="fmt-hint">
            0-Token 直接读取样稿 XML 实际字体、字号、行距、首行缩进、页边距与 H1～H4 样式（穿透样式继承与 Theme）；默认不覆写新项目页眉页脚。
          </div>
          <div v-if="sampleStyleEvidence.length > 0" class="fmt-evidence-box">
            <div class="fmt-ev-title">
              样稿「{{ sampleStyleSource }}」样式采样依据{{ sampleHasHeaderFooter ? '（检测到样稿含页眉/页脚，出于安全未自动启用覆写）' : '' }}：
            </div>
            <div v-for="(ev, idx) in sampleStyleEvidence" :key="`${ev.field}-${idx}`" class="fmt-ev-item">
              <el-tag size="small" :type="sampleConfTagType(ev.confidence)">
                {{ sampleConfLabel(ev.confidence) }} · {{ ev.sample_count }}
              </el-tag>
              <span class="fmt-ev-quote">{{ ev.summary }}</span>
            </div>
            <div v-for="(wMsg, wi) in sampleStyleWarnings" :key="wi" class="fmt-hint">
              提示：{{ wMsg }}
            </div>
          </div>
        </div>

        <!-- 参数可编辑表单 -->
        <div v-if="editableSpec" class="fmt-spec-form">
          <div class="fmt-group-title">页面边距（A4 · 单位 mm）</div>
          <div class="fmt-4col">
            <div><small>上边距</small><el-input-number v-model="editableSpec.margins_mm.top" :min="10" :max="45" :step="1" size="small" controls-position="right" /></div>
            <div><small>下边距</small><el-input-number v-model="editableSpec.margins_mm.bottom" :min="10" :max="45" :step="1" size="small" controls-position="right" /></div>
            <div><small>左边距</small><el-input-number v-model="editableSpec.margins_mm.left" :min="10" :max="45" :step="1" size="small" controls-position="right" /></div>
            <div><small>右边距</small><el-input-number v-model="editableSpec.margins_mm.right" :min="10" :max="45" :step="1" size="small" controls-position="right" /></div>
          </div>

          <div class="fmt-group-title">正文样式（三号=16pt · 小三=15pt · 四号=14pt · 小四=12pt · 五号=10.5pt）</div>
          <div class="fmt-4col">
            <div>
              <small>中文字体</small>
              <el-select v-model="editableSpec.body.font_zh" size="small" filterable allow-create>
                <el-option v-for="fn in FONT_OPTIONS" :key="fn" :label="fn" :value="fn" />
              </el-select>
            </div>
            <div><small>字号 (pt)</small><el-input-number v-model="editableSpec.body.size_pt" :min="9" :max="16" :step="0.5" size="small" controls-position="right" /></div>
            <div><small>行距倍数</small><el-input-number v-model="editableSpec.body.line_spacing" :min="1" :max="2.5" :step="0.05" size="small" controls-position="right" /></div>
            <div><small>首行缩进 (字)</small><el-input-number v-model="editableSpec.body.first_line_indent_chars" :min="0" :max="4" :step="0.5" size="small" controls-position="right" /></div>
          </div>

          <div class="fmt-group-title">1~3 级标题（自动清除 Theme 主题覆盖属性）</div>
          <div class="fmt-heading-rows">
            <div v-for="lvl in (['h1', 'h2', 'h3'] as const)" :key="lvl" class="fmt-h-row">
              <span class="fmt-h-badge">{{ lvl.toUpperCase() }}</span>
              <el-select v-model="editableSpec.headings[lvl].font_zh" size="small" filterable allow-create style="width: 122px">
                <el-option v-for="fn in FONT_OPTIONS" :key="fn" :label="fn" :value="fn" />
              </el-select>
              <el-input-number v-model="editableSpec.headings[lvl].size_pt" :min="10.5" :max="26" :step="0.5" size="small" controls-position="right" style="width: 98px" />
              <el-checkbox v-model="editableSpec.headings[lvl].bold" :disabled="editableSpec.protection.blind_mode_strip">加粗</el-checkbox>
            </div>
          </div>

          <div class="fmt-group-title">表格排版与字号隔离（防止宽表撑爆跨页）</div>
          <div class="fmt-4col">
            <div>
              <small>表格字体</small>
              <el-select v-model="editableSpec.table.font_zh" size="small" filterable allow-create>
                <el-option v-for="fn in FONT_OPTIONS" :key="fn" :label="fn" :value="fn" />
              </el-select>
            </div>
            <div><small>表格上限 (pt)</small><el-input-number v-model="editableSpec.table.size_pt" :min="7.5" :max="12" :step="0.5" size="small" controls-position="right" /></div>
            <div class="fmt-check-cell"><el-checkbox v-model="editableSpec.table.separate_font_size">表格字号与正文分离</el-checkbox></div>
            <div class="fmt-check-cell"><el-checkbox v-model="editableSpec.table.preserve_existing_smaller_font">保留原表更小字号</el-checkbox></div>
          </div>
          <div class="fmt-switch-line">
            <el-checkbox v-model="editableSpec.table.repeat_header_row">表头跨页重复 (w:tblHeader)</el-checkbox>
            <el-checkbox v-model="editableSpec.table.prevent_row_split">表格防单行跨页撕裂 (w:cantSplit)</el-checkbox>
            <el-checkbox v-model="editableSpec.insert_toc_if_missing" :disabled="editableSpec.protection.blind_mode_strip">无目录时补插 TOC 目录</el-checkbox>
          </div>

          <div class="fmt-group-title">高危版式保护白名单（默认全启）</div>
          <div class="fmt-switch-line">
            <el-checkbox v-model="editableSpec.protection.protect_cover_zone">保护封面区</el-checkbox>
            <el-checkbox v-model="editableSpec.protection.protect_landscape_sections">保护横向节</el-checkbox>
            <el-checkbox v-model="editableSpec.protection.protect_media_paragraphs">保护全页图段</el-checkbox>
            <el-checkbox v-model="editableSpec.protection.protect_list_numbering">保护 w:numPr 编号</el-checkbox>
            <el-checkbox v-model="editableSpec.protection.protect_fields_and_bookmarks">保护书签/PAGEREF/TOC</el-checkbox>
            <el-checkbox v-model="editableSpec.protection.blind_mode_strip">暗标无损素颜剥离</el-checkbox>
          </div>
        </div>
      </el-card>

      <!-- 右栏：阶段 B 执行重排与守恒审计结果 -->
      <div class="fmt-right-col">
        <el-card shadow="never" class="fmt-card">
          <template #header>
            <div class="fmt-card-head">
              <span>② 上传百页合标 .docx 并执行原子重排</span>
            </div>
          </template>
          <div class="fmt-apply-box">
            <label class="fmt-drop-zone">
              <input
                type="file"
                accept=".docx"
                style="display: none"
                @change="handleBidDocxFileChange"
              />
              <strong v-if="bidDocxFile">已选合标文件：{{ bidDocxFile.name }}（{{ formatSizeMb(bidDocxFile.size) }}）</strong>
              <span v-else>点击选择待规范排版的合标 .docx 文档（最大 100MB，原件仅只读不改写）</span>
            </label>
            <div class="fmt-apply-bar">
              <span class="fmt-hint">自动注入 &lt;w:updateFields w:val="true"/&gt; 同步更新目录与偏离表页码域</span>
              <el-button
                type="primary"
                :loading="applyingFormat"
                :disabled="!bidDocxFile"
                @click="handleApplyFormat"
              >
                执行安全无损重排 (.docx)
              </el-button>
            </div>
          </div>
        </el-card>

        <el-card v-if="activeJob" shadow="never" class="fmt-card mt-12">
          <template #header>
            <div class="fmt-card-head">
              <span>③ 守恒校验与保护审计报告（{{ activeJob.output_filename }}）</span>
              <el-button type="primary" size="small" @click="handleDownloadJob(activeJob)">
                下载排版副本 (.docx)
              </el-button>
            </div>
          </template>

          <div class="fmt-integrity-banner" :class="activeJob.audit_report.integrity_check.passed ? 'ok' : 'warn'">
            <strong>
              {{
                activeJob.audit_report.integrity_check.passed
                  ? '✓ 四维结构与原文零丢失校验通过'
                  : '⚠ 检测到结构差异，请核查'
              }}
            </strong>
            <span>耗时 {{ activeJob.elapsed_ms }} ms · 输出体积 {{ formatSizeMb(activeJob.size_bytes) }}</span>
          </div>

          <el-alert
            v-for="(wMsg, wi) in activeJob.audit_report.warnings"
            :key="wi"
            type="warning"
            :closable="false"
            show-icon
            :title="wMsg"
            class="mt-8"
          />

          <div class="fmt-metrics-grid mt-8">
            <div class="fmt-metric-box">
              <small>原有正文归一化字数</small>
              <b>{{ activeJob.audit_report.integrity_check.pre_text_chars }} → {{ activeJob.audit_report.integrity_check.post_text_chars }}</b>
            </div>
            <div class="fmt-metric-box">
              <small>内嵌图片数</small>
              <b>{{ activeJob.audit_report.integrity_check.pre_image_count }} → {{ activeJob.audit_report.integrity_check.post_image_count }}</b>
            </div>
            <div class="fmt-metric-box">
              <small>表格 / 单元格 (_tc)</small>
              <b>{{ activeJob.audit_report.integrity_check.post_table_count }} 表 / {{ activeJob.audit_report.integrity_check.post_unique_tc_count }} 格</b>
            </div>
            <div class="fmt-metric-box">
              <small>编号 / 书签 / 域</small>
              <b>{{ activeJob.audit_report.integrity_check.post_num_pr_count }} / {{ activeJob.audit_report.integrity_check.post_bookmark_count }} / {{ activeJob.audit_report.integrity_check.post_field_count }}</b>
            </div>
          </div>

          <div class="fmt-split-audit mt-12">
            <div class="fmt-audit-col">
              <div class="fmt-col-title">本次规范修改</div>
              <ul>
                <li>页面设置分节：{{ activeJob.audit_report.modified_counts.sections_updated || 0 }}</li>
                <li>1~4 级标题重排：{{ activeJob.audit_report.modified_counts.headings_styled || 0 }}</li>
                <li>正文段落重排：{{ activeJob.audit_report.modified_counts.body_paragraphs_styled || 0 }}</li>
                <li>表格跨页表头：{{ activeJob.audit_report.modified_counts.tables_header_repeated || 0 }} 张</li>
                <li>表格行防跨页撕裂：{{ activeJob.audit_report.modified_counts.table_rows_cant_split || 0 }} 行</li>
                <li>表格 Run 格式化：{{ activeJob.audit_report.modified_counts.table_runs_formatted || 0 }}</li>
              </ul>
            </div>
            <div class="fmt-audit-col">
              <div class="fmt-col-title">高危版式保护跳过</div>
              <ul>
                <li>封面段落/表格：{{ activeJob.audit_report.protected_counts.cover_paragraphs || 0 }} / {{ activeJob.audit_report.protected_counts.cover_tables || 0 }}</li>
                <li>横向节保留：{{ activeJob.audit_report.protected_counts.landscape_sections || 0 }}</li>
                <li>含图段落保护：{{ activeJob.audit_report.protected_counts.media_paragraphs || 0 }}</li>
                <li>w:numPr 自动编号：{{ activeJob.audit_report.protected_counts.num_pr_paragraphs || 0 }}</li>
                <li>书签/域代码段：{{ activeJob.audit_report.protected_counts.bookmark_paragraphs || 0 }} / {{ activeJob.audit_report.protected_counts.field_paragraphs || 0 }}</li>
                <li>原小字表格单元保持：{{ activeJob.audit_report.protected_counts.smaller_table_cells_kept || 0 }}</li>
              </ul>
            </div>
          </div>

          <div v-if="activeJob.audit_report.protected_samples.length > 0" class="fmt-samples mt-8">
            <small>保护抽查样本（最多展示 12 条）：</small>
            <div v-for="(sp, sIdx) in activeJob.audit_report.protected_samples" :key="sIdx" class="fmt-sample-row">
              · {{ sp.summary }}
            </div>
          </div>
          <div class="fmt-hint mt-8">
            打开下载的 Word 文档后，如需要即时刷新页码与目录，可全选（<code>Ctrl+A</code>）后按 <code>F9</code>（WPS/Word 均支持）。
          </div>
        </el-card>

        <el-card shadow="never" class="fmt-card mt-12" v-loading="loadingJobs">
          <template #header>
            <div class="fmt-card-head">
              <span>近期排版重排作业（24 小时自动清理）</span>
              <el-button size="small" text @click="loadJobs(false)">刷新</el-button>
            </div>
          </template>
          <el-empty v-if="formatJobs.length === 0" description="暂无历史排版作业" :image-size="48" />
          <div v-else class="fmt-job-list">
            <div
              v-for="job in formatJobs"
              :key="job.job_id"
              class="fmt-job-item"
              :class="{ active: activeJob?.job_id === job.job_id }"
              @click="activeJob = job"
            >
              <div class="fmt-job-meta">
                <b>{{ job.output_filename }}</b>
                <small>{{ job.preset_id }} · {{ formatSizeMb(job.size_bytes) }} · {{ job.elapsed_ms }} ms</small>
              </div>
              <div class="fmt-job-actions" @click.stop>
                <el-button size="small" link type="primary" @click="handleDownloadJob(job)">下载</el-button>
                <el-button size="small" link type="danger" @click="handleDeleteJob(job)">清理</el-button>
              </div>
            </div>
          </div>
        </el-card>
      </div>
    </div>
  </div>
</template>

<style scoped>
.reformat-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.fmt-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.08fr) minmax(0, 0.92fr);
  gap: 14px;
  align-items: start;
}

.fmt-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-weight: 600;
}

.fmt-section,
.fmt-extract-box,
.fmt-apply-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.fmt-extract-box {
  margin-top: 12px;
  padding: 10px 12px;
  border-radius: 7px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.fmt-extract-top,
.fmt-extract-actions,
.fmt-apply-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.fmt-row-label {
  font-size: 12.5px;
  font-weight: 600;
  color: #1e293b;
}

.fmt-hint {
  font-size: 11.5px;
  color: #64748b;
  line-height: 1.5;
}

.fmt-file-btn,
.fmt-drop-zone {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 10px 12px;
  border: 1px dashed #94a3b8;
  border-radius: 6px;
  background: #ffffff;
  color: #334155;
  font-size: 12.5px;
  cursor: pointer;
}

.fmt-drop-zone {
  padding: 18px 12px;
  background: #f8fafc;
}

.fmt-evidence-box {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding-top: 6px;
  border-top: 1px dashed #cbd5e1;
}

.fmt-ev-title {
  font-size: 11.5px;
  font-weight: 600;
  color: #0f172a;
}

.fmt-ev-item {
  display: flex;
  align-items: baseline;
  gap: 6px;
  flex-wrap: wrap;
  font-size: 11.5px;
}

.fmt-ev-quote {
  color: #475569;
}

.fmt-spec-form {
  margin-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.fmt-group-title {
  margin-top: 6px;
  font-size: 12px;
  font-weight: 600;
  color: #0f172a;
  padding-bottom: 3px;
  border-bottom: 1px solid #f1f5f9;
}

.fmt-4col {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}

.fmt-4col > div {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.fmt-4col small {
  font-size: 11px;
  color: #64748b;
}

.fmt-check-cell {
  justify-content: flex-end;
}

.fmt-heading-rows {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.fmt-h-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.fmt-h-badge {
  display: inline-block;
  width: 28px;
  font-size: 11.5px;
  font-weight: 700;
  color: #1d4ed8;
}

.fmt-switch-line {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 14px;
}

.fmt-integrity-banner {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  border-radius: 6px;
  font-size: 12.5px;
  flex-wrap: wrap;
}

.fmt-integrity-banner.ok {
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  color: #166534;
}

.fmt-integrity-banner.warn {
  background: #fffbeb;
  border: 1px solid #fde68a;
  color: #92400e;
}

.fmt-metrics-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.fmt-metric-box {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 10px;
  border-radius: 6px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.fmt-metric-box small {
  font-size: 11px;
  color: #64748b;
}

.fmt-metric-box b {
  font-size: 13px;
  color: #0f172a;
}

.fmt-split-audit {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.fmt-audit-col {
  padding: 8px 10px;
  border-radius: 6px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.fmt-col-title {
  font-size: 12px;
  font-weight: 600;
  margin-bottom: 4px;
  color: #0f172a;
}

.fmt-audit-col ul {
  margin: 0;
  padding-left: 16px;
  font-size: 11.5px;
  color: #334155;
  line-height: 1.65;
}

.fmt-samples {
  padding: 8px 10px;
  border-radius: 6px;
  background: #f8fafc;
  font-size: 11.5px;
  color: #475569;
  line-height: 1.55;
}

.fmt-job-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.fmt-job-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 6px;
  border: 1px solid #e2e8f0;
  cursor: pointer;
}

.fmt-job-item.active {
  border-color: #1d4ed8;
  background: #eff6ff;
}

.fmt-job-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.fmt-job-meta b {
  font-size: 12.5px;
  color: #0f172a;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fmt-job-meta small {
  font-size: 11px;
  color: #64748b;
}

.fmt-job-actions {
  display: inline-flex;
  gap: 4px;
  flex-shrink: 0;
}

.mb-12 {
  margin-bottom: 12px;
}

.mt-4 {
  margin-top: 4px;
}

.mt-8 {
  margin-top: 8px;
}

.mt-12 {
  margin-top: 12px;
}

@media (max-width: 960px) {
  .fmt-grid {
    grid-template-columns: 1fr;
  }

  .fmt-4col {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .fmt-split-audit,
  .fmt-metrics-grid {
    grid-template-columns: 1fr;
  }
}
</style>
