import type { BackendErrorCode } from '@/types/api'

export const ERROR_MESSAGE_MAP: Record<BackendErrorCode, string> = {
  BAD_REQUEST: '请求参数不合法',
  INVALID_BOOK_ID: '图书标识格式不合法',
  INVALID_PARA_ID: '段落坐标格式不合法',
  INVALID_TASK_ID: '任务编号格式不合法',
  INVALID_CHAPTER_NO: '章节编号必须为正整数',
  EMPTY_FILE: '上传文件为空',
  UNSUPPORTED_FILE_TYPE: '仅支持 .epub 或 .txt 文件',
  INVALID_FILE_CONTENT: '文件内容与扩展名不匹配',
  INVALID_COPYRIGHT_POLICY: '版权策略不合法',
  AI_ENGINE_REJECTED: 'AI 引擎拒绝了请求',
  UNAUTHORIZED: '内部接口认证失败',
  COPYRIGHT_SANDBOX_RESTRICTED: '该书处于受限沙箱策略，仅支持查看 ≤100 字短引文，禁止下发原文全文',
  BOOK_NOT_FOUND: '未找到指定图书',
  CHAPTER_NOT_FOUND: '未找到指定章节',
  TASK_NOT_FOUND: '未找到指定编译任务',
  PARAGRAPH_NOT_FOUND: '未找到指定原文段落',
  READING_NOT_READY: '该章节尚无已完成的解读结果',
  NOT_FOUND: '资源不存在',
  METHOD_NOT_ALLOWED: '请求方法不支持',
  NOT_ACCEPTABLE: '响应媒体类型不支持',
  BOOK_ALREADY_EXISTS: '图书标识已存在',
  BOOK_COMPILE_IN_PROGRESS: '该书正在编译中，请稍后再试',
  TASK_OWNERSHIP_CONFLICT: '任务编号与图书不匹配',
  SOURCE_FILE_MISSING: '图书源文件缺失',
  AI_ENGINE_BUSY: '该书已有编译任务正在运行',
  FILE_TOO_LARGE: '文件超过大小限制',
  UNSUPPORTED_MEDIA_TYPE: '不支持的内容类型',
  STORAGE_ERROR: '文件存储失败',
  DATABASE_ERROR: '数据访问异常',
  INTERNAL_ERROR: '服务器内部错误',
  AI_ENGINE_UNAVAILABLE: 'AI 引擎不可用',
  AI_ENGINE_ERROR: 'AI 引擎返回异常',
  INTERNAL_AUTH_NOT_CONFIGURED: '内部认证令牌未配置',
  NETWORK_ERROR: '网络连接失败，请在设置页检查服务地址或切换离线快照',
  TIMEOUT_ERROR: '请求超时，请检查局域网连接',
}

export class ApiError extends Error {
  readonly status: number
  readonly errorCode: string
  readonly raw: unknown

  constructor(status: number, errorCode: string, message: string, raw?: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.errorCode = errorCode
    this.raw = raw
  }
}

export function getFriendlyErrorMessage(
  errorCode: string | undefined,
  fallback?: string,
): string {
  if (errorCode && errorCode in ERROR_MESSAGE_MAP) {
    return ERROR_MESSAGE_MAP[errorCode as BackendErrorCode]
  }
  return fallback && fallback.trim() ? fallback : '请求失败，请稍后重试'
}
