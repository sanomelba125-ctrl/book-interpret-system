import type { BackendErrorCode } from '@/types/api'

export const ERROR_MESSAGE_MAP: Record<BackendErrorCode, string> = {
  BAD_REQUEST: '请求参数不合法',
  INVALID_BOOK_ID: 'bookId 仅允许 1–64 位字母、数字、下划线或连字符',
  INVALID_PARA_ID: '段落坐标 paraId 格式不合法',
  INVALID_TASK_ID: 'taskId 仅允许 1–64 位字母、数字、下划线或连字符',
  INVALID_CHAPTER_NO: '章节编号必须为正整数',
  EMPTY_FILE: '上传文件为空',
  UNSUPPORTED_FILE_TYPE: '仅支持上传 .epub 或 .txt 文件',
  INVALID_FILE_CONTENT: '文件内容与扩展名不匹配或已损坏',
  INVALID_COPYRIGHT_POLICY: '版权策略仅允许 PUBLIC_DOMAIN 或 RESTRICTED_SANDBOX',
  AI_ENGINE_REJECTED: 'AI 编译引擎拒绝了本次请求，请检查参数',
  UNAUTHORIZED: '内部服务认证失败',
  COPYRIGHT_SANDBOX_RESTRICTED: '该书处于受限沙箱策略，禁止下发原文全文（仅支持 ≤100 字短引文）',
  BOOK_NOT_FOUND: '未找到指定图书',
  CHAPTER_NOT_FOUND: '未找到指定章节',
  TASK_NOT_FOUND: '未找到指定编译任务',
  PARAGRAPH_NOT_FOUND: '未找到指定原文段落',
  READING_NOT_READY: '该章节尚无已完成的解读结果',
  NOT_FOUND: '请求的资源不存在',
  METHOD_NOT_ALLOWED: '请求方法不被支持',
  NOT_ACCEPTABLE: '响应媒体类型不被支持',
  BOOK_ALREADY_EXISTS: 'bookId 已存在，如需覆盖上传请确认覆盖选项',
  BOOK_COMPILE_IN_PROGRESS: '该书存在进行中的编译任务，暂不允许变更或删除',
  TASK_OWNERSHIP_CONFLICT: '该任务编号已归属于其他图书',
  SOURCE_FILE_MISSING: '图书源文件缺失，请重新上传',
  AI_ENGINE_BUSY: '该书已有编译任务正在运行',
  FILE_TOO_LARGE: '上传文件超过 50 MB 大小限制',
  UNSUPPORTED_MEDIA_TYPE: '不支持的请求内容类型',
  STORAGE_ERROR: '服务端文件存储失败',
  DATABASE_ERROR: '数据库访问异常',
  INTERNAL_ERROR: '服务端内部错误',
  AI_ENGINE_UNAVAILABLE: 'AI 编译引擎当前不可用，请确认 :8000 服务已启动',
  AI_ENGINE_ERROR: 'AI 编译引擎返回异常',
  INTERNAL_AUTH_NOT_CONFIGURED: '内部认证令牌未配置',
  NETWORK_ERROR: '网络异常，无法连接后端服务（请确认 :8080 已启动）',
  TIMEOUT_ERROR: '请求超时，请稍后重试',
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

export function isApiError(err: unknown): err is ApiError {
  return err instanceof ApiError
}
