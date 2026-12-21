import type {
  ChapterParagraphsDto,
  ChapterReadingDto,
  ParagraphPreviewDto,
  TimedResult,
} from '@/types/api'
import { request, requestWithTiming } from '@/utils/request'

export function getChapterReading(
  bookId: string,
  chapterNo: number,
  taskId?: string,
  baseUrl?: string,
): Promise<ChapterReadingDto> {
  return request<ChapterReadingDto>(
    `/books/${encodeURIComponent(bookId)}/chapters/${chapterNo}/reading`,
    { params: taskId ? { taskId } : undefined, baseUrl },
  )
}

export function getChapterReadingWithTiming(
  bookId: string,
  chapterNo: number,
  taskId?: string,
  baseUrl?: string,
): Promise<TimedResult<ChapterReadingDto>> {
  return requestWithTiming<ChapterReadingDto>(
    `/books/${encodeURIComponent(bookId)}/chapters/${chapterNo}/reading`,
    { params: taskId ? { taskId } : undefined, baseUrl },
  )
}

export function getParagraphPreview(
  bookId: string,
  paraId: string,
  baseUrl?: string,
): Promise<ParagraphPreviewDto> {
  return request<ParagraphPreviewDto>(
    `/books/${encodeURIComponent(bookId)}/paragraphs/${encodeURIComponent(paraId)}/preview`,
    { baseUrl },
  )
}

/** 仅限 PUBLIC_DOMAIN 图书调用；受限沙箱书会被后端 403 硬拦截。 */
export function getChapterParagraphs(
  bookId: string,
  chapterNo: number,
  baseUrl?: string,
): Promise<ChapterParagraphsDto> {
  return request<ChapterParagraphsDto>(
    `/books/${encodeURIComponent(bookId)}/chapters/${chapterNo}/paragraphs`,
    { baseUrl },
  )
}
