import { onBeforeUnmount, ref } from 'vue'
import { getTaskStatus } from '@/api/compile'
import type { TaskStatusDto } from '@/types/api'
import { isActiveTaskStatus } from '@/utils/copyright'
import { isApiError } from '@/utils/errors'

const MAX_RETRIES = 3
const MAX_BACKOFF_MS = 16_000

export interface UseTaskPollingOptions {
  intervalMs?: number
  onTerminal?: (task: TaskStatusDto) => void
}

export function useTaskPolling(options: UseTaskPollingOptions = {}) {
  const intervalMs = options.intervalMs ?? 2000
  const task = ref<TaskStatusDto | null>(null)
  const loading = ref(false)
  const polling = ref(false)
  const errorText = ref<string | null>(null)

  let currentTaskId: string | null = null
  let timerId: ReturnType<typeof setTimeout> | null = null
  let disposed = false
  let listenerAttached = false
  let sawActiveState = false
  let reqSeq = 0
  let retryCount = 0

  function clearTimer(): void {
    if (timerId !== null) {
      clearTimeout(timerId)
      timerId = null
    }
  }

  function attachVisibilityListener(): void {
    if (!listenerAttached && typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', handleVisibilityChange)
      listenerAttached = true
    }
  }

  function stop(): void {
    reqSeq += 1
    clearTimer()
    polling.value = false
    loading.value = false
    if (listenerAttached && typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', handleVisibilityChange)
      listenerAttached = false
    }
  }

  function isVisible(): boolean {
    if (typeof document === 'undefined') {
      return true
    }
    return document.visibilityState === 'visible'
  }

  function scheduleNext(delayMs = intervalMs): void {
    clearTimer()
    if (disposed || !currentTaskId || !polling.value || !isVisible()) {
      return
    }
    timerId = setTimeout(() => {
      void fetchOnce(false)
    }, delayMs)
  }

  function handleVisibilityChange(): void {
    if (disposed || !polling.value || !currentTaskId) {
      return
    }
    if (isVisible()) {
      void fetchOnce(false)
    } else {
      clearTimer()
    }
  }

  function isTransientError(err: unknown): boolean {
    if (!isApiError(err)) {
      return true
    }
    return err.status === 0 || err.status === 408 || err.status === 429 || err.status >= 500
  }

  async function fetchOnce(showSpinner: boolean): Promise<void> {
    if (!currentTaskId || disposed) {
      return
    }
    const targetId = currentTaskId
    const seq = ++reqSeq
    if (showSpinner) {
      loading.value = true
    }
    try {
      const data = await getTaskStatus(targetId, { silent: true })
      if (disposed || currentTaskId !== targetId || seq !== reqSeq) {
        return
      }
      retryCount = 0
      task.value = data
      errorText.value = null
      if (isActiveTaskStatus(data.status)) {
        sawActiveState = true
        polling.value = true
        attachVisibilityListener()
        scheduleNext()
      } else {
        const transitionedFromActive = sawActiveState
        sawActiveState = false
        stop()
        if (transitionedFromActive) {
          options.onTerminal?.(data)
        }
      }
    } catch (err) {
      if (disposed || currentTaskId !== targetId || seq !== reqSeq) {
        return
      }
      const message = err instanceof Error ? err.message : '任务状态查询失败'
      if (isTransientError(err) && retryCount < MAX_RETRIES) {
        retryCount += 1
        const delayMs = Math.min(MAX_BACKOFF_MS, intervalMs * 2 ** retryCount)
        errorText.value = `${message}（正在第 ${retryCount}/${MAX_RETRIES} 次重试）`
        polling.value = true
        attachVisibilityListener()
        scheduleNext(delayMs)
        return
      }
      retryCount = 0
      errorText.value = message
      stop()
    } finally {
      if (showSpinner && seq === reqSeq) {
        loading.value = false
      }
    }
  }

  function start(taskId: string | null | undefined): void {
    stop()
    retryCount = 0
    if (!taskId) {
      currentTaskId = null
      task.value = null
      errorText.value = null
      return
    }
    currentTaskId = taskId
    sawActiveState = false
    errorText.value = null
    attachVisibilityListener()
    void fetchOnce(true)
  }

  async function refreshNow(): Promise<void> {
    if (!currentTaskId || disposed) {
      return
    }
    retryCount = 0
    attachVisibilityListener()
    await fetchOnce(false)
  }

  onBeforeUnmount(() => {
    disposed = true
    stop()
  })

  return {
    task,
    loading,
    polling,
    errorText,
    start,
    stop,
    refreshNow,
  }
}
