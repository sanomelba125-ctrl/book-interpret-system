<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { getBookConcepts } from '@/api/books'
import { type ReaderTheme, useSettingsStore } from '@/stores/settings'
import type { BookConceptsDto, ConceptItemDto } from '@/types/api'
import { ApiError, getFriendlyErrorMessage } from '@/utils/errors'
import { offlineCache } from '@/utils/offlineCache'

interface Props {
  visible: boolean
  bookId: string
  bookTitle?: string
  theme?: ReaderTheme
}

const props = defineProps<Props>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'select-para', payload: { paraId: string; chapterNo: number; concept: string }): void
}>()

const settings = useSettingsStore()

const loading = ref(false)
const errorText = ref('')
const fromOffline = ref(false)
const keyword = ref('')
const conceptData = ref<BookConceptsDto | null>(null)
let reqSeq = 0
let inFlightKey = ''

const themeClass = computed(() => `theme-${props.theme ?? settings.readerTheme}`)

const allConcepts = computed<ConceptItemDto[]>(() => conceptData.value?.concepts ?? [])

const totalCount = computed(() => conceptData.value?.totalCount ?? allConcepts.value.length)

const filteredConcepts = computed<ConceptItemDto[]>(() => {
  const q = keyword.value.trim().toLowerCase()
  if (!q) {
    return allConcepts.value
  }
  return allConcepts.value.filter((item) => {
    if (item.concept.toLowerCase().includes(q)) {
      return true
    }
    if (item.briefDef && item.briefDef.toLowerCase().includes(q)) {
      return true
    }
    return item.aliases.some((alias) => alias.toLowerCase().includes(q))
  })
})

const countHeaderText = computed(() => {
  const q = keyword.value.trim()
  if (!q) {
    return `${totalCount.value} / 80 个核心概念`
  }
  return `匹配 ${filteredConcepts.value.length} · 共 ${totalCount.value} / 80`
})

async function fetchConcepts(): Promise<void> {
  const bookId = props.bookId?.trim()
  if (!props.visible || !bookId) {
    return
  }
  const requestKey = bookId.toLowerCase()
  if (loading.value && inFlightKey === requestKey) {
    return
  }
  const currentSeq = ++reqSeq
  inFlightKey = requestKey
  loading.value = true
  errorText.value = ''
  fromOffline.value = false

  if (settings.offlineOnly) {
    const cached = offlineCache.loadConcepts(bookId)
    if (currentSeq !== reqSeq) {
      return
    }
    loading.value = false
    if (cached) {
      conceptData.value = cached
      fromOffline.value = true
    } else {
      conceptData.value = null
      errorText.value = '当前处于离线模式，本地尚未缓存该书概念表'
    }
    return
  }

  try {
    const remote = await getBookConcepts(bookId, undefined, settings.apiBaseUrl)
    if (currentSeq !== reqSeq) {
      return
    }
    offlineCache.saveConcepts(bookId, remote)
    conceptData.value = remote
  } catch (err) {
    if (currentSeq !== reqSeq) {
      return
    }
    const cached = offlineCache.loadConcepts(bookId)
    if (cached) {
      conceptData.value = cached
      fromOffline.value = true
    } else {
      conceptData.value = null
      if (err instanceof ApiError) {
        errorText.value = getFriendlyErrorMessage(err.errorCode, err.message)
      } else {
        errorText.value = '无法加载概念索引，请检查网络或切换离线快照'
      }
    }
  } finally {
    if (currentSeq === reqSeq) {
      inFlightKey = ''
      loading.value = false
    }
  }
}

watch(
  [() => props.visible, () => props.bookId],
  ([visible]) => {
    if (visible) {
      void fetchConcepts()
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

function clearKeyword(): void {
  keyword.value = ''
}

function handleSelect(item: ConceptItemDto): void {
  emit('select-para', {
    paraId: item.firstParaId,
    chapterNo: item.firstChapterNo,
    concept: item.concept,
  })
}
</script>

<template>
  <view v-if="visible" class="drawer-mask" :class="themeClass" @tap="handleClose">
    <view class="drawer-sheet" @tap.stop>
      <view class="sheet-handle" />

      <view class="drawer-header">
        <view class="header-main">
          <text class="drawer-title">全书概念表</text>
          <text class="drawer-subtitle">
            {{ bookTitle || conceptData?.bookTitle || bookId }}
          </text>
        </view>
        <view class="close-btn" @tap="handleClose">
          <text class="close-text">关闭</text>
        </view>
      </view>

      <view class="toolbar">
        <view class="search-box">
          <input
            v-model="keyword"
            class="search-input"
            placeholder="搜索概念、别名或释义"
            confirm-type="search"
          />
          <view v-if="keyword.trim()" class="clear-btn" @tap="clearKeyword">
            <text class="clear-text">清除</text>
          </view>
        </view>

        <view class="count-row">
          <text class="count-text">{{ countHeaderText }}</text>
          <view v-if="fromOffline" class="offline-pill">
            <text class="offline-text">离线快照</text>
          </view>
        </view>
      </view>

      <scroll-view scroll-y class="drawer-body">
        <view v-if="loading" class="state-box">
          <text class="state-text">正在加载概念索引…</text>
        </view>

        <view v-else-if="errorText" class="state-box error-box">
          <text class="error-text">{{ errorText }}</text>
        </view>

        <view v-else-if="!filteredConcepts.length" class="state-box">
          <text class="state-text">
            {{ keyword.trim() ? '未找到匹配的概念条目' : '该书暂无概念表数据' }}
          </text>
        </view>

        <view v-else class="concept-list">
          <view
            v-for="item in filteredConcepts"
            :key="`${item.seqNo}_${item.concept}`"
            class="concept-card"
            @tap="handleSelect(item)"
          >
            <view class="card-top">
              <text class="concept-name">{{ item.concept }}</text>
              <text class="coord-tag">第 {{ item.firstChapterNo }} 章 · {{ item.firstParaId }}</text>
            </view>

            <text v-if="item.aliases.length" class="alias-text">
              别名：{{ item.aliases.join(' / ') }}
            </text>

            <text v-if="item.briefDef && item.briefDef.trim()" class="def-text">
              {{ item.briefDef }}
            </text>
          </view>
        </view>
      </scroll-view>
    </view>
  </view>
</template>

<style lang="scss" scoped>
.drawer-mask {
  --bg: #faf8f4;
  --surface: #ffffff;
  --border: #e7e2d8;
  --ink: #1f2937;
  --ink-sub: #4b5563;
  --ink-muted: #6b7280;
  --accent: #2f4f8f;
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
  z-index: 880;
}

.drawer-mask.theme-sepia {
  --bg: #f4ece0;
  --surface: #fbf6ec;
  --border: #dfd3be;
  --ink: #3c2f23;
  --ink-sub: #5c4b3a;
  --ink-muted: #7a6855;
  --accent: #6c4a2b;
}

.drawer-mask.theme-night {
  --bg: #16181d;
  --surface: #1f232b;
  --border: #2f3542;
  --ink: #e5e7eb;
  --ink-sub: #cbd5e1;
  --ink-muted: #94a3b8;
  --accent: #7da2e8;
  --err-bg: #381d1d;
  --err-text: #f49b94;
}

.drawer-sheet {
  background: var(--surface);
  border-top-left-radius: 24rpx;
  border-top-right-radius: 24rpx;
  border-top: 1px solid var(--border);
  padding: 16rpx 28rpx calc(24rpx + env(safe-area-inset-bottom));
  height: 78vh;
  display: flex;
  flex-direction: column;
}

.sheet-handle {
  width: 64rpx;
  height: 6rpx;
  border-radius: 999rpx;
  background: var(--border);
  align-self: center;
  margin-bottom: 18rpx;
}

.drawer-header {
  display: flex;
  flex-direction: row;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16rpx;
  padding-bottom: 16rpx;
  border-bottom: 1px solid var(--border);
}

.header-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4rpx;
}

.drawer-title {
  font-size: 32rpx;
  font-weight: 600;
  color: var(--ink);
}

.drawer-subtitle {
  font-size: 24rpx;
  color: var(--ink-muted);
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

.toolbar {
  margin-top: 16rpx;
  display: flex;
  flex-direction: column;
  gap: 12rpx;
}

.search-box {
  display: flex;
  flex-direction: row;
  align-items: center;
  gap: 12rpx;
  padding: 0 18rpx;
  height: 72rpx;
  border-radius: 12rpx;
  border: 1px solid var(--border);
  background: var(--bg);
}

.search-input {
  flex: 1;
  min-width: 0;
  font-size: 26rpx;
  color: var(--ink);
}

.clear-btn {
  padding: 6rpx 12rpx;
}

.clear-text {
  font-size: 22rpx;
  color: var(--accent);
}

.count-row {
  display: flex;
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  gap: 12rpx;
}

.count-text {
  font-size: 23rpx;
  color: var(--ink-muted);
}

.offline-pill {
  padding: 4rpx 12rpx;
  border-radius: 999rpx;
  background: var(--bg);
  border: 1px solid var(--border);
}

.offline-text {
  font-size: 20rpx;
  color: var(--ink-muted);
}

.drawer-body {
  margin-top: 14rpx;
  flex: 1;
  min-height: 0;
}

.state-box {
  padding: 48rpx 20rpx;
  display: flex;
  align-items: center;
  justify-content: center;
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
}

.concept-list {
  display: flex;
  flex-direction: column;
  gap: 14rpx;
  padding-bottom: 20rpx;
}

.concept-card {
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 14rpx;
  padding: 18rpx 20rpx;
  display: flex;
  flex-direction: column;
  gap: 8rpx;
}

.card-top {
  display: flex;
  flex-direction: row;
  align-items: baseline;
  justify-content: space-between;
  gap: 12rpx;
}

.concept-name {
  font-size: 28rpx;
  font-weight: 600;
  color: var(--ink);
}

.coord-tag {
  font-size: 21rpx;
  color: var(--accent);
  flex-shrink: 0;
}

.alias-text {
  font-size: 22rpx;
  color: var(--ink-muted);
}

.def-text {
  font-size: 25rpx;
  line-height: 1.55;
  color: var(--ink-sub);
}
</style>
