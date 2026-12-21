<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { Collection, DataAnalysis, DocumentCopy } from '@element-plus/icons-vue'
import { useSystemStore } from '@/stores/system'

const route = useRoute()
const systemStore = useSystemStore()

const activeMenu = computed(() => {
  const path = route.path
  if (path.startsWith('/books')) return '/books'
  if (path.startsWith('/diff')) return '/diff'
  return '/dashboard'
})

const pageHeading = computed(() => (route.meta.title as string) || '质检工作台')

const engineStatusText = computed(() => {
  if (systemStore.healthLoading) return '探测中'
  if (!systemStore.aiHealth) return '引擎离线'
  return systemStore.aiHealth.dbOk ? '引擎就绪' : '数据库异常'
})

const engineDotClass = computed(() => {
  if (systemStore.healthLoading) return 'is-pending'
  if (!systemStore.aiHealth || !systemStore.aiHealth.dbOk) return 'is-offline'
  return 'is-online'
})

onMounted(() => {
  void systemStore.refreshAiHealth(true)
})
</script>

<template>
  <el-container class="workbench-shell">
    <el-aside class="workbench-sidebar" width="208px">
      <div class="brand-block">
        <div class="brand-mark">L</div>
        <div class="brand-text">
          <div class="brand-title">层级解读质检台</div>
          <div class="brand-meta">LangGraph Audit Console</div>
        </div>
      </div>

      <el-menu :default-active="activeMenu" router class="sidebar-menu">
        <el-menu-item index="/dashboard">
          <el-icon><DataAnalysis /></el-icon>
          <span>总览仪表盘</span>
        </el-menu-item>
        <el-menu-item index="/books">
          <el-icon><Collection /></el-icon>
          <span>书目与版权</span>
        </el-menu-item>
        <el-menu-item index="/diff">
          <el-icon><DocumentCopy /></el-icon>
          <span>Diff 审校台</span>
        </el-menu-item>
      </el-menu>
    </el-aside>

    <el-container>
      <el-header class="workbench-header">
        <div class="header-title">{{ pageHeading }}</div>
        <div class="header-actions">
          <button
            type="button"
            class="engine-indicator"
            title="点击刷新 AI 引擎健康状态"
            @click="systemStore.refreshAiHealth(true)"
          >
            <span class="status-dot" :class="engineDotClass" />
            <span>{{ engineStatusText }}</span>
          </button>
        </div>
      </el-header>

      <el-main class="workbench-main">
        <router-view />
      </el-main>
    </el-container>
  </el-container>
</template>

<style scoped>
.workbench-shell {
  min-height: 100vh;
}

.workbench-sidebar {
  background: var(--bg-surface);
  border-right: 1px solid var(--border-color);
  display: flex;
  flex-direction: column;
}

.brand-block {
  height: var(--header-height);
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 18px;
  border-bottom: 1px solid var(--border-color);
}

.brand-mark {
  width: 28px;
  height: 28px;
  border-radius: var(--radius-sm);
  background: var(--brand-primary);
  color: #ffffff;
  font-weight: 700;
  font-size: 14px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.brand-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.25;
}

.brand-meta {
  font-size: 11px;
  color: var(--text-muted);
  line-height: 1.2;
}

.sidebar-menu {
  border-right: none;
  padding: 12px 8px;
}

.workbench-header {
  height: var(--header-height);
  background: var(--bg-surface);
  border-bottom: 1px solid var(--border-color);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 24px;
}

.header-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.engine-indicator {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 6px 12px;
  border: 1px solid var(--border-color);
  border-radius: 999px;
  background: var(--bg-canvas);
  color: var(--text-secondary);
  font-size: 12px;
  cursor: pointer;
}

.engine-indicator:hover {
  border-color: var(--border-strong);
}

.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.status-dot.is-online {
  background: var(--semantic-success);
}

.status-dot.is-offline {
  background: var(--semantic-danger);
}

.status-dot.is-pending {
  background: var(--semantic-warning);
}

.workbench-main {
  padding: 20px;
  max-width: 1440px;
  width: 100%;
  margin: 0 auto;
  min-width: 0;
}

@media (max-width: 1100px) {
  .workbench-main {
    padding: 16px;
  }
}
</style>
