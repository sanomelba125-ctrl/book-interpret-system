import type {
  ChapterReadingDto,
  CopyrightPolicy,
  ParagraphPreviewDto,
  VerdictType,
} from '@/types/api'

export const SHORT_QUOTE_MAX_LEN = 100

export function isRestrictedPolicy(policy: CopyrightPolicy | string | null | undefined): boolean {
  return policy !== 'PUBLIC_DOMAIN'
}

export function canFetchFullParagraphs(policy: CopyrightPolicy | string | null | undefined): boolean {
  return policy === 'PUBLIC_DOMAIN'
}

export function truncateQuote100(text: string | null | undefined, maxLen = SHORT_QUOTE_MAX_LEN): string {
  if (!text) {
    return ''
  }
  const cleaned = text.replace(/\s+/g, ' ').trim()
  const chars = Array.from(cleaned)
  if (chars.length <= maxLen) {
    return cleaned
  }
  if (maxLen <= 1) {
    return '…'
  }
  return `${chars.slice(0, maxLen - 1).join('')}…`
}

/**
 * 写入本地离线缓存前强制执行的版权护栏：受限沙箱书严禁落盘原文 fullText，且短引文硬限 <=100 字符。
 */
export function sanitizePreviewForCache(preview: ParagraphPreviewDto): ParagraphPreviewDto {
  const restricted = preview.restricted || isRestrictedPolicy(preview.copyrightPolicy)
  return {
    ...preview,
    restricted,
    shortQuote: truncateQuote100(preview.shortQuote, SHORT_QUOTE_MAX_LEN),
    fullText: restricted ? null : preview.fullText,
  }
}

/**
 * 写入与读取章节解读缓存前强制校验受限策略，并对所有 shortQuotes 执行 <=100 码点截断。
 */
export function sanitizeReadingForCache(reading: ChapterReadingDto): ChapterReadingDto {
  const restricted = reading.restricted || isRestrictedPolicy(reading.copyrightPolicy)
  return {
    ...reading,
    restricted,
    blocks: Array.isArray(reading.blocks)
      ? reading.blocks.map((block) => ({
          ...block,
          shortQuotes: Array.isArray(block.shortQuotes)
            ? block.shortQuotes.map((q) => truncateQuote100(q, SHORT_QUOTE_MAX_LEN))
            : [],
        }))
      : [],
  }
}

export const POLICY_LABEL: Record<CopyrightPolicy, string> = {
  PUBLIC_DOMAIN: '公版全量',
  RESTRICTED_SANDBOX: '受限沙箱',
}

export const VERDICT_LABEL: Record<VerdictType, string> = {
  SUPPORTED: '证据支持',
  DISPUTED: '存在争议',
  REFUTED: '证据反驳',
  INSUFFICIENT: '证据不足',
}
