const NAIVE_ISO_RE = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/
const HAS_TZ_RE = /(?:[zZ]|[+-]\d{2}:?\d{2})$/

function pad2(n: number): string {
  return String(n).padStart(2, '0')
}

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
  const normalized =
    NAIVE_ISO_RE.test(trimmed) && !HAS_TZ_RE.test(trimmed)
      ? `${trimmed.replace(' ', 'T')}Z`
      : trimmed
  const dt = new Date(normalized)
  return Number.isNaN(dt.getTime()) ? null : dt
}

export function formatUtcToLocal(
  value: string | number | Date | null | undefined,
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
  return `${map.year ?? dt.getUTCFullYear()}-${map.month ?? pad2(dt.getUTCMonth() + 1)}-${map.day ?? pad2(dt.getUTCDate())} ${map.hour ?? pad2(dt.getUTCHours())}:${map.minute ?? pad2(dt.getUTCMinutes())}:${map.second ?? pad2(dt.getUTCSeconds())}`
}
