import type { ApiResponse, TimedResult } from '@/types/api'
import { buildApiUrl } from '@/utils/config'
import { ApiError, getFriendlyErrorMessage } from '@/utils/errors'

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE'
  params?: Record<string, string | number | boolean | undefined>
  data?: unknown
  timeout?: number
  baseUrl?: string
}

function isApiEnvelope(value: unknown): value is ApiResponse<unknown> {
  return (
    typeof value === 'object' &&
    value !== null &&
    'code' in value &&
    typeof (value as Record<string, unknown>).code === 'number'
  )
}

function appendQuery(
  url: string,
  params?: Record<string, string | number | boolean | undefined>,
): string {
  if (!params) {
    return url
  }
  const pairs: string[] = []
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null) {
      pairs.push(`${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
    }
  }
  if (!pairs.length) {
    return url
  }
  return `${url}${url.includes('?') ? '&' : '?'}${pairs.join('&')}`
}

export function requestWithTiming<T>(
  path: string,
  options: RequestOptions = {},
): Promise<TimedResult<T>> {
  const fullUrl = appendQuery(buildApiUrl(path, options.baseUrl), options.params)
  const startedAt = Date.now()

  return new Promise<TimedResult<T>>((resolve, reject) => {
    uni.request({
      url: fullUrl,
      method: options.method ?? 'GET',
      data: options.data as UniApp.RequestOptions['data'],
      timeout: options.timeout ?? 15_000,
      header: {
        Accept: 'application/json',
      },
      success: (res) => {
        const elapsedMs = Date.now() - startedAt
        const status = res.statusCode ?? 0
        const body = res.data as unknown
        if (!isApiEnvelope(body)) {
          if (status >= 200 && status < 300) {
            reject(new ApiError(status, 'INVALID_RESPONSE', '响应格式不符合 ApiResponse 契约', body))
            return
          }
          reject(new ApiError(status, `HTTP_${status}`, `HTTP ${status}`, body))
          return
        }
        if (status >= 400 || body.code >= 400) {
          const code = body.errorCode ? String(body.errorCode) : `HTTP_${status || body.code}`
          const msg = getFriendlyErrorMessage(
            body.errorCode ? String(body.errorCode) : undefined,
            body.message || `HTTP ${status || body.code}`,
          )
          reject(new ApiError(status || body.code, code, msg, body))
          return
        }
        resolve({ data: body.data as T, elapsedMs })
      },
      fail: (err) => {
        const msg = err?.errMsg ?? ''
        const isTimeout = msg.toLowerCase().includes('timeout')
        const code = isTimeout ? 'TIMEOUT_ERROR' : 'NETWORK_ERROR'
        reject(new ApiError(0, code, getFriendlyErrorMessage(code), err))
      },
    })
  })
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const result = await requestWithTiming<T>(path, options)
  return result.data
}
