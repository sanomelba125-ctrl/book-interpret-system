import type { AxiosRequestConfig } from 'axios'
import type {
  AiHealthDto,
  ChapterRefreshRequest,
  CompileAcceptedDto,
  CompileBookRequest,
  TaskStatusDto,
  TaskSummaryItemDto,
} from '@/types/api'
import { httpGet, httpPost } from '@/utils/request'

export function triggerBookCompile(
  bookId: string,
  payload?: CompileBookRequest,
  config?: AxiosRequestConfig,
): Promise<CompileAcceptedDto> {
  return httpPost<CompileAcceptedDto>(
    `/books/${encodeURIComponent(bookId)}/compile`,
    payload ?? {},
    config,
  )
}

export function triggerChapterRefresh(
  bookId: string,
  chapterNo: number,
  payload?: ChapterRefreshRequest,
  config?: AxiosRequestConfig,
): Promise<CompileAcceptedDto> {
  return httpPost<CompileAcceptedDto>(
    `/books/${encodeURIComponent(bookId)}/chapters/${chapterNo}/refresh`,
    payload ?? {},
    config,
  )
}

export function getTaskStatus(taskId: string, config?: AxiosRequestConfig): Promise<TaskStatusDto> {
  return httpGet<TaskStatusDto>(`/tasks/${encodeURIComponent(taskId)}`, undefined, config)
}

export function listBookTasks(
  bookId: string,
  limit = 50,
  config?: AxiosRequestConfig,
): Promise<TaskSummaryItemDto[]> {
  return httpGet<TaskSummaryItemDto[]>(
    `/books/${encodeURIComponent(bookId)}/tasks`,
    { limit },
    config,
  )
}

export function getAiHealth(config?: AxiosRequestConfig): Promise<AiHealthDto> {
  return httpGet<AiHealthDto>('/system/ai-health', undefined, config)
}
