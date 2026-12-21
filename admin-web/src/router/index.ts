import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import WorkbenchLayout from '@/layout/WorkbenchLayout.vue'

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    component: WorkbenchLayout,
    redirect: '/dashboard',
    children: [
      {
        path: 'dashboard',
        name: 'dashboard',
        component: () => import('@/views/DashboardView.vue'),
        meta: { title: '总览仪表盘' },
      },
      {
        path: 'books',
        name: 'books',
        component: () => import('@/views/BooksView.vue'),
        meta: { title: '书目与版权工作台' },
      },
      {
        path: 'books/:bookId',
        name: 'book-detail',
        component: () => import('@/views/BookDetailView.vue'),
        meta: { title: '质检详情与任务监控' },
      },
      {
        path: 'diff',
        name: 'diff-review',
        component: () => import('@/views/DiffReviewView.vue'),
        meta: { title: '坐标级重写 Diff 审校台' },
      },
      {
        path: 'books/:bookId/chapters/:chapterNo/preview',
        name: 'reading-preview',
        component: () => import('@/views/ReadingPreviewView.vue'),
        meta: { title: '静态阅读与合规自检' },
      },
    ],
  },
  {
    path: '/:pathMatch(.*)*',
    redirect: '/dashboard',
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.afterEach((to) => {
  const title = to.meta.title as string | undefined
  document.title = title ? `${title} · 层级化解读质检工作台` : '层级化解读质检工作台'
})

export default router
