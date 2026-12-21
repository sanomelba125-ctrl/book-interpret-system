const NAIVE_ISO_RE = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/
const HAS_TZ_RE = /(?:[zZ]|[+-]\d{2}:?\d{2})$/

export type TimeFormatStyle = 'datetime' | 'date' | 'time'

/**
 * 解析后端（Java LocalDateTime / MySQL）返回的 UTC 时间戳。
 * 无时区后缀时强制按 UTC 补 'Z'，避免浏览器误按本地东八区解析导致 8 小时偏移。
 */
export function parseUtcDate(value: string | number | Date | null | undefined): Date | null {
  if (value === null || value === undefined || value === '') {
    return null
  }
  if (value instanceof Date) {
    return Number.isNaN(value.getTime()) ? null : value
  }
  if (typeof value === 'number') {
    const dt = new Date(value)
    return Number.isNaN(dt.getTime()) ? null : dt
  }
  const trimmed = value.trim()
  if (!trimmed) {
    return null
  }
  let normalized = trimmed
  if (NAIVE_ISO_RE.test(trimmed) && !HAS_TZ_RE.test(trimmed)) {
    normalized = `${trimmed.replace(' ', 'T')}Z`
  }
  const dt = new Date(normalized)
  return Number.isNaN(dt.getTime()) ? null : dt
}

function pad2(n: number): string {
  return String(n).padStart(2, '0')
}

export function formatUtcToLocal(
  value: string | number | Date | null | undefined,
  style: TimeFormatStyle = 'datetime',
  timeZone = 'Asia/Shanghai',
): string {
  const dt = parseUtcDate(value)
  if (!dt) {
    return '—'
  }
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(dt)
  const map: Record<string, string> = {}
  for (const part of parts) {
    if (part.type !== 'literal') {
      map[part.type] = part.value
    }
  }
  const datePart = `${map.year ?? dt.getUTCFullYear()}-${map.month ?? pad2(dt.getUTCMonth() + 1)}-${map.day ?? pad2(dt.getUTCDate())}`
  const timePart = `${map.hour ?? pad2(dt.getUTCHours())}:${map.minute ?? pad2(dt.getUTCMinutes())}:${map.second ?? pad2(dt.getUTCSeconds())}`
  if (style === 'date') {
    return datePart
  }
  if (style === 'time') {
    return timePart
  }
  return `${datePart} ${timePart}`
}

export function formatDurationMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms < 0) {
    return '—'
  }
  if (ms < 1000) {
    return `${Math.round(ms)} ms`
  }
  if (ms < 60_000) {
    return `${(ms / 1000).toFixed(2)} s`
  }
  const totalSec = Math.round(ms / 1000)
  const mins = Math.floor(totalSec / 60)
  const secs = totalSec % 60
  return `${mins} 分 ${pad2(secs)} 秒`
}

export function formatCostCny(cost: number | null | undefined): string {
  if (cost === null || cost === undefined || !Number.isFinite(cost)) {
    return '¥0.0000'
  }
  return `¥${cost.toFixed(4)}`
}

export function formatPercent(ratio: number | null | undefined, digits = 1): string {
  if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) {
    return '—'
  }
  return `${(ratio * 100).toFixed(digits)}%`
}
