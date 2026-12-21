<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  deleteBook,
  listBooks,
  updateBook,
  updateBookPolicy,
  uploadBook,
} from '@/api/books'
import { triggerBookCompile } from '@/api/compile'
import type { BookSummaryDto, CompileMode, CopyrightPolicy } from '@/types/api'
import {
  getTaskStatusMeta,
  isActiveTaskStatus,
  parseChaptersCsv,
  POLICY_META,
} from '@/utils/copyright'
import { isApiError } from '@/utils/errors'
import { confirmAction, notifySuccess, notifyWarning } from '@/utils/feedback'
import { formatUtcToLocal } from '@/utils/time'

const router = useRouter()

const loading = ref(false)
const books = ref<BookSummaryDto[]>([])
const keyword = ref('')
const policyFilter = ref<'ALL' | CopyrightPolicy>('ALL')

const filteredBooks = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return books.value.filter((b) => {
    if (policyFilter.value !== 'ALL' && b.copyrightPolicy !== policyFilter.value) {
      return false
    }
    if (!kw) return true
    return (
      b.bookId.toLowerCase().includes(kw) ||
      b.title.toLowerCase().includes(kw) ||
      b.author.toLowerCase().includes(kw)
    )
  })
})

const MAX_UPLOAD_BYTES = 50 * 1024 * 1024
let reqSeq = 0

function makeBeforeClose(isBusy: () => boolean) {
  return (done: () => void): void => {
    if (!isBusy()) {
      done()
    }
  }
}

async function loadBooks(): Promise<void> {
  const seq = ++reqSeq
  loading.value = true
  try {
    const data = await listBooks()
    if (seq !== reqSeq) {
      return
    }
    books.value = data
  } catch {
    // 错误已由 axios 拦截器统一提示
  } finally {
    if (seq === reqSeq) {
      loading.value = false
    }
  }
}

/* ==================== 1. 上传图书 ==================== */
const uploadVisible = ref(false)
const uploading = ref(false)
const uploadConflictHint = ref(false)
const fileInputRef = ref<HTMLInputElement | null>(null)
const uploadForm = reactive<{
  file: File | null
  bookId: string
  title: string
  author: string
  copyrightPolicy: CopyrightPolicy
  overwrite: boolean
}>({
  file: null,
  bookId: '',
  title: '',
  author: '',
  copyrightPolicy: 'RESTRICTED_SANDBOX',
  overwrite: false,
})

function openUploadDialog(): void {
  uploadForm.file = null
  uploadForm.bookId = ''
  uploadForm.title = ''
  uploadForm.author = ''
  uploadForm.copyrightPolicy = 'RESTRICTED_SANDBOX'
  uploadForm.overwrite = false
  uploadConflictHint.value = false
  if (fileInputRef.value) {
    fileInputRef.value.value = ''
  }
  uploadVisible.value = true
}

function handleFileChange(event: Event): void {
  const input = event.target as HTMLInputElement
  const selected = input.files?.[0] ?? null
  uploadConflictHint.value = false
  if (!selected) {
    uploadForm.file = null
    return
  }
  const lower = selected.name.toLowerCase()
  if (!lower.endsWith('.epub') && !lower.endsWith('.txt')) {
    notifyWarning('仅支持上传 .epub 或 .txt 文件')
    input.value = ''
    uploadForm.file = null
    return
  }
  if (selected.size === 0) {
    notifyWarning('上传文件为空，请选择有效的 .epub 或 .txt 文件')
    input.value = ''
    uploadForm.file = null
    return
  }
  if (selected.size > MAX_UPLOAD_BYTES) {
    notifyWarning('文件大小超过 50 MB 上限，请压缩或拆分后重试')
    input.value = ''
    uploadForm.file = null
    return
  }
  uploadForm.file = selected
}

async function submitUpload(): Promise<void> {
  if (!uploadForm.file) {
    notifyWarning('请先选择 .epub 或 .txt 电子书文件')
    return
  }
  if (uploadForm.file.size === 0) {
    notifyWarning('上传文件为空，请重新选择')
    return
  }
  if (uploadForm.file.size > MAX_UPLOAD_BYTES) {
    notifyWarning('文件大小超过 50 MB 上限')
    return
  }
  const trimmedId = uploadForm.bookId.trim()
  if (trimmedId && !/^[A-Za-z0-9_-]{1,64}$/.test(trimmedId)) {
    notifyWarning('bookId 仅允许 1–64 位字母、数字、下划线或连字符')
    return
  }
  uploading.value = true
  uploadConflictHint.value = false
  try {
    await uploadBook(
      {
        file: uploadForm.file,
        bookId: trimmedId || undefined,
        title: uploadForm.title.trim() || undefined,
        author: uploadForm.author.trim() || undefined,
        copyrightPolicy: uploadForm.copyrightPolicy,
        overwrite: uploadForm.overwrite,
      },
      { silent: true },
    )
    notifySuccess('图书上传成功')
    uploadVisible.value = false
    await loadBooks()
  } catch (err) {
    if (isApiError(err) && err.errorCode === 'BOOK_ALREADY_EXISTS') {
      uploadConflictHint.value = true
    } else if (err instanceof Error) {
      notifyWarning(err.message)
    }
  } finally {
    uploading.value = false
  }
}

/* ==================== 2. 编辑元数据 ==================== */
const editVisible = ref(false)
const editing = ref(false)
const editForm = reactive({
  bookId: '',
  title: '',
  author: '',
})

function openEditDialog(row: BookSummaryDto): void {
  editForm.bookId = row.bookId
  editForm.title = row.title
  editForm.author = row.author
  editVisible.value = true
}

async function submitEdit(): Promise<void> {
  if (!editForm.title.trim()) {
    notifyWarning('书名不能为空')
    return
  }
  const targetBookId = editForm.bookId
  const targetTitle = editForm.title.trim()
  const targetAuthor = editForm.author.trim()
  editing.value = true
  try {
    await updateBook(targetBookId, {
      title: targetTitle,
      author: targetAuthor,
    })
    notifySuccess('书目元数据已更新')
    editVisible.value = false
    await loadBooks()
  } catch {
    // 拦截器提示
  } finally {
    editing.value = false
  }
}

/* ==================== 3. 变更版权策略 ==================== */
const policyVisible = ref(false)
const updatingPolicy = ref(false)
const policyForm = reactive<{
  bookId: string
  title: string
  copyrightPolicy: CopyrightPolicy
}>({
  bookId: '',
  title: '',
  copyrightPolicy: 'RESTRICTED_SANDBOX',
})

function openPolicyDialog(row: BookSummaryDto): void {
  policyForm.bookId = row.bookId
  policyForm.title = row.title
  policyForm.copyrightPolicy = row.copyrightPolicy
  policyVisible.value = true
}

async function submitPolicy(): Promise<void> {
  const targetBookId = policyForm.bookId
  const targetPolicy = policyForm.copyrightPolicy
  updatingPolicy.value = true
  try {
    await updateBookPolicy(targetBookId, {
      copyrightPolicy: targetPolicy,
    })
    notifySuccess('版权策略已更新并清理只读缓存')
    policyVisible.value = false
    await loadBooks()
  } catch {
    // 拦截器提示（含 409 BOOK_COMPILE_IN_PROGRESS）
  } finally {
    updatingPolicy.value = false
  }
}

/* ==================== 4. 触发编译 ==================== */
const compileVisible = ref(false)
const compiling = ref(false)
const compileForm = reactive<{
  bookId: string
  title: string
  mode: CompileMode
  chaptersCsv: string
  enableTrack2: boolean
  aggPromptVersion: string
  forceRecompute: boolean
  maxRewriteRounds: number
}>({
  bookId: '',
  title: '',
  mode: 'offline',
  chaptersCsv: '',
  enableTrack2: true,
  aggPromptVersion: '',
  forceRecompute: false,
  maxRewriteRounds: 2,
})

function openCompileDialog(row: BookSummaryDto): void {
  compileForm.bookId = row.bookId
  compileForm.title = row.title
  compileForm.mode = 'offline'
  compileForm.chaptersCsv = ''
  compileForm.enableTrack2 = true
  compileForm.aggPromptVersion = ''
  compileForm.forceRecompute = false
  compileForm.maxRewriteRounds = 2
  compileVisible.value = true
}

async function submitCompile(): Promise<void> {
  const chapters = parseChaptersCsv(compileForm.chaptersCsv)
  if (chapters === null) {
    notifyWarning('指定章节格式不合法，请输入正整数（1–10000）并以逗号分隔，例如 1,2')
    return
  }
  const targetBookId = compileForm.bookId
  compiling.value = true
  try {
    const accepted = await triggerBookCompile(targetBookId, {
      mode: compileForm.mode,
      chapters,
      enableTrack2: compileForm.enableTrack2,
      forceRecompute: compileForm.forceRecompute,
      aggPromptVersion: compileForm.aggPromptVersion.trim() || undefined,
      maxRewriteRounds: compileForm.maxRewriteRounds,
    })
    notifySuccess(`已提交编译任务 ${accepted.taskId}`)
    compileVisible.value = false
    void router.push({
      path: `/books/${encodeURIComponent(targetBookId)}`,
      query: { tab: 'tasks', taskId: accepted.taskId },
    })
  } catch {
    // 拦截器提示
  } finally {
    compiling.value = false
  }
}

/* ==================== 5. 级联删除 ==================== */
async function handleDelete(row: BookSummaryDto): Promise<void> {
  const targetBookId = row.bookId
  const targetTitle = row.title
  const ok = await confirmAction(
    '确认级联删除图书',
    `将永久删除《${targetTitle}》（${targetBookId}）及其全部章节解析、任务记录、解读块、批判卡片、重写 Diff、GCEMB 概念表与本地源文件，操作不可恢复。`,
    '确认删除',
    'warning',
  )
  if (!ok) return
  try {
    await deleteBook(targetBookId)
    notifySuccess(`已删除 ${targetBookId}`)
    await loadBooks()
  } catch {
    // 拦截器提示
  }
}

onMounted(() => {
  void loadBooks()
})
</script>

<template>
  <section class="workbench-card">
    <div class="page-header">
      <div>
        <h1 class="page-title">书目与版权工作台</h1>
        <p class="page-subtitle">默认上传策略为受限沙箱（RESTRICTED_SANDBOX），变更策略将立即驱逐 Caffeine 只读缓存。</p>
      </div>
      <el-button type="primary" @click="openUploadDialog">上传图书</el-button>
    </div>

    <div class="filter-bar">
      <el-input
        v-model="keyword"
        placeholder="搜索 bookId / 书名 / 作者"
        clearable
        class="filter-search"
      />
      <el-select v-model="policyFilter" class="filter-select">
        <el-option label="全部版权策略" value="ALL" />
        <el-option label="公版全量 (PUBLIC_DOMAIN)" value="PUBLIC_DOMAIN" />
        <el-option label="受限沙箱 (RESTRICTED_SANDBOX)" value="RESTRICTED_SANDBOX" />
      </el-select>
      <el-button :loading="loading" @click="loadBooks">刷新</el-button>
    </div>

    <el-table v-loading="loading" :data="filteredBooks" stripe class="tabular-nums books-table">
      <el-table-column prop="bookId" label="bookId" width="114" show-overflow-tooltip>
        <template #default="{ row }">
          <span class="mono cell-compact">{{ row.bookId }}</span>
        </template>
      </el-table-column>
      <el-table-column label="书名 / 作者" min-width="206">
        <template #default="{ row }">
          <div class="book-title-cell">{{ row.title }}</div>
          <div class="book-author-cell">{{ row.author || '未填写作者' }}</div>
        </template>
      </el-table-column>
      <el-table-column label="版权策略" width="84">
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
      <el-table-column label="源文件" width="62">
        <template #default="{ row }">
          <span :class="row.hasSourceFile ? 'src-ok' : 'src-missing'">
            {{ row.hasSourceFile ? '已就绪' : '缺失' }}
          </span>
        </template>
      </el-table-column>
      <el-table-column label="编译进度" width="76">
        <template #default="{ row }">
          <span class="cell-nowrap">{{ row.completedChapterCount }} / {{ row.totalChapters }}</span>
        </template>
      </el-table-column>
      <el-table-column label="最新任务" width="84">
        <template #default="{ row }">
          <el-tag :type="getTaskStatusMeta(row.latestTaskStatus).tagType" size="small">
            {{ getTaskStatusMeta(row.latestTaskStatus).label }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="更新时间 (CST)" width="146">
        <template #default="{ row }">
          <span class="cell-time">{{ formatUtcToLocal(row.latestTaskUpdatedAt ?? row.createdAt) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="168">
        <template #default="{ row }">
          <div class="action-cell">
            <el-button link type="primary" size="small" @click="router.push(`/books/${encodeURIComponent(row.bookId)}`)">
              详情
            </el-button>
            <el-button
              link
              type="primary"
              size="small"
              :disabled="!row.hasSourceFile || isActiveTaskStatus(row.latestTaskStatus)"
              @click="openCompileDialog(row as BookSummaryDto)"
            >
              编译
            </el-button>
            <el-button link size="small" @click="openEditDialog(row as BookSummaryDto)">编辑</el-button>
            <el-button
              link
              size="small"
              :disabled="isActiveTaskStatus(row.latestTaskStatus)"
              @click="openPolicyDialog(row as BookSummaryDto)"
            >
              策略
            </el-button>
            <el-button
              link
              type="danger"
              size="small"
              :disabled="isActiveTaskStatus(row.latestTaskStatus)"
              @click="handleDelete(row as BookSummaryDto)"
            >
              删除
            </el-button>
          </div>
        </template>
      </el-table-column>
    </el-table>

    <!-- 上传图书弹窗 -->
    <el-dialog
      v-model="uploadVisible"
      title="上传 EPUB / TXT 图书"
      width="520px"
      destroy-on-close
      :close-on-click-modal="!uploading"
      :close-on-press-escape="!uploading"
      :show-close="!uploading"
      :before-close="makeBeforeClose(() => uploading)"
    >
      <el-form label-width="108px">
        <el-form-item label="电子书文件" required>
          <input ref="fileInputRef" type="file" accept=".epub,.txt" class="file-input" @change="handleFileChange" />
          <div v-if="uploadForm.file" class="field-hint">
            已选择：{{ uploadForm.file.name }}（{{ (uploadForm.file.size / 1024).toFixed(1) }} KB）
          </div>
        </el-form-item>
        <el-form-item label="bookId">
          <el-input v-model="uploadForm.bookId" placeholder="可选；留空由服务端自动派生" />
        </el-form-item>
        <el-form-item label="书名">
          <el-input v-model="uploadForm.title" placeholder="可选；留空取文件名" />
        </el-form-item>
        <el-form-item label="作者">
          <el-input v-model="uploadForm.author" placeholder="可选" />
        </el-form-item>
        <el-form-item label="版权策略">
          <el-radio-group v-model="uploadForm.copyrightPolicy">
            <el-radio value="RESTRICTED_SANDBOX">受限沙箱（默认安全）</el-radio>
            <el-radio value="PUBLIC_DOMAIN">公版全量</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="覆盖已有">
          <el-switch v-model="uploadForm.overwrite" />
          <span class="field-inline-hint">仅当 bookId 已存在且需替换源文件时开启</span>
        </el-form-item>
      </el-form>
      <el-alert
        v-if="uploadConflictHint"
        title="该 bookId 已存在（409 BOOK_ALREADY_EXISTS）。如需替换源文件，请开启「覆盖已有」后重试。"
        type="warning"
        :closable="false"
        show-icon
      />
      <template #footer>
        <el-button :disabled="uploading" @click="uploadVisible = false">取消</el-button>
        <el-button type="primary" :loading="uploading" @click="submitUpload">上传入库</el-button>
      </template>
    </el-dialog>

    <!-- 编辑元数据弹窗 -->
    <el-dialog
      v-model="editVisible"
      title="编辑图书元数据"
      width="460px"
      destroy-on-close
      :close-on-click-modal="!editing"
      :close-on-press-escape="!editing"
      :show-close="!editing"
      :before-close="makeBeforeClose(() => editing)"
    >
      <el-form label-width="84px">
        <el-form-item label="bookId">
          <span class="mono">{{ editForm.bookId }}</span>
        </el-form-item>
        <el-form-item label="书名" required>
          <el-input v-model="editForm.title" maxlength="255" />
        </el-form-item>
        <el-form-item label="作者">
          <el-input v-model="editForm.author" maxlength="128" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="editing" @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="editing" @click="submitEdit">保存</el-button>
      </template>
    </el-dialog>

    <!-- 变更版权策略弹窗 -->
    <el-dialog
      v-model="policyVisible"
      title="变更版权策略"
      width="480px"
      destroy-on-close
      :close-on-click-modal="!updatingPolicy"
      :close-on-press-escape="!updatingPolicy"
      :show-close="!updatingPolicy"
      :before-close="makeBeforeClose(() => updatingPolicy)"
    >
      <p class="dialog-desc">
        图书：<strong>{{ policyForm.title }}</strong>（<span class="mono">{{ policyForm.bookId }}</span>）
      </p>
      <el-radio-group v-model="policyForm.copyrightPolicy" class="policy-radios">
        <el-radio value="RESTRICTED_SANDBOX">受限沙箱（RESTRICTED_SANDBOX）</el-radio>
        <el-radio value="PUBLIC_DOMAIN">公版全量（PUBLIC_DOMAIN）</el-radio>
      </el-radio-group>
      <div class="policy-note">
        切换为受限沙箱后，<code>/paragraphs</code> 原文接口立即返回 403，且所有 <code>shortQuote</code> 硬限 ≤100 字符；变更会同步驱逐该书 Caffeine 缓存。
      </div>
      <template #footer>
        <el-button :disabled="updatingPolicy" @click="policyVisible = false">取消</el-button>
        <el-button type="primary" :loading="updatingPolicy" @click="submitPolicy">确认变更</el-button>
      </template>
    </el-dialog>

    <!-- 触发编译弹窗 -->
    <el-dialog
      v-model="compileVisible"
      title="触发整书 / 指定章节编译"
      width="520px"
      destroy-on-close
      :close-on-click-modal="!compiling"
      :close-on-press-escape="!compiling"
      :show-close="!compiling"
      :before-close="makeBeforeClose(() => compiling)"
    >
      <el-form label-width="130px">
        <el-form-item label="目标图书">
          <span>{{ compileForm.title }}（<span class="mono">{{ compileForm.bookId }}</span>）</span>
        </el-form-item>
        <el-form-item label="编译模式">
          <el-radio-group v-model="compileForm.mode">
            <el-radio value="offline">offline（离线零费用）</el-radio>
            <el-radio value="live">live（在线大模型）</el-radio>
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
        <el-button :disabled="compiling" @click="compileVisible = false">取消</el-button>
        <el-button type="primary" :loading="compiling" @click="submitCompile">提交任务</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.filter-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 14px;
}

.filter-search {
  width: 260px;
}

.filter-select {
  width: 240px;
}

.books-table :deep(.el-table__cell .cell) {
  padding-left: 8px;
  padding-right: 8px;
}

.cell-compact {
  font-size: 12px;
}

.cell-nowrap {
  white-space: nowrap;
}

.cell-time {
  font-size: 12px;
  white-space: nowrap;
}

.action-cell {
  display: flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
}

.action-cell :deep(.el-button + .el-button) {
  margin-left: 0;
}

.action-cell :deep(.el-button.is-link) {
  padding: 0;
}

.book-title-cell {
  font-weight: 500;
  line-height: 1.35;
  color: var(--text-primary);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.book-author-cell {
  font-size: 12px;
  line-height: 1.35;
  color: var(--text-muted);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.src-ok {
  color: var(--semantic-success);
  font-size: 12px;
}

.src-missing {
  color: var(--semantic-danger);
  font-size: 12px;
}

.file-input {
  width: 100%;
  font-size: 13px;
}

.field-hint {
  margin-top: 4px;
  font-size: 12px;
  color: var(--text-secondary);
}

.field-inline-hint {
  margin-left: 10px;
  font-size: 12px;
  color: var(--text-muted);
}

.dialog-desc {
  margin: 0 0 12px;
  font-size: 13px;
  color: var(--text-secondary);
}

.policy-radios {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}

.policy-note {
  margin-top: 12px;
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--bg-subtle);
  font-size: 12px;
  color: var(--text-secondary);
  line-height: 1.6;
}
</style>
