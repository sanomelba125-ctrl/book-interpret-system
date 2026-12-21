import type { AxiosRequestConfig } from 'axios'
import type { BlockDiffDto, DashboardMetricsDto, DashboardOverviewDto } from '@/types/api'
import { httpGet } from '@/utils/request'

export function getDashboardOverview(config?: AxiosRequestConfig): Promise<DashboardOverviewDto> {
  return httpGet<DashboardOverviewDto>('/dashboard/overview', undefined, config)
}

export function getBookMetrics(
  bookId: string,
  taskId?: string,
  config?: AxiosRequestConfig,
): Promise<DashboardMetricsDto> {
  const params = taskId ? { taskId } : undefined
  return httpGet<DashboardMetricsDto>(
    `/dashboard/books/${encodeURIComponent(bookId)}/metrics`,
    params,
    config,
  )
}

export function getChapterDiffs(
  taskId: string,
  chapterNo: number,
  config?: AxiosRequestConfig,
): Promise<BlockDiffDto[]> {
  return httpGet<BlockDiffDto[]>(
    `/tasks/${encodeURIComponent(taskId)}/chapters/${chapterNo}/diffs`,
    undefined,
    config,
  )
}
