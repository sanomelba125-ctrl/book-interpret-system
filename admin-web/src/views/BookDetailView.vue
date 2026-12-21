<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  getBookConcepts,
  getBookDetail,
  listBookChapters,
} from '@/api/books'
import { listBookTasks, triggerBookCompile, triggerChapterRefresh } from '@/api/compile'
import { getBookMetrics } from '@/api/dashboard'
import { getParagraphPreview } from '@/api/reading'
import EChartBox from '@/components/EChartBox.vue'
import { useTaskPolling } from '@/composables/useTaskPolling'
import type {
  BookConceptsDto,
  BookDetailDto,
  ChapterItemDto,
  CompileMode,
  DashboardMetricsDto,
  ParagraphPreviewDto,
  TaskSummaryItemDto,
  VerdictType,
} from '@/types/api'
import { CHART_COLORS, CHART_FONT_FAMILY, type EChartsCoreOption } from '@/utils/chartTheme'
import {
  getTaskStatusMeta,
  isActiveTaskStatus,
  parseChaptersCsv,
  POLICY_META,
  VERDICT_META,
} from '@/utils/copyright'
import { notifySuccess, notifyWarning } from '@/utils/feedback'
import { formatCostCny, formatDurationMs, formatPercent, formatUtcToLocal } from '@/utils/time'

const route = useRoute()
const router = useRouter()

const bookId = computed(() => String(route.params.bookId ?? ''))
const validTabs = ['chapters', 'tasks', 'metrics', 'concepts'] as const
type DetailTab = (typeof validTabs)[number]

function resolveTabFromQuery(): DetailTab {
  const raw = String(route.query.tab ?? 'chapters')
  return (validTabs as readonly string[]).includes(raw) ? (raw as DetailTab) : 'chapters'
}

const activeTab = ref<DetailTab>(resolveTabFromQuery())
const detail = ref<BookDetailDto | null>(null)
const chapters = ref<ChapterItemDto[]>([])
const tasks = ref<TaskSummaryItemDto[]>([])
const metrics = ref<DashboardMetricsDto | null>(null)
const conceptsDto = ref<BookConceptsDto | null>(null)

const selectedTaskId = ref<string>(typeof route.query.taskId === 'string' ? route.query.taskId : '')
const metricsTaskId = ref<string>('')
const conceptsTaskId = ref<string>('')
const conceptKeyword = ref('')
const loadingOverview = ref(false)
const loadingMetrics = ref(false)
const loadingConcepts = ref(false)

let bookSeq = 0
let metricsSeq = 0
let conceptsSeq = 0
let previewSeq = 0

const hasActiveCompileTask = computed(
  () =>
    isActiveTaskStatus(detail.value?.latestTask?.status) ||
    isActiveTaskStatus(poller.task.value?.status) ||
    tasks.value.some((item) => isActiveTaskStatus(item.status)),
)

const poller = useTaskPolling({
  intervalMs: 2000,
  onTerminal: () => {
    void loadBookCore()
    if (activeTab.value === 'metrics') {
      void loadMetrics()
    } else {
      metrics.value = null
    }
    if (activeTab.value === 'concepts') {
      void loadConcepts()
    } else {
      conceptsDto.value = null
    }
  },
})

function syncQuery(tab: DetailTab, taskId?: string): void {
  const query: Record<string, string> = { tab }
  if (taskId) {
    query.taskId = taskId
  }
  void router.replace({ path: `/books/${encodeURIComponent(bookId.value)}`, query })
}

function handleTabChange(name: string | number): void {
  const next = String(name) as DetailTab
  activeTab.value = next
  syncQuery(next, selectedTaskId.value || undefined)
  if (next === 'metrics' && !metrics.value) {
    void loadMetrics()
  }
  if (next === 'concepts' && !conceptsDto.value) {
    void loadConcepts()
  }
}

async function loadBookCore(): Promise<void> {
  if (!bookId.value) return
  const seq = ++bookSeq
  const targetBookId = bookId.value
  loadingOverview.value = true
  try {
    const [d, ch, tk] = await Promise.all([
      getBookDetail(targetBookId),
      listBookChapters(targetBookId),
      listBookTasks(targetBookId, 50),
    ])
    if (seq !== bookSeq) {
      return
    }
    detail.value = d
    chapters.value = ch
    tasks.value = tk

    if (!selectedTaskId.value || !tk.some((item) => item.taskId === selectedTaskId.value)) {
      selectedTaskId.value = tk[0]?.taskId ?? ''
    }
    if (selectedTaskId.value) {
      poller.start(selectedTaskId.value)
    } else {
      poller.start('')
    }
  } catch {
    if (seq !== bookSeq) {
      return
    }
    detail.value = null
    chapters.value = []
    tasks.value = []
    selectedTaskId.value = ''
    poller.start('')
  } finally {
    if (seq === bookSeq) {
      loadingOverview.value = false
    }
  }
}

async function loadMetrics(): Promise<void> {
  if (!bookId.value) return
  const seq = ++metricsSeq
  const targetBookId = bookId.value
  const targetTaskId = metricsTaskId.value || undefined
  loadingMetrics.value = true
  try {
    const data = await getBookMetrics(targetBookId, targetTaskId)
    if (seq !== metricsSeq) {
      return
    }
    metrics.value = data
  } catch {
    if (seq !== metricsSeq) {
      return
    }
    metrics.value = null
  } finally {
    if (seq === metricsSeq) {
      loadingMetrics.value = false
    }
  }
}

async function loadConcepts(): Promise<void> {
  if (!bookId.value) return
  const seq = ++conceptsSeq
  const targetBookId = bookId.value
  const targetTaskId = conceptsTaskId.value || undefined
  loadingConcepts.value = true
  try {
    const data = await getBookConcepts(targetBookId, targetTaskId)
    if (seq !== conceptsSeq) {
      return
    }
    conceptsDto.value = data
  } catch {
    if (seq !== conceptsSeq) {
      return
    }
    conceptsDto.value = null
  } finally {
    if (seq === conceptsSeq) {
      loadingConcepts.value = false
    }
  }
}

function selectTask(taskId: string): void {
  selectedTaskId.value = taskId
  syncQuery(activeTab.value, taskId)
  poller.start(taskId)
}

const taskProgressPct = computed(() => {
  const t = poller.task.value
  if (!t || t.totalChapters <= 0) return 0
  return Math.min(100, Math.max(0, Math.round((t.completedChapters / t.totalChapters) * 100)))
})

const cacheHitRate = computed(() => {
  const m = poller.task.value?.metrics
  if (!m || m.promptTokens <= 0) return null
  return m.cacheHitTokens / m.promptTokens
})

function shortHash(val: string | null | undefined): string {
  if (!val) return '—'
  return val.length > 10 ? `${val.slice(0, 10)}…` : val
}

async function copyHash(val: string | null | undefined): Promise<void> {
  if (!val) return
  try {
    await navigator.clipboard.writeText(val)
    notifySuccess('已复制完整 SHA-256')
  } catch {
    notifyWarning('剪贴板不可用，请手动复制')
  }
}

/* ==================== ECharts 选项 ==================== */
const scoreChartOption = computed<EChartsCoreOption | null>(() => {
  const list = metrics.value?.chapters ?? []
  if (!list.length) return null
  return {
    textStyle: { fontFamily: CHART_FONT_FAMILY, color: CHART_COLORS.text },
    tooltip: { trigger: 'axis' },
    legend: {
      bottom: 0,
      textStyle: { color: CHART_COLORS.subtext, fontSize: 12 },
    },
    grid: { top: 24, right: 24, bottom: 44, left: 48 },
    xAxis: {
      type: 'category',
      data: list.map((c) => `第${c.chapterNo}章`),
      axisLine: { lineStyle: { color: CHART_COLORS.grid } },
    },
    yAxis: {
      type: 'value',
      min: 0,
      max: 1,
      splitLine: { lineStyle: { color: CHART_COLORS.grid, type: 'dashed' } },
    },
    series: [
      {
        name: '忠实度',
        type: 'line',
        smooth: true,
        symbolSize: 7,
        itemStyle: { color: CHART_COLORS.indigo },
        data: list.map((c) => c.faithfulnessScore),
        markLine: {
          silent: true,
          symbol: 'none',
          lineStyle: { color: CHART_COLORS.amber, type: 'dashed' },
          label: { formatter: '阈值 0.85', position: 'insideEndTop', color: CHART_COLORS.amber },
          data: [{ yAxis: 0.85 }],
        },
      },
      {
        name: '完整性',
        type: 'line',
        smooth: true,
        symbolSize: 7,
        itemStyle: { color: CHART_COLORS.emerald },
        data: list.map((c) => c.completenessScore),
      },
    ],
  }
})

const rewriteChartOption = computed<EChartsCoreOption | null>(() => {
  const list = metrics.value?.chapters ?? []
  if (!list.length) return null
  return {
    textStyle: { fontFamily: CHART_FONT_FAMILY, color: CHART_COLORS.text },
    tooltip: { trigger: 'axis' },
    legend: { bottom: 0, textStyle: { color: CHART_COLORS.subtext, fontSize: 12 } },
    grid: { top: 38, right: 52, bottom: 44, left: 46 },
    xAxis: {
      type: 'category',
      data: list.map((c) => `第${c.chapterNo}章`),
      axisLine: { lineStyle: { color: CHART_COLORS.grid } },
    },
    yAxis: [
      {
        type: 'value',
        name: '次数',
        nameGap: 12,
        minInterval: 1,
        splitLine: { lineStyle: { color: CHART_COLORS.grid, type: 'dashed' } },
      },
      {
        type: 'value',
        name: '简洁比',
        nameGap: 12,
        splitLine: { show: false },
      },
    ],
    series: [
      {
        name: '重写轮次',
        type: 'bar',
        barMaxWidth: 22,
        itemStyle: { color: CHART_COLORS.indigoSoft },
        data: list.map((c) => c.rewriteRounds),
      },
      {
        name: '降级块数',
        type: 'bar',
        barMaxWidth: 22,
        itemStyle: { color: CHART_COLORS.amber },
        data: list.map((c) => c.degradedBlockCount),
      },
      {
        name: '简洁度压缩比',
        type: 'line',
        yAxisIndex: 1,
        smooth: true,
        itemStyle: { color: CHART_COLORS.slate },
        data: list.map((c) => c.concisenessRatio),
      },
    ],
  }
})

const bookVerdictOption = computed<EChartsCoreOption | null>(() => {
  const dist = metrics.value?.verdictDistribution
  if (!dist) return null
  const order: VerdictType[] = ['SUPPORTED', 'DISPUTED', 'REFUTED', 'INSUFFICIENT']
  const colors: Record<VerdictType, string> = {
    SUPPORTED: CHART_COLORS.emerald,
    DISPUTED: CHART_COLORS.amber,
    REFUTED: CHART_COLORS.crimson,
    INSUFFICIENT: CHART_COLORS.slate,
  }
  const data = order.map((key) => {
    const value = Number(dist[key] ?? 0)
    return {
      name: VERDICT_META[key].label,
      value,
      itemStyle: { color: colors[key] },
      label: { show: value > 0 },
      labelLine: { show: value > 0 },
    }
  })
  if (data.reduce((s, i) => s + i.value, 0) === 0) return null

  return {
    textStyle: { fontFamily: CHART_FONT_FAMILY, color: CHART_COLORS.text },
    tooltip: { trigger: 'item', formatter: '{b}: {c} 张 ({d}%)' },
    legend: { bottom: 0, textStyle: { color: CHART_COLORS.subtext, fontSize: 12 } },
    series: [
      {
        name: '本书裁决分布',
        type: 'pie',
        radius: ['48%', '72%'],
        center: ['50%', '44%'],
        itemStyle: { borderColor: '#FFFFFF', borderWidth: 2 },
        label: { formatter: '{b}\n{c}', fontSize: 12 },
        data,
      },
    ],
  }
})

const elapsedChartOption = computed<EChartsCoreOption | null>(() => {
  const list = metrics.value?.chapters ?? []
  if (!list.length) return null
  return {
    textStyle: { fontFamily: CHART_FONT_FAMILY, color: CHART_COLORS.text },
    tooltip: { trigger: 'axis', valueFormatter: (v: unknown) => `${Math.round(Number(v ?? 0))} ms` },
    grid: { top: 38, right: 20, bottom: 36, left: 60 },
    xAxis: {
      type: 'category',
      data: list.map((c) => `第${c.chapterNo}章`),
      axisLine: { lineStyle: { color: CHART_COLORS.grid } },
    },
    yAxis: {
      type: 'value',
      name: 'ms',
      nameGap: 12,
      splitLine: { lineStyle: { color: CHART_COLORS.grid, type: 'dashed' } },
    },
    series: [
      {
        name: '编译耗时',
        type: 'bar',
        barMaxWidth: 28,
        itemStyle: { color: CHART_COLORS.indigo, borderRadius: [4, 4, 0, 0] },
        data: list.map((c) => c.elapsedMs),
      },
    ],
  }
})

/* ==================== 概念词典过滤 & 段落预览 ==================== */
const filteredConcepts = computed(() => {
  const list = conceptsDto.value?.concepts ?? []
  const kw = conceptKeyword.value.trim().toLowerCase()
  if (!kw) return list
  return list.filter(
    (item) =>
      item.concept.toLowerCase().includes(kw) ||
      item.briefDef.toLowerCase().includes(kw) ||
      item.aliases.some((a) => a.toLowerCase().includes(kw)),
  )
})

const previewVisible = ref(false)
const previewLoading = ref(false)
const previewData = ref<ParagraphPreviewDto | null>(null)

async function openParagraphPreview(paraId: string): Promise<void> {
  const seq = ++previewSeq
  const targetBookId = bookId.value
  previewVisible.value = true
  previewLoading.value = true
  previewData.value = null
  try {
    const data = await getParagraphPreview(targetBookId, paraId)
    if (seq !== previewSeq) {
      return
    }
    previewData.value = data
  } catch {
    if (seq === previewSeq) {
      previewVisible.value = false
    }
  } finally {
    if (seq === previewSeq) {
      previewLoading.value = false
    }
  }
}

/* ==================== 整书编译 & 单章增量刷新 ==================== */
const compileVisible = ref(false)
const compileSubmitting = ref(false)
const compileForm = reactive<{
  mode: CompileMode
  chaptersCsv: string
  enableTrack2: boolean
  aggPromptVersion: string
  forceRecompute: boolean
  maxRewriteRounds: number
}>({
  mode: 'offline',
  chaptersCsv: '',
  enableTrack2: true,
  aggPromptVersion: '',
  forceRecompute: false,
  maxRewriteRounds: 2,
})

function openBookCompileDialog(): void {
  compileForm.mode = 'offline'
  compileForm.chaptersCsv = ''
  compileForm.enableTrack2 = true
  compileForm.aggPromptVersion = ''
  compileForm.forceRecompute = false
  compileForm.maxRewriteRounds = 2
  compileVisible.value = true
}

async function submitBookCompile(): Promise<void> {
  const parsedChapters = parseChaptersCsv(compileForm.chaptersCsv)
  if (parsedChapters === null) {
    notifyWarning('指定章节请输入正整数（1–10000），如 1,2')
    return
  }
  const targetBookId = bookId.value
  compileSubmitting.value = true
  try {
    const res = await triggerBookCompile(targetBookId, {
      mode: compileForm.mode,
      chapters: parsedChapters,
      enableTrack2: compileForm.enableTrack2,
      forceRecompute: compileForm.forceRecompute,
      aggPromptVersion: compileForm.aggPromptVersion.trim() || undefined,
      maxRewriteRounds: compileForm.maxRewriteRounds,
    })
    notifySuccess(`已启动编译任务 ${res.taskId}`)
    if (bookId.value !== targetBookId) {
      return
    }
    compileVisible.value = false
    selectedTaskId.value = res.taskId
    activeTab.value = 'tasks'
    syncQuery('tasks', res.taskId)
    await loadBookCore()
  } catch {
    // 拦截器提示
  } finally {
    compileSubmitting.value = false
  }
}

const refreshVisible = ref(false)
const refreshSubmitting = ref(false)
const refreshForm = reactive<{
  chapterNo: number
  taskId: string
  mode: CompileMode
  enableTrack2: boolean
  aggPromptVersion: string
  forceRecompute: boolean
  maxRewriteRounds: number
}>({
  chapterNo: 1,
  taskId: '',
  mode: 'offline',
  enableTrack2: true,
  aggPromptVersion: '',
  forceRecompute: false,
  maxRewriteRounds: 2,
})

function openRefreshDialog(ch: ChapterItemDto): void {
  refreshForm.chapterNo = ch.chapterNo
  refreshForm.taskId = ch.latestTaskId ?? selectedTaskId.value
  refreshForm.mode = 'offline'
  refreshForm.enableTrack2 = true
  refreshForm.aggPromptVersion = ''
  refreshForm.forceRecompute = false
  refreshForm.maxRewriteRounds = 2
  refreshVisible.value = true
}

async function submitChapterRefresh(): Promise<void> {
  const targetBookId = bookId.value
  const targetChapterNo = refreshForm.chapterNo
  refreshSubmitting.value = true
  try {
    const res = await triggerChapterRefresh(targetBookId, targetChapterNo, {
      taskId: refreshForm.taskId.trim() || undefined,
      mode: refreshForm.mode,
      enableTrack2: refreshForm.enableTrack2,
      aggPromptVersion: refreshForm.aggPromptVersion.trim() || undefined,
      forceRecompute: refreshForm.forceRecompute,
      maxRewriteRounds: refreshForm.maxRewriteRounds,
    })
    notifySuccess(`已提交第 ${targetChapterNo} 章刷新任务 ${res.taskId}`)
    if (bookId.value !== targetBookId) {
      return
    }
    refreshVisible.value = false
    selectedTaskId.value = res.taskId
    activeTab.value = 'tasks'
    syncQuery('tasks', res.taskId)
    await loadBookCore()
  } catch {
    // 拦截器提示
  } finally {
    refreshSubmitting.value = false
  }
}

function guardCompileClose(done: () => void): void {
  if (!compileSubmitting.value) {
    done()
  }
}

function guardRefreshClose(done: () => void): void {
  if (!refreshSubmitting.value) {
    done()
  }
}

function openReadingPreview(chapterNo: number): void {
  void router.push(`/books/${encodeURIComponent(bookId.value)}/chapters/${chapterNo}/preview`)
}

function openDiffReview(chapterNo?: number, taskId?: string | null): void {
  const query: Record<string, string> = { bookId: bookId.value }
  if (taskId) query.taskId = taskId
  if (chapterNo) query.chapterNo = String(chapterNo)
  void router.push({ path: '/diff', query })
}

watch(bookId, () => {
  bookSeq += 1
  metricsSeq += 1
  conceptsSeq += 1
  previewSeq += 1
  poller.start('')
  detail.value = null
  chapters.value = []
  tasks.value = []
  selectedTaskId.value = ''
  metricsTaskId.value = ''
  conceptsTaskId.value = ''
  conceptKeyword.value = ''
  metrics.value = null
  conceptsDto.value = null
  previewData.value = null
  loadingMetrics.value = false
  loadingConcepts.value = false
  previewLoading.value = false
  refreshVisible.value = false
  previewVisible.value = false
  compileVisible.value = false
  void loadBookCore()
  if (activeTab.value === 'metrics') {
    void loadMetrics()
  }
  if (activeTab.value === 'concepts') {
    void loadConcepts()
  }
})

watch(
  () => route.query.tab,
  () => {
    const next = resolveTabFromQuery()
    if (activeTab.value !== next) {
      activeTab.value = next
      if (next === 'metrics' && !metrics.value) {
        void loadMetrics()
      }
      if (next === 'concepts' && !conceptsDto.value) {
        void loadConcepts()
      }
    }
  },
)

onMounted(() => {
  void loadBookCore()
  if (activeTab.value === 'metrics') {
    void loadMetrics()
  }
  if (activeTab.value === 'concepts') {
    void loadConcepts()
  }
})
</script>

<template>
  <div class="detail-page">
    <section v-loading="loadingOverview" class="workbench-card">
      <div class="summary-top">
        <div>
          <el-button link size="small" @click="router.push('/books')">← 返回书目列表</el-button>
          <h1 class="page-title">{{ detail?.title || bookId }}</h1>
          <div class="summary-meta tabular-nums">
            <span class="mono">{{ bookId }}</span>
            <span>·</span>
            <span>{{ detail?.author || '未知作者' }}</span>
            <el-tag
              v-if="detail"
              :type="POLICY_META[detail.copyrightPolicy]?.tagType ?? 'warning'"
              size="small"
              effect="plain"
            >
              {{ POLICY_META[detail.copyrightPolicy]?.label ?? detail.copyrightPolicy }}
            </el-tag>
            <span v-if="detail">解析章数：{{ detail.parsedChapterCount }} / 总章数：{{ detail.totalChapters }}</span>
            <span v-if="detail && !detail.hasSourceFile" class="src-missing">源文件缺失</span>
          </div>
        </div>
        <div class="summary-actions">
          <el-button @click="openDiffReview(undefined, selectedTaskId)">Diff 审校</el-button>
          <el-button
            type="primary"
            :disabled="!detail?.hasSourceFile || hasActiveCompileTask"
            @click="openBookCompileDialog"
          >
            发起编译
          </el-button>
        </div>
      </div>
    </section>

    <section class="workbench-card">
      <el-tabs :model-value="activeTab" @tab-change="handleTabChange">
        <!-- Tab 1: 章节与单章刷新 -->
        <el-tab-pane label="章节与单章刷新" name="chapters">
          <el-table :data="chapters" stripe class="tabular-nums chapters-table">
            <el-table-column prop="chapterNo" label="章" width="42" />
            <el-table-column prop="chapterTitle" label="章节标题" min-width="130" show-overflow-tooltip />
            <el-table-column label="节 / 段 / 字" width="124">
              <template #default="{ row }">
                <span class="cell-compact-nowrap">
                  {{ row.sectionCount }} / {{ row.paraCount }} / {{ row.charCount }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="80">
              <template #default="{ row }">
                <el-tag :type="getTaskStatusMeta(row.status).tagType" size="small">
                  {{ getTaskStatusMeta(row.status).label }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="忠实度" width="64">
              <template #default="{ row }">
                <span class="cell-compact-nowrap">{{ formatPercent(row.faithfulnessScore) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="完整性" width="64">
              <template #default="{ row }">
                <span class="cell-compact-nowrap">{{ formatPercent(row.completenessScore) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="简洁比" width="58">
              <template #default="{ row }">
                <span class="cell-compact-nowrap">
                  {{ row.concisenessRatio !== null ? row.concisenessRatio.toFixed(2) : '—' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column prop="rewriteRounds" label="重写" width="46" />
            <el-table-column label="降级块" width="58">
              <template #default="{ row }">
                <el-tag v-if="row.degradedBlockCount > 0" type="warning" size="small">
                  {{ row.degradedBlockCount }}
                </el-tag>
                <span v-else>0</span>
              </template>
            </el-table-column>
            <el-table-column prop="critiqueCardCount" label="核验卡" width="58" />
            <el-table-column label="耗时" width="70">
              <template #default="{ row }">
                <span class="cell-compact-nowrap">{{ formatDurationMs(row.elapsedMs) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="152">
              <template #default="{ row }">
                <div class="chapter-action-cell">
                  <el-button
                    link
                    type="primary"
                    size="small"
                    :disabled="!row.hasReading"
                    @click="openReadingPreview(row.chapterNo)"
                  >
                    阅读预览
                  </el-button>
                  <el-button
                    link
                    type="primary"
                    size="small"
                    :disabled="!row.latestTaskId"
                    @click="openDiffReview(row.chapterNo, row.latestTaskId)"
                  >
                    Diff
                  </el-button>
                  <el-button
                    link
                    type="primary"
                    size="small"
                    :disabled="!detail?.hasSourceFile || hasActiveCompileTask"
                    @click="openRefreshDialog(row as ChapterItemDto)"
                  >
                    单章刷新
                  </el-button>
                </div>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>

        <!-- Tab 2: 任务与四级哈希监控 -->
        <el-tab-pane label="任务与四级哈希监控" name="tasks">
          <div class="task-layout">
            <div class="task-history">
              <div class="sub-heading">历史任务</div>
              <el-empty v-if="!tasks.length" description="暂无编译任务" :image-size="60" />
              <div v-else class="task-list">
                <button
                  v-for="item in tasks"
                  :key="item.taskId"
                  type="button"
                  class="task-item"
                  :class="{ 'is-selected': item.taskId === selectedTaskId }"
                  @click="selectTask(item.taskId)"
                >
                  <div class="task-item-top">
                    <span class="mono task-id-text">{{ item.taskId }}</span>
                    <el-tag :type="getTaskStatusMeta(item.status).tagType" size="small">
                      {{ getTaskStatusMeta(item.status).label }}
                    </el-tag>
                  </div>
                  <div class="task-item-meta tabular-nums">
                    {{ item.jobType }} · {{ item.mode }} · {{ item.completedChapters }}/{{ item.totalChapters }} 章
                  </div>
                  <div class="task-item-time tabular-nums">{{ formatUtcToLocal(item.updatedAt ?? item.createdAt) }}</div>
                </button>
              </div>
            </div>

            <div v-loading="poller.loading.value" class="task-detail">
              <el-alert
                v-if="poller.errorText.value"
                :title="poller.errorText.value"
                type="warning"
                :closable="false"
                show-icon
                class="mb-12"
              />

              <template v-if="poller.task.value">
                <div class="live-card">
                  <div class="live-head">
                    <div>
                      <span class="mono live-task-id">{{ poller.task.value.taskId }}</span>
                      <el-tag :type="getTaskStatusMeta(poller.task.value.status).tagType" size="small" class="ml-8">
                        {{ getTaskStatusMeta(poller.task.value.status).label }}
                      </el-tag>
                      <span v-if="poller.polling.value" class="polling-hint">2s 自动轮询中</span>
                    </div>
                    <el-button size="small" @click="poller.refreshNow">立即刷新</el-button>
                  </div>
                  <el-progress :percentage="taskProgressPct" :stroke-width="8" class="mt-8" />
                  <div class="live-meta tabular-nums">
                    模式：{{ poller.task.value.mode }} · 第二轨：{{ poller.task.value.enableTrack2 ? '开启' : '关闭' }}
                    · agg 版本：{{ poller.task.value.aggPromptVersion || '默认' }}
                    · 更新：{{ formatUtcToLocal(poller.task.value.updatedAt) }}
                  </div>
                  <el-alert
                    v-if="poller.task.value.errorMessage"
                    :title="poller.task.value.errorMessage"
                    type="error"
                    :closable="false"
                    show-icon
                    class="mt-8"
                  />
                </div>

                <div v-if="poller.task.value.metrics" class="telemetry-strip tabular-nums">
                  <div class="tel-cell">
                    <div class="tel-k">LLM 调用 / 降级</div>
                    <div class="tel-v">
                      {{ poller.task.value.metrics.totalLlmCalls }} /
                      {{ poller.task.value.metrics.fallbackCalls }}
                      ({{ formatPercent(poller.task.value.metrics.fallbackRate) }})
                    </div>
                  </div>
                  <div class="tel-cell">
                    <div class="tel-k">Prompt / Cache Hit</div>
                    <div class="tel-v">
                      {{ poller.task.value.metrics.promptTokens }} /
                      {{ poller.task.value.metrics.cacheHitTokens }}
                      ({{ formatPercent(cacheHitRate) }})
                    </div>
                  </div>
                  <div class="tel-cell">
                    <div class="tel-k">Completion Tokens</div>
                    <div class="tel-v">{{ poller.task.value.metrics.completionTokens }}</div>
                  </div>
                  <div class="tel-cell">
                    <div class="tel-k">预估费用 / 耗时</div>
                    <div class="tel-v">
                      {{ formatCostCny(poller.task.value.metrics.estimatedCostCny) }} ·
                      {{ formatDurationMs(poller.task.value.metrics.totalElapsedMs) }}
                    </div>
                  </div>
                </div>

                <el-table :data="poller.task.value.chapters" stripe size="small" class="tabular-nums mt-12">
                  <el-table-column prop="chapterNo" label="章" width="54" />
                  <el-table-column label="状态" width="100">
                    <template #default="{ row }">
                      <el-tag :type="getTaskStatusMeta(row.status).tagType" size="small">
                        {{ getTaskStatusMeta(row.status).label }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="keyParse" min-width="118">
                    <template #default="{ row }">
                      <el-tooltip :content="row.keyParse || '空'" placement="top">
                        <button type="button" class="hash-pill mono" @click="copyHash(row.keyParse)">
                          {{ shortHash(row.keyParse) }}
                        </button>
                      </el-tooltip>
                    </template>
                  </el-table-column>
                  <el-table-column label="keyGen" min-width="118">
                    <template #default="{ row }">
                      <el-tooltip :content="row.keyGen || '空'" placement="top">
                        <button type="button" class="hash-pill mono" @click="copyHash(row.keyGen)">
                          {{ shortHash(row.keyGen) }}
                        </button>
                      </el-tooltip>
                    </template>
                  </el-table-column>
                  <el-table-column label="keyEval" min-width="118">
                    <template #default="{ row }">
                      <el-tooltip :content="row.keyEval || '空'" placement="top">
                        <button type="button" class="hash-pill mono" @click="copyHash(row.keyEval)">
                          {{ shortHash(row.keyEval) }}
                        </button>
                      </el-tooltip>
                    </template>
                  </el-table-column>
                  <el-table-column label="keyAgg" min-width="118">
                    <template #default="{ row }">
                      <el-tooltip :content="row.keyAgg || '空'" placement="top">
                        <button type="button" class="hash-pill mono" @click="copyHash(row.keyAgg)">
                          {{ shortHash(row.keyAgg) }}
                        </button>
                      </el-tooltip>
                    </template>
                  </el-table-column>
                  <el-table-column label="忠实/完整" width="112">
                    <template #default="{ row }">
                      {{ formatPercent(row.faithfulnessScore, 0) }} / {{ formatPercent(row.completenessScore, 0) }}
                    </template>
                  </el-table-column>
                  <el-table-column label="耗时" width="88">
                    <template #default="{ row }">{{ formatDurationMs(row.elapsedMs) }}</template>
                  </el-table-column>
                </el-table>
              </template>
              <el-empty v-else description="请选择左侧编译任务查看四级 SHA-256 与遥测" />
            </div>
          </div>
        </el-tab-pane>

        <!-- Tab 3: 单书 ECharts 看板 -->
        <el-tab-pane label="单书质检看板" name="metrics">
          <div class="metrics-toolbar">
            <el-select v-model="metricsTaskId" clearable placeholder="默认最新任务" class="task-select" @change="loadMetrics">
              <el-option v-for="t in tasks" :key="t.taskId" :label="`${t.taskId} (${t.mode})`" :value="t.taskId" />
            </el-select>
            <el-button size="small" :loading="loadingMetrics" @click="loadMetrics">刷新图表</el-button>
          </div>
          <div v-if="activeTab === 'metrics'" v-loading="loadingMetrics" class="metrics-grid">
            <div class="chart-panel">
              <h3 class="chart-title">按章忠实度与完整性趋势</h3>
              <EChartBox :option="scoreChartOption" height="290px" />
            </div>
            <div class="chart-panel">
              <h3 class="chart-title">重写轮次、降级块与简洁度压缩比</h3>
              <EChartBox :option="rewriteChartOption" height="290px" />
            </div>
            <div class="chart-panel">
              <h3 class="chart-title">本书批判核验四档裁决分布</h3>
              <EChartBox :option="bookVerdictOption" height="280px" empty-text="当前任务尚无批判核验卡片" />
            </div>
            <div class="chart-panel">
              <h3 class="chart-title">单章编译耗时 (ms)</h3>
              <EChartBox :option="elapsedChartOption" height="280px" />
            </div>
          </div>
        </el-tab-pane>

        <!-- Tab 4: GCEMB 全局概念词典 -->
        <el-tab-pane label="核心概念词典 (GCEMB)" name="concepts">
          <div class="concepts-toolbar">
            <el-select
              v-model="conceptsTaskId"
              clearable
              placeholder="自动选取最新概念任务"
              class="task-select"
              @change="loadConcepts"
            >
              <el-option v-for="t in tasks" :key="t.taskId" :label="`${t.taskId} (${t.mode})`" :value="t.taskId" />
            </el-select>
            <el-input v-model="conceptKeyword" placeholder="搜索概念名、别名或释义" clearable class="concept-search" />
            <el-tag v-if="conceptsDto?.taskId" type="info" effect="plain" class="mono">
              来源：{{ conceptsDto.taskId }}
            </el-tag>
            <el-tag type="info" effect="plain" class="tabular-nums">
              {{ conceptsDto?.totalCount ?? 0 }} / 80
            </el-tag>
            <el-button size="small" :loading="loadingConcepts" @click="loadConcepts">刷新</el-button>
          </div>
          <el-table v-loading="loadingConcepts" :data="filteredConcepts" stripe class="tabular-nums">
            <el-table-column prop="seqNo" label="#" width="60" />
            <el-table-column prop="concept" label="概念" min-width="160" />
            <el-table-column label="别名" min-width="180">
              <template #default="{ row }">
                <div class="alias-wrap">
                  <el-tag v-for="alias in row.aliases" :key="alias" size="small" type="info" effect="plain">
                    {{ alias }}
                  </el-tag>
                  <span v-if="!row.aliases?.length" class="meta-muted">—</span>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="首次出现坐标" min-width="200">
              <template #default="{ row }">
                <el-button
                  link
                  type="primary"
                  size="small"
                  class="coord-btn"
                  @click="openParagraphPreview(row.firstParaId)"
                >
                  第 {{ row.firstChapterNo }} 章 · <span class="mono">{{ row.firstParaId }}</span>
                </el-button>
              </template>
            </el-table-column>
            <el-table-column prop="briefDef" label="简要定义" min-width="260" />
          </el-table>
        </el-tab-pane>
      </el-tabs>
    </section>

    <!-- 整书编译弹窗 -->
    <el-dialog
      v-model="compileVisible"
      title="发起整书 / 分章编译"
      width="500px"
      destroy-on-close
      :close-on-click-modal="!compileSubmitting"
      :close-on-press-escape="!compileSubmitting"
      :show-close="!compileSubmitting"
      :before-close="guardCompileClose"
    >
      <el-form label-width="128px">
        <el-form-item label="编译模式">
          <el-radio-group v-model="compileForm.mode">
            <el-radio value="offline">offline（离线）</el-radio>
            <el-radio value="live">live（在线）</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="指定章节">
          <el-input v-model="compileForm.chaptersCsv" placeholder="可选，如 1,2；留空编译全书" />
        </el-form-item>
        <el-form-item label="启用第二轨核验">
          <el-switch v-model="compileForm.enableTrack2" />
        </el-form-item>
        <el-form-item label="aggPromptVersion">
          <el-input v-model="compileForm.aggPromptVersion" placeholder="可选，如 agg-v2" />
        </el-form-item>
        <el-form-item label="最大重写轮次">
          <el-input-number v-model="compileForm.maxRewriteRounds" :min="0" :max="5" />
        </el-form-item>
        <el-form-item label="强制重算缓存">
          <el-switch v-model="compileForm.forceRecompute" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="compileSubmitting" @click="compileVisible = false">取消</el-button>
        <el-button type="primary" :loading="compileSubmitting" @click="submitBookCompile">提交任务</el-button>
      </template>
    </el-dialog>

    <!-- 单章增量刷新弹窗 -->
    <el-dialog
      v-model="refreshVisible"
      :title="`单章增量刷新 · 第 ${refreshForm.chapterNo} 章`"
      width="500px"
      destroy-on-close
      :close-on-click-modal="!refreshSubmitting"
      :close-on-press-escape="!refreshSubmitting"
      :show-close="!refreshSubmitting"
      :before-close="guardRefreshClose"
    >
      <el-form label-width="128px">
        <el-form-item label="复用 taskId">
          <el-input v-model="refreshForm.taskId" placeholder="可选；留空沿用最新任务" />
        </el-form-item>
        <el-form-item label="刷新模式">
          <el-radio-group v-model="refreshForm.mode">
            <el-radio value="offline">offline</el-radio>
            <el-radio value="live">live</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="aggPromptVersion">
          <el-input v-model="refreshForm.aggPromptVersion" placeholder="如 agg-v2（仅重跑聚合与第二轨）" />
        </el-form-item>
        <el-form-item label="启用第二轨核验">
          <el-switch v-model="refreshForm.enableTrack2" />
        </el-form-item>
        <el-form-item label="最大重写轮次">
          <el-input-number v-model="refreshForm.maxRewriteRounds" :min="0" :max="5" />
        </el-form-item>
        <el-form-item label="强制重算">
          <el-switch v-model="refreshForm.forceRecompute" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="refreshSubmitting" @click="refreshVisible = false">取消</el-button>
        <el-button type="primary" :loading="refreshSubmitting" @click="submitChapterRefresh">开始刷新</el-button>
      </template>
    </el-dialog>

    <!-- 概念首现段落预览 -->
    <el-dialog v-model="previewVisible" title="段落坐标预览" width="560px" destroy-on-close>
      <div v-loading="previewLoading" class="preview-body">
        <template v-if="previewData">
          <div class="preview-meta tabular-nums">
            第 {{ previewData.chapterNo }} 章 · 第 {{ previewData.sectionNo }} 节 ·
            <span class="mono">{{ previewData.paraId }}</span>
            <el-tag :type="previewData.restricted ? 'warning' : 'success'" size="small" effect="plain">
              {{ previewData.restricted ? '受限沙箱' : '公版全量' }}
            </el-tag>
          </div>
          <div class="preview-quote">
            <div class="preview-label">短引文（{{ previewData.shortQuote.length }} / 100 字）</div>
            <p>{{ previewData.shortQuote }}</p>
          </div>
          <div v-if="!previewData.restricted && previewData.fullText" class="preview-full">
            <div class="preview-label">公版原文全文</div>
            <p>{{ previewData.fullText }}</p>
          </div>
        </template>
      </div>
    </el-dialog>
  </div>
</template>

<style scoped>
.detail-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.summary-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.summary-meta {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--text-secondary);
}

.summary-actions {
  display: flex;
  gap: 8px;
}

.src-missing {
  color: var(--semantic-danger);
}

.task-layout {
  display: grid;
  grid-template-columns: minmax(210px, 250px) minmax(0, 1fr);
  gap: 16px;
}

.task-history,
.task-detail {
  min-width: 0;
}

.sub-heading {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
  margin-bottom: 10px;
}

.task-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 520px;
  overflow-y: auto;
}

.task-item {
  text-align: left;
  width: 100%;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  background: var(--bg-canvas);
  padding: 10px 12px;
  cursor: pointer;
}

.task-item.is-selected {
  border-color: var(--brand-primary);
  background: var(--brand-soft);
}

.task-item-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.task-id-text {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
}

.task-item-meta,
.task-item-time {
  margin-top: 4px;
  font-size: 11px;
  color: var(--text-muted);
}

.live-card {
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  padding: 14px;
  background: var(--bg-canvas);
}

.live-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
}

.live-task-id {
  font-size: 14px;
  font-weight: 600;
}

.polling-hint {
  margin-left: 10px;
  font-size: 12px;
  color: var(--brand-primary);
}

.live-meta {
  margin-top: 8px;
  font-size: 12px;
  color: var(--text-secondary);
}

.telemetry-strip {
  margin-top: 12px;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
}

.tel-cell {
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  padding: 10px 12px;
  background: var(--bg-surface);
}

.tel-k {
  font-size: 11px;
  color: var(--text-muted);
}

.tel-v {
  margin-top: 4px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
}

.hash-pill {
  border: 1px solid var(--border-color);
  background: var(--bg-subtle);
  color: var(--text-secondary);
  border-radius: 4px;
  padding: 2px 6px;
  font-size: 11px;
  cursor: pointer;
}

.hash-pill:hover {
  border-color: var(--brand-primary);
  color: var(--brand-primary);
}

.metrics-toolbar,
.concepts-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
}

.coord-btn {
  white-space: normal;
  text-align: left;
  height: auto;
  line-height: 1.4;
}

.task-select {
  width: 260px;
}

.concept-search {
  width: 260px;
}

.metrics-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}

.chart-panel {
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  padding: 14px;
}

.chart-title {
  margin: 0 0 10px;
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.alias-wrap {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.meta-muted {
  color: var(--text-muted);
}

.preview-body {
  min-height: 80px;
}

.preview-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--text-secondary);
  margin-bottom: 12px;
}

.preview-quote,
.preview-full {
  padding: 12px;
  border-radius: var(--radius-sm);
  background: var(--bg-canvas);
  border: 1px solid var(--border-color);
  margin-bottom: 10px;
}

.preview-label {
  font-size: 12px;
  color: var(--text-muted);
  margin-bottom: 4px;
}

.preview-quote p,
.preview-full p {
  margin: 0;
  font-size: 14px;
  line-height: 1.7;
  color: var(--text-primary);
}

.chapters-table :deep(.el-table__cell .cell) {
  padding-left: 6px;
  padding-right: 6px;
}

.cell-compact-nowrap {
  font-size: 12px;
  white-space: nowrap;
}

.chapter-action-cell {
  display: flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
}

.chapter-action-cell :deep(.el-button + .el-button) {
  margin-left: 0;
}

.chapter-action-cell :deep(.el-button.is-link) {
  padding: 0;
}

.ml-8 {
  margin-left: 8px;
}

.mt-8 {
  margin-top: 8px;
}

.mt-12 {
  margin-top: 12px;
}

.mb-12 {
  margin-bottom: 12px;
}

@media (max-width: 1400px) {
  .task-layout {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 1180px) {
  .metrics-grid {
    grid-template-columns: 1fr;
  }
}
</style>
