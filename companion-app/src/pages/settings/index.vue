<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { onHide, onShow, onUnload } from '@dcloudio/uni-app'
import { listBooksWithTiming } from '@/api/books'
import { useSettingsStore, type ReaderTheme } from '@/stores/settings'
import { validateApiBaseUrl } from '@/utils/config'
import { offlineCache } from '@/utils/offlineCache'
import { formatUtcToLocal } from '@/utils/time'
import { createTtsEngine, type ITtsEngine } from '@/utils/tts'

interface ProbeState {
  status: 'idle' | 'testing' | 'ok' | 'error'
  elapsedMs: number
  bookCount: number
  message: string
}

let isH5Env = false
// #ifdef H5
isH5Env = true
// #endif

const API_PRESETS: Array<{ label: string; value: string }> = [
  // #ifdef H5
  { label: 'H5 同源代理（留空）', value: '' },
  // #endif
  { label: 'USB adb reverse', value: 'http://127.0.0.1:8080' },
  { label: '局域网示例', value: 'http://192.168.1.100:8080' },
]

const THEME_OPTIONS: Array<{ label: string; value: ReaderTheme }> = [
  { label: '纸感', value: 'paper' },
  { label: '暖棕', value: 'sepia' },
  { label: '夜间', value: 'night' },
]

const TTS_RATES: number[] = [0.8, 1.0, 1.25, 1.5]
const TTS_SAMPLE_TEXT = '欢迎使用分层伴读系统，当前端侧语音朗读通道已就绪。'

const settings = useSettingsStore()
const draftUrl = ref(settings.apiBaseUrl)
const urlError = ref('')
const urlWarning = ref('')
const stats = ref(offlineCache.getStats())
const probe = ref<ProbeState>({
  status: 'idle',
  elapsedMs: 0,
  bookCount: 0,
  message: '',
})
let probeSeq = 0
let unloaded = false

const ttsPlaying = ref(false)
const ttsMessage = ref('')
let ttsEngine: ITtsEngine | null = null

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

const formattedCacheTime = computed(() =>
  stats.value.updatedAt > 0 ? formatUtcToLocal(stats.value.updatedAt) : '尚无快照',
)

const probeSlaOk = computed(() => probe.value.elapsedMs <= 200)

function refreshStats(): void {
  stats.value = offlineCache.getStats()
}

function applyPreset(value: string): void {
  draftUrl.value = value
  const check = validateApiBaseUrl(value, isH5Env)
  urlError.value = check.ok ? '' : (check.error ?? '地址不合法')
  urlWarning.value = check.ok ? (check.warning ?? '') : ''
}

function handleSaveUrl(): void {
  const check = validateApiBaseUrl(draftUrl.value, isH5Env)
  if (!check.ok) {
    urlError.value = check.error ?? '服务地址格式不合法'
    urlWarning.value = ''
    uni.showToast({ title: urlError.value, icon: 'none' })
    return
  }
  urlError.value = ''
  urlWarning.value = check.warning ?? ''
  const saved = settings.setApiBaseUrl(check.normalized)
  draftUrl.value = saved
  refreshStats()
  uni.showToast({
    title: saved ? '已保存服务地址' : '已切换为 H5 同源代理',
    icon: 'none',
  })
}

async function handleProbeConnection(): Promise<void> {
  const check = validateApiBaseUrl(draftUrl.value, isH5Env)
  if (!check.ok) {
    urlError.value = check.error ?? '服务地址格式不合法'
    urlWarning.value = ''
    probe.value = {
      status: 'error',
      elapsedMs: 0,
      bookCount: 0,
      message: urlError.value,
    }
    return
  }
  urlError.value = ''
  urlWarning.value = check.warning ?? ''
  const seq = ++probeSeq
  probe.value = {
    status: 'testing',
    elapsedMs: 0,
    bookCount: 0,
    message: '',
  }
  try {
    const res = await listBooksWithTiming(check.normalized)
    if (unloaded || seq !== probeSeq) {
      return
    }
    probe.value = {
      status: 'ok',
      elapsedMs: res.elapsedMs,
      bookCount: res.data.length,
      message: '',
    }
  } catch (err) {
    if (unloaded || seq !== probeSeq) {
      return
    }
    probe.value = {
      status: 'error',
      elapsedMs: 0,
      bookCount: 0,
      message: err instanceof Error ? err.message : '连接探测失败',
    }
  }
}

function handleOfflineChange(evt: Event): void {
  const detail = (evt as unknown as { detail?: { value?: boolean } }).detail
  settings.setOfflineOnly(Boolean(detail?.value))
}

function handleThemeSelect(theme: ReaderTheme): void {
  settings.setReaderTheme(theme)
}

function stepFontSize(delta: number): void {
  settings.setFontSizePx(settings.fontSizePx + delta)
}

function handleRateSelect(rate: number): void {
  settings.setTtsRate(rate)
}

function handleClearCache(): void {
  uni.showModal({
    title: '清空离线快照',
    content: '确认清除本地已缓存的书架、目录、章节解读、概念表与引文快照吗？',
    confirmText: '确认清空',
    cancelText: '取消',
    success: (res) => {
      if (!res.confirm) {
        return
      }
      offlineCache.clearAll()
      refreshStats()
      uni.showToast({ title: '已清空离线快照', icon: 'none' })
    },
  })
}

function disposeTts(): void {
  if (ttsEngine) {
    ttsEngine.dispose()
    ttsEngine = null
  }
  ttsPlaying.value = false
}

function handleTtsPlay(): void {
  ttsMessage.value = ''
  if (!ttsEngine) {
    ttsEngine = createTtsEngine()
  }
  if (!ttsEngine.supported) {
    ttsMessage.value = '当前环境不支持端侧原生语音朗读'
    return
  }
  ttsPlaying.value = true
  ttsEngine.speakSegments(
    [
      {
        blockId: 'settings_tts_test',
        blockType: 'BOOK_CONTENT',
        text: TTS_SAMPLE_TEXT,
        isExternal: false,
      },
    ],
    settings.ttsRate,
    {
      onEnd: () => {
        ttsPlaying.value = false
      },
      onError: (reason) => {
        ttsPlaying.value = false
        ttsMessage.value = reason
      },
    },
  )
}

function handleTtsStop(): void {
  if (ttsEngine) {
    ttsEngine.stop()
  }
  ttsPlaying.value = false
}

onShow(() => {
  unloaded = false
  syncNavBarColor(settings.readerTheme)
  draftUrl.value = settings.apiBaseUrl
  const check = validateApiBaseUrl(draftUrl.value, isH5Env)
  urlError.value = check.ok ? '' : (check.error ?? '')
  urlWarning.value = check.ok ? (check.warning ?? '') : ''
  refreshStats()
})

onHide(() => {
  disposeTts()
})

onUnload(() => {
  unloaded = true
  probeSeq += 1
  disposeTts()
})
</script>

<template>
  <view class="page-wrap" :class="themeClass">
    <view class="section-card">
      <text class="section-title">后端服务地址</text>
      <text class="section-desc">
        留空时走 H5 同源代理；真机或独立 App 请填写可达的服务地址（支持自动剥离末尾 /api/v1）。
      </text>

      <input
        v-model="draftUrl"
        class="url-input"
        placeholder="留空走代理，或填写 http://127.0.0.1:8080"
        confirm-type="done"
      />

      <view class="preset-row">
        <view
          v-for="preset in API_PRESETS"
          :key="preset.label"
          role="button"
          class="preset-chip"
          :class="{ 'is-active': draftUrl === preset.value }"
          :aria-disabled="false"
          @tap="applyPreset(preset.value)"
        >
          <text>{{ preset.label }}</text>
        </view>
      </view>

      <text v-if="urlError" class="tts-error">{{ urlError }}</text>
      <text v-else-if="urlWarning" class="hint-line">{{ urlWarning }}</text>

      <view class="btn-row">
        <button class="btn-primary" @tap="handleSaveUrl">保存地址</button>
        <button
          class="btn-secondary"
          :disabled="probe.status === 'testing'"
          @tap="handleProbeConnection"
        >
          {{ probe.status === 'testing' ? '探测中…' : '测试连通性与延迟' }}
        </button>
      </view>

      <text v-if="settings.offlineOnly" class="hint-line">
        提示：当前已开启离线演示模式，连通性检测仅用于探测服务是否可达。
      </text>

      <view v-if="probe.status === 'ok'" class="probe-box is-ok">
        <view class="probe-head">
          <text class="probe-metric">{{ probe.elapsedMs }} ms · {{ probe.bookCount }} 本书</text>
          <text class="sla-badge" :class="probeSlaOk ? 'is-ok' : 'is-warn'">
            {{ probeSlaOk ? '≤ 200 ms 达标' : '超过 200 ms' }}
          </text>
        </view>
      </view>
      <view v-else-if="probe.status === 'error'" class="probe-box is-error">
        <text>{{ probe.message }}</text>
      </view>
    </view>

    <view class="section-card">
      <view class="switch-row">
        <view class="switch-text">
          <text class="section-title is-inline">离线演示模式</text>
          <text class="section-desc is-compact">开启后仅读取本地快照，不主动发起网络请求。</text>
        </view>
        <switch
          :checked="settings.offlineOnly"
          color="#2f4f8f"
          @change="handleOfflineChange"
        />
      </view>
    </view>

    <view class="section-card">
      <text class="section-title">阅读与朗读偏好</text>

      <view class="pref-row">
        <text class="pref-label">阅读主题</text>
        <view class="pill-group">
          <view
            v-for="opt in THEME_OPTIONS"
            :key="opt.value"
            role="button"
            class="pill-item"
            :class="{ 'is-active': settings.readerTheme === opt.value }"
            :aria-disabled="false"
            @tap="handleThemeSelect(opt.value)"
          >
            <text>{{ opt.label }}</text>
          </view>
        </view>
      </view>

      <view class="pref-row">
        <text class="pref-label">正文字号</text>
        <view class="stepper">
          <button
            class="stepper-btn"
            :disabled="settings.fontSizePx <= 14"
            @tap="stepFontSize(-1)"
          >
            −
          </button>
          <text class="stepper-val">{{ settings.fontSizePx }}px</text>
          <button
            class="stepper-btn"
            :disabled="settings.fontSizePx >= 22"
            @tap="stepFontSize(1)"
          >
            +
          </button>
        </view>
      </view>

      <view class="pref-row is-last">
        <text class="pref-label">朗读语速</text>
        <view class="pill-group">
          <view
            v-for="rate in TTS_RATES"
            :key="rate"
            role="button"
            class="pill-item"
            :class="{ 'is-active': settings.ttsRate === rate }"
            :aria-disabled="false"
            @tap="handleRateSelect(rate)"
          >
            <text>{{ rate }}x</text>
          </view>
        </view>
      </view>
    </view>

    <view class="section-card">
      <text class="section-title">端侧语音朗读检测</text>
      <text class="section-desc">使用当前语速（{{ settings.ttsRate }}x）试听一句，验证本机 TTS 引擎状态。</text>
      <view class="btn-row">
        <button class="btn-primary" :disabled="ttsPlaying" @tap="handleTtsPlay">
          {{ ttsPlaying ? '正在播放…' : '试听一句' }}
        </button>
        <button class="btn-secondary" :disabled="!ttsPlaying" @tap="handleTtsStop">停止</button>
      </view>
      <text v-if="ttsMessage" class="tts-error">{{ ttsMessage }}</text>
    </view>

    <view class="section-card">
      <text class="section-title">离线快照存储</text>
      <view class="stats-grid">
        <view class="stat-item">
          <text class="stat-label">缓存条目</text>
          <text class="stat-value">{{ stats.entryCount }}</text>
        </view>
        <view class="stat-item">
          <text class="stat-label">最近更新</text>
          <text class="stat-value is-time">{{ formattedCacheTime }}</text>
        </view>
      </view>
      <button class="btn-danger" @tap="handleClearCache">清空离线快照</button>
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
  --ok-bg: #ecfdf5;
  --ok-text: #1f6f54;
  --warn-bg: #fffbeb;
  --warn-text: #9a6311;
  --danger-bg: #fef2f2;
  --danger-text: #b42318;
  --input-bg: #ffffff;

  min-height: 100vh;
  padding: 14px 16px 32px;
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
  --input-bg: #fdfaf3;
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
  --input-bg: #161a21;
}

.section-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px;
  margin-bottom: 12px;
}

.section-title {
  display: block;
  font-size: 15px;
  font-weight: 600;
  color: var(--ink);
  margin-bottom: 6px;
}

.section-title.is-inline {
  margin-bottom: 4px;
}

.section-desc {
  display: block;
  font-size: 12px;
  line-height: 1.5;
  color: var(--ink-muted);
  margin-bottom: 12px;
}

.section-desc.is-compact {
  margin-bottom: 0;
}

.url-input {
  height: 40px;
  padding: 0 12px;
  border: 1px solid var(--border);
  border-radius: 6px;
  font-size: 14px;
  background: var(--input-bg);
  color: var(--ink);
  margin-bottom: 10px;
}

.preset-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}

.preset-chip {
  font-size: 12px;
  line-height: 1.2;
  padding: 5px 10px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--tint);
  color: var(--ink-secondary);
}

.preset-chip.is-active {
  border-color: var(--brand);
  color: var(--brand);
  font-weight: 500;
}

.btn-row {
  display: flex;
  gap: 10px;
}

.btn-primary,
.btn-secondary,
.btn-danger,
.stepper-btn {
  margin: 0;
  font-size: 13px;
  line-height: 1.2;
  padding: 10px 14px;
  border-radius: 6px;
}

.btn-primary::after,
.btn-secondary::after,
.btn-danger::after,
.stepper-btn::after {
  border: none;
}

.btn-primary {
  flex: 1;
  background: var(--brand);
  color: #ffffff;
}

.btn-secondary {
  flex: 1;
  background: var(--tint);
  color: var(--ink);
  border: 1px solid var(--border);
}

.btn-danger {
  width: 100%;
  background: var(--danger-bg);
  color: var(--danger-text);
  border: 1px solid var(--border);
}

.hint-line {
  display: block;
  margin-top: 10px;
  font-size: 12px;
  color: var(--warn-text);
}

.probe-box {
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: 6px;
  font-size: 12px;
  line-height: 1.45;
  border: 1px solid var(--border);
}

.probe-box.is-ok {
  background: var(--ok-bg);
  color: var(--ok-text);
}

.probe-box.is-error {
  background: var(--danger-bg);
  color: var(--danger-text);
}

.probe-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.probe-metric {
  font-weight: 600;
}

.sla-badge {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
}

.sla-badge.is-ok {
  background: var(--surface);
  color: var(--ok-text);
}

.sla-badge.is-warn {
  background: var(--warn-bg);
  color: var(--warn-text);
}

.switch-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.switch-text {
  flex: 1;
  min-width: 0;
}

.pref-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 0;
  border-bottom: 1px solid var(--border);
}

.pref-row.is-last {
  padding-bottom: 0;
  border-bottom: none;
}

.pref-label {
  flex-shrink: 0;
  font-size: 13px;
  color: var(--ink-secondary);
}

.pill-group {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 6px;
}

.pill-item {
  font-size: 12px;
  line-height: 1.2;
  padding: 5px 10px;
  border-radius: 6px;
  border: 1px solid var(--border);
  background: var(--tint);
  color: var(--ink-secondary);
}

.pill-item.is-active {
  background: var(--brand);
  border-color: var(--brand);
  color: #ffffff;
}

.stepper {
  display: flex;
  align-items: center;
  gap: 10px;
}

.stepper-btn {
  padding: 6px 12px;
  background: var(--tint);
  color: var(--ink);
  border: 1px solid var(--border);
}

.stepper-val {
  min-width: 44px;
  text-align: center;
  font-size: 13px;
  font-weight: 500;
  color: var(--ink);
}

.tts-error {
  display: block;
  margin-top: 10px;
  font-size: 12px;
  color: var(--danger-text);
}

.stats-grid {
  display: flex;
  gap: 12px;
  margin-bottom: 12px;
}

.stat-item {
  flex: 1;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--tint);
  border: 1px solid var(--border);
}

.stat-label {
  display: block;
  font-size: 11px;
  color: var(--ink-muted);
}

.stat-value {
  display: block;
  margin-top: 4px;
  font-size: 18px;
  font-weight: 600;
  color: var(--ink);
}

.stat-value.is-time {
  font-size: 12px;
  line-height: 1.4;
}
</style>
