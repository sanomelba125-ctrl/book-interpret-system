import axios, { type AxiosError, type AxiosInstance, type AxiosRequestConfig } from 'axios'
import { ElMessage } from 'element-plus/es/components/message/index'
import 'element-plus/es/components/message/style/css'
import type { ApiResponse } from '@/types/api'
import { ApiError, getFriendlyErrorMessage } from '@/utils/errors'

declare module 'axios' {
  interface AxiosRequestConfig {
    silent?: boolean
  }
}

const baseURL = (import.meta.env.VITE_API_BASE_URL || '/api/v1').replace(/\/+$/, '')

const http: AxiosInstance = axios.create({
  baseURL,
  timeout: 20_000,
  headers: {
    Accept: 'application/json',
  },
})

function isApiEnvelope(value: unknown): value is ApiResponse<unknown> {
  return (
    typeof value === 'object' &&
    value !== null &&
    'code' in value &&
    typeof (value as Record<string, unknown>).code === 'number'
  )
}

function notifyError(err: ApiError, silent?: boolean): void {
  if (!silent) {
    ElMessage.error(err.message)
  }
}

export function buildNonEnvelopeHttpError(
  status: number,
  statusText: string | undefined,
  payload: unknown,
): ApiError {
  const suffix = statusText && statusText.trim() ? ` ${statusText.trim()}` : ''
  return new ApiError(status, `HTTP_${status}`, `HTTP ${status}${suffix}`, payload)
}

export async function request<T>(config: AxiosRequestConfig): Promise<T> {
  try {
    const response = await http.request<ApiResponse<T>>(config)
    const body = response.data
    if (!isApiEnvelope(body)) {
      const apiErr = new ApiError(
        response.status,
        'INVALID_RESPONSE',
        '后端响应格式不符合 ApiResponse 契约',
        body,
      )
      notifyError(apiErr, config.silent)
      throw apiErr
    }
    if (body.code >= 400) {
      const msg = getFriendlyErrorMessage(body.errorCode, body.message)
      const apiErr = new ApiError(body.code, body.errorCode ?? `HTTP_${body.code}`, msg, body)
      notifyError(apiErr, config.silent)
      throw apiErr
    }
    return body.data
  } catch (err) {
    if (err instanceof ApiError) {
      throw err
    }
    const axErr = err as AxiosError<ApiResponse<unknown>>
    if (axErr.code === 'ECONNABORTED') {
      const timeoutErr = new ApiError(0, 'TIMEOUT_ERROR', getFriendlyErrorMessage('TIMEOUT_ERROR'), axErr)
      notifyError(timeoutErr, config.silent)
      throw timeoutErr
    }
    if (!axErr.response) {
      const netErr = new ApiError(0, 'NETWORK_ERROR', getFriendlyErrorMessage('NETWORK_ERROR'), axErr)
      notifyError(netErr, config.silent)
      throw netErr
    }
    const status = axErr.response.status
    const payload = axErr.response.data
    if (isApiEnvelope(payload)) {
      const errorCode = payload.errorCode ? String(payload.errorCode) : `HTTP_${status}`
      const msg = getFriendlyErrorMessage(
        payload.errorCode ? String(payload.errorCode) : undefined,
        payload.message || `HTTP ${status}`,
      )
      const apiErr = new ApiError(status, errorCode, msg, payload)
      notifyError(apiErr, config.silent)
      throw apiErr
    }
    const apiErr = buildNonEnvelopeHttpError(status, axErr.response.statusText, payload)
    notifyError(apiErr, config.silent)
    throw apiErr
  }
}

export function httpGet<T>(url: string, params?: Record<string, unknown>, config?: AxiosRequestConfig): Promise<T> {
  return request<T>({ ...config, method: 'GET', url, params })
}

export function httpPost<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> {
  return request<T>({ ...config, method: 'POST', url, data })
}

export function httpPatch<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> {
  return request<T>({ ...config, method: 'PATCH', url, data })
}

export function httpDelete<T>(url: string, config?: AxiosRequestConfig): Promise<T> {
  return request<T>({ ...config, method: 'DELETE', url })
}
