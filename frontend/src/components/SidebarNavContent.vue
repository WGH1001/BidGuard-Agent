<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { SIDEBAR_THEMES, useAppStore } from '@/stores/app'
import type { SidebarThemeMode } from '@/api/types'

const emit = defineEmits<{
  (e: 'navigate'): void
}>()

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const appStore = useAppStore()

interface NavItem {
  path: string
  label: string
  icon: string
  group: 'core' | 'asset' | 'system'
  adminOnly?: boolean
}

const NAV_ITEMS: NavItem[] = [
  { path: '/dashboard', label: '防废标体检总览', icon: 'M3 3h6v6H3V3zm8 0h6v4h-6V3zm0 6h6v8h-6V9zM3 11h6v6H3v-6z', group: 'core' },
  { path: '/extract', label: '招标红线与★提取', icon: 'M5 3h7l4 4v10a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1zm3 6h5m-5 3h5m-5 3h3', group: 'core' },
  { path: '/checks', label: '封标前防废标体检台', icon: 'M10 2.5l6.5 2.7v4.6c0 4.1-2.8 7.5-6.5 8.7-3.7-1.2-6.5-4.6-6.5-8.7V5.2L10 2.5zm-2.5 8l1.8 1.8 3.5-3.8', group: 'core' },
  { path: '/deviation', label: '偏离表一键生成', icon: 'M3.5 4.5h13v11h-13v-11zm0 4h13m-8.5-4v11', group: 'core' },
  { path: '/radar', label: '投前控标雷达', icon: 'M10 17a7 7 0 1 0 0-14 7 7 0 0 0 0 14zm0-3.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zm0-3.5l3.8-3.8', group: 'core' },
  { path: '/qa', label: '标书专家追问', icon: 'M4 5.5A1.5 1.5 0 0 1 5.5 4h9A1.5 1.5 0 0 1 16 5.5v6A1.5 1.5 0 0 1 14.5 13H9l-3.5 3v-3H5.5A1.5 1.5 0 0 1 4 11.5v-6z', group: 'core' },
  { path: '/similarity', label: '多标书交叉比对', icon: 'M7 4H4.5A1.5 1.5 0 0 0 3 5.5v9A1.5 1.5 0 0 0 4.5 16H7m6-12h2.5A1.5 1.5 0 0 1 17 5.5v9a1.5 1.5 0 0 1-1.5 1.5H13M10 3v14', group: 'core' },
  { path: '/composer', label: '标书编制输出中心', icon: 'M13.2 3.3a1.8 1.8 0 0 1 2.5 2.5L7.6 13.9l-3.6.9.9-3.6 8.3-7.9z', group: 'core' },
  { path: '/rules', label: '废标规则与证照底表', icon: 'M4.5 4h11v12h-11V4zm2.5 3.5h6m-6 3h6m-6 3h4', group: 'asset' },
  { path: '/reports', label: '封标交付中心与审计', icon: 'M3.5 6.5h13v9.5a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1V6.5zm2-3h9l1.5 3h-12l1.5-3zm2.5 7h4', group: 'asset' },
  { path: '/users', label: '部门与账号管理', icon: 'M7.5 9.5a3 3 0 1 0 0-6 3 3 0 0 0 0 6zm-4.5 6.5a4.5 4.5 0 0 1 9 0m3-7a2.2 2.2 0 1 0 0-4.4M16.5 16a3.5 3.5 0 0 0-2.5-3.3', group: 'system', adminOnly: true },
  { path: '/model-settings', label: '私有模型服务配置', icon: 'M10 6.8a3.2 3.2 0 1 0 0 6.4 3.2 3.2 0 0 0 0-6.4zm0-4.3v1.6m0 11.8v1.6m-7.5-7.5h1.6m11.8 0h1.6M4.7 4.7l1.1 1.1m8.4 8.4l1.1 1.1m0-10.6l-1.1 1.1m-8.4 8.4l-1.1 1.1', group: 'system' },
]

const coreNavs = computed(() => NAV_ITEMS.filter((i) => i.group === 'core'))
const assetNavs = computed(() => NAV_ITEMS.filter((i) => i.group === 'asset'))
const systemNavs = computed(() =>
  NAV_ITEMS.filter((i) => i.group === 'system' && (!i.adminOnly || authStore.isAdmin)),
)

function switchTheme(mode: SidebarThemeMode): void {
  appStore.setSidebarTheme(mode)
}

function go(path: string): void {
  void router.push(path)
  emit('navigate')
}
</script>

<template>
  <div class="sb-inner-col">
    <div class="sb-brand-block" @click="go('/dashboard')">
      <div class="sb-shield-mark">智</div>
      <div class="sb-brand-meta">
        <div class="sb-brand-name">智标</div>
        <div class="sb-brand-sub">标书合规审查与智能编制 Agent</div>
      </div>
    </div>

    <!-- 侧栏内嵌式三色主题切换器 -->
    <div class="sb-theme-switcher">
      <span class="sb-theme-label">侧栏外观</span>
      <div class="sb-theme-pills">
        <button
          v-for="t in SIDEBAR_THEMES"
          :key="t.key"
          type="button"
          class="sb-theme-btn"
          :class="{ active: appStore.sidebarTheme === t.key }"
          :title="t.label"
          @click="switchTheme(t.key)"
        >
          <span class="swatch-dot" :style="{ backgroundColor: t.swatch }"></span>
          <span>{{ t.label.slice(0, 2) }}</span>
        </button>
      </div>
    </div>

    <!-- 12 项菜单导航区 -->
    <nav class="sb-nav-scroll">
      <div class="sb-group-hd">封标防废标核心链路</div>
      <button
        v-for="item in coreNavs"
        :key="item.path"
        type="button"
        class="sb-nav-link"
        :class="{ 'is-active': route.path === item.path }"
        @click="go(item.path)"
      >
        <span class="nav-item-inner">
          <svg class="nav-svg" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">
            <path :d="item.icon" />
          </svg>
          <span class="nav-txt">{{ item.label }}</span>
        </span>
      </button>

      <div class="sb-group-hd">规则底座与封标归档</div>
      <button
        v-for="item in assetNavs"
        :key="item.path"
        type="button"
        class="sb-nav-link"
        :class="{ 'is-active': route.path === item.path }"
        @click="go(item.path)"
      >
        <span class="nav-item-inner">
          <svg class="nav-svg" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">
            <path :d="item.icon" />
          </svg>
          <span class="nav-txt">{{ item.label }}</span>
        </span>
      </button>

      <div class="sb-group-hd">模型与账户安全</div>
      <button
        v-for="item in systemNavs"
        :key="item.path"
        type="button"
        class="sb-nav-link"
        :class="{ 'is-active': route.path === item.path }"
        @click="go(item.path)"
      >
        <span class="nav-item-inner">
          <svg class="nav-svg" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">
            <path :d="item.icon" />
          </svg>
          <span class="nav-txt">{{ item.label }}</span>
        </span>
      </button>
    </nav>

    <!-- 侧栏底栏高对比度工程铭牌 -->
    <div class="sb-telemetry-foot">
      <div class="foot-line"><b>算术/效期沙盒：</b>确定性精算核验</div>
      <div class="foot-line"><b>防幻觉铁闸：</b>全文逐字溯源校验</div>
      <div class="foot-line"><b>商业标书保密：</b>支持内网私有模型网关</div>
    </div>
  </div>
</template>

<style scoped>
.sb-inner-col {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.sb-brand-block {
  display: flex;
  align-items: center;
  gap: 11px;
  padding: 8px 10px 14px;
  border-bottom: 1px solid var(--sb-border);
  cursor: pointer;
}

.sb-shield-mark {
  width: 36px;
  height: 36px;
  border-radius: 8px;
  background: var(--sb-active-bg);
  color: #ffffff;
  font-weight: 900;
  font-size: 14px;
  display: flex;
  align-items: center;
  justify-content: center;
  letter-spacing: 0.5px;
  flex-shrink: 0;
}

.sb-brand-name {
  font-size: 15.5px;
  font-weight: 900;
  color: var(--sb-text);
  line-height: 1.2;
}

.sb-brand-sub {
  font-size: 10.5px;
  color: var(--sb-muted);
  margin-top: 2px;
  white-space: nowrap;
  letter-spacing: -0.15px;
}

.sb-theme-switcher {
  margin: 10px 4px 8px;
  padding: 7px 8px;
  background: var(--sb-surface);
  border: 1px solid var(--sb-border);
  border-radius: 8px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.sb-theme-label {
  font-size: 10.5px;
  font-weight: 700;
  color: var(--sb-muted);
  letter-spacing: 0.02em;
  line-height: 1.2;
}

.sb-theme-pills {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 3px;
}

.sb-theme-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 4px 4px;
  border-radius: 5px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--sb-text-sec);
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color 0.15s, color 0.15s, border-color 0.15s;
}

.sb-theme-btn.active {
  background: var(--bg-panel);
  color: #0f172a;
  border-color: var(--sb-border);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08);
}

.swatch-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  border: 1px solid rgba(0, 0, 0, 0.25);
}

.sb-nav-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 4px 2px;
}

.sb-group-hd {
  font-size: 10.5px;
  font-weight: 800;
  color: var(--sb-muted);
  padding: 12px 10px 5px;
  letter-spacing: 0.6px;
}

.sb-nav-link {
  width: 100%;
  height: 36px;
  padding: 0 10px;
  margin-bottom: 3px;
  border-radius: 7px;
  border: none;
  background: transparent;
  color: var(--sb-text);
  font-size: 13px;
  font-weight: 600;
  display: flex;
  align-items: center;
  justify-content: space-between;
  cursor: pointer;
  transition: all 0.14s ease;
  text-align: left;
}

.nav-item-inner {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.nav-svg {
  width: 15px;
  height: 15px;
  flex-shrink: 0;
  opacity: 0.72;
}

.sb-nav-link.is-active .nav-svg {
  opacity: 1;
}

.sb-nav-link:hover {
  background: var(--sb-hover);
}

.sb-nav-link.is-active {
  background: var(--sb-active-bg);
  color: var(--sb-active-text);
  font-weight: 700;
}

.sb-telemetry-foot {
  margin-top: auto;
  padding: 11px 12px;
  background: var(--sb-surface);
  border: 1px solid var(--sb-border);
  border-radius: 8px;
  font-size: 11px;
  color: var(--sb-text-sec);
  line-height: 1.65;
}

.sb-telemetry-foot b {
  color: var(--sb-text);
  font-weight: 800;
}
</style>
