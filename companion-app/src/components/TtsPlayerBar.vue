<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { type ReaderTheme, useSettingsStore } from '@/stores/settings'
import type { InterpretationBlockDto } from '@/types/api'
import { buildSpeechSegments, createTtsEngine, type ITtsEngine } from '@/utils/tts'

interface Props {
  blocks: InterpretationBlockDto[]
  theme?: ReaderTheme
}

const props = defineProps<Props>()

const emit = defineEmits<{
  (e: 'active-block-change', blockId: string | null): void
}>()

const RATE_STEPS = [0.8, 1.0, 1.25, 1.5] as const

const settings = useSettingsStore()

const isPlaying = ref(false)
const currentIndex = ref(0)
const errorText = ref('')
let ttsEngine: ITtsEngine | null = null

const themeClass = computed(() => `theme-${props.theme ?? settings.readerTheme}`)

const segments = computed(() =>
  buildSpeechSegments(props.blocks, { includeExternal: settings.ttsIncludeExternal }),
)

const totalSegments = computed(() => segments.value.length)

const activeSegment = computed(() => {
  if (!segments.value.length) {
    return null
  }
  const idx = Math.min(Math.max(0, currentIndex.value), segments.value.length - 1)
  return segments.value[idx]
})

const rateLabel = computed(() => {
  const rate = settings.ttsRate
  return Number.isInteger(rate) ? `${rate}.0x` : `${rate}x`
})

const indicatorLabel = computed(() => {
  if (!totalSegments.value) {
    return '暂无可朗读内容'
  }
  const displayIdx = Math.min(currentIndex.value + 1, totalSegments.value)
  return `第 ${displayIdx}/${totalSegments.value} 段`
})

function ensureEngine(): ITtsEngine {
  if (!ttsEngine) {
    ttsEngine = createTtsEngine()
  }
  return ttsEngine
}

function stop(): void {
  ttsEngine?.stop()
  isPlaying.value = false
  emit('active-block-change', null)
}

function stopAndDispose(): void {
  if (ttsEngine) {
    ttsEngine.dispose()
    ttsEngine = null
  }
  isPlaying.value = false
  emit('active-block-change', null)
}

function startFrom(index: number): void {
  const list = segments.value
  if (!list.length) {
    errorText.value = '当前筛选下无可朗读段落'
    stop()
    return
  }
  const safeStart = Math.min(Math.max(0, index), list.length - 1)
  const slice = list.slice(safeStart)
  errorText.value = ''
  currentIndex.value = safeStart
  isPlaying.value = true

  const engine = ensureEngine()
  engine.speakSegments(slice, settings.ttsRate, {
    onSegmentChange: (offset, seg) => {
      currentIndex.value = safeStart + offset
      emit('active-block-change', seg.blockId)
    },
    onEnd: () => {
      isPlaying.value = false
      currentIndex.value = 0
      emit('active-block-change', null)
    },
    onError: (reason) => {
      isPlaying.value = false
      errorText.value = reason
      emit('active-block-change', null)
    },
  })
}

function togglePlay(): void {
  if (isPlaying.value) {
    stop()
  } else {
    startFrom(currentIndex.value)
  }
}

function playPrev(): void {
  if (!totalSegments.value) {
    return
  }
  const nextIdx = Math.max(0, currentIndex.value - 1)
  currentIndex.value = nextIdx
  if (isPlaying.value) {
    startFrom(nextIdx)
  }
}

function playNext(): void {
  if (!totalSegments.value) {
    return
  }
  const nextIdx = Math.min(totalSegments.value - 1, currentIndex.value + 1)
  currentIndex.value = nextIdx
  if (isPlaying.value) {
    startFrom(nextIdx)
  }
}

function cycleRate(): void {
  const cur = settings.ttsRate
  const idx = RATE_STEPS.findIndex((step) => Math.abs(step - cur) < 0.05)
  const next = RATE_STEPS[(idx + 1) % RATE_STEPS.length]
  settings.setTtsRate(next)
  if (isPlaying.value) {
    startFrom(currentIndex.value)
  }
}

function toggleIncludeExternal(): void {
  const wasPlaying = isPlaying.value
  if (wasPlaying) {
    stop()
  }
  settings.setTtsIncludeExternal(!settings.ttsIncludeExternal)
  currentIndex.value = 0
  errorText.value = ''
}

watch(
  () => props.blocks,
  () => {
    stop()
    currentIndex.value = 0
    errorText.value = ''
  },
)

onBeforeUnmount(() => {
  stopAndDispose()
})

defineExpose({
  stopAndDispose,
  stop,
})
</script>

<template>
  <view class="tts-bar" :class="themeClass">
    <view v-if="errorText" class="tts-error">
      <text class="tts-error-text">{{ errorText }}</text>
    </view>

    <view class="tts-top-row">
      <view class="status-group">
        <text class="status-label">{{ isPlaying ? '正在朗读' : '听书就绪' }}</text>
        <text class="segment-label">{{ indicatorLabel }}</text>
        <view v-if="activeSegment && activeSegment.isExternal" class="ext-badge">
          <text class="ext-badge-text">书外拓展</text>
        </view>
      </view>

      <view class="option-group">
        <view role="button" class="chip-btn" :aria-disabled="false" @tap="toggleIncludeExternal">
          <text class="chip-text">
            {{ settings.ttsIncludeExternal ? '全部含拓展' : '仅读原书' }}
          </text>
        </view>
        <view role="button" class="chip-btn" :aria-disabled="false" @tap="cycleRate">
          <text class="chip-text">{{ rateLabel }}</text>
        </view>
      </view>
    </view>

    <view class="tts-controls">
      <view
        role="button"
        class="ctrl-btn"
        :class="{ disabled: !totalSegments || currentIndex <= 0 }"
        :aria-disabled="!totalSegments || currentIndex <= 0"
        @tap="playPrev"
      >
        <text class="ctrl-text">上一段</text>
      </view>

      <view
        role="button"
        class="ctrl-btn primary-btn"
        :class="{ disabled: !totalSegments && !isPlaying }"
        :aria-disabled="!totalSegments && !isPlaying"
        @tap="togglePlay"
      >
        <text class="primary-text">{{ isPlaying ? '停止朗读' : '开始朗读' }}</text>
      </view>

      <view
        role="button"
        class="ctrl-btn"
        :class="{ disabled: !totalSegments || currentIndex >= totalSegments - 1 }"
        :aria-disabled="!totalSegments || currentIndex >= totalSegments - 1"
        @tap="playNext"
      >
        <text class="ctrl-text">下一段</text>
      </view>
    </view>
  </view>
</template>

<style lang="scss" scoped>
.tts-bar {
  --bg: #faf8f4;
  --surface: #ffffff;
  --border: #e7e2d8;
  --ink: #1f2937;
  --ink-sub: #4b5563;
  --ink-muted: #6b7280;
  --accent: #2f4f8f;
  --ext-bg: #eef2f9;
  --ext-text: #2f4f8f;
  --err-bg: #fef2f2;
  --err-text: #b42318;

  position: sticky;
  bottom: 0;
  left: 0;
  right: 0;
  background: var(--surface);
  border-top: 1px solid var(--border);
  padding: 16rpx 24rpx calc(18rpx + env(safe-area-inset-bottom));
  display: flex;
  flex-direction: column;
  gap: 14rpx;
  z-index: 40;
}

.tts-bar.theme-sepia {
  --bg: #f4ece0;
  --surface: #fbf6ec;
  --border: #dfd3be;
  --ink: #3c2f23;
  --ink-sub: #5c4b3a;
  --ink-muted: #7a6855;
  --accent: #6c4a2b;
  --ext-bg: #efe3d0;
  --ext-text: #6c4a2b;
}

.tts-bar.theme-night {
  --bg: #16181d;
  --surface: #1f232b;
  --border: #2f3542;
  --ink: #e5e7eb;
  --ink-sub: #cbd5e1;
  --ink-muted: #94a3b8;
  --accent: #7da2e8;
  --ext-bg: #252f42;
  --ext-text: #9dbbf0;
  --err-bg: #381d1d;
  --err-text: #f49b94;
}

.tts-error {
  padding: 10rpx 14rpx;
  border-radius: 10rpx;
  background: var(--err-bg);
}

.tts-error-text {
  font-size: 22rpx;
  color: var(--err-text);
}

.tts-top-row {
  display: flex;
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  gap: 12rpx;
}

.status-group {
  display: flex;
  flex-direction: row;
  align-items: center;
  gap: 10rpx;
  min-width: 0;
  flex-wrap: wrap;
}

.status-label {
  font-size: 24rpx;
  font-weight: 600;
  color: var(--ink);
}

.segment-label {
  font-size: 22rpx;
  color: var(--ink-muted);
}

.ext-badge {
  padding: 2rpx 10rpx;
  border-radius: 999rpx;
  background: var(--ext-bg);
}

.ext-badge-text {
  font-size: 20rpx;
  font-weight: 500;
  color: var(--ext-text);
}

.option-group {
  display: flex;
  flex-direction: row;
  align-items: center;
  gap: 10rpx;
  flex-shrink: 0;
}

.chip-btn {
  padding: 6rpx 14rpx;
  border-radius: 999rpx;
  border: 1px solid var(--border);
  background: var(--bg);
}

.chip-text {
  font-size: 22rpx;
  color: var(--ink-sub);
}

.tts-controls {
  display: flex;
  flex-direction: row;
  align-items: center;
  gap: 12rpx;
}

.ctrl-btn {
  flex: 1;
  text-align: center;
  padding: 14rpx 0;
  border-radius: 10rpx;
  border: 1px solid var(--border);
  background: var(--bg);
}

.ctrl-btn.disabled {
  opacity: 0.45;
}

.ctrl-text {
  font-size: 25rpx;
  color: var(--ink-sub);
}

.primary-btn {
  flex: 1.4;
  background: var(--accent);
  border-color: var(--accent);
}

.primary-text {
  font-size: 26rpx;
  font-weight: 600;
  color: #ffffff;
}
</style>
