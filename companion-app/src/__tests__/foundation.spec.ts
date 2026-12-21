import { createPinia, setActivePinia } from 'pinia'
import { afterEach, describe, expect, it, type Mock, vi } from 'vitest'
import { PREFS_STORAGE_KEY, useSettingsStore } from '@/stores/settings'
import type { ChapterReadingDto, InterpretationBlockDto, ParagraphPreviewDto } from '@/types/api'
import { buildApiUrl, normalizeApiBaseUrl, validateApiBaseUrl } from '@/utils/config'
import { sanitizePreviewForCache, sanitizeReadingForCache, truncateQuote100 } from '@/utils/copyright'
import { ApiError, getFriendlyErrorMessage } from '@/utils/errors'
import { offlineCache } from '@/utils/offlineCache'
import { formatUtcToLocal, parseUtcDate } from '@/utils/time'
import {
  AndroidNativeTtsEngine,
  buildSpeechSegments,
  EXTERNAL_CUE_PREFIX,
  MAX_ANDROID_POLL_MS,
  MAX_WEB_SPEECH_CHUNK_CHARS,
  type SpeechSegment,
  splitSpeechText,
  WebSpeechTtsEngine,
} from '@/utils/tts'
import { isSafeHttpsUrl } from '@/utils/url'

function installMockUniStorage(): Map<string, unknown> {
  const store = new Map<string, unknown>()
  const mockUni = {
    getStorageSync: (key: string) => (store.has(key) ? store.get(key) : ''),
    setStorageSync: (key: string, val: unknown) => {
      store.set(key, val)
    },
    removeStorageSync: (key: string) => {
      store.delete(key)
    },
  }
  Object.defineProperty(globalThis, 'uni', {
    value: mockUni,
    configurable: true,
    writable: true,
  })
  return store
}

function clearMockGlobals(): void {
  vi.useRealTimers()
  Reflect.deleteProperty(globalThis, 'uni')
  Reflect.deleteProperty(globalThis, 'plus')
  Reflect.deleteProperty(globalThis, 'window')
  Reflect.deleteProperty(globalThis, 'SpeechSynthesisUtterance')
}

afterEach(() => {
  clearMockGlobals()
})

describe('companion-app foundation utilities', () => {
  it('normalizes API base URLs and builds /api/v1 endpoints cleanly', () => {
    expect(normalizeApiBaseUrl(' http://192.168.1.10:8080/api/v1/ ')).toBe(
      'http://192.168.1.10:8080',
    )
    expect(normalizeApiBaseUrl('http://127.0.0.1:8080///')).toBe('http://127.0.0.1:8080')
    expect(buildApiUrl('/books', '')).toBe('/api/v1/books')
    expect(buildApiUrl('/books/e2e_wn/concepts', 'http://127.0.0.1:8080')).toBe(
      'http://127.0.0.1:8080/api/v1/books/e2e_wn/concepts',
    )
  })

  it('parses UTC timestamps without timezone suffix into Asia/Shanghai time', () => {
    expect(parseUtcDate('2026-12-20T01:30:00')?.toISOString()).toBe('2026-12-20T01:30:00.000Z')
    expect(formatUtcToLocal('2026-12-20T01:30:00')).toBe('2026-12-20 09:30:00')
    expect(formatUtcToLocal(undefined)).toBe('—')
  })

  it('strips fullText and enforces <=100 chars when sanitizing restricted previews for cache', () => {
    const longText = '受限图书长段引用测试文字。'.repeat(20)
    const restricted: ParagraphPreviewDto = {
      bookId: 'buf_book',
      chapterNo: 1,
      sectionNo: 1,
      paraId: 'c1_s1_p1',
      copyrightPolicy: 'RESTRICTED_SANDBOX',
      restricted: true,
      shortQuote: longText,
      fullText: 'SHOULD_NEVER_BE_CACHED',
      charLen: 500,
    }
    const sanitized = sanitizePreviewForCache(restricted)
    expect(sanitized.fullText).toBeNull()
    expect(sanitized.restricted).toBe(true)
    expect(sanitized.shortQuote.length).toBeLessThanOrEqual(100)
    expect(sanitized.shortQuote.endsWith('…')).toBe(true)

    const pub: ParagraphPreviewDto = {
      ...restricted,
      copyrightPolicy: 'PUBLIC_DOMAIN',
      restricted: false,
      shortQuote: truncateQuote100('Short quote'),
      fullText: 'Public domain full paragraph.',
    }
    expect(sanitizePreviewForCache(pub).fullText).toBe('Public domain full paragraph.')

    const emojiTrunc = truncateQuote100('📘'.repeat(120), 10)
    expect(Array.from(emojiTrunc).length).toBe(10)
    expect(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(emojiTrunc)).toBe(false)
  })

  it('sanitizes chapter readings for offline cache by enforcing restricted flag and <=100 code points', () => {
    const reading: ChapterReadingDto = {
      bookId: 'buf_book',
      bookTitle: '受限测试书',
      copyrightPolicy: 'RESTRICTED_SANDBOX',
      restricted: false,
      taskId: 't1',
      chapterNo: 1,
      chapterTitle: '第一章',
      sectionCount: 1,
      paraCount: 2,
      charCount: 500,
      prevChapterNo: null,
      nextChapterNo: null,
      degradedBlockCount: 0,
      status: 'COMPLETED',
      faithfulnessScore: 0.9,
      completenessScore: 0.9,
      concisenessRatio: 0.3,
      rewriteRounds: 0,
      blocks: [
        {
          blockId: 'b1',
          seqNo: 1,
          blockType: 'BOOK_CONTENT',
          content: '解读内容',
          citedParaIds: ['c1_s1_p1'],
          shortQuotes: ['长'.repeat(150), '😀'.repeat(120)],
          recallLinks: [],
          degradedToQuote: false,
          rewriteRound: 0,
        },
      ],
      critiqueCards: [],
    }
    const sanitized = sanitizeReadingForCache(reading)
    expect(sanitized.restricted).toBe(true)
    expect(Array.from(sanitized.blocks[0].shortQuotes[0]).length).toBe(100)
    expect(Array.from(sanitized.blocks[0].shortQuotes[1]).length).toBe(100)
  })

  it('validates API base URLs with protocol, credentials, and cleartext LAN checks', () => {
    expect(validateApiBaseUrl('', true).ok).toBe(true)
    expect(validateApiBaseUrl('', false).ok).toBe(false)
    expect(validateApiBaseUrl('ftp://example.com', false).ok).toBe(false)
    expect(validateApiBaseUrl('https://user:pass@example.com', false).ok).toBe(false)
    expect(validateApiBaseUrl('http://127.0.0.1:8080/api/v1/', false)).toEqual({
      ok: true,
      normalized: 'http://127.0.0.1:8080',
    })
    expect(validateApiBaseUrl('http://192.168.1.10:8080', false).warning).toBeUndefined()
    expect(validateApiBaseUrl('http://public.example.com:8080', false).warning).toBeTruthy()
    expect(validateApiBaseUrl('https://public.example.com', false).warning).toBeUndefined()
  })

  it('filters and cues dual-source TTS speech segments properly', () => {
    const blocks: InterpretationBlockDto[] = [
      {
        blockId: 'b1',
        seqNo: 1,
        blockType: 'BOOK_CONTENT',
        content: '亚当斯密阐述了制针工厂中的分工。',
        citedParaIds: ['c1_s1_p1'],
        shortQuotes: [],
        recallLinks: [],
        degradedToQuote: false,
        rewriteRound: 0,
      },
      {
        blockId: 'b2',
        seqNo: 2,
        blockType: 'EXTERNAL_EXTENSION',
        content: '现代经济学进一步结合规模经济解释了专业化。',
        citedParaIds: [],
        shortQuotes: [],
        recallLinks: [],
        degradedToQuote: false,
        rewriteRound: 0,
      },
    ]

    const bookOnly = buildSpeechSegments(blocks, { includeExternal: false })
    expect(bookOnly).toHaveLength(1)
    expect(bookOnly[0].blockId).toBe('b1')
    expect(bookOnly[0].isExternal).toBe(false)

    const withExternal = buildSpeechSegments(blocks, { includeExternal: true })
    expect(withExternal).toHaveLength(2)
    expect(withExternal[1].isExternal).toBe(true)
    expect(withExternal[1].text.startsWith(EXTERNAL_CUE_PREFIX)).toBe(true)
  })

  it('splits long speech texts on sentence boundaries and falls back to hard chunks', () => {
    expect(splitSpeechText('短句测试。', 50)).toEqual(['短句测试。'])

    const s1 = '第一句话阐述劳动分工带来的效率提升。'
    const s2 = '第二句话讨论市场规模对专业化的边界约束。'
    const s3 = '第三句话补充货币交换与信用制度演化。'
    const bySentence = splitSpeechText(`${s1}${s2}${s3}`, 24)
    expect(bySentence.length).toBeGreaterThanOrEqual(3)
    expect(bySentence.every((chunk) => chunk.length <= 24)).toBe(true)
    expect(bySentence.join('')).toBe(`${s1}${s2}${s3}`)

    const noPunct = '字'.repeat(55)
    const hardChunks = splitSpeechText(noPunct, 20)
    expect(hardChunks.map((c) => c.length)).toEqual([20, 20, 15])

    const longExtBlocks: InterpretationBlockDto[] = [
      {
        blockId: 'ext_long',
        seqNo: 1,
        blockType: 'EXTERNAL_EXTENSION',
        content: `${s1}${s2}${s3}`,
        citedParaIds: [],
        shortQuotes: [],
        recallLinks: [],
        degradedToQuote: false,
        rewriteRound: 0,
      },
    ]
    const segs = buildSpeechSegments(longExtBlocks, { includeExternal: true }, 30)
    expect(segs.length).toBeGreaterThan(1)
    expect(segs[0].text.startsWith(EXTERNAL_CUE_PREFIX)).toBe(true)
    expect(segs.slice(1).every((seg) => !seg.text.startsWith(EXTERNAL_CUE_PREFIX))).toBe(true)
    expect(segs.every((seg) => seg.blockId === 'ext_long' && seg.isExternal)).toBe(true)
  })

  it('wraps typed ApiError messages cleanly', () => {
    const err = new ApiError(403, 'COPYRIGHT_SANDBOX_RESTRICTED', 'forbidden')
    expect(err.status).toBe(403)
    expect(getFriendlyErrorMessage(err.errorCode)).toContain('受限沙箱')
  })
})

describe('URL safety validation', () => {
  it('accepts only https:// URLs without credentials and trims surrounding whitespace', () => {
    expect(isSafeHttpsUrl('https://openalex.org/W12345')).toBe(true)
    expect(isSafeHttpsUrl('  https://en.wikipedia.org/wiki/Adam_Smith  ')).toBe(true)
    expect(isSafeHttpsUrl('HTTPS://doi.org/10.1000/xyz')).toBe(true)
    expect(isSafeHttpsUrl('https://')).toBe(false)
    expect(isSafeHttpsUrl('https://user:pass@example.com/a')).toBe(false)
    expect(isSafeHttpsUrl('https://user@example.com/a')).toBe(false)
    expect(isSafeHttpsUrl('https://exa mple.com')).toBe(false)
    expect(isSafeHttpsUrl('http://example.com')).toBe(false)
    expect(isSafeHttpsUrl('javascript:alert(1)')).toBe(false)
    expect(isSafeHttpsUrl('data:text/html,<script>alert(1)</script>')).toBe(false)
    expect(isSafeHttpsUrl('')).toBe(false)
    expect(isSafeHttpsUrl('   ')).toBe(false)
    expect(isSafeHttpsUrl(null)).toBe(false)
    expect(isSafeHttpsUrl(undefined)).toBe(false)
  })
})

describe('offlineCache lookup, namespacing, rollback, LRU and purge', () => {
  function makeReading(bookId: string, chapterNo: number, quote = '短引文'): ChapterReadingDto {
    return {
      bookId,
      bookTitle: `Title ${bookId}`,
      copyrightPolicy: 'PUBLIC_DOMAIN',
      restricted: false,
      taskId: 't1',
      chapterNo,
      chapterTitle: `Ch ${chapterNo}`,
      sectionCount: 1,
      paraCount: 1,
      charCount: 100,
      prevChapterNo: null,
      nextChapterNo: null,
      degradedBlockCount: 0,
      status: 'COMPLETED',
      faithfulnessScore: 0.9,
      completenessScore: 0.9,
      concisenessRatio: 0.3,
      rewriteRounds: 0,
      blocks: [
        {
          blockId: `b_${chapterNo}`,
          seqNo: 1,
          blockType: 'BOOK_CONTENT',
          content: '内容',
          citedParaIds: ['c1_s1_p1'],
          shortQuotes: [quote],
          recallLinks: [],
          degradedToQuote: false,
          rewriteRound: 0,
        },
      ],
      critiqueCards: [],
    }
  }

  function makePreview(bookId: string, paraId: string, fullText: string | null): ParagraphPreviewDto {
    return {
      bookId,
      chapterNo: 1,
      sectionNo: 1,
      paraId,
      copyrightPolicy: fullText === null ? 'RESTRICTED_SANDBOX' : 'PUBLIC_DOMAIN',
      restricted: fullText === null,
      shortQuote: '短引文',
      fullText,
      charLen: 100,
    }
  }

  it('lists sorted cached reading chapters and checks book cache presence inside active namespace', () => {
    const store = installMockUniStorage()
    const prefix = `bishe_offline_v1:${offlineCache.getNamespace()}:`
    store.set(`${prefix}index`, {
      keys: [
        `${prefix}reading:e2e_wn:5`,
        `${prefix}reading:e2e_wn:2`,
        `${prefix}reading:e2e_wn:10`,
        `${prefix}reading:e2e_wn:2`,
        `${prefix}reading:e2e_wn_extra:1`,
        `${prefix}chapters:buf_book`,
        `${prefix}concepts:conc_book`,
        `${prefix}preview:prev_book:c1_s1_p1`,
      ],
      updatedAt: 1700000000000,
    })

    expect(offlineCache.listCachedReadingChapters('E2E_WN')).toEqual([2, 5, 10])
    expect(offlineCache.hasCachedReading('E2E_WN', 2)).toBe(true)
    expect(offlineCache.hasCachedReading('e2e_wn', 3)).toBe(false)

    expect(offlineCache.hasBookCache('e2e_wn')).toBe(true)
    expect(offlineCache.hasBookCache('BUF_BOOK')).toBe(true)
    expect(offlineCache.hasBookCache('conc_book')).toBe(true)
    expect(offlineCache.hasBookCache('prev_book')).toBe(true)
    expect(offlineCache.hasBookCache('missing_book')).toBe(false)
    expect(offlineCache.hasBookCache('buf')).toBe(false)
  })

  it('namespaces caches by apiBaseUrl and sanitizes readings on both save and load', () => {
    const store = installMockUniStorage()
    const srvA = 'http://127.0.0.1:8080'
    const srvB = 'http://192.168.1.9:8080'

    expect(
      offlineCache.saveReading('b1', 1, { ...makeReading('b1', 1, '引'.repeat(140)), copyrightPolicy: 'RESTRICTED_SANDBOX' }, srvA),
    ).toBe(true)
    expect(offlineCache.loadReading('b1', 1, srvB)).toBeNull()

    const loadedA = offlineCache.loadReading('b1', 1, srvA)
    expect(loadedA?.restricted).toBe(true)
    expect(Array.from(loadedA?.blocks[0].shortQuotes[0] ?? '').length).toBe(100)

    // 模拟旧脏缓存直接落在存储中，loadReading 仍必须执行脱敏截断
    const nsB = `bishe_offline_v1:${offlineCache.getNamespace(srvB)}:`
    store.set(`${nsB}reading:b2:1`, {
      ...makeReading('b2', 1, '脏'.repeat(150)),
      copyrightPolicy: 'RESTRICTED_SANDBOX',
      restricted: false,
    })
    const loadedDirty = offlineCache.loadReading('b2', 1, srvB)
    expect(loadedDirty?.restricted).toBe(true)
    expect(Array.from(loadedDirty?.blocks[0].shortQuotes[0] ?? '').length).toBe(100)
  })

  it('rolls back newly written data key when index persistence fails', () => {
    const store = new Map<string, unknown>()
    Object.defineProperty(globalThis, 'uni', {
      value: {
        getStorageSync: (key: string) => (store.has(key) ? store.get(key) : ''),
        setStorageSync: (key: string, val: unknown) => {
          if (key.endsWith(':index')) {
            throw new Error('QuotaExceededError')
          }
          store.set(key, val)
        },
        removeStorageSync: (key: string) => {
          store.delete(key)
        },
      },
      configurable: true,
      writable: true,
    })

    const saved = offlineCache.saveReading('orphan_book', 1, makeReading('orphan_book', 1))
    expect(saved).toBe(false)
    expect(store.size).toBe(0)
  })

  it('evicts least-recently-used entries under soft byte budget and supports targeted purge', () => {
    vi.useFakeTimers()
    installMockUniStorage()
    vi.setSystemTime(1000)
    expect(offlineCache.savePreview('bk', 'p1', makePreview('bk', 'p1', 'A'.repeat(100)), '', 650)).toBe(true)
    vi.setSystemTime(2000)
    expect(offlineCache.savePreview('bk', 'p2', makePreview('bk', 'p2', 'B'.repeat(100)), '', 650)).toBe(true)
    vi.setSystemTime(3000)
    // 读取 p1 更新 touchedAt，确保下一次 LRU 淘汰 p2 而非 p1
    expect(offlineCache.loadPreview('bk', 'p1', '')?.fullText).toBe('A'.repeat(100))
    vi.setSystemTime(4000)
    expect(offlineCache.savePreview('bk', 'p3', makePreview('bk', 'p3', 'C'.repeat(100)), '', 650)).toBe(true)

    expect(offlineCache.loadPreview('bk', 'p1', '')).not.toBeNull()
    expect(offlineCache.loadPreview('bk', 'p2', '')).toBeNull()
    expect(offlineCache.loadPreview('bk', 'p3', '')).not.toBeNull()

    expect(offlineCache.saveReading('bk', 1, makeReading('bk', 1), '')).toBe(true)
    expect(offlineCache.savePreview('other', 'p1', makePreview('other', 'p1', 'keep'), '')).toBe(true)
    expect(offlineCache.purgeBookPreviews('bk', '')).toBe(2)
    expect(offlineCache.loadPreview('bk', 'p1', '')).toBeNull()
    expect(offlineCache.loadReading('bk', 1, '')).not.toBeNull()
    expect(offlineCache.loadPreview('other', 'p1', '')).not.toBeNull()
    expect(offlineCache.purgeBook('bk', '')).toBe(1)
    expect(offlineCache.loadReading('bk', 1, '')).toBeNull()
  })
})

describe('useSettingsStore persistence and clamping', () => {
  it('clamps fontSizePx and ttsRate, persists changes, and restores saved prefs', () => {
    const store = installMockUniStorage()
    setActivePinia(createPinia())
    const settings = useSettingsStore()

    settings.setReaderTheme('sepia')
    settings.setFontSizePx(30)
    expect(settings.fontSizePx).toBe(22)
    settings.setFontSizePx(10)
    expect(settings.fontSizePx).toBe(14)

    settings.setTtsRate(2.4)
    expect(settings.ttsRate).toBe(1.5)
    settings.setTtsRate(0.5)
    expect(settings.ttsRate).toBe(0.8)
    settings.setTtsRate(1.25)
    expect(settings.ttsRate).toBe(1.25)

    settings.setTtsIncludeExternal(false)
    settings.setOfflineOnly(true)

    const persisted = store.get(PREFS_STORAGE_KEY) as Record<string, unknown>
    expect(persisted).toEqual({
      readerTheme: 'sepia',
      fontSizePx: 14,
      ttsRate: 1.25,
      ttsIncludeExternal: false,
      offlineOnly: true,
    })

    // 重新初始化 Pinia，验证从本地存储恢复
    setActivePinia(createPinia())
    const restored = useSettingsStore()
    expect(restored.readerTheme).toBe('sepia')
    expect(restored.fontSizePx).toBe(14)
    expect(restored.ttsRate).toBe(1.25)
    expect(restored.ttsIncludeExternal).toBe(false)
    expect(restored.offlineOnly).toBe(true)
  })
})

describe('AndroidNativeTtsEngine cold-start behavior', () => {
  const sampleSegments: SpeechSegment[] = [
    { blockId: 'b1', blockType: 'BOOK_CONTENT', text: '第一段。', isExternal: false },
    { blockId: 'b2', blockType: 'BOOK_CONTENT', text: '第二段。', isExternal: false },
  ]

  function setupPlusAndroidMock(
    isSpeakingFn: () => boolean,
    overrides?: { setLanguageCode?: number; speakCode?: number },
  ) {
    const initListeners: Array<(status: number) => void> = []
    const shutdownSpies: Array<Mock<[], void>> = []
    const speakSpy = vi.fn(() => overrides?.speakCode ?? 0)
    const stopSpy = vi.fn(() => 0)
    const shutdownSpy = vi.fn()
    const setLanguageSpy = vi.fn(() => overrides?.setLanguageCode ?? 0)
    const setSpeechRateSpy = vi.fn(() => 0)
    const newObjectSpy = vi.fn(() => {
      const instanceShutdown = vi.fn(() => {
        shutdownSpy()
      })
      shutdownSpies.push(instanceShutdown)
      return {
        setLanguage: setLanguageSpy,
        setSpeechRate: setSpeechRateSpy,
        speak: speakSpy,
        isSpeaking: isSpeakingFn,
        stop: stopSpy,
        shutdown: instanceShutdown,
      }
    })

    Object.defineProperty(globalThis, 'plus', {
      value: {
        android: {
          runtimeMainActivity: () => ({}),
          importClass: (cls: string) =>
            cls.endsWith('TextToSpeech') ? { QUEUE_FLUSH: 0 } : { CHINA: 'zh_CN' },
          implements: (_iface: string, methods: { onInit: (status: number) => void }) => {
            initListeners.push(methods.onInit)
            return methods
          },
          newObject: newObjectSpy,
        },
      },
      configurable: true,
      writable: true,
    })

    return {
      triggerInit: (status = 0, instanceIdx?: number) => {
        const idx = instanceIdx ?? initListeners.length - 1
        initListeners[idx]?.(status)
      },
      speakSpy,
      stopSpy,
      shutdownSpy,
      shutdownSpies,
      setLanguageSpy,
      setSpeechRateSpy,
      newObjectSpy,
    }
  }

  it('constructs TextToSpeech only once across rapid Play -> Stop -> Play before onInit', () => {
    vi.useFakeTimers()
    const mock = setupPlusAndroidMock(() => false)
    const engine = new AndroidNativeTtsEngine()

    const firstChanged = vi.fn()
    const secondChanged = vi.fn()

    engine.speakSegments([sampleSegments[0]], 1.0, { onSegmentChange: firstChanged })
    engine.stop()
    engine.speakSegments([sampleSegments[1]], 1.25, { onSegmentChange: secondChanged })

    expect(mock.newObjectSpy).toHaveBeenCalledTimes(1)

    mock.triggerInit(0)

    expect(firstChanged).not.toHaveBeenCalled()
    expect(secondChanged).toHaveBeenCalledTimes(1)
    expect(secondChanged).toHaveBeenCalledWith(0, sampleSegments[1])
    expect(mock.setSpeechRateSpy).toHaveBeenCalledWith(1.25)
    expect(mock.speakSpy).toHaveBeenCalledTimes(1)
    expect(mock.speakSpy).toHaveBeenCalledWith('第二段。', 0, null, 'b2_0')

    engine.dispose()
    expect(mock.shutdownSpy).toHaveBeenCalledTimes(1)
  })

  it('waits through the 1500ms cold-start grace window before advancing when isSpeaking is false', () => {
    vi.useFakeTimers()
    const isSpeakingSpy = vi.fn(() => false)
    const mock = setupPlusAndroidMock(isSpeakingSpy)
    const engine = new AndroidNativeTtsEngine()

    const onSegmentChange = vi.fn()
    const onEnd = vi.fn()

    engine.speakSegments(sampleSegments, 1.0, { onSegmentChange, onEnd })
    mock.triggerInit(0)

    expect(mock.speakSpy).toHaveBeenCalledTimes(1)

    // 1300ms 内仍处于冷启动宽限窗，不应提前跳到第二段
    vi.advanceTimersByTime(1300)
    expect(mock.speakSpy).toHaveBeenCalledTimes(1)
    expect(isSpeakingSpy).toHaveBeenCalled()

    // 超过 1500ms 宽限窗（1550ms）后才推进到第二段
    vi.advanceTimersByTime(250)
    expect(mock.speakSpy).toHaveBeenCalledTimes(2)
    expect(onSegmentChange).toHaveBeenLastCalledWith(1, sampleSegments[1])

    engine.dispose()
  })

  it('cancels pending polls cleanly when stop() is called', () => {
    vi.useFakeTimers()
    const isSpeakingSpy = vi.fn(() => true)
    const mock = setupPlusAndroidMock(isSpeakingSpy)
    const engine = new AndroidNativeTtsEngine()

    const onEnd = vi.fn()
    engine.speakSegments(sampleSegments, 1.0, { onEnd })
    mock.triggerInit(0)

    vi.advanceTimersByTime(300)
    const callsBeforeStop = isSpeakingSpy.mock.calls.length
    expect(callsBeforeStop).toBeGreaterThan(0)

    engine.stop()
    expect(mock.stopSpy).toHaveBeenCalled()

    vi.advanceTimersByTime(3000)
    expect(isSpeakingSpy).toHaveBeenCalledTimes(callsBeforeStop)
    expect(mock.speakSpy).toHaveBeenCalledTimes(1)
    expect(onEnd).not.toHaveBeenCalled()

    engine.dispose()
  })

  it('cleans up failed TTS instance on non-zero onInit and allows retry', () => {
    vi.useFakeTimers()
    const mock = setupPlusAndroidMock(() => false)
    const engine = new AndroidNativeTtsEngine()

    const onError = vi.fn()
    const onSegmentChange = vi.fn()

    engine.speakSegments([sampleSegments[0]], 1.0, { onError, onSegmentChange })
    expect(mock.newObjectSpy).toHaveBeenCalledTimes(1)

    mock.triggerInit(-1)
    expect(onError).toHaveBeenCalledTimes(1)
    expect(mock.shutdownSpy).toHaveBeenCalledTimes(1)
    expect(onSegmentChange).not.toHaveBeenCalled()

    // 再次发起播放应重新构造 TextToSpeech 并正常回调
    engine.speakSegments([sampleSegments[1]], 1.0, { onSegmentChange })
    expect(mock.newObjectSpy).toHaveBeenCalledTimes(2)

    mock.triggerInit(0)
    expect(onSegmentChange).toHaveBeenCalledTimes(1)
    expect(onSegmentChange).toHaveBeenCalledWith(0, sampleSegments[1])
    expect(mock.speakSpy).toHaveBeenCalledTimes(1)

    engine.dispose()
    expect(mock.shutdownSpy).toHaveBeenCalledTimes(2)
  })

  it('ignores stale onInit from disposed instance and reports setLanguage / speak / poll-cap errors', () => {
    vi.useFakeTimers()
    const mock = setupPlusAndroidMock(() => true)
    const engine = new AndroidNativeTtsEngine()
    const staleErr = vi.fn()
    const secondChange = vi.fn()

    engine.speakSegments([sampleSegments[0]], 1.0, { onError: staleErr })
    engine.dispose()
    engine.speakSegments([sampleSegments[1]], 1.0, { onSegmentChange: secondChange })
    expect(mock.newObjectSpy).toHaveBeenCalledTimes(2)

    // 过期实例晚到的 onInit 必须被安全释放且不能污染新实例
    mock.triggerInit(0, 0)
    expect(mock.shutdownSpies[0]).toHaveBeenCalledTimes(2)
    expect(staleErr).not.toHaveBeenCalled()
    expect(secondChange).not.toHaveBeenCalled()

    // 新实例正常初始化，且 pollUntilIdle 超过 120s 上限后自动停止报错
    const pollErr = vi.fn()
    engine.speakSegments([sampleSegments[1]], 1.0, { onSegmentChange: secondChange, onError: pollErr })
    mock.triggerInit(0, 1)
    expect(secondChange).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(MAX_ANDROID_POLL_MS + 500)
    expect(pollErr).toHaveBeenCalledTimes(1)
    expect(pollErr.mock.calls[0][0]).toContain('超时')
    engine.dispose()

    // setLanguage < 0 -> 提示缺少中文语音包
    const langMock = setupPlusAndroidMock(() => false, { setLanguageCode: -2 })
    const langEngine = new AndroidNativeTtsEngine()
    const langErr = vi.fn()
    langEngine.speakSegments([sampleSegments[0]], 1.0, { onError: langErr })
    langMock.triggerInit(0)
    expect(langErr).toHaveBeenCalledWith('当前设备缺少中文 TTS 语音包')
    expect(langMock.shutdownSpy).toHaveBeenCalledTimes(1)

    // speak() !== 0 -> 报告启动失败
    const speakMock = setupPlusAndroidMock(() => false, { speakCode: -1 })
    const speakEngine = new AndroidNativeTtsEngine()
    const speakErr = vi.fn()
    speakEngine.speakSegments([sampleSegments[0]], 1.0, { onError: speakErr })
    speakMock.triggerInit(0)
    expect(speakErr).toHaveBeenCalledTimes(1)
    speakEngine.dispose()
  })
})

describe('WebSpeechTtsEngine sequential playback', () => {
  function setupWebSpeechMock() {
    interface MockUtterance {
      text: string
      lang: string
      rate: number
      onend: (() => void) | null
      onerror: ((evt: { error: string }) => void) | null
    }

    const spoken: MockUtterance[] = []
    const cancelSpy = vi.fn()
    const speakSpy = vi.fn((utter: MockUtterance) => {
      spoken.push(utter)
    })

    class FakeUtterance implements MockUtterance {
      text: string
      lang = ''
      rate = 1
      onend: (() => void) | null = null
      onerror: ((evt: { error: string }) => void) | null = null
      constructor(text: string) {
        this.text = text
      }
    }

    Object.defineProperty(globalThis, 'window', {
      value: {
        speechSynthesis: {
          speak: speakSpy,
          cancel: cancelSpy,
        },
      },
      configurable: true,
      writable: true,
    })
    Object.defineProperty(globalThis, 'SpeechSynthesisUtterance', {
      value: FakeUtterance,
      configurable: true,
      writable: true,
    })
    return { spoken, cancelSpy, speakSpy }
  }

  it('speaks segments sequentially after 50ms cancel defer and cancels on stop()', () => {
    vi.useFakeTimers()
    const { spoken, cancelSpy, speakSpy } = setupWebSpeechMock()
    const engine = new WebSpeechTtsEngine()
    expect(engine.supported).toBe(true)

    const segs: SpeechSegment[] = [
      { blockId: 'b1', blockType: 'BOOK_CONTENT', text: '段落一。', isExternal: false },
      { blockId: 'b2', blockType: 'EXTERNAL_EXTENSION', text: '段落二。', isExternal: true },
    ]
    const onSegmentChange = vi.fn()
    const onEnd = vi.fn()

    engine.speakSegments(segs, 1.25, { onSegmentChange, onEnd })
    expect(cancelSpy).toHaveBeenCalledTimes(1)
    expect(speakSpy).toHaveBeenCalledTimes(0)

    vi.advanceTimersByTime(50)
    expect(speakSpy).toHaveBeenCalledTimes(1)
    expect(spoken[0].text).toBe('段落一。')
    expect(spoken[0].lang).toBe('zh-CN')
    expect(spoken[0].rate).toBe(1.25)
    expect(onSegmentChange).toHaveBeenCalledWith(0, segs[0])

    spoken[0].onend?.()
    expect(speakSpy).toHaveBeenCalledTimes(2)
    expect(spoken[1].text).toBe('段落二。')
    expect(onSegmentChange).toHaveBeenCalledWith(1, segs[1])

    spoken[1].onend?.()
    expect(onEnd).toHaveBeenCalledTimes(1)

    engine.stop()
    expect(cancelSpy).toHaveBeenCalledTimes(2)
  })

  it('guards against stale session callbacks and chunks text at 240 chars', () => {
    vi.useFakeTimers()
    const { spoken, speakSpy } = setupWebSpeechMock()
    const engine = new WebSpeechTtsEngine()

    const firstEnd = vi.fn()
    const firstErr = vi.fn()
    const secondChange = vi.fn()
    const secondEnd = vi.fn()

    const longSeg: SpeechSegment = {
      blockId: 'long1',
      blockType: 'BOOK_CONTENT',
      text: '这是一句用于验证网页端语音切片长度上限的测试句子。'.repeat(25),
      isExternal: false,
    }

    engine.speakSegments([longSeg], 1.0, { onEnd: firstEnd, onError: firstErr })
    vi.advanceTimersByTime(50)
    const staleUtter = spoken[0]
    const staleOnEnd = staleUtter.onend
    const staleOnError = staleUtter.onerror
    expect(staleUtter.text.length).toBeLessThanOrEqual(MAX_WEB_SPEECH_CHUNK_CHARS)

    engine.speakSegments([longSeg], 1.0, { onSegmentChange: secondChange, onEnd: secondEnd })
    vi.advanceTimersByTime(50)
    expect(speakSpy).toHaveBeenCalledTimes(2)

    // 过期会话回调不得影响新会话
    staleOnEnd?.()
    staleOnError?.({ error: 'synthesis-failed' })
    expect(speakSpy).toHaveBeenCalledTimes(2)
    expect(firstEnd).not.toHaveBeenCalled()
    expect(firstErr).not.toHaveBeenCalled()

    // 推进新会话所有切片直至结束
    let guard = 0
    while (secondEnd.mock.calls.length === 0 && guard < 20) {
      guard += 1
      const latest = spoken[spoken.length - 1]
      expect(latest.text.length).toBeLessThanOrEqual(MAX_WEB_SPEECH_CHUNK_CHARS)
      latest.onend?.()
    }
    expect(spoken.length - 1).toBeGreaterThanOrEqual(3)
    expect(secondChange).toHaveBeenCalledTimes(1)
    expect(secondEnd).toHaveBeenCalledTimes(1)
    engine.dispose()
  })
})
