import { defineStore } from 'pinia'
import { ref } from 'vue'
import { loadApiBaseUrl, saveApiBaseUrl, validateApiBaseUrl } from '@/utils/config'

export type ReaderTheme = 'paper' | 'sepia' | 'night'

export const PREFS_STORAGE_KEY = 'bishe_companion_prefs_v1'

interface StoredPrefs {
  readerTheme?: unknown
  fontSizePx?: unknown
  ttsRate?: unknown
  ttsIncludeExternal?: unknown
  offlineOnly?: unknown
}

function isValidTheme(value: unknown): value is ReaderTheme {
  return value === 'paper' || value === 'sepia' || value === 'night'
}

export function clampFontSizePx(px: number): number {
  if (!Number.isFinite(px)) {
    return 16
  }
  return Math.min(22, Math.max(14, Math.round(px)))
}

export function clampTtsRate(rate: number): number {
  if (!Number.isFinite(rate)) {
    return 1.0
  }
  return Math.min(1.5, Math.max(0.8, Number(rate.toFixed(2))))
}

function loadPrefs(): {
  readerTheme: ReaderTheme
  fontSizePx: number
  ttsRate: number
  ttsIncludeExternal: boolean
  offlineOnly: boolean
} {
  const defaults = {
    readerTheme: 'paper' as ReaderTheme,
    fontSizePx: 16,
    ttsRate: 1.0,
    ttsIncludeExternal: true,
    offlineOnly: false,
  }
  if (typeof uni === 'undefined') {
    return defaults
  }
  try {
    const raw = uni.getStorageSync(PREFS_STORAGE_KEY) as StoredPrefs | '' | null
    if (!raw || typeof raw !== 'object') {
      return defaults
    }
    return {
      readerTheme: isValidTheme(raw.readerTheme) ? raw.readerTheme : defaults.readerTheme,
      fontSizePx:
        typeof raw.fontSizePx === 'number' ? clampFontSizePx(raw.fontSizePx) : defaults.fontSizePx,
      ttsRate: typeof raw.ttsRate === 'number' ? clampTtsRate(raw.ttsRate) : defaults.ttsRate,
      ttsIncludeExternal:
        typeof raw.ttsIncludeExternal === 'boolean'
          ? raw.ttsIncludeExternal
          : defaults.ttsIncludeExternal,
      offlineOnly: typeof raw.offlineOnly === 'boolean' ? raw.offlineOnly : defaults.offlineOnly,
    }
  } catch {
    return defaults
  }
}

export const useSettingsStore = defineStore('settings', () => {
  const initial = loadPrefs()
  const apiBaseUrl = ref<string>(loadApiBaseUrl())
  const readerTheme = ref<ReaderTheme>(initial.readerTheme)
  const fontSizePx = ref<number>(initial.fontSizePx)
  const ttsRate = ref<number>(initial.ttsRate)
  const ttsIncludeExternal = ref<boolean>(initial.ttsIncludeExternal)
  const offlineOnly = ref<boolean>(initial.offlineOnly)

  function persistPrefs(): void {
    if (typeof uni === 'undefined') {
      return
    }
    try {
      uni.setStorageSync(PREFS_STORAGE_KEY, {
        readerTheme: readerTheme.value,
        fontSizePx: fontSizePx.value,
        ttsRate: ttsRate.value,
        ttsIncludeExternal: ttsIncludeExternal.value,
        offlineOnly: offlineOnly.value,
      })
    } catch {
      // 忽略存储配额或环境异常
    }
  }

  function setApiBaseUrl(raw: string): string {
    const check = validateApiBaseUrl(raw, true)
    if (!check.ok) {
      return apiBaseUrl.value
    }
    const saved = saveApiBaseUrl(check.normalized)
    apiBaseUrl.value = saved
    return saved
  }

  function setReaderTheme(theme: ReaderTheme): void {
    if (!isValidTheme(theme)) {
      return
    }
    readerTheme.value = theme
    persistPrefs()
  }

  function setFontSizePx(px: number): void {
    fontSizePx.value = clampFontSizePx(px)
    persistPrefs()
  }

  function setTtsRate(rate: number): void {
    ttsRate.value = clampTtsRate(rate)
    persistPrefs()
  }

  function setTtsIncludeExternal(val: boolean): void {
    ttsIncludeExternal.value = Boolean(val)
    persistPrefs()
  }

  function setOfflineOnly(val: boolean): void {
    offlineOnly.value = Boolean(val)
    persistPrefs()
  }

  return {
    apiBaseUrl,
    readerTheme,
    fontSizePx,
    ttsRate,
    ttsIncludeExternal,
    offlineOnly,
    setApiBaseUrl,
    setReaderTheme,
    setFontSizePx,
    setTtsRate,
    setTtsIncludeExternal,
    setOfflineOnly,
  }
})
