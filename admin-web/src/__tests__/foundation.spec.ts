import { describe, expect, it, vi } from 'vitest'
import {
  canFetchFullParagraphs,
  isRestrictedPolicy,
  parseChaptersCsv,
  truncateQuote100,
} from '@/utils/copyright'
import { ApiError, getFriendlyErrorMessage, isApiError } from '@/utils/errors'
import { buildNonEnvelopeHttpError } from '@/utils/request'
import { formatCostCny, formatDurationMs, formatUtcToLocal, parseUtcDate } from '@/utils/time'

vi.mock('element-plus/es/components/message/index', () => ({
  ElMessage: { error: vi.fn() },
}))
vi.mock('element-plus/es/components/message/style/css', () => ({}))

describe('admin-web foundation utilities', () => {
  it('parses naive UTC LocalDateTime strings and converts to Asia/Shanghai (+08:00)', () => {
    const dt = parseUtcDate('2026-12-20T01:30:00')
    expect(dt).not.toBeNull()
    expect(dt?.toISOString()).toBe('2026-12-20T01:30:00.000Z')
    expect(formatUtcToLocal('2026-12-20T01:30:00')).toBe('2026-12-20 09:30:00')
    expect(formatUtcToLocal('2026-12-20 01:30:00')).toBe('2026-12-20 09:30:00')
    expect(formatUtcToLocal('2026-12-20T01:30:00Z')).toBe('2026-12-20 09:30:00')
    expect(formatUtcToLocal('2026-12-20T09:30:00+08:00')).toBe('2026-12-20 09:30:00')
    expect(formatUtcToLocal(null)).toBe('—')
  })

  it('formats durations and costs cleanly', () => {
    expect(formatDurationMs(42)).toBe('42 ms')
    expect(formatDurationMs(2340)).toBe('2.34 s')
    expect(formatDurationMs(125_000)).toBe('2 分 05 秒')
    expect(formatCostCny(0.277609)).toBe('¥0.2776')
  })

  it('enforces copyright policy helpers and <=100 char short quote truncation', () => {
    expect(isRestrictedPolicy('RESTRICTED_SANDBOX')).toBe(true)
    expect(isRestrictedPolicy('PUBLIC_DOMAIN')).toBe(false)
    expect(canFetchFullParagraphs('PUBLIC_DOMAIN')).toBe(true)
    expect(canFetchFullParagraphs('RESTRICTED_SANDBOX')).toBe(false)

    const longText = '劳动分工能够显著提高劳动生产率。'.repeat(12)
    const truncated = truncateQuote100(longText)
    expect(Array.from(truncated).length).toBeLessThanOrEqual(100)
    expect(truncated.endsWith('…')).toBe(true)
    expect(truncateQuote100('  short   text  ')).toBe('short text')

    // 代理对（emoji）按 Unicode 码点安全截断，不能产生孤立代理项
    const emojiText = '😀'.repeat(120)
    const emojiTrunc = truncateQuote100(emojiText, 10)
    expect(Array.from(emojiTrunc).length).toBe(10)
    expect(emojiTrunc.endsWith('…')).toBe(true)
    expect(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(emojiTrunc)).toBe(false)
  })

  it('strictly parses chapter CSV input into deduplicated sorted integers in 1..10000', () => {
    expect(parseChaptersCsv('')).toBeUndefined()
    expect(parseChaptersCsv('   ')).toBeUndefined()
    expect(parseChaptersCsv('3, 1，2 1')).toEqual([1, 2, 3])
    expect(parseChaptersCsv('1,10000')).toEqual([1, 10000])
    expect(parseChaptersCsv('0')).toBeNull()
    expect(parseChaptersCsv('-2')).toBeNull()
    expect(parseChaptersCsv('1.5')).toBeNull()
    expect(parseChaptersCsv('1,2a')).toBeNull()
    expect(parseChaptersCsv('1e2')).toBeNull()
    expect(parseChaptersCsv('10001')).toBeNull()
  })

  it('preserves real HTTP status codes for non-envelope errors instead of masking as INTERNAL_ERROR', () => {
    for (const [status, text] of [
      [404, 'Not Found'],
      [413, 'Payload Too Large'],
      [502, 'Bad Gateway'],
      [503, 'Service Unavailable'],
      [504, 'Gateway Timeout'],
    ] as const) {
      const err = buildNonEnvelopeHttpError(status, text, '<html>err</html>')
      expect(err.status).toBe(status)
      expect(err.errorCode).toBe(`HTTP_${status}`)
      expect(err.message).toBe(`HTTP ${status} ${text}`)
    }
  })

  it('maps backend error codes into friendly Chinese messages', () => {
    const err = new ApiError(403, 'COPYRIGHT_SANDBOX_RESTRICTED', 'blocked')
    expect(isApiError(err)).toBe(true)
    expect(getFriendlyErrorMessage(err.errorCode)).toContain('受限沙箱')
    expect(getFriendlyErrorMessage('UNKNOWN_CODE', '自定义回退')).toBe('自定义回退')
  })
})
