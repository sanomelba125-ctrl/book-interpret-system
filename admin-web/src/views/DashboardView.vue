<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { listBooks } from '@/api/books'
import { getDashboardOverview } from '@/api/dashboard'
import EChartBox from '@/components/EChartBox.vue'
import { useSystemStore } from '@/stores/system'
import type { BookSummaryDto, DashboardOverviewDto, VerdictType } from '@/types/api'
import { CHART_COLORS, CHART_FONT_FAMILY, type EChartsCoreOption } from '@/utils/chartTheme'
import { getTaskStatusMeta, POLICY_META, VERDICT_META } from '@/utils/copyright'
import { formatCostCny, formatPercent, formatUtcToLocal } from '@/utils/time'

const router = useRouter()
const systemStore = useSystemStore()

const loading = ref(false)
const overview = ref<DashboardOverviewDto | null>(null)
const books = ref<BookSummaryDto[]>([])
const loadErrors = ref<string[]>([])
let reqSeq = 0

const VERDICT_ORDER: VerdictType[] = ['SUPPORTED', 'DISPUTED', 'REFUTED', 'INSUFFICIENT']
const VERDICT_COLORS: Record<VerdictType, string> = {
  SUPPORTED: CHART_COLORS.emerald,
  DISPUTED: CHART_COLORS.amber,
  REFUTED: CHART_COLORS.crimson,
  INSUFFICIENT: CHART_COLORS.slate,
}

const verdictOption = computed<EChartsCoreOption | null>(() => {
  const dist = overview.value?.verdictDistribution
  if (!dist) return null
  const data = VERDICT_ORDER.map((key) => {
    const value = Number(dist[key] ?? 0)
    return {
      name: VERDICT_META[key].label,
      value,
      itemStyle: { color: VERDICT_COLORS[key] },
      label: { show: value > 0 },
      labelLine: { show: value > 0 },
    }
  })
  const total = data.reduce((sum, item) => sum + item.value, 0)
  if (total === 0) return null

  return {
    textStyle: { fontFamily: CHART_FONT_FAMILY, color: CHART_COLORS.text },
    tooltip: { trigger: 'item', formatter: '{b}: {c} 张 ({d}%)' },
    legend: {
      bottom: 0,
      itemWidth: 10,
      itemHeight: 10,
      textStyle: { color: CHART_COLORS.subtext, fontSize: 12 },
    },
    series: [
      {
        name: '批判核验裁决',
        type: 'pie',
        radius: ['52%', '74%'],
        center: ['50%', '44%'],
        avoidLabelOverlap: true,
        itemStyle: { borderColor: '#FFFFFF', borderWidth: 2 },
        label: { show: true, formatter: '{b}\n{c}', fontSize: 12, color: CHART_COLORS.text },
        data,
      },
    ],
  }
})

const progressOption = computed<EChartsCoreOption | null>(() => {
  if (!books.value.length) return null
  const items = books.value.slice(0, 12)
  const labels = items.map((b) => (b.title.length > 16 ? `${b.title.slice(0, 16)}…` : b.title))
  return {
    textStyle: { fontFamily: CHART_FONT_FAMILY, color: CHART_COLORS.text },
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
    legend: {
      bottom: 0,
      itemWidth: 12,
      itemHeight: 8,
      textStyle: { color: CHART_COLORS.subtext, fontSize: 12 },
    },
    grid: { top: 24, right: 20, bottom: 52, left: 42 },
    xAxis: {
      type: 'category',
      data: labels,
      axisLine: { lineStyle: { color: CHART_COLORS.grid } },
      axisLabel: {
        color: CHART_COLORS.subtext,
        fontSize: 12,
        interval: 0,
        width: 120,
        overflow: 'truncate',
      },
    },
    yAxis: {
      type: 'value',
      minInterval: 1,
      splitLine: { lineStyle: { color: CHART_COLORS.grid, type: 'dashed' } },
      axisLabel: { color: CHART_COLORS.muted, fontSize: 12 },
    },
    series: [
      {
        name: '已编译章数',
        type: 'bar',
        barMaxWidth: 28,
        itemStyle: { color: CHART_COLORS.indigo, borderRadius: [4, 4, 0, 0] },
        data: items.map((b) => b.completedChapterCount),
      },
      {
        name: '总章数',
        type: 'bar',
        barMaxWidth: 28,
        itemStyle: { color: '#CBD5E1', borderRadius: [4, 4, 0, 0] },
        data: items.map((b) => b.totalChapters),
      },
    ],
  }
})

async function loadDashboard(refreshHealth = false): Promise<void> {
  const seq = ++reqSeq
  loading.value = true
  const nextErrors: string[] = []
  const requests: Promise<unknown>[] = [
    getDashboardOverview({ silent: true }),
    listBooks({ silent: true }),
  ]
  if (refreshHealth) {
    requests.push(systemStore.refreshAiHealth(true))
  }
  const [ovRes, bkRes] = await Promise.allSettled(requests)
  if (seq !== reqSeq) {
    return
  }
  if (ovRes.status === 'fulfilled') {
    overview.value = ovRes.value as DashboardOverviewDto
  } else {
    nextErrors.push(`总览指标加载失败：${ovRes.reason instanceof Error ? ovRes.reason.message : '未知错误'}`)
  }
  if (bkRes.status === 'fulfilled') {
    books.value = bkRes.value as BookSummaryDto[]
  } else {
    nextErrors.push(`书目列表加载失败：${bkRes.reason instanceof Error ? bkRes.reason.message : '未知错误'}`)
  }
  loadErrors.value = nextErrors
  loading.value = false
}

function openBookDetail(bookId: string): void {
  void router.push(`/books/${encodeURIComponent(bookId)}`)
}

function openDiff(bookId: string): void {
  void router.push({ path: '/diff', query: { bookId } })
}

onMounted(() => {
  void loadDashboard()
})
</script>

<template>
  <div class="dashboard-page">
    <section class="workbench-card">
      <div class="page-header">
        <div>
          <h1 class="page-title">全库质量与遥测总览</h1>
          <p class="page-subtitle">汇聚书目版权分布、双轨核验评分、四档裁决结构与大模型调用成本。</p>
        </div>
        <div class="header-ops">
          <el-button size="small" :loading="loading" @click="loadDashboard(true)">刷新数据</el-button>
          <el-button size="small" type="primary" @click="router.push('/books')">管理书目</el-button>
        </div>
      </div>

      <el-alert
        v-for="(msg, idx) in loadErrors"
        :key="idx"
        :title="msg"
        type="warning"
        :closable="false"
        show-icon
        class="err-banner"
      />

      <div class="kpi-grid tabular-nums">
        <div class="kpi-item">
          <div class="kpi-label">收录图书</div>
          <div class="kpi-value">{{ overview?.totalBooks ?? '—' }}</div>
          <div class="kpi-meta">
            公版 {{ overview?.publicDomainCount ?? 0 }} · 沙箱 {{ overview?.restrictedSandboxCount ?? 0 }}
          </div>
        </div>
        <div class="kpi-item">
          <div class="kpi-label">已编译章节</div>
          <div class="kpi-value">{{ overview?.totalCompiledChapters ?? '—' }}</div>
          <div class="kpi-meta">可阅读静态资产覆盖章数</div>
        </div>
        <div class="kpi-item">
          <div class="kpi-label">全库均忠实度</div>
          <div class="kpi-value">{{ formatPercent(overview?.avgFaithfulnessScore) }}</div>
          <div class="kpi-meta">第一轨事实一致性均值</div>
        </div>
        <div class="kpi-item">
          <div class="kpi-label">全库均完整性</div>
          <div class="kpi-value">{{ formatPercent(overview?.avgCompletenessScore) }}</div>
          <div class="kpi-meta">核心要点覆盖率均值</div>
        </div>
        <div class="kpi-item">
          <div class="kpi-label">批判核验卡片</div>
          <div class="kpi-value">{{ overview?.totalCritiqueCards ?? '—' }}</div>
          <div class="kpi-meta">第二轨含 HTTPS 证据卡总数</div>
        </div>
        <div class="kpi-item">
          <div class="kpi-label">限流降级率 / 预估费用</div>
          <div class="kpi-value">{{ formatPercent(overview?.fallbackRate) }}</div>
          <div class="kpi-meta">
            {{ overview?.fallbackCalls ?? 0 }}/{{ overview?.totalLlmCalls ?? 0 }} 次 ·
            {{ formatCostCny(overview?.totalEstimatedCostCny) }}
          </div>
        </div>
      </div>

      <div class="engine-bar tabular-nums">
        <div class="engine-bar-title">AI 引擎运行态（脱敏摘要）</div>
        <template v-if="systemStore.aiHealth">
          <span class="meta-chip">状态：{{ systemStore.aiHealth.status }}</span>
          <span class="meta-chip">数据库：{{ systemStore.aiHealth.dbDialect }} ({{ systemStore.aiHealth.dbOk ? '正常' : '异常' }})</span>
          <span class="meta-chip mono">生成：{{ systemStore.aiHealth.llmGenModel || '未配置' }}</span>
          <span class="meta-chip mono">评估：{{ systemStore.aiHealth.llmEvalModel || '未配置' }}</span>
          <span class="meta-chip mono">嵌入：{{ systemStore.aiHealth.embeddingProvider || 'local_hash' }}</span>
          <span class="meta-chip">活跃任务：{{ systemStore.aiHealth.activeJobs }}</span>
        </template>
        <span v-else class="meta-muted">{{ systemStore.healthError || '引擎状态暂不可用' }}</span>
        <el-button
          link
          type="primary"
          size="small"
          class="probe-btn"
          :loading="systemStore.healthLoading"
          @click="systemStore.refreshAiHealth(true)"
        >
          探测健康
        </el-button>
      </div>
    </section>

    <div class="chart-grid">
      <section class="workbench-card">
        <div class="panel-head">
          <h2 class="panel-title">全库批判核验四档裁决分布</h2>
          <span class="panel-note">Track 2 · 外部证据链汇总</span>
        </div>
        <EChartBox :option="verdictOption" height="300px" empty-text="当前尚无第二轨批判核验卡片" />
      </section>

      <section class="workbench-card">
        <div class="panel-head">
          <h2 class="panel-title">各书目编译进度对比</h2>
          <span class="panel-note">已编译可读章数 / 解析总章数</span>
        </div>
        <EChartBox :option="progressOption" height="300px" empty-text="当前书库为空，请先上传图书" />
      </section>
    </div>

    <section class="workbench-card">
      <div class="panel-head">
        <h2 class="panel-title">书目快捷质检入口</h2>
        <el-button link type="primary" @click="router.push('/books')">查看全部</el-button>
      </div>

      <el-table :data="books" stripe class="tabular-nums">
        <el-table-column prop="bookId" label="bookId" width="120" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono">{{ row.bookId }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="title" label="书名" min-width="170" show-overflow-tooltip />
        <el-table-column label="版权策略" width="92">
          <template #default="{ row }">
            <el-tag
              :type="POLICY_META[row.copyrightPolicy as keyof typeof POLICY_META]?.tagType ?? 'warning'"
              size="small"
              effect="plain"
            >
              {{ POLICY_META[row.copyrightPolicy as keyof typeof POLICY_META]?.label ?? row.copyrightPolicy }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="编译进度" width="96">
          <template #default="{ row }">
            {{ row.completedChapterCount }} / {{ row.totalChapters }}
          </template>
        </el-table-column>
        <el-table-column label="最新任务状态" width="108">
          <template #default="{ row }">
            <el-tag :type="getTaskStatusMeta(row.latestTaskStatus).tagType" size="small">
              {{ getTaskStatusMeta(row.latestTaskStatus).label }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="最近更新 (CST)" width="156">
          <template #default="{ row }">
            {{ formatUtcToLocal(row.latestTaskUpdatedAt ?? row.createdAt) }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="136">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openBookDetail(row.bookId)">质检详情</el-button>
            <el-button link type="primary" size="small" @click="openDiff(row.bookId)">Diff 审校</el-button>
          </template>
        </el-table-column>
      </el-table>
    </section>
  </div>
</template>

<style scoped>
.dashboard-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.header-ops {
  display: flex;
  align-items: center;
  gap: 8px;
}

.err-banner {
  margin-bottom: 12px;
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.kpi-item {
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  padding: 14px 16px;
  background: var(--bg-canvas);
}

.kpi-label {
  font-size: 12px;
  color: var(--text-muted);
}

.kpi-value {
  margin-top: 6px;
  font-size: 22px;
  font-weight: 600;
  color: var(--text-primary);
}

.kpi-meta {
  margin-top: 4px;
  font-size: 12px;
  color: var(--text-secondary);
}

.engine-bar {
  margin-top: 14px;
  padding: 10px 12px;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  background: var(--bg-subtle);
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  font-size: 12px;
}

.engine-bar-title {
  font-weight: 600;
  color: var(--text-primary);
  white-space: nowrap;
  flex-shrink: 0;
}

.meta-chip {
  padding: 2px 6px;
  border-radius: 4px;
  background: var(--bg-surface);
  border: 1px solid var(--border-color);
  color: var(--text-secondary);
  white-space: nowrap;
  flex-shrink: 0;
}

.probe-btn {
  margin-left: auto;
  flex-shrink: 0;
  white-space: nowrap;
}

.meta-muted {
  color: var(--text-muted);
}

.chart-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}

.panel-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.panel-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.panel-note {
  font-size: 12px;
  color: var(--text-muted);
}

@media (max-width: 1024px) {
  .chart-grid {
    grid-template-columns: 1fr;
  }

  .kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 640px) {
  .kpi-grid {
    grid-template-columns: 1fr;
  }
}
</style>
