<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index'
import { ElMessageBox } from 'element-plus/es/components/message-box/index'
import { checksApi, validateUploadFile } from '@/api'
import type {
  BidTaskOut,
  RoleReversedDetail,
  ScoreEstimateOut,
  TaskDurationRecord,
} from '@/api/types'

const props = defineProps<{
  tasks: BidTaskOut[]
  total: number
  page: number
  pageSize: number
  selectedTaskId: number | null
  loading: boolean
}>()

const emit = defineEmits<{
  (e: 'select', task: BidTaskOut): void
  (e: 'page-change', page: number): void
  (e: 'created', task: BidTaskOut, autoRun: boolean): void
  (e: 'rename', task: BidTaskOut, title: string): void
  (e: 'cancel', task: BidTaskOut): void
  (e: 'delete', task: BidTaskOut): void
  (e: 'refresh'): void
}>()

const editingTaskId = ref<number | null>(null)
const editingTitleDraft = ref('')
const searchKeyword = ref('')
const quickFilter = ref<'all' | 'veto' | 'scored' | 'running'>('all')

function getScoreEstimateObj(item: BidTaskOut): Partial<ScoreEstimateOut> | null {
  const raw = item.score_estimate_json
  if (!raw || typeof raw !== 'object') return null
  return raw as Partial<ScoreEstimateOut>
}

function getScoreBadgeMeta(item: BidTaskOut): { label: string; cls: string; title: string } | null {
  const est = getScoreEstimateObj(item)
  if (!est || !est.status || est.status === 'not_started') return null
  if (est.status === 'running' || est.status === 'queued') {
    return { label: '评分中…', cls: 'score-running', title: est.stage_detail || '正在进行评分预估' }
  }
  if (est.status === 'failed') {
    return { label: '评分中断', cls: 'score-fail', title: est.error_msg || '评分预估未完成' }
  }
  if (est.status === 'completed') {
    const score = est.assessed_estimated_score ?? '—'
    const maxSc = est.assessed_max_score ?? '—'
    const ratio = est.assessed_ratio_pct != null ? ` (${est.assessed_ratio_pct}%)` : ''
    return {
      label: `评分 ${score}/${maxSc}`,
      cls: est.has_veto_risk ? 'score-warn' : 'score-ok',
      title: `非价格项预估 ${score} / ${maxSc} 分${ratio}（AI 自评仅供参考）`,
    }
  }
  return null
}

const filteredTasks = computed<BidTaskOut[]>(() => {
  const kw = searchKeyword.value.trim().toLowerCase()
  return props.tasks.filter((item) => {
    if (quickFilter.value === 'veto' && Number(item.stats_json?.error_count || 0) <= 0) {
      return false
    }
    if (quickFilter.value === 'scored') {
      const est = getScoreEstimateObj(item)
      if (!est || est.status !== 'completed') return false
    }
    if (quickFilter.value === 'running' && !['extracting', 'checking', 'grading'].includes(item.status)) {
      return false
    }
    if (!kw) return true
    const hay = `#${item.id} ${item.title || ''} ${item.tender_filename || ''} ${item.bid_filename || ''}`.toLowerCase()
    return hay.includes(kw)
  })
})

function startRenameTask(item: BidTaskOut): void {
  editingTaskId.value = item.id
  editingTitleDraft.value = item.title || ''
  void nextTick(() => {
    const input = document.querySelector<HTMLInputElement>('.ri-rename-input')
    if (input) {
      input.focus()
      input.select()
    }
  })
}

function cancelRenameTask(): void {
  editingTaskId.value = null
  editingTitleDraft.value = ''
}

function commitRenameTask(item: BidTaskOut): void {
  if (editingTaskId.value !== item.id) return
  const nextTitle = editingTitleDraft.value.trim()
  editingTaskId.value = null
  editingTitleDraft.value = ''
  if (!nextTitle || nextTitle === (item.title || '').trim()) {
    return
  }
  emit('rename', item, nextTitle)
}

type TaskWithDuration = BidTaskOut & {
  started_at?: string | null
  finished_at?: string | null
  duration?: TaskDurationRecord | null
}

const dialogVisible = ref(false)
const creating = ref(false)
const tenderFile = ref<File | null>(null)
const bidFile = ref<File | null>(null)

const form = reactive({
  title: '',
  openDate: '',
  buyerName: '',
  autoRun: true,
})

function statusMeta(st: string): { label: string; cls: string } {
  const map: Record<string, { label: string; cls: string }> = {
    created: { label: '待启动', cls: 'info' },
    extracting: { label: '红线提取中', cls: 'info' },
    checking: { label: '双轨核查', cls: 'warning' },
    grading: { label: '定级汇总', cls: 'warning' },
    delivered: { label: '已完成', cls: 'ok' },
    need_manual: { label: '待回填报价', cls: 'warning' },
    failed: { label: '执行失败', cls: 'error' },
  }
  return map[st] || { label: st, cls: 'info' }
}

/**
 * E11 §2.4：格式化毫秒耗时为易读文本（<1s 显示 0.8s，1~60s 显示 12.3s，>=60s 显示 2分18秒）
 */
function formatDurationMs(ms?: number | null): string {
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) {
    return ''
  }
  if (ms < 1000) {
    const sec = Math.max(0.1, Math.round(ms / 100) / 10)
    return `${sec.toFixed(1)}s`
  }
  const totalSec = ms / 1000
  if (totalSec < 60) {
    return `${totalSec.toFixed(1)}s`
  }
  const mins = Math.floor(totalSec / 60)
  const remSec = Math.round(totalSec % 60)
  return remSec > 0 ? `${mins}分${remSec}秒` : `${mins}分`
}

const nowTick = ref<number>(Date.now())
let tickTimer: ReturnType<typeof setInterval> | null = null

function parseNaiveUtcMs(isoStr?: string | null): number | null {
  if (!isoStr) return null
  const normalized = isoStr.endsWith('Z') || isoStr.includes('+') ? isoStr : `${isoStr}Z`
  const ms = new Date(normalized).getTime()
  return Number.isFinite(ms) ? ms : null
}

function formatLiveStopwatch(elapsedMs: number): string {
  const totalSec = Math.max(0, Math.floor(elapsedMs / 1000))
  const mins = String(Math.floor(totalSec / 60)).padStart(2, '0')
  const secs = String(totalSec % 60).padStart(2, '0')
  return `已耗时 ${mins}:${secs}`
}

/**
 * E19 §2 Commit1.4：在途任务（extracting/checking/grading）实时跳秒；终态任务回落显示 E11 真实总耗时
 */
function getTerminalDurationLabel(item: BidTaskOut): string {
  const ext = item as TaskWithDuration
  if (['extracting', 'checking', 'grading'].includes(item.status)) {
    const startMs = parseNaiveUtcMs(ext.started_at || ext.updated_at || ext.created_at)
    if (startMs !== null) {
      return formatLiveStopwatch(Math.max(0, nowTick.value - startMs))
    }
    return ''
  }
  if (!['delivered', 'failed', 'need_manual'].includes(item.status)) {
    return ''
  }
  const totalMs = ext.duration?.total_ms
  if (typeof totalMs === 'number' && totalMs >= 0) {
    return formatDurationMs(totalMs)
  }
  const sMs = parseNaiveUtcMs(ext.started_at)
  const fMs = parseNaiveUtcMs(ext.finished_at)
  if (sMs !== null && fMs !== null && fMs >= sMs) {
    return formatDurationMs(fMs - sMs)
  }
  return ''
}

function getLastActiveIdleSec(item: BidTaskOut): number | null {
  if (!['extracting', 'checking', 'grading'].includes(item.status)) {
    return null
  }
  const ext = item as TaskWithDuration
  const actMs = parseNaiveUtcMs(ext.updated_at || ext.started_at || ext.created_at)
  if (actMs === null) return null
  return Math.max(0, Math.floor((nowTick.value - actMs) / 1000))
}

function formatIdleLabel(idleSec: number): string {
  if (idleSec < 60) {
    return `最近活动 ${idleSec}s前`
  }
  const mins = Math.floor(idleSec / 60)
  const rem = idleSec % 60
  return `最近活动 ${mins}m${rem}s前`
}

onMounted(() => {
  tickTimer = setInterval(() => {
    nowTick.value = Date.now()
  }, 1000)
})

onBeforeUnmount(() => {
  if (tickTimer) {
    clearInterval(tickTimer)
    tickTimer = null
  }
})

function openCreateModal(): void {
  tenderFile.value = null
  bidFile.value = null
  form.title = ''
  form.openDate = ''
  form.buyerName = ''
  form.autoRun = true
  dialogVisible.value = true
}

function onSelectTenderFile(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const f = input.files?.[0]
  if (!f) return
  const v = validateUploadFile(f)
  if (!v.valid) {
    ElMessage.warning(v.message)
    input.value = ''
    return
  }
  tenderFile.value = f
}

function onSelectBidFile(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const f = input.files?.[0]
  if (!f) return
  const v = validateUploadFile(f)
  if (!v.valid) {
    ElMessage.warning(v.message)
    input.value = ''
    return
  }
  bidFile.value = f
  if (!form.title.trim()) {
    form.title = f.name.replace(/\.[^.]+$/, '')
  }
}

function isValidIsoDate(val: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(val)) return false
  const [y, m, d] = val.split('-').map(Number)
  const dt = new Date(Date.UTC(y, m - 1, d))
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d
}

function formatRoleLabel(role?: string): string {
  if (role === 'tender') return '招标/采购文件'
  if (role === 'bid') return '投标/响应文件'
  return '待确认文档'
}

async function submitCreate(ignoreRoleCheck = false): Promise<void> {
  if (!tenderFile.value) {
    ElMessage.warning('请先选择招标文件（.docx / .pdf / .txt）')
    return
  }
  if (!bidFile.value) {
    ElMessage.warning('请先选择我方投标文件（.docx / .pdf / .txt）')
    return
  }
  const cleanOpenDate = String(form.openDate || '').trim()
  if (cleanOpenDate && !isValidIsoDate(cleanOpenDate)) {
    ElMessage.warning('计划开标日期格式非法，请填写或选择有效的 YYYY-MM-DD 日期（如 2026-11-05）或留空自动识别')
    return
  }
  creating.value = true
  try {
    const created = await checksApi.create({
      tenderFile: tenderFile.value,
      bidFile: bidFile.value,
      title: form.title,
      openDate: cleanOpenDate,
      buyerName: form.buyerName,
      autoRun: false,
      ignoreRoleCheck,
    })
    dialogVisible.value = false
    const pStats = created.privacy_stats
    const privacyHint =
      pStats && (pStats.id_masked > 0 || pStats.bank_masked > 0)
        ? `（已识别并保护 ${pStats.id_masked} 处身份证号、${pStats.bank_masked} 处银行账号）`
        : ''
    ElMessage.success(`防废标体检任务 #${created.id} 创建成功${privacyHint}`)
    emit('created', created, form.autoRun)
  } catch (err) {
    const detail = (
      err as { response?: { data?: { detail?: Partial<RoleReversedDetail> | string } } }
    )?.response?.data?.detail
    if (
      !ignoreRoleCheck
      && detail
      && typeof detail === 'object'
      && detail.code === 'ROLE_REVERSED'
    ) {
      creating.value = false
      const tEv = (detail.tender_evidence || []).slice(0, 3).join('、') || '包含投标人实填/响应特征'
      const bEv = (detail.bid_evidence || []).slice(0, 3).join('、') || '包含招标公告/评标办法特征'
      const tName = detail.tender_filename || tenderFile.value?.name || '左侧文件'
      const bName = detail.bid_filename || bidFile.value?.name || '右侧文件'
      const msg = [
        '系统检测到您上传的招/投标文件可能放反：',
        `• 当前「招标文件」框（${tName}）疑似为【${formatRoleLabel(detail.tender_detected_role)}】（特征：${tEv}）`,
        `• 当前「我方投标文件」框（${bName}）疑似为【${formatRoleLabel(detail.bid_detected_role)}】（特征：${bEv}）`,
        '是否一键互换两份文件并立即创建任务？',
      ].join('\n')
      try {
        await ElMessageBox.confirm(msg, '检测到双书可能上传颠倒', {
          type: 'warning',
          distinguishCancelAndClose: true,
          confirmButtonText: '一键互换并创建',
          cancelButtonText: '仍按原顺序强制创建',
        })
        const oldTender = tenderFile.value
        const oldBid = bidFile.value
        const oldDefaultTitle = oldBid ? oldBid.name.replace(/\.[^.]+$/, '') : ''
        tenderFile.value = oldBid
        bidFile.value = oldTender
        if (oldTender && (!form.title.trim() || form.title.trim() === oldDefaultTitle)) {
          form.title = oldTender.name.replace(/\.[^.]+$/, '')
        }
        await submitCreate(false)
      } catch (action) {
        if (action === 'cancel') {
          await submitCreate(true)
        }
      }
      return
    }
  } finally {
    creating.value = false
  }
}

async function handleCreateSubmit(): Promise<void> {
  await submitCreate(false)
}

defineExpose({
  openCreateModal,
})
</script>

<template>
  <aside class="task-rail bg-panel">
    <div class="rail-hd">
      <div>
        <div class="rail-title">封标体检任务台账</div>
        <div class="rail-sub">共 {{ props.total }} 个项目</div>
      </div>
      <div class="rail-actions">
        <el-button size="small" @click="emit('refresh')">刷新</el-button>
        <el-button type="primary" size="small" @click="openCreateModal">+ 新建体检</el-button>
      </div>
    </div>

    <div v-if="props.total > 0" class="rail-filter-box">
      <el-input
        v-model.trim="searchKeyword"
        size="small"
        clearable
        placeholder="搜索项目名 / 标书文件名 / #ID…"
      />
      <div class="rail-filter-pills">
        <button
          type="button"
          class="rf-pill"
          :class="{ active: quickFilter === 'all' }"
          @click="quickFilter = 'all'"
        >
          全部 ({{ props.tasks.length }})
        </button>
        <button
          type="button"
          class="rf-pill"
          :class="{ active: quickFilter === 'veto' }"
          @click="quickFilter = 'veto'"
        >
          有否决
        </button>
        <button
          type="button"
          class="rf-pill"
          :class="{ active: quickFilter === 'scored' }"
          @click="quickFilter = 'scored'"
        >
          已评分
        </button>
        <button
          type="button"
          class="rf-pill"
          :class="{ active: quickFilter === 'running' }"
          @click="quickFilter = 'running'"
        >
          进行中
        </button>
      </div>
    </div>

    <div v-loading="props.loading" class="rail-scroll">
      <div
        v-for="item in filteredTasks"
        :key="item.id"
        class="rail-item"
        :class="{ active: item.id === props.selectedTaskId }"
        :title="`任务 #${item.id}：${item.title}\n招标书：${item.tender_filename || '—'}\n投标书：${item.bid_filename || '—'}`"
        @click="emit('select', item)"
      >
        <div class="ri-row1">
          <div class="ri-row1-left">
            <span class="ri-id mono-num">#{{ item.id }}</span>
            <span class="sev-pill" :class="statusMeta(item.status).cls">
              {{ statusMeta(item.status).label }}
            </span>
            <span
              v-if="item.stats_json?.is_blind_bid"
              class="stat-chip blind"
              title="招标文件包含暗标/盲评禁令"
            >
              暗标
            </span>
          </div>
          <div class="ri-row1-right">
            <el-button
              v-if="editingTaskId !== item.id"
              link
              size="small"
              class="ri-rename-btn"
              title="重命名体检任务"
              @click.stop="startRenameTask(item)"
            >
              ✎
            </el-button>
            <el-button
              v-if="['extracting', 'checking', 'grading'].includes(item.status)"
              type="warning"
              link
              size="small"
              class="ri-cancel-btn"
              title="中断该运行中任务"
              @click.stop="emit('cancel', item)"
            >
              中断
            </el-button>
            <el-button
              type="danger"
              link
              size="small"
              class="ri-del-btn"
              :disabled="['extracting', 'checking', 'grading'].includes(item.status)"
              :title="['extracting', 'checking', 'grading'].includes(item.status) ? '运行中任务请先中断后再删除' : '删除该体检任务'"
              @click.stop="emit('delete', item)"
            >
              删除
            </el-button>
          </div>
        </div>

        <div class="ri-title-row">
          <input
            v-if="editingTaskId === item.id"
            v-model="editingTitleDraft"
            type="text"
            maxlength="256"
            class="ri-rename-input"
            @click.stop
            @dblclick.stop
            @keydown.enter.prevent="commitRenameTask(item)"
            @keydown.esc.prevent="cancelRenameTask"
            @blur="commitRenameTask(item)"
          />
          <span
            v-else
            class="ri-title"
            title="双击或点击右上角 ✎ 重命名体检任务"
            @dblclick.stop="startRenameTask(item)"
          >
            {{ item.title }}
          </span>
        </div>

        <div class="ri-meta-row mono-num">
          <span>
            开标：
            <b :class="item.config_json?.open_date ? 'od-ok' : 'od-miss'">
              {{ item.config_json?.open_date || '未识别' }}
            </b>
          </span>
          <span
            v-if="getTerminalDurationLabel(item)"
            class="ri-dur-pill"
            title="本次体检任务总耗时"
          >
            ⏱ {{ getTerminalDurationLabel(item) }}
          </span>
        </div>

        <div
          v-if="['extracting', 'checking', 'grading', 'failed'].includes(item.status)"
          class="ri-prog-row"
        >
          <el-progress
            :percentage="item.progress || 0"
            :stroke-width="4"
            :status="item.status === 'failed' ? 'exception' : undefined"
          />
          <div
            v-if="getLastActiveIdleSec(item) !== null"
            class="ri-heartbeat-row mono-num"
          >
            <span>{{ formatIdleLabel(getLastActiveIdleSec(item)!) }}</span>
            <span v-if="getLastActiveIdleSec(item)! >= 120" class="ri-stale-warn">
              疑似无响应，可中断
            </span>
          </div>
        </div>

        <div v-if="item.stats_json || getScoreBadgeMeta(item)" class="ri-stats-bar">
          <template v-if="item.stats_json">
            <span class="stat-chip err">否决 {{ item.stats_json.error_count ?? 0 }}</span>
            <span class="stat-chip warn">预警 {{ item.stats_json.warning_count ?? 0 }}</span>
            <span v-if="item.stats_json.price_status === 'NEED_MANUAL'" class="stat-chip manual">
              待回填报价
            </span>
          </template>
          <span
            v-if="getScoreBadgeMeta(item)"
            class="stat-chip mono-num"
            :class="getScoreBadgeMeta(item)!.cls"
            :title="getScoreBadgeMeta(item)!.title"
          >
            {{ getScoreBadgeMeta(item)!.label }}
          </span>
        </div>
      </div>

      <el-empty
        v-if="!props.loading && props.tasks.length === 0"
        description="暂无体检任务，点击上方「+ 新建体检」上传双书"
        :image-size="64"
      />
      <el-empty
        v-else-if="!props.loading && props.tasks.length > 0 && filteredTasks.length === 0"
        description="当前筛选条件下无匹配任务"
        :image-size="52"
      >
        <el-button
          size="small"
          @click="searchKeyword = ''; quickFilter = 'all'"
        >
          清空筛选
        </el-button>
      </el-empty>
    </div>

    <div v-if="props.total > props.pageSize" class="rail-pager">
      <el-pagination
        small
        background
        layout="prev, pager, next"
        :total="props.total"
        :page-size="props.pageSize"
        :current-page="props.page"
        @current-change="(p: number) => emit('page-change', p)"
      />
    </div>

    <!-- 新建防废标体检上传弹窗 -->
    <el-dialog
      v-model="dialogVisible"
      title="新建封标前防废标体检任务"
      width="560px"
      append-to-body
      :close-on-click-modal="false"
      destroy-on-close
    >
      <div class="create-form">
        <div class="upload-box">
          <label class="ub-label">1. 上传招标文件（必传 · 支持 .docx / .pdf / .txt，≤100MB）</label>
          <input
            type="file"
            accept=".docx,.pdf,.txt"
            class="file-native-input"
            @change="onSelectTenderFile"
          />
          <div v-if="tenderFile" class="file-picked-tag">
            已选招标文件：<b>{{ tenderFile.name }}</b>
            <span class="mono-num">({{ (tenderFile.size / 1024).toFixed(1) }} KB)</span>
          </div>
        </div>

        <div class="upload-box">
          <label class="ub-label">2. 上传我方投标文件正本（必传 · 支持 .docx / .pdf / .txt，≤100MB）</label>
          <input
            type="file"
            accept=".docx,.pdf,.txt"
            class="file-native-input"
            @change="onSelectBidFile"
          />
          <div v-if="bidFile" class="file-picked-tag">
            已选投标文件：<b>{{ bidFile.name }}</b>
            <span class="mono-num">({{ (bidFile.size / 1024).toFixed(1) }} KB)</span>
          </div>
        </div>

        <el-form label-position="top">
          <el-form-item label="投标项目名称（可选，留空自动取投标文件名）">
            <el-input v-model.trim="form.title" placeholder="例如：某省政务云安全态势感知项目" />
          </el-form-item>

          <div class="two-cols">
            <el-form-item label="计划开标日期（用于证照有效期核验，留空则体检时自动从招标书识别）">
              <el-date-picker
                v-model="form.openDate"
                type="date"
                format="YYYY-MM-DD"
                value-format="YYYY-MM-DD"
                clearable
                :editable="true"
                placeholder="留空自动识别，或选择 YYYY-MM-DD"
                style="width: 100%"
              />
            </el-form-item>

            <el-form-item label="采购人/招标单位全称（防串名自伤）">
              <el-input v-model.trim="form.buyerName" placeholder="例如：某省大数据管理中心" />
            </el-form-item>
          </div>

          <el-form-item>
            <el-checkbox v-model="form.autoRun">
              上传完成后立即启动防废标核验流水线并连接实时进度（不勾选则仅创建任务，稍后可手动启动）
            </el-checkbox>
          </el-form-item>
        </el-form>
      </div>

      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="handleCreateSubmit">
          创建任务{{ form.autoRun ? '并开始体检' : '' }}
        </el-button>
      </template>
    </el-dialog>
  </aside>
</template>

<style scoped>
.task-rail {
  position: sticky;
  top: 16px;
  align-self: start;
  display: flex;
  flex-direction: column;
  height: calc(100vh - 104px);
  max-height: calc(100vh - 32px);
  min-height: 540px;
  padding: 14px;
}

@media (max-width: 1100px) {
  .task-rail {
    position: static;
    height: auto;
    max-height: none;
    min-height: 0;
  }
}

.rail-hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--border-line);
  margin-bottom: 12px;
}

.rail-title {
  font-size: 14.5px;
  font-weight: 900;
  color: var(--txt-strong);
}

.rail-sub {
  font-size: 11.5px;
  color: var(--txt-muted);
}

.rail-actions {
  display: flex;
  gap: 6px;
}

.rail-filter-box {
  display: flex;
  flex-direction: column;
  gap: 7px;
  margin-bottom: 10px;
}

.rail-filter-pills {
  display: flex;
  gap: 5px;
  flex-wrap: wrap;
}

.rf-pill {
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 700;
  border-radius: 99px;
  border: 1px solid var(--border-line);
  background: var(--bg-subtle);
  color: var(--txt-sec);
  cursor: pointer;
  transition: all 0.15s;
}

.rf-pill:hover {
  border-color: var(--brand);
  color: var(--brand);
}

.rf-pill.active {
  background: var(--brand-soft);
  border-color: var(--brand);
  color: var(--brand);
}

.rail-scroll {
  flex: 1;
  overflow-y: auto;
  padding-right: 4px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.rail-item {
  padding: 9px 11px;
  border-radius: 8px;
  border: 1px solid var(--border-line);
  background: var(--bg-subtle);
  cursor: pointer;
  transition: all 0.15s;
}

.rail-item:hover {
  border-color: var(--brand);
  background: #ffffff;
}

.rail-item.active {
  border-color: var(--brand);
  background: var(--brand-soft);
  box-shadow: 0 0 0 2px rgba(29, 78, 216, 0.12);
}

.ri-row1 {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  margin-bottom: 5px;
}

.ri-row1-left {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  flex: 1;
}

.ri-row1-right {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-shrink: 0;
}

.ri-dur-pill {
  font-size: 11px;
  font-weight: 700;
  color: var(--txt-sec);
  background: #f1f5f9;
  border: 1px solid var(--border-line);
  padding: 0 5px;
  border-radius: 4px;
}

.ri-del-btn,
.ri-cancel-btn {
  font-size: 11.5px;
  padding: 0 2px;
}

.ri-heartbeat-row {
  margin-top: 3px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 10.5px;
  color: var(--txt-muted);
}

.ri-stale-warn {
  color: #b45309;
  font-weight: 800;
  background: #fef3c7;
  padding: 0 5px;
  border-radius: 4px;
}

.ri-id {
  font-size: 11.5px;
  font-weight: 800;
  color: var(--txt-muted);
  flex-shrink: 0;
}

.ri-title-row {
  margin-bottom: 5px;
  display: flex;
  align-items: center;
}

.ri-title {
  font-size: 13px;
  font-weight: 800;
  line-height: 1.4;
  color: var(--txt-strong);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  word-break: break-all;
}

.ri-rename-input {
  flex: 1;
  min-width: 0;
  padding: 2px 6px;
  font-size: 12.5px;
  font-weight: 700;
  color: var(--txt-strong);
  background: #ffffff;
  border: 1px solid var(--brand);
  border-radius: 4px;
  outline: none;
}

.ri-rename-btn {
  font-size: 12px !important;
  color: var(--txt-muted) !important;
  padding: 0 2px !important;
}

.ri-rename-btn:hover {
  color: var(--brand) !important;
}

.ri-meta-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 11px;
  color: var(--txt-sec);
  margin-bottom: 6px;
}

.ri-meta-row .od-ok {
  color: var(--txt-strong);
  font-weight: 700;
}

.ri-meta-row .od-miss {
  color: var(--txt-muted);
  font-weight: 500;
}

.ri-prog-row {
  margin-bottom: 6px;
}

.ri-stats-bar {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.stat-chip {
  font-size: 11px;
  font-weight: 700;
  padding: 1px 7px;
  border-radius: 4px;
}

.stat-chip.err {
  background: var(--sev-error-bg);
  color: var(--sev-error);
}

.stat-chip.warn {
  background: var(--sev-warning-bg);
  color: var(--sev-warning);
}

.stat-chip.manual {
  background: #fef3c7;
  color: #b45309;
}

.stat-chip.blind {
  background: #ede9fe;
  color: #6d28d9;
}

.stat-chip.score-ok {
  background: #eff6ff;
  color: #1d4ed8;
}

.stat-chip.score-warn {
  background: #fff7ed;
  color: #c2410c;
}

.stat-chip.score-running {
  background: #fef3c7;
  color: #b45309;
}

.stat-chip.score-fail {
  background: #f1f5f9;
  color: #64748b;
}

.rail-pager {
  padding-top: 10px;
  border-top: 1px solid var(--border-line);
  display: flex;
  justify-content: center;
}

.create-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.upload-box {
  padding: 12px 14px;
  background: var(--bg-subtle);
  border: 1px dashed var(--border-strong);
  border-radius: 8px;
}

.ub-label {
  display: block;
  font-size: 12.5px;
  font-weight: 800;
  color: var(--txt-strong);
  margin-bottom: 8px;
}

.file-native-input {
  font-size: 12.5px;
  width: 100%;
}

.file-picked-tag {
  margin-top: 6px;
  font-size: 12px;
  color: var(--sev-ok);
}

.two-cols {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
</style>
