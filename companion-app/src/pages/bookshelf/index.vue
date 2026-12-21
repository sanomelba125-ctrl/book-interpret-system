<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { onPullDownRefresh, onShow } from '@dcloudio/uni-app'
import { listBooks } from '@/api/books'
import { useSettingsStore, type ReaderTheme } from '@/stores/settings'
import type { BookSummaryDto } from '@/types/api'
import { POLICY_LABEL } from '@/utils/copyright'
import { offlineCache } from '@/utils/offlineCache'
import { formatUtcToLocal } from '@/utils/time'

const settings = useSettingsStore()

const books = ref<BookSummaryDto[]>([])
const loading = ref(false)
const notice = ref('')
const noticeKind = ref<'warn' | 'error'>('warn')
const isOfflineSnapshot = ref(false)
const cachedCounts = ref<Record<string, number>>({})
let reqSeq = 0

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
    // 部分端侧容器不支持动态导航栏配色
  }
}

watch(
  () => settings.readerTheme,
  (theme) => syncNavBarColor(theme),
)

function refreshCachedCounts(list: BookSummaryDto[]): void {
  const next: Record<string, number> = {}
  for (const book of list) {
    next[book.bookId] = offlineCache.listCachedReadingChapters(book.bookId).length
  }
  cachedCounts.value = next
}

function progressPercent(book: BookSummaryDto): number {
  if (!book.totalChapters || book.totalChapters <= 0) {
    return 0
  }
  return Math.min(100, Math.round((book.completedChapterCount / book.totalChapters) * 100))
}

function policyLabel(book: BookSummaryDto): string {
  return POLICY_LABEL[book.copyrightPolicy] ?? book.copyrightPolicy
}

function formatUpdated(value: string | null): string {
  return value ? formatUtcToLocal(value) : '尚未编译'
}

async function loadBooks(): Promise<void> {
  const currentSeq = ++reqSeq
  loading.value = true
  notice.value = ''
  isOfflineSnapshot.value = false

  if (settings.offlineOnly) {
    const cached = offlineCache.loadBooks()
    if (currentSeq !== reqSeq) {
      return
    }
    if (cached && cached.length > 0) {
      books.value = cached
      refreshCachedCounts(cached)
      isOfflineSnapshot.value = true
      noticeKind.value = 'warn'
      notice.value = '当前处于离线模式，显示本地快照'
    } else {
      books.value = []
      cachedCounts.value = {}
      noticeKind.value = 'warn'
      notice.value = '当前处于离线模式，本地尚无书架快照'
    }
    loading.value = false
    return
  }

  try {
    const data = await listBooks()
    if (currentSeq !== reqSeq) {
      return
    }
    books.value = data
    offlineCache.saveBooks(data)
    refreshCachedCounts(data)
  } catch (err) {
    if (currentSeq !== reqSeq) {
      return
    }
    const cached = offlineCache.loadBooks()
    if (cached && cached.length > 0) {
      books.value = cached
      refreshCachedCounts(cached)
      isOfflineSnapshot.value = true
      noticeKind.value = 'warn'
      notice.value = '网络未连接，当前显示离线快照'
    } else {
      books.value = []
      cachedCounts.value = {}
      noticeKind.value = 'error'
      notice.value = err instanceof Error ? err.message : '无法连接后端服务'
    }
  } finally {
    if (currentSeq === reqSeq) {
      loading.value = false
    }
  }
}

function handleRetry(): void {
  void loadBooks()
}

function goSettings(): void {
  uni.navigateTo({ url: '/pages/settings/index' })
}

function goChapters(book: BookSummaryDto): void {
  const query = [
    `bookId=${encodeURIComponent(book.bookId)}`,
    `title=${encodeURIComponent(book.title)}`,
    `policy=${encodeURIComponent(book.copyrightPolicy)}`,
  ].join('&')
  uni.navigateTo({ url: `/pages/chapters/index?${query}` })
}

onShow(() => {
  syncNavBarColor(settings.readerTheme)
  void loadBooks()
})

onPullDownRefresh(async () => {
  try {
    await loadBooks()
  } finally {
    uni.stopPullDownRefresh()
  }
})
</script>

<template>
  <view class="page-wrap" :class="themeClass">
    <view class="top-row">
      <view class="title-block">
        <view class="heading-line">
          <text class="heading">书架</text>
          <text v-if="settings.offlineOnly" class="offline-pill">离线模式</text>
        </view>
        <text class="sub">双源分层解读 · 版权合规伴读</text>
      </view>
      <text class="link-btn" @tap="goSettings">设置</text>
    </view>

    <view v-if="notice" class="notice-bar" :class="noticeKind === 'error' ? 'is-error' : 'is-warn'">
      <text class="notice-text">{{ notice }}</text>
      <text v-if="!settings.offlineOnly && isOfflineSnapshot" class="notice-action" @tap="handleRetry">
        重连
      </text>
    </view>

    <view v-if="loading && books.length === 0" class="skeleton-list">
      <view v-for="idx in 3" :key="idx" class="skeleton-card">
        <view class="skeleton-line is-title" />
        <view class="skeleton-line is-meta" />
        <view class="skeleton-bar" />
      </view>
    </view>

    <view v-else-if="!loading && books.length === 0" class="empty-state">
      <text class="empty-title">{{ settings.offlineOnly ? '暂无离线书架快照' : '暂无可阅读图书' }}</text>
      <text class="empty-desc">
        {{
          settings.offlineOnly
            ? '请先在设置页关闭离线演示模式，联网浏览并下载离线快照。'
            : '请确认后端服务已启动，或在设置页检查 API 地址配置。'
        }}
      </text>
      <view class="empty-actions">
        <button class="btn-primary" @tap="handleRetry">重新加载</button>
        <button class="btn-ghost" @tap="goSettings">前往设置</button>
      </view>
    </view>

    <view v-else class="book-list">
      <view v-for="book in books" :key="book.bookId" class="book-card" @tap="goChapters(book)">
        <view class="book-head">
          <text class="book-title">{{ book.title }}</text>
          <text
            class="policy-tag"
            :class="book.copyrightPolicy === 'PUBLIC_DOMAIN' ? 'is-ok' : 'is-warn'"
          >
            {{ policyLabel(book) }}
          </text>
        </view>

        <text class="book-author">{{ book.author || '未知作者' }}</text>

        <view class="progress-wrap">
          <view class="progress-track">
            <view class="progress-fill" :style="{ width: `${progressPercent(book)}%` }" />
          </view>
          <text class="progress-text">
            {{ book.completedChapterCount }} / {{ book.totalChapters }} 章已编译
          </text>
        </view>

        <view class="book-foot">
          <text class="foot-time">更新：{{ formatUpdated(book.latestTaskUpdatedAt) }}</text>
          <text v-if="(cachedCounts[book.bookId] ?? 0) > 0" class="cached-badge">
            已离线 {{ cachedCounts[book.bookId] }} 章
          </text>
        </view>
      </view>
    </view>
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
  --track: #ebe6dc;
  --ok-bg: #ecfdf5;
  --ok-text: #1f6f54;
  --warn-bg: #fffbeb;
  --warn-text: #9a6311;
  --danger-bg: #fef2f2;
  --danger-text: #b42318;
  --skeleton: #eeeae1;

  min-height: 100vh;
  padding: 18px 16px 28px;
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
  --track: #e3d7c3;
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
  --track: #2c3340;
  --ok-bg: #17322a;
  --ok-text: #6ee7b7;
  --warn-bg: #352b17;
  --warn-text: #fcd34d;
  --danger-bg: #3b1e21;
  --danger-text: #fca5a5;
  --skeleton: #2a303c;
}

.top-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 18px;
}

.title-block {
  flex: 1;
  min-width: 0;
}

.heading-line {
  display: flex;
  align-items: center;
  gap: 8px;
}

.heading {
  font-size: 24px;
  font-weight: 600;
  letter-spacing: 0.5px;
  color: var(--ink);
}

.offline-pill {
  font-size: 11px;
  line-height: 1.2;
  padding: 3px 8px;
  border-radius: 999px;
  background: var(--warn-bg);
  color: var(--warn-text);
  border: 1px solid var(--border);
}

.sub {
  display: block;
  margin-top: 4px;
  font-size: 12px;
  color: var(--ink-muted);
}

.link-btn {
  font-size: 14px;
  font-weight: 500;
  color: var(--brand);
  padding: 6px 10px;
  border-radius: 6px;
  background: var(--tint);
}

.notice-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.45;
  margin-bottom: 14px;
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
  gap: 12px;
}

.skeleton-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px;
}

.skeleton-line {
  background: var(--skeleton);
  border-radius: 4px;
}

.skeleton-line.is-title {
  width: 58%;
  height: 18px;
  margin-bottom: 10px;
}

.skeleton-line.is-meta {
  width: 34%;
  height: 12px;
  margin-bottom: 14px;
}

.skeleton-bar {
  width: 100%;
  height: 6px;
  border-radius: 999px;
  background: var(--skeleton);
}

.empty-state {
  margin-top: 32px;
  padding: 28px 20px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  text-align: center;
}

.empty-title {
  display: block;
  font-size: 16px;
  font-weight: 600;
  color: var(--ink);
}

.empty-desc {
  display: block;
  margin-top: 8px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--ink-muted);
}

.empty-actions {
  display: flex;
  justify-content: center;
  gap: 10px;
  margin-top: 18px;
}

.btn-primary,
.btn-ghost {
  margin: 0;
  font-size: 13px;
  line-height: 1;
  padding: 10px 18px;
  border-radius: 6px;
}

.btn-primary::after,
.btn-ghost::after {
  border: none;
}

.btn-primary {
  background: var(--brand);
  color: #ffffff;
}

.btn-ghost {
  background: var(--tint);
  color: var(--ink);
  border: 1px solid var(--border);
}

.book-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.book-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px;
}

.book-card:active {
  opacity: 0.9;
}

.book-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.book-title {
  flex: 1;
  min-width: 0;
  font-size: 17px;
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

.book-author {
  display: block;
  margin-top: 6px;
  font-size: 13px;
  color: var(--ink-secondary);
}

.progress-wrap {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 14px;
}

.progress-track {
  flex: 1;
  height: 6px;
  border-radius: 999px;
  background: var(--track);
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--brand);
}

.progress-text {
  flex-shrink: 0;
  font-size: 12px;
  color: var(--ink-secondary);
}

.book-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid var(--border);
}

.foot-time {
  font-size: 11px;
  color: var(--ink-muted);
}

.cached-badge {
  flex-shrink: 0;
  font-size: 11px;
  line-height: 1.2;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--tint);
  color: var(--brand);
}
</style>
