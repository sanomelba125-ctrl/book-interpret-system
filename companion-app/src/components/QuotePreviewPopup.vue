<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { getParagraphPreview } from '@/api/reading'
import { type ReaderTheme, useSettingsStore } from '@/stores/settings'
import type { ParagraphPreviewDto } from '@/types/api'
import {
  isRestrictedPolicy,
  POLICY_LABEL,
  sanitizePreviewForCache,
  SHORT_QUOTE_MAX_LEN,
  truncateQuote100,
} from '@/utils/copyright'
import { ApiError, getFriendlyErrorMessage } from '@/utils/errors'
import { offlineCache } from '@/utils/offlineCache'

interface Props {
  visible: boolean
  bookId: string
  paraId: string
  reason?: string
  targetChapterNo?: number | null
  currentChapterNo?: number | null
  theme?: ReaderTheme
}

const props = defineProps<Props>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'jump-chapter', chapterNo: number): void
}>()

const settings = useSettingsStore()

const loading = ref(false)
const errorText = ref('')
const fromOffline = ref(false)
const expanded = ref(false)
const preview = ref<ParagraphPreviewDto | null>(null)
let reqSeq = 0
let inFlightKey = ''

const themeClass = computed(() => `theme-${props.theme ?? settings.readerTheme}`)

const isRestricted = computed(() => {
  if (!preview.value) {
    return true
  }
  return preview.value.restricted || isRestrictedPolicy(preview.value.copyrightPolicy)
})

const safeShortQuote = computed(() =>
  truncateQuote100(preview.value?.shortQuote ?? '', SHORT_QUOTE_MAX_LEN),
)

const canExpandFullText = computed(
  () => Boolean(!isRestricted.value && preview.value?.fullText && preview.value.fullText.trim()),
)

const policyBadgeText = computed(() => {
  if (!preview.value) {
    return ''
  }
  return POLICY_LABEL[preview.value.copyrightPolicy] ?? preview.value.copyrightPolicy
})

const coordinateLabel = computed(() => {
  if (preview.value) {
    return `第 ${preview.value.chapterNo} 章 · 第 ${preview.value.sectionNo} 节 · ${preview.value.paraId}`
  }
  if (props.targetChapterNo != null) {
    return `第 ${props.targetChapterNo} 章 · ${props.paraId}`
  }
  return props.paraId
})

const jumpTargetChapter = computed<number | null>(() => {
  const candidate =
    props.targetChapterNo != null ? props.targetChapterNo : (preview.value?.chapterNo ?? null)
  if (candidate == null || candidate === props.currentChapterNo) {
    return null
  }
  return candidate
})

async function fetchPreview(): Promise<void> {
  const bookId = props.bookId?.trim()
  const paraId = props.paraId?.trim()
  if (!props.visible || !bookId || !paraId) {
    return
  }
  const requestKey = `${bookId.toLowerCase()}:${paraId}`
  if (loading.value && inFlightKey === requestKey) {
    return
  }
  const currentSeq = ++reqSeq
  inFlightKey = requestKey
  loading.value = true
  errorText.value = ''
  fromOffline.value = false
  expanded.value = false
  preview.value = null

  if (settings.offlineOnly) {
    const cached = offlineCache.loadPreview(bookId, paraId)
    if (currentSeq !== reqSeq) {
      return
    }
    loading.value = false
    if (cached) {
      preview.value = sanitizePreviewForCache(cached)
      fromOffline.value = true
    } else {
      errorText.value = '当前处于离线模式，本地尚未缓存该段落引用'
    }
    return
  }

  try {
    const remote = await getParagraphPreview(bookId, paraId, settings.apiBaseUrl)
    if (currentSeq !== reqSeq) {
      return
    }
    const sanitized = sanitizePreviewForCache(remote)
    offlineCache.savePreview(bookId, paraId, remote)
    preview.value = sanitized
  } catch (err) {
    if (currentSeq !== reqSeq) {
      return
    }
    const cached = offlineCache.loadPreview(bookId, paraId)
    if (cached) {
      preview.value = sanitizePreviewForCache(cached)
      fromOffline.value = true
    } else if (err instanceof ApiError) {
      errorText.value = getFriendlyErrorMessage(err.errorCode, err.message)
    } else {
      errorText.value = '无法加载原文引用，请检查网络或切换离线快照'
    }
  } finally {
    if (currentSeq === reqSeq) {
      inFlightKey = ''
      loading.value = false
    }
  }
}

watch(
  [() => props.visible, () => props.bookId, () => props.paraId],
  ([visible]) => {
    if (visible) {
      void fetchPreview()
    } else {
      reqSeq += 1
      inFlightKey = ''
      loading.value = false
    }
  },
  { immediate: true },
)

function handleClose(): void {
  emit('close')
}

function handleJump(): void {
  if (jumpTargetChapter.value != null) {
    emit('jump-chapter', jumpTargetChapter.value)
  }
}

function toggleExpand(): void {
  if (canExpandFullText.value) {
    expanded.value = !expanded.value
  }
}
</script>

<template>
  <view v-if="visible" class="quote-mask" :class="themeClass" @tap="handleClose">
    <view class="quote-sheet" @tap.stop>
      <view class="sheet-handle" />

      <view class="sheet-header">
        <view class="header-main">
          <text class="sheet-title">原文引用核验</text>
          <text class="coord-text">{{ coordinateLabel }}</text>
        </view>
        <view class="close-btn" @tap="handleClose">
          <text class="close-text">关闭</text>
        </view>
      </view>

      <view v-if="reason && reason.trim()" class="reason-box">
        <text class="reason-label">回溯说明</text>
        <text class="reason-text">{{ reason.trim() }}</text>
      </view>

      <scroll-view scroll-y class="sheet-body">
        <view v-if="loading" class="state-box">
          <text class="state-text">正在读取核验引用…</text>
        </view>

        <view v-else-if="errorText" class="state-box error-box">
          <text class="error-text">{{ errorText }}</text>
        </view>

        <view v-else-if="preview" class="content-wrap">
          <view class="meta-row">
            <view class="meta-badges">
              <view class="pill" :class="isRestricted ? 'pill-warn' : 'pill-ok'">
                <text class="pill-text">{{ policyBadgeText }}</text>
              </view>
              <view v-if="fromOffline" class="pill pill-muted">
                <text class="pill-text">离线快照</text>
              </view>
            </view>
            <view class="pill pill-count">
              <text class="pill-text">{{ safeShortQuote.length }}/100</text>
            </view>
          </view>

          <view class="quote-card">
            <text class="quote-text">{{ safeShortQuote || '（暂无可展示的短引文）' }}</text>
          </view>

          <view v-if="isRestricted" class="sandbox-notice">
            <text class="sandbox-text">受限沙箱模式 · 仅展示 ≤100 字核验短引文</text>
          </view>

          <view v-else-if="canExpandFullText" class="fulltext-section">
            <view class="expand-bar" @tap="toggleExpand">
              <text class="expand-text">{{ expanded ? '收起原文全文' : '展开原文全文' }}</text>
              <text class="char-len-text">共 {{ preview.charLen }} 字</text>
            </view>
            <view v-if="expanded" class="fulltext-card">
              <text class="fulltext-content">{{ preview.fullText }}</text>
            </view>
          </view>
        </view>
      </scroll-view>

      <view v-if="jumpTargetChapter != null" class="sheet-footer">
        <button class="jump-btn" @tap="handleJump">前往第 {{ jumpTargetChapter }} 章</button>
      </view>
    </view>
  </view>
</template>

<style lang="scss" scoped>
.quote-mask {
  --bg: #faf8f4;
  --surface: #ffffff;
  --border: #e7e2d8;
  --ink: #1f2937;
  --ink-sub: #4b5563;
  --ink-muted: #6b7280;
  --accent: #2f4f8f;
  --quote-bg: #f6f3ec;
  --warn-bg: #fffbeb;
  --warn-text: #9a6311;
  --ok-bg: #ecfdf5;
  --ok-text: #1f6f54;
  --err-bg: #fef2f2;
  --err-text: #b42318;

  position: fixed;
  left: 0;
  right: 0;
  top: 0;
  bottom: 0;
  background: rgba(15, 23, 42, 0.45);
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
  z-index: 900;
}

.quote-mask.theme-sepia {
  --bg: #f4ece0;
  --surface: #fbf6ec;
  --border: #dfd3be;
  --ink: #3c2f23;
  --ink-sub: #5c4b3a;
  --ink-muted: #7a6855;
  --accent: #6c4a2b;
  --quote-bg: #efe4d2;
}

.quote-mask.theme-night {
  --bg: #16181d;
  --surface: #1f232b;
  --border: #2f3542;
  --ink: #e5e7eb;
  --ink-sub: #cbd5e1;
  --ink-muted: #94a3b8;
  --accent: #7da2e8;
  --quote-bg: #262b35;
  --warn-bg: #362916;
  --warn-text: #f3c677;
  --ok-bg: #153126;
  --ok-text: #7bd6ae;
  --err-bg: #381d1d;
  --err-text: #f49b94;
}

.quote-sheet {
  background: var(--surface);
  border-top-left-radius: 24rpx;
  border-top-right-radius: 24rpx;
  border-top: 1px solid var(--border);
  padding: 16rpx 32rpx calc(28rpx + env(safe-area-inset-bottom));
  max-height: 78vh;
  display: flex;
  flex-direction: column;
}

.sheet-handle {
  width: 64rpx;
  height: 6rpx;
  border-radius: 999rpx;
  background: var(--border);
  align-self: center;
  margin-bottom: 20rpx;
}

.sheet-header {
  display: flex;
  flex-direction: row;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16rpx;
  padding-bottom: 18rpx;
  border-bottom: 1px solid var(--border);
}

.header-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6rpx;
}

.sheet-title {
  font-size: 32rpx;
  font-weight: 600;
  color: var(--ink);
}

.coord-text {
  font-size: 24rpx;
  color: var(--ink-muted);
  word-break: break-all;
}

.close-btn {
  padding: 8rpx 18rpx;
  border-radius: 10rpx;
  border: 1px solid var(--border);
  background: var(--bg);
}

.close-text {
  font-size: 24rpx;
  color: var(--ink-sub);
}

.reason-box {
  margin-top: 18rpx;
  padding: 14rpx 18rpx;
  border-radius: 12rpx;
  background: var(--bg);
  border-left: 6rpx solid var(--accent);
  display: flex;
  flex-direction: column;
  gap: 6rpx;
}

.reason-label {
  font-size: 22rpx;
  font-weight: 600;
  color: var(--accent);
}

.reason-text {
  font-size: 26rpx;
  line-height: 1.55;
  color: var(--ink-sub);
}

.sheet-body {
  margin-top: 18rpx;
  max-height: 46vh;
}

.state-box {
  padding: 40rpx 20rpx;
  align-items: center;
  justify-content: center;
  display: flex;
}

.state-text {
  font-size: 26rpx;
  color: var(--ink-muted);
}

.error-box {
  background: var(--err-bg);
  border-radius: 12rpx;
  padding: 24rpx;
}

.error-text {
  font-size: 26rpx;
  color: var(--err-text);
  line-height: 1.5;
}

.content-wrap {
  display: flex;
  flex-direction: column;
  gap: 18rpx;
  padding-bottom: 8rpx;
}

.meta-row {
  display: flex;
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  gap: 12rpx;
}

.meta-badges {
  display: flex;
  flex-direction: row;
  align-items: center;
  gap: 10rpx;
}

.pill {
  padding: 6rpx 14rpx;
  border-radius: 999rpx;
}

.pill-text {
  font-size: 22rpx;
  font-weight: 500;
}

.pill-warn {
  background: var(--warn-bg);
  color: var(--warn-text);
}

.pill-ok {
  background: var(--ok-bg);
  color: var(--ok-text);
}

.pill-muted,
.pill-count {
  background: var(--bg);
  border: 1px solid var(--border);
  color: var(--ink-muted);
}

.quote-card {
  background: var(--quote-bg);
  border: 1px solid var(--border);
  border-radius: 14rpx;
  padding: 22rpx 24rpx;
}

.quote-text {
  font-size: 28rpx;
  line-height: 1.7;
  color: var(--ink);
}

.sandbox-notice {
  padding: 14rpx 18rpx;
  border-radius: 12rpx;
  background: var(--warn-bg);
}

.sandbox-text {
  font-size: 24rpx;
  color: var(--warn-text);
  line-height: 1.45;
}

.fulltext-section {
  display: flex;
  flex-direction: column;
  gap: 12rpx;
}

.expand-bar {
  display: flex;
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  padding: 16rpx 20rpx;
  border-radius: 12rpx;
  border: 1px solid var(--border);
  background: var(--bg);
}

.expand-text {
  font-size: 26rpx;
  font-weight: 500;
  color: var(--accent);
}

.char-len-text {
  font-size: 22rpx;
  color: var(--ink-muted);
}

.fulltext-card {
  padding: 20rpx 24rpx;
  border-radius: 12rpx;
  border: 1px solid var(--border);
  background: var(--bg);
}

.fulltext-content {
  font-size: 27rpx;
  line-height: 1.75;
  color: var(--ink-sub);
}

.sheet-footer {
  margin-top: 22rpx;
  padding-top: 16rpx;
  border-top: 1px solid var(--border);
}

.jump-btn {
  background: var(--accent);
  color: #ffffff;
  font-size: 28rpx;
  font-weight: 500;
  border-radius: 12rpx;
  line-height: 2.5;
  border: none;
}

.jump-btn::after {
  border: none;
}
</style>
