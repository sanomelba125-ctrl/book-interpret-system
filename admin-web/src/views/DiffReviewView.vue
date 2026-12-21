<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { listBookChapters, listBooks } from '@/api/books'
import { listBookTasks, triggerChapterRefresh } from '@/api/compile'
import { getChapterDiffs } from '@/api/dashboard'
import type {
  BlockDiffDto,
  BookSummaryDto,
  ChapterItemDto,
  CompileMode,
  ErrorType,
  TaskSummaryItemDto,
} from '@/types/api'
import { ERROR_TYPE_META } from '@/utils/copyright'
import { computeInlineDiff, parseUnifiedDiff } from '@/utils/diff'
import { notifySuccess, notifyWarning } from '@/utils/feedback'
import { formatUtcToLocal } from '@/utils/time'

const route = useRoute()
const router = useRouter()

const books = ref<BookSummaryDto[]>([])
const tasks = ref<TaskSummaryItemDto[]>([])
const chapters = ref<ChapterItemDto[]>([])
const diffs = ref<BlockDiffDto[]>([])

function parsePositiveInt(raw: unknown): number | null {
  if (typeof raw !== 'string') return null
  const trimmed = raw.trim()
  if (!/^\d+$/.test(trimmed)) return null
  const n = Number(trimmed)
  return Number.isInteger(n) && n >= 1 ? n : null
}

const selectedBookId = ref<string>(typeof route.query.bookId === 'string' ? route.query.bookId : '')
const selectedTaskId = ref<string>(typeof route.query.taskId === 'string' ? route.query.taskId : '')
const selectedChapterNo = ref<number | null>(parsePositiveInt(route.query.chapterNo))

const onlyChanged = ref(false)
const onlyDegraded = ref(false)
const viewMode = ref<'split' | 'unified'>('split')
const activeKey = ref('')
const loadingDiffs = ref(false)
const errorText = ref<string | null>(null)

let bookDepSeq = 0
let diffSeq = 0

function diffKey(item: BlockDiffDto): string {
  return `R${item.roundNo}:${item.blockId}`
}

const filteredDiffs = computed(() => {
  return diffs.value.filter((item) => {
    if (onlyChanged.value && !item.changed) return false
    if (onlyDegraded.value && !item.degradedToQuote) return false
    return true
  })
})

const activeDiff = computed<BlockDiffDto | null>(() => {
  if (!filteredDiffs.value.length) return null
  return filteredDiffs.value.find((item) => diffKey(item) === activeKey.value) ?? filteredDiffs.value[0]
})

const inlineParts = computed(() => {
  if (!activeDiff.value) {
    return { beforeParts: [], afterParts: [] }
  }
  return computeInlineDiff(activeDiff.value.beforeContent, activeDiff.value.afterContent)
})

const unifiedLines = computed(() => {
  if (!activeDiff.value) return []
  return parseUnifiedDiff(activeDiff.value.unifiedDiff)
})

function syncQuery(): void {
  const query: Record<string, string> = {}
  if (selectedBookId.value) query.bookId = selectedBookId.value
  if (selectedTaskId.value) query.taskId = selectedTaskId.value
  if (selectedChapterNo.value) query.chapterNo = String(selectedChapterNo.value)
  void router.replace({ path: '/diff', query })
}

function getErrorMeta(errType: string) {
  return (
    ERROR_TYPE_META[errType as ErrorType] ?? {
      label: errType,
      tagType: 'info' as const,
      color: '#475569',
      bg: '#F1F5F9',
    }
  )
}

async function loadDiffs(): Promise<void> {
  const seq = ++diffSeq
  errorText.value = null
  if (!selectedTaskId.value || !selectedChapterNo.value) {
    diffs.value = []
    loadingDiffs.value = false
    return
  }
  const targetTaskId = selectedTaskId.value
  const targetChapterNo = selectedChapterNo.value
  loadingDiffs.value = true
  try {
    const list = await getChapterDiffs(targetTaskId, targetChapterNo)
    if (seq !== diffSeq) {
      return
    }
    diffs.value = list
    activeKey.value = list.length ? diffKey(list[0]) : ''
  } catch (err) {
    if (seq !== diffSeq) {
      return
    }
    diffs.value = []
    activeKey.value = ''
    errorText.value = err instanceof Error ? err.message : '加载重写 Diff 记录失败'
  } finally {
    if (seq === diffSeq) {
      loadingDiffs.value = false
    }
  }
}

async function loadBookDependents(keepPreset: boolean): Promise<void> {
  const seq = ++bookDepSeq
  errorText.value = null
  if (!selectedBookId.value) {
    diffSeq += 1
    loadingDiffs.value = false
    tasks.value = []
    chapters.value = []
    diffs.value = []
    return
  }
  const targetBookId = selectedBookId.value
  try {
    const [tk, ch] = await Promise.all([
      listBookTasks(targetBookId, 50),
      listBookChapters(targetBookId),
    ])
    if (seq !== bookDepSeq) {
      return
    }
    tasks.value = tk
    chapters.value = ch

    if (!keepPreset || !tk.some((item) => item.taskId === selectedTaskId.value)) {
      selectedTaskId.value = tk[0]?.taskId ?? ''
    }
    if (!keepPreset || !ch.some((item) => item.chapterNo === selectedChapterNo.value)) {
      selectedChapterNo.value = ch[0]?.chapterNo ?? null
    }
    syncQuery()
    await loadDiffs()
  } catch (err) {
    if (seq !== bookDepSeq) {
      return
    }
    diffSeq += 1
    loadingDiffs.value = false
    tasks.value = []
    chapters.value = []
    diffs.value = []
    errorText.value = err instanceof Error ? err.message : '加载图书任务与章节失败'
  }
}

async function handleBookChange(): Promise<void> {
  selectedTaskId.value = ''
  selectedChapterNo.value = null
  await loadBookDependents(false)
}

async function handleSelectionChange(): Promise<void> {
  syncQuery()
  await loadDiffs()
}

async function copyUnified(): Promise<void> {
  if (!activeDiff.value?.unifiedDiff) return
  try {
    await navigator.clipboard.writeText(activeDiff.value.unifiedDiff)
    notifySuccess('已复制 Unified Diff')
  } catch {
    notifyWarning('剪贴板不可用，请手动复制')
  }
}

/* ==================== 就地单章增量刷新 ==================== */
const refreshVisible = ref(false)
const refreshing = ref(false)
const refreshForm = reactive<{
  mode: CompileMode
  aggPromptVersion: string
  enableTrack2: boolean
  forceRecompute: boolean
}>({
  mode: 'offline',
  aggPromptVersion: '',
  enableTrack2: true,
  forceRecompute: false,
})

function openRefresh(): void {
  if (!selectedBookId.value || !selectedChapterNo.value) return
  refreshForm.mode = 'offline'
  refreshForm.aggPromptVersion = ''
  refreshForm.enableTrack2 = true
  refreshForm.forceRecompute = false
  refreshVisible.value = true
}

function guardRefreshClose(done: () => void): void {
  if (!refreshing.value) {
    done()
  }
}

async function submitRefresh(): Promise<void> {
  if (!selectedBookId.value || !selectedChapterNo.value) return
  const targetBookId = selectedBookId.value
  const targetChapterNo = selectedChapterNo.value
  const targetTaskId = selectedTaskId.value
  refreshing.value = true
  try {
    const res = await triggerChapterRefresh(targetBookId, targetChapterNo, {
      taskId: targetTaskId || undefined,
      mode: refreshForm.mode,
      aggPromptVersion: refreshForm.aggPromptVersion.trim() || undefined,
      enableTrack2: refreshForm.enableTrack2,
      forceRecompute: refreshForm.forceRecompute,
    })
    notifySuccess(`已触发第 ${targetChapterNo} 章刷新：${res.taskId}`)
    refreshVisible.value = false
    void router.push({
      path: `/books/${encodeURIComponent(targetBookId)}`,
      query: { tab: 'tasks', taskId: res.taskId },
    })
  } catch {
    // 拦截器提示
  } finally {
    refreshing.value = false
  }
}

onMounted(async () => {
  try {
    books.value = await listBooks()
    if (!selectedBookId.value || !books.value.some((b) => b.bookId === selectedBookId.value)) {
      selectedBookId.value = books.value[0]?.bookId ?? ''
    }
    await loadBookDependents(true)
  } catch (err) {
    errorText.value = err instanceof Error ? err.message : '加载书目列表失败'
  }
})
</script>

<template>
  <div class="diff-page">
    <section class="workbench-card">
      <div class="page-header">
        <div>
          <h1 class="page-title">坐标级重写 Diff 审校台</h1>
          <p class="page-subtitle">逐轮审查第一轨定点纠偏与低置信度降级留痕，支持 Split / Unified 对照与就地重刷。</p>
        </div>
        <el-button
          type="primary"
          size="small"
          :disabled="!selectedBookId || !selectedChapterNo"
          @click="openRefresh"
        >
          单章增量刷新
        </el-button>
      </div>

      <div class="toolbar">
        <el-select
          v-model="selectedBookId"
          size="small"
          placeholder="选择图书"
          class="sel-book"
          @change="handleBookChange"
        >
          <el-option v-for="b in books" :key="b.bookId" :label="`${b.title} (${b.bookId})`" :value="b.bookId" />
        </el-select>
        <el-select
          v-model="selectedTaskId"
          size="small"
          placeholder="选择任务"
          class="sel-task"
          @change="handleSelectionChange"
        >
          <el-option
            v-for="t in tasks"
            :key="t.taskId"
            :label="`${t.taskId} · ${t.jobType}`"
            :value="t.taskId"
          />
        </el-select>
        <el-select
          v-model="selectedChapterNo"
          size="small"
          placeholder="选择章节"
          class="sel-chapter"
          @change="handleSelectionChange"
        >
          <el-option
            v-for="ch in chapters"
            :key="ch.chapterNo"
            :label="`第 ${ch.chapterNo} 章 ${ch.chapterTitle}`"
            :value="ch.chapterNo"
          />
        </el-select>

        <el-switch v-model="onlyChanged" size="small" active-text="仅看变更" class="filter-switch" />
        <el-switch v-model="onlyDegraded" size="small" active-text="仅看降级块" class="filter-switch" />

        <el-radio-group v-model="viewMode" size="small" class="mode-switch">
          <el-radio-button value="split">Split 左右对照</el-radio-button>
          <el-radio-button value="unified">Unified 统一视图</el-radio-button>
        </el-radio-group>
      </div>
    </section>

    <section v-loading="loadingDiffs" class="workbench-card">
      <el-alert
        v-if="errorText"
        :title="errorText"
        type="error"
        :closable="false"
        show-icon
      />
      <el-empty
        v-else-if="!filteredDiffs.length"
        :description="
          diffs.length
            ? '当前筛选条件下无匹配 Diff 记录'
            : '本章首轮即通过质检，未产生重写 Diff 留痕'
        "
      />

      <div v-else class="master-detail">
        <aside class="diff-list">
          <div class="list-head tabular-nums">共 {{ filteredDiffs.length }} 条留痕</div>
          <button
            v-for="item in filteredDiffs"
            :key="diffKey(item)"
            type="button"
            class="diff-list-item"
            :class="{ 'is-active': activeDiff && diffKey(activeDiff) === diffKey(item) }"
            @click="activeKey = diffKey(item)"
          >
            <div class="item-top tabular-nums">
              <span class="round-badge">R{{ item.roundNo }}</span>
              <span class="mono block-id-text">{{ item.blockId }}</span>
              <el-tag v-if="item.degradedToQuote" type="warning" size="small">降级</el-tag>
            </div>
            <div class="item-tags">
              <el-tag
                v-for="errType in item.targetedErrorTypes"
                :key="errType"
                :type="getErrorMeta(errType).tagType"
                size="small"
                effect="plain"
              >
                {{ getErrorMeta(errType).label }}
              </el-tag>
              <el-tag v-if="!item.changed" type="info" size="small" effect="plain">无实质变动</el-tag>
            </div>
            <div v-if="item.addedFactIds.length" class="item-facts mono">
              补齐要点：{{ item.addedFactIds.join(', ') }}
            </div>
          </button>
        </aside>

        <div v-if="activeDiff" class="diff-detail">
          <div class="detail-head">
            <div class="detail-title tabular-nums">
              <span class="round-badge">R{{ activeDiff.roundNo }}</span>
              <span class="mono">{{ activeDiff.blockId }}</span>
              <span class="detail-time">{{ formatUtcToLocal(activeDiff.createdAt) }}</span>
            </div>
            <el-button v-if="viewMode === 'unified'" size="small" @click="copyUnified">复制 Diff</el-button>
          </div>

          <div v-if="viewMode === 'split'" class="split-grid">
            <div class="split-pane">
              <div class="pane-label is-before">重写前（Before）</div>
              <div class="pane-content">
                <span
                  v-for="(part, idx) in inlineParts.beforeParts"
                  :key="idx"
                  :class="part.kind === 'del' ? 'hl-del' : ''"
                >
                  {{ part.text }}
                </span>
              </div>
            </div>
            <div class="split-pane">
              <div class="pane-label is-after">重写后（After）</div>
              <div class="pane-content">
                <span
                  v-for="(part, idx) in inlineParts.afterParts"
                  :key="idx"
                  :class="part.kind === 'add' ? 'hl-add' : ''"
                >
                  {{ part.text }}
                </span>
              </div>
            </div>
          </div>

          <div v-else class="unified-box mono">
            <div
              v-for="line in unifiedLines"
              :key="line.lineNo"
              class="u-line"
              :class="`is-${line.kind}`"
            >
              <span class="u-no tabular-nums">{{ line.lineNo }}</span>
              <span class="u-text">{{ line.text || ' ' }}</span>
            </div>
          </div>
        </div>
      </div>
    </section>

    <el-dialog
      v-model="refreshVisible"
      title="就地触发单章增量刷新"
      width="480px"
      destroy-on-close
      :close-on-click-modal="!refreshing"
      :close-on-press-escape="!refreshing"
      :show-close="!refreshing"
      :before-close="guardRefreshClose"
    >
      <el-form label-width="128px">
        <el-form-item label="目标">
          <span class="mono">{{ selectedBookId }}</span> · 第 {{ selectedChapterNo }} 章
        </el-form-item>
        <el-form-item label="模式">
          <el-radio-group v-model="refreshForm.mode">
            <el-radio value="offline">offline</el-radio>
            <el-radio value="live">live</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="aggPromptVersion">
          <el-input v-model="refreshForm.aggPromptVersion" placeholder="可选，如 agg-v2" />
        </el-form-item>
        <el-form-item label="启用第二轨核验">
          <el-switch v-model="refreshForm.enableTrack2" />
        </el-form-item>
        <el-form-item label="强制重算">
          <el-switch v-model="refreshForm.forceRecompute" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="refreshing" @click="refreshVisible = false">取消</el-button>
        <el-button type="primary" :loading="refreshing" @click="submitRefresh">提交刷新</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.diff-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.sel-book {
  width: 168px;
  flex: 0 1 168px;
  min-width: 136px;
}

.sel-task {
  width: 176px;
  flex: 0 1 176px;
  min-width: 144px;
}

.sel-chapter {
  width: 156px;
  flex: 0 1 156px;
  min-width: 126px;
}

.filter-switch {
  flex-shrink: 0;
  white-space: nowrap;
}

.mode-switch {
  margin-left: auto;
  flex-shrink: 0;
  white-space: nowrap;
}

.mode-switch :deep(.el-radio-button__inner) {
  padding: 5px 9px;
  white-space: nowrap;
}

.master-detail {
  display: grid;
  grid-template-columns: 300px minmax(0, 1fr);
  gap: 16px;
  min-height: 360px;
}

.diff-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  border-right: 1px solid var(--border-color);
  padding-right: 14px;
  max-height: 600px;
  overflow-y: auto;
}

.list-head {
  font-size: 12px;
  color: var(--text-muted);
  margin-bottom: 2px;
}

.diff-list-item {
  width: 100%;
  text-align: left;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  background: var(--bg-canvas);
  padding: 10px 12px;
  cursor: pointer;
}

.diff-list-item.is-active {
  border-color: var(--brand-primary);
  background: var(--brand-soft);
}

.item-top {
  display: flex;
  align-items: center;
  gap: 6px;
}

.round-badge {
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--bg-subtle);
  color: var(--brand-primary);
  border: 1px solid var(--border-strong);
}

.block-id-text {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
}

.item-tags {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.item-facts {
  margin-top: 6px;
  font-size: 11px;
  color: var(--text-muted);
}

.detail-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}

.detail-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
}

.detail-time {
  font-size: 12px;
  font-weight: 400;
  color: var(--text-muted);
}

.split-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.split-pane {
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--bg-surface);
}

.pane-label {
  padding: 6px 12px;
  font-size: 12px;
  font-weight: 600;
  border-bottom: 1px solid var(--border-color);
}

.pane-label.is-before {
  background: #fef2f2;
  color: #991b1b;
}

.pane-label.is-after {
  background: #ecfdf5;
  color: #166534;
}

.pane-content {
  padding: 14px;
  font-size: 14px;
  line-height: 1.75;
  white-space: pre-wrap;
  word-break: break-word;
}

.hl-del {
  background: #fee2e2;
  color: #991b1b;
  text-decoration: line-through;
  border-radius: 2px;
  padding: 0 2px;
}

.hl-add {
  background: #dcfce7;
  color: #166534;
  border-radius: 2px;
  padding: 0 2px;
}

.unified-box {
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  background: #fafbfc;
  overflow-x: auto;
  font-size: 12px;
  line-height: 1.65;
}

.u-line {
  display: flex;
  padding: 1px 10px;
  white-space: pre-wrap;
  word-break: break-word;
}

.u-no {
  width: 36px;
  flex-shrink: 0;
  color: var(--text-muted);
  user-select: none;
}

.u-line.is-header {
  background: #f1f5f9;
  font-weight: 600;
  color: var(--text-secondary);
}

.u-line.is-hunk {
  background: #eef2ff;
  color: var(--brand-primary);
}

.u-line.is-add {
  background: #ecfdf5;
  color: #166534;
}

.u-line.is-del {
  background: #fef2f2;
  color: #991b1b;
}

@media (max-width: 1024px) {
  .master-detail,
  .split-grid {
    grid-template-columns: 1fr;
  }

  .diff-list {
    border-right: none;
    border-bottom: 1px solid var(--border-color);
    padding-right: 0;
    padding-bottom: 12px;
  }
}
</style>
