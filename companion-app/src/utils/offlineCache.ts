import type {
  BookConceptsDto,
  BookSummaryDto,
  ChapterItemDto,
  ChapterReadingDto,
  ParagraphPreviewDto,
} from '@/types/api'
import { loadApiBaseUrl, normalizeApiBaseUrl } from '@/utils/config'
import { sanitizePreviewForCache, sanitizeReadingForCache } from '@/utils/copyright'

const BASE_PREFIX = 'bishe_offline_v1:'
export const DEFAULT_OFFLINE_CACHE_MAX_BYTES = 3_500_000

export interface OfflineIndexEntry {
  bytes: number
  touchedAt: number
}

export interface OfflineIndex {
  keys: string[]
  entries: Record<string, OfflineIndexEntry>
  updatedAt: number
}

function hashNamespace(input: string): string {
  let hash = 0x811c9dc5
  for (let i = 0; i < input.length; i += 1) {
    hash ^= input.charCodeAt(i)
    hash = Math.imul(hash, 0x01000193)
  }
  return (hash >>> 0).toString(16).padStart(8, '0')
}

export function getCacheNamespace(baseUrl?: string): string {
  const normalized = normalizeApiBaseUrl(baseUrl !== undefined ? baseUrl : loadApiBaseUrl())
  if (!normalized) {
    return 'same_origin'
  }
  const lower = normalized.toLowerCase()
  const slug = lower
    .replace(/^https?:\/\//, '')
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 24)
  return `${slug || 'srv'}_${hashNamespace(lower)}`
}

function getPrefix(baseUrl?: string): string {
  return `${BASE_PREFIX}${getCacheNamespace(baseUrl)}:`
}

function getIndexKey(baseUrl?: string): string {
  return `${getPrefix(baseUrl)}index`
}

function estimateByteSize(value: unknown): number {
  try {
    const json = JSON.stringify(value)
    if (!json) {
      return 0
    }
    if (typeof TextEncoder !== 'undefined') {
      return new TextEncoder().encode(json).byteLength
    }
    let bytes = 0
    for (let i = 0; i < json.length; i += 1) {
      const code = json.charCodeAt(i)
      if (code <= 0x7f) {
        bytes += 1
      } else if (code <= 0x7ff) {
        bytes += 2
      } else if (code >= 0xd800 && code <= 0xdfff) {
        bytes += 4
        i += 1
      } else {
        bytes += 3
      }
    }
    return bytes
  } catch {
    return 0
  }
}

function normalizeIndex(raw: unknown): OfflineIndex {
  const empty: OfflineIndex = { keys: [], entries: {}, updatedAt: 0 }
  if (!raw || typeof raw !== 'object') {
    return empty
  }
  const obj = raw as Partial<OfflineIndex>
  const updatedAt = typeof obj.updatedAt === 'number' && Number.isFinite(obj.updatedAt) ? obj.updatedAt : 0
  const entries: Record<string, OfflineIndexEntry> = {}
  const keySet = new Set<string>()
  if (Array.isArray(obj.keys)) {
    for (const k of obj.keys) {
      if (typeof k === 'string' && k) {
        keySet.add(k)
      }
    }
  }
  if (obj.entries && typeof obj.entries === 'object') {
    for (const [k, meta] of Object.entries(obj.entries)) {
      if (k && meta && typeof meta === 'object') {
        keySet.add(k)
        entries[k] = {
          bytes: typeof meta.bytes === 'number' && meta.bytes >= 0 ? meta.bytes : 0,
          touchedAt:
            typeof meta.touchedAt === 'number' && Number.isFinite(meta.touchedAt)
              ? meta.touchedAt
              : updatedAt,
        }
      }
    }
  }
  for (const k of keySet) {
    if (!entries[k]) {
      entries[k] = { bytes: 0, touchedAt: updatedAt }
    }
  }
  return {
    keys: Array.from(keySet),
    entries,
    updatedAt,
  }
}

function readIndex(baseUrl?: string): OfflineIndex {
  if (typeof uni === 'undefined') {
    return { keys: [], entries: {}, updatedAt: 0 }
  }
  try {
    const raw = uni.getStorageSync(getIndexKey(baseUrl))
    return normalizeIndex(raw)
  } catch {
    return { keys: [], entries: {}, updatedAt: 0 }
  }
}

function saveIndex(indexKey: string, idx: OfflineIndex): boolean {
  if (typeof uni === 'undefined') {
    return false
  }
  try {
    uni.setStorageSync(indexKey, idx)
    return true
  } catch {
    return false
  }
}

function getTotalBytes(idx: OfflineIndex, excludeKey?: string): number {
  let total = 0
  for (const key of idx.keys) {
    if (key === excludeKey) {
      continue
    }
    total += idx.entries[key]?.bytes ?? 0
  }
  return total
}

function removeKeyFromIndex(idx: OfflineIndex, fullKey: string): void {
  try {
    uni.removeStorageSync(fullKey)
  } catch {
    // 忽略单个键清理异常
  }
  idx.keys = idx.keys.filter((k) => k !== fullKey)
  delete idx.entries[fullKey]
}

function evictOldestOne(idx: OfflineIndex, excludeKey: string): boolean {
  let oldestKey: string | null = null
  let oldestTime = Number.POSITIVE_INFINITY
  for (const key of idx.keys) {
    if (key === excludeKey) {
      continue
    }
    const touched = idx.entries[key]?.touchedAt ?? 0
    if (touched < oldestTime) {
      oldestTime = touched
      oldestKey = key
    }
  }
  if (!oldestKey) {
    return false
  }
  removeKeyFromIndex(idx, oldestKey)
  return true
}

function writeSnapshot<T>(
  key: string,
  data: T,
  baseUrl?: string,
  maxBytes = DEFAULT_OFFLINE_CACHE_MAX_BYTES,
): boolean {
  if (typeof uni === 'undefined') {
    return false
  }
  const fullKey = `${getPrefix(baseUrl)}${key}`
  const indexKey = getIndexKey(baseUrl)
  const entryBytes = estimateByteSize(data)
  const idx = readIndex(baseUrl)
  const now = Date.now()

  // 写入前按 LRU 回收超出软预算的旧条目
  while (getTotalBytes(idx, fullKey) + entryBytes > maxBytes) {
    if (!evictOldestOne(idx, fullKey)) {
      break
    }
  }

  let dataWritten = false
  while (true) {
    try {
      uni.setStorageSync(fullKey, data)
      dataWritten = true
      break
    } catch {
      if (!evictOldestOne(idx, fullKey)) {
        return false
      }
      saveIndex(indexKey, idx)
    }
  }

  if (!dataWritten) {
    return false
  }

  if (!idx.keys.includes(fullKey)) {
    idx.keys.push(fullKey)
  }
  idx.entries[fullKey] = { bytes: entryBytes, touchedAt: now }
  idx.updatedAt = now

  if (!saveIndex(indexKey, idx)) {
    // 索引更新失败时回滚刚写入的数据键，杜绝孤立缓存键
    try {
      uni.removeStorageSync(fullKey)
    } catch {
      // 忽略回滚清理异常
    }
    return false
  }
  return true
}

function readSnapshot<T>(key: string, baseUrl?: string): T | null {
  if (typeof uni === 'undefined') {
    return null
  }
  const fullKey = `${getPrefix(baseUrl)}${key}`
  try {
    const raw = uni.getStorageSync(fullKey)
    if (!raw) {
      return null
    }
    const idx = readIndex(baseUrl)
    const entry = idx.entries[fullKey]
    const now = Date.now()
    if (entry && now !== entry.touchedAt) {
      entry.touchedAt = now
      idx.updatedAt = Math.max(idx.updatedAt, now)
      saveIndex(getIndexKey(baseUrl), idx)
    }
    return raw as T
  } catch {
    return null
  }
}

function purgeByMatcher(matcher: (fullKey: string, prefix: string) => boolean, baseUrl?: string): number {
  if (typeof uni === 'undefined') {
    return 0
  }
  const prefix = getPrefix(baseUrl)
  const idx = readIndex(baseUrl)
  const targets = idx.keys.filter((key) => matcher(key, prefix))
  if (!targets.length) {
    return 0
  }
  for (const fullKey of targets) {
    removeKeyFromIndex(idx, fullKey)
  }
  idx.updatedAt = Date.now()
  saveIndex(getIndexKey(baseUrl), idx)
  return targets.length
}

export const offlineCache = {
  getNamespace(baseUrl?: string): string {
    return getCacheNamespace(baseUrl)
  },
  saveBooks(books: BookSummaryDto[], baseUrl?: string, maxBytes?: number): boolean {
    return writeSnapshot('books', books, baseUrl, maxBytes)
  },
  loadBooks(baseUrl?: string): BookSummaryDto[] | null {
    return readSnapshot<BookSummaryDto[]>('books', baseUrl)
  },
  saveChapters(
    bookId: string,
    chapters: ChapterItemDto[],
    baseUrl?: string,
    maxBytes?: number,
  ): boolean {
    return writeSnapshot(`chapters:${bookId.toLowerCase()}`, chapters, baseUrl, maxBytes)
  },
  loadChapters(bookId: string, baseUrl?: string): ChapterItemDto[] | null {
    return readSnapshot<ChapterItemDto[]>(`chapters:${bookId.toLowerCase()}`, baseUrl)
  },
  saveReading(
    bookId: string,
    chapterNo: number,
    reading: ChapterReadingDto,
    baseUrl?: string,
    maxBytes?: number,
  ): boolean {
    return writeSnapshot(
      `reading:${bookId.toLowerCase()}:${chapterNo}`,
      sanitizeReadingForCache(reading),
      baseUrl,
      maxBytes,
    )
  },
  loadReading(bookId: string, chapterNo: number, baseUrl?: string): ChapterReadingDto | null {
    const cached = readSnapshot<ChapterReadingDto>(
      `reading:${bookId.toLowerCase()}:${chapterNo}`,
      baseUrl,
    )
    return cached ? sanitizeReadingForCache(cached) : null
  },
  saveConcepts(
    bookId: string,
    concepts: BookConceptsDto,
    baseUrl?: string,
    maxBytes?: number,
  ): boolean {
    return writeSnapshot(`concepts:${bookId.toLowerCase()}`, concepts, baseUrl, maxBytes)
  },
  loadConcepts(bookId: string, baseUrl?: string): BookConceptsDto | null {
    return readSnapshot<BookConceptsDto>(`concepts:${bookId.toLowerCase()}`, baseUrl)
  },
  savePreview(
    bookId: string,
    paraId: string,
    preview: ParagraphPreviewDto,
    baseUrl?: string,
    maxBytes?: number,
  ): boolean {
    return writeSnapshot(
      `preview:${bookId.toLowerCase()}:${paraId}`,
      sanitizePreviewForCache(preview),
      baseUrl,
      maxBytes,
    )
  },
  loadPreview(bookId: string, paraId: string, baseUrl?: string): ParagraphPreviewDto | null {
    const cached = readSnapshot<ParagraphPreviewDto>(
      `preview:${bookId.toLowerCase()}:${paraId}`,
      baseUrl,
    )
    return cached ? sanitizePreviewForCache(cached) : null
  },
  purgeBookPreviews(bookId: string, baseUrl?: string): number {
    const lower = bookId.toLowerCase()
    return purgeByMatcher(
      (fullKey, prefix) => fullKey.startsWith(`${prefix}preview:${lower}:`),
      baseUrl,
    )
  },
  purgeBook(bookId: string, baseUrl?: string): number {
    const lower = bookId.toLowerCase()
    return purgeByMatcher((fullKey, prefix) => {
      const chaptersKey = `${prefix}chapters:${lower}`
      const conceptsKey = `${prefix}concepts:${lower}`
      const readingPrefix = `${prefix}reading:${lower}:`
      const previewPrefix = `${prefix}preview:${lower}:`
      return (
        fullKey === chaptersKey ||
        fullKey === conceptsKey ||
        fullKey.startsWith(readingPrefix) ||
        fullKey.startsWith(previewPrefix)
      )
    }, baseUrl)
  },
  getStats(baseUrl?: string): { entryCount: number; updatedAt: number; totalBytes: number } {
    const idx = readIndex(baseUrl)
    return {
      entryCount: idx.keys.length,
      updatedAt: idx.updatedAt,
      totalBytes: getTotalBytes(idx),
    }
  },
  listCachedReadingChapters(bookId: string, baseUrl?: string): number[] {
    const lower = bookId.toLowerCase()
    const targetPrefix = `${getPrefix(baseUrl)}reading:${lower}:`
    const chapters = new Set<number>()
    for (const key of readIndex(baseUrl).keys) {
      if (!key.startsWith(targetPrefix)) {
        continue
      }
      const rest = key.slice(targetPrefix.length)
      if (/^\d+$/.test(rest)) {
        const chapterNo = Number(rest)
        if (Number.isInteger(chapterNo) && chapterNo > 0) {
          chapters.add(chapterNo)
        }
      }
    }
    return Array.from(chapters).sort((a, b) => a - b)
  },
  hasCachedReading(bookId: string, chapterNo: number, baseUrl?: string): boolean {
    const fullKey = `${getPrefix(baseUrl)}reading:${bookId.toLowerCase()}:${chapterNo}`
    return readIndex(baseUrl).keys.includes(fullKey)
  },
  hasBookCache(bookId: string, baseUrl?: string): boolean {
    const lower = bookId.toLowerCase()
    const prefix = getPrefix(baseUrl)
    const readingPrefix = `${prefix}reading:${lower}:`
    const chaptersKey = `${prefix}chapters:${lower}`
    const conceptsKey = `${prefix}concepts:${lower}`
    const previewPrefix = `${prefix}preview:${lower}:`
    return readIndex(baseUrl).keys.some(
      (key) =>
        key === chaptersKey ||
        key === conceptsKey ||
        key.startsWith(readingPrefix) ||
        key.startsWith(previewPrefix),
    )
  },
  clearAll(baseUrl?: string): void {
    if (typeof uni === 'undefined') {
      return
    }
    const idx = readIndex(baseUrl)
    for (const fullKey of idx.keys) {
      try {
        uni.removeStorageSync(fullKey)
      } catch {
        // 忽略单个键清理异常
      }
    }
    try {
      uni.removeStorageSync(getIndexKey(baseUrl))
    } catch {
      // 忽略索引清理异常
    }
  },
}
