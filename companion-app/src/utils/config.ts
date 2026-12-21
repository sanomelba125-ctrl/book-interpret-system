export const API_BASE_URL_STORAGE_KEY = 'bishe_companion_api_base_url'

export function normalizeApiBaseUrl(raw: string | null | undefined): string {
  if (!raw) {
    return ''
  }
  const trimmed = raw.trim().replace(/\/+$/, '')
  if (!trimmed) {
    return ''
  }
  // 允许用户填入 http://ip:8080 或 http://ip:8080/api/v1，统一剥离尾部 /api/v1
  return trimmed.replace(/\/api\/v1$/i, '')
}

export interface ApiBaseUrlValidation {
  ok: boolean
  normalized: string
  error?: string
  warning?: string
}

function isLocalOrLanHost(hostname: string): boolean {
  const lower = hostname.toLowerCase()
  if (lower === 'localhost' || lower === '127.0.0.1' || lower === '::1' || lower === '[::1]') {
    return true
  }
  if (/^10\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(lower)) {
    return true
  }
  if (/^192\.168\.\d{1,3}\.\d{1,3}$/.test(lower)) {
    return true
  }
  const m172 = lower.match(/^172\.(\d{1,3})\.\d{1,3}\.\d{1,3}$/)
  if (m172) {
    const second = Number(m172[1])
    if (second >= 16 && second <= 31) {
      return true
    }
  }
  return lower.endsWith('.local')
}

export function validateApiBaseUrl(
  raw: string | null | undefined,
  allowEmpty: boolean,
): ApiBaseUrlValidation {
  const normalized = normalizeApiBaseUrl(raw)
  if (!normalized) {
    if (allowEmpty) {
      return { ok: true, normalized: '' }
    }
    return { ok: false, normalized: '', error: '请填写以 http:// 或 https:// 开头的后端服务地址' }
  }
  let parsed: URL
  try {
    parsed = new URL(normalized)
  } catch {
    return { ok: false, normalized: '', error: '服务地址格式不合法，请输入完整 URL' }
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return { ok: false, normalized: '', error: '仅支持 http:// 或 https:// 协议' }
  }
  if (!parsed.hostname) {
    return { ok: false, normalized: '', error: '服务地址缺少有效主机名' }
  }
  if (parsed.username || parsed.password) {
    return { ok: false, normalized: '', error: '服务地址不应包含账号或密码信息' }
  }
  if (parsed.protocol === 'http:' && !isLocalOrLanHost(parsed.hostname)) {
    return {
      ok: true,
      normalized,
      warning: '提示：当前为非局域网明文 http:// 地址，传输内容未加密，建议改用 https://。',
    }
  }
  return { ok: true, normalized }
}

export function getDefaultApiBaseUrl(): string {
  // #ifdef APP-PLUS
  return 'http://127.0.0.1:8080'
  // #endif
  // #ifdef H5
  return ''
  // #endif
  return ''
}

export function loadApiBaseUrl(): string {
  if (typeof uni === 'undefined') {
    return getDefaultApiBaseUrl()
  }
  try {
    const stored = uni.getStorageSync(API_BASE_URL_STORAGE_KEY)
    if (typeof stored === 'string' && stored.trim()) {
      return normalizeApiBaseUrl(stored)
    }
  } catch {
    // 存储读取异常时回退默认地址
  }
  return getDefaultApiBaseUrl()
}

export function saveApiBaseUrl(raw: string): string {
  const normalized = normalizeApiBaseUrl(raw)
  if (typeof uni !== 'undefined') {
    try {
      uni.setStorageSync(API_BASE_URL_STORAGE_KEY, normalized)
    } catch {
      // 忽略写入失败
    }
  }
  return normalized
}

export function buildApiUrl(path: string, baseUrl?: string): string {
  const base = normalizeApiBaseUrl(baseUrl !== undefined ? baseUrl : loadApiBaseUrl())
  const normalizedPath = path.startsWith('/') ? path : `/${path}`
  const apiPath = normalizedPath.startsWith('/api/v1')
    ? normalizedPath
    : `/api/v1${normalizedPath}`
  return `${base}${apiPath}`
}
