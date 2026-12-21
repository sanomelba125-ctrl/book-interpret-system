import type { BlockType, InterpretationBlockDto } from '@/types/api'

export interface SpeechSegment {
  blockId: string
  blockType: BlockType
  text: string
  isExternal: boolean
}

export interface SpeechSegmentOptions {
  includeExternal: boolean
}

export interface TtsCallbacks {
  onSegmentChange?: (index: number, segment: SpeechSegment) => void
  onEnd?: () => void
  onError?: (reason: string) => void
}

export interface ITtsEngine {
  readonly supported: boolean
  speakSegments(segments: SpeechSegment[], rate: number, callbacks?: TtsCallbacks): void
  stop(): void
  dispose(): void
}

export const EXTERNAL_CUE_PREFIX = '以下为书外拓展。'
export const MAX_SPEECH_CHUNK_CHARS = 1200
export const MAX_WEB_SPEECH_CHUNK_CHARS = 240
export const MAX_ANDROID_POLL_MS = 120_000
const WEB_SPEECH_RESTART_DELAY_MS = 50

/**
 * 将过长朗读文本按句子边界切分为不超过 maxChars 的切片，
 * 无标点超长句自动硬切，避免 Android TTS 4000 字上限与 Web Speech 超时断流。
 */
export function splitSpeechText(text: string, maxChars = MAX_SPEECH_CHUNK_CHARS): string[] {
  const cleaned = text.replace(/\s+/g, ' ').trim()
  if (!cleaned) {
    return []
  }
  const limit = Math.max(1, Math.floor(maxChars))
  if (cleaned.length <= limit) {
    return [cleaned]
  }
  const sentences = cleaned.match(/[^。！？.!?;；\n]+[。！？.!?;；\n]*/g) ?? [cleaned]
  const chunks: string[] = []
  let current = ''

  const pushHardSplit = (piece: string): void => {
    for (let i = 0; i < piece.length; i += limit) {
      const part = piece.slice(i, i + limit).trim()
      if (part) {
        chunks.push(part)
      }
    }
  }

  for (const rawSentence of sentences) {
    const sentence = rawSentence.trim()
    if (!sentence) {
      continue
    }
    if (sentence.length > limit) {
      if (current) {
        chunks.push(current)
        current = ''
      }
      pushHardSplit(sentence)
      continue
    }
    if (!current) {
      current = sentence
    } else if (current.length + sentence.length <= limit) {
      current += sentence
    } else {
      chunks.push(current)
      current = sentence
    }
  }
  if (current) {
    chunks.push(current)
  }
  return chunks
}

/**
 * 构建分块语音朗读序列（纯函数）：
 * - includeExternal = false 时跳过书外拓展块；
 * - includeExternal = true 时在拓展块首切片前自动播报来源提示。
 */
export function buildSpeechSegments(
  blocks: InterpretationBlockDto[],
  options: SpeechSegmentOptions,
  maxChars = MAX_SPEECH_CHUNK_CHARS,
): SpeechSegment[] {
  const result: SpeechSegment[] = []
  for (const block of blocks) {
    const body = block.content.replace(/\s+/g, ' ').trim()
    if (!body) {
      continue
    }
    const isExternal = block.blockType === 'EXTERNAL_EXTENSION'
    if (isExternal && !options.includeExternal) {
      continue
    }
    const fullText = isExternal ? `${EXTERNAL_CUE_PREFIX}${body}` : body
    const chunks = splitSpeechText(fullText, maxChars)
    for (const chunk of chunks) {
      result.push({
        blockId: block.blockId,
        blockType: block.blockType,
        text: chunk,
        isExternal,
      })
    }
  }
  return result
}

class NoopTtsEngine implements ITtsEngine {
  readonly supported = false

  speakSegments(_segments: SpeechSegment[], _rate: number, callbacks?: TtsCallbacks): void {
    callbacks?.onError?.('当前运行环境不支持端侧原生语音朗读')
  }

  stop(): void {}

  dispose(): void {}
}

// #ifdef H5
export class WebSpeechTtsEngine implements ITtsEngine {
  readonly supported: boolean
  private playSessionId = 0
  private activeUtterance: SpeechSynthesisUtterance | null = null
  private startTimerId: ReturnType<typeof setTimeout> | null = null

  constructor() {
    this.supported = typeof window !== 'undefined' && 'speechSynthesis' in window
  }

  speakSegments(segments: SpeechSegment[], rate: number, callbacks?: TtsCallbacks): void {
    this.stop()
    if (!this.supported) {
      callbacks?.onError?.('当前浏览器不支持 Web Speech API')
      return
    }
    if (!segments.length) {
      callbacks?.onEnd?.()
      return
    }

    const queue: Array<{ origIndex: number; origSeg: SpeechSegment; text: string; isFirstChunk: boolean }> = []
    segments.forEach((seg, origIndex) => {
      const chunks = splitSpeechText(seg.text, MAX_WEB_SPEECH_CHUNK_CHARS)
      chunks.forEach((text, chunkIdx) => {
        queue.push({ origIndex, origSeg: seg, text, isFirstChunk: chunkIdx === 0 })
      })
    })
    if (!queue.length) {
      callbacks?.onEnd?.()
      return
    }

    const sessionId = ++this.playSessionId
    const synth = window.speechSynthesis
    const clampedRate = Math.min(2.0, Math.max(0.5, rate))

    const playAt = (queueIndex: number): void => {
      if (sessionId !== this.playSessionId) {
        return
      }
      if (queueIndex >= queue.length) {
        this.activeUtterance = null
        callbacks?.onEnd?.()
        return
      }
      const item = queue[queueIndex]
      if (item.isFirstChunk) {
        callbacks?.onSegmentChange?.(item.origIndex, item.origSeg)
      }
      const utter = new SpeechSynthesisUtterance(item.text)
      utter.lang = 'zh-CN'
      utter.rate = clampedRate
      this.activeUtterance = utter
      utter.onend = () => {
        if (sessionId !== this.playSessionId) {
          return
        }
        this.activeUtterance = null
        playAt(queueIndex + 1)
      }
      utter.onerror = (evt) => {
        if (sessionId !== this.playSessionId) {
          return
        }
        this.activeUtterance = null
        if (evt.error !== 'interrupted' && evt.error !== 'canceled') {
          callbacks?.onError?.(`语音播报异常：${evt.error || 'unknown'}`)
        }
      }
      synth.speak(utter)
    }

    this.startTimerId = setTimeout(() => {
      this.startTimerId = null
      if (sessionId !== this.playSessionId) {
        return
      }
      playAt(0)
    }, WEB_SPEECH_RESTART_DELAY_MS)
  }

  stop(): void {
    this.playSessionId += 1
    if (this.startTimerId !== null) {
      clearTimeout(this.startTimerId)
      this.startTimerId = null
    }
    if (this.activeUtterance) {
      this.activeUtterance.onend = null
      this.activeUtterance.onerror = null
      this.activeUtterance = null
    }
    if (this.supported) {
      window.speechSynthesis.cancel()
    }
  }

  dispose(): void {
    this.stop()
  }
}
// #endif

// #ifdef APP-PLUS
interface AndroidTtsInstance {
  setLanguage(locale: unknown): number
  setSpeechRate(rate: number): number
  speak(text: string, queueMode: number, params: null, utteranceId: string): number
  isSpeaking(): boolean
  stop(): number
  shutdown(): void
}

interface PlusAndroidBridge {
  runtimeMainActivity(): unknown
  importClass(className: string): {
    QUEUE_FLUSH?: number
    CHINA?: unknown
  }
  implements(iface: string, methods: Record<string, (status: number) => void>): unknown
  newObject(className: string, ...args: unknown[]): AndroidTtsInstance
}

export class AndroidNativeTtsEngine implements ITtsEngine {
  readonly supported = true
  private tts: AndroidTtsInstance | null = null
  private ready = false
  private initializing = false
  private pendingCallback: {
    sessionId: number
    onReady: () => void
    onError?: (reason: string) => void
  } | null = null
  private queueFlush = 0
  private timerId: ReturnType<typeof setTimeout> | null = null
  private playSessionId = 0

  private ensureInit(
    sessionId: number,
    onReady: () => void,
    onError?: (reason: string) => void,
  ): void {
    if (this.tts && this.ready) {
      if (sessionId === this.playSessionId) {
        onReady()
      }
      return
    }
    if (this.initializing || (this.tts && !this.ready)) {
      this.pendingCallback = { sessionId, onReady, onError }
      return
    }
    const plusObj = (globalThis as { plus?: { android?: PlusAndroidBridge } }).plus
    const android = plusObj?.android
    if (!android) {
      onError?.('Android 原生桥接不可用')
      return
    }
    this.initializing = true
    this.pendingCallback = { sessionId, onReady, onError }
    try {
      const TextToSpeech = android.importClass('android.speech.tts.TextToSpeech')
      const Locale = android.importClass('java.util.Locale')
      this.queueFlush = TextToSpeech.QUEUE_FLUSH ?? 0
      const main = android.runtimeMainActivity()
      let created: AndroidTtsInstance | null = null
      const listener = android.implements(
        'android.speech.tts.TextToSpeech$OnInitListener',
        {
          onInit: (status: number) => {
            if (created !== null && created !== this.tts) {
              try {
                created.shutdown()
              } catch {
                // 忽略过期实例释放异常
              }
              return
            }
            this.initializing = false
            const pending = this.pendingCallback
            this.pendingCallback = null
            if (status === 0 && this.tts) {
              const langResult = this.tts.setLanguage(Locale.CHINA)
              if (typeof langResult === 'number' && langResult < 0) {
                try {
                  this.tts.shutdown()
                } catch {
                  // 忽略语音包缺失后的释放异常
                }
                this.tts = null
                this.ready = false
                if (pending && pending.sessionId === this.playSessionId) {
                  pending.onError?.('当前设备缺少中文 TTS 语音包')
                }
                return
              }
              this.ready = true
              if (pending && pending.sessionId === this.playSessionId) {
                pending.onReady()
              }
            } else {
              if (this.tts) {
                try {
                  this.tts.shutdown()
                } catch {
                  // 忽略初始化失败后的释放异常
                }
                this.tts = null
              }
              this.ready = false
              if (pending && pending.sessionId === this.playSessionId) {
                pending.onError?.('Android 系统 TTS 初始化失败，请检查系统语音引擎')
              }
            }
          },
        },
      )
      created = android.newObject('android.speech.tts.TextToSpeech', main, listener)
      this.tts = created
    } catch {
      this.initializing = false
      this.pendingCallback = null
      onError?.('无法调用 Android TextToSpeech 服务')
    }
  }

  speakSegments(segments: SpeechSegment[], rate: number, callbacks?: TtsCallbacks): void {
    this.stop()
    if (!segments.length) {
      callbacks?.onEnd?.()
      return
    }
    const sessionId = ++this.playSessionId
    const clampedRate = Math.min(2.0, Math.max(0.5, rate))

    const pollUntilIdle = (index: number, sawSpeaking: boolean, waitedMs: number): void => {
      this.timerId = null
      if (sessionId !== this.playSessionId || !this.tts) {
        return
      }
      let speaking = false
      try {
        speaking = Boolean(this.tts.isSpeaking())
      } catch {
        speaking = false
      }
      if (waitedMs >= MAX_ANDROID_POLL_MS) {
        this.stop()
        callbacks?.onError?.('Android 系统语音播报超时，已自动停止')
        return
      }
      if (speaking) {
        this.timerId = setTimeout(() => pollUntilIdle(index, true, waitedMs + 250), 250)
        return
      }
      if (!sawSpeaking && waitedMs < 1500) {
        this.timerId = setTimeout(() => pollUntilIdle(index, false, waitedMs + 250), 250)
        return
      }
      playAt(index + 1)
    }

    const playAt = (index: number): void => {
      if (sessionId !== this.playSessionId || !this.tts) {
        return
      }
      if (index >= segments.length) {
        callbacks?.onEnd?.()
        return
      }
      const seg = segments[index]
      callbacks?.onSegmentChange?.(index, seg)
      try {
        const speakResult = this.tts.speak(
          seg.text,
          this.queueFlush,
          null,
          `${seg.blockId}_${index}`,
        )
        if (typeof speakResult === 'number' && speakResult !== 0) {
          callbacks?.onError?.('Android 系统语音播报启动失败')
          return
        }
      } catch {
        callbacks?.onError?.('Android 系统语音播报异常')
        return
      }
      this.timerId = setTimeout(() => pollUntilIdle(index, false, 300), 300)
    }

    this.ensureInit(
      sessionId,
      () => {
        if (sessionId !== this.playSessionId || !this.tts) {
          return
        }
        this.tts.setSpeechRate(clampedRate)
        playAt(0)
      },
      callbacks?.onError,
    )
  }

  stop(): void {
    this.playSessionId += 1
    if (this.timerId !== null) {
      clearTimeout(this.timerId)
      this.timerId = null
    }
    if (this.tts) {
      try {
        this.tts.stop()
      } catch {
        // 忽略释放过程中的异常
      }
    }
  }

  dispose(): void {
    this.stop()
    this.initializing = false
    this.pendingCallback = null
    if (this.tts) {
      try {
        this.tts.shutdown()
      } catch {
        // 忽略销毁异常
      }
      this.tts = null
      this.ready = false
    }
  }
}
// #endif

export function createTtsEngine(): ITtsEngine {
  // #ifdef APP-PLUS
  return new AndroidNativeTtsEngine()
  // #endif
  // #ifdef H5
  return new WebSpeechTtsEngine()
  // #endif
  return new NoopTtsEngine()
}
