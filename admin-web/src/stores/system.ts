import { defineStore } from 'pinia'
import { ref } from 'vue'
import { getAiHealth } from '@/api/compile'
import type { AiHealthDto } from '@/types/api'

export const useSystemStore = defineStore('system', () => {
  const aiHealth = ref<AiHealthDto | null>(null)
  const healthLoading = ref(false)
  const healthError = ref<string | null>(null)
  let reqSeq = 0

  async function refreshAiHealth(silent = true): Promise<void> {
    const seq = ++reqSeq
    healthLoading.value = true
    healthError.value = null
    try {
      const data = await getAiHealth({ silent })
      if (seq !== reqSeq) {
        return
      }
      aiHealth.value = data
    } catch (err) {
      if (seq !== reqSeq) {
        return
      }
      aiHealth.value = null
      healthError.value = err instanceof Error ? err.message : '无法获取 AI 引擎健康状态'
    } finally {
      if (seq === reqSeq) {
        healthLoading.value = false
      }
    }
  }

  return {
    aiHealth,
    healthLoading,
    healthError,
    refreshAiHealth,
  }
})
