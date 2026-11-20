import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: () => import('@/views/LoginView.vue'),
    meta: { public: true, title: '工作台登录' },
  },
  {
    path: '/',
    redirect: '/dashboard',
  },
  {
    path: '/dashboard',
    name: 'dashboard',
    component: () => import('@/views/DashboardView.vue'),
    meta: { title: '防废标体检总览', group: '封标核验闭环' },
  },
  {
    path: '/extract',
    name: 'extract',
    component: () => import('@/views/ExtractView.vue'),
    meta: {
      title: '招标红线与★条款提取',
      moduleCode: 'F1',
    },
  },
  {
    path: '/checks',
    name: 'checks',
    component: () => import('@/views/CheckDetailView.vue'),
    meta: {
      title: '封标前防废标体检台',
      moduleCode: 'F2-F4',
    },
  },
  {
    path: '/deviation',
    name: 'deviation',
    component: () => import('@/views/DeviationView.vue'),
    meta: {
      title: '偏离表一键生成',
      moduleCode: 'F5',
    },
  },
  {
    path: '/radar',
    name: 'radar',
    component: () => import('@/views/RadarView.vue'),
    meta: {
      title: '投前控标雷达',
      moduleCode: 'F6',
    },
  },
  {
    path: '/qa',
    name: 'qa',
    component: () => import('@/views/QaChatView.vue'),
    meta: {
      title: '标书专家追问',
      moduleCode: 'F7',
    },
  },
  {
    path: '/similarity',
    name: 'similarity',
    component: () => import('@/views/SimilarityCheckView.vue'),
    meta: {
      title: '多标书交叉比对',
      moduleCode: 'COMPARE',
    },
  },
  {
    path: '/composer',
    name: 'composer',
    component: () => import('@/views/BidComposerView.vue'),
    meta: {
      title: '标书编制输出中心',
      moduleCode: 'COMPOSER',
    },
  },
  {
    path: '/rules',
    name: 'rules',
    component: () => import('@/views/RulesAndCertsView.vue'),
    meta: {
      title: '废标规则与证照底表',
      moduleCode: 'RULES',
    },
  },
  {
    path: '/reports',
    name: 'reports',
    component: () => import('@/views/ReportsAndAuditView.vue'),
    meta: {
      title: '封标交付中心与审计',
      moduleCode: 'DELIVER',
    },
  },
  {
    path: '/model-settings',
    name: 'model-settings',
    component: () => import('@/views/ModelSettingsView.vue'),
    meta: { title: '私有化与个人模型配置', group: '系统与安全' },
  },
  {
    path: '/change-password',
    name: 'change-password',
    component: () => import('@/views/ChangePasswordView.vue'),
    meta: { title: '修改账户密码', group: '系统与安全' },
  },
  {
    path: '/users',
    name: 'users',
    component: () => import('@/views/UsersManageView.vue'),
    meta: { title: '部门与账号管理', group: '系统与安全', requiresAdmin: true },
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.beforeEach((to) => {
  const authStore = useAuthStore()

  if (to.path === '/login') {
    if (authStore.isAuthenticated) {
      return { path: '/dashboard' }
    }
    return true
  }

  if (!authStore.isAuthenticated) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }

  if (to.meta.requiresAdmin && !authStore.isAdmin) {
    return { path: '/dashboard' }
  }

  return true
})

router.afterEach((to) => {
  const pageTitle = to.meta?.title as string | undefined
  document.title =
    to.path === '/login' || !pageTitle
      ? '智标 · 标书合规审查智能体'
      : `${pageTitle} - 智标 · 标书合规审查智能体`
})

export default router