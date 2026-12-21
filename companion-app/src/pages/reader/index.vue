<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { onHide, onLoad, onUnload } from '@dcloudio/uni-app'
import { getChapterParagraphs, getChapterReadingWithTiming } from '@/api/reading'
import ConceptDrawer from '@/components/ConceptDrawer.vue'
import CritiqueSection from '@/components/CritiqueSection.vue'
import QuotePreviewPopup from '@/components/QuotePreviewPopup.vue'
import TtsPlayerBar from '@/components/TtsPlayerBar.vue'
import { type ReaderTheme, useSettingsStore } from '@/stores/settings'
import type { ChapterParagraphsDto, ChapterReadingDto, InterpretationBlockDto } from '@/types/api'
import {
  POLICY_LABEL,
  canFetchFullParagraphs,
  isRestrictedPolicy,
  truncateQuote100,
} from '@/utils/copyright'
import { offlineCache } from '@/utils/offlineCache'

type ReaderTab = 'reading' | 'critique'

interface TtsPlayerBarExposed {
  stopAndDispose: () => void
  stop: () => void
}

interface ThemeOption {
  value: ReaderTheme
  label: string
}

interface SafeQuoteItem {
  text: string
  length: number
}

const THEME_OPTIONS: ThemeOption[] = [
  { value: 'paper', label: '纸感' },
  { value: 'sepia', label: '暖棕' },
  { value: 'night', label: '夜间' },
]

const MIN_FONT_SIZE = 14
const MAX_FONT_SIZE = 22

const settings = useSettingsStore()

const bookId = ref('')
const chapterNo = ref(1)
const activeTaskId = ref<string | undefined>(undefined)

const loading = ref(false)
const reading = ref<ChapterReadingDto | null>(null)
const rttMs = ref<number | null>(null)
const offlineNotice = ref('')
const errorText = ref('')

const activeTab = ref<ReaderTab>('reading')
const bookContentOnly = ref(false)
const activeTtsBlockId = ref<string | null>(null)

const scrollIntoViewId = ref('')
const scrollTop = ref(0)
const lastScrollTop = ref(0)

const ttsBarRef = ref<TtsPlayerBarExposed | null>(null)

/* ==================== 原文抽屉（仅公版书允许） ==================== */
const originalDrawerVisible = ref(false)
const originalDrawerLoading = ref(false)
const originalDrawerError = ref('')
const originalParagraphs = ref<ChapterParagraphsDto | null>(null)
const paragraphsCache = new Map<string, ChapterParagraphsDto>()

/* ==================== 短引文弹窗与概念抽屉 ==================== */
const quotePopupVisible = ref(false)
const quoteParaId = ref('')
const quoteReason = ref('')
const quoteTargetChapter = ref<number | null>(null)
const conceptDrawerVisible = ref(false)

let loadSeq = 0
let drawerSeq = 0

const themeClass = computed(() => `theme-${settings.readerTheme}`)

const bodyTextStyle = computed(() => ({
  fontSize: `${settings.fontSizePx}px`,
  lineHeight: '1.82',
}))

const isRestricted = computed<boolean>(() => {
  if (!reading.value) {
    return true
  }
  return reading.value.restricted || isRestrictedPolicy(reading.value.copyrightPolicy)
})

const allowFullOriginal = computed<boolean>(() => {
  if (!reading.value) {
    return false
  }
  return !reading.value.restricted && canFetchFullParagraphs(reading.value.copyrightPolicy)
})

const policyLabelText = computed(() => {
  if (!reading.value) {
    return ''
  }
  return POLICY_LABEL[reading.value.copyrightPolicy] ?? reading.value.copyrightPolicy
})

const bookBlockCount = computed(() => {
  const list = reading.value?.blocks ?? []
  return list.filter((b) => b.blockType === 'BOOK_CONTENT').length
})

const extBlockCount = computed(() => {
  const list = reading.value?.blocks ?? []
  return list.filter((b) => b.blockType === 'EXTERNAL_EXTENSION').length
})

interface DisplayBlock {
  block: InterpretationBlockDto
  safeQuotes: SafeQuoteItem[]
}

const visibleBlocks = computed<InterpretationBlockDto[]>(() => {
  const list = reading.value?.blocks ?? []
  if (!bookContentOnly.value) {
    return list
  }
  return list.filter((b) => b.blockType === 'BOOK_CONTENT')
})

const displayBlocks = computed<DisplayBlock[]>(() =>
  visibleBlocks.value.map((block) => ({
    block,
    safeQuotes: formatSafeQuotes(block.shortQuotes),
  })),
)

const critiqueCount = computed(() => reading.value?.critiqueCards?.length ?? 0)

const rttSlow = computed(() => rttMs.value !== null && rttMs.value > 200)

function safeDecode(raw: string): string {
  try {
    return decodeURIComponent(raw)
  } catch {
    return raw
  }
}

function formatPercent(score: number | null | undefined): string {
  if (score === null || score === undefined || !Number.isFinite(score)) {
    return '—'
  }
  const normalized = score <= 1 ? score * 100 : score
  return `${Math.round(normalized)}%`
}

function formatSafeQuotes(quotes: string[] | null | undefined): SafeQuoteItem[] {
  if (!quotes || !quotes.length) {
    return []
  }
  const items: SafeQuoteItem[] = []
  for (const raw of quotes) {
    const safeText = truncateQuote100(raw)
    if (safeText) {
      items.push({ text: safeText, length: safeText.length })
    }
  }
  return items
}

function updateNavTitle(ch: number, bookTitle?: string): void {
  if (typeof uni === 'undefined' || typeof uni.setNavigationBarTitle !== 'function') {
    return
  }
  const suffix = bookTitle && bookTitle.trim() ? ` · ${bookTitle.trim()}` : ''
  try {
    uni.setNavigationBarTitle({ title: `第 ${ch} 章${suffix}` })
  } catch {
    // 忽略部分运行环境动态标题限制
  }
}

function toSafeBlockDomId(blockId: string): string {
  return `blk-${blockId.replace(/[^A-Za-z0-9_-]/g, '_')}`
}

function clearBookParagraphsCache(targetBookId: string): void {
  const prefix = `${targetBookId.toLowerCase()}:`
  for (const key of Array.from(paragraphsCache.keys())) {
    if (key.startsWith(prefix)) {
      paragraphsCache.delete(key)
    }
  }
}

function enforceRestrictedCleanup(data: ChapterReadingDto): void {
  if (data.restricted || isRestrictedPolicy(data.copyrightPolicy)) {
    offlineCache.purgeBookPreviews(bookId.value)
    clearBookParagraphsCache(bookId.value)
  }
}

function closeOverlays(): void {
  quotePopupVisible.value = false
  conceptDrawerVisible.value = false
  originalDrawerVisible.value = false
  originalDrawerLoading.value = false
  originalDrawerError.value = ''
  originalParagraphs.value = null
}

function resetScrollPosition(): void {
  scrollIntoViewId.value = ''
  const resetTarget = lastScrollTop.value === 0 ? 0.1 : 0
  scrollTop.value = resetTarget
  void nextTick(() => {
    scrollTop.value = 0
  })
}

function onScroll(evt: { detail?: { scrollTop?: number } }): void {
  const top = evt?.detail?.scrollTop
  if (typeof top === 'number' && Number.isFinite(top)) {
    lastScrollTop.value = top
  }
}

async function loadChapter(targetChapterNo: number, targetTaskId?: string): Promise<void> {
  if (!bookId.value) {
    errorText.value = '缺少图书标识参数，请返回书架重新进入。'
    return
  }

  const seq = ++loadSeq
  drawerSeq += 1

  ttsBarRef.value?.stop()
  activeTtsBlockId.value = null
  closeOverlays()
  resetScrollPosition()

  chapterNo.value = targetChapterNo
  activeTaskId.value = targetTaskId
  activeTab.value = 'reading'
  rttMs.value = null
  offlineNotice.value = ''
  errorText.value = ''
  reading.value = null
  loading.value = true

  updateNavTitle(targetChapterNo)

  if (settings.offlineOnly) {
    const cached = offlineCache.loadReading(bookId.value, targetChapterNo)
    if (seq !== loadSeq) {
      return
    }
    if (cached) {
      enforceRestrictedCleanup(cached)
      reading.value = cached
      offlineNotice.value = '离线演示模式 · 当前显示本地快照'
      updateNavTitle(cached.chapterNo, cached.bookTitle)
    } else {
      errorText.value = '离线演示模式下未找到本章本地快照，请在连网后下载快照或关闭离线模式。'
    }
    loading.value = false
    return
  }

  try {
    const res = await getChapterReadingWithTiming(bookId.value, targetChapterNo, targetTaskId)
    if (seq !== loadSeq) {
      return
    }
    enforceRestrictedCleanup(res.data)
    reading.value = res.data
    rttMs.value = res.elapsedMs
    offlineCache.saveReading(bookId.value, targetChapterNo, res.data)
    updateNavTitle(res.data.chapterNo, res.data.bookTitle)
  } catch (err) {
    if (seq !== loadSeq) {
      return
    }
    const cached = offlineCache.loadReading(bookId.value, targetChapterNo)
    if (cached) {
      enforceRestrictedCleanup(cached)
      reading.value = cached
      rttMs.value = null
      offlineNotice.value = '网络未连接，当前显示离线快照'
      updateNavTitle(cached.chapterNo, cached.bookTitle)
    } else {
      reading.value = null
      errorText.value = err instanceof Error && err.message ? err.message : '加载章节解读失败'
    }
  } finally {
    if (seq === loadSeq) {
      loading.value = false
    }
  }
}

async function openOriginalDrawer(): Promise<void> {
  if (
    !reading.value ||
    reading.value.restricted ||
    !canFetchFullParagraphs(reading.value.copyrightPolicy)
  ) {
    return
  }

  const targetChapter = reading.value.chapterNo
  const cacheKey = `${bookId.value.toLowerCase()}:${targetChapter}`
  const seq = ++drawerSeq

  originalDrawerVisible.value = true
  originalDrawerError.value = ''

  const cached = paragraphsCache.get(cacheKey)
  if (cached) {
    originalParagraphs.value = cached
    originalDrawerLoading.value = false
    return
  }

  originalParagraphs.value = null

  if (settings.offlineOnly) {
    originalDrawerLoading.value = false
    originalDrawerError.value = '离线演示模式下暂无本章原文缓存，请切换在线模式查看。'
    return
  }

  originalDrawerLoading.value = true
  try {
    const data = await getChapterParagraphs(bookId.value, targetChapter)
    if (seq !== drawerSeq) {
      return
    }
    paragraphsCache.set(cacheKey, data)
    originalParagraphs.value = data
  } catch (err) {
    if (seq !== drawerSeq) {
      return
    }
    originalDrawerError.value = err instanceof Error && err.message ? err.message : '原文加载失败'
  } finally {
    if (seq === drawerSeq) {
      originalDrawerLoading.value = false
    }
  }
}

function closeOriginalDrawer(): void {
  drawerSeq += 1
  originalDrawerVisible.value = false
  originalDrawerLoading.value = false
}

function openQuotePopup(paraId: string, reason = '', targetChapter: number | null = null): void {
  if (!paraId) {
    return
  }
  quoteParaId.value = paraId
  quoteReason.value = reason
  quoteTargetChapter.value = targetChapter
  quotePopupVisible.value = true
}

function handleSelectConceptPara(payload: {
  paraId: string
  chapterNo: number
  concept: string
}): void {
  conceptDrawerVisible.value = false
  openQuotePopup(payload.paraId, `概念「${payload.concept}」首次出现`, payload.chapterNo)
}

function handleJumpChapter(targetChapterNo: number): void {
  quotePopupVisible.value = false
  if (!Number.isFinite(targetChapterNo) || targetChapterNo < 1) {
    return
  }
  if (targetChapterNo === chapterNo.value) {
    return
  }
  void loadChapter(targetChapterNo)
}

function goPrevOrNextChapter(targetChapterNo: number | null | undefined): void {
  if (!targetChapterNo || targetChapterNo < 1) {
    return
  }
  void loadChapter(targetChapterNo)
}

function onActiveBlockChange(blockId: string | null): void {
  activeTtsBlockId.value = blockId
  if (!blockId || activeTab.value !== 'reading') {
    return
  }
  const targetId = toSafeBlockDomId(blockId)
  scrollIntoViewId.value = ''
  void nextTick(() => {
    scrollIntoViewId.value = targetId
  })
}

function stepFontSize(delta: number): void {
  settings.setFontSizePx(settings.fontSizePx + delta)
}

function retryLoad(): void {
  void loadChapter(chapterNo.value, activeTaskId.value)
}

onLoad((query) => {
  const rawBookId = typeof query?.bookId === 'string' ? safeDecode(query.bookId).trim() : ''
  const rawChapter = query?.chapterNo
  const parsed = Number(rawChapter ?? 1)
  const targetChapter = Number.isFinite(parsed) && parsed >= 1 ? Math.floor(parsed) : 1
  const rawTaskId = typeof query?.taskId === 'string' ? safeDecode(query.taskId).trim() : ''

  bookId.value = rawBookId
  chapterNo.value = targetChapter
  activeTaskId.value = rawTaskId || undefined

  if (rawBookId) {
    void loadChapter(targetChapter, activeTaskId.value)
  } else {
    errorText.value = '缺少图书标识参数，请返回书架重新进入。'
  }
})

onHide(() => {
  ttsBarRef.value?.stopAndDispose()
  activeTtsBlockId.value = null
})

onUnload(() => {
  loadSeq += 1
  drawerSeq += 1
  ttsBarRef.value?.stopAndDispose()
  activeTtsBlockId.value = null
})
</script>

<template>
  <view class="reader-root" :class="themeClass">
    <scroll-view
      class="reader-scroll"
      scroll-y
      :scroll-into-view="scrollIntoViewId"
      :scroll-top="scrollTop"
      scroll-with-animation
      @scroll="onScroll"
    >
      <view class="scroll-inner">
        <!-- 阅读偏好栏 -->
        <view class="prefs-bar">
          <view class="theme-group">
            <button
              v-for="opt in THEME_OPTIONS"
              :key="opt.value"
              class="pref-pill"
              :class="{ 'is-active': settings.readerTheme === opt.value }"
              @tap="settings.setReaderTheme(opt.value)"
            >
              <text class="pref-pill-text">{{ opt.label }}</text>
            </button>
          </view>

          <view class="font-stepper">
            <button
              class="step-btn"
              :disabled="settings.fontSizePx <= MIN_FONT_SIZE"
              @tap="stepFontSize(-1)"
            >
              <text class="step-btn-text">A-</text>
            </button>
            <text class="font-val tabular-nums">{{ settings.fontSizePx }}px</text>
            <button
              class="step-btn"
              :disabled="settings.fontSizePx >= MAX_FONT_SIZE"
              @tap="stepFontSize(1)"
            >
              <text class="step-btn-text">A+</text>
            </button>
          </view>
        </view>

        <!-- 离线 / 弱网提示条 -->
        <view v-if="offlineNotice" class="amber-banner">
          <text class="amber-banner-text">{{ offlineNotice }}</text>
        </view>

        <!-- 加载态 -->
        <view v-if="loading" class="state-card">
          <text class="state-title">正在加载第 {{ chapterNo }} 章解读…</text>
          <text class="state-desc">读取分层解读块、短引文坐标与批判核验卡</text>
        </view>

        <!-- 错误空态 -->
        <view v-else-if="errorText && !reading" class="state-card is-error">
          <text class="state-title">未能打开本章解读</text>
          <text class="state-desc">{{ errorText }}</text>
          <button class="retry-btn" @tap="retryLoad">
            <text class="retry-btn-text">重新加载</text>
          </button>
        </view>

        <!-- 主体内容 -->
        <template v-else-if="reading">
          <!-- 紧凑章节头 -->
          <view class="chapter-header">
            <view class="header-top-meta">
              <text class="book-label">{{ reading.bookTitle || bookId }}</text>
              <view class="header-pills">
                <text class="policy-pill" :class="isRestricted ? 'is-warn' : 'is-ok'">
                  {{ policyLabelText }}
                </text>
                <text v-if="rttMs !== null" class="rtt-pill tabular-nums" :class="{ 'is-slow': rttSlow }">
                  {{ rttMs }} ms
                </text>
              </view>
            </view>

            <text class="chapter-kicker tabular-nums">第 {{ reading.chapterNo }} 章</text>
            <text class="chapter-title">{{ reading.chapterTitle }}</text>

            <view class="quality-row tabular-nums">
              <text class="q-badge">忠实度 {{ formatPercent(reading.faithfulnessScore) }}</text>
              <text class="q-badge">完整性 {{ formatPercent(reading.completenessScore) }}</text>
              <text class="q-badge" :class="{ 'is-warn': reading.degradedBlockCount > 0 }">
                降级 {{ reading.degradedBlockCount }}
              </text>
              <text v-if="reading.rewriteRounds > 0" class="q-badge">
                重写 {{ reading.rewriteRounds }} 轮
              </text>
            </view>

            <view class="header-actions">
              <button class="action-btn is-secondary" @tap="conceptDrawerVisible = true">
                <text class="action-btn-text">概念表</text>
              </button>

              <button v-if="allowFullOriginal" class="action-btn is-primary" @tap="openOriginalDrawer">
                <text class="action-btn-text is-on-primary">查看原文</text>
              </button>

              <view v-else class="compliance-pill">
                <text class="compliance-pill-text">受限沙箱 · 仅展示 ≤100 字核验短引文</text>
              </view>
            </view>
          </view>

          <!-- 分段导航 -->
          <view class="segmented-bar">
            <button
              class="seg-item"
              :class="{ 'is-active': activeTab === 'reading' }"
              @tap="activeTab = 'reading'"
            >
              <text class="seg-text tabular-nums">双源精读 ({{ visibleBlocks.length }})</text>
            </button>
            <button
              class="seg-item"
              :class="{ 'is-active': activeTab === 'critique' }"
              @tap="activeTab = 'critique'"
            >
              <text class="seg-text tabular-nums">批判核验 ({{ critiqueCount }})</text>
            </button>
          </view>

          <!-- 双源精读页签 -->
          <view v-if="activeTab === 'reading'" class="tab-panel">
            <view class="filter-row">
              <text class="filter-summary tabular-nums">
                原书 {{ bookBlockCount }} · 书外拓展 {{ extBlockCount }}
              </text>
              <button
                class="filter-pill"
                :class="{ 'is-active': bookContentOnly }"
                @tap="bookContentOnly = !bookContentOnly"
              >
                <text class="filter-pill-text">仅看原书精读</text>
              </button>
            </view>

            <view v-if="!visibleBlocks.length" class="state-card">
              <text class="state-desc">当前筛选条件下暂无解读块。</text>
            </view>

            <view
              v-for="item in displayBlocks"
              :id="toSafeBlockDomId(item.block.blockId)"
              :key="item.block.blockId"
              class="block-card"
              :class="[
                item.block.blockType === 'EXTERNAL_EXTENSION' ? 'is-external' : 'is-book',
                { 'is-tts-active': activeTtsBlockId === item.block.blockId },
              ]"
            >
              <view class="block-head tabular-nums">
                <view class="block-head-left">
                  <text
                    class="source-pill"
                    :class="item.block.blockType === 'EXTERNAL_EXTENSION' ? 'is-ext' : 'is-orig'"
                  >
                    {{
                      item.block.blockType === 'EXTERNAL_EXTENSION'
                        ? '书外拓展 · 非原书内容'
                        : '原书精读'
                    }}
                  </text>
                  <text v-if="item.block.rewriteRound > 0" class="rewrite-tag">
                    R{{ item.block.rewriteRound }}
                  </text>
                </view>
                <text v-if="activeTtsBlockId === item.block.blockId" class="tts-speaking-tag">
                  朗读中
                </text>
                <text v-else class="block-seq">#{{ item.block.seqNo }}</text>
              </view>

              <view v-if="item.block.degradedToQuote" class="degraded-banner">
                <text class="degraded-banner-text">已降级为短引文保底 · 仅保留 ≤100 字核验短引文</text>
              </view>

              <text class="block-body" :style="bodyTextStyle">{{ item.block.content }}</text>

              <view v-if="item.safeQuotes.length" class="quotes-box">
                <view v-for="(q, idx) in item.safeQuotes" :key="idx" class="quote-item">
                  <text class="quote-text">“{{ q.text }}”</text>
                  <text class="quote-len tabular-nums">{{ q.length }}/100</text>
                </view>
              </view>

              <view
                v-if="
                  (item.block.citedParaIds && item.block.citedParaIds.length) ||
                  (item.block.recallLinks && item.block.recallLinks.length)
                "
                class="links-row"
              >
                <button
                  v-for="pid in item.block.citedParaIds"
                  :key="pid"
                  class="para-chip"
                  @tap="openQuotePopup(pid, '', null)"
                >
                  <text class="para-chip-text">#{{ pid }}</text>
                </button>
                <button
                  v-for="(rl, idx) in item.block.recallLinks"
                  :key="`${rl.targetParaId}-${idx}`"
                  class="recall-chip"
                  @tap="openQuotePopup(rl.targetParaId, rl.reason, rl.targetChapterNo)"
                >
                  <text class="recall-chip-text">
                    {{ rl.anchorText }} · 第{{ rl.targetChapterNo }}章
                  </text>
                </button>
              </view>
            </view>
          </view>

          <!-- 批判核验页签 -->
          <view v-else class="tab-panel">
            <CritiqueSection :cards="reading.critiqueCards" :theme="settings.readerTheme" />
          </view>

          <!-- 章节底栏翻页 -->
          <view class="chapter-footer">
            <button
              class="nav-btn"
              :disabled="!reading.prevChapterNo"
              @tap="goPrevOrNextChapter(reading.prevChapterNo)"
            >
              <text class="nav-btn-text">上一章</text>
            </button>
            <text class="nav-indicator tabular-nums">第 {{ reading.chapterNo }} 章</text>
            <button
              class="nav-btn"
              :disabled="!reading.nextChapterNo"
              @tap="goPrevOrNextChapter(reading.nextChapterNo)"
            >
              <text class="nav-btn-text">下一章</text>
            </button>
          </view>
        </template>

        <view class="bottom-spacer" />
      </view>
    </scroll-view>

    <!-- 吸底原生听书控制条 -->
    <view v-if="reading" class="tts-bar-host">
      <TtsPlayerBar
        ref="ttsBarRef"
        :blocks="reading.blocks"
        :theme="settings.readerTheme"
        @active-block-change="onActiveBlockChange"
      />
    </view>

    <!-- 公版原文底sheet抽屉（严格受版权策略门控） -->
    <view
      v-if="originalDrawerVisible && allowFullOriginal"
      class="sheet-mask"
      @tap="closeOriginalDrawer"
    >
      <view class="sheet-panel" @tap.stop>
        <view class="sheet-head">
          <view class="sheet-head-meta">
            <text class="sheet-title tabular-nums">本章原文 · 第 {{ chapterNo }} 章</text>
            <text v-if="originalParagraphs" class="sheet-sub tabular-nums">
              共 {{ originalParagraphs.paragraphs.length }} 段 · 公版全量
            </text>
          </view>
          <button class="sheet-close-btn" @tap="closeOriginalDrawer">
            <text class="sheet-close-text">关闭</text>
          </button>
        </view>

        <scroll-view class="sheet-scroll" scroll-y>
          <view v-if="originalDrawerLoading" class="sheet-state">
            <text class="state-desc">正在加载本章公版原文…</text>
          </view>
          <view v-else-if="originalDrawerError" class="sheet-state">
            <text class="state-desc">{{ originalDrawerError }}</text>
          </view>
          <view v-else-if="originalParagraphs && originalParagraphs.paragraphs.length" class="para-list">
            <view
              v-for="para in originalParagraphs.paragraphs"
              :key="para.paraId"
              class="orig-para"
            >
              <text class="orig-para-meta tabular-nums">
                {{ para.paraId }} · 第 {{ para.sectionNo }} 节 · {{ para.charLen }} 字
              </text>
              <text class="orig-para-text" :style="bodyTextStyle">{{ para.text }}</text>
            </view>
          </view>
          <view v-else class="sheet-state">
            <text class="state-desc">本章暂无可展示的原文段落。</text>
          </view>
        </scroll-view>
      </view>
    </view>

    <!-- 短引文与 recall_link 跳段弹窗 -->
    <QuotePreviewPopup
      :visible="quotePopupVisible"
      :book-id="bookId"
      :para-id="quoteParaId"
      :reason="quoteReason"
      :target-chapter-no="quoteTargetChapter"
      :current-chapter-no="chapterNo"
      :theme="settings.readerTheme"
      @close="quotePopupVisible = false"
      @jump-chapter="handleJumpChapter"
    />

    <!-- 全书概念索引抽屉 -->
    <ConceptDrawer
      :visible="conceptDrawerVisible"
      :book-id="bookId"
      :book-title="reading?.bookTitle ?? ''"
      :theme="settings.readerTheme"
      @close="conceptDrawerVisible = false"
      @select-para="handleSelectConceptPara"
    />
  </view>
</template>

<style scoped lang="scss">
.reader-root {
  height: 100vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--bg-canvas, #faf8f4);
  color: var(--ink-primary, #1f2937);
  box-sizing: border-box;
}

.reader-root.theme-paper {
  --bg-canvas: #faf8f4;
  --bg-surface: #ffffff;
  --bg-subtle: #f3efe7;
  --border-color: #e7e2d8;
  --border-strong: #d5cdc0;
  --ink-primary: #1f2937;
  --ink-secondary: #4b5563;
  --ink-muted: #6b7280;
  --brand-indigo: #2f4f8f;
  --brand-indigo-soft: #eef2ff;
  --brand-indigo-border: #c7d2fe;
  --ext-bg: #f4f6fa;
  --ext-bar: #5b7bb2;
  --ext-text: #2f4f8f;
  --ok-bg: #ecfdf5;
  --ok-text: #1f6f54;
  --warn-bg: #fffbeb;
  --warn-border: #eed297;
  --warn-text: #9a6311;
  --danger-bg: #fef2f2;
  --danger-text: #b42318;
  --tts-active-bg: #f3f6fc;
  --mask-bg: rgba(17, 24, 39, 0.42);
}

.reader-root.theme-sepia {
  --bg-canvas: #f4ece0;
  --bg-surface: #fbf6ec;
  --bg-subtle: #ece1cf;
  --border-color: #dfd2bc;
  --border-strong: #cbba9e;
  --ink-primary: #2f261c;
  --ink-secondary: #594b3b;
  --ink-muted: #7a6a58;
  --brand-indigo: #395585;
  --brand-indigo-soft: #e8ecf4;
  --brand-indigo-border: #becae0;
  --ext-bg: #efe9de;
  --ext-bar: #6b7ea4;
  --ext-text: #395585;
  --ok-bg: #e7efe5;
  --ok-text: #295941;
  --warn-bg: #f8efd9;
  --warn-border: #ddc081;
  --warn-text: #85520f;
  --danger-bg: #f6e4e2;
  --danger-text: #9b2c20;
  --tts-active-bg: #ebe7de;
  --mask-bg: rgba(47, 38, 28, 0.46);
}

.reader-root.theme-night {
  --bg-canvas: #16181d;
  --bg-surface: #1f232b;
  --bg-subtle: #282d37;
  --border-color: #2f3542;
  --border-strong: #404859;
  --ink-primary: #e6e9ef;
  --ink-secondary: #b5bcc9;
  --ink-muted: #8a93a5;
  --brand-indigo: #8aa8e8;
  --brand-indigo-soft: #232d42;
  --brand-indigo-border: #3a4c73;
  --ext-bg: #1c222e;
  --ext-bar: #6b8fd4;
  --ext-text: #9ab5ec;
  --ok-bg: #182b24;
  --ok-text: #6ec6a0;
  --warn-bg: #2c2416;
  --warn-border: #665024;
  --warn-text: #e3b35c;
  --danger-bg: #2e1b1b;
  --danger-text: #f08a80;
  --tts-active-bg: #232a38;
  --mask-bg: rgba(0, 0, 0, 0.64);
}

.reader-scroll {
  flex: 1;
  height: 0;
  min-height: 0;
  width: 100%;
}

.scroll-inner {
  padding: 12px 14px 0;
  box-sizing: border-box;
}

.tabular-nums {
  font-variant-numeric: tabular-nums;
}

button {
  margin: 0;
  padding: 0;
  line-height: 1.2;
  background: transparent;
  color: inherit;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

button::after {
  border: none;
}

/* ==================== 阅读偏好栏 ==================== */
.prefs-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  margin-bottom: 10px;
  border-radius: 10px;
  background: var(--bg-surface);
  border: 1px solid var(--border-color);
}

.theme-group {
  display: flex;
  align-items: center;
  gap: 6px;
}

.pref-pill {
  padding: 5px 10px;
  border-radius: 999px;
  background: var(--bg-subtle);
  border: 1px solid transparent;
}

.pref-pill.is-active {
  background: var(--brand-indigo-soft);
  border-color: var(--brand-indigo-border);
}

.pref-pill-text {
  font-size: 12px;
  font-weight: 500;
  color: var(--ink-secondary);
}

.pref-pill.is-active .pref-pill-text {
  color: var(--brand-indigo);
  font-weight: 600;
}

.font-stepper {
  display: flex;
  align-items: center;
  gap: 6px;
}

.step-btn {
  padding: 4px 9px;
  border-radius: 6px;
  border: 1px solid var(--border-color);
  background: var(--bg-canvas);
}

.step-btn[disabled] {
  opacity: 0.4;
}

.step-btn-text {
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-primary);
}

.font-val {
  font-size: 12px;
  color: var(--ink-muted);
  min-width: 32px;
  text-align: center;
}

/* ==================== 提示与空态 ==================== */
.amber-banner {
  margin-bottom: 10px;
  padding: 9px 12px;
  border-radius: 8px;
  background: var(--warn-bg);
  border: 1px solid var(--warn-border);
}

.amber-banner-text {
  font-size: 12px;
  color: var(--warn-text);
  line-height: 1.5;
}

.state-card {
  padding: 28px 18px;
  border-radius: 12px;
  background: var(--bg-surface);
  border: 1px solid var(--border-color);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}

.state-card.is-error {
  border-color: var(--warn-border);
}

.state-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--ink-primary);
}

.state-desc {
  font-size: 13px;
  color: var(--ink-secondary);
  text-align: center;
  line-height: 1.6;
}

.retry-btn {
  margin-top: 6px;
  padding: 8px 18px;
  border-radius: 8px;
  background: var(--brand-indigo);
}

.retry-btn-text {
  font-size: 13px;
  font-weight: 600;
  color: #ffffff;
}

/* ==================== 紧凑章节头 ==================== */
.chapter-header {
  padding: 14px;
  border-radius: 12px;
  background: var(--bg-surface);
  border: 1px solid var(--border-color);
  margin-bottom: 12px;
}

.header-top-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.book-label {
  font-size: 12px;
  color: var(--ink-muted);
  flex: 1;
  min-width: 120px;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.header-pills {
  display: flex;
  align-items: center;
  gap: 6px;
}

.policy-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
}

.policy-pill.is-ok {
  background: var(--ok-bg);
  color: var(--ok-text);
}

.policy-pill.is-warn {
  background: var(--warn-bg);
  color: var(--warn-text);
}

.rtt-pill {
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--bg-subtle);
  color: var(--ok-text);
}

.rtt-pill.is-slow {
  color: var(--warn-text);
}

.chapter-kicker {
  display: block;
  margin-top: 8px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.5px;
  color: var(--brand-indigo);
}

.chapter-title {
  display: block;
  margin-top: 2px;
  font-size: 19px;
  font-weight: 700;
  line-height: 1.38;
  color: var(--ink-primary);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.quality-row {
  margin-top: 10px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.q-badge {
  font-size: 11px;
  padding: 3px 8px;
  border-radius: 6px;
  background: var(--bg-subtle);
  color: var(--ink-secondary);
}

.q-badge.is-warn {
  background: var(--warn-bg);
  color: var(--warn-text);
}

.header-actions {
  margin-top: 12px;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.action-btn {
  padding: 7px 12px;
  border-radius: 8px;
  border: 1px solid var(--border-color);
  background: var(--bg-canvas);
}

.action-btn.is-primary {
  background: var(--brand-indigo);
  border-color: var(--brand-indigo);
}

.action-btn-text {
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-primary);
}

.action-btn-text.is-on-primary {
  color: #ffffff;
}

.compliance-pill {
  padding: 6px 10px;
  border-radius: 8px;
  background: var(--warn-bg);
  border: 1px solid var(--warn-border);
  flex: 1;
  min-width: 180px;
}

.compliance-pill-text {
  font-size: 11px;
  color: var(--warn-text);
  font-weight: 500;
  line-height: 1.4;
}

/* ==================== 分段页签 ==================== */
.segmented-bar {
  display: flex;
  padding: 4px;
  border-radius: 10px;
  background: var(--bg-subtle);
  border: 1px solid var(--border-color);
  margin-bottom: 12px;
  gap: 4px;
}

.seg-item {
  flex: 1;
  padding: 8px 10px;
  border-radius: 7px;
  background: transparent;
}

.seg-item.is-active {
  background: var(--bg-surface);
  border: 1px solid var(--border-color);
}

.seg-text {
  font-size: 13px;
  font-weight: 500;
  color: var(--ink-secondary);
}

.seg-item.is-active .seg-text {
  color: var(--ink-primary);
  font-weight: 600;
}

/* ==================== 双源精读区 ==================== */
.tab-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.filter-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 0 2px;
}

.filter-summary {
  font-size: 12px;
  color: var(--ink-muted);
}

.filter-pill {
  padding: 5px 11px;
  border-radius: 999px;
  border: 1px solid var(--border-color);
  background: var(--bg-surface);
}

.filter-pill.is-active {
  background: var(--brand-indigo-soft);
  border-color: var(--brand-indigo-border);
}

.filter-pill-text {
  font-size: 12px;
  font-weight: 500;
  color: var(--ink-secondary);
}

.filter-pill.is-active .filter-pill-text {
  color: var(--brand-indigo);
  font-weight: 600;
}

.block-card {
  border-radius: 12px;
  border: 1px solid var(--border-color);
  padding: 14px;
  background: var(--bg-surface);
  transition: background-color 0.2s ease;
}

.block-card.is-external {
  background: var(--ext-bg);
  border-left: 3px solid var(--ext-bar);
}

.block-card.is-tts-active {
  background: var(--tts-active-bg);
  border-color: var(--brand-indigo-border);
  border-left: 3px solid var(--brand-indigo);
}

.block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
}

.block-head-left {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.source-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
}

.source-pill.is-orig {
  background: var(--ok-bg);
  color: var(--ok-text);
}

.source-pill.is-ext {
  background: var(--brand-indigo-soft);
  color: var(--ext-text);
}

.rewrite-tag {
  font-size: 10px;
  padding: 2px 6px;
  border-radius: 4px;
  background: var(--bg-subtle);
  color: var(--ink-muted);
}

.tts-speaking-tag {
  font-size: 11px;
  font-weight: 600;
  color: var(--brand-indigo);
}

.block-seq {
  font-size: 11px;
  color: var(--ink-muted);
}

.degraded-banner {
  margin-bottom: 10px;
  padding: 7px 10px;
  border-radius: 7px;
  background: var(--warn-bg);
  border: 1px solid var(--warn-border);
}

.degraded-banner-text {
  font-size: 12px;
  color: var(--warn-text);
  line-height: 1.45;
}

.block-body {
  display: block;
  color: var(--ink-primary);
  white-space: pre-wrap;
  word-break: break-word;
}

.quotes-box {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.quote-item {
  border-left: 3px solid var(--border-strong);
  background: var(--bg-canvas);
  border-radius: 0 6px 6px 0;
  padding: 8px 10px;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.quote-text {
  flex: 1;
  font-size: 13px;
  line-height: 1.6;
  color: var(--ink-secondary);
}

.quote-len {
  font-size: 11px;
  color: var(--ink-muted);
  flex-shrink: 0;
  padding-top: 2px;
}

.links-row {
  margin-top: 12px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.para-chip {
  padding: 5px 10px;
  border-radius: 999px;
  border: 1px solid var(--border-color);
  background: var(--bg-canvas);
  max-width: 100%;
}

.para-chip-text {
  font-size: 11px;
  line-height: 1.35;
  color: var(--ink-secondary);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  word-break: break-all;
}

.recall-chip {
  padding: 5px 10px;
  border-radius: 999px;
  border: 1px solid var(--brand-indigo-border);
  background: var(--brand-indigo-soft);
  max-width: 100%;
  text-align: left;
}

.recall-chip-text {
  font-size: 11px;
  line-height: 1.35;
  font-weight: 500;
  color: var(--brand-indigo);
}

/* ==================== 章节翻页底栏 ==================== */
.chapter-footer {
  margin-top: 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 12px;
  border-radius: 12px;
  background: var(--bg-surface);
  border: 1px solid var(--border-color);
}

.nav-btn {
  padding: 8px 16px;
  border-radius: 8px;
  border: 1px solid var(--border-color);
  background: var(--bg-canvas);
}

.nav-btn[disabled] {
  opacity: 0.4;
}

.nav-btn-text {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-primary);
}

.nav-indicator {
  font-size: 12px;
  color: var(--ink-muted);
}

.bottom-spacer {
  height: calc(128px + env(safe-area-inset-bottom));
}

/* ==================== 听书条挂载区 ==================== */
.tts-bar-host {
  position: fixed;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: 20;
}

/* ==================== 原文底 sheet 抽屉 ==================== */
.sheet-mask {
  position: fixed;
  inset: 0;
  z-index: 50;
  background: var(--mask-bg);
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
}

.sheet-panel {
  height: 76vh;
  background: var(--bg-surface);
  border-top-left-radius: 16px;
  border-top-right-radius: 16px;
  border-top: 1px solid var(--border-color);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  padding-bottom: env(safe-area-inset-bottom);
}

.sheet-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border-color);
  flex-shrink: 0;
}

.sheet-head-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.sheet-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--ink-primary);
}

.sheet-sub {
  font-size: 11px;
  color: var(--ink-muted);
}

.sheet-close-btn {
  padding: 6px 12px;
  border-radius: 7px;
  background: var(--bg-subtle);
}

.sheet-close-text {
  font-size: 12px;
  font-weight: 500;
  color: var(--ink-secondary);
}

.sheet-scroll {
  flex: 1;
  height: 0;
  min-height: 0;
}

.sheet-state {
  padding: 36px 18px;
  display: flex;
  justify-content: center;
}

.para-list {
  padding: 8px 16px 24px;
}

.orig-para {
  padding: 12px 0;
  border-bottom: 1px solid var(--border-color);
}

.orig-para-meta {
  display: block;
  font-size: 11px;
  color: var(--ink-muted);
  margin-bottom: 6px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

.orig-para-text {
  display: block;
  color: var(--ink-primary);
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
