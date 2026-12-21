import type { CopyrightPolicy, ErrorType, TaskStatus, VerdictType } from '@/types/api'

export const SHORT_QUOTE_MAX_LEN = 100

export function isRestrictedPolicy(policy: CopyrightPolicy | string | null | undefined): boolean {
  return policy !== 'PUBLIC_DOMAIN'
}

export function canFetchFullParagraphs(policy: CopyrightPolicy | string | null | undefined): boolean {
  return policy === 'PUBLIC_DOMAIN'
}

/**
 * 规范化空白并硬截断至不超过 maxLen 个 Unicode 码点（含省略号），避免切断代理对。
 */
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

export const MAX_CHAPTER_NO = 10_000

/**
 * 严格解析逗号或空白分隔的正整数章节列表（1..10000），空输入返回 undefined，非法返回 null。
 */
export function parseChaptersCsv(raw: string): number[] | undefined | null {
  const trimmed = raw.trim()
  if (!trimmed) {
    return undefined
  }
  const parts = trimmed.split(/[,，\s]+/).filter(Boolean)
  const nums: number[] = []
  for (const part of parts) {
    if (!/^\d+$/.test(part)) {
      return null
    }
    const n = Number(part)
    if (!Number.isInteger(n) || n < 1 || n > MAX_CHAPTER_NO) {
      return null
    }
    if (!nums.includes(n)) {
      nums.push(n)
    }
  }
  return nums.length ? nums.sort((a, b) => a - b) : undefined
}

export interface TagMeta {
  label: string
  tagType: 'success' | 'warning' | 'danger' | 'info' | 'primary'
  color: string
  bg: string
}

export const POLICY_META: Record<CopyrightPolicy, TagMeta> = {
  PUBLIC_DOMAIN: {
    label: '公版全量',
    tagType: 'success',
    color: '#1F6F54',
    bg: '#ECFDF5',
  },
  RESTRICTED_SANDBOX: {
    label: '受限沙箱',
    tagType: 'warning',
    color: '#9A6311',
    bg: '#FFFBEB',
  },
}

export const VERDICT_META: Record<VerdictType, TagMeta> = {
  SUPPORTED: {
    label: '证据支持',
    tagType: 'success',
    color: '#1F6F54',
    bg: '#ECFDF5',
  },
  DISPUTED: {
    label: '存在争议',
    tagType: 'warning',
    color: '#9A6311',
    bg: '#FFFBEB',
  },
  REFUTED: {
    label: '证据反驳',
    tagType: 'danger',
    color: '#B42318',
    bg: '#FEF2F2',
  },
  INSUFFICIENT: {
    label: '证据不足',
    tagType: 'info',
    color: '#475569',
    bg: '#F1F5F9',
  },
}

export const ERROR_TYPE_META: Record<ErrorType, TagMeta> = {
  FACT_ERROR: {
    label: '事实偏差',
    tagType: 'danger',
    color: '#B42318',
    bg: '#FEF2F2',
  },
  NUMBER_DATE_ERROR: {
    label: '数值/年份错误',
    tagType: 'danger',
    color: '#B42318',
    bg: '#FEF2F2',
  },
  ATTRIBUTION_ERROR: {
    label: '归属错位',
    tagType: 'warning',
    color: '#9A6311',
    bg: '#FFFBEB',
  },
  UNSUPPORTED_EXTRAPOLATION: {
    label: '无据外推',
    tagType: 'warning',
    color: '#9A6311',
    bg: '#FFFBEB',
  },
}

export function getTaskStatusMeta(status: TaskStatus | null | undefined): TagMeta {
  switch (status) {
    case 'COMPLETED':
    case 'COMPLETED_CACHED':
    case 'EVALUATED_PASS':
      return {
        label: status === 'COMPLETED_CACHED' ? '缓存命中' : '已完成',
        tagType: 'success',
        color: '#1F6F54',
        bg: '#ECFDF5',
      }
    case 'COMPLETED_DEGRADED':
    case 'EVALUATED_DEGRADED':
      return {
        label: '含降级块',
        tagType: 'warning',
        color: '#9A6311',
        bg: '#FFFBEB',
      }
    case 'QUEUED':
      return {
        label: '排队中',
        tagType: 'primary',
        color: '#2F4F8F',
        bg: '#EEF2FF',
      }
    case 'RUNNING':
      return {
        label: '编译中',
        tagType: 'primary',
        color: '#2F4F8F',
        bg: '#EEF2FF',
      }
    case 'FAILED':
      return {
        label: '失败',
        tagType: 'danger',
        color: '#B42318',
        bg: '#FEF2F2',
      }
    default:
      return {
        label: status === 'PENDING' ? '待处理' : '未开始',
        tagType: 'info',
        color: '#64748B',
        bg: '#F1F5F9',
      }
  }
}

export function isActiveTaskStatus(status: TaskStatus | null | undefined): boolean {
  return status === 'QUEUED' || status === 'RUNNING'
}
