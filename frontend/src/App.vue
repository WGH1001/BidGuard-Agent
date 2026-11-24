<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import { authApi } from '@/api'
import { useAuthStore } from '@/stores/auth'
import { useAppStore } from '@/stores/app'
import { useNotificationStore, type TaskNotificationItem, type TrackedBackgroundJob } from '@/stores/notifications'
import SidebarNavContent from '@/components/SidebarNavContent.vue'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const appStore = useAppStore()
const notificationStore = useNotificationStore()
const notifPopoverOpen = ref(false)
const userMenuOpen = ref(false)
const mobileNavOpen = ref(false)
const pwdDialogOpen = ref(false)
const pwdSubmitting = ref(false)
const pwdForm = reactive({
  old_password: '',
  new_password: '',
  confirm_password: '',
})

const isLoginRoute = computed(() => route.path === '/login')

const currentPageTitle = computed(() => (route.meta.title as string) || '智标合规工作台')
const roleLabel = computed(() => (authStore.isAdmin ? '系统管理员' : '投标商务专员'))
const userDisplayName = computed(
  () => (authStore.user?.display_name || authStore.user?.username || '').trim(),
)
const showSeparateRoleBadge = computed(
  () => Boolean(userDisplayName.value && userDisplayName.value !== roleLabel.value),
)

watch(
  () => route.fullPath,
  () => {
    mobileNavOpen.value = false
  },
)

watch(
  () => [authStore.isAuthenticated, authStore.user?.username, authStore.user?.tenant_id] as const,
  ([authed, uname, tid]) => {
    if (authed && uname) {
      notificationStore.syncUserScope(uname, tid)
    } else {
      notificationStore.stopAndReset()
      mobileNavOpen.value = false
    }
  },
  { immediate: true },
)

function formatNotifTime(iso: string): string {
  try {
    const dt = new Date(iso)
    if (Number.isNaN(dt.getTime())) return ''
    return dt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
  } catch {
    return ''
  }
}

function handleClickNotification(item: TaskNotificationItem): void {
  notifPopoverOpen.value = false
  notificationStore.openNotification(item)
}

function handleClickTrackedJob(job: TrackedBackgroundJob): void {
  notifPopoverOpen.value = false
  notificationStore.navigateToTarget(job.routePath, job.routeQuery)
}

function openPwdDialog(): void {
  userMenuOpen.value = false
  pwdForm.old_password = ''
  pwdForm.new_password = ''
  pwdForm.confirm_password = ''
  pwdDialogOpen.value = true
}

async function submitPwdChange(): Promise<void> {
  if (!pwdForm.old_password.trim()) {
    ElMessage.warning('请输入当前原密码')
    return
  }
  if (pwdForm.new_password.trim().length < 6) {
    ElMessage.warning('新密码长度不能少于 6 位')
    return
  }
  if (pwdForm.new_password !== pwdForm.confirm_password) {
    ElMessage.warning('两次输入的新密码不一致')
    return
  }
  pwdSubmitting.value = true
  try {
    await authApi.changePassword({
      old_password: pwdForm.old_password,
      new_password: pwdForm.new_password.trim(),
    })
    pwdDialogOpen.value = false
    notificationStore.stopAndReset()
    authStore.logout()
    ElMessage.success('密码修改成功，请使用新密码重新登录')
    void router.push('/login')
  } finally {
    pwdSubmitting.value = false
  }
}

function handleLogout(): void {
  userMenuOpen.value = false
  notificationStore.stopAndReset()
  authStore.logout()
  ElMessage.info('已安全退出智标工作台')
  void router.push('/login')
}
</script>

<template>
  <el-config-provider :locale="zhCn">
    <router-view v-if="isLoginRoute" />

    <div v-else class="bg-workspace-layout">
      <!-- 桌面端（> 768px）左置全高工业控制台侧栏；移动端自动收起进下方 <el-drawer> -->
      <aside class="bg-sidebar is-desktop-only">
        <SidebarNavContent />
      </aside>

    <!-- 右侧主工作舱：顶部悬浮态势带 + 内容画布 -->
    <div class="bg-main-stage">
      <header class="bg-topbar">
        <div class="tb-left">
          <button
            type="button"
            class="tb-mobile-menu-btn"
            aria-label="展开导航菜单"
            title="导航菜单"
            @click="mobileNavOpen = true"
          >
            <svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round">
              <path d="M3.5 5.5h13M3.5 10h13M3.5 14.5h13" />
            </svg>
          </button>
          <span class="tb-dept-pill">{{ authStore.tenantName }}</span>
          <span class="tb-divider">/</span>
          <h2 class="tb-page-title">{{ currentPageTitle }}</h2>
        </div>

        <div class="tb-right">
          <!-- E44：顶栏全局任务完成通知中心（跨页保活，点击直达详情） -->
          <el-popover
            v-model:visible="notifPopoverOpen"
            placement="bottom-end"
            :width="370"
            popper-class="bg-notif-popover"
            trigger="click"
          >
            <template #reference>
              <el-badge
                :value="notificationStore.unreadCount"
                :hidden="notificationStore.unreadCount === 0"
                :max="99"
                class="tb-notif-badge"
              >
                <button
                  type="button"
                  class="tb-notif-btn"
                  :class="{ 'is-running': notificationStore.runningCount > 0 }"
                  title="查看后台任务进度与完成通知"
                >
                  <span v-if="notificationStore.runningCount > 0" class="notif-pulse-dot"></span>
                  <span>
                    {{
                      notificationStore.runningCount > 0
                        ? `任务运行中 (${notificationStore.runningCount})`
                        : '任务通知'
                    }}
                  </span>
                </button>
              </el-badge>
            </template>

            <div class="notif-pop">
              <div class="notif-pop-hd">
                <span class="notif-pop-title">后台任务与完成通知</span>
                <div class="notif-pop-ops">
                  <button
                    v-if="notificationStore.unreadCount > 0"
                    type="button"
                    class="notif-link-btn"
                    @click="notificationStore.markAllRead()"
                  >
                    全部已读
                  </button>
                  <button
                    v-if="notificationStore.notifications.length > 0"
                    type="button"
                    class="notif-link-btn muted"
                    @click="notificationStore.clearNotifications()"
                  >
                    清空
                  </button>
                </div>
              </div>

              <div v-if="notificationStore.trackedJobs.length > 0" class="notif-sec">
                <div class="notif-sec-lbl">正在运行 ({{ notificationStore.trackedJobs.length }})</div>
                <div
                  v-for="job in notificationStore.trackedJobs"
                  :key="job.key"
                  class="notif-item is-active-job"
                  @click="handleClickTrackedJob(job)"
                >
                  <div class="ni-top">
                    <span class="ni-kind">{{ job.kindLabel }}</span>
                    <span class="ni-time">{{ job.progress ? `${job.progress}%` : '执行中…' }}</span>
                  </div>
                  <div class="ni-title">{{ job.title }}</div>
                  <div class="ni-summary">{{ job.stageDetail || '后台处理中，切页不中断…' }}</div>
                </div>
              </div>

              <div class="notif-sec">
                <div class="notif-sec-lbl">近期完成记录</div>
                <div v-if="notificationStore.notifications.length === 0" class="notif-empty">
                  暂无任务完成通知；发起体检、评分预估、编制、查重或控标扫描后将自动在此提醒。
                </div>
                <div v-else class="notif-list">
                  <div
                    v-for="item in notificationStore.notifications"
                    :key="item.id"
                    class="notif-item"
                    :class="[`tone-${item.tone}`, { 'is-unread': !item.read }]"
                    @click="handleClickNotification(item)"
                  >
                    <div class="ni-top">
                      <span class="ni-kind">{{ item.kindLabel }}</span>
                      <span class="ni-time">{{ formatNotifTime(item.createdAt) }}</span>
                    </div>
                    <div class="ni-title">{{ item.title }}</div>
                    <div class="ni-summary">{{ item.summary }}</div>
                  </div>
                </div>
              </div>
            </div>
          </el-popover>

          <el-popover
            v-model:visible="userMenuOpen"
            placement="bottom-end"
            :width="236"
            trigger="click"
          >
            <template #reference>
              <button type="button" class="tb-user-chip is-interactive" title="账号设置与退出">
                <span class="u-name">{{ userDisplayName }}</span>
                <span
                  v-if="showSeparateRoleBadge"
                  class="u-role"
                  :class="authStore.isAdmin ? 'is-admin' : 'is-member'"
                >
                  {{ roleLabel }}
                </span>
                <span class="u-caret">▾</span>
              </button>
            </template>

            <div class="user-pop">
              <div class="user-pop-hd">
                <div class="up-name-row">
                  <span class="up-display">{{ userDisplayName || roleLabel }}</span>
                  <span class="u-role" :class="authStore.isAdmin ? 'is-admin' : 'is-member'">
                    {{ roleLabel }}
                  </span>
                </div>
                <div class="up-meta">
                  <span v-if="authStore.user?.username">@{{ authStore.user.username }} · </span>
                  <span>{{ authStore.tenantName }}</span>
                </div>
              </div>
              <div class="user-pop-actions">
                <button type="button" class="user-pop-btn" @click="openPwdDialog">
                  <span>修改登录密码</span>
                </button>
                <button type="button" class="user-pop-btn is-danger" @click="handleLogout">
                  <span>退出当前账号</span>
                </button>
              </div>
            </div>
          </el-popover>
        </div>
      </header>

      <main class="bg-content-canvas">
        <router-view v-slot="{ Component }">
          <keep-alive :include="['ExtractView', 'RadarView', 'DeviationView', 'QaChatView', 'BidComposerView', 'SimilarityCheckView']">
            <component :is="Component" />
          </keep-alive>
        </router-view>
      </main>
    </div>
  </div>

    <el-drawer
      v-model="mobileNavOpen"
      direction="ltr"
      :with-header="false"
      size="260px"
      class="bg-mobile-nav-drawer"
      append-to-body
    >
      <div class="bg-mobile-drawer-inner">
        <SidebarNavContent @navigate="mobileNavOpen = false" />
      </div>
    </el-drawer>

    <el-dialog
      v-model="pwdDialogOpen"
      title="修改登录密码"
      width="420px"
      append-to-body
      :close-on-click-modal="false"
    >
      <el-form label-position="top" @submit.prevent="submitPwdChange">
        <el-form-item label="当前原密码" required>
          <el-input
            v-model="pwdForm.old_password"
            type="password"
            show-password
            placeholder="请输入当前登录密码"
          />
        </el-form-item>
        <el-form-item label="新密码（至少 6 位字符）" required>
          <el-input
            v-model="pwdForm.new_password"
            type="password"
            show-password
            placeholder="请输入新密码"
          />
        </el-form-item>
        <el-form-item label="确认新密码" required>
          <el-input
            v-model="pwdForm.confirm_password"
            type="password"
            show-password
            placeholder="请再次输入新密码"
            @keyup.enter="submitPwdChange"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="pwdDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="pwdSubmitting" @click="submitPwdChange">确认修改</el-button>
      </template>
    </el-dialog>
  </el-config-provider>
</template>

<style scoped>
.bg-workspace-layout {
  display: grid;
  grid-template-columns: 248px 1fr;
  min-height: 100vh;
  background: var(--bg-canvas);
}

.bg-sidebar {
  background: var(--sb-bg);
  color: var(--sb-text);
  border-right: 1px solid var(--sb-border);
  display: flex;
  flex-direction: column;
  padding: 16px 12px;
  position: sticky;
  top: 0;
  height: 100vh;
  min-height: 0;
  overflow: hidden;
  transition: background-color 0.2s ease, color 0.2s ease;
}

.bg-main-stage {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.bg-topbar {
  height: 44px;
  background: var(--bg-panel);
  border-bottom: 1px solid var(--border-line);
  padding: 0 20px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  position: sticky;
  top: 0;
  z-index: 30;
}

.tb-left {
  display: flex;
  align-items: center;
  gap: 10px;
}

.tb-dept-pill {
  background: var(--brand-soft);
  color: var(--brand);
  border: 1px solid var(--brand-border);
  padding: 3px 10px;
  border-radius: 5px;
  font-size: 12px;
  font-weight: 700;
}

.tb-divider {
  color: var(--txt-muted);
}

.tb-page-title {
  font-size: 16px;
  font-weight: 800;
  color: var(--txt-strong);
}

.tb-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.tb-quick-btn {
  height: 34px;
  padding: 0 13px;
  border-radius: 6px;
  border: 1px solid var(--border-strong);
  background: #ffffff;
  color: var(--txt-body);
  font-size: 12.5px;
  font-weight: 700;
  cursor: pointer;
  transition: all 0.15s;
}

.tb-quick-btn:hover {
  border-color: var(--brand);
  color: var(--brand);
}

.tb-quick-btn.primary {
  background: var(--brand);
  border-color: var(--brand);
  color: #ffffff;
}

.tb-quick-btn.primary:hover {
  background: var(--brand-hover);
}

.tb-user-chip {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 5px 12px;
  background: var(--bg-subtle);
  border: 1px solid var(--border-line);
  border-radius: 6px;
}

.tb-user-chip.is-interactive {
  cursor: pointer;
  transition: all 0.15s ease;
}

.tb-user-chip.is-interactive:hover {
  border-color: var(--brand);
  background: #ffffff;
}

.u-caret {
  font-size: 11px;
  color: var(--txt-muted);
  margin-left: 2px;
}

.user-pop {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.user-pop-hd {
  padding-bottom: 8px;
  border-bottom: 1px solid #e2e8f0;
}

.up-name-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.up-display {
  font-size: 13.5px;
  font-weight: 800;
  color: #0f172a;
}

.up-meta {
  margin-top: 3px;
  font-size: 11.5px;
  color: #64748b;
}

.user-pop-actions {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.user-pop-btn {
  width: 100%;
  text-align: left;
  padding: 7px 10px;
  border-radius: 6px;
  border: none;
  background: transparent;
  color: #1e293b;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.14s ease;
}

.user-pop-btn:hover {
  background: #f1f5f9;
  color: var(--brand);
}

.user-pop-btn.is-danger {
  color: #b91c1c;
}

.user-pop-btn.is-danger:hover {
  background: #fef2f2;
  color: #991b1b;
}

.tb-notif-badge {
  display: inline-flex;
  align-items: center;
}

.tb-notif-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 29px;
  padding: 0 11px;
  border-radius: 6px;
  border: 1px solid var(--border-line);
  background: var(--bg-subtle);
  color: var(--txt-strong);
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  transition: all 0.15s ease;
}

.tb-notif-btn:hover {
  border-color: var(--brand);
  color: var(--brand);
}

.tb-notif-btn.is-running {
  background: #eff6ff;
  border-color: #93c5fd;
  color: #1d4ed8;
}

.notif-pulse-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #2563eb;
  animation: bgNotifPulse 1.4s ease-in-out infinite;
}

@keyframes bgNotifPulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: 0.4; transform: scale(0.8); }
}

.notif-pop {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.notif-pop-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 8px;
  border-bottom: 1px solid #e2e8f0;
}

.notif-pop-title {
  font-size: 13.5px;
  font-weight: 800;
  color: #0f172a;
}

.notif-pop-ops {
  display: flex;
  gap: 10px;
}

.notif-link-btn {
  border: none;
  background: transparent;
  color: #2563eb;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  padding: 0;
}

.notif-link-btn.muted {
  color: #64748b;
}

.notif-sec-lbl {
  font-size: 11px;
  font-weight: 800;
  color: #64748b;
  margin-bottom: 6px;
}

.notif-list {
  max-height: 300px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.notif-item {
  padding: 8px 10px;
  border-radius: 7px;
  border: 1px solid #e2e8f0;
  background: #f8fafc;
  cursor: pointer;
  transition: border-color 0.14s ease, background-color 0.14s ease;
}

.notif-item:hover {
  border-color: #93c5fd;
  background: #eff6ff;
}

.notif-item.is-unread {
  background: #f0f9ff;
  border-color: #7dd3fc;
}

.notif-item.is-active-job {
  background: #eff6ff;
  border-color: #bfdbfe;
  margin-bottom: 6px;
}

.notif-item.tone-error {
  border-left: 3px solid #dc2626;
}

.notif-item.tone-warning {
  border-left: 3px solid #d97706;
}

.notif-item.tone-success {
  border-left: 3px solid #16a34a;
}

.ni-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 3px;
}

.ni-kind {
  font-size: 11px;
  font-weight: 800;
  color: #1e40af;
}

.ni-time {
  font-size: 11px;
  color: #64748b;
}

.ni-title {
  font-size: 12.5px;
  font-weight: 700;
  color: #0f172a;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ni-summary {
  font-size: 11.5px;
  color: #475569;
  margin-top: 2px;
  line-height: 1.45;
}

.notif-empty {
  padding: 16px 8px;
  text-align: center;
  font-size: 12px;
  color: #94a3b8;
  line-height: 1.6;
}

.u-name {
  font-weight: 700;
  color: var(--txt-strong);
  font-size: 12.5px;
}

.u-role {
  font-size: 11px;
  font-weight: 800;
  padding: 1px 7px;
  border-radius: 4px;
}

.u-role.is-admin {
  background: #fee2e2;
  color: #991b1b;
}

.u-role.is-member {
  background: #e0f2fe;
  color: #075985;
}

.bg-content-canvas {
  flex: 1;
  padding: 14px 20px;
  max-width: 1640px;
  width: 100%;
  margin: 0 auto;
}

.tb-mobile-menu-btn {
  display: none;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border-radius: 6px;
  border: 1px solid var(--border-line);
  background: var(--bg-subtle);
  color: var(--txt-strong);
  cursor: pointer;
  flex-shrink: 0;
}

.tb-mobile-menu-btn:hover {
  border-color: var(--brand);
  color: var(--brand);
}

.bg-mobile-drawer-inner {
  height: 100%;
  padding: 16px 12px;
  background: var(--sb-bg);
  color: var(--sb-text);
  overflow-y: auto;
}

@media (max-width: 768px) {
  .bg-workspace-layout {
    grid-template-columns: 1fr;
  }

  .bg-sidebar.is-desktop-only {
    display: none;
  }

  .tb-mobile-menu-btn {
    display: inline-flex;
  }

  .bg-topbar {
    padding: 0 12px;
    height: 48px;
    gap: 8px;
  }

  .tb-left {
    min-width: 0;
    gap: 6px;
  }

  .tb-dept-pill,
  .tb-divider {
    display: none;
  }

  .tb-page-title {
    font-size: 13.5px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .tb-right {
    gap: 6px;
    flex-shrink: 0;
  }

  .tb-notif-btn {
    padding: 0 8px;
    font-size: 11.5px;
  }

  .tb-user-chip {
    padding: 4px 8px;
    gap: 4px;
  }

  .u-role {
    display: none;
  }

  .bg-content-canvas {
    padding: 12px 12px 24px;
  }
}
</style>