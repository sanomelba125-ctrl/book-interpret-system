<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { onLoad, onShow, onUnload } from '@dcloudio/uni-app'
import { getBookConcepts, listBookChapters } from '@/api/books'
import { getChapterReading, getParagraphPreview } from '@/api/reading'
import ConceptDrawer from '@/components/ConceptDrawer.vue'
import QuotePreviewPopup from '@/components/QuotePreviewPopup.vue'
import { useSettingsStore, type ReaderTheme } from '@/stores/settings'
import type { ChapterItemDto, ChapterReadingDto, CopyrightPolicy } from '@/types/api'
import { isRestrictedPolicy, POLICY_LABEL } from '@/utils/copyright'
import { offlineCache } from '@/utils/offlineCache'

const MAX_PRECACHE_PREVIEWS = 30

const settings = useSettingsStore()

const bookId = ref('')
const bookTitle = ref('')
const bookAuthor = ref('')
const bookPolicy = ref<CopyrightPolicy | ''>('')

const chapters = ref<ChapterItemDto[]>([])
const cachedChapters = ref<Set<number>>(new Set())
const loading = ref(false)
const notice = ref('')
const noticeKind = ref<'info' | 'warn' | 'error'>('warn')

const downloading = ref(false)
const downloadCurrent = ref(0)
const downloadTotal = ref(0)
const downloadPhase = ref('')
const downloadSummary = ref('')

const conceptVisible = ref(false)
const previewVisible = ref(false)
const previewParaId = ref('')
const previewReason = ref('')
const previewTargetChapterNo = ref<number | null>(null)

let reqSeq = 0
let unloaded = false

const themeClass = computed(() => `theme-${settings.readerTheme}`)

const NAV_COLORS: Record<ReaderTheme, { front: '#000000' | '#ffffff'; bg: string }> = {
  paper: { front: '#000000', bg: '#FAF8F4' },
  sepia: { front: '#000000', bg: '#F4ECE0' },
  night: { front: '#ffffff', bg: '#16181D' },
}

function syncNavBarColor(theme: ReaderTheme): void {
  if (typeof uni === 'undefined' || typeof uni.setNavigationBarColor !== 'function') {
    return
  }
  const palette = NAV_COLORS[theme]
  try {
    uni.setNavigationBarColor({
      frontColor: palette.front,
      backgroundColor: palette.bg,
    })
  } catch {
    // 忽略不支持动态导航栏配色的端侧容器
  }
}

watch(
  () => settings.readerTheme,
  (theme) => syncNavBarColor(theme),
)

const compiledChapters = computed(() => chapters.value.filter((ch) => ch.hasReading))
const hasAnyCachedReading = computed(() => cachedChapters.value.size > 0)

const policyDisplay = computed(() => {
  if (!bookPolicy.value) {
    return ''
  }
  return POLICY_LABEL[bookPolicy.value] ?? bookPolicy.value
})

const snapshotButtonLabel = computed(() => {
  if (downloading.value) {
    return downloadPhase.value || `正在缓存 ${downloadCurrent.value} / ${downloadTotal.value} 章…`
  }
  return hasAnyCachedReading.value ? '更新离线快照' : '下载离线快照'
})

function safeDecode(value: unknown): string {
  if (typeof value !== 'string') {
    return ''
  }
  try {
    return decodeURIComponent(value)
  } catch {
    return value
  }
}

function hydrateBookMetaFromCache(): void {
  if (!bookId.value) {
    return
  }
  const cachedBooks = offlineCache.loadBooks()
  if (!cachedBooks) {
    return
  }
  const target = cachedBooks.find((b) => b.bookId.toLowerCase() === bookId.value.toLowerCase())
  if (!target) {
    return
  }
  if (!bookTitle.value) {
    bookTitle.value = target.title
  }
  if (!bookAuthor.value) {
    bookAuthor.value = target.author
  }
  if (!bookPolicy.value) {
    bookPolicy.value = target.copyrightPolicy
  }
}

function refreshCachedChapters(): void {
  if (!bookId.value) {
    cachedChapters.value = new Set()
    return
  }
  const next = new Set<number>()
  for (const ch of chapters.value) {
    if (offlineCache.hasCachedReading(bookId.value, ch.chapterNo)) {
      next.add(ch.chapterNo)
    }
  }
  for (const no of offlineCache.listCachedReadingChapters(bookId.value)) {
    next.add(no)
  }
  cachedChapters.value = next
}

function formatFaithfulness(score: number | null): string {
  if (score === null || !Number.isFinite(score)) {
    return ''
  }
  return `忠实度 ${Math.round(score * 100)}%`
}

function isChapterCached(chapterNo: number): boolean {
  return cachedChapters.value.has(chapterNo)
}

async function loadChapters(): Promise<void> {
  if (!bookId.value || downloading.value) {
    return
  }
  const currentSeq = ++reqSeq
  loading.value = true
  notice.value = ''

  if (settings.offlineOnly) {
    const cached = offlineCache.loadChapters(bookId.value)
    if (currentSeq !== reqSeq) {
      return
    }
    if (cached && cached.length > 0) {
      chapters.value = cached
      noticeKind.value = 'warn'
      notice.value = '当前处于离线模式，显示本地目录快照'
    } else {
      chapters.value = []
      noticeKind.value = 'warn'
      notice.value = '当前处于离线模式，本地尚无该书目录快照'
    }
    refreshCachedChapters()
    loading.value = false
    return
  }

  try {
    const data = await listBookChapters(bookId.value)
    if (currentSeq !== reqSeq) {
      return
    }
    chapters.value = data
    offlineCache.saveChapters(bookId.value, data)
    refreshCachedChapters()
  } catch (err) {
    if (currentSeq !== reqSeq) {
      return
    }
    const cached = offlineCache.loadChapters(bookId.value)
    if (cached && cached.length > 0) {
      chapters.value = cached
      refreshCachedChapters()
      noticeKind.value = 'warn'
      notice.value = '网络未连接，当前显示离线目录快照'
    } else {
      chapters.value = []
      refreshCachedChapters()
      noticeKind.value = 'error'
      notice.value = err instanceof Error ? err.message : '加载章节目录失败'
    }
  } finally {
    if (currentSeq === reqSeq) {
      loading.value = false
    }
  }
}

function collectUniqueParaIds(readings: ChapterReadingDto[], maxCount: number): string[] {
  const seen = new Set<string>()
  const result: string[] = []
  for (const reading of readings) {
    for (const block of reading.blocks) {
      for (const paraId of block.citedParaIds) {
        if (paraId && !seen.has(paraId)) {
          seen.add(paraId)
          result.push(paraId)
          if (result.length >= maxCount) {
            return result
          }
        }
      }
      for (const link of block.recallLinks) {
        const paraId = link.targetParaId
        if (paraId && !seen.has(paraId)) {
          seen.add(paraId)
          result.push(paraId)
          if (result.length >= maxCount) {
            return result
          }
        }
      }
    }
  }
  return result
}

async function handleDownloadSnapshot(): Promise<void> {
  if (downloading.value) {
    return
  }
  if (settings.offlineOnly) {
    uni.showToast({ title: '请先关闭离线演示模式再下载快照', icon: 'none' })
    return
  }
  const targets = compiledChapters.value
  if (targets.length === 0) {
    uni.showToast({ title: '暂无可缓存的已编译章节', icon: 'none' })
    return
  }

  downloading.value = true
  downloadSummary.value = ''
  downloadCurrent.value = 0
  downloadTotal.value = targets.length
  downloadPhase.value = `正在缓存 0 / ${targets.length} 章…`

  const cachedReadings: ChapterReadingDto[] = []
  let savedReadingCount = 0
  let conceptsSaved = false
  let savedPreviewCount = 0
  let failedSaveCount = 0

  try {
    if (unloaded) {
      return
    }
    if (!offlineCache.saveChapters(bookId.value, chapters.value)) {
      failedSaveCount += 1
    }

    for (let i = 0; i < targets.length; i++) {
      if (unloaded) {
        return
      }
      const ch = targets[i]
      downloadCurrent.value = i + 1
      downloadPhase.value = `正在缓存 ${i + 1} / ${targets.length} 章…`
      try {
        const reading = await getChapterReading(bookId.value, ch.chapterNo)
        if (unloaded) {
          return
        }
        if (reading.restricted || isRestrictedPolicy(reading.copyrightPolicy)) {
          bookPolicy.value = reading.copyrightPolicy
          offlineCache.purgeBookPreviews(bookId.value)
        }
        if (offlineCache.saveReading(bookId.value, ch.chapterNo, reading)) {
          cachedReadings.push(reading)
          savedReadingCount += 1
        } else {
          failedSaveCount += 1
        }
      } catch {
        // 单章失败不阻断其余章节快照
      }
    }

    if (unloaded) {
      return
    }

    downloadPhase.value = '正在缓存概念表…'
    try {
      const concepts = await getBookConcepts(bookId.value)
      if (unloaded) {
        return
      }
      if (offlineCache.saveConcepts(bookId.value, concepts)) {
        conceptsSaved = true
      } else {
        failedSaveCount += 1
      }
    } catch {
      conceptsSaved = false
    }

    if (unloaded) {
      return
    }

    const paraIds = collectUniqueParaIds(cachedReadings, MAX_PRECACHE_PREVIEWS)
    for (let i = 0; i < paraIds.length; i++) {
      if (unloaded) {
        return
      }
      downloadPhase.value = `正在缓存引文 ${i + 1} / ${paraIds.length}…`
      try {
        const preview = await getParagraphPreview(bookId.value, paraIds[i])
        if (unloaded) {
          return
        }
        if (offlineCache.savePreview(bookId.value, paraIds[i], preview)) {
          savedPreviewCount += 1
        } else {
          failedSaveCount += 1
        }
      } catch {
        // 单条引文预览失败不影响整体离线包
      }
    }

    if (unloaded) {
      return
    }

    refreshCachedChapters()
    const failedNote = failedSaveCount > 0 ? `，${failedSaveCount} 项写入失败（存储空间不足）` : ''
    downloadSummary.value = conceptsSaved
      ? `已缓存 ${savedReadingCount} 章解读、概念表与 ${savedPreviewCount} 条引文快照${failedNote}`
      : `已缓存 ${savedReadingCount} 章解读与 ${savedPreviewCount} 条引文快照（概念表未获取）${failedNote}`
    uni.showToast({
      title: failedSaveCount > 0 ? `快照已更新（${failedSaveCount} 项失败）` : '离线快照已更新',
      icon: 'none',
    })
  } finally {
    downloading.value = false
    downloadPhase.value = ''
  }
}

function handleOpenChapter(ch: ChapterItemDto): void {
  if (!ch.hasReading) {
    uni.showToast({ title: '该章节尚未编译', icon: 'none' })
    return
  }
  uni.navigateTo({
    url: `/pages/reader/index?bookId=${encodeURIComponent(bookId.value)}&chapterNo=${ch.chapterNo}`,
  })
}

function handleSelectConceptPara(payload: {
  paraId: string
  chapterNo: number
  concept: string
}): void {
  conceptVisible.value = false
  previewParaId.value = payload.paraId
  previewReason.value = `概念首现：${payload.concept}`
  previewTargetChapterNo.value = payload.chapterNo
  previewVisible.value = true
}

function handleJumpChapter(chapterNo: number): void {
  previewVisible.value = false
  uni.navigateTo({
    url: `/pages/reader/index?bookId=${encodeURIComponent(bookId.value)}&chapterNo=${chapterNo}`,
  })
}

function handleRetry(): void {
  void loadChapters()
}

onLoad((query) => {
  bookId.value = safeDecode(query?.bookId)
  bookTitle.value = safeDecode(query?.title)
  const rawPolicy = safeDecode(query?.policy)
  if (rawPolicy === 'PUBLIC_DOMAIN' || rawPolicy === 'RESTRICTED_SANDBOX') {
    bookPolicy.value = rawPolicy
  }
  hydrateBookMetaFromCache()
  refreshCachedChapters()
})

onShow(() => {
  syncNavBarColor(settings.readerTheme)
  hydrateBookMetaFromCache()
  refreshCachedChapters()
  void loadChapters()
})

onUnload(() => {
  unloaded = true
})
</script>

<template>
  <view class="page-wrap" :class="themeClass">
    <view class="header-card">
      <view class="header-top">
        <text class="book-title">{{ bookTitle || bookId || '章节目录' }}</text>
        <text
          v-if="policyDisplay"
          class="policy-tag"
          :class="bookPolicy === 'PUBLIC_DOMAIN' ? 'is-ok' : 'is-warn'"
        >
          {{ policyDisplay }}
        </text>
      </view>

      <text class="book-meta">
        {{ bookAuthor || '未知作者' }} · {{ compiledChapters.length }} / {{ chapters.length }} 章已编译
      </text>

      <view class="header-actions">
        <button class="action-btn is-secondary" @tap="conceptVisible = true">概念表</button>
        <button
          class="action-btn is-primary"
          :class="{ 'is-disabled': settings.offlineOnly || downloading }"
          :disabled="downloading"
          @tap="handleDownloadSnapshot"
        >
          {{ snapshotButtonLabel }}
        </button>
      </view>

      <view v-if="downloadSummary" class="summary-banner">
        <text>{{ downloadSummary }}</text>
      </view>
    </view>

    <view v-if="notice" class="notice-bar" :class="noticeKind === 'error' ? 'is-error' : 'is-warn'">
      <text class="notice-text">{{ notice }}</text>
      <text v-if="!settings.offlineOnly && noticeKind === 'error'" class="notice-action" @tap="handleRetry">
        重试
      </text>
    </view>

    <view v-if="loading && chapters.length === 0" class="skeleton-list">
      <view v-for="idx in 4" :key="idx" class="skeleton-card">
        <view class="skeleton-line is-title" />
        <view class="skeleton-line is-meta" />
      </view>
    </view>

    <view v-else-if="!loading && chapters.length === 0" class="empty-state">
      <text class="empty-title">暂无章节目录</text>
      <text class="empty-desc">
        {{
          settings.offlineOnly
            ? '离线模式下未找到该书目录快照，请先联网下载。'
            : '请检查服务连接后重试。'
        }}
      </text>
      <button v-if="!settings.offlineOnly" class="action-btn is-primary empty-btn" @tap="handleRetry">
        重新加载
      </button>
    </view>

    <view v-else class="chapter-list">
      <view
        v-for="ch in chapters"
        :key="ch.chapterNo"
        class="chapter-card"
        :class="{ 'is-muted': !ch.hasReading }"
        @tap="handleOpenChapter(ch)"
      >
        <view class="chapter-head">
          <view class="chapter-title-wrap">
            <text class="chapter-no">第 {{ ch.chapterNo }} 章</text>
            <text class="chapter-title">{{ ch.chapterTitle || `章节 ${ch.chapterNo}` }}</text>
          </view>
          <text v-if="isChapterCached(ch.chapterNo)" class="offline-badge">已离线</text>
          <text v-else-if="!ch.hasReading" class="pending-badge">未编译</text>
        </view>

        <text class="chapter-meta">{{ ch.sectionCount }} 节 · {{ ch.paraCount }} 段</text>

        <view v-if="ch.hasReading" class="badge-row">
          <text v-if="ch.faithfulnessScore !== null" class="micro-badge is-ok">
            {{ formatFaithfulness(ch.faithfulnessScore) }}
          </text>
          <text v-if="ch.critiqueCardCount > 0" class="micro-badge is-brand">
            核验卡 {{ ch.critiqueCardCount }}
          </text>
          <text v-if="ch.degradedBlockCount > 0" class="micro-badge is-warn">
            降级块 {{ ch.degradedBlockCount }}
          </text>
        </view>
      </view>
    </view>

    <ConceptDrawer
      :visible="conceptVisible"
      :book-id="bookId"
      :book-title="bookTitle"
      :theme="settings.readerTheme"
      @close="conceptVisible = false"
      @select-para="handleSelectConceptPara"
    />

    <QuotePreviewPopup
      :visible="previewVisible"
      :book-id="bookId"
      :para-id="previewParaId"
      :reason="previewReason"
      :target-chapter-no="previewTargetChapterNo"
      :current-chapter-no="null"
      :theme="settings.readerTheme"
      @close="previewVisible = false"
      @jump-chapter="handleJumpChapter"
    />
  </view>
</template>

<style scoped lang="scss">
.page-wrap {
  --bg: #faf8f4;
  --surface: #ffffff;
  --border: #e7e2d8;
  --ink: #1f2937;
  --ink-secondary: #4b5563;
  --ink-muted: #6b7280;
  --brand: #2f4f8f;
  --tint: #f4f6fa;
  --ok-bg: #ecfdf5;
  --ok-text: #1f6f54;
  --warn-bg: #fffbeb;
  --warn-text: #9a6311;
  --danger-bg: #fef2f2;
  --danger-text: #b42318;
  --skeleton: #eeeae1;

  min-height: 100vh;
  padding: 14px 16px 28px;
  box-sizing: border-box;
  background: var(--bg);
  color: var(--ink);
}

.page-wrap.theme-sepia {
  --bg: #f4ece0;
  --surface: #fbf6ec;
  --border: #dfd3bf;
  --ink: #3b2f23;
  --ink-secondary: #5c4c3b;
  --ink-muted: #7a6a57;
  --brand: #6b4c2a;
  --tint: #efe5d3;
  --ok-bg: #e4efe6;
  --ok-text: #255b3d;
  --warn-bg: #f7e8cf;
  --warn-text: #8a5612;
  --danger-bg: #f5dfdc;
  --danger-text: #9a2c24;
  --skeleton: #e6dccb;
}

.page-wrap.theme-night {
  --bg: #16181d;
  --surface: #1f232b;
  --border: #2f3542;
  --ink: #e5e7eb;
  --ink-secondary: #b4bac5;
  --ink-muted: #8a92a0;
  --brand: #7fa4e6;
  --tint: #242b38;
  --ok-bg: #17322a;
  --ok-text: #6ee7b7;
  --warn-bg: #352b17;
  --warn-text: #fcd34d;
  --danger-bg: #3b1e21;
  --danger-text: #fca5a5;
  --skeleton: #2a303c;
}

.header-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px;
  margin-bottom: 14px;
}

.header-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.book-title {
  flex: 1;
  min-width: 0;
  font-size: 19px;
  font-weight: 600;
  line-height: 1.35;
  color: var(--ink);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.policy-tag {
  flex-shrink: 0;
  white-space: nowrap;
  font-size: 11px;
  line-height: 1.2;
  padding: 3px 8px;
  border-radius: 999px;
}

.policy-tag.is-ok {
  background: var(--ok-bg);
  color: var(--ok-text);
}

.policy-tag.is-warn {
  background: var(--warn-bg);
  color: var(--warn-text);
}

.book-meta {
  display: block;
  margin-top: 6px;
  font-size: 13px;
  color: var(--ink-secondary);
}

.header-actions {
  display: flex;
  gap: 10px;
  margin-top: 14px;
}

.action-btn {
  margin: 0;
  font-size: 13px;
  line-height: 1.2;
  padding: 9px 14px;
  border-radius: 6px;
}

.action-btn::after {
  border: none;
}

.action-btn.is-secondary {
  background: var(--tint);
  color: var(--ink);
  border: 1px solid var(--border);
}

.action-btn.is-primary {
  flex: 1;
  background: var(--brand);
  color: #ffffff;
}

.action-btn.is-disabled {
  opacity: 0.55;
}

.summary-banner {
  margin-top: 12px;
  padding: 8px 10px;
  border-radius: 6px;
  background: var(--ok-bg);
  color: var(--ok-text);
  font-size: 12px;
  line-height: 1.45;
}

.notice-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 8px;
  font-size: 12px;
  margin-bottom: 12px;
  border: 1px solid var(--border);
}

.notice-bar.is-warn {
  background: var(--warn-bg);
  color: var(--warn-text);
}

.notice-bar.is-error {
  background: var(--danger-bg);
  color: var(--danger-text);
}

.notice-text {
  flex: 1;
}

.notice-action {
  font-weight: 600;
  text-decoration: underline;
  flex-shrink: 0;
}

.skeleton-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.skeleton-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px;
}

.skeleton-line {
  background: var(--skeleton);
  border-radius: 4px;
}

.skeleton-line.is-title {
  width: 66%;
  height: 16px;
  margin-bottom: 8px;
}

.skeleton-line.is-meta {
  width: 30%;
  height: 12px;
}

.empty-state {
  margin-top: 24px;
  padding: 24px 18px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  text-align: center;
}

.empty-title {
  display: block;
  font-size: 15px;
  font-weight: 600;
  color: var(--ink);
}

.empty-desc {
  display: block;
  margin-top: 6px;
  font-size: 13px;
  color: var(--ink-muted);
}

.empty-btn {
  display: inline-block;
  margin-top: 14px;
}

.chapter-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.chapter-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px;
}

.chapter-card:active {
  opacity: 0.9;
}

.chapter-card.is-muted {
  opacity: 0.58;
}

.chapter-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.chapter-title-wrap {
  flex: 1;
  min-width: 0;
}

.chapter-no {
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  color: var(--brand);
  margin-right: 6px;
}

.chapter-title {
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--ink);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.offline-badge,
.pending-badge {
  flex-shrink: 0;
  font-size: 11px;
  line-height: 1.2;
  padding: 2px 8px;
  border-radius: 999px;
}

.offline-badge {
  background: var(--tint);
  color: var(--brand);
}

.pending-badge {
  background: var(--tint);
  color: var(--ink-muted);
}

.chapter-meta {
  display: block;
  margin-top: 6px;
  font-size: 12px;
  color: var(--ink-muted);
}

.badge-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
}

.micro-badge {
  font-size: 11px;
  line-height: 1.2;
  padding: 2px 7px;
  border-radius: 4px;
}

.micro-badge.is-ok {
  background: var(--ok-bg);
  color: var(--ok-text);
}

.micro-badge.is-brand {
  background: var(--tint);
  color: var(--brand);
}

.micro-badge.is-warn {
  background: var(--warn-bg);
  color: var(--warn-text);
}
</style>
